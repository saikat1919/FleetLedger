from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import OuterRef, Prefetch, Q, Subquery
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from accounts.models import Company, UserRole
from employees.models import company_today
from vehicles.models import Vehicle
from .forms import IncomeDateForm, MileageForm
from .models import ClosedMonth, DailyMileage, MileageChange
from .views import operating_vehicles


def mileage_vehicles(user, day):
    return operating_vehicles(user, day, Q(daily_mileage__date=day))


def month_closed(company, day):
    return ClosedMonth.objects.filter(company=company, month_start=day.replace(day=1)).exists()


def previous_readings(vehicle_id, day):
    return DailyMileage.objects.filter(
        vehicle_id=vehicle_id, date__lt=day, closing_odometer__isnull=False
    ).order_by("-date").values("closing_odometer")


@never_cache
@login_required
@require_GET
def mileage(request):
    user = request.user
    if user.role == UserRole.PLATFORM_ADMIN:
        raise PermissionDenied
    today = company_today(user.company)
    form = IncomeDateForm(request.GET if "date" in request.GET else {"date": today})
    context = {"date_form": form}
    if form.is_valid():
        day = form.cleaned_data["date"]
        if day > today:
            form.add_error("date", "Choose today or an earlier date.")
        else:
            vehicles = mileage_vehicles(user, day).annotate(
                prior_reading=Subquery(previous_readings(OuterRef("pk"), day)[:1])
            ).prefetch_related(Prefetch(
                "daily_mileage", queryset=DailyMileage.objects.filter(date=day), to_attr="day_entries"
            )).order_by("vehicle_code")
            rows = []
            total = 0
            for vehicle in vehicles:
                baseline = vehicle.prior_reading if vehicle.prior_reading is not None else vehicle.opening_odometer
                entry = vehicle.day_entries[0] if vehicle.day_entries else None
                distance = None
                if entry:
                    distance = entry.distance_from(baseline)
                    total += distance
                rows.append({"vehicle": vehicle, "entry": entry, "distance": distance, "baseline": baseline})
            context.update(day=day, rows=rows, total=total, closed=month_closed(user.company, day))
            if user.role == UserRole.COMPANY_ADMIN:
                context["changes"] = MileageChange.objects.filter(vehicle__company=user.company, date=day
                ).select_related("actor", "vehicle").order_by("-pk")
    return render(request, "operations/mileage.html", context)


def reading_error(vehicle, day, old_reading, new_reading):
    previous = previous_readings(vehicle.pk, day).first()
    baseline = previous["closing_odometer"] if previous else vehicle.opening_odometer
    if new_reading is not None and new_reading < baseline:
        return f"The closing odometer must be at least {baseline} km."
    following = vehicle.daily_mileage.filter(date__gt=day, closing_odometer__isnull=False).order_by("date").first()
    if following:
        if new_reading is not None and new_reading > following.closing_odometer:
            return f"The closing odometer cannot exceed the {following.closing_odometer} km recorded on {following.date}."
        old_baseline = baseline if old_reading is None else old_reading
        new_baseline = baseline if new_reading is None else new_reading
        if old_baseline != new_baseline and month_closed(vehicle.company, following.date):
            return "This change would alter the distance for a finalized month."


@login_required
@require_POST
@transaction.atomic
def save_mileage(request, vehicle_id):
    user = request.user
    if user.role == UserRole.PLATFORM_ADMIN:
        raise PermissionDenied
    form = IncomeDateForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("Enter a valid operating date.")
    day = form.cleaned_data["date"]
    destination = reverse("mileage:list", query={"date": day.isoformat()})
    company = Company.objects.select_for_update().get(pk=user.company_id)
    if day > company_today(company):
        messages.error(request, "Choose today or an earlier date.")
        return redirect(destination)
    vehicle = get_object_or_404(Vehicle.objects.select_for_update(), company=company, pk=vehicle_id)
    get_object_or_404(mileage_vehicles(user, day), pk=vehicle_id)
    if month_closed(company, day):
        messages.error(request, "This month is finalized.")
        return redirect(destination)
    action = request.POST.get("action")
    if action not in ("add", "correct", "remove"):
        return HttpResponseBadRequest("Choose a valid action.")
    entry = vehicle.daily_mileage.filter(date=day).first()
    reason = ""
    if action == "add":
        if entry or vehicle.is_archived:
            messages.error(request, "Mileage has already been submitted or the vehicle is archived.")
            return redirect(destination)
    else:
        if user.role != UserRole.COMPANY_ADMIN:
            raise PermissionDenied
        if not entry or request.POST.get("version") != f"{entry.pk}-{entry.revision}":
            messages.error(request, "This entry changed. Review the current record and try again.")
            return redirect(destination)
        reason = request.POST.get("reason", "").strip()
        if not 1 <= len(reason) <= 250:
            messages.error(request, "Enter a reason of up to 250 characters.")
            return redirect(destination)

    old_reading = entry.closing_odometer if entry else None
    new_reading = None
    if action != "remove":
        mileage_form = MileageForm(request.POST)
        if not mileage_form.is_valid():
            for field, errors in mileage_form.errors.items():
                messages.error(request, f"{mileage_form.fields[field].label}: {' '.join(errors)}")
            return redirect(destination)
        new_reading = mileage_form.cleaned_data["closing_odometer"]
    error = reading_error(vehicle, day, old_reading, new_reading)
    if error:
        messages.error(request, error)
        return redirect(destination)
    if action == "remove":
        entry.delete()
    elif action == "correct":
        entry.closing_odometer = new_reading
        entry.revision += 1
        entry.save(update_fields=["closing_odometer", "revision"])
    else:
        DailyMileage.objects.create(vehicle=vehicle, date=day, closing_odometer=new_reading, created_by=user)
    MileageChange.objects.create(vehicle=vehicle, date=day, action=action, actor=user, reason=reason,
                                previous_reading=old_reading, new_reading=new_reading)
    messages.success(request, "Daily mileage updated.")
    return redirect(destination)
