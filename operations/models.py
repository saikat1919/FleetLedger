import uuid

from django.conf import settings
from django.db import models

from accounts.models import Company
from vehicles.models import Vehicle


class ClosedMonth(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT)
    month_start = models.DateField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "month_start"], name="one_close_per_company_month"),
            models.CheckConstraint(condition=models.Q(month_start__day=1), name="month_close_starts_on_first"),
        ]


class CompanyTransaction(models.Model):
    class Kind(models.TextChoices):
        INCOME = "income", "Company income"
        OVERHEAD = "overhead", "Overhead expense"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="transactions")
    date = models.DateField()
    kind = models.CharField(max_length=10, choices=Kind.choices)
    details = models.CharField(max_length=250)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    submission_id = models.UUIDField(default=uuid.uuid4, editable=False)
    removed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    removed_at = models.DateTimeField(null=True)
    reason = models.CharField(max_length=250, blank=True)
    replaces = models.OneToOneField("self", on_delete=models.PROTECT, null=True, related_name="replacement")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "submission_id"], name="unique_company_transaction_submission"),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_company_transaction"),
            models.CheckConstraint(condition=models.Q(kind__in=["income", "overhead"]), name="company_transaction_kind"),
        ]


class DailyIncome(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name="daily_incomes")
    date = models.DateField()
    # A saved row with no amount is an explicit No Income declaration.
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveIntegerField(default=1)

    @property
    def linked_amount(self):
        return sum(item.amount for item in self.booking_contributions.all())

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["vehicle", "date"], name="one_income_per_vehicle_day"),
            models.CheckConstraint(condition=models.Q(amount__isnull=True) | models.Q(amount__gt=0),
                                   name="positive_daily_income"),
        ]


class IncomeChange(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT)
    date = models.DateField()
    action = models.CharField(max_length=10)
    previous_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    new_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    currency = models.CharField(max_length=3)
    reason = models.CharField(max_length=250, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)


class Expense(models.Model):
    class Kind(models.TextChoices):
        ROAD = "road", "Road"
        FUEL = "fuel", "Daily fuel"
        GARAGE = "garage", "Garage or repair"

    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name="expenses")
    date = models.DateField()
    kind = models.CharField(max_length=10, choices=Kind.choices)
    category = models.CharField(max_length=80, blank=True)
    details = models.CharField(max_length=250, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    submission_id = models.UUIDField(default=uuid.uuid4, editable=False)
    revision = models.PositiveIntegerField(default=1)
    removed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_vehicle_expense"),
            models.UniqueConstraint(fields=["vehicle", "submission_id"], name="unique_vehicle_expense_submission"),
            models.UniqueConstraint(fields=["vehicle", "date"], condition=models.Q(kind="fuel", removed=False),
                                    name="one_fuel_expense_per_vehicle_day"),
        ]

    def audit_values(self):
        return {"kind": self.kind, "category": self.category, "amount": str(self.amount),
                "currency": self.currency, "details": self.details}


class Receipt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(Company, on_delete=models.PROTECT)
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT)
    day = models.DateField()
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    fingerprint = models.CharField(max_length=64)
    image = models.BinaryField()
    facts = models.JSONField()
    reviewed_fields = models.JSONField(default=dict)
    match_key = models.CharField(max_length=64, blank=True)
    expense = models.OneToOneField(Expense, null=True, on_delete=models.PROTECT)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")
    reviewed_at = models.DateTimeField(null=True)
    override_reason = models.CharField(max_length=250, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "fingerprint"], name="unique_company_receipt")
        ]


class ExpenseChange(models.Model):
    expense = models.ForeignKey(Expense, on_delete=models.PROTECT, related_name="changes")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    action = models.CharField(max_length=10)
    reason = models.CharField(max_length=250, blank=True)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)


class DailyMileage(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name="daily_mileage")
    date = models.DateField()
    # An existing entry without a reading records No Movement.
    closing_odometer = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveIntegerField(default=1)

    def distance_from(self, baseline):
        if self.closing_odometer is None:
            return 0
        return self.closing_odometer - baseline

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["vehicle", "date"], name="one_mileage_per_vehicle_day"),
            models.CheckConstraint(condition=models.Q(closing_odometer__gte=0), name="nonnegative_closing_odometer"),
        ]


class MileageChange(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT)
    date = models.DateField()
    action = models.CharField(max_length=10)
    previous_reading = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    new_reading = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reason = models.CharField(max_length=250, blank=True)
    recorded_at = models.DateTimeField(auto_now_add=True)
