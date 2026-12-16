from datetime import timedelta
from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from .models import BookingQuote
from .test_quotes import QuoteTestCase


class RecoveryTests(QuoteTestCase):
    def setUp(self):
        super().setUp()
        self.platform = Client()
        self.platform.force_login(User.objects.create_superuser(username="platform"))
        self.settings = reverse("admin:accounts_company_change", args=[self.company.pk])
        self.browser = self.customer_browser()
        self.client.post(self.issue, self.data)
        self.accept = reverse("bookings:accept_quote", args=[self.booking.reference, 1])
        self.progress = reverse("bookings:progress", args=[self.booking.reference])
        self.queue = reverse("bookings:queue", query={"stage": "recovery"})
        self.assigned = reverse("bookings:assigned")
        self.staff = Client()
        self.staff.force_login(self.account)

    def set_active(self, active):
        data = {"name": self.company.name, "currency": self.company.currency, "time_zone": self.company.time_zone}
        if active:
            data["is_active"] = "on"
        self.assertEqual(self.platform.post(self.settings, data).status_code, 302)
        self.company.refresh_from_db()
        self.assertEqual(self.company.is_active, active)

    def reactivate(self):
        self.set_active(False)
        self.set_active(True)
        self.admin.refresh_from_db()
        self.account.refresh_from_db()
        self.client.force_login(self.admin)
        self.staff.force_login(self.account)
        self.booking.refresh_from_db()

    def test_expiry_waits_until_reactivation_and_admin_can_review_closed_offer(self):
        self.set_active(False)
        self.booking.quotes.update(expires_at=timezone.now() - timedelta(minutes=5))
        before = self.booking.events.count()
        for page in [self.detail, reverse("customers:my_bookings")]:
            result = self.browser.get(page)
            self.assertContains(result, "Company service is unavailable")
            self.assertContains(result, self.booking.company_contact)
            self.assertNotContains(result, self.accept)
        self.assertEqual(self.browser.post(self.accept).status_code, 403)
        self.assertEqual(self.client.get(self.review).status_code, 302)
        self.assertEqual(self.booking.quotes.get().status, BookingQuote.Status.OPEN)
        self.assertEqual(self.booking.events.count(), before)
        self.set_active(True)
        self.admin.refresh_from_db()
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("staff_home")), self.queue)
        self.assertContains(self.client.get(self.queue), "Quote 1 expired")
        self.assertContains(self.client.get(self.queue), self.booking.reference)
        self.assertEqual(self.booking.events.count(), before + 1)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "requested")
        self.client.post(self.review, {"action": "recover", "confirm": "yes", "revision": self.booking.review_revision})
        self.assertNotContains(self.client.get(self.queue), self.booking.reference)
        self.assertEqual(self.booking.quotes.get().status, "expired")

    def test_dispatch_hold_requires_current_admin_review_and_keeps_reservation(self):
        self.browser.post(self.accept)
        slot = self.booking.reservations.get()
        idle = Client()
        idle.force_login(self.account)
        self.reactivate()
        self.assertEqual(idle.get(self.assigned).status_code, 302)
        self.assertContains(self.staff.get(self.assigned), "Dispatch on hold")
        self.assertContains(self.client.get(self.queue), self.booking.reference)
        self.assertContains(self.client.get(self.review), "Complete reactivation review")
        data = {"action": "to_pickup", "revision": self.booking.review_revision, "slot": slot.pk}
        self.assertRedirects(self.staff.post(self.progress, data), self.assigned)
        with patch("bookings.dispatch.timezone", wraps=timezone) as clock:
            clock.now.return_value = slot.starts_at
            self.assertContains(self.client.post(self.progress, data), "verified late update")
            late = {**data, "occurred_at": self.at_hour(10), "audit_reason": "Check"}
            self.assertContains(self.client.post(self.progress, late), "before starting a new dispatch")
        confirm = {"action": "recover", "revision": self.booking.review_revision, "confirm": "yes"}
        self.assertEqual(self.staff.post(self.review, confirm).status_code, 403)
        self.client.post(self.review, {**confirm, "revision": 2})
        self.client.post(self.review, {**confirm, "confirm": ""})
        self.booking.refresh_from_db()
        self.assertTrue(self.booking.needs_recovery)
        self.assertEqual(self.booking.reservations.get(released_at=None), slot)
        self.client.post(self.review, confirm)
        self.client.post(self.review, confirm)
        self.booking.refresh_from_db()
        self.assertFalse(self.booking.needs_recovery)
        self.assertEqual(self.company.audit_events.filter(action="Booking reactivation review completed").count(), 1)
        self.assertNotContains(self.client.get(reverse("staff_home")), self.queue)
        with patch("bookings.dispatch.timezone", wraps=timezone) as clock:
            clock.now.return_value = slot.starts_at
            self.staff.post(self.progress, {**data, "revision": self.booking.review_revision})
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "to_pickup")

    def test_availability_is_checked_again_at_approval_and_review_is_company_scoped(self):
        self.browser.post(self.accept)
        self.reactivate()
        slot = self.booking.reservations.get()
        data = {"action": "recover", "revision": self.booking.review_revision, "confirm": "yes"}
        self.assertContains(self.client.get(self.review), "Complete reactivation review")
        self.company.availability_blocks.create(vehicle=self.vehicle, starts_at=slot.starts_at, ends_at=slot.ends_at,
                                                reason="Vehicle repair", created_by=self.admin)
        page = self.client.post(self.review, data, follow=True)
        self.assertContains(page, "Vehicle repair")
        self.assertNotContains(page, "Complete reactivation review")
        self.booking.refresh_from_db()
        self.assertTrue(self.booking.needs_recovery)
        self.assertNotContains(self.browser.get(self.detail), "Vehicle repair")
        other = Company.objects.create(name="Other transport")
        outsider = User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN)
        self.client.force_login(outsider)
        self.assertNotContains(self.client.get(self.queue), self.booking.reference)
        self.assertEqual(self.client.post(self.review, data).status_code, 404)

    def test_open_quote_accepted_after_reactivation_still_requires_review(self):
        self.reactivate()
        self.assertContains(self.client.get(self.queue), "Quote 1 expires")
        self.assertContains(self.client.get(self.review), "Complete reactivation review")
        self.browser.post(self.accept)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "confirmed")
        self.assertTrue(self.booking.needs_recovery)
        self.assertContains(self.staff.get(self.assigned), "Dispatch on hold")
        slot = self.booking.reservations.get()
        self.booking.incidents.create(reservation=slot, category="other", impact="internal", details="Check truck",
                                      reported_by=self.account, reported_at=timezone.now())
        self.assertContains(self.client.get(self.review), "Resolve open incidents")
        cancel = reverse("bookings:admin_change", args=[self.booking.reference])
        self.client.post(cancel, {"action": "cancel", "revision": self.booking.review_revision, "reason": "Route closed"})
        self.assertNotContains(self.client.get(self.queue), self.booking.reference)
        self.assertNotContains(self.client.get(self.review), "Complete reactivation review")

    def test_recovery_delivery_requires_a_verified_handover(self):
        self.browser.post(self.accept)
        slot = self.booking.reservations.get()
        with patch("bookings.dispatch.timezone", wraps=timezone) as clock:
            clock.now.return_value = slot.starts_at
            for action in ["to_pickup", "picked_up", "in_transit"]:
                self.booking.refresh_from_db()
                self.staff.post(self.progress, {"action": action, "revision": self.booking.review_revision, "slot": slot.pk})
        self.reactivate()
        data = {"action": "deliver", "slot": slot.pk, "revision": self.booking.review_revision,
                "receiver_name": "Rina", "handed_over_at": self.at_hour(14)}
        with patch("bookings.delivery.timezone", wraps=timezone) as clock:
            clock.now.return_value = slot.ends_at
            result = self.client.post(self.progress, data)
            self.assertIn("verified", result.context["delivery_form"].errors)
            self.assertRedirects(self.client.post(self.progress, {**data, "verified": "on"}), self.review)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "delivered")
        self.assertFalse(self.booking.needs_recovery)
        self.assertNotContains(self.client.get(self.queue), self.booking.reference)

    def test_verified_late_dispatch_does_not_clear_the_hold(self):
        self.browser.post(self.accept)
        slot = self.booking.reservations.get()
        self.set_active(False)
        with patch("accounts.admin.timezone", wraps=timezone) as clock:
            clock.now.return_value = slot.starts_at + timedelta(minutes=20)
            self.set_active(True)
        self.admin.refresh_from_db()
        self.client.force_login(self.admin)
        self.booking.refresh_from_db()
        with patch("bookings.dispatch.timezone", wraps=timezone) as clock:
            clock.now.return_value = slot.starts_at + timedelta(minutes=30)
            self.client.post(self.progress, {
                "action": "to_pickup", "revision": self.booking.review_revision, "slot": slot.pk,
                "occurred_at": self.at_hour(10), "audit_reason": "Verified driver log",
            })
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "to_pickup")
        self.assertTrue(self.booking.needs_recovery)
        self.assertNotContains(self.browser.get(self.detail), "Verified driver log")
        self.assertContains(self.client.get(self.review), "Verified driver log")
