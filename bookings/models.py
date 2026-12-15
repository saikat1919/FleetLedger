import uuid

from django.db import models

from accounts.models import Company


class CompanyBookingProfile(models.Model):
    company = models.OneToOneField(Company, on_delete=models.PROTECT, related_name="booking_profile")
    slug = models.SlugField(max_length=80, unique=True)
    display_name = models.CharField(max_length=150)
    service_areas = models.TextField(max_length=600, blank=True)
    contact = models.CharField(max_length=200, blank=True)
    # Public options are managed separately from the company's individual vehicles.
    vehicle_types = models.JSONField(default=list, blank=True)
    is_published = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=0)

    def __str__(self):
        return self.display_name


def booking_reference():
    return "FL-" + uuid.uuid4().hex[:12].upper()


class Booking(models.Model):
    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        QUOTED = "quoted", "Quoted"
        DECLINED = "declined", "Declined"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="bookings")
    customer = models.ForeignKey("customers.CustomerAccount", on_delete=models.PROTECT, related_name="bookings")
    reference = models.CharField(max_length=20, unique=True, default=booking_reference, editable=False)
    submission_id = models.UUIDField(unique=True, editable=False)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.REQUESTED)
    requested_at = models.DateTimeField(auto_now_add=True)
    terms_version = models.CharField(max_length=30)
    feasibility_checked_at = models.DateTimeField(null=True, blank=True)
    review_revision = models.PositiveIntegerField(default=0)

    # Keep the public details and shipment contacts as they were when submitted.
    company_name = models.CharField(max_length=150)
    company_contact = models.CharField(max_length=200)
    time_zone = models.CharField(max_length=64)
    pickup_start = models.DateTimeField()
    pickup_end = models.DateTimeField()
    pickup_address = models.CharField(max_length=300)
    pickup_area = models.CharField(max_length=120)
    pickup_name = models.CharField(max_length=150)
    pickup_phone = models.CharField(max_length=30)
    pickup_instructions = models.CharField(max_length=300, blank=True)
    delivery_address = models.CharField(max_length=300)
    delivery_area = models.CharField(max_length=120)
    delivery_name = models.CharField(max_length=150)
    delivery_phone = models.CharField(max_length=30)
    delivery_instructions = models.CharField(max_length=300, blank=True)
    goods = models.CharField(max_length=500)
    package_count = models.PositiveIntegerField()
    weight_kg = models.DecimalField(max_digits=10, decimal_places=2)
    dimensions = models.CharField(max_length=150, blank=True)
    handling_instructions = models.CharField(max_length=300, blank=True)
    loading_notes = models.CharField(max_length=300, blank=True)
    vehicle_type = models.CharField(max_length=80)

    def __str__(self):
        return self.reference


class BookingQuote(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        SUPERSEDED = "superseded", "Superseded"
        EXPIRED = "expired", "Expired"
        DECLINED = "declined", "Declined by customer"
        CLOSED = "closed", "Closed by company"

    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="quotes")
    revision = models.PositiveIntegerField()
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.OPEN)
    issued_at = models.DateTimeField()
    issued_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    closed_at = models.DateTimeField(null=True)
    vehicle = models.ForeignKey("vehicles.Vehicle", on_delete=models.PROTECT)
    driver = models.ForeignKey("employees.Employee", on_delete=models.PROTECT, related_name="+")
    manager = models.ForeignKey("employees.Employee", on_delete=models.PROTECT, related_name="+")
    vehicle_type = models.CharField(max_length=80)
    capacity = models.CharField(max_length=80)
    pickup_start = models.DateTimeField()
    pickup_end = models.DateTimeField()
    delivery_start = models.DateTimeField()
    delivery_end = models.DateTimeField()
    turnaround_minutes = models.PositiveIntegerField(default=0)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    service = models.CharField(max_length=500)
    terms = models.CharField(max_length=1000)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ["-revision"]
        constraints = [
            models.UniqueConstraint(fields=["booking", "revision"], name="unique_booking_quote_revision"),
            models.UniqueConstraint(fields=["booking"], condition=models.Q(status="open"),
                                    name="one_open_quote_per_booking"),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_quote_amount"),
        ]


class BookingEvent(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="events")
    occurred_at = models.DateTimeField(auto_now_add=True)
    message = models.CharField(max_length=250)

    class Meta:
        ordering = ["pk"]


class BookingNote(models.Model):
    # Private notes are kept separate from the customer timeline.
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="internal_notes")
    author = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    body = models.CharField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-pk"]
