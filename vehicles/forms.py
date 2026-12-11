from django import forms
from employees.models import Employee

from .models import Vehicle


class AssignmentForm(forms.Form):
    employee = forms.ModelChoiceField(queryset=Employee.objects.none(), required=False, empty_label="Unassigned")

    def __init__(self, *args, vehicle, role, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].label = role.label
        self.fields["employee"].queryset = Employee.objects.filter(
            company_id=vehicle.company_id, role=role, deactivation_date__isnull=True
        ).order_by("name", "employee_code")


class VehicleForm(forms.ModelForm):
    class Meta:
        model = Vehicle
        fields = [
            "vehicle_code", "registration_number", "vehicle_type", "opening_odometer",
            "chassis_number", "engine_number", "notes",
        ]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def clean_vehicle_code(self):
        code = self.cleaned_data["vehicle_code"]
        matches = Vehicle.objects.filter(company_id=self.instance.company_id, vehicle_code__iexact=code)
        if matches.exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("This vehicle ID or name is already in use in your company.")
        return code
