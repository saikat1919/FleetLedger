from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from accounts.models import record_admin_change
from employees.working_calendar import admin_company, finalized
from operations.models import DailyIncome
from .dispatch import progress_message
from .models import BookingEvent
from .revenue import income_problem


class CorrectionForm(forms.Form):
    occurred_at = forms.DateTimeField(
        label="Corrected time", required=False, help_text="Leave blank to keep the current time.",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1}),
    )
    reason = forms.CharField(label="Reason for correction (staff only)", max_length=200)

    def __init__(self, event, current, slot, data=None):
        if data is not None and "note" not in data:
            data = data.copy()
            data["note"] = current.customer_note
        super().__init__(data)
        self.event = event
        self.current = current
        self.slot = slot
        limit = {"delivered": 500, "delivery_failed": 200}.get(event.kind, 180)
        self.fields["note"] = forms.CharField(
            label="Note for the customer", max_length=limit, initial=current.customer_note,
            required=event.kind in ("delay", "delivery_failed"), widget=forms.Textarea(attrs={"rows": 3}),
        )
        if event.kind == "delivered":
            self.fields["confirm_date"] = forms.BooleanField(
                label="If the delivery date changes, I have reviewed both days for daily income.", required=False,
            )
        self.order_fields(["occurred_at", "note", "reason"])

    def clean_occurred_at(self):
        at = self.cleaned_data["occurred_at"] or self.current.occurred_at
        if at == self.current.occurred_at:
            return at
        if at > timezone.now():
            raise forms.ValidationError("Use a time no later than now.")
        if at < self.slot.assigned_at or (self.slot.released_at and at > self.slot.released_at):
            raise forms.ValidationError("Use a time during the original vehicle assignment.")
        if self.event.kind == "to_pickup" and not self.slot.starts_at <= at < self.slot.ends_at:
            raise forms.ValidationError("Dispatch must start within the reserved period.")
        if self.event.kind == "delivery_failed" and at < self.event.incident.reported_at:
            raise forms.ValidationError("Failure cannot precede the incident.")
        if self.event.eta and at >= self.event.eta:
            raise forms.ValidationError("The update must precede its delivery estimate.")

        updates = [item for item in self.event.booking.timeline if item.kind]
        index = updates.index(self.current)
        if index:
            before = updates[index - 1].occurred_at
            if at < before or (self.event.kind == "delivered" and at == before):
                raise forms.ValidationError("Keep the trip in order. Handover must follow the last update.")
        if index + 1 < len(updates):
            following = updates[index + 1]
            kind = following.corrects.kind if following.corrects_id else following.kind
            if at > following.occurred_at or (kind == "delivered" and at == following.occurred_at):
                raise forms.ValidationError("Keep the trip in order. Do not move an update past the next one.")
        return at

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data["occurred_at"] == self.current.occurred_at and data["note"] == self.current.customer_note:
            raise forms.ValidationError("Change the time or customer note before saving.")
        if self.event.kind == "update" and not data["note"] and not (self.event.eta or self.event.eta_unavailable):
            self.add_error("note", "An update without an estimate needs a note.")
        return data


def change_income_date(booking, day, actor):
    # admin_company holds the company lock used by reconciliation and month closing.
    item = booking.revenue
    old_day = item.recognition_date
    company = booking.company
    for date in (old_day, day):
        entry = DailyIncome.objects.select_for_update().filter(vehicle=item.vehicle, date=date).first()
        problem = income_problem(item, company, entry, finalized(company, date), proposed_day=date)
        if problem:
            details = f"Requested {old_day} to {day}. {date} · {problem}"
            if item.exception != details:
                item.exception = details
                item.save(update_fields=["exception"])
                record_admin_change(actor, "Booking income exception", booking.reference, details)
            return details
    if item.income_id:
        return "Review and reverse the existing daily income link before changing the delivery date."
    item.recognition_date = day
    item.exception = ""
    item.revision += 1
    item.save(update_fields=["recognition_date", "exception", "revision"])
    record_admin_change(actor, "Booking income date corrected", booking.reference, f"{old_day} to {day}")
    return ""


def save_correction(booking, event, slot, data, actor):
    at = data["occurred_at"]
    note = data["note"]
    if event.kind == "delivered":
        delivery = booking.delivery
        delivery.handed_over_at = at
        delivery.remarks = note
        delivery.save(update_fields=["handed_over_at", "remarks"])
        message = event.message
    elif event.kind == "delivery_failed":
        failure = booking.failure
        failure.failed_at = at
        failure.reason = note
        failure.save(update_fields=["failed_at", "reason"])
        message = "Delivery failed · " + note
    else:
        message = progress_message(event.kind, at, slot.quote, note)

    booking.events.create(
        kind="correction", corrects=event, actor=actor, occurred_at=at, customer_note=note,
        message=message, audit_reason=data["reason"], eta=event.eta, eta_unavailable=event.eta_unavailable,
    )
    booking.review_revision += 1
    booking.save(update_fields=["review_revision"])
    record_admin_change(actor, "Trip milestone corrected", booking.reference, f"Event {event.pk} · {data['reason']}")


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def correct_event(request, reference, pk):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    booking = get_object_or_404(company.bookings.select_for_update(), reference=reference)
    event = get_object_or_404(booking.events, pk=pk, kind__in=BookingEvent.CORRECTABLE, corrects=None)
    current = event.corrections.order_by("-pk").first() or event
    slot = booking.reservations.filter(assigned_at__lte=event.occurred_at).order_by("-assigned_at", "-pk").first()
    destination = redirect("bookings:review", reference=reference)
    if not slot or (slot.released_at and slot.released_at < event.occurred_at):
        messages.error(request, "The original vehicle assignment needs review.")
        return destination
    with timezone.override(booking.time_zone):
        form = CorrectionForm(event, current, slot, request.POST if request.method == "POST" else None)
        if request.method == "POST":
            if request.POST.get("revision") != str(booking.review_revision):
                messages.warning(request, "This booking changed. Review the latest timeline before correcting it.")
                return destination
            if form.is_valid():
                data = form.cleaned_data
                day = timezone.localdate(data["occurred_at"])
                if event.kind == "delivered" and day != timezone.localdate(current.occurred_at):
                    if not data["confirm_date"]:
                        form.add_error("confirm_date", "Review the change of income date before continuing.")
                    else:
                        problem = change_income_date(booking, day, request.user)
                        if problem:
                            form.add_error("occurred_at", problem)
                if not form.errors:
                    save_correction(booking, event, slot, data, request.user)
                    messages.success(request, "Correction saved. The customer timeline has been updated.")
                    return destination
        return render(request, "bookings/correct_event.html", {
            "booking": booking, "event": event, "current": current, "form": form,
        })
