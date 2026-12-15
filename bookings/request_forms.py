from decimal import Decimal

from django import forms
from django.utils import timezone

from customers.forms import validate_phone
from .models import Booking


class BookingRequestForm(forms.ModelForm):
    vehicle_type = forms.ChoiceField(label="Vehicle type")
    package_count = forms.IntegerField(label="Items or packages", min_value=1, max_value=2147483647)
    weight_kg = forms.DecimalField(label="Total estimated weight (kg)", max_digits=10,
                                   decimal_places=2, min_value=Decimal("0.01"))

    class Meta:
        model = Booking
        fields = [
            "pickup_address", "pickup_area", "pickup_instructions",
            "delivery_address", "delivery_area", "delivery_instructions",
            "pickup_start", "pickup_end", "goods", "package_count", "weight_kg", "dimensions",
            "handling_instructions", "loading_notes", "vehicle_type",
            "pickup_name", "pickup_phone", "delivery_name", "delivery_phone",
        ]
        labels = {
            "pickup_area": "Pickup city or area", "delivery_area": "Delivery city or area",
            "pickup_instructions": "Pickup landmark or access instructions (optional)",
            "delivery_instructions": "Delivery landmark or access instructions (optional)",
            "pickup_start": "Earliest pickup", "pickup_end": "Latest pickup",
            "pickup_name": "Pickup contact name", "delivery_name": "Delivery contact name",
            "goods": "Description of goods", "dimensions": "Dimensions with units (optional)",
            "handling_instructions": "Handling instructions (optional)",
            "loading_notes": "Loading or unloading notes (optional)",
        }
        widgets = {
            "pickup_start": forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
            "pickup_end": forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
            "goods": forms.Textarea(attrs={"rows": 3}),
            "pickup_phone": forms.TextInput(attrs={"type": "tel"}),
            "delivery_phone": forms.TextInput(attrs={"type": "tel"}),
        }

    def __init__(self, page, *args, **kwargs):
        super().__init__(*args, **kwargs)
        choices = [("", "Choose a vehicle type")]
        for option in page.vehicle_types:
            name = option["name"]
            label = name
            if option.get("capacity"):
                label += " · " + option["capacity"]
            choices.append((name, label))
        choices.append(("Help me choose", "Help me choose"))
        self.fields["vehicle_type"].choices = choices
        self.fields["pickup_phone"].validators.append(validate_phone)
        self.fields["delivery_phone"].validators.append(validate_phone)

    def clean(self):
        data = super().clean()
        start = data.get("pickup_start")
        end = data.get("pickup_end")
        if start and start <= timezone.now():
            self.add_error("pickup_start", "Choose a future pickup time.")
        if start and end and end <= start:
            self.add_error("pickup_end", "Latest pickup must be after earliest pickup.")
        return data


class ConfirmRequestForm(forms.Form):
    accept_terms = forms.BooleanField(label="I accept the service terms and confirm these shipment details.")
