import json
from calendar import monthrange
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Prefetch, Q
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from bookings.models import BookingRevenue
from bookings.revenue import unresolved_bookings
from operations.models import ClosedMonth, DailyIncome, DailyMileage, Expense
from operations.reports import assignment_dates, financial_days
from vehicles.models import Assignment, Vehicle
from .attendance import attendance_status
from .forms import PayrollAdjustmentForm, PayrollMonthForm
from .models import Attendance, Employee, Leave, PaymentRecord, PayrollAdjustment, PayrollLine, PayrollRun, company_today
from .working_calendar import admin_company, finalized, scheduled_day


def money(amount):
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def month_calendar(company, start, end):
    schedules = list(company.weekly_schedules.filter(effective_from__lte=end).order_by("-effective_from"))
    holidays = set(company.holidays.filter(date__range=(start, end)).values_list("date", flat=True))
    days = {}
    for offset in range(end.day):
        day = start + timedelta(days=offset)
        schedule = next((item for item in schedules if item.effective_from <= day), None)
        days[day] = "Company Holiday" if day in holidays else scheduled_day(day, schedule)
    return days


def attendance_summary(employee, calendar, today):
    marks = {entry.date: entry for entry in employee.month_marks}
    counts = Counter()
    payable_days = 0
    for day, day_type in calendar.items():
        if day < employee.joining_date or day > today:
            continue
        if employee.deactivation_date and day >= employee.deactivation_date:
            if day > employee.deactivation_date or day not in marks:
                continue
        leave_type = None
        for leave in employee.month_leaves:
            if leave.start_date <= day <= leave.end_date:
                leave_type = leave.leave_type
                break
        status = attendance_status(marks.get(day), day_type, day, today, leave_type)
        counts[status] += 1
        if day_type == "Working day" and status in (Attendance.Status.PRESENT, Attendance.Status.PAID_LEAVE):
            payable_days += 1
    return dict(counts), payable_days


def assigned_earnings(company, start, through):
    vehicles = Vehicle.objects.filter(company=company).order_by("pk")
    records = financial_days(vehicles, Q(vehicle__company=company, date__range=(start, through)))
    zone = ZoneInfo(company.time_zone)
    first = datetime.combine(start, time.min, tzinfo=zone)
    after = datetime.combine(through + timedelta(days=1), time.min, tzinfo=zone)
    assignments = Assignment.objects.filter(
        vehicle__company=company, employee__company=company, started_at__lt=after
    ).filter(Q(ended_at__isnull=True) | Q(ended_at__gt=first)).select_related("employee").order_by("started_at", "pk")

    # A vehicle has only one income total per day. Credit each role once, to its last assignee.
    owners = {}
    handovers = set()
    for assignment in assignments:
        if assignment.ended_at == assignment.started_at:
            continue
        first_day, last_day = assignment_dates(assignment, zone, through)
        for day in records[assignment.vehicle_id]:
            if first_day <= day <= last_day:
                key = (assignment.vehicle_id, day, assignment.role)
                if key in owners and owners[key] != assignment.employee:
                    handovers.add(key)
                owners[key] = assignment.employee

    earnings = defaultdict(list)
    handover_notes = []
    for vehicle in vehicles:
        for day, record in sorted(records[vehicle.pk].items()):
            for role in Employee.Role.values:
                key = (vehicle.pk, day, role)
                if key not in owners:
                    continue
                employee = owners[key]
                earnings[employee.pk].append((day, vehicle, record))
                if key in handovers and record["income_status"] == "Recorded":
                    handover_notes.append(f"{vehicle} · {day} · {employee.get_role_display()} · {employee}")
    return earnings, handover_notes


