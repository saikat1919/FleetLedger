from calendar import monthrange
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import record_admin_change
from employees.forms import PayrollMonthForm
from employees.models import company_today
from employees.working_calendar import admin_company, finalized
from operations.models import DailyIncome, IncomeChange
from .models import Booking, BookingQuote, BookingRevenue


MAX_INCOME = Decimal("999999999999.99")


def income_problem(item, company, entry, locked, proposed_day=None):
    if locked:
        return "The delivery month is finalized."
    if (proposed_day or item.recognition_date) > company_today(company):
        return "The delivery date is in the future."
    if item.vehicle.company_id != company.pk or item.vehicle.is_archived:
        return "The delivery vehicle is unavailable or archived."
    if item.amount <= 0 or item.currency != company.currency:
        return "Check the accepted charge and company currency."
    if entry and entry.currency != item.currency:
        return "The daily income currency differs from the booking currency."
    if not hasattr(item.booking, "delivery"):
        return "A delivery confirmation is missing."
    delivery = item.booking.delivery
    day = timezone.localdate(delivery.handed_over_at, ZoneInfo(item.booking.time_zone))
    quote = delivery.reservation.quote
    if day != item.recognition_date or delivery.reservation.vehicle_id != item.vehicle_id:
        return "The delivery date or vehicle changed. Review the original assignment."
    if quote.booking_id != item.booking_id or quote.status != BookingQuote.Status.ACCEPTED:
        return "Check the accepted quote for this delivery."
    if quote.amount != item.amount or quote.currency != item.currency:
        return "The original quote no longer matches this charge."
    return ""


def month_items(company, start, pending_only=False):
    end = start.replace(day=monthrange(start.year, start.month)[1])
    items = BookingRevenue.objects.filter(
        booking__company=company, booking__status=Booking.Status.DELIVERED, recognition_date__range=(start, end),
    ).select_related("booking__delivery__reservation__quote", "vehicle")
    if pending_only:
        items = items.filter(income=None)
    else:
        items = items.prefetch_related("booking__payments")
    locked = finalized(company, start)
    entries = DailyIncome.objects.filter(vehicle__company=company, date__range=(start, end))
    days = {(entry.vehicle_id, entry.date): entry for entry in entries}
    rows = []
    for item in items.order_by("recognition_date", "pk"):
        entry = days.get((item.vehicle_id, item.recognition_date))
        if item.income_id:
            item.state = "Reconciled"
        else:
            item.problem = income_problem(item, company, entry, locked)
            item.state = "Exception" if item.problem else "Pending review"
        rows.append(item)
    return rows


def unresolved_bookings(company, start):
    return [
        {"reference": item.booking.reference, "revision": item.revision, "problem": item.problem}
        for item in month_items(company, start, pending_only=True)
    ]


@never_cache
@login_required
@require_GET
def revenue_queue(request):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    month = request.GET.get("month", company_today(company).strftime("%Y-%m"))
    form = PayrollMonthForm({"month": month})
    state = request.GET.get("state", "")
    states = ["Pending review", "Exception", "Reconciled"]
    rows = []
    if form.is_valid():
        rows = month_items(company, form.cleaned_data["month"])
        if state in states:
            rows = [item for item in rows if item.state == state]
    return render(request, "bookings/revenue_queue.html", {
        "form": form, "rows": rows, "states": states, "state": state, "company": company,
    })


def change_total(item, entry, amount, actor, reason):
    previous = entry.amount if entry else None
    action = "correct" if entry else "add"
    if not entry:
        entry = DailyIncome.objects.create(vehicle=item.vehicle, date=item.recognition_date, amount=amount,
                                           currency=item.currency, created_by=actor)
    elif amount == 0 and not item.replaced_no_income:
        action = "remove"
        entry.delete()
        amount = None
    else:
        entry.amount = amount or None
        entry.revision += 1
        entry.save(update_fields=["amount", "revision"])
    IncomeChange.objects.create(
        vehicle=item.vehicle, date=item.recognition_date, action=action, actor=actor, currency=item.currency,
        previous_amount=previous, new_amount=amount or None, reason=reason,
    )
    return entry


