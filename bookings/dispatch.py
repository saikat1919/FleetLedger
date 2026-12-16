from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from accounts.models import Company, UserRole, record_admin_change
from .availability import assignment_matches, reservation_end, schedule_problem, vehicle_choices
from .delivery import DeliveryForm, confirm_delivery
from .models import Booking, BookingQuote, BookingReservation
from .schedule import dispatch_slots, staff_reservations


NEXT_STAGE = {
    Booking.Status.CONFIRMED: Booking.Status.TO_PICKUP,
    Booking.Status.TO_PICKUP: Booking.Status.PICKED_UP,
    Booking.Status.PICKED_UP: Booking.Status.IN_TRANSIT,
}


def dispatch_problem(slot, at):
    if slot.booking.pending_cancellation:
        return "Resolve the cancellation request before dispatch."
    if not slot.starts_at <= at < slot.ends_at:
        return "Dispatch must start within the reserved period. Contact the company admin to review the schedule."
    company = slot.booking.company
    if not assignment_matches(slot, slot.quote.vehicle_type, vehicle_choices(company)):
        return "The vehicle or crew assignment changed. Ask the company admin to check the reservation."
    occupied = BookingReservation.objects.filter(
        Q(vehicle=slot.vehicle) | Q(driver=slot.driver),
        booking__company=company, booking__status__in=Booking.ACTIVE_TRIPS, released_at=None,
    )
    if occupied.exists():
        return "The vehicle or driver is still on another trip."
    if schedule_problem(company, slot.vehicle, slot.driver, slot.starts_at, slot.ends_at, replacing=slot.booking):
        return "The vehicle or driver is unavailable. Ask the company admin to check the schedule."
    return ""


