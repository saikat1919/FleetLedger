import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from customers.models import CustomerAccount
from .models import Booking, BookingNote


class RequestReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="River Transport")
        cls.other = Company.objects.create(name="Other company")
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.platform = User.objects.create_superuser(username="platform")
        cls.customer = CustomerAccount(full_name="Sam Khan", email="sam@example.com",
                                       phone="01700123456", terms_version="demo-1")
        cls.customer.set_password("Sunny-Parcel-726")
        cls.customer.save()
        cls.first = cls.make_request(cls.company)
        cls.second = cls.make_request(cls.company)
        cls.foreign = cls.make_request(cls.other)

    @classmethod
    def make_request(cls, company):
        start = timezone.now() + timedelta(days=2)
        booking = Booking.objects.create(
            company=company, customer=cls.customer, submission_id=uuid.uuid4(), terms_version="demo-1",
            company_name=company.name, company_contact="dispatch@example.com", time_zone=company.time_zone,
            pickup_start=start, pickup_end=start + timedelta(hours=1),
            pickup_address="Lake Road", pickup_area="Dhaka", pickup_name="Pickup contact",
            pickup_phone="01700555000", pickup_instructions="Gate 3",
            delivery_address="Station Road", delivery_area="Savar", delivery_name="Receiver",
            delivery_phone="01800333444", goods="Glass bottles", weight_kg="20.25", package_count=4,
            vehicle_type="Covered van", handling_instructions="Keep upright",
        )
        booking.events.create(message="Request received.")
        return booking

    def setUp(self):
        self.client.force_login(self.admin)
        self.queue = reverse("bookings:queue")
        self.review = reverse("bookings:review", args=[self.first.reference])
        self.receipt = reverse("bookings:detail", args=[self.first.reference])
        self.decline = {"action": "decline", "reason": "Outside our service area.", "revision": 0}

    def customer_browser(self):
        browser = Client()
        browser.post(reverse("customers:login"), {"email": self.customer.email, "password": "Sunny-Parcel-726"})
        return browser

    def test_queue_and_shipment_details(self):
        self.assertContains(self.client.get(reverse("staff_home")), self.queue)
        response = self.client.get(self.queue)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(list(response.context["bookings"]), [self.first, self.second])
        for value in [self.review, "Dhaka", "Savar", "20.25 kg", "Glass bottles", "Covered van", "Asia/Dhaka"]:
            self.assertContains(response, value)
        self.assertNotContains(response, self.first.pickup_phone)
        result = self.client.get(self.queue, {"reference": self.first.reference.lower()})
        self.assertEqual(list(result.context["bookings"]), [self.first])
        detail = self.client.get(self.review)
        for value in ["Gate 3", "Receiver", "Keep upright", self.first.pickup_phone, self.first.delivery_phone]:
            self.assertContains(detail, value)
        self.assertNotContains(detail, self.customer.email)

    def test_shipment_update_before_quoting_keeps_original_request_and_profile(self):
        form = self.client.get(self.review).context["contact_form"]
        update = {**form.initial, "action": "contacts", "revision": 0, "pickup_name": "Dina",
                  "pickup_instructions": "Gate 5", "request_note": "Customer called"}
        self.assertRedirects(self.client.post(self.review, update), self.review)
        self.first.refresh_from_db()
        self.customer.refresh_from_db()
        self.assertEqual(self.first.status, Booking.Status.REQUESTED)
        self.assertEqual(self.first.pickup_instructions, "Gate 3")
        self.assertEqual(self.first.current_contacts.pickup_instructions, "Gate 5")
        self.assertEqual(self.customer.full_name, "Sam Khan")
        self.assertEqual(self.second.current_contacts.pickup_instructions, "Gate 3")
        self.assertContains(self.customer_browser().get(self.receipt), "Dina")

    def test_admin_history_uses_local_request_date_and_company_scope(self):
        self.company.time_zone = "Asia/Kolkata"
        self.company.save()
        # 23:45 in Kolkata, already the next day in Dhaka.
        received = datetime(2026, 2, 1, 18, 15, tzinfo=UTC)
        Booking.objects.filter(pk__in=[self.first.pk, self.foreign.pk]).update(
            status="declined", requested_at=received,
        )
        all_bookings = self.client.get(self.queue, {"stage": "all"})
        self.assertCountEqual(all_bookings.context["bookings"], [self.second, self.first])
        filters = {"stage": "history", "date": "2026-02-01", "status": "declined"}
        response = self.client.get(self.queue, filters)
        self.assertEqual(list(response.context["bookings"]), [self.first])
        self.assertContains(response, "Request date (Asia/Kolkata)")
        for change in [{"status": "cancelled"}, {"date": "2026-02-02"}, {"date": "bad"}, {"reference": "ZZZ"}]:
            result = self.client.get(self.queue, {**filters, **change})
            self.assertEqual(list(result.context["bookings"]), [])

    def test_customer_active_and_history_filters(self):
        browser = self.customer_browser()
        url = reverse("customers:my_bookings")
        other = CustomerAccount.objects.create(email="another@example.com", full_name="Lee", terms_version="demo-1")
        Booking.objects.filter(pk=self.second.pk).update(customer=other, status="declined")
        Booking.objects.filter(pk=self.foreign.pk).update(status="declined")
        for status in ["delivered", "delivery_failed", "cancelled"]:
            booking = self.make_request(self.company)
            booking.status = status
            booking.save()
        active = browser.get(url, {"view": "active"})
        self.assertEqual(list(active.context["bookings"]), [self.first])
        history = browser.get(url, {"view": "history"})
        self.assertCountEqual([b.status for b in history.context["bookings"]],
                              ["declined", "cancelled", "delivery_failed", "delivered"])
        self.assertNotContains(history, self.second.reference)
        self.assertContains(history, self.other.name)
        filters = {"view": "history", "status": "declined", "reference": self.foreign.reference.lower().replace("-", "")}
        self.assertEqual(list(browser.get(url, filters).context["bookings"]), [self.foreign])
        invalid = browser.get(url, {"view": "active", "status": "declined"})
        self.assertContains(invalid, "Select a valid choice")
        self.assertEqual(list(invalid.context["bookings"]), [])

    def test_customer_history_pagination_keeps_filters(self):
        for _ in range(9):
            self.make_request(self.company)
        self.company.bookings.update(status="declined")
        browser = self.customer_browser()
        url = reverse("customers:my_bookings")
        filters = {"view": "history", "status": "declined", "reference": "fl-"}
        self.assertContains(browser.get(url, filters), "view=history&amp;status=declined&amp;reference=fl-&amp;p=2")
        last = browser.get(url, {**filters, "p": 2})
        self.assertEqual(list(last.context["bookings"]), [self.first])

    def test_only_own_active_company_admin_can_access(self):
        foreign_url = reverse("bookings:review", args=[self.foreign.reference])
        self.assertNotContains(self.client.get(self.queue, {"company": self.other.pk}), self.foreign.reference)
        self.assertEqual(self.client.get(foreign_url).status_code, 404)
        self.assertEqual(self.client.post(foreign_url, self.decline).status_code, 404)
        visitor = Client()
        self.assertEqual(visitor.get(self.queue).status_code, 302)
        self.assertEqual(visitor.post(self.review, self.decline).status_code, 302)
        for user in [self.manager, self.platform]:
            visitor.force_login(user)
            self.assertEqual(visitor.get(self.queue).status_code, 403)
            self.assertEqual(visitor.get(self.review).status_code, 403)
            self.assertEqual(visitor.post(self.review, self.decline).status_code, 403)
        self.company.is_active = False
        self.company.save()
        self.assertEqual(self.client.post(self.review, self.decline).status_code, 302)
        self.assertFalse(Booking.objects.filter(status=Booking.Status.DECLINED).exists())

    def test_feasibility_is_internal_and_old_form_cannot_close_request(self):
        data = {"action": "feasible", "revision": 0}
        self.assertRedirects(self.client.post(self.review, data), self.review)
        self.assertContains(self.client.post(self.review, self.decline, follow=True), "This request changed")
        self.first.refresh_from_db()
        self.assertIsNotNone(self.first.feasibility_checked_at)
        self.assertEqual(self.first.status, Booking.Status.REQUESTED)
        self.assertEqual(self.first.events.count(), 1)
        self.assertEqual(self.company.audit_events.get().actor, self.admin)
        self.assertEqual(list(self.client.get(self.queue, {"stage": "ready"}).context["bookings"]), [self.first])
        self.assertEqual(list(self.client.get(self.queue, {"stage": "new"}).context["bookings"]), [self.second])

    def test_private_note_and_public_decline_reason(self):
        note = {"action": "note", "revision": 0, "note": "Check internal loading costs."}
        self.assertContains(self.client.post(self.review, note, follow=True), note["note"])
        self.client.post(self.review, note)
        self.assertEqual(BookingNote.objects.get().author, self.admin)
        self.assertEqual(self.first.events.count(), 1)
        data = {**self.decline, "revision": 1}
        self.assertRedirects(self.client.post(self.review, data), self.review)
        self.client.post(self.review, {**data, "reason": "Second attempt"})
        self.first.refresh_from_db()
        self.assertEqual(self.first.status, Booking.Status.DECLINED)
        self.assertEqual(self.first.events.count(), 2)
        self.assertEqual(self.company.audit_events.count(), 2)
        self.assertNotContains(self.client.get(self.queue), self.first.reference)
        self.assertContains(self.client.get(self.queue, {"stage": "declined"}), self.first.reference)
        self.assertNotContains(self.client.get(self.review), "Add private note")

        customer = self.customer_browser()
        self.assertEqual(customer.get(self.review).status_code, 302)
        receipt = customer.get(self.receipt)
        self.assertContains(receipt, data["reason"])
        self.assertNotContains(receipt, "Second attempt")
        self.assertNotContains(receipt, "Pickup is subject to a quote")
        self.assertNotContains(receipt, note["note"])
        dashboard = customer.get(reverse("customers:my_bookings"))
        self.assertContains(dashboard, "Declined")
        self.assertNotContains(dashboard, note["note"])

    def test_validation_and_form_protection(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.admin)
        self.assertEqual(browser.post(self.review, self.decline).status_code, 403)
        for reason in ["    ", "x" * 221]:
            result = self.client.post(self.review, {**self.decline, "reason": reason})
            self.assertIn("reason", result.context["decline_form"].errors)
        result = self.client.post(self.review, {"action": "note", "revision": 0, "note": " "})
        self.assertIn("note", result.context["note_form"].errors)
        self.assertFalse(BookingNote.objects.exists())
        self.assertFalse(self.company.audit_events.exists())
        self.assertEqual(self.first.events.count(), 1)

    def test_decline_rolls_back_if_audit_write_fails(self):
        with patch("bookings.review.record_admin_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(self.review, self.decline)
        self.first.refresh_from_db()
        self.assertEqual(self.first.status, Booking.Status.REQUESTED)
        self.assertEqual(self.first.review_revision, 0)
        self.assertEqual(self.first.events.count(), 1)
