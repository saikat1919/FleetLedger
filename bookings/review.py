from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Prefetch
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import record_admin_change
from employees.working_calendar import admin_company
from .availability import assignment_matches, reservation_end, schedule_problem, vehicle_choices
from .forms import BookingSearchForm, DeclineForm, DeliveryNoteForm, InternalNoteForm
from .models import Booking, BookingEvent, BookingNote, BookingQuote, ShipmentContactUpdate
from .quotes import expire_quotes
from .request_forms import ShipmentContactForm
from .summary import daily_summary


@never_cache
@login_required
@require_GET
def queue(request):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied

    expire_quotes(company.bookings.all())
    stage = request.GET.get("stage", "open")
    search = stage in ("history", "all")
    statuses = None
    if search:
        statuses = Booking.HISTORY if stage == "history" else Booking.Status
        bookings = company.bookings.prefetch_related("reservations__vehicle")
    elif stage in ("declined", "cancelled", "confirmed", "delivered", "delivery_failed"):
        bookings = company.bookings.filter(status=stage)
    elif stage == "incidents":
        bookings = company.bookings.filter(incidents__isnull=False, incidents__closed_at=None).distinct()
    elif stage == "active":
        bookings = company.bookings.filter(status__in=Booking.ACTIVE_TRIPS)
    elif stage == "recovery":
        bookings = company.bookings.filter(recovery_pending=True, status__in=Booking.ACTIVE_BOOKINGS)
    elif stage == "changes":
        bookings = company.bookings.filter(changes__status="pending").distinct()
    elif stage == "quoted":
        bookings = company.bookings.filter(status=Booking.Status.QUOTED)
    elif stage in ("new", "ready"):
        bookings = company.bookings.filter(status=Booking.Status.REQUESTED, feasibility_checked_at__isnull=stage == "new")
    else:
        stage = "open"
        bookings = company.bookings.filter(status__in=[Booking.Status.REQUESTED, Booking.Status.QUOTED])

    form = BookingSearchForm(request.GET, statuses, company if search else None)
    bookings = form.filter_bookings(bookings).select_related("delivery", "failure").prefetch_related(
        "quotes", "changes", "events", "incidents", "payments",
    )
    if search:
        bookings = bookings.order_by("-requested_at", "-pk")
    elif stage == "delivered":
        bookings = bookings.order_by("-delivery__handed_over_at", "-pk")
    elif stage == "delivery_failed":
        bookings = bookings.order_by("-failure__failed_at", "-pk")
    else:
        bookings = bookings.order_by("requested_at", "pk")
    results = Paginator(bookings, 15).get_page(request.GET.get("p"))
    return render(request, "bookings/queue.html", {
        "dispatch": daily_summary(request.user) if stage == "open" and not request.GET.get("reference") else None,
        "bookings": results, "company": company, "stage": stage, "form": form,
        "search": search, "title": {"history": "Booking history", "all": "All bookings",
                                    "recovery": "Reactivation review"}.get(stage, "Booking requests"),
        "change_count": company.bookings.filter(changes__status="pending").distinct().count(),
    })


