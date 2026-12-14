from axes.models import AccessFailureLog
from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from employees.models import AttendanceChange, Leave, PayPlan, PayrollAdjustment, PayrollRun, PaymentRecord, company_today
from employees.working_calendar import admin_company
from operations.models import ExpenseChange, IncomeChange, MileageChange
from vehicles.models import Assignment
from .models import UserRole


class ActivityFilterForm(forms.Form):
    date = forms.DateField(label="Recorded on", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    area = forms.ChoiceField(required=False, choices=[
        ("", "All activity"), ("admin", "Administration"), ("login", "Failed sign-ins"),
        ("vehicles", "Vehicle entries"), ("company", "Company transactions"),
        ("assignments", "Assignments"), ("attendance", "Attendance and leave"),
        ("payroll", "Compensation and payroll"),
    ])


def event(when, actor, action, target, details="", link=""):
    if actor is None:
        name = "Unverified"
    elif actor.role == UserRole.PLATFORM_ADMIN:
        name = "Platform administrator"
    else:
        name = actor.username
    return {"when": when, "actor": name, "action": action, "target": target, "details": details, "link": link}


def failed_sign_ins(company, day):
    # A failed login identifies the account attempted, never the person attempting it.
    accounts = dict(company.users.values_list("username", "date_joined"))
    attempts = AccessFailureLog.objects.filter(username__in=accounts, attempt_time__date=day)
    events = []
    for attempt in attempts.only("username", "attempt_time", "locked_out"):
        if attempt.attempt_time >= accounts[attempt.username]:
            action = "Sign-in locked" if attempt.locked_out else "Failed sign-in"
            events.append(event(attempt.attempt_time, None, action, attempt.username))
    return events


def vehicle_entries(company, day):
    events = []
    actions = {"add": "added", "correct": "corrected", "remove": "removed"}
    incomes = IncomeChange.objects.filter(vehicle__company=company, recorded_at__date=day)
    for item in incomes.select_related("vehicle", "actor"):
        link = reverse("operations:income", query={"date": item.date}, fragment=f"record-{item.pk}")
        events.append(event(item.recorded_at, item.actor, "Income " + actions[item.action],
                            item.vehicle.vehicle_code, str(item.date), link))

    expenses = ExpenseChange.objects.filter(expense__vehicle__company=company, recorded_at__date=day)
    for item in expenses.select_related("expense__vehicle", "actor"):
        link = reverse("expenses:list", query={"date": item.expense.date}, fragment=f"record-{item.pk}")
        details = f"{item.expense.date} · Expense #{item.expense_id}"
        events.append(event(item.recorded_at, item.actor, "Expense " + actions[item.action],
                            item.expense.vehicle.vehicle_code, details, link))

    readings = MileageChange.objects.filter(vehicle__company=company, recorded_at__date=day)
    for item in readings.select_related("vehicle", "actor"):
        link = reverse("mileage:list", query={"date": item.date}, fragment=f"record-{item.pk}")
        events.append(event(item.recorded_at, item.actor, "Mileage " + actions[item.action],
                            item.vehicle.vehicle_code, str(item.date), link))
    return events


def company_entries(company, day):
    events = []
    for item in company.transactions.filter(created_at__date=day).select_related("created_by"):
        link = reverse("company_report", query={"month": item.date.strftime("%Y-%m")}, fragment=f"record-{item.pk}")
        action = "Transaction corrected" if item.replaces_id else "Transaction added"
        events.append(event(item.created_at, item.created_by, action, item.get_kind_display(), str(item.date), link))
    removed = company.transactions.filter(removed_at__date=day, replacement__isnull=True)
    for item in removed.select_related("removed_by"):
        link = reverse("company_report", query={"month": item.date.strftime("%Y-%m")}, fragment=f"record-{item.pk}")
        events.append(event(item.removed_at, item.removed_by, "Transaction removed",
                            item.get_kind_display(), str(item.date), link))
    return events


def assignments(company, day):
    events = []
    records = Assignment.objects.filter(vehicle__company=company, employee__company=company).select_related(
        "vehicle", "employee", "started_by", "ended_by"
    )
    for item in records.filter(started_at__date=day):
        link = reverse("vehicles:assignments", args=[item.vehicle_id], fragment=f"record-{item.pk}")
        events.append(event(item.started_at, item.started_by, f"{item.get_role_display()} assigned",
                            item.vehicle.vehicle_code, item.employee.employee_code, link))
    for item in records.filter(ended_at__date=day):
        link = reverse("vehicles:assignments", args=[item.vehicle_id], fragment=f"record-{item.pk}")
        events.append(event(item.ended_at, item.ended_by, f"{item.get_role_display()} unassigned",
                            item.vehicle.vehicle_code, item.employee.employee_code, link))
    return events


def attendance(company, day):
    events = []
    marks = AttendanceChange.objects.filter(employee__company=company, recorded_at__date=day)
    for item in marks.select_related("employee", "actor"):
        link = reverse("employees:attendance", query={"date": item.date}, fragment=f"record-{item.pk}")
        details = f"{item.date} · {item.previous_status} → {item.new_status}"
        events.append(event(item.recorded_at, item.actor, "Attendance changed", item.employee.employee_code, details, link))
    leaves = Leave.objects.filter(employee__company=company).select_related("employee", "approved_by", "cancelled_by")
    for item in leaves.filter(approved_at__date=day):
        link = reverse("employees:leave", fragment=f"record-{item.pk}")
        events.append(event(item.approved_at, item.approved_by, "Leave approved", item.employee.employee_code,
                            f"{item.start_date} to {item.end_date}", link))
    for item in leaves.filter(cancelled_at__date=day):
        link = reverse("employees:leave", fragment=f"record-{item.pk}")
        events.append(event(item.cancelled_at, item.cancelled_by, "Leave cancelled", item.employee.employee_code,
                            f"{item.start_date} to {item.end_date}", link))
    return events


def payroll(company, day):
    events = []
    plans = PayPlan.objects.filter(employee__company=company).select_related("employee", "created_by", "cancelled_by")
    for item in plans.filter(created_at__date=day):
        link = reverse("employees:compensation", args=[item.employee_id], fragment=f"record-{item.pk}")
        events.append(event(item.created_at, item.created_by, "Pay plan saved", item.employee.employee_code,
                            f"Effective {item.effective_from}", link))
    for item in plans.filter(cancelled_at__date=day):
        link = reverse("employees:compensation", args=[item.employee_id], fragment=f"record-{item.pk}")
        events.append(event(item.cancelled_at, item.cancelled_by, "Pay plan cancelled", item.employee.employee_code,
                            f"Effective {item.effective_from}", link))

    adjustments = PayrollAdjustment.objects.filter(employee__company=company, created_at__date=day)
    for item in adjustments.select_related("employee", "created_by"):
        month = item.month_start.strftime("%Y-%m")
        link = reverse("employees:payroll", query={"month": month}, fragment=f"employee-{item.employee_id}")
        events.append(event(item.created_at, item.created_by, "Payroll adjusted", item.employee.employee_code, month, link))
    runs = PayrollRun.objects.filter(closed_month__company=company, finalized_at__date=day)
    for item in runs.select_related("closed_month", "finalized_by"):
        month = item.closed_month.month_start.strftime("%Y-%m")
        link = reverse("employees:payroll", query={"month": month})
        events.append(event(item.finalized_at, item.finalized_by, "Payroll finalized", month, "Month locked", link))
    payments = PaymentRecord.objects.filter(line__run__closed_month__company=company, paid_at__date=day)
    for item in payments.select_related("line__run__closed_month", "paid_by"):
        month = item.line.run.closed_month.month_start.strftime("%Y-%m")
        link = reverse("employees:payroll", query={"month": month}, fragment=f"employee-{item.line.employee_id}")
        events.append(event(item.paid_at, item.paid_by, "Salary marked paid", item.line.employee_label, month, link))
    return events


def daily_activity(company, day, area):
    events = []
    if not area or area == "admin":
        changes = company.audit_events.filter(recorded_at__date=day).select_related("actor")
        for item in changes:
            events.append(event(item.recorded_at, item.actor, item.action, item.target, item.details))
    if not area or area == "login":
        events.extend(failed_sign_ins(company, day))
    if not area or area == "vehicles":
        events.extend(vehicle_entries(company, day))
    if not area or area == "company":
        events.extend(company_entries(company, day))
    if not area or area == "assignments":
        events.extend(assignments(company, day))
    if not area or area == "attendance":
        events.extend(attendance(company, day))
    if not area or area == "payroll":
        events.extend(payroll(company, day))
    events.sort(key=lambda item: item["when"], reverse=True)
    return events


@never_cache
@login_required
@require_GET
def history(request):
    company = admin_company(request)
    today = company_today(company)
    form = ActivityFilterForm({"date": request.GET.get("date", today), "area": request.GET.get("area", "")})
    form.fields["date"].widget.attrs["max"] = today.isoformat()
    context = {"form": form}
    # Group by the local day the change was made, even for a correction to an older entry.
    with timezone.override(company.time_zone):
        if form.is_valid():
            day = form.cleaned_data["date"]
            if day > today:
                form.add_error("date", "Choose today or an earlier date.")
            else:
                events = daily_activity(company, day, form.cleaned_data["area"])
                context.update(day=day, page=Paginator(events, 50).get_page(request.GET.get("page")))
        return render(request, "accounts/activity.html", context)
