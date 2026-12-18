import uuid

from django.db import models
from django.utils import timezone

from accounts.models import Company


class CompanyBookingProfile(models.Model):
    company = models.OneToOneField(Company, on_delete=models.PROTECT, related_name="booking_profile")
    slug = models.SlugField(max_length=80, unique=True)
    display_name = models.CharField(max_length=150)
    service_areas = models.TextField(max_length=600, blank=True)
    pickup_areas = models.TextField(max_length=600, blank=True)
    delivery_areas = models.TextField(max_length=600, blank=True)
    show_in_search = models.BooleanField(default=True)
    contact = models.CharField(max_length=200, blank=True)
    # Public options are managed separately from the company's individual vehicles.
    vehicle_types = models.JSONField(default=list, blank=True)
    is_published = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=0)

    def __str__(self):
        return self.display_name

    @property
    def pickup_locations(self):
        return self.pickup_areas or self.service_areas

    @property
    def delivery_locations(self):
        return self.delivery_areas or self.service_areas


def booking_reference():
    return "FL-" + uuid.uuid4().hex[:12].upper()


class Booking(models.Model):
    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        QUOTED = "quoted", "Quoted"
        CONFIRMED = "confirmed", "Confirmed"
        TO_PICKUP = "to_pickup", "On the way to pickup"
        PICKED_UP = "picked_up", "Picked up"
        IN_TRANSIT = "in_transit", "In transit"
        DELIVERED = "delivered", "Delivered"
        DELIVERY_FAILED = "delivery_failed", "Delivery failed"
        CANCELLED = "cancelled", "Cancelled"
        DECLINED = "declined", "Declined"

    ACTIVE_TRIPS = (Status.TO_PICKUP, Status.PICKED_UP, Status.IN_TRANSIT)
    SCHEDULED = (Status.CONFIRMED, *ACTIVE_TRIPS)
    ACTIVE_BOOKINGS = (Status.REQUESTED, Status.QUOTED, *SCHEDULED)
    HISTORY = (Status.DELIVERED, Status.DELIVERY_FAILED, Status.CANCELLED, Status.DECLINED)

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="bookings")
    customer = models.ForeignKey("customers.CustomerAccount", on_delete=models.PROTECT, related_name="bookings")
    reference = models.CharField(max_length=20, unique=True, default=booking_reference, editable=False)
    submission_id = models.UUIDField(unique=True, editable=False)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.REQUESTED)
    requested_at = models.DateTimeField(auto_now_add=True)
    terms_version = models.CharField(max_length=30)
    feasibility_checked_at = models.DateTimeField(null=True, blank=True)
    review_revision = models.PositiveIntegerField(default=0)
    recovery_pending = models.BooleanField(default=False)
    public_vehicle_label = models.CharField(max_length=80, blank=True)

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

    @property
    def needs_recovery(self):
        return self.recovery_pending and self.status in self.ACTIVE_BOOKINGS

    @property
    def current_contacts(self):
        # The request preview uses an unsaved booking.
        if not self.pk:
            return self
        return self.contact_updates.first() or self

    @property
    def is_active_trip(self):
        return self.status in self.ACTIVE_TRIPS

    @property
    def awaiting_pickup(self):
        return self.status in (self.Status.CONFIRMED, self.Status.TO_PICKUP)

    @property
    def has_cargo(self):
        return self.status in (self.Status.PICKED_UP, self.Status.IN_TRANSIT)

    @property
    def open_incidents(self):
        return [incident for incident in self.incidents.all() if not incident.closed_at]

    def release_reservation(self, now, actor):
        reason = self.get_status_display()
        self.reservations.filter(released_at=None).update(released_at=now, release_reason=reason)
        self.quotes.filter(status="open").update(status="closed", closed_at=now)
        self.changes.filter(status="pending").update(status="closed", decided_at=now)
        self.incidents.filter(closed_at=None).update(closed_at=now, closed_by=actor, resolution=reason)

    @property
    def timeline(self):
        # A correction takes the original event's place, including its order for tied times.
        current = {}
        for event in self.events.all():
            key = event.corrects_id or event.pk
            if key not in current or event.pk > current[key].pk:
                current[key] = event
        return sorted(current.values(), key=lambda event: (event.occurred_at, event.corrects_id or event.pk))

    @property
    def latest_progress(self):
        for event in reversed(self.timeline):
            if event.kind == "rescheduled":
                return None
            if event.kind:
                return event

    @property
    def agreed_quote(self):
        for quote in self.quotes.all():
            if quote.status == BookingQuote.Status.ACCEPTED:
                return quote

    @property
    def active_payment(self):
        for payment in self.payments.all():
            if payment.reversed_at is None:
                return payment

    @property
    def pending_cancellation(self):
        for change in self.changes.all():
            if change.kind == "cancel" and change.status == "pending":
                return change

    @property
    def pending_reschedule(self):
        for change in self.changes.all():
            if change.kind == "reschedule" and change.status == "pending":
                return change


