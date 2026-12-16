from datetime import UTC, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Q
from django.utils import timezone

from employees.models import Employee, company_today
from vehicles.models import Assignment
from .models import BookingReservation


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
        active = BookingReservation.objects.filter(resource, booking__company=company, released_at=None)
        if replacing:
            active = active.exclude(booking=replacing)
        # An overdue trip still holds its resources until it is released.
        conflict = active.filter(
            Q(ends_at__gt=start) | Q(expected_end__gt=start) | Q(ends_at__lte=timezone.now()), starts_at__lt=end,
        ).select_related("booking").first()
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
