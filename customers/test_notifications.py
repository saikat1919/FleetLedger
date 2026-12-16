import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company
from bookings.models import Booking
from bookings.test_quotes import QuoteTestCase
from .models import CustomerAccount


class NotificationTests(QuoteTestCase):
    def setUp(self):
        super().setUp()
        self.browser = self.customer_browser()
        self.inbox = reverse("customers:notifications")
        self.dashboard = reverse("customers:my_bookings")
        self.login = reverse("customers:login")

    def test_quote_revision_and_expiry_each_appear_once(self):
        self.assertContains(self.browser.get(self.inbox), "No notifications yet")
        self.assertContains(self.browser.get(self.detail), "bookings/tracking.js")
        self.client.post(self.issue, self.data)
        revised = {**self.data, "revision": 1, "amount": "4000"}
        self.client.post(self.issue, revised)
        self.client.post(self.issue, revised)
        page = self.browser.get(self.inbox)
        self.assertContains(page, "Quote 1 issued for 3500.25 INR.", count=1)
        self.assertContains(page, "Quote 2 issued for 4000.00 INR.", count=1)
        self.assertContains(page, self.detail)
        self.assertContains(page, "River Transport")
        self.assertContains(page, "Asia/Kolkata")
        self.assertContains(page, "bookings/tracking.js")
        self.assertContains(self.browser.get(self.dashboard), "Quote 2 issued")
        with patch("bookings.quotes.timezone") as clock:
            clock.now.return_value = self.booking.quotes.first().expires_at
            self.browser.get(self.inbox)
            self.assertContains(self.browser.get(self.inbox), "Quote 2 expired", count=1)
        self.assertEqual(self.customer.unread_notifications.count(), 3)

    def test_read_state_is_explicit_and_preserves_the_timeline(self):
        notice = self.booking.events.create(message="Dispatch update")
        mark = reverse("customers:mark_read", args=[notice.pk])
        for url in [self.detail, self.dashboard, self.inbox, reverse("customers:profile")]:
            page = self.browser.get(url)
            self.assertContains(page, self.inbox)
            self.assertContains(page, "data-notice-count")
        self.assertEqual(self.customer.unread_notifications.count(), 1)
        self.assertEqual(self.browser.get(mark).status_code, 405)
        result = self.browser.post(mark + "?unread=1", follow=True)
        self.assertRedirects(result, self.inbox + "?unread=1")
        self.assertContains(result, "No unread notifications")
        self.assertNotContains(result, "Dispatch update")
        notice.refresh_from_db()
        self.assertIsNotNone(notice.read_at)
        read_at = notice.read_at
        self.browser.post(mark)
        notice.refresh_from_db()
        self.assertEqual(notice.read_at, read_at)
        self.assertContains(self.browser.get(self.inbox), "Dispatch update")
        self.assertContains(self.browser.get(self.detail), "Dispatch update")
        self.assertNotContains(self.browser.get(self.dashboard), "Dispatch update")

    def test_mark_all_covers_old_pages_and_keeps_later_arrivals_unread(self):
        for number in range(12):
            self.booking.events.create(message=f"Trip notice {number}.")
        page = self.browser.get(self.inbox)
        self.assertContains(page, "Trip notice 11.")
        self.assertNotContains(page, "Trip notice 0.")
        self.assertContains(self.browser.get(self.inbox + "?p=2"), "Trip notice 0.")
        mark_all = reverse("customers:mark_all_read", args=[page.context["through"]])
        self.assertContains(page, mark_all)
        self.booking.events.create(message="Just arrived")
        self.browser.post(mark_all)
        self.assertEqual(self.customer.unread_notifications.get().message, "Just arrived")
        self.assertEqual(self.customer.notifications.count(), 13)
        self.assertContains(self.browser.get(self.inbox + "?unread=1"), "Just arrived")

    def test_private_notes_and_staff_details_never_appear(self):
        self.booking.internal_notes.create(author=self.admin, body="Private admin notes")
        self.assertFalse(self.customer.notifications.exists())
        self.booking.events.create(kind="delay", actor=self.admin, audit_reason="Internal late entry",
                                   message="Waiting at the gate", eta_unavailable=True)
        self.booking.events.create(kind="update", message="On the road", eta=self.start,
                                   occurred_at=timezone.now() - timedelta(hours=1))
        page = self.browser.get(self.inbox)
        self.assertContains(page, "ETA unavailable")
        self.assertContains(page, "Estimated delivery")
        self.assertEqual(page.context["notices"][0].message, "On the road")
        for url in [self.dashboard, self.inbox]:
            page = self.browser.get(url)
            for private in ["Private admin notes", "Internal late entry", "Private truck", "Private driver"]:
                self.assertNotContains(page, private)

    def test_customer_can_see_their_own_updates_from_multiple_companies(self):
        self.booking.events.create(message="Original company notice")
        other = Booking.objects.get(pk=self.booking.pk)
        other.pk = None
        other.submission_id = uuid.uuid4()
        other.reference = "FL-SECOND"
        other.company = Company.objects.create(name="Lake Transport")
        other.company_name = other.company.name
        other.time_zone = "Asia/Dhaka"
        other.save()
        other.events.create(message="Another company notice")
        page = self.browser.get(self.inbox)
        for text in ["Original company notice", "Lake Transport", "Asia/Dhaka", "FL-SECOND", "River Transport"]:
            self.assertContains(page, text)
        self.assertEqual(self.customer.unread_notifications.count(), 2)

    def test_only_active_owner_can_see_or_mark_a_notice(self):
        notice = self.booking.events.create(message="Sam's parcel")
        mark = reverse("customers:mark_read", args=[notice.pk])
        mark_all = reverse("customers:mark_all_read", args=[notice.pk])
        visitor = Client()
        self.assertRedirects(visitor.get(self.inbox), self.login)
        self.assertRedirects(self.client.post(mark), self.login)
        other = CustomerAccount(full_name="Other", email="other@example.com", phone="01900111222",
                                terms_version="demo-1")
        other.set_password("Another-Customer-726")
        other.save()
        visitor.post(self.login, {"email": other.email, "password": "Another-Customer-726"})
        self.assertNotContains(visitor.get(self.inbox), self.booking.reference)
        protected = Client(enforce_csrf_checks=True)
        protected.cookies = self.browser.cookies.copy()
        for url in [mark, mark_all]:
            self.assertEqual(visitor.post(url).status_code, 404)
            self.assertEqual(protected.post(url).status_code, 403)
        self.customer.state = CustomerAccount.State.DISABLED
        self.customer.save()
        self.assertRedirects(self.browser.post(mark), self.login)
        self.assertEqual(self.customer.unread_notifications.count(), 1)

    def test_rolled_back_quote_does_not_leave_a_notification(self):
        with patch("bookings.quotes.record_admin_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(self.issue, self.data)
        self.assertFalse(self.customer.notifications.exists())
