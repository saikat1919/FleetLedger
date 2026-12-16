from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import UserRole, record_admin_change
from employees.models import Employee
from employees.working_calendar import admin_company
from .availability import assignment_matches, schedule_problem, vehicle_choices
from .models import AvailabilityBlock, Booking, BookingReservation


def staff_reservations(user):
    if user.role not in (UserRole.MANAGER, UserRole.COMPANY_ADMIN) or not user.company.is_active:
        raise PermissionDenied

    slots = BookingReservation.objects.filter(
        booking__company=user.company,
        vehicle__company=user.company, driver__company=user.company,
    ).select_related("vehicle", "booking", "quote").order_by("starts_at")
    if user.role == UserRole.COMPANY_ADMIN:
        return slots

    # Access follows the current manager assignment, even if the quoted crew changed.
    return slots.filter(
        vehicle__is_archived=False, vehicle__assignments__role=Employee.Role.MANAGER,
        vehicle__assignments__employee__manager_account=user, vehicle__assignments__employee__company=user.company,
        vehicle__assignments__employee__joining_date__lte=timezone.localdate(),
        vehicle__assignments__employee__deactivation_date=None,
        vehicle__assignments__ended_at=None, vehicle__assignments__started_at__lte=timezone.now(),
        vehicle__assignments__started_at__date__lte=F("starts_at__date"),
    )


def dispatch_slots(user):
    return staff_reservations(user).filter(booking__status__in=Booking.SCHEDULED, released_at=None)


class BlockForm(forms.ModelForm):
    class Meta:
        model = AvailabilityBlock
        fields = ["vehicle", "driver", "starts_at", "ends_at", "reason"]
        widgets = {
            "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }

    def __init__(self, company, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vehicle"].queryset = company.vehicles.filter(is_archived=False).order_by("vehicle_code")
        self.fields["driver"].queryset = company.employees.filter(
            role=Employee.Role.DRIVER, deactivation_date=None,
        ).order_by("name")

    def clean(self):
        data = super().clean()
        if bool(data.get("vehicle")) == bool(data.get("driver")):
            self.add_error("vehicle", "Choose exactly one vehicle or one driver.")
        start = data.get("starts_at")
        end = data.get("ends_at")
        if start and end and end <= start:
            self.add_error("ends_at", "The block must end after it starts.")
        elif end and end <= timezone.now():
            self.add_error("ends_at", "The block must end in the future.")
        return data


def schedule_rows(company):
    reservations = BookingReservation.objects.filter(
        booking__company=company, released_at=None,
    ).select_related("booking", "vehicle", "driver", "manager", "quote").prefetch_related(
        "booking__changes", "booking__events", "booking__incidents",
    ).order_by("starts_at")
    choices = vehicle_choices(company)
    rows = []
    for slot in reservations:
        if not assignment_matches(slot, slot.quote.vehicle_type, choices):
            problem = "Vehicle or crew assignment changed."
        elif slot.ends_at <= timezone.now():
            problem = "Scheduled end passed. The vehicle and driver are still reserved."
        else:
            problem = schedule_problem(company, slot.vehicle, slot.driver, slot.starts_at, slot.ends_at,
                                       check_reservations=False)
        rows.append({"slot": slot, "problem": problem, "risks": []})

    # Check each shared resource once per pair, including overruns beyond a planned slot.
    for index, row in enumerate(rows):
        trip = row["slot"]
        for other in rows[index + 1:]:
            later = other["slot"]
            if later.vehicle_id != trip.vehicle_id and later.driver_id != trip.driver_id:
                continue
            if later.starts_at < trip.ends_at:
                row["risks"].append(f"Reservation overlaps {later.booking.reference}.")
                other["risks"].append(f"Reservation overlaps {trip.booking.reference}.")
            elif trip.booking.is_active_trip and (trip.ends_at <= timezone.now() or
                                                 (trip.expected_end and trip.expected_end > later.starts_at)):
                row["risks"].append(f"Possible conflict with {later.booking.reference}.")
                other["risks"].append(f"Check the active trip {trip.booking.reference} before dispatch.")
    return rows


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def schedule(request):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    with timezone.override(company.time_zone):
        form = BlockForm(company, request.POST if request.method == "POST" else None)
        if request.method == "POST" and form.is_valid():
            block = form.save(commit=False)
            block.company = company
            block.created_by = request.user
            block.save()
            record_admin_change(request.user, "Availability block added", f"Block {block.pk}")
            messages.success(request, "Block added. Check the schedule for affected reservations.")
            return redirect("bookings:schedule")
        blocks = company.availability_blocks.filter(
            cancelled_at=None, ends_at__gt=timezone.now(),
        ).select_related("vehicle", "driver").order_by("starts_at")
        return render(request, "bookings/schedule.html", {
            "form": form, "rows": schedule_rows(company), "blocks": blocks, "company": company, "now": timezone.now(),
        })


@never_cache
@login_required
@require_POST
@transaction.atomic
def cancel_block(request, pk):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    block = get_object_or_404(company.availability_blocks, pk=pk)
    if not block.cancelled_at:
        block.cancelled_at = timezone.now()
        block.save(update_fields=["cancelled_at"])
        record_admin_change(request.user, "Availability block removed", f"Block {block.pk}")
        messages.success(request, "Block removed.")
    return redirect("bookings:schedule")
