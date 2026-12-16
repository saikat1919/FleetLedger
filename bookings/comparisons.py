from datetime import timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from statistics import median
from unicodedata import normalize

from django import forms
from django.db.models import F
from django.utils import timezone

from employees.models import company_today
from .models import Booking, BookingQuote, DeliveryConfirmation


def normalized(value):
    return " ".join(normalize("NFKC", value).casefold().split())


def known(value):
    return normalized(value) not in ("", "-", "unknown", "n/a", "tbd", "help me choose")


def weight_field(label):
    return forms.DecimalField(label=label, max_digits=11, decimal_places=2, min_value=Decimal("0.01"))


class ComparisonForm(forms.Form):
    pickup_area = forms.CharField(label="Pickup area", max_length=120)
    delivery_area = forms.CharField(label="Delivery area", max_length=120)
    vehicle_type = forms.ChoiceField(label="Offered vehicle type")
    weight_kg = weight_field("Requested weight (kg)")
    min_weight = weight_field("Minimum weight (kg)")
    max_weight = weight_field("Maximum weight (kg)")
    start_date = forms.DateField(label="Delivered from", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    end_date = forms.DateField(label="Delivered through", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))

    def __init__(self, booking, data=None):
        super().__init__(data)
        self.today = company_today(booking.company)
        self.initial = {"start_date": self.today - timedelta(days=179), "end_date": self.today}
        for name in ("start_date", "end_date"):
            self.fields[name].widget.attrs["max"] = self.today.isoformat()
        for name in ("pickup_area", "delivery_area"):
            area = getattr(booking, name)
            if known(area):
                self.initial[name] = " ".join(area.split())
                self.fields[name].disabled = True
        weight = booking.weight_kg
        if weight and weight > 0:
            self.fields["weight_kg"].disabled = True
            # Cargo weights are recorded to hundredths. Round inward at each inclusive boundary.
            self.initial["weight_kg"] = weight
            self.initial["min_weight"] = (weight * Decimal("0.75")).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
            self.initial["max_weight"] = (weight * Decimal("1.25")).quantize(Decimal("0.01"), rounding=ROUND_FLOOR)

        fleet = booking.company.vehicles.filter(is_archived=False).values_list("vehicle_type", flat=True)
        types = {normalized(name): name.strip() for name in fleet if known(name)}
        if known(booking.vehicle_type):
            self.initial["vehicle_type"] = types.get(normalized(booking.vehicle_type), "")
        self.fields["vehicle_type"].choices = [("", "Confirm the offered type")] + [
            (name, name) for name in sorted(types.values())
        ]

    def clean(self):
        data = super().clean()
        for field in ("pickup_area", "delivery_area"):
            if field in data and not known(data[field]):
                self.add_error(field, "Confirm the service area.")
        if self.errors:
            return data
        if data["start_date"] > data["end_date"] or data["end_date"] > self.today:
            self.add_error("end_date", "Choose an end date on or after the start, no later than today.")
        if data["min_weight"] > data["max_weight"]:
            self.add_error("max_weight", "Maximum weight must be at least the minimum weight.")
        return data


def differences(weight, packages):
    if weight:
        size = f"was {abs(weight):.2f} kg " + ("heavier" if weight > 0 else "lighter")
    else:
        size = "weighed the same"
    if packages:
        count = f"{abs(packages)} " + ("more" if packages > 0 else "fewer")
        count += " package" if abs(packages) == 1 else " packages"
    else:
        count = "the same package count"
    return f"{size} and had {count}"


def compare(booking, filters):
    company = booking.company
    # Follow the reservation used for handover so a replacement or revised offer never counts twice.
    deliveries = DeliveryConfirmation.objects.filter(
        booking__company=company, booking__status=Booking.Status.DELIVERED,
        reservation__booking_id=F("booking_id"), reservation__quote__booking_id=F("booking_id"),
        reservation__accepted_by_id=F("booking__customer_id"), reservation__vehicle__company=company,
        reservation__quote__vehicle__company=company, reservation__quote__status=BookingQuote.Status.ACCEPTED,
        reservation__quote__currency=company.currency,
        booking__weight_kg__range=(filters["min_weight"], filters["max_weight"]),
        handed_over_at__date__range=(filters["start_date"], filters["end_date"]),
        handed_over_at__lte=timezone.now(),
    ).order_by("-handed_over_at", "-pk").values(
        "handed_over_at", "booking__reference", "booking__pickup_area", "booking__delivery_area",
        "booking__weight_kg", "booking__package_count", "reservation__quote__vehicle_type",
        "reservation__quote__amount", "reservation__quote__revision",
    )
    route = (normalized(filters["pickup_area"]), normalized(filters["delivery_area"]))
    vehicle_type = normalized(filters["vehicle_type"])
    rows = []
    for job in deliveries:
        if (normalized(job["booking__pickup_area"]), normalized(job["booking__delivery_area"])) != route:
            continue
        if normalized(job["reservation__quote__vehicle_type"]) != vehicle_type:
            continue
        weight = job["booking__weight_kg"]
        packages = job["booking__package_count"]
        weight_diff = weight - filters["weight_kg"]
        package_diff = packages - booking.package_count
        rows.append({
            "reference": job["booking__reference"], "date": timezone.localdate(job["handed_over_at"]),
            "weight": weight, "packages": packages, "weight_diff": weight_diff, "package_diff": package_diff,
            "difference": differences(weight_diff, package_diff), "amount": job["reservation__quote__amount"],
            "revision": job["reservation__quote__revision"],
        })

    if len(rows) < 3:
        return {"count": len(rows)}
    rows.sort(key=lambda row: (abs(row["weight_diff"]), abs(row["package_diff"])))
    amounts = [row["amount"] for row in rows]
    examples = [row for row in rows if row["weight_diff"] or row["package_diff"]]
    return {"count": len(rows), "rows": rows, "examples": examples[:10],
            "low": min(amounts), "high": max(amounts), "median": median(amounts)}
