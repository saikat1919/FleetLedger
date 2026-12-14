from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as DjangoUserManager
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models


def validate_time_zone(value):
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValidationError("Enter a valid time zone, such as Asia/Dhaka.")


class Company(models.Model):
    name = models.CharField(max_length=150)
    currency = models.CharField(
        max_length=3,
        default="BDT",
        validators=[
            RegexValidator(r"\A[A-Z]{3}\Z", "Enter a three-letter currency code, such as BDT.")
        ],
    )
    time_zone = models.CharField(
        max_length=64,
        default="Asia/Dhaka",
        validators=[validate_time_zone],
    )
    is_active = models.BooleanField(default=True, verbose_name="active")

    def __str__(self):
        return self.name


class UserRole(models.TextChoices):
    PLATFORM_ADMIN = "platform_admin", "Platform Super Admin"
    COMPANY_ADMIN = "company_admin", "Company Admin"
    MANAGER = "manager", "Manager"


class UserManager(DjangoUserManager):
    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields["role"] = UserRole.PLATFORM_ADMIN
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    company = models.ForeignKey(
        Company,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="users",
    )
    role = models.CharField(max_length=20, choices=UserRole.choices, default=UserRole.MANAGER)
    must_change_password = models.BooleanField(default=False)

    objects = UserManager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        role=UserRole.PLATFORM_ADMIN,
                        company__isnull=True,
                        is_staff=True,
                        is_superuser=True,
                    )
                    | models.Q(
                        role__in=[UserRole.COMPANY_ADMIN, UserRole.MANAGER],
                        company__isnull=False,
                        is_staff=False,
                        is_superuser=False,
                    )
                ),
                name="user_role_matches_company_scope",
            ),
            models.UniqueConstraint(
                fields=["company"],
                condition=models.Q(role=UserRole.COMPANY_ADMIN),
                name="one_admin_per_company",
            ),
        ]


class AuditEvent(models.Model):
    # Administrative changes without a separate history table.
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="audit_events")
    actor = models.ForeignKey(User, on_delete=models.PROTECT)
    action = models.CharField(max_length=80)
    target = models.CharField(max_length=200)
    details = models.CharField(max_length=250, blank=True)
    recorded_at = models.DateTimeField(auto_now_add=True)


def record_admin_change(actor, action, target, details=""):
    AuditEvent.objects.create(company=actor.company, actor=actor, action=action, target=target, details=details)
