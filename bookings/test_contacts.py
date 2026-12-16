from unittest.mock import patch

from django.test import Client
from django.urls import reverse

from accounts.models import Company, User, UserRole
from .models import Booking
from .test_dispatch import DispatchTestCase


class ShipmentContactTests(DispatchTestCase):
    def setUp(self):
        super().setUp()
        self.edit = {
            "action": "contacts", "revision": 2, "request_note": "Customer called the depot",
            "pickup_name": "Ayesha", "pickup_phone": "+880 1712 345678", "pickup_instructions": "North gate",
            "delivery_name": "Jamal", "delivery_phone": "01801234567", "delivery_instructions": "Use lift 2",
        }

    def test_update_keeps_booking_and_shows_current_details_only_to_authorized_people(self):
        self.assertContains(self.client.get(self.review), "Update contacts and access instructions")
        data = {**self.edit, "pickup_address": "Different road", "goods": "Changed", "status": "delivered"}
        self.assertRedirects(self.client.post(self.review, data), self.review)
        self.client.post(self.review, data)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.review_revision, 3)
        self.assertEqual(self.booking.status, "confirmed")
        self.assertEqual(self.booking.pickup_address, "Lake Road")
        self.assertEqual(self.booking.goods, "Bottles")
        self.assertEqual(self.booking.pickup_name, "Sam")
        self.assertEqual(self.booking.reservations.get(released_at=None), self.slot)
        self.assertEqual(self.booking.contact_updates.get().actor, self.admin)
        audit = self.company.audit_events.get(action="Shipment contacts and instructions updated")
        self.assertEqual(audit.target, self.booking.reference)
        self.assertEqual(audit.actor, self.admin)
        self.assertEqual(self.booking.events.filter(message__startswith="Shipment contacts").count(), 1)
        for page in [self.browser.get(self.detail), self.staff.get(self.progress),
                     self.staff.get(reverse("bookings:assigned"))]:
            for value in ["Ayesha", "+880 1712 345678", "North gate", "Jamal", "01801234567", "Use lift 2"]:
                self.assertContains(page, value)
            self.assertNotContains(page, self.booking.pickup_phone)
            self.assertNotContains(page, self.edit["request_note"])
        inbox = self.browser.get(reverse("customers:notifications"))
        self.assertContains(inbox, "Shipment contacts")
        for value in ["01801234567", "North gate", self.edit["request_note"]]:
            self.assertNotContains(inbox, value)
        self.vehicle.assignments.filter(role="manager").update(ended_at=self.now)
        self.assertNotContains(self.staff.get(reverse("bookings:assigned")), "North gate")
        self.assertEqual(self.staff.get(self.progress).status_code, 404)

    def test_revisions_preserve_history_without_replacing_latest_trip_update(self):
        self.post("to_pickup", note="Left depot")
        self.client.post(self.review, {**self.edit, "revision": 3})
        current = self.client.get(self.review).context["contact_form"].initial
        self.assertEqual(current["delivery_name"], "Jamal")
        self.assertNotIn("request_note", current)
        self.client.post(self.review, {**self.edit, "revision": 4, "request_note": "Customer visited office",
                                       "delivery_name": "Rina", "pickup_instructions": ""})
        self.assertEqual(self.booking.contact_updates.count(), 2)
        self.assertEqual(self.booking.latest_progress.kind, "to_pickup")
        review = self.client.get(self.review)
        for value in ["Original request", "Jamal", "Rina", "North gate", "Customer visited office", self.edit["request_note"]]:
            self.assertContains(review, value)
        detail = self.browser.get(self.detail)
        self.assertContains(detail, "Rina")
        self.assertNotContains(detail, "Jamal")
        self.assertNotContains(detail, "North gate")

    def test_invalid_unchanged_and_closed_requests_are_rejected(self):
        for change in [{"pickup_phone": "bad"}, {"delivery_phone": "123"}, {"pickup_name": " "},
                       {"delivery_instructions": "x" * 301}, {"request_note": " "}]:
            response = self.client.post(self.review, {**self.edit, **change})
            self.assertTrue(response.context["contact_form"].errors)
        current = self.client.get(self.review).context["contact_form"].initial
        self.assertContains(self.client.post(self.review, {**self.edit, **current}), "Change a contact")
        for status in Booking.HISTORY:
            Booking.objects.filter(pk=self.booking.pk).update(status=status)
            self.assertNotContains(self.client.get(self.review), "Save shipment details")
            self.client.post(self.review, self.edit)
        self.assertFalse(self.booking.contact_updates.exists())

    def test_access_and_audit_failure(self):
        self.assertEqual(self.staff.post(self.review, self.edit).status_code, 403)
        self.assertEqual(self.browser.post(self.review, self.edit).status_code, 302)
        other = Company.objects.create(name="Another company")
        outsider = User.objects.create_user(username="outsider", company=other, role=UserRole.COMPANY_ADMIN)
        visitor = Client()
        visitor.force_login(outsider)
        self.assertEqual(visitor.post(self.review, self.edit).status_code, 404)
        with patch("bookings.review.record_admin_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(self.review, self.edit)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.review_revision, 2)
        self.assertFalse(self.booking.contact_updates.exists())
        self.assertFalse(self.booking.events.filter(message__startswith="Shipment contacts").exists())