class ShipmentContactUpdate(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="contact_updates")
    actor = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    request_note = models.CharField(max_length=200)
    pickup_name = models.CharField(max_length=150)
    pickup_phone = models.CharField(max_length=30)
    pickup_instructions = models.CharField(max_length=300, blank=True)
    delivery_name = models.CharField(max_length=150)
    delivery_phone = models.CharField(max_length=30)
    delivery_instructions = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-pk"]


class BookingChangeRequest(models.Model):
    class Kind(models.TextChoices):
        WITHDRAW = "withdraw", "Withdrawal"
        CANCEL = "cancel", "Cancellation"
        RESCHEDULE = "reschedule", "Reschedule"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"
        EXPIRED = "expired", "Expired"
        UNAVAILABLE = "unavailable", "Unavailable"
        CLOSED = "closed", "Closed"

    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="changes")
    kind = models.CharField(max_length=15, choices=Kind.choices)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.PENDING)
    customer = models.ForeignKey("customers.CustomerAccount", on_delete=models.PROTECT, null=True)
    requested_by_admin = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, related_name="+")
    requested_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=180, blank=True)
    pickup_start = models.DateTimeField(null=True)
    pickup_end = models.DateTimeField(null=True)
    decided_by_admin = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, related_name="+")
    decided_at = models.DateTimeField(null=True)
    decision_reason = models.CharField(max_length=180, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["booking", "kind"], condition=models.Q(status="pending"),
                                    name="one_pending_change_per_kind"),
        ]


class BookingQuote(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        ACCEPTED = "accepted", "Accepted"
        REPLACED = "replaced", "Replaced"
        UNAVAILABLE = "unavailable", "Unavailable"
        SUPERSEDED = "superseded", "Superseded"
        EXPIRED = "expired", "Expired"
        DECLINED = "declined", "Declined by customer"
        CLOSED = "closed", "Closed by company"

    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="quotes")
    change = models.ForeignKey(BookingChangeRequest, on_delete=models.PROTECT, null=True, related_name="proposals")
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


class BookingReservation(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="reservations")
    quote = models.ForeignKey(BookingQuote, on_delete=models.PROTECT, related_name="reservations")
    accepted_by = models.ForeignKey("customers.CustomerAccount", on_delete=models.PROTECT)
    accepted_at = models.DateTimeField()
    vehicle = models.ForeignKey("vehicles.Vehicle", on_delete=models.PROTECT)
    driver = models.ForeignKey("employees.Employee", on_delete=models.PROTECT)
    manager = models.ForeignKey("employees.Employee", on_delete=models.PROTECT, related_name="+")
    assigned_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True)
    assigned_at = models.DateTimeField()
    usable_capacity_kg = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    expected_end = models.DateTimeField(null=True, blank=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    released_at = models.DateTimeField(null=True, blank=True)
    release_reason = models.CharField(max_length=250, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["booking"], condition=models.Q(released_at=None),
                                    name="one_active_reservation_per_booking"),
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")),
                                   name="reservation_times_in_order"),
        ]


class DeliveryConfirmation(models.Model):
    booking = models.OneToOneField(Booking, on_delete=models.PROTECT, related_name="delivery")
    reservation = models.OneToOneField(BookingReservation, on_delete=models.PROTECT, related_name="delivery")
    receiver_name = models.CharField(max_length=150)
    handed_over_at = models.DateTimeField()
    remarks = models.CharField(max_length=500, blank=True)
    recorded_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    recorded_at = models.DateTimeField()


class BookingRevenue(models.Model):
    class Mode(models.TextChoices):
        ADD = "add", "Added to daily income"
        LINK = "link", "Already included in daily income"

    # Freeze the delivery facts independently of later payments or crew changes.
    booking = models.OneToOneField(Booking, on_delete=models.PROTECT, related_name="revenue")
    vehicle = models.ForeignKey("vehicles.Vehicle", on_delete=models.PROTECT)
    recognition_date = models.DateField(db_index=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    income = models.ForeignKey("operations.DailyIncome", on_delete=models.PROTECT, null=True,
                               related_name="booking_contributions")
    mode = models.CharField(max_length=8, choices=Mode.choices, blank=True)
    replaced_no_income = models.BooleanField(default=False)
    linked_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True)
    linked_at = models.DateTimeField(null=True)
    exception = models.CharField(max_length=250, blank=True)
    revision = models.PositiveIntegerField(default=1)


def mock_payment_reference():
    return "DEMO-" + uuid.uuid4().hex[:12].upper()


