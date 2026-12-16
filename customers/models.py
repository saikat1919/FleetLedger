from django.contrib.auth.base_user import AbstractBaseUser
from django.db import models

from bookings.models import BookingEvent, CompanyBookingProfile


class CustomerAccount(AbstractBaseUser):
    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        DISABLED = "disabled", "Disabled"

    full_name = models.CharField(max_length=150)
    email = models.EmailField(unique=True)
    phone = models.CharField(max_length=30)
    state = models.CharField(max_length=10, choices=State.choices, default=State.ACTIVE)
    session_version = models.PositiveIntegerField(default=0, editable=False)
    verified_at = models.DateTimeField(null=True)
    terms_version = models.CharField(max_length=30)
    accepted_at = models.DateTimeField(auto_now_add=True)

    USERNAME_FIELD = "email"

    def __str__(self):
        return f"Customer #{self.pk}"

    @property
    def is_active(self):
        return self.state == self.State.ACTIVE

    @property
    def notifications(self):
        return BookingEvent.objects.filter(booking__customer=self).select_related("booking").order_by("-recorded_at", "-pk")

    @property
    def unread_notifications(self):
        return self.notifications.filter(read_at=None)

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)


class CustomerAuthToken(models.Model):
    customer = models.ForeignKey(CustomerAccount, on_delete=models.CASCADE, related_name="tokens")
    booking_page = models.ForeignKey(CompanyBookingProfile, on_delete=models.SET_NULL, null=True)
    purpose = models.CharField(max_length=20, default="verify")
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)
    revoked_at = models.DateTimeField(null=True)
    delivery_failed = models.BooleanField(default=False)
