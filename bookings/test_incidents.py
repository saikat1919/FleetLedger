from datetime import timedelta
from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from .models import BookingIncident, CompanyBookingProfile, DeliveryFailure
from .test_dispatch import DispatchTestCase


class IncidentTests(DispatchTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("bookings:incidents", args=[self.booking.reference])
        self.queue = reverse("bookings:queue")
        self.report = {"category": "recipient", "impact": "delayed", "details": "Internal driver log",
                       "explanation": "Recipient unavailable. We will try again."}
        self.failure = {"reason": "Returned to sender", "disposition": "Verified at depot by Robin", "verified": "on"}

    def submit(self, action, browser=None, **fields):
        self.booking.refresh_from_db()
        data = {"action": action, "slot": self.slot.pk, "revision": self.booking.review_revision, **fields}
        with patch("bookings.incidents.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.now
            return (browser or self.client).post(self.url, data)

    def start_trip(self):
        self.post("to_pickup")
        self.post("picked_up")
        self.post("in_transit")
        self.now += timedelta(hours=1)
        self.submit("report", self.staff, **self.report)
        self.failure["incident"] = self.booking.incidents.get().pk
        self.now += timedelta(hours=2)

    def test_report_keeps_reservation_and_separates_staff_details(self):
        self.start_trip()
        report = self.booking.incidents.get()
        self.assertEqual(report.reported_by, self.account)
        self.assertEqual(report.reservation, self.slot)
        self.assertEqual(report.reported_at, self.now - timedelta(hours=2))
        self.assertIn(self.report["explanation"], report.updates.get().message)
        self.assertIsNone(self.booking.reservations.get().released_at)
        self.assertContains(self.staff.get(self.url), "Internal driver log")
        self.assertNotContains(self.staff.get(self.url), "Confirm failure")
        self.assertContains(self.client.get(self.url), "Confirm failure")
        self.assertContains(self.client.get(reverse("bookings:schedule")), "1 open")
        for stage in ["active", "incidents"]:
            page = self.client.get(self.queue, {"stage": stage})
            self.assertContains(page, "1 open")
            self.assertContains(page, self.url)
        for url in [self.detail, reverse("customers:my_bookings")]:
            page = self.browser.get(url)
            self.assertContains(page, self.report["explanation"])
            self.assertContains(page, "ETA unavailable")
            self.assertContains(page, "In transit")
            self.assertNotContains(page, "Internal driver log")

    def test_report_validation_private_records_and_stale_requests(self):
        self.assertContains(self.submit("report", **{**self.report, "explanation": "  "}), "Explain how")
        self.assertContains(self.submit("report", **{**self.report, "impact": "internal"}), "Leave this blank")
        self.submit("report", slot=0, **self.report)
        self.assertFalse(BookingIncident.objects.exists())
        events = self.booking.events.count()
        private = {"impact": "internal", "category": "breakdown", "details": "Private repair", "revision": 2}
        self.submit("report", **private)
        self.submit("report", **private)
        self.assertEqual(self.booking.incidents.count(), 1)
        self.assertEqual(self.booking.events.count(), events)
        self.assertNotContains(self.browser.get(self.detail), "Private repair")
        self.assertContains(self.client.get(self.review), "Private repair")

    def test_before_pickup_admin_can_cancel_but_cannot_fail(self):
        self.post("to_pickup")
        self.submit("report", category="pickup", impact="affected", details="Crew unavailable",
                    explanation="We missed the pickup window.")
        report = self.booking.incidents.get()
        self.assertNotContains(self.client.get(self.url), "Confirm failure")
        self.assertEqual(self.submit("fail", incident=report.pk, **self.failure).status_code, 400)
        self.assertFalse(DeliveryFailure.objects.exists())
        self.assertIsNone(self.booking.reservations.get().released_at)
        self.client.post(self.cancel, {"action": "cancel", "revision": 4, "reason": "Unable to collect"})
        report.refresh_from_db()
        self.assertEqual(report.resolution, "Cancelled")
        self.assertEqual(report.closed_by, self.admin)
        self.assertIsNotNone(self.booking.reservations.get().released_at)

    def test_retry_can_resolve_then_deliver_with_original_reservation(self):
        self.start_trip()
        self.post("update", self.staff, note="Second attempt", eta=self.at_hour(16))
        self.submit("resolve", self.staff, incident=self.failure["incident"], resolution="Driver confirmed access",
                    update="The receiver is available.")
        self.assertIsNone(self.booking.reservations.get().released_at)
        self.assertNotContains(self.client.get(self.queue, {"stage": "incidents"}), self.booking.reference)
        self.assertContains(self.browser.get(self.detail), "The receiver is available.")
        self.assertNotContains(self.browser.get(self.detail), "Driver confirmed access")
        self.assertEqual(self.booking.latest_progress.eta, self.start.replace(hour=16))
        self.submit("fail", **self.failure)
        self.assertFalse(DeliveryFailure.objects.exists())
        self.submit("report", impact="internal", category="other", details="Check delivery")
        with patch("bookings.delivery.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.now + timedelta(hours=1)
            self.post("deliver", self.staff, receiver_name="Rina")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "delivered")
        self.assertEqual(self.booking.delivery.reservation, self.slot)
        self.assertEqual(self.booking.incidents.count(), 2)
        self.assertFalse(self.booking.open_incidents)

    def test_correction_keeps_original_failure_and_disposition(self):
        self.start_trip()
        self.submit("fail", **self.failure)
        self.booking.refresh_from_db()
        event = self.booking.events.get(kind="delivery_failed")
        url = reverse("bookings:correct_event", args=[self.booking.reference, event.pk])
        data = {"reason": "Depot log", "revision": self.booking.review_revision, "note": "Returned to depot"}
        with patch("bookings.corrections.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.now
            self.assertContains(self.client.post(url, {**data, "occurred_at": self.at_hour(10)}), "incident")
        self.assertRedirects(self.client.post(url, data), self.review)
        event.refresh_from_db()
        self.assertEqual(event.customer_note, self.failure["reason"])
        self.assertEqual(self.booking.failure.disposition, self.failure["disposition"])
        self.assertEqual(self.booking.failure.reason, data["note"])
        page = self.browser.get(self.detail)
        self.assertContains(page, data["note"])
        self.assertNotContains(page, self.failure["disposition"])

    def test_failure_requires_open_incident_time_reason_and_verified_disposition(self):
        self.start_trip()
        for invalid in [{"verified": ""}, {"reason": " "}, {"disposition": ""}, {"incident": 0},
                        {"failed_at": self.at_hour(11)}, {"failed_at": self.at_hour(16)}]:
            page = self.submit("fail", **{**self.failure, **invalid})
            self.assertTrue(page.context["failure"].errors)
        self.submit("fail", revision=1, **self.failure)
        self.submit("fail", slot=0, **self.failure)
        self.assertFalse(DeliveryFailure.objects.exists())
        self.assertIsNone(self.booking.reservations.get().released_at)
        self.assertEqual(self.booking.status, "in_transit")

    def test_only_current_authorized_staff_can_report_and_only_admin_can_fail(self):
        self.start_trip()
        self.assertEqual(self.submit("fail", self.staff, **self.failure).status_code, 403)
        self.assertEqual(self.submit("report", self.browser, **self.report).status_code, 302)
        self.vehicle.assignments.filter(role="manager").update(ended_at=self.now)
        self.assertEqual(self.submit("report", self.staff, **self.report).status_code, 404)
        other = Company.objects.create(name="Other")
        stranger = User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN)
        outsider = Client()
        outsider.force_login(stranger)
        self.assertEqual(self.submit("fail", outsider, **self.failure).status_code, 404)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.admin)
        self.assertEqual(self.submit("fail", protected, **self.failure).status_code, 403)
        self.assertEqual(self.booking.incidents.count(), 1)
        self.assertFalse(DeliveryFailure.objects.exists())

    def test_failed_delivery_releases_once_and_preserves_private_disposition(self):
        self.start_trip()
        CompanyBookingProfile.objects.create(company=self.company, slug="river", vehicle_types=["Van"], is_published=True)
        self.assertRedirects(self.submit("fail", failed_at=self.at_hour(13), **self.failure), self.review)
        self.assertRedirects(self.submit("fail", **self.failure), self.review)
        self.booking.refresh_from_db()
        self.slot.refresh_from_db()
        self.assertEqual(self.booking.status, "delivery_failed")
        self.assertEqual(self.slot.released_at, self.now)
        self.assertEqual(self.booking.failure.failed_at, self.start.replace(hour=13))
        self.assertEqual(self.booking.failure.verified_by, self.admin)
        self.assertEqual(self.booking.failure.reservation, self.slot)
        self.assertFalse(self.booking.open_incidents)
        self.assertEqual(self.booking.events.filter(kind="delivery_failed").count(), 1)
        self.assertEqual(self.company.audit_events.filter(action="Delivery failed").count(), 1)
        self.assertContains(self.client.get(self.review), self.failure["disposition"])
        self.assertContains(self.client.get(self.queue, {"stage": "delivery_failed"}), self.booking.reference)
        self.assertNotContains(self.client.get(reverse("bookings:schedule")), self.booking.reference)
        self.assertEqual(self.post("deliver", receiver_name="Rina").status_code, 404)
        self.assertEqual(self.staff.get(self.url).status_code, 404)
        inbox = self.browser.get(reverse("customers:notifications"))
        self.assertContains(inbox, "Delivery failed", count=1)
        self.assertNotContains(inbox, self.failure["disposition"])
        for url in [self.detail, reverse("customers:my_bookings")]:
            page = self.browser.get(url)
            self.assertContains(page, "Delivery failed")
            self.assertContains(page, self.failure["reason"])
            self.assertContains(page, "dispatch@example.com")
            self.assertNotContains(page, self.failure["disposition"])
            self.assertNotContains(page, "Awaiting payment confirmation")
        self.assertContains(self.browser.get(self.detail), reverse("bookings:request", args=["river"]))

    def test_failure_rolls_back_if_audit_cannot_be_saved(self):
        self.start_trip()
        with patch("bookings.incidents.record_admin_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.submit("fail", **self.failure)
        self.booking.refresh_from_db()
        self.assertFalse(DeliveryFailure.objects.exists())
        self.assertTrue(self.booking.open_incidents)
        self.assertEqual(self.booking.status, "in_transit")
        self.assertIsNone(self.booking.reservations.get().released_at)

    def test_admin_can_account_for_goods_after_pickup_even_if_vehicle_is_archived(self):
        self.post("to_pickup")
        self.post("picked_up")
        self.vehicle.is_archived = True
        self.vehicle.save()
        self.submit("report", category="breakdown", impact="affected", details="Vehicle disabled",
                    explanation="The vehicle broke down.")
        self.now += timedelta(hours=1)
        self.submit("fail", incident=self.booking.incidents.get().pk, **self.failure)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "delivery_failed")
        self.assertEqual(self.booking.failure.reservation.vehicle, self.vehicle)
        self.assertEqual(self.booking.failure.incident.updates.count(), 2)
