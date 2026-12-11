from django import forms

from accounts.models import User, UserRole
from .models import Employee, PayPlan, company_today


class PayPlanForm(forms.Form):
    pay_type = forms.ChoiceField(label="Pay model", choices=PayPlan.Type.choices)
    monthly_salary = forms.DecimalField(required=False, min_value=0, max_digits=12, decimal_places=2)
    commission_percent = forms.DecimalField(
        label="Commission (%)", required=False, min_value=0, max_value=100, max_digits=5, decimal_places=2
    )

    def clean(self):
        data = super().clean()
        pay_type = data.get("pay_type")
        if not pay_type:
            return data
        for field, applicable in [
            ("monthly_salary", pay_type != PayPlan.Type.COMMISSION),
            ("commission_percent", pay_type != PayPlan.Type.FIXED),
        ]:
            if field in self.errors:
                continue
            amount = data.get(field) or 0
            if applicable and amount == 0:
                self.add_error(field, "Enter a positive amount for this pay model.")
            elif not applicable and amount:
                self.add_error(field, "Leave this field empty for this pay model.")
            else:
                data[field] = amount
        return data


class EmployeeContactForm(forms.ModelForm):
    class Meta:
        model = Employee
        fields = ["name", "phone", "email"]


class EmployeeCreationForm(forms.ModelForm):
    class Meta:
        model = Employee
        fields = ["employee_code", "name", "role", "manager_account", "joining_date", "phone", "email"]
        widgets = {"joining_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        company = self.instance.company
        self.fields["manager_account"].queryset = User.objects.filter(
            company=company, role=UserRole.MANAGER, is_active=True, employee_profile__isnull=True,
        ).order_by("username")
        self.initial["joining_date"] = company_today(company)

    def clean_employee_code(self):
        code = self.cleaned_data["employee_code"]
        if self.instance.company.employees.filter(employee_code__iexact=code).exists():
            raise forms.ValidationError("This employee ID is already in use in your company.")
        return code

    def clean_joining_date(self):
        date = self.cleaned_data["joining_date"]
        if date > company_today(self.instance.company):
            raise forms.ValidationError("Enter today or an earlier joining date.")
        return date

    def clean(self):
        data = super().clean()
        if data.get("role") == Employee.Role.DRIVER and data.get("manager_account"):
            self.add_error("manager_account", "Leave the login account empty for drivers.")
        if data.get("role") == Employee.Role.MANAGER and not data.get("manager_account"):
            self.add_error("manager_account", "Select an available manager login for this company.")
        return data