def recovery_problem(booking):
    if booking.status == Booking.Status.REQUESTED:
        # The old offer has already closed. A new quote gets its own availability checks.
        return ""
    if booking.pending_cancellation or booking.pending_reschedule:
        return "Resolve the outstanding cancellation or schedule change first."
    if booking.open_incidents:
        return "Resolve open incidents before resuming dispatch."
    if booking.status == Booking.Status.QUOTED:
        assignment = booking.quotes.filter(status=BookingQuote.Status.OPEN).first()
        if not assignment:
            return "Check the current quote before continuing."
        vehicle_type = assignment.vehicle_type
        start = assignment.pickup_start
        end = reservation_end(assignment.delivery_end, assignment.turnaround_minutes)
    else:
        assignment = booking.reservations.select_related("quote").filter(released_at=None).first()
        if not assignment:
            return "The reservation is missing. Check the booking before continuing."
        if booking.status == Booking.Status.CONFIRMED and assignment.ends_at <= timezone.now():
            return "The reserved period ended. Record any missed trip updates, reschedule or cancel."
        vehicle_type = assignment.quote.vehicle_type
        start = assignment.starts_at
        end = max(assignment.ends_at, assignment.expected_end or assignment.ends_at)
    company = booking.company
    if not assignment_matches(assignment, vehicle_type, vehicle_choices(company)):
        return "The vehicle or crew assignment changed. Check the reservation or revise the quote."
    return schedule_problem(company, assignment.vehicle, assignment.driver, start, end, replacing=booking)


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
    booking = get_object_or_404(requests.select_for_update().prefetch_related(
        Prefetch("contact_updates", queryset=ShipmentContactUpdate.objects.select_related("actor")),
    ))
    note_form = InternalNoteForm()
    decline_form = DeclineForm()
    delivery_note = DeliveryNoteForm()
    problem = recovery_problem(booking) if booking.needs_recovery else ""
    contact_form = None
    action = request.POST.get("action")
    if booking.status in Booking.ACTIVE_BOOKINGS:
        contact_form = ShipmentContactForm(booking, request.POST if action == "contacts" else None)

    if request.method == "POST":
        reviewing = booking.status in (Booking.Status.REQUESTED, Booking.Status.QUOTED)
        recording_dispute = booking.status == Booking.Status.DELIVERED and action == "delivery_note"
        updating_contacts = action == "contacts" and contact_form is not None
        recovering = action == "recover" and booking.needs_recovery
        if not (reviewing or recording_dispute or updating_contacts or recovering):
            messages.error(request, "This request is closed.")
            return redirect("bookings:review", reference=reference)
        if request.POST.get("revision") != str(booking.review_revision):
            messages.error(request, "This request changed. Review the latest details before continuing.")
            return redirect("bookings:review", reference=reference)

        change = ""
        if recovering:
            if problem or request.POST.get("confirm") != "yes":
                messages.error(request, problem or "Confirm the recovery checks before continuing.")
                return redirect("bookings:review", reference=reference)
            booking.recovery_pending = False
            change = "Booking reactivation review completed"
        elif updating_contacts:
            if contact_form.is_valid():
                update = contact_form.save(commit=False)
                update.booking = booking
                update.actor = request.user
                update.save()
                booking.events.create(
                    actor=request.user,
                    message="Shipment contacts or access instructions updated at your request. Review the booking details.",
                )
                change = "Shipment contacts and instructions updated"
        elif recording_dispute:
            delivery_note = DeliveryNoteForm(request.POST)
            if delivery_note.is_valid():
                data = delivery_note.cleaned_data
                booking.internal_notes.create(author=request.user, body=data["note"])
                if data["customer_update"]:
                    booking.events.create(actor=request.user, kind="delivery_note",
                                          message="Delivery update · " + data["customer_update"])
                change = "Delivery dispute note added"
        elif action == "note":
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
            booking.save(update_fields=["status", "feasibility_checked_at", "review_revision", "recovery_pending"])
            record_admin_change(request.user, change, reference)
            messages.success(request, change + ".")
            return redirect("bookings:review", reference=reference)

    return render(request, "bookings/review_request.html", {
        "recovery_problem": problem,
        "events": booking.events.filter(corrects=None).select_related("actor").prefetch_related(
            Prefetch("corrections", queryset=BookingEvent.objects.select_related("actor").order_by("pk")),
        ),
        "history": booking.incidents.select_related(
            "reported_by", "closed_by", "reservation__vehicle",
        ).prefetch_related("updates"),
        "booking": booking, "contact_form": contact_form, "notes": booking.internal_notes.select_related("author"),
        "slots": booking.reservations.select_related("vehicle", "driver", "manager", "assigned_by", "quote").order_by("-pk"),
        "now": timezone.now(),
        "quotes": booking.quotes.select_related("vehicle", "driver", "manager", "issued_by"),
        "note_form": note_form, "decline_form": decline_form, "delivery_note": delivery_note,
    })
