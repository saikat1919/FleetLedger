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
from django.views.decorators.http import require_POST

from accounts.models import record_admin_change
from customers.sessions import current_customer
from employees.working_calendar import admin_company
from .models import Booking, BookingChangeRequest
from .quotes import expire_quotes


class RescheduleForm(forms.Form):
    pickup_start = forms.DateTimeField(label="Earliest pickup", widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    pickup_end = forms.DateTimeField(label="Latest pickup", widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))

    def clean(self):
        data = super().clean()
        start = data.get("pickup_start")
        end = data.get("pickup_end")
        if start and start <= timezone.now():
            self.add_error("pickup_start", "Choose a future pickup time.")
        if start and end and end <= start:
            self.add_error("pickup_end", "Latest pickup must follow earliest pickup.")
        return data


def record_change(booking, message):
    booking.review_revision += 1
    booking.save(update_fields=["status", "review_revision"])
    booking.events.create(message=message)


def cancel_booking(booking, now, actor=None):
    booking.status = Booking.Status.CANCELLED
    booking.release_reservation(now, actor)


@never_cache
@require_POST
@sensitive_post_parameters()
@transaction.atomic
def customer_change(request, reference):
    customer = current_customer(request)
    if not customer:
        return redirect("customers:login")
    bookings = customer.bookings.filter(reference=reference)
    expire_quotes(bookings)
    booking = get_object_or_404(bookings.select_for_update().select_related("company"))
    if not booking.company.is_active:
        raise PermissionDenied
    receipt = redirect("bookings:detail", reference=reference)
    if request.POST.get("revision") != str(booking.review_revision):
        messages.warning(request, "The booking changed. Check the latest details before continuing.")
        return receipt

    action = request.POST.get("action")
    if action == "withdraw" and booking.status in (Booking.Status.REQUESTED, Booking.Status.QUOTED):
        now = timezone.now()
        booking.changes.create(kind="withdraw", customer=customer, status="approved", decided_at=now)
        cancel_booking(booking, now)
        record_change(booking, "The customer withdrew the request. No fee applies.")
        return receipt

    if booking.status != Booking.Status.CONFIRMED or booking.pending_cancellation:
        return receipt
    if action == "cancel":
        reason = request.POST.get("reason", "").strip()
        if not reason or len(reason) > 180:
            messages.error(request, "Enter a cancellation reason of up to 180 characters.")
            return receipt
        booking.changes.create(kind="cancel", customer=customer, reason=reason)
        record_change(booking, "Cancellation requested. " + reason)
    elif action == "reschedule" and not booking.pending_reschedule:
        with timezone.override(booking.time_zone):
            form = RescheduleForm(request.POST)
            if form.is_valid():
                current = booking.agreed_quote
                start = form.cleaned_data["pickup_start"]
                end = form.cleaned_data["pickup_end"]
                if start == current.pickup_start and end == current.pickup_end:
                    form.add_error("pickup_start", "Choose a different pickup window.")
                else:
                    booking.changes.create(kind="reschedule", customer=customer, pickup_start=start, pickup_end=end)
                    record_change(booking, "New pickup window requested. The original reservation remains in place.")
                    return receipt
            return render(request, "bookings/detail.html", {
                "customer": customer, "booking": booking, "reschedule_form": form,
            })
    else:
        return HttpResponseBadRequest("Choose an available booking action.")
    return receipt


@never_cache
@login_required
@require_POST
@sensitive_post_parameters()
@transaction.atomic
def admin_change(request, reference):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    bookings = company.bookings.filter(reference=reference)
    expire_quotes(bookings)
    booking = get_object_or_404(bookings.select_for_update())
    review = redirect("bookings:review", reference=reference)
    if not booking.awaiting_pickup or request.POST.get("revision") != str(booking.review_revision):
        messages.warning(request, "This booking changed. Review the latest details.")
        return review

    action = request.POST.get("action")
    reason = request.POST.get("reason", "").strip()
    if booking.is_active_trip and action != "cancel":
        return HttpResponseBadRequest("Only cancellation is available before pickup.")
    now = timezone.now()
    if action != "approve_cancel" and (not reason or len(reason) > 180):
        messages.error(request, "Enter a reason of up to 180 characters for the customer.")
        return review
    if action == "cancel" and not booking.pending_cancellation:
        change = BookingChangeRequest(booking=booking, kind="cancel", requested_by_admin=request.user)
        message = "Company cancelled the booking without a fee. " + reason
    elif action in ("approve_cancel", "decline_cancel") and booking.pending_cancellation:
        change = booking.pending_cancellation
        if action == "approve_cancel":
            reason = ""
            message = "Cancellation approved. The reservation was released without a fee."
        else:
            message = "Cancellation declined. " + reason
    elif action == "decline_reschedule" and booking.pending_reschedule and not booking.pending_cancellation:
        change = booking.pending_reschedule
        booking.quotes.filter(change=change, status="open").update(status="closed", closed_at=now)
        message = "Reschedule declined. " + reason
    else:
        return HttpResponseBadRequest("Choose an available decision.")

    change.status = "approved" if action in ("cancel", "approve_cancel") else "declined"
    change.decided_at = now
    change.decided_by_admin = request.user
    change.decision_reason = reason
    change.save()
    if change.status == "approved":
        cancel_booking(booking, now, request.user)
    record_change(booking, message)
    record_admin_change(request.user, f"Booking {change.get_kind_display().lower()} {change.status}", reference)
    return review
