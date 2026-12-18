from datetime import date
from decimal import Decimal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django import forms
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from bookings.availability import capacity_kg, pickup_window, vehicle_choices
from bookings.models import CompanyBookingProfile
from .sessions import current_customer


class CompanySearchForm(forms.Form):
    pickup_area = forms.CharField(label="Pickup area", max_length=120, required=False)
    delivery_area = forms.CharField(label="Delivery area", max_length=120, required=False)
    vehicle_type = forms.ChoiceField(required=False)
    weight_kg = forms.DecimalField(label="Cargo weight (kg)", min_value=Decimal("0.01"),
                                   max_digits=10, decimal_places=2, required=False)
    pickup_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), required=False)

    def __init__(self, data, profiles):
        super().__init__(data)
        names = {}
        for profile in profiles:
            for option in profile.vehicle_types:
                name = option["name"]
                names.setdefault(name.casefold(), name)
        self.fields["vehicle_type"].choices = [("", "All vehicle types")] + [
            (names[key], names[key]) for key in sorted(names)
        ]
        zones = {profile.company.time_zone for profile in profiles}
        self.today = min((timezone.localdate(timezone=ZoneInfo(zone)) for zone in zones),
                         default=timezone.localdate())
        self.fields["pickup_date"].widget.attrs["min"] = self.today.isoformat()

    def clean_pickup_date(self):
        day = self.cleaned_data["pickup_date"]
        if day and (day < self.today or day == date.max):
            raise forms.ValidationError("Choose today or a future pickup date.")
        return day


def company_result(profile, data):
    if data["pickup_area"].casefold() not in profile.pickup_locations.casefold():
        return None
    if data["delivery_area"].casefold() not in profile.delivery_locations.casefold():
        return None

    options = []
    for option in profile.vehicle_types:
        if data["vehicle_type"] and option["name"].casefold() != data["vehicle_type"].casefold():
            continue
        if data["weight_kg"] and capacity_kg(option.get("capacity", "")) < data["weight_kg"]:
            continue
        options.append(option)
    if not options:
        return None

    initial = {key: data[key] for key in ("pickup_area", "delivery_area", "weight_kg") if data[key]}
    if data["pickup_date"]:
        windows = {}
        requested = {option["name"].casefold() for option in options}
        for vehicle, driver, manager in vehicle_choices(profile.company).values():
            kind = vehicle.vehicle_type.strip().casefold()
            if kind in requested and kind not in windows:
                window = pickup_window(profile.company, vehicle, driver, data["pickup_date"])
                if window:
                    windows[kind] = window
        options = [option for option in options if option["name"].casefold() in windows]
        if not options:
            return None
        start, end = windows[options[0]["name"].casefold()]
        initial["pickup_start"] = start.strftime("%Y-%m-%dT%H:%M")
        initial["pickup_end"] = end.strftime("%Y-%m-%dT%H:%M")
    if len(options) == 1:
        initial["vehicle_type"] = options[0]["name"]
    return {"profile": profile, "options": options, "query": urlencode(initial)}


@never_cache
@require_GET
def find_companies(request):
    customer = current_customer(request)
    if not customer:
        return redirect("staff_login")
    profiles = CompanyBookingProfile.objects.select_related("company").filter(
        company__is_active=True, is_published=True, show_in_search=True,
    ).order_by("display_name", "pk")
    form = CompanySearchForm(request.GET, profiles)
    matches = []
    if form.is_valid():
        for profile in profiles:
            result = company_result(profile, form.cleaned_data)
            if result:
                matches.append(result)
    return render(request, "customers/find_companies.html", {
        "customer": customer, "form": form,
        "results": Paginator(matches, 12).get_page(request.GET.get("p")),
    })
