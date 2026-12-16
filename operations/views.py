from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Prefetch, Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from accounts.models import Company, UserRole
from employees.models import company_today
from vehicles.models import Assignment, Vehicle
from .forms import IncomeDateForm, IncomeForm
from .models import ClosedMonth, DailyIncome, IncomeChange


def operating_vehicles(user, day, archived_records):
    vehicles = Vehicle.objects.filter(company_id=user.company_id)
    if user.role == UserRole.COMPANY_ADMIN:
        return vehicles.filter(Q(is_archived=False) | archived_records).distinct()
    if user.role != UserRole.MANAGER:
        raise PermissionDenied
    zone = ZoneInfo(user.company.time_zone)
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = start + timedelta(days=1)
    assignments = Assignment.objects.filter(employee__manager_account=user, role="manager")
    current = assignments.filter(ended_at__isnull=True)
    eligible = assignments.filter(started_at__lt=end).filter(Q(ended_at__gt=start) | Q(ended_at__isnull=True))
    return vehicles.filter(is_archived=False, pk__in=current.values("vehicle_id")).filter(pk__in=eligible.values("vehicle_id"))


def income_vehicles(user, day):
    return operating_vehicles(user, day, Q(daily_incomes__date=day))


@never_cache
@login_required
@require_GET
def income(request):
    if request.user.role == UserRole.PLATFORM_ADMIN:
        raise PermissionDenied
    company = request.user.company
    today = company_today(company)
    form = IncomeDateForm(request.GET if "date" in request.GET else {"date": today})
    context = {"date_form": form, "company": company}
    if form.is_valid():
        day = form.cleaned_data["date"]
        if day > today:
            form.add_error("date", "Choose today or an earlier date.")
        else:
            entries = DailyIncome.objects.filter(date=day)
            if request.user.role == UserRole.COMPANY_ADMIN:
                entries = entries.prefetch_related("booking_contributions__booking")
            records = Prefetch("daily_incomes", queryset=entries, to_attr="day_entries")
            context.update(
                day=day, vehicles=income_vehicles(request.user, day).prefetch_related(records).order_by("vehicle_code"),
                closed=ClosedMonth.objects.filter(company=company, month_start=day.replace(day=1)).exists(),
            )
            if request.user.role == UserRole.COMPANY_ADMIN:
                context["changes"] = IncomeChange.objects.filter(vehicle__company=company, date=day).select_related(
                    "vehicle", "actor"
                ).order_by("-pk")
    return render(request, "operations/income.html", context)


@login_required
@require_POST
@transaction.atomic
def save_income(request, vehicle_id):
    user = request.user
    if user.role == UserRole.PLATFORM_ADMIN:
        raise PermissionDenied
    date_form = IncomeDateForm(request.POST)
    if not date_form.is_valid():
        return HttpResponseBadRequest("Enter a valid operating date.")
    day = date_form.cleaned_data["date"]
    destination = reverse("operations:income", query={"date": day.isoformat()})
    # Company locking gives month-end finalization and daily writes a common lock.
    company = Company.objects.select_for_update().get(pk=user.company_id)
    if day > company_today(company):
        messages.error(request, "Future income entries are unavailable.")
        return redirect(destination)
    vehicle = get_object_or_404(Vehicle.objects.select_for_update(), pk=vehicle_id, company=company)
    get_object_or_404(income_vehicles(user, day), pk=vehicle.pk)
    if ClosedMonth.objects.filter(company=company, month_start=day.replace(day=1)).exists():
        messages.error(request, "This month is finalized.")
        return redirect(destination)
    action = request.POST.get("action")
    if action not in ("add", "correct", "remove"):
        return HttpResponseBadRequest("Choose a valid action.")
    if action != "add" and user.role != UserRole.COMPANY_ADMIN:
        raise PermissionDenied
    entry = DailyIncome.objects.filter(vehicle=vehicle, date=day).first()
    if action == "add" and (entry or vehicle.is_archived):
        messages.error(request, "Income has already been submitted or the vehicle is archived.")
        return redirect(destination)
    if action != "add" and (not entry or request.POST.get("version") != f"{entry.pk}-{entry.revision}"):
        messages.error(request, "This entry changed. Review the current record and try again.")
        return redirect(destination)
    reason = request.POST.get("reason", "").strip()
    if action != "add" and not (1 <= len(reason) <= 250):
        messages.error(request, "Enter a correction reason of up to 250 characters.")
        return redirect(destination)

    previous = entry.amount if entry else None
    currency = entry.currency if entry else company.currency
    amount = None
    if action == "remove":
        if entry.booking_contributions.exists():
            messages.error(request, "Reverse the booking links before removing this income entry.")
            return redirect(destination)
        entry.delete()
    else:
        form = IncomeForm(request.POST)
        if not form.is_valid():
            for errors in form.errors.values():
                for error in errors:
                    messages.error(request, error)
            return redirect(destination)
        amount = form.cleaned_data["amount"]
        if entry:
            if (amount or 0) < entry.linked_amount:
                messages.error(request, "Daily income must cover all linked bookings. Review the links first.")
                return redirect(destination)
            entry.amount = amount
            entry.revision += 1
            entry.save(update_fields=["amount", "revision"])
        else:
            DailyIncome.objects.create(vehicle=vehicle, date=day, amount=amount, currency=currency, created_by=user)
    IncomeChange.objects.create(vehicle=vehicle, date=day, action=action, actor=user, currency=currency,
                                reason=reason if action != "add" else "", previous_amount=previous, new_amount=amount)
    messages.success(request, "Daily income updated.")
    return redirect(destination)
