from django import forms

from .models import Vehicle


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
