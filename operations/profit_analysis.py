from django.db import transaction
from django.urls import reverse

from bookings.models import BookingRevenue
from employees.models import PayrollRun
from .company_finance import summarize_results
from .models import ClosedMonth
from .profit_forms import month_end
from .reports import vehicle_results


def period_report(user, vehicles, vehicle, start, end, today, run):
    company = user.company
    days = (end - start).days + 1
    months = (end.year - start.year) * 12 + end.month - start.month + 1
    closed = ClosedMonth.objects.filter(company=company, month_start__range=(start.replace(day=1), end))
    entries = []
    if not vehicle:
        entries = list(company.transactions.filter(date__range=(start, end), removed_at=None))

    results = vehicle_results(user, vehicles, start, end)
    totals = summarize_results(results, entries, company.currency, run)
    # An empty report's default zero is different from a recorded No Income day.
    has_figures = any(row["totals"] for row in results) or entries or (run and run.lines.exists())
    if not has_figures:
        totals = {}

    pending = BookingRevenue.objects.filter(booking__company=company, vehicle__in=vehicles,
                                            recognition_date__range=(start, end), income__isnull=True).count()
    missing = days * sum(not v.is_archived for v in vehicles)
    no_income = 0
    for row in results:
        for _, record in row["days"]:
            status = record["income_status"]
            if row["vehicle"].is_archived:
                missing += status == "Pending"
            elif status != "Pending":
                missing -= 1
            no_income += status == "No Income"

    query = {"start_date": start, "end_date": end}
    if vehicle:
        query["vehicle"] = vehicle.pk
    company_months = set()
    if not vehicle:
        company_months = {start.replace(day=1), end.replace(day=1)}
        company_months.update(entry.date.replace(day=1) for entry in entries)
    return {
        "start": start, "end": end, "days": days, "partial": end == today,
        "closed": closed.count() == months,
        "totals": totals, "missing": missing, "no_income": no_income, "pending": pending,
        "transactions": reverse("transaction_report", query=query),
        "fuel": reverse("transaction_report", query={**query, "kind": "fuel"}),
        "vehicles": reverse("vehicle_report", query=query), "company_months": sorted(company_months),
    }


def variance(earlier, later, metric):
    labels = {"income": "Vehicle income", "road": "Road expenses", "fuel": "Fuel expenses",
              "garage": "Garage expenses"}
    if metric != "profit":
        labels.update(company_income="Company income", overhead="Overhead expenses")
    if metric == "net_profit":
        labels["payroll"] = "Finalized payroll"
    rows = []
    for key, label in labels.items():
        change = later[key] - earlier[key]
        effect = change if key in ("income", "company_income") or not change else -change
        rows.append({"key": key, "label": label, "earlier": earlier[key], "later": later[key],
                     "change": change, "amount": abs(change), "effect": effect})
    difference = later[metric] - earlier[metric]
    changed = [row for row in rows if row["change"]]
    changed.sort(key=lambda row: abs(row["effect"]), reverse=True)
    return {
        "earlier": earlier[metric], "later": later[metric], "difference": difference,
        "amount": abs(difference), "factors": rows, "changed": changed,
    }


@transaction.atomic
def compare_profit(user, vehicle, ranges, today):
    vehicles = [vehicle] if vehicle else list(user.company.vehicles.all())
    # Include payroll only when both sides have a complete, finalized month.
    runs = {}
    full_months = all(start.day == 1 and end == month_end(start) for start, end in ranges)
    if not vehicle and full_months:
        payroll = PayrollRun.objects.filter(closed_month__company=user.company,
                                            closed_month__month_start__in=[start for start, end in ranges])
        runs = {run.closed_month.month_start: run for run in payroll.select_related("closed_month")}
        if len(runs) != 2:
            runs = {}
    periods = [period_report(user, vehicles, vehicle, start, end, today, runs.get(start)) for start, end in ranges]
    earlier, later = periods
    metric = "profit" if vehicle else "before_payroll"
    basis = "Operating Profit (Before Payroll)" if vehicle else "Before Payroll"
    if not all(p["closed"] for p in periods):
        basis += " (Provisional)"
    elif runs:
        metric, basis = "net_profit", "Net Profit"

    comparisons = {}
    codes = earlier["totals"].keys() & later["totals"].keys()
    for code in sorted(codes):
        comparisons[code] = variance(earlier["totals"][code], later["totals"][code], metric)
    return {
        "vehicle": vehicle, "periods": periods, "basis": basis, "comparisons": comparisons,
        "missing_archive": not vehicle and full_months and not runs and all(p["closed"] for p in periods),
        "incomplete": any(p["missing"] or p["pending"] or p["partial"] for p in periods),
        "unmatched": sorted(earlier["totals"].keys() ^ later["totals"].keys()),
    }
