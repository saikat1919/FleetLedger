from django import forms
from django.utils import timezone

from .availability import reservation_end, schedule_problem, vehicle_choices
from .models import BookingQuote


class QuoteForm(forms.ModelForm):
    candidate = forms.ChoiceField(label="Vehicle and current crew")
    turnaround_minutes = forms.IntegerField(label="Extra turnaround minutes (optional)", min_value=0, required=False)

    class Meta:
        model = BookingQuote
        fields = [
            "candidate", "capacity", "pickup_start", "pickup_end", "delivery_start", "delivery_end",
            "turnaround_minutes", "amount", "service", "terms", "expires_at",
        ]
        labels = {
            "capacity": "Offered cargo capacity with units", "pickup_start": "Pickup from", "pickup_end": "Pickup by",
            "delivery_start": "Estimated delivery from", "delivery_end": "Estimated delivery by",
            "service": "Included service", "terms": "Limits and payment terms", "expires_at": "Quote expires",
        }
        widgets = {
            "service": forms.Textarea(attrs={"rows": 2}),
            "terms": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, booking, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = booking.company
        self.replacing = booking if booking.status == "confirmed" else None
        self.candidates = vehicle_choices(booking.company)
        choices = [("", "Select a vehicle")]
        for key, (vehicle, driver, manager) in self.candidates.items():
            label = f"{vehicle.vehicle_code} · {vehicle.vehicle_type} · Driver {driver.name} · Manager {manager.name}"
            choices.append((key, label))
        self.fields["candidate"].choices = choices
        self.fields["candidate"].error_messages["invalid_choice"] = "The vehicle or crew changed. Choose again."
        self.fields["amount"].label = f"Total price ({booking.company.currency})"
        for name in ["pickup_start", "pickup_end", "delivery_start", "delivery_end", "expires_at"]:
            self.fields[name].widget = forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"})

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= 0:
            raise forms.ValidationError("Enter a price greater than zero.")
        return amount

    def clean_turnaround_minutes(self):
        return self.cleaned_data["turnaround_minutes"] or 0

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        start, end = data["pickup_start"], data["pickup_end"]
        delivery, finish = data["delivery_start"], data["delivery_end"]
        expiry = data["expires_at"]
        self.issued_at = timezone.now()
        if start <= self.issued_at:
            self.add_error("pickup_start", "Choose a future pickup window.")
        if end <= start:
            self.add_error("pickup_end", "Pickup must end after it starts.")
        if delivery < end:
            self.add_error("delivery_start", "Delivery cannot start before the pickup window ends.")
        if finish <= delivery:
            self.add_error("delivery_end", "Delivery must end after it starts.")
        if expiry <= self.issued_at or expiry > start:
            self.add_error("expires_at", "Expiry must be in the future and no later than pickup starts.")
        if self.errors:
            return data

        self.vehicle, self.driver, self.manager = self.candidates[data["candidate"]]
        try:
            available_at = reservation_end(finish, data["turnaround_minutes"])
            problem = schedule_problem(self.company, self.vehicle, self.driver, start, available_at,
                                       replacing=self.replacing)
            if problem:
                self.add_error("candidate", problem)
        except OverflowError:
            self.add_error("turnaround_minutes", "Choose a shorter turnaround.")
        return data
