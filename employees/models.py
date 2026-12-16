import uuid
from calendar import day_name
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

from accounts.models import Company


def company_today(company):
    return timezone.localdate(timezone=ZoneInfo(company.time_zone))


class WeeklySchedule(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="weekly_schedules")
    effective_from = models.DateField()
    # Python weekdays run from Monday (0) to Sunday (6).
    working_days = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "effective_from"], name="one_company_schedule_per_date"),
        ]

    @property
    def weekday_names(self):
        return ", ".join(day_name[weekday] for weekday in self.working_days)


class CompanyHoliday(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="holidays")
    date = models.DateField()
    name = models.CharField(max_length=120)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "date"], name="one_company_holiday_per_date"),
        ]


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


class Attendance(models.Model):
    class Status(models.TextChoices):
        PRESENT = "Present"
        ABSENT = "Absent"
        PAID_LEAVE = "Paid Leave"
        UNPAID_LEAVE = "Unpaid Leave"

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="attendance")
    date = models.DateField()
    status = models.CharField(max_length=20, choices=Status.choices)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["employee", "date"], name="one_attendance_per_employee_day"),
        ]


class AttendanceChange(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT)
    date = models.DateField()
    previous_status = models.CharField(max_length=20)
    new_status = models.CharField(max_length=20)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)


class Leave(models.Model):
    TYPES = [
        (Attendance.Status.PAID_LEAVE, "Paid Leave"),
        (Attendance.Status.UNPAID_LEAVE, "Unpaid Leave"),
    ]
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="leaves")
    leave_type = models.CharField(max_length=20, choices=TYPES)
    start_date = models.DateField()
    end_date = models.DateField()
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    approved_at = models.DateTimeField(auto_now_add=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    cancelled_at = models.DateTimeField(null=True)
    replaces = models.OneToOneField("self", on_delete=models.PROTECT, null=True, related_name="replacement")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(end_date__gte=models.F("start_date")), name="leave_dates_in_order"),
            models.CheckConstraint(condition=models.Q(leave_type__in=["Paid Leave", "Unpaid Leave"]), name="valid_leave_type"),
        ]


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


class PayrollAdjustment(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="payroll_adjustments")
    month_start = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    reason = models.CharField(max_length=250)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    submission_id = models.UUIDField(default=uuid.uuid4, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["employee", "submission_id"], name="unique_payroll_adjustment_submission"),
            models.CheckConstraint(condition=models.Q(month_start__day=1), name="adjustment_month_starts_on_first"),
            models.CheckConstraint(condition=~models.Q(amount=0), name="nonzero_payroll_adjustment"),
            models.CheckConstraint(condition=~models.Q(reason=""), name="payroll_adjustment_has_reason"),
        ]


class PayrollRun(models.Model):
    closed_month = models.OneToOneField("operations.ClosedMonth", on_delete=models.PROTECT, related_name="payroll")
    finalized_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    finalized_at = models.DateTimeField(auto_now_add=True)
    working_days = models.PositiveSmallIntegerField()
    missing_calendar = models.BooleanField()
    handovers = models.JSONField(default=list)
    unresolved_bookings = models.JSONField(default=list)
    booking_review_reason = models.CharField(max_length=250, blank=True)


class PayrollLine(models.Model):
    run = models.ForeignKey(PayrollRun, on_delete=models.PROTECT, related_name="lines")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT)
    employee_label = models.CharField(max_length=240)
    role = models.CharField(max_length=10, choices=Employee.Role.choices)
    pay_type = models.CharField(max_length=12, choices=PayPlan.Type.choices)
    currency = models.CharField(max_length=3)
    monthly_salary = models.DecimalField(max_digits=12, decimal_places=2)
    commission_percent = models.DecimalField(max_digits=5, decimal_places=2)
    payable_days = models.PositiveSmallIntegerField()
    commission_days = models.PositiveSmallIntegerField()
    counts = models.JSONField()
    details = models.JSONField(encoder=DjangoJSONEncoder)
    warnings = models.JSONField(default=list)
    fixed = models.DecimalField(max_digits=20, decimal_places=2)
    commission = models.DecimalField(max_digits=20, decimal_places=2)
    adjustment_total = models.DecimalField(max_digits=20, decimal_places=2)
    payable = models.DecimalField(max_digits=20, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "employee"], name="one_line_per_payroll_employee"),
            models.CheckConstraint(condition=models.Q(payable__gte=0), name="nonnegative_payroll_line"),
        ]


class PaymentRecord(models.Model):
    line = models.OneToOneField(PayrollLine, on_delete=models.PROTECT, related_name="payment")
    amount = models.DecimalField(max_digits=20, decimal_places=2)
    paid_at = models.DateTimeField(auto_now_add=True)
    paid_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_salary_payment"),
        ]