def link_charge(item, entry, mode, actor, reason):
    label = f"Booking {item.booking.reference}"
    if reason:
        label += " · " + reason
    item.replaced_no_income = False
    if mode == BookingRevenue.Mode.ADD:
        item.replaced_no_income = bool(entry and entry.amount is None)
        current = entry.amount if entry and entry.amount else Decimal("0")
        entry = change_total(item, entry, current + item.amount, actor, label)
    else:
        # The amount stays the same, but the minimum allowed correction has changed.
        entry.revision += 1
        entry.save(update_fields=["revision"])
    item.income = entry
    item.mode = mode
    item.linked_by = actor
    item.linked_at = timezone.now()
    item.exception = ""
    item.revision += 1
    item.save()
    details = f"Income {entry.pk} · {item.amount} {item.currency}"
    if reason:
        details += " · " + reason
    record_admin_change(actor, item.get_mode_display(), item.booking.reference, details)


def reverse_charge(item, entry, actor, reason):
    mode = item.mode
    record_admin_change(actor, "Booking income link reversed", item.booking.reference,
                        f"Income {entry.pk} · {mode} · {item.amount} {item.currency} · {reason}")
    item.income = None
    item.mode = ""
    item.linked_by = None
    item.linked_at = None
    item.revision += 1
    # Release the protected foreign key before removing an otherwise empty entry.
    item.save()
    if mode == BookingRevenue.Mode.ADD:
        change_total(item, entry, entry.amount - item.amount, actor, f"Reversed {item.booking.reference} · {reason}")
    else:
        entry.revision += 1
        entry.save(update_fields=["revision"])


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def reconcile(request, reference):
    # admin_company takes the same company lock as daily edits and payroll on POST.
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    item = get_object_or_404(BookingRevenue.objects.select_for_update(), booking__company=company,
                             booking__reference=reference, booking__status=Booking.Status.DELIVERED)
    entry = DailyIncome.objects.select_for_update().filter(vehicle=item.vehicle, date=item.recognition_date).first()
    problem = income_problem(item, company, entry, finalized(company, item.recognition_date))
    total = entry.amount if entry and entry.amount else Decimal("0")
    linked = entry.linked_amount if entry else Decimal("0")
    version = f"{item.revision}-{entry.pk}-{entry.revision}" if entry else f"{item.revision}-empty"
    if item.income_id and (not entry or entry.pk != item.income_id or total < linked):
        problem = "The linked income entry needs review."
    can_add = total + item.amount <= MAX_INCOME
    can_link = total >= linked + item.amount
    destination = redirect("bookings:reconcile", reference=reference)

    if request.method == "POST":
        action = request.POST.get("action")
        reason = request.POST.get("reason", "").strip()
        if request.POST.get("version") != version:
            messages.warning(request, "The day or booking changed. Review the recorded outcome.")
        elif problem:
            if not item.income_id and item.exception != problem:
                item.exception = problem
                item.save(update_fields=["exception"])
                record_admin_change(request.user, "Booking income exception", reference, problem)
            messages.error(request, problem)
        elif request.POST.get("confirm") != "yes":
            messages.error(request, "Confirm the proposed change first.")
        elif len(reason) > 180 or (not reason and (action == "reverse" or (entry and entry.amount is None))):
            messages.error(request, "Enter a reason of up to 180 characters.")
        elif action == "reverse" and item.income_id:
            reverse_charge(item, entry, request.user, reason)
            messages.success(request, "Link reversed. The booking is back in review.")
        elif item.income_id:
            messages.info(request, "This booking is already reconciled.")
        elif action == "link" and not can_link:
            messages.error(request, "The daily total must cover all linked charges.")
        elif action == "add" and not can_add:
            messages.error(request, "The resulting amount exceeds the daily income limit.")
        elif action in ("add", "link"):
            link_charge(item, entry, action, request.user, reason)
            messages.success(request, "Booking reconciled.")
        else:
            return HttpResponseBadRequest("Choose an available action.")
        return destination

    after_reversal = total - item.amount if item.mode == "add" else total
    history = company.audit_events.filter(
        target=reference, action__in=[*BookingRevenue.Mode.labels, "Booking income link reversed", "Booking income exception",
                                     "Booking income date corrected"],
    ).select_related("actor").order_by("-pk")
    return render(request, "bookings/reconcile.html", {
        "history": history,
        "item": item, "entry": entry, "problem": problem, "version": version, "linked": linked,
        "after_add": total + item.amount, "after_reversal": after_reversal, "can_add": can_add, "can_link": can_link,
    })