class ProgressForm(forms.Form):
    action = forms.ChoiceField(label="Update type")
    note = forms.CharField(label="Customer update or delay reason", max_length=180, required=False,
                           widget=forms.Textarea(attrs={"rows": 2}))
    eta = forms.DateTimeField(label="Revised delivery estimate", required=False,
                              widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    eta_unavailable = forms.BooleanField(label="ETA unavailable", required=False)
    public_vehicle_label = forms.CharField(label="Customer-facing vehicle ID (optional)", max_length=80, required=False)
    occurred_at = forms.DateTimeField(label="Actual time for a late entry", required=False,
                                      widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1}))
    audit_reason = forms.CharField(label="Late entry reason (staff only)", max_length=200, required=False)

    def __init__(self, slot, is_admin, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.slot = slot
        status = slot.booking.status
        choices = [("", "Select an update")]
        if status in NEXT_STAGE:
            stage = NEXT_STAGE[status]
            choices.append((stage, stage.label))
        choices.append(("delay", "Report a delay"))
        if slot.booking.is_active_trip:
            choices.append(("update", "Update progress or ETA"))
        self.fields["action"].choices = choices
        if not is_admin or status != Booking.Status.CONFIRMED:
            del self.fields["public_vehicle_label"]
        if not is_admin:
            del self.fields["occurred_at"]
            del self.fields["audit_reason"]

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        action = data["action"]
        now = timezone.now()
        at = data.get("occurred_at") or now
        booking = self.slot.booking
        last = booking.latest_progress
        if booking.needs_recovery:
            if not data.get("occurred_at"):
                raise forms.ValidationError("Complete the reactivation review or enter a verified late update.")
            if action == Booking.Status.TO_PICKUP and at >= booking.company.reactivated_at:
                raise forms.ValidationError("Complete the reactivation review before starting a new dispatch.")
        if data.get("occurred_at") and not data["audit_reason"]:
            self.add_error("audit_reason", "Explain why the update is being entered late.")
        if at > now or at < self.slot.assigned_at or (last and at < last.occurred_at):
            raise forms.ValidationError("Use a time after assignment and the last trip update, no later than now.")
        if action == Booking.Status.TO_PICKUP:
            problem = dispatch_problem(self.slot, at)
            if problem:
                raise forms.ValidationError(problem)
        elif data.get("public_vehicle_label"):
            self.add_error("public_vehicle_label", "Set the vehicle ID when dispatching the vehicle.")
        if action == "delay" and not data["note"]:
            self.add_error("note", "Give the customer a short reason for the delay.")
        eta = data["eta"]
        if eta and data["eta_unavailable"]:
            self.add_error("eta", "Enter an estimate or mark it unavailable.")
        elif eta and eta <= now:
            self.add_error("eta", "Enter a future delivery estimate.")
        elif eta and eta.year == 9999:
            self.add_error("eta", "Choose an earlier delivery year.")
        elif not eta and not data["eta_unavailable"]:
            if action == "delay":
                self.add_error("eta", "Provide an estimate or select ETA unavailable.")
            if action == "update" and not data["note"]:
                self.add_error("note", "Enter an update or revise the delivery estimate.")
        data["occurred_at"] = at
        return data


def progress_label(action):
    if action in Booking.ACTIVE_TRIPS:
        return Booking.Status(action).label
    return "Delay" if action == "delay" else "Progress update"


def progress_message(action, at, quote, note):
    message = progress_label(action)
    if action in (Booking.Status.TO_PICKUP, Booking.Status.PICKED_UP) and at > quote.pickup_end:
        message += " · Delay beyond the pickup window"
    if note:
        message += " · " + note
    return message


def post_progress(slot, actor, data):
    booking = slot.booking
    previous = booking.latest_progress
    action = data["action"]
    now = timezone.now()
    if action == Booking.Status.TO_PICKUP:
        booking.public_vehicle_label = data.get("public_vehicle_label", "")
        if booking.pending_reschedule:
            booking.changes.filter(kind="reschedule", status="pending").update(status="closed", decided_at=now)
            booking.quotes.filter(status=BookingQuote.Status.OPEN).update(status=BookingQuote.Status.CLOSED, closed_at=now)
            booking.events.create(message="Dispatch started on the confirmed schedule. The proposed change is closed.",
                                  occurred_at=data["occurred_at"], actor=actor)

    if action == NEXT_STAGE.get(booking.status):
        booking.status = action
    message = progress_message(action, data["occurred_at"], slot.quote, data["note"])

    eta = data["eta"]
    unavailable = data["eta_unavailable"]
    if not eta and not unavailable and previous:
        if previous.eta and previous.eta <= now:
            unavailable = True
        else:
            eta, unavailable = previous.eta, previous.eta_unavailable
    slot.expected_end = reservation_end(eta, slot.quote.turnaround_minutes) if eta else None
    slot.save(update_fields=["expected_end"])
    booking.review_revision += 1
    booking.save(update_fields=["status", "review_revision", "public_vehicle_label"])
    reason = data.get("audit_reason", "")
    event = booking.events.create(kind=action, actor=actor, occurred_at=data["occurred_at"], recorded_at=now,
                                  customer_note=data["note"], message=message, eta=eta,
                                  eta_unavailable=unavailable, audit_reason=reason)
    if actor.role == UserRole.COMPANY_ADMIN:
        record_admin_change(actor, progress_label(action), booking.reference, reason)
    return event


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def progress(request, reference):
    user = request.user
    if not user.company_id:
        raise PermissionDenied
    is_admin = user.role == UserRole.COMPANY_ADMIN
    delivering = request.POST.get("action") == "deliver"
    if delivering:
        # Share the company lock with daily income changes and month finalization.
        user.company = get_object_or_404(Company.objects.select_for_update(), pk=user.company_id)
        destination = redirect("bookings:review", reference=reference) if is_admin else redirect("bookings:assigned")
    with timezone.override(user.company.time_zone):
        # A double click can arrive after the first submission released the slot.
        if delivering and staff_reservations(user).filter(booking__reference=reference, delivery__isnull=False).exists():
            messages.info(request, "Delivery was already confirmed.")
            return destination
        slot = get_object_or_404(dispatch_slots(user).select_for_update(), booking__reference=reference)
    booking = slot.booking
    if booking.needs_recovery and not is_admin:
        messages.warning(request, "The company admin must review this booking before dispatch resumes.")
        return redirect("bookings:assigned")
    with timezone.override(booking.time_zone):
        form = ProgressForm(slot, is_admin, request.POST if request.method == "POST" and not delivering else None)
        delivery_form = None
        if booking.status == Booking.Status.IN_TRANSIT:
            delivery_form = DeliveryForm(booking, request.POST if delivering else None)
        if request.method == "POST":
            if request.POST.get("revision") != str(booking.review_revision) or request.POST.get("slot") != str(slot.pk):
                messages.warning(request, "The booking changed. Check the latest trip details before continuing.")
                return redirect("bookings:progress", reference=reference)
            if delivering:
                if not delivery_form:
                    messages.error(request, "Delivery requires an in-transit booking.")
                    return redirect("bookings:progress", reference=reference)
                if delivery_form.is_valid():
                    confirm_delivery(slot, user, delivery_form.cleaned_data)
                    messages.success(request, f"Delivery confirmed for {reference}. The reservation was released.")
                    return destination
            elif form.is_valid():
                post_progress(slot, user, form.cleaned_data)
                messages.success(request, "Trip update recorded.")
                return redirect("bookings:progress", reference=reference)
        return render(request, "bookings/progress.html", {
            "booking": booking, "slot": slot, "form": form, "delivery_form": delivery_form, "is_admin": is_admin,
        })
