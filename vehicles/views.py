from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import UserRole
from .forms import VehicleForm
from .models import Vehicle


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
def vehicle_form(request, vehicle_id=None):
    vehicles = company_vehicles(request.user)
    if vehicle_id is None:
        vehicle = Vehicle(company_id=request.user.company_id)
    else:
        vehicle = get_object_or_404(vehicles, pk=vehicle_id)
    form = VehicleForm(request.POST if request.method == "POST" else None, instance=vehicle)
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
            messages.success(request, f"Saved vehicle {vehicle.vehicle_code}.")
            if vehicle.is_archived:
                return redirect(reverse("vehicles:list", query={"status": "archived"}))
            return redirect("vehicles:list")
    return render(request, "vehicles/form.html", {"form": form, "vehicle": vehicle})


@login_required
@require_POST
def set_archive_status(request, vehicle_id, archived):
    vehicle = get_object_or_404(company_vehicles(request.user), pk=vehicle_id)
    vehicle.is_archived = archived
    vehicle.save(update_fields=["is_archived"])
    if archived:
        messages.success(request, f"Archived vehicle {vehicle.vehicle_code}.")
        return redirect("vehicles:list")
    messages.success(request, f"Restored vehicle {vehicle.vehicle_code}.")
    return redirect(reverse("vehicles:list", query={"status": "archived"}))
