import csv
from calendar import monthrange
from collections import defaultdict
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.forms.models import model_to_dict
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from employees.forms import PayrollMonthForm
from employees.models import PayrollRun, company_today
from employees.payroll import monthly_payroll
from employees.working_calendar import admin_company, finalized
from vehicles.models import Vehicle
from .forms import CompanyTransactionForm, IncomeDateForm
from .models import CompanyTransaction
from .reports import calculate_profit, empty_amounts, vehicle_results


def report_url(day):
    return reverse("company_report", query={"month": day.strftime("%Y-%m")})


def company_amounts():
    amounts = empty_amounts()
    amounts.update(company_income=Decimal("0.00"), overhead=Decimal("0.00"), payroll=Decimal("0.00"))
    return amounts


def summarize_results(results, entries, currency, run=None):
    totals = defaultdict(company_amounts)
    for result in results:
        for code, amounts in result["totals"].items():
            for field in ["income", "road", "fuel", "garage"]:
                totals[code][field] += amounts[field]
    for entry in entries:
        if entry.removed_at:
            continue
        if entry.kind == CompanyTransaction.Kind.INCOME:
            totals[entry.currency]["company_income"] += entry.amount
        else:
            totals[entry.currency]["overhead"] += entry.amount

    if run:
        # The finalized salary is recognized once, regardless of when it is paid.
        for line in run.lines.all():
            totals[line.currency]["payroll"] += line.payable
    if not totals:
        totals[currency] = company_amounts()
    for amounts in totals.values():
        calculate_profit(amounts)
        amounts["before_payroll"] = amounts["profit"] + amounts["company_income"] - amounts["overhead"]
        if run:
            amounts["net_profit"] = amounts["before_payroll"] - amounts["payroll"]
    return dict(totals)


def monthly_summary(user, start, today):
    company = user.company
    end = min(today, start.replace(day=monthrange(start.year, start.month)[1]))
    vehicles = Vehicle.objects.filter(company=company).order_by("vehicle_code")
    results = vehicle_results(user, vehicles, start, end)
    entries = company.transactions.filter(date__range=(start, end)).select_related(
        "created_by", "removed_by", "replacement"
    ).order_by("-date", "-pk")
    closed = finalized(company, start)
    run = None
    estimate = None
    if closed:
        run = PayrollRun.objects.filter(closed_month__company=company, closed_month__month_start=start).first()
    else:
        estimate = monthly_payroll(company, start, today)
    totals = summarize_results(results, entries, company.currency, run)
    return {
        "start": start, "end": end, "entries": entries, "results": results, "totals": totals,
        "closed": closed, "run": run, "estimate": estimate,
        "pending_income": sum(result["pending_income"] for result in results),
    }


def company_csv(summary, download):
    month = summary["start"].strftime("%Y-%m")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="company-{download}-{month}.csv"'
    writer = csv.writer(response)
    if download == "transactions":
        writer.writerow(["Date", "Type", "Details", "Amount", "Currency"])
        for entry in summary["entries"]:
            if entry.removed_at:
                continue
            details = entry.details
            if details.lstrip().startswith(("=", "+", "-", "@")):
                details = "'" + details
            writer.writerow([entry.date, entry.get_kind_display(), details, entry.amount, entry.currency])
        return response

    writer.writerow(["Month", "Through", "Status", "Currency", "Vehicle income", "Road", "Fuel", "Garage",
                     "Vehicle operating profit", "Company income", "Overhead", "Profit before payroll",
                     "Finalized payroll", "Net profit"])
    status = "Provisional" if not summary["closed"] else "Finalized"
    if summary["closed"] and not summary["run"]:
        status = "Locked without payroll"
    for currency, amounts in summary["totals"].items():
        writer.writerow([month, summary["end"], status, currency, amounts["income"], amounts["road"],
                         amounts["fuel"], amounts["garage"], amounts["profit"], amounts["company_income"],
                         amounts["overhead"], amounts["before_payroll"],
                         amounts["payroll"] if summary["run"] else None, amounts.get("net_profit")])
    return response


@never_cache
@login_required
@require_GET
@transaction.atomic
def report(request):
    company = admin_company(request)
    today = company_today(company)
    form = PayrollMonthForm({"month": request.GET.get("month", today.strftime("%Y-%m"))})
    form.fields["month"].widget.attrs["max"] = today.strftime("%Y-%m")
    context = {"form": form}
    if form.is_valid():
        start = form.cleaned_data["month"]
        if start > today:
            form.add_error("month", "Choose the current month or an earlier month.")
        else:
            context.update(monthly_summary(request.user, start, today))
            download = request.GET.get("download")
            if download in ("summary", "transactions"):
                return company_csv(context, download)
    return render(request, "operations/company_report.html", context)


def save_entry(request, company, form, original, today, reason):
    action = request.POST.get("action")
    if action not in ("save", "remove") or (action == "remove" and not original):
        return HttpResponseBadRequest("Choose a valid transaction action.")
    if original and not 1 <= len(reason) <= 250:
        form.add_error(None, "Enter a reason of up to 250 characters.")
        return
    if action == "save":
        if not form.is_valid():
            return
        day = form.cleaned_data["date"]
        if day > today or finalized(company, day):
            form.add_error("date", "Choose today or an earlier date in an open month.")
            return
        if company.transactions.filter(submission_id=form.cleaned_data["submission_id"]).exists():
            messages.info(request, "This transaction was already submitted.")
            return redirect(report_url(day))

    # Retain the original entry so the reason and both amounts are available for review.
    if original:
        original.removed_by = request.user
        original.removed_at = timezone.now()
        original.reason = reason
        original.save(update_fields=["removed_by", "removed_at", "reason"])
    if action == "remove":
        messages.success(request, "Company transaction removed.")
        return redirect(report_url(original.date))

    saved = company.transactions.create(
        **form.cleaned_data, currency=original.currency if original else company.currency,
        created_by=request.user, replaces=original,
    )
    messages.success(request, "Company transaction saved.")
    return redirect(report_url(saved.date))


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def entry(request, pk=None):
    company = admin_company(request)
    today = company_today(company)
    original = None
    day = today
    if pk is not None:
        original = get_object_or_404(company.transactions, pk=pk)
        day = original.date
        if original.removed_at or finalized(company, day):
            messages.error(request, "This transaction was already changed or the month is finalized.")
            return redirect(report_url(day))
    elif "date" in request.GET:
        date_form = IncomeDateForm(request.GET)
        if date_form.is_valid():
            day = min(today, date_form.cleaned_data["date"])

    currency = original.currency if original else company.currency
    initial = model_to_dict(original, fields=CompanyTransactionForm.Meta.fields) if original else {"date": day}
    form = CompanyTransactionForm(request.POST if request.method == "POST" else None, initial=initial)
    form.fields["date"].widget.attrs["max"] = today.isoformat()
    form.fields["amount"].label = f"Amount ({currency})"
    reason = request.POST.get("reason", "").strip()
    if request.method == "POST":
        response = save_entry(request, company, form, original, today, reason)
        if response:
            return response
    return render(request, "operations/company_entry.html", {
        "form": form, "original": original, "reason": reason, "back": report_url(day),
    })
