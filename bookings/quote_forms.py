from datetime import UTC, timedelta
from zoneinfo import ZoneInfo

from django import forms
from django.utils import timezone

from employees.models import Employee, company_today
from vehicles.models import Assignment
from .models import BookingQuote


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
        self.zone = ZoneInfo(booking.company.time_zone)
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
            available_at = finish.astimezone(UTC) + timedelta(minutes=data["turnaround_minutes"])
            if driver_on_leave(self.driver, start, available_at, self.zone):
                self.add_error("candidate", "The driver has approved leave during this trip or turnaround.")
        except OverflowError:
            self.add_error("turnaround_minutes", "Choose a shorter turnaround.")
        return data
