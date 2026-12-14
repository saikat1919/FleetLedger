from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import UserRole, record_admin_change
from employees.models import Employee
from .forms import AssignmentForm, VehicleForm
from .models import Assignment, Vehicle


def company_vehicles(user):
    if user.role != UserRole.COMPANY_ADMIN:
        raise PermissionDenied
    return Vehicle.objects.filter(company_id=user.company_id)


@never_cache
@login_required
@require_GET
def vehicle_list(request):
    archived = request.GET.get("status") == "archived"
    vehicles = company_vehicles(request.user).filter(is_archived=archived).order_by("vehicle_code")
    return render(request, "vehicles/list.html", {"vehicles": vehicles, "archived": archived})


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def vehicle_form(request, vehicle_id=None):
    vehicles = company_vehicles(request.user)
    if vehicle_id is None:
        vehicle = Vehicle(company_id=request.user.company_id)
    else:
        if request.method == "POST":
            vehicles = vehicles.select_for_update()
        vehicle = get_object_or_404(vehicles, pk=vehicle_id)
    form = VehicleForm(request.POST if request.method == "POST" else None, instance=vehicle)
    if vehicle.pk and vehicle.daily_mileage.exists():
        form.fields["opening_odometer"].disabled = True
        form.fields["opening_odometer"].help_text = "Daily mileage entries use this opening reading."
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                if vehicle_id is None:
                    form.save()
                else:
                    # Editing vehicle details must preserve a concurrent archive or restore.
                    vehicle.save(update_fields=form.Meta.fields)
        except IntegrityError:
            if not vehicles.filter(vehicle_code__iexact=vehicle.vehicle_code).exclude(pk=vehicle.pk).exists():
                raise
            form.add_error("vehicle_code", "This vehicle ID or name is already in use in your company.")
        else:
            if vehicle_id is None:
                record_admin_change(request.user, "Vehicle added", vehicle.vehicle_code)
            elif form.has_changed():
                record_admin_change(request.user, "Vehicle updated", vehicle.vehicle_code,
                                    ", ".join(form.changed_data).replace("_", " "))
            messages.success(request, f"Saved vehicle {vehicle.vehicle_code}.")
            if vehicle.is_archived:
                return redirect(reverse("vehicles:list", query={"status": "archived"}))
            return redirect("vehicles:list")
    return render(request, "vehicles/form.html", {"form": form, "vehicle": vehicle})


@login_required
@require_POST
@transaction.atomic
def set_archive_status(request, vehicle_id, archived):
    vehicle = get_object_or_404(company_vehicles(request.user).select_for_update(), pk=vehicle_id)
    if vehicle.is_archived != archived:
        action = "Vehicle archived" if archived else "Vehicle restored"
        record_admin_change(request.user, action, vehicle.vehicle_code)
    vehicle.is_archived = archived
    vehicle.save(update_fields=["is_archived"])
    if archived:
        vehicle.assignments.filter(ended_at__isnull=True).update(ended_at=timezone.now(), ended_by=request.user)
        messages.success(request, f"Archived vehicle {vehicle.vehicle_code}.")
        return redirect("vehicles:list")
    messages.success(request, f"Restored vehicle {vehicle.vehicle_code}.")
    return redirect(reverse("vehicles:list", query={"status": "archived"}))


@never_cache
@login_required
@require_GET
def assignments(request, vehicle_id):
    vehicle = get_object_or_404(company_vehicles(request.user), pk=vehicle_id)
    history = vehicle.assignments.select_related("employee", "started_by", "ended_by").order_by("-started_at", "-pk")
    current = {entry.role: entry.employee_id for entry in history if entry.ended_at is None}
    forms = []
    for role in Employee.Role:
        form = AssignmentForm(vehicle=vehicle, role=role, initial={"employee": current.get(role)}, prefix=role)
        forms.append((role.value, form))
    return render(request, "vehicles/assignments.html", {"vehicle": vehicle, "history": history, "forms": forms})


@login_required
@require_POST
@transaction.atomic
def change_assignment(request, vehicle_id, role):
    vehicle = get_object_or_404(company_vehicles(request.user).select_for_update(), pk=vehicle_id)
    destination = reverse("vehicles:assignments", args=[vehicle.pk])
    if vehicle.is_archived:
        messages.error(request, "Restore this vehicle before changing assignments.")
        return redirect(destination)
    role = Employee.Role(role)
    form = AssignmentForm(request.POST, vehicle=vehicle, role=role, prefix=role)
    if form.add_prefix("employee") not in request.POST or not form.is_valid():
        messages.error(request, "Select an active employee in this company or choose Unassigned.")
        return redirect(destination)

    employee = form.cleaned_data["employee"]
    if employee:
        # Coordinate with deactivation and with assignments on other vehicles.
        employee = Employee.objects.select_for_update().filter(pk=employee.pk, deactivation_date__isnull=True).first()
        if employee is None:
            messages.error(request, "This employee is no longer active.")
            return redirect(destination)
        if role == Employee.Role.DRIVER and employee.vehicle_assignments.filter(
            ended_at__isnull=True
        ).exclude(vehicle=vehicle).exists():
            messages.error(request, "Unassign this driver from their current vehicle first.")
            return redirect(destination)

    current = vehicle.assignments.filter(role=role, ended_at__isnull=True).first()
    if current and employee and current.employee_id == employee.pk:
        return redirect(destination)
    now = timezone.now()
    if current:
        vehicle.assignments.filter(pk=current.pk, ended_at__isnull=True).update(ended_at=now, ended_by=request.user)
    if employee:
        Assignment.objects.create(vehicle=vehicle, employee=employee, role=role, started_at=now, started_by=request.user)
    messages.success(request, f"{role.label} assignment saved.")
    return redirect(destination)
