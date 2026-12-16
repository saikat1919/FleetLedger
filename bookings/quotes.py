from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import record_admin_change
from customers.sessions import current_customer
from employees.working_calendar import admin_company
from .availability import assignment_matches, reservation_end, schedule_problem, vehicle_choices
from .models import Booking, BookingEvent, BookingQuote, BookingReservation
from .quote_forms import QuoteForm


def return_to_review(quote, status, message):
    booking = quote.booking
    quote.status = status
    quote.closed_at = timezone.now()
    quote.save(update_fields=["status", "closed_at"])
    if quote.change_id:
        change = quote.change
        change.status = status
        change.decided_at = quote.closed_at
        change.save(update_fields=["status", "decided_at"])
        message = f"Change proposal {quote.revision} {quote.get_status_display().lower()}. Your original booking remains confirmed."
    else:
        booking.status = Booking.Status.REQUESTED
        if status in (BookingQuote.Status.DECLINED, BookingQuote.Status.UNAVAILABLE):
            booking.feasibility_checked_at = None
        message = f"Quote {quote.revision} {message}"
    booking.review_revision += 1
    booking.save(update_fields=["status", "feasibility_checked_at", "review_revision"])
    BookingEvent.objects.create(booking=booking, message=message)


@transaction.atomic
def expire_quotes(bookings):
    # Check the current account's quotes when a list, detail or action is opened.
    expired = BookingQuote.objects.select_for_update().select_related("booking").filter(
        booking__in=bookings, booking__company__is_active=True,
        status=BookingQuote.Status.OPEN, expires_at__lte=timezone.now(),
    )
    for quote in expired:
        return_to_review(quote, BookingQuote.Status.EXPIRED, "expired. The request is back with the company.")


def issue_quote(booking, form, admin):
    previous = booking.quotes.first()
    quote = form.save(commit=False)
    quote.booking = booking
    quote.revision = previous.revision + 1 if previous else 1
    quote.issued_by = admin
    quote.issued_at = form.issued_at
    quote.vehicle = form.vehicle
    quote.driver = form.driver
    quote.manager = form.manager
    quote.vehicle_type = form.vehicle.vehicle_type
    quote.currency = booking.company.currency
    if booking.status == Booking.Status.CONFIRMED:
        quote.change = booking.pending_reschedule or booking.changes.create(
            kind="reschedule", requested_by_admin=admin,
        )
    booking.quotes.filter(status=BookingQuote.Status.OPEN).update(
        status=BookingQuote.Status.SUPERSEDED, closed_at=quote.issued_at,
    )
    quote.save()
    if not quote.change_id:
        booking.status = Booking.Status.QUOTED
        booking.recovery_pending = False
    booking.review_revision += 1
    booking.save(update_fields=["status", "review_revision", "recovery_pending"])
    label = "Change proposal" if quote.change_id else "Quote"
    BookingEvent.objects.create(
        booking=booking, message=f"{label} {quote.revision} issued for {quote.amount:.2f} {quote.currency}.",
    )
    audit_action = "Change proposal issued" if quote.change_id else "Booking quote issued"
    record_admin_change(admin, audit_action, booking.reference, f"Revision {quote.revision}")


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def prepare_quote(request, reference, reschedule=False):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    requests = company.bookings.filter(reference=reference)
    expire_quotes(requests)
    booking = get_object_or_404(requests.select_for_update())
    if reschedule:
        if booking.status != Booking.Status.CONFIRMED or booking.pending_cancellation:
            messages.error(request, "A schedule change is unavailable for this booking.")
            return redirect("bookings:review", reference=reference)
    elif not booking.feasibility_checked_at or booking.status not in (Booking.Status.REQUESTED, Booking.Status.QUOTED):
        messages.error(request, "Review this request before issuing a quote.")
        return redirect("bookings:review", reference=reference)
    if request.method == "POST" and request.POST.get("revision") != str(booking.review_revision):
        messages.error(request, "This request changed. Check the current quote before continuing.")
        return redirect("bookings:review", reference=reference)

    previous = booking.agreed_quote if reschedule else booking.quotes.first()
    initial = {"pickup_start": booking.pickup_start, "pickup_end": booking.pickup_end}
    if previous:
        for name in ["pickup_start", "pickup_end", "delivery_start", "delivery_end", "capacity",
                     "turnaround_minutes", "service", "terms", "amount"]:
            initial[name] = getattr(previous, name)
        if previous.currency != company.currency:
            initial.pop("amount")
    if reschedule:
        change = booking.pending_reschedule
        if change and change.pickup_start:
            initial.update(pickup_start=change.pickup_start, pickup_end=change.pickup_end)
    with timezone.override(booking.time_zone):
        form = QuoteForm(booking, request.POST if request.method == "POST" else None, initial=initial)
        if request.method == "POST" and form.is_valid():
            if request.POST.get("currency") != company.currency:
                form.add_error("amount", "The company currency changed. Check the price before sending.")
            else:
                issue_quote(booking, form, request.user)
                label = "Change proposal" if reschedule else "Quote"
                messages.success(request, f"{label} sent. The customer can review it in My bookings.")
                return redirect("bookings:review", reference=reference)
        return render(request, "bookings/prepare_quote.html", {
            "form": form, "booking": booking, "previous": previous, "reschedule": reschedule,
        })


