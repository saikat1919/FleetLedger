from django import forms
from django.contrib.auth.forms import BaseUserCreationForm, PasswordChangeForm, UsernameField
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError

from .models import Company, User


class SignInForm(forms.Form):
    username = UsernameField(
        label="Username or email",
        max_length=254,
        widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True}),
    )
    password = forms.CharField(
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )


class ManagerCreationForm(BaseUserCreationForm):
    class Meta(BaseUserCreationForm.Meta):
        model = User


class StaffPasswordChangeForm(PasswordChangeForm):
    def clean(self):
        data = super().clean()
        if data.get("old_password") and data["old_password"] == data.get("new_password1"):
            self.add_error("new_password1", "Choose a password different from your current one.")
        return data


class CompanyCreationForm(forms.ModelForm):
    admin_username = UsernameField(
        label="Company admin username",
        max_length=150,
        validators=[UnicodeUsernameValidator()],
    )
    admin_password = forms.CharField(label="Password", strip=False, widget=forms.PasswordInput)
    confirm_password = forms.CharField(
        label="Confirm password",
        strip=False,
        widget=forms.PasswordInput,
    )

    class Meta:
        model = Company
        fields = ["name", "currency", "time_zone"]

    def clean_admin_username(self):
        username = self.cleaned_data["admin_username"]
        if User.objects.filter(username=username).exists():
            raise ValidationError("This username is already in use.")
        return username

    def clean(self):
        data = super().clean()
        password = data.get("admin_password")
        confirmation = data.get("confirm_password")

        if password and confirmation and password != confirmation:
            self.add_error("confirm_password", "The passwords do not match.")

        if password:
            user = User(username=data.get("admin_username", ""))
            try:
                validate_password(password, user=user)
            except ValidationError as error:
                self.add_error("admin_password", error)

        return data
