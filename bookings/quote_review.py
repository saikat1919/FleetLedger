from hashlib import sha256
from http.client import HTTPException
from time import monotonic

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.models import AuditEvent, User, UserRole, record_admin_change
from employees.working_calendar import admin_company
from fleetledger.groq import structured_reply
from .comparisons import ComparisonForm, compare
from .models import Booking


def quote_request(user, reference):
    if user.role != UserRole.COMPANY_ADMIN or not user.company.is_active:
        raise PermissionDenied
    booking = get_object_or_404(user.company.bookings, reference=reference)
    if booking.status == Booking.Status.CONFIRMED:
        if booking.pending_cancellation:
            raise PermissionDenied
    elif not booking.feasibility_checked_at or booking.status not in (Booking.Status.REQUESTED, Booking.Status.QUOTED):
        raise PermissionDenied
    return booking


def source_version(booking):
    values = [booking.pk, booking.review_revision, booking.status, booking.pickup_area, booking.delivery_area,
              booking.weight_kg, booking.package_count, booking.vehicle_type, booking.company.currency,
              booking.company.time_zone]
    return sha256(str(values).encode()).hexdigest()


def enabled(company):
    return company.quote_ai_allowed and company.quote_ai_enabled and bool(settings.GROQ_API_KEY)


@transaction.atomic
def save_settings(request, booking):
    company = admin_company(request)
    if not company.is_active or not company.quote_ai_allowed:
        raise PermissionDenied
    company.quote_ai_enabled = request.POST.get("enabled") == "on"
    company.save(update_fields=["quote_ai_enabled"])
    record_admin_change(request.user, "Quote comparison settings updated", company.name, str(company.quote_ai_enabled))
    return redirect("bookings:compare_quotes", reference=booking.reference)


def highlight(company, rows):
    key = f"quote:{company.pk}:{timezone.now():%Y%m%d%H}"
    cache.add(key, 0, 3600)
    if cache.incr(key) > settings.QUOTE_HOURLY_LIMIT:
        return None, "limit", 0
    # Limit the provider input to anonymous differences for the ten nearest loads.
    candidates = {}
    for position, row in enumerate(rows, 1):
        candidates[str(position)] = {"weight_difference_kg": str(row["weight_diff"]),
                                     "package_difference": row["package_diff"]}
    schema = {
        "type": "object", "required": ["example"], "additionalProperties": False,
        "properties": {"example": {"type": "string", "enum": list(candidates)}},
    }
    start = monotonic()
    try:
        result = structured_reply(
            "quote_comparison",
            "Choose one useful historical example for comparing cargo. Prefer a similar weight with a different "
            "package count. If package counts match, choose a contrasting weight. Return the example ID.",
            candidates, schema, settings.QUOTE_TIMEOUT,
        )
        if not isinstance(result, dict) or set(result) != {"example"} or result["example"] not in candidates:
            raise ValueError
        index = int(result["example"]) - 1
        outcome = "generated"
    except (OSError, HTTPException):
        index, outcome = None, "unavailable"
    except (ValueError, TypeError, IndexError, KeyError, RecursionError):
        index, outcome = None, "invalid"
    return index, outcome, round((monotonic() - start) * 1000)


def search(booking, data):
    form = ComparisonForm(booking, data)
    if not form.is_valid():
        return form, None
    with timezone.override(booking.company.time_zone):
        return form, compare(booking, form.cleaned_data)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def compare_quotes(request, reference):
    user = request.user
    booking = quote_request(user, reference)
    action = request.POST.get("action")
    if action == "settings":
        return save_settings(request, booking)
    if action == "flag":
        pk = request.POST.get("result", "")
        if not pk.isdecimal() or len(pk) > 18:
            return HttpResponseBadRequest("Choose a comparison to flag.")
        result = get_object_or_404(AuditEvent, pk=pk, company=user.company, actor=user,
                                   action="Quote AI · generated", target=reference)
        record_admin_change(user, "Quote comparison flagged", reference, f"Result {result.pk}")
        messages.success(request, "Comparison flagged for review.")
        return redirect("bookings:compare_quotes", reference=reference)
    if request.method == "POST" and action not in ("compare", "highlight"):
        return HttpResponseBadRequest("Choose a comparison action.")

    version = source_version(booking)
    report = None
    outcome = None
    if request.method == "GET":
        form = ComparisonForm(booking)
    elif request.POST.get("version") != version:
        messages.warning(request, "This request changed. Review the refreshed filters before comparing.")
        form = ComparisonForm(booking)
    else:
        form, report = search(booking, request.POST)

    if report:
        filters = form.cleaned_data
        scope = (f"{filters['start_date']} to {filters['end_date']} · {filters['min_weight']}–"
                 f"{filters['max_weight']} kg · {report['count']} matches")
        if action == "compare":
            label = "checked" if report.get("rows") else "insufficient"
            record_admin_change(user, f"Quote history {label}", reference, scope)
        elif report.get("examples") and enabled(user.company):
            index, outcome, elapsed = highlight(user.company, report["examples"])
            # Reload permission and delivery facts after the network call.
            user = get_object_or_404(User.objects.select_related("company"), pk=user.pk, company=user.company,
                                     role=UserRole.COMPANY_ADMIN, is_active=True, company__is_active=True)
            booking = quote_request(user, reference)
            if source_version(booking) != version:
                form, latest = ComparisonForm(booking), None
            else:
                form, latest = search(booking, request.POST)
            if latest != report or not enabled(user.company):
                outcome = "stale"
            report = latest
            if outcome == "generated":
                report["example"] = report["examples"][index]
                scope += f" · {report['example']['reference']}"
            event = AuditEvent.objects.create(
                actor=user, company=user.company, action=f"Quote AI · {outcome}", target=reference,
                details=f"v1 · Groq · {settings.GROQ_MODEL} · {elapsed} ms · {scope}",
            )
            if outcome == "generated":
                report["result"] = event.pk
        elif action == "highlight" and report.get("examples"):
            outcome = "off"

    return render(request, "bookings/compare_quotes.html", {
        "booking": booking, "form": form, "report": report, "version": source_version(booking),
        "checked": timezone.now(), "outcome": outcome, "ai_enabled": enabled(user.company),
        "configured": bool(settings.GROQ_API_KEY),
    })
