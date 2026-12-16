from datetime import timedelta
from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from .availability import schedule_problem
from .models import DeliveryConfirmation
from .test_dispatch import DispatchTestCase


class DeliveryTests(DispatchTestCase):
    def start_trip(self):
        self.post("to_pickup")
        self.now += timedelta(minutes=5)
        self.post("picked_up")
        self.now += timedelta(minutes=5)
        self.post("in_transit")

    def deliver(self, browser=None, **fields):
        data = {"receiver_name": "Rina Das", "handed_over_at": self.at_hour(14),
                "remarks": "Four boxes received", **fields}
        with patch("bookings.delivery.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.start.replace(hour=15)
            return self.post("deliver", browser, **data)

    def test_manager_handover_releases_both_resources_and_shows_customer_receipt(self):
        self.start_trip()
        self.assertContains(self.staff.get(self.progress), "Confirm delivery")
        response = self.deliver(self.staff)
        self.assertRedirects(response, reverse("bookings:assigned"))
        self.booking.refresh_from_db()
        self.slot.refresh_from_db()
        self.assertEqual(self.booking.status, "delivered")
        receipt = self.booking.delivery
        self.assertEqual(receipt.reservation, self.slot)
        self.assertEqual(receipt.recorded_by, self.account)
        self.assertEqual(receipt.handed_over_at, self.start.replace(hour=14))
        self.assertEqual(receipt.recorded_at, self.start.replace(hour=15))
        self.assertEqual(self.slot.released_at, receipt.recorded_at)
        event = self.booking.events.get(kind="delivered")
        self.assertEqual(event.occurred_at, receipt.handed_over_at)
        self.assertEqual(event.actor, self.account)
        self.assertEqual(event.recorded_at, receipt.recorded_at)
        self.assertFalse(schedule_problem(self.company, self.vehicle, self.driver,
                                          self.slot.starts_at, self.slot.ends_at))
        self.assertNotContains(self.staff.get(reverse("bookings:assigned")), self.booking.reference)
        self.assertNotContains(self.client.get(reverse("bookings:schedule")), self.booking.reference)
        self.assertNotContains(self.client.get(reverse("bookings:queue"), {"stage": "active"}), self.booking.reference)
        history = self.client.get(reverse("bookings:queue"), {"stage": "delivered"})
        self.assertContains(history, self.booking.reference)
        self.assertContains(history, "Rina Das")
        self.assertContains(self.client.get(self.review), "Recorded by manager")
        inbox = self.browser.get(reverse("customers:notifications"))
        for event in ["On the way to pickup", "Picked up", "In transit", "Handover confirmed by company staff"]:
            self.assertContains(inbox, event, count=1)
        self.assertNotContains(inbox, "Recorded by manager")
        page = self.browser.get(self.detail)
        for value in ["River Transport staff", "Rina Das", "2:00:00 PM", "Four boxes received",
                      "dispatch@example.com", "Awaiting payment confirmation"]:
            self.assertContains(page, value)
        for value in ["Private driver", "Private truck", "Recorded by manager", "Request cancellation",
                      "Request received. Pickup", "Manage booking"]:
            self.assertNotContains(page, value)
        dashboard = self.browser.get(reverse("customers:my_bookings"))
        self.assertContains(dashboard, "Rina Das")
        self.assertContains(dashboard, "3500.25 INR")
        self.assertNotContains(dashboard, "Requested pickup")

    def test_admin_delivery_now_and_repeated_submission(self):
        self.start_trip()
        self.assertRedirects(self.deliver(handed_over_at="", remarks=""), self.review)
        result = self.deliver(receiver_name="New name", revision=5)
        self.assertRedirects(result, self.review)
        receipt = DeliveryConfirmation.objects.get()
        self.assertEqual(receipt.receiver_name, "Rina Das")
        self.assertEqual(receipt.recorded_by, self.admin)
        self.assertEqual(receipt.handed_over_at, receipt.recorded_at)
        self.assertEqual(receipt.remarks, "")
        self.assertEqual(self.booking.events.filter(kind="delivered").count(), 1)
        self.assertEqual(self.company.audit_events.filter(action="Delivery confirmed").count(), 1)
        self.assertEqual(self.post("delay", note="Late", eta_unavailable="on").status_code, 404)
        self.assertEqual(self.staff.get(self.progress).status_code, 404)

    def test_requires_transit_and_current_reservation(self):
        self.assertNotContains(self.client.get(self.progress), "Confirm delivery")
        self.deliver()
        self.post("to_pickup")
        self.post("picked_up")
        self.deliver()
        self.post("in_transit")
        self.deliver(revision=4)
        self.deliver(slot=0)
        self.assertFalse(DeliveryConfirmation.objects.exists())
        self.assertIsNone(self.booking.reservations.get().released_at)

    def test_invalid_receiver_and_handover_times_keep_trip_open(self):
        self.start_trip()
        self.assertContains(self.deliver(receiver_name="  "), "This field is required")
        self.assertContains(self.deliver(handed_over_at=self.at_hour(16)), "cannot be in the future")
        self.assertContains(self.deliver(handed_over_at=self.at_hour(10)), "after the last trip update")
        self.now = self.start.replace(hour=14)
        self.post("update", note="At the gate")
        self.assertContains(self.deliver(), "after the last trip update")
        self.assertFalse(DeliveryConfirmation.objects.exists())
        self.assertIsNone(self.booking.reservations.get().released_at)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "in_transit")

    def test_customer_other_company_and_former_manager_cannot_confirm(self):
        self.start_trip()
        self.assertEqual(self.deliver(self.browser).status_code, 302)
        other = Company.objects.create(name="Other")
        outsider = User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN)
        self.client.force_login(outsider)
        self.assertEqual(self.deliver().status_code, 404)
        self.vehicle.assignments.filter(role="manager").update(ended_at=self.now)
        self.assertEqual(self.deliver(self.staff).status_code, 404)
        self.assertFalse(DeliveryConfirmation.objects.exists())

    def test_csrf_required_and_failed_audit_rolls_back_delivery(self):
        self.start_trip()
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.admin)
        self.assertEqual(self.deliver(protected).status_code, 403)
        with patch("bookings.delivery.record_admin_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.deliver()
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "in_transit")
        self.assertFalse(DeliveryConfirmation.objects.exists())
        self.assertFalse(self.booking.events.filter(kind="delivered").exists())
        self.assertIsNone(self.booking.reservations.get().released_at)

    def test_admin_dispute_notes_are_private_and_customer_update_is_optional(self):
        self.start_trip()
        self.deliver()
        self.booking.refresh_from_db()
        data = {"action": "delivery_note", "revision": self.booking.review_revision, "note": "Internal investigation"}
        self.assertEqual(self.staff.post(self.review, data).status_code, 403)
        self.client.post(self.review, data)
        self.client.post(self.review, data)
        self.assertEqual(self.booking.internal_notes.count(), 1)
        self.assertFalse(self.booking.events.filter(kind="delivery_note").exists())
        self.client.post(self.review, {**data, "revision": data["revision"] + 1, "note": "Called driver",
                                      "customer_update": "Receipt checked with recipient."})
        self.assertContains(self.client.get(self.review), "Internal investigation")
        page = self.browser.get(self.detail)
        self.assertNotContains(page, "Internal investigation")
        self.assertNotContains(page, "Called driver")
        self.assertContains(page, "Receipt checked with recipient.")
        self.assertContains(page, "Rina Das")
        self.assertEqual(self.booking.events.filter(kind="delivered").count(), 1)
