from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

from accounts.models import Company


def company_today(company):
    return timezone.localdate(timezone=ZoneInfo(company.time_zone))


class Employee(models.Model):
    class Role(models.TextChoices):
        DRIVER = "driver", "Driver"
        MANAGER = "manager", "Manager"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="employees")
    employee_code = models.CharField("Employee ID", max_length=80)
    name = models.CharField(max_length=150)
    role = models.CharField(max_length=10, choices=Role.choices)
    manager_account = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="employee_profile",
    )
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    joining_date = models.DateField()
    deactivation_date = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Lower("employee_code"), "company", name="unique_employee_code_per_company"
            ),
            models.CheckConstraint(
                condition=(models.Q(role="driver", manager_account__isnull=True)
                           | models.Q(role="manager", manager_account__isnull=False)),
                name="employee_login_matches_role",
            ),
            models.CheckConstraint(
                condition=models.Q(deactivation_date__isnull=True)
                | models.Q(deactivation_date__gte=models.F("joining_date")),
                name="employee_dates_in_order",
            ),
        ]

    def __str__(self):
        return f"{self.employee_code} · {self.name}"

    def compensation_on(self, date):
        if date < self.joining_date or (self.deactivation_date and date > self.deactivation_date):
            return None
        return self.pay_plans.filter(cancelled_at__isnull=True, effective_from__lte=date).order_by("-effective_from").first()


class PayPlan(models.Model):
    class Type(models.TextChoices):
        FIXED = "fixed", "Fixed salary"
        COMMISSION = "commission", "Commission only"
        HYBRID = "hybrid", "Fixed salary and commission"

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="pay_plans")
    pay_type = models.CharField(max_length=12, choices=Type.choices)
    effective_from = models.DateField()
    currency = models.CharField(max_length=3)
    monthly_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    commission_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "effective_from"], condition=models.Q(cancelled_at__isnull=True),
                name="one_pay_plan_per_effective_date",
            ),
            models.CheckConstraint(
                condition=models.Q(commission_percent__lte=100) & (
                    models.Q(pay_type="fixed", monthly_salary__gt=0, commission_percent=0)
                    | models.Q(pay_type="commission", monthly_salary=0, commission_percent__gt=0)
                    | models.Q(pay_type="hybrid", monthly_salary__gt=0, commission_percent__gt=0)
                ),
                name="valid_employee_pay_components",
            ),
        ]
