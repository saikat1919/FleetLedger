import re

from django import forms
from django.core.validators import validate_email

from .models import CompanyBookingProfile


class BookingPageForm(forms.ModelForm):
    class Meta:
        model = CompanyBookingProfile
        fields = ["display_name", "slug", "service_areas", "contact"]
        labels = {"display_name": "Public company name", "slug": "Page address", "contact": "Public phone or email"}
        widgets = {"service_areas": forms.Textarea(attrs={"rows": 3, "placeholder": "Dhaka, Savar, Gazipur"})}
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


class DeclineForm(forms.Form):
    reason = forms.CharField(label="Reason shown to the customer", max_length=220,
                             widget=forms.Textarea(attrs={"rows": 3}))
