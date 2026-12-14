from calendar import day_name
from decimal import Decimal
from uuid import uuid4

from django import forms

from accounts.models import User, UserRole
from .models import CompanyHoliday, Employee, Leave, PayPlan, company_today


class WeeklyScheduleForm(forms.Form):
    working_days = forms.TypedMultipleChoiceField(
        choices=list(enumerate(day_name)), coerce=int, widget=forms.CheckboxSelectMultiple,
    )


class CompanyHolidayForm(forms.ModelForm):
    class Meta:
        model = CompanyHoliday
        fields = ["date", "name"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}


class LeaveForm(forms.ModelForm):
    class Meta:
        model = Leave
        fields = ["employee", "leave_type", "start_date", "end_date"]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, company, today, previous=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.today = today
        employees = company.employees.filter(deactivation_date__isnull=True).order_by("name", "employee_code")
        if self.is_bound:
            employees = employees.select_for_update()
        self.fields["employee"].queryset = employees
        if previous:
            self.fields["employee"].disabled = True
            for field in self.Meta.fields:
                self.initial[field] = getattr(previous, field)
        else:
            self.initial["start_date"] = today
            self.initial["end_date"] = today

    def clean(self):
        data = super().clean()
        start = data.get("start_date")
        end = data.get("end_date")
        if start and start < self.today:
            self.add_error("start_date", "Leave can start today or later.")
        if start and end and end < start:
            self.add_error("end_date", "The end date must be on or after the start date.")
        return data


class PayrollMonthForm(forms.Form):
    month = forms.DateField(
        input_formats=["%Y-%m"],
        widget=forms.DateInput(attrs={"type": "month"}, format="%Y-%m"),
    )


class PayrollAdjustmentForm(forms.Form):
    kind = forms.ChoiceField(label="Adjustment", choices=[("bonus", "Bonus (+)"), ("deduction", "Deduction (−)")])
    amount = forms.DecimalField(min_value=Decimal("0.01"), max_digits=14, decimal_places=2)
    reason = forms.CharField(max_length=250)
    submission_id = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)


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
