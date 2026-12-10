from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.functions import Lower

from accounts.models import Company


class Vehicle(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="vehicles")
    vehicle_code = models.CharField("Vehicle ID or name", max_length=80)
    registration_number = models.CharField(max_length=80)
    vehicle_type = models.CharField(max_length=80)
    opening_odometer = models.DecimalField(
        "Opening odometer (km)", max_digits=12, decimal_places=2, validators=[MinValueValidator(0)]
    )
    chassis_number = models.CharField(max_length=100, blank=True)
    engine_number = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    is_archived = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Lower("vehicle_code"), "company", name="unique_vehicle_code_per_company"
            ),
            models.CheckConstraint(
                condition=models.Q(opening_odometer__gte=0), name="nonnegative_opening_odometer"
            ),
        ]

    def __str__(self):
        return self.vehicle_code