def commission_summary(employee, plan, earnings):
    details = []
    total = Decimal("0.00")
    warnings = []
    for day, vehicle, record in earnings:
        if day < employee.joining_date or (employee.deactivation_date and day > employee.deactivation_date):
            continue
        if record["income_status"] == "Pending":
            warnings.append(f"Income for {vehicle} is pending on {day}.")
            continue
        if record["income_status"] == "No Income":
            continue

        driver = employee.role == Employee.Role.DRIVER
        for currency, amounts in record["amounts"].items():
            if currency != plan.currency and (amounts["income"] or amounts["road"] or (driver and amounts["fuel"])):
                warnings.append(f"Review {currency} entries for {vehicle} on {day} against the {plan.currency} pay plan.")
                return None, details, warnings
        amounts = record["amounts"][plan.currency]
        base = amounts["income"] - amounts["road"]
        if driver:
            base -= amounts["fuel"]
        base = max(Decimal("0.00"), base)
        commission = money(base * plan.commission_percent / 100)
        total += commission
        details.append({"day": day.isoformat(), "vehicle": vehicle.vehicle_code, "base": base, "commission": commission})
    return total, details, warnings


def monthly_payroll(company, start, today):
    month_end = start.replace(day=monthrange(start.year, start.month)[1])
    through = min(month_end, today)
    calendar = month_calendar(company, start, month_end)
    working_days = list(calendar.values()).count("Working day")
    earnings, handovers = assigned_earnings(company, start, through)
    employees = company.employees.filter(joining_date__lte=through).filter(
        Q(deactivation_date__isnull=True) | Q(deactivation_date__gte=start)
    ).order_by("name", "employee_code")
    marks = Attendance.objects.filter(date__range=(start, through))
    leaves = Leave.objects.filter(cancelled_at__isnull=True, start_date__lte=through, end_date__gte=start)
    adjustments = PayrollAdjustment.objects.filter(month_start=start).select_related("created_by").order_by("-pk")
    employees = employees.prefetch_related(
        Prefetch("attendance", queryset=marks, to_attr="month_marks"),
        Prefetch("leaves", queryset=leaves, to_attr="month_leaves"),
        Prefetch("payroll_adjustments", queryset=adjustments, to_attr="month_adjustments"),
    )
    lines = []
    totals = defaultdict(Decimal)
    for employee in employees:
        counts, payable_days = attendance_summary(employee, calendar, today)
        # The initial plan starts on joining. All subsequent changes start on a month's first day.
        plan = employee.compensation_on(max(start, employee.joining_date))
        line = {"employee": employee, "counts": counts, "payable_days": payable_days, "plan": plan}
        lines.append(line)
        if not plan:
            continue
        fixed = Decimal("0.00")
        if plan.monthly_salary:
            fixed = money(plan.monthly_salary * payable_days / working_days) if working_days else None
        commission = Decimal("0.00")
        if plan.commission_percent:
            commission, details, warnings = commission_summary(employee, plan, earnings[employee.pk])
            commission_days = {row["day"] for row in details if row["commission"] > 0}
            line.update(details=details, warnings=warnings, commission_days=len(commission_days))
        adjustment_total = sum((item.amount for item in employee.month_adjustments), Decimal("0.00"))
        line.update(fixed=fixed, commission=commission, adjustment_total=adjustment_total)
        if any(item.currency != plan.currency for item in employee.month_adjustments):
            line["currency_conflict"] = True
            continue
        if fixed is None or commission is None:
            continue
        balance = fixed + commission + adjustment_total
        line["balance"] = balance
        if balance < 0:
            # A correction to attendance or income can reduce earnings after a deduction.
            line["shortfall"] = -balance
            continue
        line["payable"] = balance
        totals[plan.currency] += balance

    return {
        "unresolved_bookings": unresolved_bookings(company, start),
        "start": start, "through": through, "working_days": working_days, "lines": lines,
        "totals": dict(totals), "incomplete": any("payable" not in line for line in lines),
        "missing_calendar": "Schedule not configured" in calendar.values(),
        "handovers": handovers,
    }


def save_adjustment(request, line, start):
    form = line["adjustment_form"]
    if not form.is_valid():
        return False
    data = form.cleaned_data
    employee = line["employee"]
    if employee.payroll_adjustments.filter(submission_id=data["submission_id"]).exists():
        messages.info(request, "This form was already submitted. Check the adjustment history.")
        return True
    amount = data["amount"]
    if data["kind"] == "deduction":
        amount = -amount
        if line["balance"] + amount < 0:
            form.add_error("amount", "The deduction would leave this employee with negative pay.")
            return False
    employee.payroll_adjustments.create(
        month_start=start, amount=amount, currency=line["plan"].currency, reason=data["reason"],
        created_by=request.user, submission_id=data["submission_id"],
    )
    messages.success(request, f"Adjustment recorded for {employee.name}.")
    return True