class MockPayment(models.Model):
    class Method(models.TextChoices):
        CARD = "card", "Card"
        WALLET = "wallet", "Mobile wallet"
        TRANSFER = "transfer", "Bank transfer"
        CASH = "cash", "Cash"
        OTHER = "other", "Other"

    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="payments")
    reference = models.CharField(max_length=20, default=mock_payment_reference, unique=True, editable=False)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    method = models.CharField(max_length=12, choices=Method.choices)
    paid_at = models.DateTimeField()
    recorded_at = models.DateTimeField(default=timezone.now)
    customer = models.ForeignKey("customers.CustomerAccount", on_delete=models.PROTECT, null=True)
    recorded_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, related_name="+")
    reversed_at = models.DateTimeField(null=True)
    reversed_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, related_name="+")
    reversal_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["booking"], condition=models.Q(reversed_at=None),
                                    name="one_active_mock_payment"),
            models.CheckConstraint(
                condition=(models.Q(customer=None, recorded_by__isnull=False)
                           | models.Q(customer__isnull=False, recorded_by=None)),
                name="one_mock_payment_actor",
            ),
        ]


class BookingIncident(models.Model):
    class Category(models.TextChoices):
        BREAKDOWN = "breakdown", "Vehicle breakdown"
        PICKUP = "pickup", "Missed pickup"
        RECIPIENT = "recipient", "Recipient unavailable"
        OTHER = "other", "Other disruption"

    class Impact(models.TextChoices):
        INTERNAL = "internal", "No change to customer service"
        AFFECTED = "affected", "Service affected"
        DELAYED = "delayed", "Service delayed"

    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="incidents")
    reservation = models.ForeignKey(BookingReservation, on_delete=models.PROTECT)
    category = models.CharField(max_length=20, choices=Category.choices)
    impact = models.CharField(max_length=20, choices=Impact.choices)
    details = models.CharField(max_length=1000)
    reported_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    reported_at = models.DateTimeField()
    closed_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+", null=True)
    closed_at = models.DateTimeField(null=True)
    resolution = models.CharField(max_length=1000, blank=True)

    class Meta:
        ordering = ["-reported_at", "-pk"]

    def __str__(self):
        return f"#{self.pk} · {self.get_category_display()}"


class DeliveryFailure(models.Model):
    booking = models.OneToOneField(Booking, on_delete=models.PROTECT, related_name="failure")
    incident = models.OneToOneField(BookingIncident, on_delete=models.PROTECT)
    reservation = models.OneToOneField(BookingReservation, on_delete=models.PROTECT)
    failed_at = models.DateTimeField()
    reason = models.CharField(max_length=200)
    disposition = models.CharField(max_length=1000)
    verified_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    recorded_at = models.DateTimeField()


class AvailabilityBlock(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="availability_blocks")
    vehicle = models.ForeignKey("vehicles.Vehicle", on_delete=models.PROTECT, null=True, blank=True)
    driver = models.ForeignKey("employees.Employee", on_delete=models.PROTECT, null=True, blank=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    reason = models.CharField(max_length=250)
    created_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")),
                                   name="block_times_in_order"),
            models.CheckConstraint(
                condition=(models.Q(vehicle=None, driver__isnull=False) | models.Q(driver=None, vehicle__isnull=False)),
                name="block_one_resource",
            ),
        ]


class BookingEvent(models.Model):
    CORRECTABLE = (*Booking.ACTIVE_TRIPS, "delay", "update", "delivered", "delivery_failed")

    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="events")
    corrects = models.ForeignKey("self", on_delete=models.PROTECT, related_name="corrections", null=True)
    customer_note = models.CharField(max_length=500, blank=True)
    # Each public event is also one notice for the booking's sole customer.
    read_at = models.DateTimeField(null=True, blank=True)
    incident = models.ForeignKey(BookingIncident, on_delete=models.PROTECT, related_name="updates", null=True)
    occurred_at = models.DateTimeField(default=timezone.now)
    recorded_at = models.DateTimeField(default=timezone.now)
    actor = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True)
    kind = models.CharField(max_length=20, blank=True)
    audit_reason = models.CharField(max_length=200, blank=True)
    eta = models.DateTimeField(null=True, blank=True)
    eta_unavailable = models.BooleanField(default=False)
    message = models.CharField(max_length=250)

    class Meta:
        ordering = ["occurred_at", "pk"]

    @property
    def can_correct(self):
        return self.kind in self.CORRECTABLE and not self.corrects_id


class DeliveryUpdateDraft(models.Model):
    reservation = models.ForeignKey(BookingReservation, on_delete=models.PROTECT)
    author = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    revision = models.PositiveIntegerField()
    source_event = models.ForeignKey(BookingEvent, on_delete=models.PROTECT, null=True, related_name="+")
    eta = models.DateTimeField(null=True)
    # Keep the editable content only while the draft is open.
    content = models.JSONField(default=dict)
    status = models.CharField(max_length=16, default="ready")
    approved_event = models.OneToOneField(BookingEvent, on_delete=models.PROTECT, null=True, related_name="+")


class BookingNote(models.Model):
    # Private notes are kept separate from the customer timeline.
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="internal_notes")
    author = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    body = models.CharField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-pk"]
