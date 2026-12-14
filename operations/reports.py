import csv
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts.models import UserRole
from employees.models import company_today
from vehicles.models import Assignment, Vehicle
from .forms import VehicleReportForm
from .mileage_views import previous_readings
from .models import DailyIncome, DailyMileage, Expense
from .views import operating_vehicles


def assignment_dates(assignment, zone, end):
    first = timezone.localdate(assignment.started_at, timezone=zone)
    if assignment.ended_at:
        # An assignment ending at midnight belongs to the previous day.
        last_instant = assignment.ended_at - timedelta(microseconds=1)
        end = min(end, timezone.localdate(last_instant, timezone=zone))
    return first, end


def report_filter(user, vehicles, start, end):
    dates = Q(vehicle__in=vehicles, date__range=(start, end))
    if user.role == UserRole.COMPANY_ADMIN:
        return dates

    zone = ZoneInfo(user.company.time_zone)
    assignments = Assignment.objects.filter(vehicle__in=vehicles, employee__manager_account=user, role="manager")
    allowed = Q(pk__in=[])
    for assignment in assignments:
        first, last = assignment_dates(assignment, zone, end)
        if first <= end and last >= start:
            allowed |= Q(vehicle_id=assignment.vehicle_id, date__range=(first, last))
    return dates & allowed


def empty_amounts():
    return {"income": Decimal("0.00"), "road": Decimal("0.00"), "fuel": Decimal("0.00"), "garage": Decimal("0.00")}


def day_summary():
    return {"amounts": defaultdict(empty_amounts), "income_status": "Pending", "distance": None}


def calculate_profit(amounts):
    amounts["expenses"] = amounts["road"] + amounts["fuel"] + amounts["garage"]
    amounts["profit"] = amounts["income"] - amounts["expenses"]


def financial_days(vehicles, entries):
    days = {vehicle.pk: defaultdict(day_summary) for vehicle in vehicles}
    # Read each ledger separately so multiple expenses never multiply the daily income.
    for income in DailyIncome.objects.filter(entries):
        day = days[income.vehicle_id][income.date]
        day["income_status"] = "No Income" if income.amount is None else "Recorded"
        day["amounts"][income.currency]["income"] += income.amount or 0
    for expense in Expense.objects.filter(entries, removed=False):
        day = days[expense.vehicle_id][expense.date]
        day["amounts"][expense.currency][expense.kind] += expense.amount
    return days


@transaction.atomic
def vehicle_results(user, vehicles, start, end):
    entries = report_filter(user, vehicles, start, end)
    days = financial_days(vehicles, entries)
    mileage = DailyMileage.objects.filter(entries).annotate(
        baseline=Subquery(previous_readings(OuterRef("vehicle_id"), OuterRef("date"))[:1])
    ).select_related("vehicle")
    for entry in mileage:
        baseline = entry.baseline if entry.baseline is not None else entry.vehicle.opening_odometer
        day = days[entry.vehicle_id][entry.date]
        day["distance"] = entry.distance_from(baseline)
        day["no_movement"] = entry.closing_odometer is None

    results = []
    for vehicle in vehicles:
        vehicle_days = days[vehicle.pk]
        if not vehicle_days:
            continue
        totals = defaultdict(empty_amounts)
        distance = None
        for day in vehicle_days.values():
            if day["distance"] is not None:
                distance = (distance or 0) + day["distance"]
            for currency, amounts in day["amounts"].items():
                for field, value in amounts.items():
                    totals[currency][field] += value
                calculate_profit(amounts)
            day["amounts"] = dict(day["amounts"])
        for amounts in totals.values():
            calculate_profit(amounts)
        results.append({
            "vehicle": vehicle, "totals": dict(totals), "distance": distance,
            "days": sorted(vehicle_days.items(), reverse=True),
            "pending_income": sum(day["income_status"] == "Pending" for day in vehicle_days.values()),
        })
    return results


def csv_text(value):
    # Keep user-entered text from being interpreted as a spreadsheet formula.
    if value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def vehicle_csv(results, start, end):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="vehicle-profit-{start}-{end}.csv"'
    writer = csv.writer(response)
    writer.writerow(["Vehicle", "Date", "Currency", "Income status", "Income", "Road", "Fuel", "Garage",
                     "Total expenses", "Operating profit (before payroll)", "Distance (km)", "Mileage status"])
    for result in results:
        code = csv_text(result["vehicle"].vehicle_code)
        for date, day in result["days"]:
            distance = day["distance"]
            mileage_status = "Pending" if distance is None else "Recorded"
            if day.get("no_movement"):
                mileage_status = "No Movement"
            # A day may have mileage alone, or amounts recorded in multiple currencies.
            for currency, amounts in (day["amounts"] or {"": {}}).items():
                income = amounts.get("income") if day["income_status"] != "Pending" else None
                writer.writerow([code, date, currency, day["income_status"], income, amounts.get("road"),
                                 amounts.get("fuel"), amounts.get("garage"), amounts.get("expenses"),
                                 amounts.get("profit"), distance, mileage_status])
                distance = mileage_status = None
    return response


def report_form_and_vehicles(request, form_class):
    user = request.user
    if user.role == UserRole.PLATFORM_ADMIN:
        raise PermissionDenied
    today = company_today(user.company)
    if user.role == UserRole.COMPANY_ADMIN:
        vehicles = Vehicle.objects.filter(company=user.company)
    else:
        vehicles = operating_vehicles(user, today, Q())
    vehicles = vehicles.order_by("vehicle_code")
    defaults = {"start_date": today.replace(day=1), "end_date": today}
    form = form_class(request.GET or defaults, vehicles=vehicles, today=today)
    if form.is_valid() and form.cleaned_data["vehicle"]:
        vehicles = vehicles.filter(pk=form.cleaned_data["vehicle"].pk)
    return form, vehicles


@never_cache
@login_required
@require_GET
def vehicle_report(request):
    form, vehicles = report_form_and_vehicles(request, VehicleReportForm)
    context = {"form": form}
    if form.is_valid():
        start = form.cleaned_data["start_date"]
        end = form.cleaned_data["end_date"]
        results = vehicle_results(request.user, vehicles, start, end)
        if request.GET.get("download") == "csv":
            return vehicle_csv(results, start, end)
        context.update(results=results, start=start, end=end)
    return render(request, "operations/vehicle_report.html", context)
