from datetime import datetime, time
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.models import Company, UserRole
from vehicles.models import Assignment
from .models import Attendance, AttendanceChange, Employee, Leave, company_today
from .working_calendar import CalendarDateForm, calendar_day, finalized


def assigned_drivers(user, today):
    start = datetime.combine(today, time.min, tzinfo=ZoneInfo(user.company.time_zone))
    assignments = Assignment.objects.filter(
        vehicle__company=user.company, employee__company=user.company, started_at__lte=timezone.now()
    ).filter(Q(ended_at__isnull=True) | Q(ended_at__gt=start)).select_related("employee", "vehicle")

    managers = {}
    for assignment in assignments:
        if assignment.role == Employee.Role.MANAGER:
            managers.setdefault(assignment.vehicle_id, []).append(assignment)

    current = set()
    transferred = set()
    for driver in assignments:
        if driver.role != Employee.Role.DRIVER:
            continue
        for manager in managers.get(driver.vehicle_id, []):
            # Count only periods when both people were assigned to the same vehicle.
            if driver.ended_at and driver.ended_at <= manager.started_at:
                continue
            if manager.ended_at and manager.ended_at <= driver.started_at:
                continue
            if manager.employee.manager_account_id != user.pk:
                transferred.add(driver.employee_id)
            elif not driver.ended_at and not manager.ended_at and not driver.vehicle.is_archived:
                current.add(driver.employee_id)
    return current - transferred


def attendance_status(entry, day_type, day, today, leave_type=None):
    if day_type != "Working day":
        if entry and entry.status == Attendance.Status.PRESENT:
            return entry.status
        return day_type
    if entry:
        return entry.status
    if leave_type:
        return leave_type
    # Missing work marks become absences at local midnight, even when the server was offline.
    return "Absent" if day < today else "Pending"


def status_choices(user, day_type, status):
    if day_type != "Working day":
        return [day_type, Attendance.Status.PRESENT]
    if user.role == UserRole.COMPANY_ADMIN:
        return Attendance.Status.values
    if status in (Attendance.Status.PAID_LEAVE, Attendance.Status.UNPAID_LEAVE):
        return []
    return [Attendance.Status.PRESENT, Attendance.Status.ABSENT]


def attendance_rows(user, day, today, day_type):
    employees = Employee.objects.filter(company=user.company, joining_date__lte=day)
    # Keep marks made before deactivation, without generating new absences for inactive staff.
    employees = employees.filter(
        Q(deactivation_date__isnull=True) | Q(deactivation_date__gt=day)
        | Q(deactivation_date=day, attendance__date=day)
    ).distinct()
    if user.role == UserRole.MANAGER:
        employees = employees.filter(role=Employee.Role.DRIVER, pk__in=assigned_drivers(user, today))

    entries = Attendance.objects.filter(date=day, employee__in=employees)
    marks = {entry.employee_id: entry for entry in entries}
    leave_types = dict(Leave.objects.filter(
        employee__in=employees, start_date__lte=day, end_date__gte=day, cancelled_at__isnull=True
    ).values_list("employee_id", "leave_type"))
    rows = {}
    for employee in employees.order_by("name", "employee_code"):
        entry = marks.get(employee.pk)
        status = attendance_status(entry, day_type, day, today, leave_types.get(employee.pk))
        version = f"{entry.pk}-{entry.revision}" if entry else "new"
        rows[str(employee.pk)] = {
            "employee": employee, "entry": entry, "status": status,
            "choices": status_choices(user, day_type, status),
            "version": f"{version}-{day_type}-{status}",
        }
    return rows


def save_sheet(request, day, rows):
    destination = reverse("employees:attendance", query={"date": day.isoformat()})
    changes = []
    for key, status in request.POST.items():
        if not key.startswith("status_"):
            continue
        employee_id = key.removeprefix("status_")
        row = rows.get(employee_id)
        if not row or not row["choices"]:
            raise PermissionDenied
        if request.POST.get(f"version_{employee_id}") != row["version"]:
            messages.error(request, "Attendance changed. Review the updated sheet and try again.")
            return redirect(destination)
        if status == row["status"]:
            continue
        if status not in row["choices"]:
            return HttpResponseBadRequest("Choose an available attendance status.")
        changes.append((row, status))

    for row, status in changes:
        employee = row["employee"]
        entry = row["entry"]
        if status in ("Day Off", "Company Holiday"):
            # The company calendar supplies the status again when a work mark is removed.
            entry.delete()
        elif entry:
            entry.status = status
            entry.revision += 1
            entry.save(update_fields=["status", "revision"])
        else:
            Attendance.objects.create(employee=employee, date=day, status=status)
        AttendanceChange.objects.create(
            employee=employee, date=day, actor=request.user, previous_status=row["status"], new_status=status
        )
    messages.success(request, "Attendance saved." if changes else "No attendance changes.")
    return redirect(destination)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def sheet(request):
    user = request.user
    if user.role not in (UserRole.COMPANY_ADMIN, UserRole.MANAGER):
        raise PermissionDenied
    company = user.company
    if request.method == "POST":
        company = Company.objects.select_for_update().get(pk=user.company_id)
    today = company_today(company)
    data = request.GET if "date" in request.GET else {"date": today}
    date_form = CalendarDateForm(request.POST if request.method == "POST" else data)
    if not date_form.is_valid():
        return HttpResponseBadRequest("Choose a valid date.")
    day = date_form.cleaned_data["date"]
    if day > today or (user.role == UserRole.MANAGER and day != today):
        raise PermissionDenied

    day_type = calendar_day(company, day, include_holiday_name=False)
    closed = finalized(company, day)
    rows = {}
    if day_type != "Schedule not configured":
        rows = attendance_rows(user, day, today, day_type)
    if request.method == "POST":
        if closed or not rows:
            raise PermissionDenied
        return save_sheet(request, day, rows)

    context = {
        "date_form": date_form, "day": day, "today": today, "day_type": day_type,
        "closed": closed, "rows": rows.values(), "can_save": not closed and any(row["choices"] for row in rows.values()),
    }
    if user.role == UserRole.COMPANY_ADMIN:
        context["changes"] = AttendanceChange.objects.filter(
            employee__company=company, date=day
        ).select_related("employee", "actor").order_by("-pk")
    return render(request, "employees/attendance.html", context)
