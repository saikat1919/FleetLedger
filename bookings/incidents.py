from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from accounts.models import UserRole, record_admin_change
from .models import Booking, BookingIncident, DeliveryFailure
from .schedule import dispatch_slots


class ReportForm(forms.Form):
    category = forms.ChoiceField(choices=BookingIncident.Category.choices)
    impact = forms.ChoiceField(choices=[("", "Choose service impact"), *BookingIncident.Impact.choices])
    details = forms.CharField(label="Operational details (staff only)", max_length=1000,
                              widget=forms.Textarea(attrs={"rows": 3}))
    explanation = forms.CharField(label="Explanation for the customer", max_length=200, required=False,
                                  widget=forms.Textarea(attrs={"rows": 2}))

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data["impact"] == BookingIncident.Impact.INTERNAL:
            if data["explanation"]:
                self.add_error("explanation", "Leave this blank for an internal incident.")
        elif not data["explanation"]:
            self.add_error("explanation", "Explain how the incident affects the customer.")
        return data


class ResolutionForm(forms.Form):
    incident = forms.ModelChoiceField(queryset=BookingIncident.objects.none())
    resolution = forms.CharField(label="How was this resolved? (staff only)", max_length=1000,
                                 widget=forms.Textarea(attrs={"rows": 2}))
    update = forms.CharField(label="Customer update (optional)", max_length=200, required=False)


class FailureForm(forms.Form):
    incident = forms.ModelChoiceField(queryset=BookingIncident.objects.none())
    failed_at = forms.DateTimeField(label="Failure time (leave blank for now)", required=False,
                                    widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1}))
    reason = forms.CharField(label="Failure reason for the customer", max_length=200,
                             widget=forms.Textarea(attrs={"rows": 2}))
    disposition = forms.CharField(label="What happened to the goods? (staff only)", max_length=1000,
                                  widget=forms.Textarea(attrs={"rows": 3}))
    verified = forms.BooleanField(label="I verified where the goods are and who has them.")

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        incident = data["incident"]
        booking = incident.booking
        now = timezone.now()
        at = data["failed_at"] or now
        if not booking.events.filter(kind=Booking.Status.PICKED_UP).exists():
            raise forms.ValidationError("A recorded pickup is required before closing a failed delivery.")
        if at > now or at < incident.reported_at or at < booking.latest_progress.occurred_at:
            self.add_error("failed_at", "Use a time at or after the incident and latest trip update, no later than now.")
        data["failed_at"] = at
        return data


def share_update(slot, incident, actor, now, message, delayed=False):
    booking = slot.booking
    previous = booking.latest_progress
    eta = previous.eta if previous else None
    unavailable = previous.eta_unavailable if previous else False
    if delayed or (eta and eta <= now):
        eta = None
        unavailable = True
        slot.expected_end = None
        slot.save(update_fields=["expected_end"])
    booking.events.create(kind="incident", incident=incident, message=message, actor=actor, occurred_at=now,
                          recorded_at=now, eta=eta, eta_unavailable=unavailable)


def report_incident(slot, actor, now, data):
    incident = slot.booking.incidents.create(
        reservation=slot, category=data["category"], impact=data["impact"], details=data["details"],
        reported_by=actor, reported_at=now,
    )
    if data["explanation"]:
        delayed = data["impact"] == BookingIncident.Impact.DELAYED
        label = "Delay" if delayed else "Service update"
        share_update(slot, incident, actor, now, label + " · " + data["explanation"], delayed)


def resolve_incident(slot, actor, now, data):
    incident = data["incident"]
    incident.closed_by = actor
    incident.closed_at = now
    incident.resolution = data["resolution"]
    incident.save(update_fields=["closed_by", "closed_at", "resolution"])
    if data["update"]:
        share_update(slot, incident, actor, now, "Service update · " + data["update"])


def fail_delivery(slot, actor, now, data):
    booking = slot.booking
    DeliveryFailure.objects.create(
        booking=booking, reservation=slot, incident=data["incident"], failed_at=data["failed_at"],
        reason=data["reason"], disposition=data["disposition"], verified_by=actor, recorded_at=now,
    )
    booking.status = Booking.Status.DELIVERY_FAILED
    booking.release_reservation(now, actor)
    booking.events.create(kind="delivery_failed", incident=data["incident"], actor=actor,
                          customer_note=data["reason"],
                          occurred_at=data["failed_at"], recorded_at=now, message="Delivery failed · " + data["reason"])


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def incidents(request, reference):
    user = request.user
    if not user.company_id:
        raise PermissionDenied
    is_admin = user.role == UserRole.COMPANY_ADMIN
    action = request.POST.get("action")
    if action == "fail":
        if not is_admin or not user.company.is_active:
            raise PermissionDenied
        if user.company.bookings.filter(reference=reference, status=Booking.Status.DELIVERY_FAILED).exists():
            messages.info(request, "This delivery was already closed.")
            return redirect("bookings:review", reference=reference)
    with timezone.override(user.company.time_zone):
        slot = get_object_or_404(dispatch_slots(user).select_for_update(), booking__reference=reference)
    booking = slot.booking
    with timezone.override(booking.time_zone):
        open_reports = booking.incidents.filter(closed_at=None)
        report = ReportForm(request.POST if action == "report" else None)
        resolve = ResolutionForm(request.POST if action == "resolve" else None)
        resolve.fields["incident"].queryset = open_reports
        failure = None
        if is_admin and booking.has_cargo:
            failure = FailureForm(request.POST if action == "fail" else None, auto_id="failure_%s")
            failure.fields["incident"].queryset = open_reports

        if request.method == "POST":
            if request.POST.get("revision") != str(booking.review_revision) or request.POST.get("slot") != str(slot.pk):
                messages.warning(request, "The booking changed. Check the latest details before continuing.")
                return redirect("bookings:incidents", reference=reference)
            if action not in ("report", "resolve", "fail") or (action == "fail" and failure is None):
                return HttpResponseBadRequest("Choose an available incident action.")
            if action in ("resolve", "fail") and not open_reports.exists():
                messages.warning(request, "Select an open incident before continuing.")
                return redirect("bookings:incidents", reference=reference)
            change = ""
            if action == "report" and report.is_valid():
                report_incident(slot, user, timezone.now(), report.cleaned_data)
                change = "Incident reported"
            elif action == "resolve" and resolve.is_valid():
                resolve_incident(slot, user, timezone.now(), resolve.cleaned_data)
                change = "Incident resolved"
            elif action == "fail" and failure.is_valid():
                fail_delivery(slot, user, timezone.now(), failure.cleaned_data)
                change = "Delivery failed"
            if change:
                booking.review_revision += 1
                booking.save(update_fields=["status", "review_revision"])
                if is_admin:
                    record_admin_change(user, change, reference)
                messages.success(request, change + ".")
                if action == "fail":
                    return redirect("bookings:review", reference=reference)
                return redirect("bookings:incidents", reference=reference)

        return render(request, "bookings/incidents.html", {
            "booking": booking, "slot": slot, "report": report, "resolve": resolve, "failure": failure,
            "history": booking.incidents.select_related(
                "reported_by", "closed_by", "reservation__vehicle",
            ).prefetch_related("updates"),
        })
