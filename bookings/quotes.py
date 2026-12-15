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
from .models import Booking, BookingEvent, BookingQuote
from .quote_forms import QuoteForm


def return_to_review(quote, status, message):
    booking = quote.booking
    quote.status = status
    quote.closed_at = timezone.now()
    quote.save(update_fields=["status", "closed_at"])
    booking.status = Booking.Status.REQUESTED
    if status == BookingQuote.Status.DECLINED:
        booking.feasibility_checked_at = None
    booking.review_revision += 1
    booking.save(update_fields=["status", "feasibility_checked_at", "review_revision"])
    BookingEvent.objects.create(booking=booking, message=f"Quote {quote.revision} {message}")


@transaction.atomic
def expire_quotes(bookings):
    # Check the current account's quotes when a list, detail or action is opened.
    expired = BookingQuote.objects.select_for_update().select_related("booking").filter(
        booking__in=bookings, status=BookingQuote.Status.OPEN, expires_at__lte=timezone.now(),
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
    booking.quotes.filter(status=BookingQuote.Status.OPEN).update(
        status=BookingQuote.Status.SUPERSEDED, closed_at=quote.issued_at,
    )
    quote.save()
    booking.status = Booking.Status.QUOTED
    booking.review_revision += 1
    booking.save(update_fields=["status", "review_revision"])
    BookingEvent.objects.create(
        booking=booking, message=f"Quote {quote.revision} issued for {quote.amount:.2f} {quote.currency}.",
    )
    record_admin_change(admin, "Booking quote issued", booking.reference, f"Revision {quote.revision}")


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def prepare_quote(request, reference):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    requests = company.bookings.filter(reference=reference)
    expire_quotes(requests)
    booking = get_object_or_404(requests.select_for_update())
    if not booking.feasibility_checked_at or booking.status not in (Booking.Status.REQUESTED, Booking.Status.QUOTED):
        messages.error(request, "Review this request before issuing a quote.")
        return redirect("bookings:review", reference=reference)
    if request.method == "POST" and request.POST.get("revision") != str(booking.review_revision):
        messages.error(request, "This request changed. Check the current quote before continuing.")
        return redirect("bookings:review", reference=reference)

    previous = booking.quotes.first()
    initial = {"pickup_start": booking.pickup_start, "pickup_end": booking.pickup_end}
    if previous:
        for name in ["pickup_start", "pickup_end", "delivery_start", "delivery_end", "capacity",
                     "turnaround_minutes", "service", "terms", "amount"]:
            initial[name] = getattr(previous, name)
        if previous.currency != company.currency:
            initial.pop("amount")
    with timezone.override(booking.time_zone):
        form = QuoteForm(booking, request.POST if request.method == "POST" else None, initial=initial)
        if request.method == "POST" and form.is_valid():
            if request.POST.get("currency") != company.currency:
                form.add_error("amount", "The company currency changed. Check the price before sending.")
            else:
                issue_quote(booking, form, request.user)
                messages.success(request, "Quote sent. The customer can review it in My bookings.")
                return redirect("bookings:review", reference=reference)
        return render(request, "bookings/prepare_quote.html", {
            "form": form, "booking": booking, "previous": previous,
        })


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
    if booking.status == Booking.Status.QUOTED and quote.status == BookingQuote.Status.OPEN:
        return_to_review(quote, BookingQuote.Status.DECLINED, "declined by the customer. The request is back in review.")
    return redirect("bookings:detail", reference=reference)
