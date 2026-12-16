from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from customers.models import CustomerAccount
from .models import BookingReservation
from .test_quotes import QuoteTestCase


class BookingChangeTests(QuoteTestCase):
    def setUp(self):
        super().setUp()
        self.browser = self.customer_browser()
        ref = self.booking.reference
        self.change = reverse("bookings:customer_change", args=[ref])
        self.decision = reverse("bookings:admin_change", args=[ref])
        self.schedule = reverse("bookings:schedule")
        self.propose = reverse("bookings:propose", args=[ref])
        self.accept = reverse("bookings:accept_quote", args=[ref, 1])
        self.accept_change = reverse("bookings:accept_quote", args=[ref, 2])
        self.reject_change = reverse("bookings:decline_quote", args=[ref, 2])
        self.new_times = {"pickup_start": self.at_hour(12), "pickup_end": self.at_hour(13)}
        self.offer = {**self.data, **self.new_times, "delivery_start": self.at_hour(14),
                      "delivery_end": self.at_hour(17), "terms": "New terms", "amount": "4100.00"}

    def confirm(self):
        self.client.post(self.issue, self.data)
        self.browser.post(self.accept)
        self.original = self.booking.reservations.get()

    def request_change(self, action, **fields):
        self.booking.refresh_from_db()
        return self.browser.post(self.change, {"action": action, "revision": self.booking.review_revision, **fields})

    def send_offer(self):
        self.booking.refresh_from_db()
        response = self.client.post(self.propose, {**self.offer, "revision": self.booking.review_revision})
        self.assertRedirects(response, self.review)
        self.assertTrue(self.booking.quotes.filter(status="open").exists())

    def check_original(self):
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "confirmed")
        self.assertEqual(self.booking.reservations.get(released_at=None), self.original)
        self.assertEqual(self.booking.agreed_quote.revision, 1)
        self.assertEqual(self.booking.agreed_quote.terms, self.data["terms"])

    def test_withdraw_before_quote(self):
        self.assertContains(self.browser.get(self.detail), "Withdraw request")
        self.request_change("withdraw")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "cancelled")
        self.assertEqual(self.booking.changes.get().customer, self.customer)
        self.assertRedirects(self.client.get(self.issue), self.review)

    def test_withdraw_quoted_request_once(self):
        self.client.post(self.issue, self.data)
        data = {"action": "withdraw", "revision": 1}
        self.browser.post(self.change, data)
        self.browser.post(self.change, data)
        self.browser.post(self.accept)
        self.assertEqual(self.booking.quotes.get().status, "closed")
        self.assertFalse(BookingReservation.objects.exists())
        self.assertEqual(self.booking.changes.count(), 1)
        self.assertEqual(self.booking.events.count(), 2)
        self.assertContains(self.browser.get(self.detail), "No cancellation fee")

    def test_cancellation_holds_until_approval_and_releases_once(self):
        self.confirm()
        self.request_change("cancel", reason="   ")
        self.assertFalse(self.booking.changes.exists())
        self.request_change("cancel", reason="Warehouse closed")
        self.check_original()
        self.assertContains(self.browser.get(self.detail), "Cancellation pending")
        self.assertContains(self.client.get(self.schedule), "Cancellation pending")
        self.assertContains(self.client.get(self.review), "Warehouse closed")
        self.assertContains(self.client.get(reverse("bookings:queue"), {"stage": "changes"}), self.booking.reference)
        data = {"action": "approve_cancel", "revision": 3}
        self.client.post(self.decision, data)
        self.original.refresh_from_db()
        released = self.original.released_at
        self.assertIsNotNone(released)
        self.client.post(self.decision, data)
        self.original.refresh_from_db()
        self.assertEqual(self.original.released_at, released)
        self.assertEqual(self.booking.changes.get().decided_by_admin, self.admin)
        self.assertEqual(self.booking.events.filter(message__startswith="Cancellation approved").count(), 1)
        self.assertNotContains(self.client.get(self.schedule), self.booking.reference)
        self.assertContains(self.browser.get(self.detail), "Cancellation approved")
        inbox = self.browser.get(reverse("customers:notifications"))
        self.assertContains(inbox, "Booking confirmed. Quote 1", count=1)
        self.assertContains(inbox, "Cancellation approved", count=1)

    def test_company_cancellation_requires_public_reason_and_closes_proposal(self):
        self.confirm()
        self.send_offer()
        data = {"action": "cancel", "revision": 3}
        self.client.post(self.decision, data)
        self.check_original()
        self.client.post(self.decision, {**data, "reason": "Road closed"})
        self.browser.post(self.accept_change)
        self.assertContains(self.browser.get(self.detail), "Road closed")
        self.assertFalse(self.booking.reservations.filter(released_at=None).exists())
        self.assertFalse(self.booking.changes.filter(status="pending").exists())
        self.assertEqual(self.booking.quotes.get(revision=2).status, "closed")

    def test_reschedule_validation_and_admin_decline(self):
        self.confirm()
        for start, end in [(10, 11), (12, 12), (13, 11)]:
            result = self.request_change("reschedule", pickup_start=self.at_hour(start), pickup_end=self.at_hour(end))
            self.assertTrue(result.context["reschedule_form"].errors)
        self.assertFalse(self.booking.changes.exists())
        self.request_change("reschedule", **self.new_times)
        self.assertContains(self.client.get(self.review), "Customer requested")
        self.assertContains(self.client.get(self.propose), self.new_times["pickup_start"])
        self.client.post(self.decision, {"action": "decline_reschedule", "revision": 3, "reason": "Route busy"})
        self.assertContains(self.browser.get(self.detail), "Route busy")
        self.check_original()
        self.assertIsNone(self.booking.pending_reschedule)

    def test_accept_replaces_overlapping_own_reservation_once(self):
        self.confirm()
        self.request_change("reschedule", **self.new_times)
        self.send_offer()
        self.check_original()
        detail = self.browser.get(self.detail)
        for text in ["Accept proposed change", "New terms", self.data["terms"], "4100.00 INR", "3500.25 INR"]:
            self.assertContains(detail, text)
        dashboard = self.browser.get(reverse("customers:my_bookings"))
        self.assertContains(dashboard, "3500.25 INR")
        self.assertContains(dashboard, "Review proposed change")
        self.browser.post(self.accept_change)
        self.browser.post(self.accept_change)
        self.assertContains(self.browser.get(reverse("customers:notifications")), "Schedule updated. Proposal 2", count=1)
        self.browser.post(self.reject_change)
        self.original.refresh_from_db()
        new = self.booking.reservations.get(released_at=None)
        self.assertEqual(new.accepted_at, self.original.released_at)
        self.assertEqual(new.quote.revision, 2)
        self.assertEqual(new.quote.terms, "New terms")
        self.assertEqual(self.booking.changes.get().status, "approved")
        self.assertEqual(self.booking.reservations.count(), 2)
        self.assertContains(self.browser.get(reverse("customers:my_bookings")), "4100.00 INR")

    def test_pending_cancellation_prevents_swap_until_declined(self):
        self.confirm()
        self.send_offer()
        self.request_change("cancel", reason="No longer needed")
        self.browser.post(self.accept_change)
        self.check_original()
        self.assertNotContains(self.browser.get(self.detail), "Accept proposed change")
        self.client.post(self.decision, {"action": "decline_cancel", "revision": 4, "reason": "Please contact us"})
        self.assertContains(self.browser.get(self.detail), "Please contact us")
        self.check_original()
        self.browser.post(self.accept_change)
        self.assertEqual(self.booking.reservations.get(released_at=None).quote.revision, 2)

    def test_decline_and_expiry_keep_original_booking(self):
        self.confirm()
        self.send_offer()
        self.browser.post(self.reject_change)
        self.check_original()
        self.assertEqual(self.booking.changes.get().status, "declined")
        self.send_offer()
        self.booking.quotes.filter(status="open").update(expires_at=timezone.now())
        self.browser.get(self.detail)
        self.check_original()
        self.assertEqual(self.booking.changes.first().status, "expired")
        self.assertFalse(self.booking.quotes.filter(status="open").exists())

    def test_revision_and_late_conflict_preserve_original(self):
        self.confirm()
        self.send_offer()
        self.send_offer()
        self.browser.post(self.accept_change)
        self.check_original()
        self.assertEqual(self.booking.quotes.get(status="open").revision, 3)
        self.client.post(self.schedule, {
            "driver": self.driver.pk, "starts_at": self.at_hour(16), "ends_at": self.at_hour(18),
            "reason": "Outside job",
        })
        self.browser.post(reverse("bookings:accept_quote", args=[self.booking.reference, 3]))
        self.check_original()
        self.assertEqual(self.booking.changes.get().status, "unavailable")

    def test_swap_failure_restores_original(self):
        self.confirm()
        self.send_offer()
        with patch("bookings.quotes.BookingReservation.objects.create", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.browser.post(self.accept_change)
        self.check_original()
        self.assertEqual(self.booking.changes.get().status, "pending")
        self.assertEqual(self.booking.quotes.get(status="open").revision, 2)

    def test_change_permissions_and_csrf(self):
        self.confirm()
        data = {"action": "cancel", "revision": 2, "reason": "Cancel shipment"}
        other = Company.objects.create(name="Other")
        admin = User.objects.create_user(username="other", role=UserRole.COMPANY_ADMIN, company=other)
        visitor = Client()
        visitor.force_login(admin)
        self.assertEqual(visitor.post(self.decision, data).status_code, 404)
        self.assertEqual(visitor.get(self.propose).status_code, 404)
        visitor.force_login(self.account)
        self.assertEqual(visitor.post(self.decision, data).status_code, 403)
        customer = CustomerAccount(email="other@example.com", full_name="Other", phone="01700123456", terms_version="demo-1")
        customer.set_password("Other-Parcel-726")
        customer.save()
        other_browser = Client()
        other_browser.post(reverse("customers:login"), {"email": customer.email, "password": "Other-Parcel-726"})
        self.assertEqual(other_browser.post(self.change, data).status_code, 404)
        protected = Client(enforce_csrf_checks=True)
        protected.cookies = self.browser.cookies.copy()
        self.assertEqual(protected.post(self.change, data).status_code, 403)
        self.assertFalse(self.booking.changes.exists())
        self.check_original()
