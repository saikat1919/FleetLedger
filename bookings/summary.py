from datetime import timedelta
from zoneinfo import ZoneInfo

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import AuditEvent, User, UserRole, record_admin_change
from employees.models import Employee
from employees.working_calendar import admin_company
from .dispatch_ai import generate_focus, record_result
from .models import Booking
from .quotes import expire_quotes
from .schedule import dispatch_slots, schedule_rows


PICKUP = "Missed pickup"
DELAY = "Late or delayed delivery"
CONFLICT = "Dispatch conflict"
UPDATE = "Progress update due"
CHANGE = "Change needs review"
QUOTE = "Quote needed"

ACTIONS = {
    PICKUP: "Check pickup progress and report any delay.",
    DELAY: "Check the delivery estimate and update the customer.",
    CONFLICT: "Review vehicle and driver availability before dispatch.",
    UPDATE: "Post a progress update.",
    CHANGE: "Review the requested change.",
    QUOTE: "Check availability and prepare a quote.",
}


class SummaryFilters(forms.Form):
    def __init__(self, company, data):
        super().__init__(data)
        self.fields["vehicle"] = forms.ModelChoiceField(
            queryset=company.vehicles.order_by("vehicle_code"), required=False, empty_label="All vehicles",
        )
        self.fields["manager"] = forms.ModelChoiceField(
            queryset=company.employees.filter(role=Employee.Role.MANAGER, deactivation_date=None,
                                             manager_account__is_active=True, manager_account__company=company),
            required=False, empty_label="All managers",
        )


class SummarySettings(forms.Form):
    progress_interval_minutes = forms.IntegerField(label="Minutes between trip updates", min_value=1, max_value=1440)
    dispatch_ai_enabled = forms.BooleanField(label="Use Groq for dispatch suggestions", required=False)
    update_ai_enabled = forms.BooleanField(label="Use Groq for customer update drafts", required=False)


def trip_row(row, now, admin, interval):
    slot = row["slot"]
    booking = slot.booking
    quote = slot.quote
    last = booking.latest_progress
    eta = last.eta if last else None
    issues = {}
    deadlines = []
    if booking.awaiting_pickup and quote.pickup_end <= now:
        issues[PICKUP] = "The agreed pickup window has ended."
        deadlines.append(quote.pickup_end)

    if booking.is_active_trip:
        reasons = []
        if eta and eta > quote.delivery_end:
            reasons.append("The ETA is later than agreed.")
        if (eta or quote.delivery_end) <= now:
            reasons.append("The expected delivery time has passed.")
        for incident in booking.open_incidents:
            if incident.impact == "delayed":
                update = next((event for event in booking.timeline if event.incident_id == incident.pk), None)
                reasons.append(update.message if update else "An open incident is delaying delivery.")
        if reasons:
            issues[DELAY] = " ".join(reasons)
            deadlines.append(min(eta or quote.delivery_end, quote.delivery_end))
        if last and last.recorded_at + interval <= now:
            issues[UPDATE] = "The trip needs a fresh progress report."
            deadlines.append(last.recorded_at + interval)

    conflicts = []
    if booking.needs_recovery:
        conflicts.append("Dispatch is on hold for reactivation review.")
    if row["problem"]:
        conflicts.append(row["problem"] if admin else "The vehicle, crew or reserved time needs review.")
    if row["risks"]:
        conflicts.append("A shared vehicle or driver puts another reservation at risk.")
    if conflicts:
        issues[CONFLICT] = " ".join(conflicts)
        deadlines.append(slot.ends_at if slot.ends_at <= now else slot.starts_at)
    if admin:
        change = booking.pending_cancellation or booking.pending_reschedule
        if change:
            issues[CHANGE] = change.get_kind_display() + " pending."
            deadlines.append(change.requested_at)

    if admin:
        link = reverse("bookings:review", args=[booking.reference])
    elif booking.needs_recovery:
        link = reverse("bookings:incidents", args=[booking.reference])
    else:
        link = reverse("bookings:progress", args=[booking.reference])
    return {
        "reference": booking.reference, "revision": booking.review_revision, "link": link,
        "status": booking.get_status_display(), "vehicle": slot.vehicle.vehicle_code,
        "start": quote.pickup_start, "end": quote.pickup_end, "eta": eta,
        "expected": quote.delivery_end, "reported": last.recorded_at if last else None,
        "message": last.message if last else "", "issues": issues, "hold": booking.needs_recovery,
        "priority": 0 if booking.is_active_trip or conflicts else 1,
        "due": min(deadlines) if deadlines else slot.starts_at,
    }


