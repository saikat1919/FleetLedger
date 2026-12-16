import re
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from accounts.models import record_admin_change
from employees.working_calendar import admin_company
from .availability import schedule_problem, vehicle_choices
from .models import Booking, BookingReservation


def minimum_capacity(slot):
    # Quotes can describe volume, dimensions or other limits in plain text.
    minimum = Decimal(slot.booking.weight_kg)
    capacity = slot.quote.capacity.strip().lower()
    match = re.fullmatch(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*(kgs?|kilograms?|t|tonnes?|metric tons?)", capacity)
    if match:
        weight = Decimal(match.group(1).replace(",", ""))
        if not match.group(2).startswith("k"):
            weight *= 1000
        minimum = max(minimum, weight)
    return minimum


class ReplacementForm(forms.Form):
    candidate = forms.ChoiceField(label="Replacement vehicle and crew")
    usable_capacity_kg = forms.DecimalField(label="Usable cargo capacity (kg)", max_digits=12, decimal_places=2)
    reason = forms.CharField(label="Reason for replacement (internal)", max_length=200,
                             widget=forms.Textarea(attrs={"rows": 3}))
    confirm = forms.BooleanField(label="I confirm all capacity, handling and service requirements can be met.")

    def __init__(self, slot, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.slot = slot
        self.minimum = minimum_capacity(slot)
        self.candidates = {}
        choices = [("", "Choose a replacement")]
        for key, (vehicle, driver, manager) in vehicle_choices(slot.booking.company).items():
            if vehicle.vehicle_type.strip().casefold() != slot.quote.vehicle_type.strip().casefold():
                continue
            if vehicle == slot.vehicle and driver == slot.driver and manager == slot.manager:
                continue
            self.candidates[key] = (vehicle, driver, manager)
            choices.append((key, f"{vehicle.vehicle_code} · Driver {driver.name} · Manager {manager.name}"))
        self.fields["candidate"].choices = choices
        self.fields["candidate"].error_messages["invalid_choice"] = "This assignment is unavailable. Choose again."

    def clean_usable_capacity_kg(self):
        capacity = self.cleaned_data["usable_capacity_kg"]
        if capacity < self.minimum:
            raise forms.ValidationError(f"This booking requires at least {self.minimum} kg of usable capacity.")
        return capacity

    def clean_candidate(self):
        key = self.cleaned_data["candidate"]
        vehicle, driver, manager = self.candidates[key]
        slot = self.slot
        end = max(slot.ends_at, slot.expected_end or slot.ends_at)
        problem = schedule_problem(slot.booking.company, vehicle, driver, slot.starts_at, end,
                                   replacing=slot.booking)
        if problem:
            raise forms.ValidationError(problem)
        return vehicle, driver, manager


def replace_reservation(slot, data, admin):
    booking = slot.booking
    vehicle, driver, manager = data["candidate"]
    now = timezone.now()
    slot.released_at = now
    slot.release_reason = "Replaced. " + data["reason"]
    slot.save(update_fields=["released_at", "release_reason"])
    BookingReservation.objects.create(
        booking=booking, quote=slot.quote, accepted_by=slot.accepted_by, accepted_at=slot.accepted_at,
        vehicle=vehicle, driver=driver, manager=manager, assigned_by=admin, assigned_at=now,
        usable_capacity_kg=data["usable_capacity_kg"], starts_at=slot.starts_at, ends_at=slot.ends_at,
        expected_end=slot.expected_end,
    )
    if booking.public_vehicle_label and vehicle != slot.vehicle:
        booking.public_vehicle_label = ""
        booking.events.create(actor=admin, message="The vehicle has changed. Contact the company for its new ID.")
    booking.review_revision += 1
    booking.save(update_fields=["review_revision", "public_vehicle_label"])
    record_admin_change(admin, "Booking assignment replaced", booking.reference, data["reason"])


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def replace(request, reference):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    booking = get_object_or_404(company.bookings.select_for_update(), reference=reference)
    review = redirect("bookings:review", reference=reference)
    slot = booking.reservations.select_for_update().select_related("quote").filter(released_at=None).first()
    if not booking.awaiting_pickup or not slot or slot.quote.pickup_end <= timezone.now():
        messages.error(request, "This booking is no longer eligible for replacement.")
        return review
    if request.method == "POST":
        if request.POST.get("revision") != str(booking.review_revision) or request.POST.get("slot") != str(slot.pk):
            messages.warning(request, "This booking changed. Check the current reservation before continuing.")
            return review
    form = ReplacementForm(slot, request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        replace_reservation(slot, form.cleaned_data, request.user)
        messages.success(request, "Assignment replaced. The agreed terms and reservation times are unchanged.")
        return review
    return render(request, "bookings/replace.html", {"booking": booking, "slot": slot, "form": form})
