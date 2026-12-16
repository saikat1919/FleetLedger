from zoneinfo import ZoneInfo

from django import forms
from django.utils import timezone

from accounts.models import UserRole, record_admin_change
from employees.working_calendar import finalized
from operations.models import DailyIncome
from .models import Booking, BookingRevenue, DeliveryConfirmation
from .revenue import income_problem


class DeliveryForm(forms.Form):
    receiver_name = forms.CharField(label="Received by", max_length=150)
    handed_over_at = forms.DateTimeField(
        label="Actual handover time", required=False,
        help_text="Leave blank if handing over now.",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1}),
    )
    remarks = forms.CharField(label="Delivery remarks for the customer (optional)", max_length=500,
                              required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, booking, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.booking = booking
        if booking.needs_recovery:
            self.fields["handed_over_at"].required = True
            self.fields["handed_over_at"].help_text = "Enter the verified handover time."
            self.fields["verified"] = forms.BooleanField(label="I verified the handover after the service disruption.")

    def clean_handed_over_at(self):
        now = timezone.now()
        handover = self.cleaned_data["handed_over_at"] or now
        if handover > now:
            raise forms.ValidationError("The handover cannot be in the future.")
        events = self.booking.events
        if not events.filter(kind="picked_up").exists() or not events.filter(kind="in_transit").exists():
            raise forms.ValidationError("Record pickup and transit before confirming delivery.")
        if handover <= self.booking.latest_progress.occurred_at:
            raise forms.ValidationError("The handover must be after the last trip update.")
        return handover


def confirm_delivery(slot, actor, data):
    # The progress view holds the reservation lock until all of these changes commit.
    booking = slot.booking
    now = timezone.now()
    DeliveryConfirmation.objects.create(
        booking=booking, reservation=slot, receiver_name=data["receiver_name"],
        handed_over_at=data["handed_over_at"], remarks=data["remarks"], recorded_by=actor, recorded_at=now,
    )
    booking.status = Booking.Status.DELIVERED
    day = timezone.localdate(data["handed_over_at"], ZoneInfo(booking.time_zone))
    revenue = BookingRevenue(booking=booking, vehicle=slot.vehicle, recognition_date=day,
                             amount=slot.quote.amount, currency=slot.quote.currency)
    entry = DailyIncome.objects.filter(vehicle=slot.vehicle, date=day).first()
    revenue.exception = income_problem(revenue, booking.company, entry, finalized(booking.company, day))
    revenue.save()
    booking.release_reservation(now, actor)
    booking.review_revision += 1
    booking.save(update_fields=["status", "review_revision"])
    booking.events.create(kind="delivered", actor=actor, occurred_at=data["handed_over_at"], recorded_at=now,
                          customer_note=data["remarks"],
                          message="Delivered · Handover confirmed by company staff.")
    if actor.role == UserRole.COMPANY_ADMIN:
        record_admin_change(actor, "Delivery confirmed", booking.reference)