def daily_summary(user, vehicle=None, manager=None):
    company = user.company
    if not company or not company.is_active or user.role not in (UserRole.MANAGER, UserRole.COMPANY_ADMIN):
        raise PermissionDenied
    admin = user.role == UserRole.COMPANY_ADMIN
    now = timezone.now()
    zone = ZoneInfo(company.time_zone)
    today = timezone.localdate(now, zone)
    interval = timedelta(minutes=company.progress_interval_minutes)
    counts = {PICKUP: 0, DELAY: 0, CONFLICT: 0, UPDATE: 0}
    if admin:
        counts.update({CHANGE: 0, QUOTE: 0})
    # The reservation can still name a previous manager after a transfer.
    allowed = None
    if not admin or manager:
        account = manager.manager_account if admin else user
        with timezone.override(zone):
            allowed = set(dispatch_slots(account).values_list("pk", flat=True))

    rows = []
    for entry in schedule_rows(company):
        slot = entry["slot"]
        if allowed is not None and slot.pk not in allowed:
            continue
        if vehicle and slot.vehicle_id != vehicle.pk:
            continue
        booking = slot.booking
        upcoming = timezone.localdate(slot.starts_at, zone) > today
        if upcoming and not booking.is_active_trip and not entry["risks"]:
            if not admin or not (booking.pending_cancellation or booking.pending_reschedule):
                continue
        rows.append(trip_row(entry, now, admin, interval))

    if admin and not vehicle and not manager:
        requests = company.bookings.filter(status=Booking.Status.REQUESTED).prefetch_related("quotes")
        for booking in requests:
            latest = booking.quotes.first()
            expired = latest and latest.status == "expired"
            rows.append({
                "reference": booking.reference, "revision": booking.review_revision,
                "link": reverse("bookings:review", args=[booking.reference]), "status": booking.get_status_display(),
                "start": booking.pickup_start, "end": booking.pickup_end, "priority": 2,
                "due": booking.pickup_start, "issues": {QUOTE: "Quote expired." if expired else "Awaiting a quote."},
            })

    rows.sort(key=lambda item: (item["priority"], item["due"], item["reference"]))
    attention = [row for row in rows if row["issues"]]
    for row in attention:
        for issue in row["issues"]:
            counts[issue] += 1
    return {
        "date": today, "zone": company.time_zone, "checked": now, "counts": counts,
        "attention": attention, "scheduled": [row for row in rows if not row["issues"]],
        "admin": admin, "vehicle": vehicle, "manager": manager, "interval": company.progress_interval_minutes,
    }


@never_cache
@login_required
@require_GET
def assigned_bookings(request):
    user = request.user
    if user.role != UserRole.MANAGER:
        raise PermissionDenied
    with timezone.override(user.company.time_zone):
        slots = dispatch_slots(user).prefetch_related(
            "booking__changes", "booking__events", "booking__quotes", "booking__incidents", "booking__contact_updates",
        )
        return render(request, "bookings/assigned.html", {"slots": slots, "dispatch": daily_summary(user)})


@transaction.atomic
def save_settings(request, form):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    company.progress_interval_minutes = form.cleaned_data["progress_interval_minutes"]
    company.dispatch_ai_enabled = company.dispatch_ai_allowed and form.cleaned_data["dispatch_ai_enabled"]
    company.update_ai_enabled = company.update_ai_allowed and form.cleaned_data["update_ai_enabled"]
    company.save(update_fields=["progress_interval_minutes", "dispatch_ai_enabled", "update_ai_enabled"])
    record_admin_change(request.user, "Dispatch settings updated", company.name,
                        f"Dispatch AI {company.dispatch_ai_enabled} · Update AI {company.update_ai_enabled} · "
                        f"{company.progress_interval_minutes} minutes")