@never_cache
@require_POST
@transaction.atomic
def accept_quote(request, reference, revision):
    customer = current_customer(request)
    if not customer:
        return redirect("customers:login")

    # SQLite starts this transaction in IMMEDIATE mode. The next writer checks
    # availability only after this reservation and its timeline event commit.
    booking = get_object_or_404(
        customer.bookings.select_for_update().select_related("company"), reference=reference,
    )
    company = booking.company
    if not company.is_active:
        raise PermissionDenied
    quote = get_object_or_404(booking.quotes.select_for_update(), revision=revision)
    receipt = redirect("bookings:detail", reference=reference)
    if quote.status == BookingQuote.Status.SUPERSEDED:
        messages.warning(request, "The company revised this quote. Review the new offer before accepting.")
        return receipt
    if quote.status != BookingQuote.Status.OPEN:
        return receipt
    if quote.change_id:
        if booking.status != Booking.Status.CONFIRMED or booking.pending_reschedule != quote.change:
            return receipt
        if booking.pending_cancellation:
            messages.warning(request, "Wait for the cancellation decision before accepting a change.")
            return receipt
    elif booking.status != Booking.Status.QUOTED:
        return receipt

    end = reservation_end(quote.delivery_end, quote.turnaround_minutes)
    eligible = assignment_matches(quote, quote.vehicle_type, vehicle_choices(company))
    available = eligible and not schedule_problem(company, quote.vehicle, quote.driver, quote.pickup_start, end,
                                                 replacing=booking if quote.change_id else None)
    now = timezone.now()
    if quote.expires_at <= now:
        return_to_review(quote, BookingQuote.Status.EXPIRED, "expired. The request is back with the company.")
        return receipt
    if not available:
        return_to_review(quote, BookingQuote.Status.UNAVAILABLE,
                         "could not be confirmed because availability changed. The company will review your request.")
        return receipt

    if quote.change_id:
        original = booking.reservations.select_for_update().get(released_at=None)
        original.released_at = now
        original.release_reason = "Replaced by accepted proposal"
        original.save(update_fields=["released_at", "release_reason"])
        original.quote.status = BookingQuote.Status.REPLACED
        original.quote.save(update_fields=["status"])
        change = quote.change
        change.status = "approved"
        change.decided_at = now
        change.save(update_fields=["status", "decided_at"])

    # The accepted revision keeps the original price, service and terms.
    BookingReservation.objects.create(
        booking=booking, quote=quote, accepted_by=customer, accepted_at=now,
        vehicle=quote.vehicle, driver=quote.driver, manager=quote.manager, assigned_at=now,
        starts_at=quote.pickup_start, ends_at=end,
    )
    quote.status = BookingQuote.Status.ACCEPTED
    quote.closed_at = now
    quote.save(update_fields=["status", "closed_at"])
    booking.status = Booking.Status.CONFIRMED
    booking.review_revision += 1
    booking.save(update_fields=["status", "review_revision"])
    label = "Schedule updated. Proposal" if quote.change_id else "Booking confirmed. Quote"
    BookingEvent.objects.create(booking=booking, kind="rescheduled" if quote.change_id else "",
                                message=f"{label} {revision} accepted for {quote.amount:.2f} {quote.currency}.")
    return receipt


@never_cache
@require_POST
@transaction.atomic
def decline_quote(request, reference, revision):
    customer = current_customer(request)
    if not customer:
        return redirect("customers:login")
    requests = customer.bookings.filter(reference=reference)
    expire_quotes(requests)
    booking = get_object_or_404(requests.select_for_update().select_related("company"))
    if not booking.company.is_active:
        raise PermissionDenied
    quote = get_object_or_404(booking.quotes, revision=revision)
    if quote.status != BookingQuote.Status.OPEN:
        return redirect("bookings:detail", reference=reference)
    if quote.change_id:
        if booking.status == Booking.Status.CONFIRMED and booking.pending_reschedule == quote.change:
            return_to_review(quote, BookingQuote.Status.DECLINED, "")
    elif booking.status == Booking.Status.QUOTED:
        return_to_review(quote, BookingQuote.Status.DECLINED, "declined by the customer. The request is back in review.")
    return redirect("bookings:detail", reference=reference)
