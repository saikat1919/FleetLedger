import re
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db.models import Q
from django.utils import timezone

from employees.models import Employee, company_today
from vehicles.models import Assignment
from .models import BookingReservation


def capacity_kg(capacity):
    match = re.fullmatch(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*(kgs?|kilograms?|t|tonnes?|metric tons?)",
                         capacity.strip().lower())
    if not match:
        return Decimal("0")
    weight = Decimal(match.group(1).replace(",", ""))
    if not match.group(2).startswith("k"):
        weight *= 1000
    return weight


def vehicle_choices(company):
    assignments = Assignment.objects.filter(
        vehicle__company=company, vehicle__is_archived=False, ended_at=None, started_at__lte=timezone.now(),
        employee__company=company, employee__deactivation_date=None, employee__joining_date__lte=company_today(company),
    ).select_related("employee", "vehicle", "employee__manager_account").order_by("vehicle__vehicle_code")

    drivers = {}
    managers = {}
    for assignment in assignments:
        employee = assignment.employee
        if employee.role != assignment.role:
            continue
        if employee.role == Employee.Role.DRIVER:
            drivers[assignment.vehicle_id] = assignment
        else:
            account = employee.manager_account
            if account and account.is_active and account.company_id == company.pk and account.role == "manager":
                managers[assignment.vehicle_id] = assignment

    choices = {}
    for vehicle_id, driver in drivers.items():
        manager = managers.get(vehicle_id)
        if manager:
            # A reassignment while the form is open invalidates the old selection.
            key = f"{vehicle_id}-{driver.pk}-{manager.pk}"
            choices[key] = (driver.vehicle, driver.employee, manager.employee)
    return choices


def driver_on_leave(driver, start, end, zone):
    # A trip ending exactly at midnight does not use the following day.
    first_day = timezone.localdate(start, zone)
    last_day = timezone.localdate(end - timedelta(microseconds=1), zone)
    return driver.leaves.filter(cancelled_at=None, start_date__lte=last_day, end_date__gte=first_day).exists()


def reservation_end(delivery_end, turnaround_minutes):
    return delivery_end.astimezone(UTC) + timedelta(minutes=turnaround_minutes)


def conflicting_reservations(company, resource, start, end):
    # An overdue trip still holds its resources until it is released.
    return BookingReservation.objects.filter(
        resource, Q(ends_at__gt=start) | Q(expected_end__gt=start) | Q(ends_at__lte=timezone.now()),
        booking__company=company, released_at=None, starts_at__lt=end,
    )


def pickup_window(company, vehicle, driver, day):
    """Suggest a pickup only. The quote checks the full trip and turnaround."""
    zone = ZoneInfo(company.time_zone)
    now = timezone.localtime(timezone.now(), zone)
    start = datetime.combine(day, time.min, zone)
    end = start + timedelta(days=1)
    if end <= now or driver_on_leave(driver, start, end, zone):
        return None
    resource = Q(vehicle=vehicle) | Q(driver=driver)
    blocks = company.availability_blocks.filter(
        resource, cancelled_at=None, starts_at__lt=end, ends_at__gt=start,
    )
    busy = list(blocks.values_list("starts_at", "ends_at"))
    for slot in conflicting_reservations(company, resource, start, end):
        if slot.ends_at <= now:
            return None
        busy.append((slot.starts_at, max(slot.ends_at, slot.expected_end or slot.ends_at)))

    # Prefer daytime. Also consider earlier pickups if the rest of the day is full.
    cursor = max(start, now.replace(second=0, microsecond=0) + timedelta(minutes=1))
    earlier = None
    for left, right in sorted(busy) + [(end, end)]:
        limit = left.astimezone(zone).replace(second=0, microsecond=0)
        if cursor < limit:
            preferred = max(cursor, start.replace(hour=9))
            if preferred < limit:
                return preferred, min(limit, preferred + timedelta(hours=1))
            if earlier is None:
                earlier = cursor, min(limit, cursor + timedelta(hours=1))
        cursor = max(cursor, right.astimezone(zone))
        if cursor.second or cursor.microsecond:
            cursor = cursor.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return earlier


def schedule_problem(company, vehicle, driver, start, end, *, check_reservations=True, replacing=None):
    if driver_on_leave(driver, start, end, ZoneInfo(company.time_zone)):
        return "The driver has approved leave during this trip or turnaround."

    # Intervals that only touch at the start or end do not overlap.
    resource = Q(vehicle=vehicle) | Q(driver=driver)
    block = company.availability_blocks.filter(
        resource, cancelled_at=None, starts_at__lt=end, ends_at__gt=start,
    ).first()
    if block:
        target = "Vehicle" if block.vehicle_id else "Driver"
        return f"{target} blocked for this period. {block.reason}"

    if check_reservations:
        active = conflicting_reservations(company, resource, start, end)
        if replacing:
            active = active.exclude(booking=replacing)
        conflict = active.select_related("booking").first()
        if conflict:
            target = "Vehicle" if conflict.vehicle_id == vehicle.pk else "Driver"
            return f"{target} already reserved for {conflict.booking.reference}."
    return ""


def assignment_matches(assignment, vehicle_type, choices):
    for vehicle, driver, manager in choices.values():
        if vehicle.pk == assignment.vehicle_id:
            return (driver.pk == assignment.driver_id and manager.pk == assignment.manager_id
                    and vehicle.vehicle_type.strip().casefold() == vehicle_type.strip().casefold())
    return False