def current_summary(user, data):
    filters = None
    if user.role == UserRole.COMPANY_ADMIN:
        filters = SummaryFilters(user.company, data)
        if not filters.is_valid():
            return filters, None
        expire_quotes(user.company.bookings.all())
        return filters, daily_summary(user, **filters.cleaned_data)
    return None, daily_summary(user)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def dispatch_summary(request):
    user = request.user
    if user.role not in (UserRole.MANAGER, UserRole.COMPANY_ADMIN) or not user.company.is_active:
        raise PermissionDenied
    admin = user.role == UserRole.COMPANY_ADMIN
    action = request.POST.get("action")
    if request.method == "POST" and action not in ("generate", "settings", "flag"):
        return HttpResponseBadRequest("Choose a dispatch action.")
    options = None
    if action == "settings" and not admin:
        raise PermissionDenied
    if admin:
        options = SummarySettings(request.POST if action == "settings" else None, initial={
            "progress_interval_minutes": user.company.progress_interval_minutes,
            "dispatch_ai_enabled": user.company.dispatch_ai_enabled,
            "update_ai_enabled": user.company.update_ai_enabled,
        })
        options.fields["dispatch_ai_enabled"].disabled = not user.company.dispatch_ai_allowed
        options.fields["update_ai_enabled"].disabled = not user.company.update_ai_allowed
        if action == "settings" and options.is_valid():
            save_settings(request, options)
            messages.success(request, "Dispatch settings saved.")
            return redirect("bookings:dispatch_summary")
    if action == "flag":
        result_id = request.POST.get("result", "")
        if not result_id.isdecimal() or len(result_id) > 18:
            return HttpResponseBadRequest("Choose a summary to flag.")
        result = get_object_or_404(AuditEvent, pk=result_id, actor=user, company=user.company,
                                   action="Dispatch AI · generated")
        record_admin_change(user, "Dispatch summary flagged", f"Result {result.pk}")
        messages.success(request, "The suggestion was flagged for review.")
        return redirect("bookings:dispatch_summary")

    data = request.POST if action == "generate" else request.GET
    filters, dispatch = current_summary(user, data)
    if action == "generate" and dispatch and dispatch["attention"]:
        focus, outcome, elapsed = generate_focus(user, dispatch)
        if outcome != "off":
            # Never hold a database transaction open during model inference.
            fresh = get_object_or_404(User.objects.select_related("company"), pk=user.pk, company=user.company,
                                      role=user.role, is_active=True, company__is_active=True)
            filters, latest = current_summary(fresh, data)
            if not latest or not fresh.company.dispatch_ai_allowed or not fresh.company.dispatch_ai_enabled:
                focus, outcome = [], "stale"
            elif any(latest[field] != dispatch[field] for field in ["date", "zone", "interval", "attention"]):
                focus, outcome = [], "stale"
            result = record_result(fresh, dispatch, outcome, elapsed)
            dispatch = latest
            if dispatch and outcome == "generated":
                dispatch["result"] = result.pk
        if dispatch:
            dispatch["outcome"] = outcome
            dispatch["highlights"] = []
            for index, row in enumerate(dispatch["attention"][:3]):
                issue = focus[index] if focus else next(iter(row["issues"]))
                suggestion = ACTIONS[issue]
                if row.get("hold"):
                    issue = CONFLICT
                    suggestion = "Review the service disruption." if admin else "Report disruptions to the company admin."
                elif issue == CONFLICT and not admin:
                    suggestion = "Report the conflict to the company admin."
                dispatch["highlights"].append((row, issue, suggestion))
    return render(request, "bookings/dispatch_summary.html", {
        "dispatch": dispatch, "filters": filters, "options": options, "model_configured": bool(settings.GROQ_API_KEY),
    })