def entry_versions(entries):
    return list(entries.order_by("pk").values_list("pk", "revision"))


def payroll_snapshot(company, payroll):
    rows = []
    adjustment_ids = []
    for line in payroll["lines"]:
        employee = line["employee"]
        plan = line["plan"]
        adjustment_ids.extend(item.pk for item in employee.month_adjustments)
        rows.append({
            "employee_id": employee.pk, "employee_label": str(employee), "role": employee.role,
            "pay_type": plan.pay_type, "currency": plan.currency, "monthly_salary": plan.monthly_salary,
            "commission_percent": plan.commission_percent, "payable_days": line["payable_days"],
            "commission_days": line.get("commission_days", 0), "counts": line["counts"],
            "details": line.get("details", []), "warnings": line.get("warnings", []),
            "fixed": line["fixed"], "commission": line["commission"],
            "adjustment_total": line["adjustment_total"], "payable": line["payable"],
        })
    # The lock covers the whole month, including changes that don't affect anyone's pay.
    dates = (payroll["start"], payroll["through"])
    vehicle_entries = Q(vehicle__company=company, date__range=dates)
    income = entry_versions(DailyIncome.objects.filter(vehicle_entries))
    expenses = entry_versions(Expense.objects.filter(vehicle_entries, removed=False))
    mileage = entry_versions(DailyMileage.objects.filter(vehicle_entries))
    attendance = entry_versions(Attendance.objects.filter(employee__company=company, date__range=dates))
    # Corrections replace company transactions, so their active IDs are sufficient.
    transactions = company.transactions.filter(date__range=dates, removed_at__isnull=True)
    transaction_ids = list(transactions.order_by("pk").values_list("pk", flat=True))
    review = [company.pk, payroll["start"], payroll["working_days"], payroll["missing_calendar"],
              payroll["handovers"], rows, adjustment_ids, transaction_ids, income, expenses, mileage, attendance,
              payroll["unresolved_bookings"]]
    version = signing.Signer().signature(json.dumps(review, cls=DjangoJSONEncoder, sort_keys=True))
    return rows, version


def archived_payroll(request, run, context):
    start = run.closed_month.month_start
    adjustments = PayrollAdjustment.objects.filter(month_start=start).select_related("created_by").order_by("-pk")
    lines = run.lines.select_related("payment__paid_by", "employee").prefetch_related(
        Prefetch("employee__payroll_adjustments", queryset=adjustments, to_attr="month_adjustments")
    ).order_by("pk")
    totals = defaultdict(Decimal)
    for line in lines:
        totals[line.currency] += line.payable
    context.update(run=run, start=start, lines=lines, totals=dict(totals), working_days=run.working_days,
                   missing_calendar=run.missing_calendar, handovers=run.handovers)
    return render(request, "employees/payroll.html", context)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def preview(request):
    company = admin_company(request)
    today = company_today(company)
    data = request.GET or {"month": today.strftime("%Y-%m")}
    form = PayrollMonthForm(request.POST if request.method == "POST" else data)
    form.fields["month"].widget.attrs["max"] = today.strftime("%Y-%m")
    history = PayrollRun.objects.filter(closed_month__company=company).order_by("-closed_month__month_start")
    context = {"form": form, "history": history.values_list("closed_month__month_start", flat=True)}
    if form.is_valid():
        start = form.cleaned_data["month"]
        if start > today:
            form.add_error("month", "Choose the current month or an earlier month.")
        elif finalized(company, start):
            if request.method == "GET":
                run = history.select_related("closed_month", "finalized_by").filter(closed_month__month_start=start).first()
                if run:
                    return archived_payroll(request, run, context)
            form.add_error("month", "This month is finalized. Live estimates are available for open months only.")
    if form.errors:
        return render(request, "employees/payroll.html", context)

    context.update(monthly_payroll(company, start, today))
    context["completed"] = start < today.replace(day=1)
    if context["completed"] and context["lines"] and not context["incomplete"]:
        _, context["version"] = payroll_snapshot(company, context)
    selected = None
    for line in context["lines"]:
        if "balance" not in line:
            continue
        employee_id = line["employee"].pk
        submitted = request.POST.get("employee") == str(employee_id)
        line["adjustment_form"] = PayrollAdjustmentForm(
            request.POST if submitted else None, auto_id=f"adjustment_{employee_id}_%s"
        )
        if submitted:
            selected = line

    if request.method == "POST":
        if selected is None:
            raise Http404("Employee unavailable for payroll adjustments.")
        if save_adjustment(request, selected, start):
            destination = reverse("employees:payroll", query={"month": start.strftime("%Y-%m")},
                                  fragment=f"employee-{selected['employee'].pk}")
            return redirect(destination)
    return render(request, "employees/payroll.html", context)


