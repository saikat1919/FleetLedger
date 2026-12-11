from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.functions import Lower

from accounts.models import Company
from employees.models import Employee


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


class Assignment(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name="assignments")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="vehicle_assignments")
    role = models.CharField(max_length=10, choices=Employee.Role.choices)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    ended_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["vehicle", "role"], condition=models.Q(ended_at__isnull=True),
                name="one_current_employee_per_vehicle_role",
            ),
            models.UniqueConstraint(
                fields=["employee"], condition=models.Q(role="driver", ended_at__isnull=True),
                name="one_current_vehicle_per_driver",
            ),
            models.CheckConstraint(
                condition=models.Q(ended_at__isnull=True) | models.Q(ended_at__gte=models.F("started_at")),
                name="assignment_dates_in_order",
            ),
        ]
