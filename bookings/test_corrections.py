from datetime import timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from .test_dispatch import DispatchTestCase


class CorrectionTests(DispatchTestCase):
    def setUp(self):
        super().setUp()
        self.post("to_pickup", self.staff, note="Old gate")
        self.event = self.booking.events.get(kind="to_pickup")
        self.url = reverse("bookings:correct_event", args=[self.booking.reference, self.event.pk])
        self.data = {"reason": "Private radio log", "revision": 3, "note": "North gate"}

    def test_original_and_revisions_are_preserved_but_only_latest_is_shown_on_trip(self):
        self.assertContains(self.client.get(self.review), self.url)
        self.assertContains(self.client.get(self.url), "Old gate")
        self.assertRedirects(self.client.post(self.url, self.data), self.review)
        self.client.post(self.url, self.data)
        correction = self.event.corrections.get()
        self.assertEqual(correction.actor, self.admin)
        self.assertEqual(correction.audit_reason, self.data["reason"])
        self.assertEqual(correction.occurred_at, self.event.occurred_at)
        self.assertEqual(self.booking.latest_progress, correction)
        self.event.refresh_from_db()
        self.assertEqual(self.event.actor, self.account)
        self.assertIn("Old gate", self.event.message)
        self.assertEqual(self.company.audit_events.filter(action="Trip milestone corrected").count(), 1)
        self.assertContains(self.client.get(self.url), "North gate")
        self.client.post(self.url, {**self.data, "revision": 4, "note": "East gate"})
        self.assertEqual(self.event.corrections.count(), 2)
        review = self.client.get(self.review)
        for value in ["Old gate", "North gate", "East gate", "Private radio log"]:
            self.assertContains(review, value)
        for page in [self.browser.get(self.detail), self.staff.get(self.progress)]:
            self.assertContains(page, "East gate")
            for value in ["Old gate", "North gate", "Private radio log"]:
                self.assertNotContains(page, value)
        inbox = self.browser.get(reverse("customers:notifications"))
        self.assertContains(inbox, "Correction")
        self.assertNotContains(inbox, "Private radio log")

    def test_corrected_time_controls_later_updates_and_stable_order(self):
        self.now += timedelta(minutes=30)
        at = self.now.astimezone(ZoneInfo(self.booking.time_zone)).strftime("%Y-%m-%dT%H:%M:%S")
        with patch("bookings.corrections.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.now
            for value in [self.at_hour(9), self.at_hour(11)]:
                page = self.client.post(self.url, {**self.data, "occurred_at": value})
                self.assertIn("occurred_at", page.context["form"].errors)
            self.assertRedirects(self.client.post(self.url, {**self.data, "occurred_at": at}), self.review)
        self.assertEqual(self.booking.latest_progress.occurred_at, self.now)
        self.assertContains(self.post("picked_up", occurred_at=self.at_hour(10), audit_reason="Late"), "last trip update")
        self.post("picked_up")
        self.client.post(self.url, {**self.data, "revision": 5, "note": "New gate"})
        self.assertEqual(self.booking.latest_progress.kind, "picked_up")
        self.assertIn("New gate", self.booking.timeline[-2].message)
        with patch("bookings.corrections.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.now + timedelta(hours=1)
            result = self.client.post(self.url, {**self.data, "revision": 6, "occurred_at": self.at_hour(11)})
            self.assertContains(result, "next one")

    def test_permission_target_and_input_checks(self):
        self.assertEqual(self.staff.post(self.url, self.data).status_code, 403)
        self.assertEqual(self.browser.get(self.url).status_code, 302)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.admin)
        self.assertEqual(protected.post(self.url, self.data).status_code, 403)
        for change in [{"reason": " "}, {"note": "Old gate"}, {"note": "x" * 181}]:
            result = self.client.post(self.url, {**self.data, **change})
            self.assertTrue(result.context["form"].errors)
        other = self.booking.events.filter(kind="").first()
        url = reverse("bookings:correct_event", args=[self.booking.reference, other.pk])
        self.assertEqual(self.client.post(url, self.data).status_code, 404)
        company = Company.objects.create(name="Another fleet")
        outsider = User.objects.create_user(username="other", company=company, role=UserRole.COMPANY_ADMIN)
        self.client.force_login(outsider)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 404)
        self.assertFalse(self.event.corrections.exists())

    def test_failed_audit_rolls_back_notice_and_revision(self):
        with patch("bookings.corrections.record_admin_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(self.url, self.data)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.review_revision, 3)
        self.assertFalse(self.event.corrections.exists())