@login_required
@require_POST
@transaction.atomic
def finalize(request):
    company = admin_company(request)
    form = PayrollMonthForm(request.POST)
    if not form.is_valid() or request.POST.get("confirm") != "yes":
        return HttpResponseBadRequest("Review the payroll month and confirm permanent finalization.")
    start = form.cleaned_data["month"]
    today = company_today(company)
    destination = reverse("employees:payroll", query={"month": start.strftime("%Y-%m")})
    if start >= today.replace(day=1):
        messages.error(request, "Only completed months can be finalized.")
        return redirect(destination)
    if finalized(company, start):
        messages.info(request, "This month is already finalized.")
        return redirect(destination)

    payroll = monthly_payroll(company, start, today)
    if not payroll["lines"] or payroll["incomplete"]:
        messages.error(request, "Review employee pay before finalizing this month.")
        return redirect(destination)
    rows, version = payroll_snapshot(company, payroll)
    if request.POST.get("version") != version:
        messages.error(request, "Payroll changed or a monthly entry was updated. Review the month before confirming.")
        return redirect(destination)

    unresolved = payroll["unresolved_bookings"]
    reason = request.POST.get("booking_reason", "").strip() if unresolved else ""
    if unresolved and (request.POST.get("review_bookings") != "yes" or not 1 <= len(reason) <= 250):
        messages.error(request, "Review the unresolved bookings and give a reason before finalizing.")
        return redirect(destination)

    closed_month = ClosedMonth.objects.create(company=company, month_start=start)
    if unresolved:
        BookingRevenue.objects.filter(
            booking__company=company, recognition_date__range=(start, payroll["through"]), income=None,
        ).update(exception="The delivery month is finalized.")
    run = PayrollRun.objects.create(
        closed_month=closed_month, finalized_by=request.user, working_days=payroll["working_days"],
        missing_calendar=payroll["missing_calendar"], handovers=payroll["handovers"],
        unresolved_bookings=unresolved, booking_review_reason=reason,
    )
    for row in rows:
        run.lines.create(**row)
    messages.success(request, "Payroll finalized and the month permanently locked.")
    return redirect(destination)


@login_required
@require_POST
@transaction.atomic
def mark_paid(request, pk):
    company = admin_company(request)
    line = get_object_or_404(PayrollLine, pk=pk, run__closed_month__company=company)
    if request.POST.get("confirm") != "yes" or "amount" in request.POST or line.payable <= 0:
        return HttpResponseBadRequest("Confirm that the full salary has been paid.")
    _, created = PaymentRecord.objects.get_or_create(
        line=line, defaults={"amount": line.payable, "paid_by": request.user}
    )
    if created:
        messages.success(request, f"Full payment recorded for {line.employee_label}.")
    else:
        messages.info(request, "This salary was already marked paid.")
    month = line.run.closed_month.month_start.strftime("%Y-%m")
    return redirect(reverse("employees:payroll", query={"month": month}, fragment=f"employee-{line.employee_id}"))
