import csv

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .forms import TransactionReportForm
from .models import DailyIncome, Expense
from .reports import csv_text, report_filter, report_form_and_vehicles


def transaction_row(entry, label, category="", details=""):
    return {
        "date": entry.date,
        "vehicle": entry.vehicle.vehicle_code,
        "type": label,
        "category": category,
        "details": details,
        "amount": entry.amount,
        "currency": entry.currency,
        "creator": entry.created_by.username,
    }


def transaction_rows(entries, kind):
    rows = []
    if not kind or kind == "income":
        # No Income is a daily status, not a monetary transaction.
        incomes = DailyIncome.objects.filter(entries, amount__isnull=False)
        for income in incomes.select_related("vehicle", "created_by"):
            rows.append(transaction_row(income, "Vehicle income"))

    if kind != "income":
        expenses = Expense.objects.filter(entries, removed=False)
        if kind:
            expenses = expenses.filter(kind=kind)
        for expense in expenses.select_related("vehicle", "created_by").order_by("pk"):
            rows.append(transaction_row(expense, expense.get_kind_display(), expense.category, expense.details))

    rows.sort(key=lambda row: (row["date"], row["vehicle"]), reverse=True)
    return rows


def transaction_csv(rows, start, end):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="vehicle-transactions-{start}-{end}.csv"'
    writer = csv.writer(response)
    writer.writerow(["Date", "Vehicle", "Type", "Category", "Details", "Amount", "Currency", "Created by"])
    for row in rows:
        writer.writerow([
            row["date"], csv_text(row["vehicle"]), row["type"], csv_text(row["category"]),
            csv_text(row["details"]), row["amount"], row["currency"], csv_text(row["creator"]),
        ])
    return response


@never_cache
@login_required
@require_GET
@transaction.atomic
def transaction_report(request):
    form, vehicles = report_form_and_vehicles(request, TransactionReportForm)
    context = {"form": form}
    if form.is_valid():
        start = form.cleaned_data["start_date"]
        end = form.cleaned_data["end_date"]
        entries = report_filter(request.user, vehicles, start, end)
        rows = transaction_rows(entries, form.cleaned_data["kind"])
        if request.GET.get("download") == "csv":
            return transaction_csv(rows, start, end)
        page = Paginator(rows, 50).get_page(request.GET.get("page"))
        context.update(rows=page, start=start, end=end)
    return render(request, "operations/transaction_report.html", context)
