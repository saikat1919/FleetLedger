import re

from django import forms
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.password_validation import validate_password

from .models import CustomerAccount


class SignInForm(forms.Form):
    email = forms.EmailField(max_length=254, widget=forms.EmailInput(attrs={"autocomplete": "username"}))
    password = forms.CharField(strip=False, max_length=128,
                               widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))


class CustomerPasswordChangeForm(PasswordChangeForm):
    def clean_new_password1(self):
        password = self.cleaned_data["new_password1"]
        if len(password) > 128:
            raise forms.ValidationError("Use at most 128 characters.")
        if password == self.cleaned_data.get("old_password"):
            raise forms.ValidationError("Choose a password different from your current one.")
        return password


def validate_phone(phone):
    if not re.fullmatch(r"\+?[0-9 ()-]+", phone) or not 7 <= sum(c.isdigit() for c in phone) <= 15:
        raise forms.ValidationError("Enter a phone number with 7 to 15 digits.")


class ProfileForm(forms.Form):
    full_name = forms.CharField(max_length=150, widget=forms.TextInput(attrs={"autocomplete": "name"}))
    phone = forms.CharField(label="Phone number", max_length=30, validators=[validate_phone],
                            widget=forms.TextInput(attrs={"type": "tel", "autocomplete": "tel"}))


class RegistrationForm(ProfileForm):
    email = forms.EmailField(max_length=254, widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    password = forms.CharField(strip=False, max_length=128, help_text="Use at least 8 characters.",
                               widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    confirm_password = forms.CharField(strip=False, max_length=128,
                                       widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    accept_terms = forms.BooleanField(label="I accept the service terms and privacy notice.")

    def clean_email(self):
        return self.cleaned_data["email"].lower()

    def clean_password(self):
        password = self.cleaned_data["password"]
        validate_password(password, CustomerAccount(email=self.cleaned_data.get("email", "")))
        return password

    def clean(self):
        data = super().clean()
        if data.get("password") and data.get("confirm_password") and data["password"] != data["confirm_password"]:
            self.add_error("confirm_password", "The passwords do not match.")
        return data
