from django import forms
from django.db import transaction
from django.db.models import Q

from employees.models import company_today
from employees.working_calendar import finalized
from operations.company_finance import summarize_results
from operations.forms import IncomeDateForm
from operations.models import DailyIncome, DailyMileage, Expense
from operations.reports import vehicle_results
from operations.views import operating_vehicles
from vehicles.models import Vehicle
from .models import UserRole


class VehicleFilter(forms.Form):
    vehicle = forms.ModelChoiceField(queryset=Vehicle.objects.none(), required=False, empty_label="All vehicles")


def dashboard_vehicles(user, day):
    # Archived vehicles appear only on dates with records. They never need new entries.
    recorded = (
        Q(pk__in=DailyIncome.objects.filter(date=day).values("vehicle_id"))
        | Q(pk__in=DailyMileage.objects.filter(date=day).values("vehicle_id"))
        | Q(pk__in=Expense.objects.filter(date=day, removed=False).values("vehicle_id"))
    )
    return operating_vehicles(user, day, recorded).order_by("vehicle_code")


@transaction.atomic
def dashboard_context(user, filters):
    today = company_today(user.company)
    date_form = IncomeDateForm({"date": filters.get("date", today)})
    date_form.fields["date"].widget.attrs["max"] = today.isoformat()
    day = today
    if date_form.is_valid():
        if date_form.cleaned_data["date"] > today:
            date_form.add_error("date", "Choose today or an earlier date.")
        else:
            day = date_form.cleaned_data["date"]

    vehicles = dashboard_vehicles(user, day)
    vehicle_form = VehicleFilter(filters)
    vehicle_form.fields["vehicle"].queryset = vehicles
    context = {"today": today, "day": day, "date_form": date_form, "vehicle_form": vehicle_form}
    if date_form.errors or not vehicle_form.is_valid():
        return context

    selected = vehicle_form.cleaned_data["vehicle"]
    if selected:
        vehicles = vehicles.filter(pk=selected.pk)
    closed = finalized(user.company, day)
    results = vehicle_results(user, vehicles, day, day)
    records = {}
    for result in results:
        days = dict(result["days"])
        records[result["vehicle"].pk] = days[day]
    rows = []
    distance = 0
    active = 0
    missing_income = 0
    missing_mileage = 0
    for vehicle in vehicles:
        record = records.get(vehicle.pk, {})
        income_status = record.get("income_status", "Pending")
        km = record.get("distance")
        if km is not None:
            distance += km
        if not vehicle.is_archived and not closed:
            active += 1
            if income_status == "Pending":
                missing_income += 1
            if km is None:
                missing_mileage += 1
        rows.append({
            "vehicle": vehicle, "amounts": record.get("amounts", {}), "income_status": income_status,
            "distance": km, "no_movement": record.get("no_movement", False),
        })

    company_view = user.role == UserRole.COMPANY_ADMIN and not selected
    entries = user.company.transactions.filter(date=day, removed_at__isnull=True) if company_view else []
    context.update(
        rows=rows, selected=selected, closed=closed, company_view=company_view,
        totals=summarize_results(results, entries, user.company.currency),
        distance=distance, active=active, missing_income=missing_income, missing_mileage=missing_mileage,
        income_count=active - missing_income, mileage_count=active - missing_mileage,
    )
    return context
