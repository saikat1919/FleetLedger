from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from operations.models import ClosedMonth
from .forms import LeaveForm
from .models import Leave, company_today
from .working_calendar import admin_company, count_working_days


def has_closed_month(company, start, end):
    return ClosedMonth.objects.filter(
        company=company, month_start__gte=start.replace(day=1), month_start__lte=end
    ).exists()


def can_change(leave, today):
    return leave.cancelled_at is None and leave.start_date > today and not leave.employee.deactivation_date


def approval_error(leave, previous, schedules, holidays):
    employee = leave.employee
    start = leave.start_date
    end = leave.end_date
    if start < employee.joining_date:
        return "Leave cannot start before the employee joins."
    if has_closed_month(employee.company, start, end):
        return "This leave includes a finalized month."
    if not schedules or start < schedules[-1].effective_from:
        return "Set up the company working calendar before approving leave."
    if not count_working_days(start, end, schedules, holidays):
        return "Choose a range that includes a working day."
    overlaps = employee.leaves.filter(cancelled_at__isnull=True, start_date__lte=end, end_date__gte=start)
    if previous:
        overlaps = overlaps.exclude(pk=previous.pk)
    if overlaps.exists():
        return "This employee already has approved leave in that range."
    if employee.attendance.filter(date__range=(start, end)).exists():
        return "Attendance is already recorded. Correct it on the attendance sheet or choose different dates."


def cancel_approval(leave, user):
    leave.cancelled_by = user
    leave.cancelled_at = timezone.now()
    leave.save(update_fields=["cancelled_by", "cancelled_at"])


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def manage(request, pk=None):
    company = admin_company(request)
    today = company_today(company)
    approvals = Leave.objects.filter(employee__company=company).select_related(
        "employee", "approved_by", "cancelled_by", "replacement"
    ).order_by("-start_date", "-pk")
    previous = None
    if pk is not None:
        previous = get_object_or_404(approvals, pk=pk)
        if not can_change(previous, today) or has_closed_month(company, previous.start_date, previous.end_date):
            messages.error(request, "This leave can no longer be changed.")
            return redirect("employees:leave")

    schedules = list(company.weekly_schedules.order_by("-effective_from"))
    holidays = list(company.holidays.values_list("date", flat=True))
    form = LeaveForm(request.POST if request.method == "POST" else None, company=company, today=today, previous=previous)
    if request.method == "POST" and form.is_valid():
        leave = form.save(commit=False)
        error = approval_error(leave, previous, schedules, holidays)
        if error:
            form.add_error(None, error)
        else:
            if previous:
                cancel_approval(previous, request.user)
                leave.replaces = previous
            leave.approved_by = request.user
            leave.save()
            messages.success(request, "Leave updated." if previous else "Leave approved.")
            return redirect("employees:leave")

    for approval in approvals:
        approval.can_change = can_change(approval, today)
        if approval.cancelled_at:
            continue
        end = approval.end_date
        if approval.employee.deactivation_date:
            end = min(end, approval.employee.deactivation_date - timedelta(days=1))
        approval.working_days = count_working_days(approval.start_date, end, schedules, holidays)
    return render(request, "employees/leave.html", {
        "form": form, "approvals": approvals, "previous": previous, "today": today,
    })


@login_required
@require_POST
@transaction.atomic
def cancel(request, pk):
    company = admin_company(request)
    leave = get_object_or_404(Leave, pk=pk, employee__company=company)
    if can_change(leave, company_today(company)) and not has_closed_month(company, leave.start_date, leave.end_date):
        cancel_approval(leave, request.user)
        messages.success(request, "Leave cancelled.")
    else:
        messages.error(request, "This leave can no longer be cancelled.")
    return redirect("employees:leave")
