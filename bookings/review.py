from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import record_admin_change
from employees.working_calendar import admin_company
from .forms import DeclineForm, InternalNoteForm
from .models import Booking, BookingEvent, BookingNote, BookingQuote
from .quotes import expire_quotes


@never_cache
@login_required
@require_GET
def queue(request):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied

    expire_quotes(company.bookings.all())
    stage = request.GET.get("stage", "open")
    if stage == "declined":
        bookings = company.bookings.filter(status=Booking.Status.DECLINED)
    elif stage == "quoted":
        bookings = company.bookings.filter(status=Booking.Status.QUOTED)
    elif stage in ("new", "ready"):
        bookings = company.bookings.filter(status=Booking.Status.REQUESTED, feasibility_checked_at__isnull=stage == "new")
    else:
        stage = "open"
        bookings = company.bookings.filter(status__in=[Booking.Status.REQUESTED, Booking.Status.QUOTED])

    search = request.GET.get("reference", "").strip()
    if search:
        bookings = bookings.filter(reference__icontains=search)
    bookings = bookings.order_by("requested_at", "pk")
    results = Paginator(bookings, 15).get_page(request.GET.get("p"))
    return render(request, "bookings/queue.html", {
        "bookings": results, "company": company, "stage": stage, "search": search,
    })


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def request_detail(request, reference):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    requests = company.bookings.filter(reference=reference)
    expire_quotes(requests)
    booking = get_object_or_404(requests.select_for_update())
    note_form = InternalNoteForm()
    decline_form = DeclineForm()

    if request.method == "POST":
        if booking.status not in (Booking.Status.REQUESTED, Booking.Status.QUOTED):
            messages.error(request, "This request is closed.")
            return redirect("bookings:review", reference=reference)
        if request.POST.get("revision") != str(booking.review_revision):
            messages.error(request, "This request changed. Review the latest details before continuing.")
            return redirect("bookings:review", reference=reference)

        action = request.POST.get("action")
        change = ""
        if action == "note":
            note_form = InternalNoteForm(request.POST)
            if note_form.is_valid():
                BookingNote.objects.create(booking=booking, author=request.user, body=note_form.cleaned_data["note"])
                change = "Private booking note added"
        elif action == "feasible":
            if booking.feasibility_checked_at:
                return redirect("bookings:review", reference=reference)
            booking.feasibility_checked_at = timezone.now()
            change = "Booking feasibility confirmed"
        elif action == "decline":
            decline_form = DeclineForm(request.POST)
            if decline_form.is_valid():
                booking.status = Booking.Status.DECLINED
                booking.quotes.filter(status=BookingQuote.Status.OPEN).update(
                    status=BookingQuote.Status.CLOSED, closed_at=timezone.now(),
                )
                reason = decline_form.cleaned_data["reason"]
                BookingEvent.objects.create(booking=booking, message="Request declined. " + reason)
                change = "Booking request declined"
        else:
            return HttpResponseBadRequest("Choose a valid review action.")

        if change:
            booking.review_revision += 1
            booking.save(update_fields=["status", "feasibility_checked_at", "review_revision"])
            record_admin_change(request.user, change, reference)
            messages.success(request, change + ".")
            return redirect("bookings:review", reference=reference)

    return render(request, "bookings/review_request.html", {
        "booking": booking, "notes": booking.internal_notes.select_related("author"),
        "quotes": booking.quotes.select_related("vehicle", "driver", "manager", "issued_by"),
        "note_form": note_form, "decline_form": decline_form,
    })
