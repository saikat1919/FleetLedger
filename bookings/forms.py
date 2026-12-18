import re
from zoneinfo import ZoneInfo

from django import forms
from django.core.validators import validate_email
from django.db.models.functions import TruncDate

from .models import CompanyBookingProfile


class BookingSearchForm(forms.Form):
    reference = forms.CharField(label="Booking reference", required=False, max_length=30,
                                widget=forms.TextInput(attrs={"type": "search", "placeholder": "Full or partial reference"}))

    def __init__(self, data, statuses=None, company=None):
        super().__init__(data)
        self.statuses = statuses
        self.company = company
        if statuses:
            choices = [("", "All statuses")] + [(status.value, status.label) for status in statuses]
            self.fields["status"] = forms.ChoiceField(choices=choices, required=False)
        if company:
            self.fields["date"] = forms.DateField(label=f"Request date ({company.time_zone})", required=False,
                                                  widget=forms.DateInput(attrs={"type": "date"}))
            self.fields["vehicle"] = forms.ModelChoiceField(
                queryset=company.vehicles.order_by("vehicle_code"), required=False, empty_label="All vehicles",
            )

    def filter_bookings(self, bookings):
        if not self.is_valid():
            return bookings.none()
        data = self.cleaned_data
        reference = data["reference"].upper().replace(" ", "")
        if reference.startswith("FL") and len(reference) > 2 and not reference.startswith("FL-"):
            reference = "FL-" + reference[2:]
        if reference:
            bookings = bookings.filter(reference__icontains=reference)
        if data.get("status"):
            bookings = bookings.filter(status=data["status"])
        elif self.statuses:
            bookings = bookings.filter(status__in=self.statuses)
        if data.get("date"):
            day = TruncDate("requested_at", tzinfo=ZoneInfo(self.company.time_zone))
            bookings = bookings.alias(request_day=day).filter(request_day=data["date"])
        if data.get("vehicle"):
            bookings = bookings.filter(reservations__vehicle=data["vehicle"]).distinct()
        return bookings


class BookingPageForm(forms.ModelForm):
    class Meta:
        model = CompanyBookingProfile
        fields = ["display_name", "slug", "service_areas", "contact", "pickup_areas", "delivery_areas", "show_in_search"]
        labels = {"display_name": "Public company name", "slug": "Page address", "contact": "Public phone or email"}
        widgets = {
            "service_areas": forms.Textarea(attrs={"rows": 3, "placeholder": "Dhaka, Savar, Gazipur"}),
            "pickup_areas": forms.Textarea(attrs={"rows": 2}),
            "delivery_areas": forms.Textarea(attrs={"rows": 2}),
        }
        error_messages = {"slug": {"unique": "This page address is taken. Choose another one."}}

    def clean_slug(self):
        return self.cleaned_data["slug"].lower()

    def clean_contact(self):
        contact = self.cleaned_data["contact"]
        if not contact:
            return contact
        if "@" in contact:
            validate_email(contact)
        elif not re.fullmatch(r"\+?[0-9 ()-]+", contact) or not 7 <= sum(c.isdigit() for c in contact) <= 15:
            raise forms.ValidationError("Enter a phone number with 7 to 15 digits or an email address.")
        return contact


class VehicleTypeForm(forms.Form):
    name = forms.CharField(label="Vehicle type", max_length=80, widget=forms.TextInput(attrs={"placeholder": "Covered van"}))
    capacity = forms.CharField(required=False, max_length=60, widget=forms.TextInput(attrs={"placeholder": "3 tonnes"}))
    description = forms.CharField(required=False, max_length=200)


VehicleTypeFormSet = forms.formset_factory(VehicleTypeForm, extra=1, can_delete=True)


class InternalNoteForm(forms.Form):
    note = forms.CharField(label="Private note", max_length=1000, widget=forms.Textarea(attrs={"rows": 3}))


class DeliveryNoteForm(InternalNoteForm):
    customer_update = forms.CharField(label="Update for the customer (optional)", max_length=220,
                                      required=False, widget=forms.Textarea(attrs={"rows": 2}))


class DeclineForm(forms.Form):
    reason = forms.CharField(label="Reason shown to the customer", max_length=220,
                             widget=forms.Textarea(attrs={"rows": 3}))
