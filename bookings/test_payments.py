from datetime import timedelta
from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from customers.models import CustomerAccount
from employees.models import PaymentRecord
from operations.models import DailyIncome
from .models import MockPayment
from .test_dispatch import DispatchTestCase


class MockPaymentTests(DispatchTestCase):
    def setUp(self):
        super().setUp()
        self.checkout = reverse("bookings:checkout", args=[self.booking.reference])
        self.manage = reverse("bookings:manage_payments", args=[self.booking.reference])
        self.dashboard = reverse("customers:my_bookings")

    def deliver(self):
        self.now = timezone.now()
        self.slot.starts_at = self.now
        self.slot.save(update_fields=["starts_at"])
        self.post("to_pickup")
        self.post("picked_up")
        self.post("in_transit")
        self.post("deliver", receiver_name="Sam")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "delivered")
        self.data = {"action": "confirm", "method": "wallet", "revision": self.booking.review_revision}

    def test_checkout_uses_only_the_accepted_price_and_issues_one_receipt(self):
        self.deliver()
        for url in [self.dashboard, self.detail]:
            self.assertContains(self.browser.get(url), self.checkout)
        page = self.browser.get(self.checkout)
        for text in ["Demo checkout", "3500.25 INR", "River Transport", "Simulate decline"]:
            self.assertContains(page, text)
        self.assertNotContains(page, 'name="amount"')
        self.assertNotContains(page, 'name="card_number"')
        response = self.browser.post(self.checkout, {**self.data, "amount": "1.00", "currency": "USD"})
        payment = MockPayment.objects.get()
        receipt = reverse("bookings:payment_receipt", args=[payment.reference])
        self.assertRedirects(response, receipt)
        self.assertRedirects(self.browser.post(self.checkout, self.data), receipt)
        self.assertRedirects(self.browser.get(self.checkout), receipt)
        self.assertEqual(self.booking.payments.count(), 1)
        self.assertEqual(payment.customer, self.customer)
        self.assertIsNone(payment.recorded_by)
        self.assertEqual(payment.amount, self.slot.quote.amount)
        self.assertEqual(payment.currency, "INR")
        self.assertEqual(payment.method, "wallet")
        self.assertEqual(self.booking.events.filter(kind="mock_payment").count(), 1)
        confirmation = self.browser.get(receipt)
        for text in ["Mock payment confirmed", payment.reference, "3500.25 INR", "Mobile wallet", "No money"]:
            self.assertContains(confirmation, text)
        for url in [self.dashboard, self.detail]:
            page = self.browser.get(url)
            self.assertContains(page, "Paid (demo)")
            self.assertContains(page, receipt)
            self.assertNotContains(page, self.checkout)
        self.assertContains(self.client.get(self.review), self.manage)
        self.assertContains(self.client.get(reverse("bookings:queue"), {"stage": "delivered"}), "Paid (demo)")

    def test_decline_invalid_method_and_stale_form_leave_booking_unpaid(self):
        self.deliver()
        result = self.browser.post(self.checkout, {**self.data, "action": "decline"})
        self.assertContains(result, "Mock payment declined")
        self.assertContains(self.browser.post(self.checkout, {**self.data, "method": "cash"}), "Select a valid choice")
        self.assertRedirects(self.browser.post(self.checkout, {**self.data, "revision": 0}), self.checkout)
        self.assertFalse(MockPayment.objects.exists())
        self.assertFalse(self.booking.events.filter(kind="mock_payment").exists())
        self.assertContains(self.browser.get(self.detail), "Awaiting payment confirmation")
        self.browser.post(self.checkout, self.data)
        self.assertEqual(MockPayment.objects.count(), 1)

    def test_only_the_customer_can_use_checkout_or_read_the_receipt(self):
        self.deliver()
        other = CustomerAccount(full_name="Other", email="other@example.com", phone="01900111222",
                                terms_version="demo-1")
        other.set_password("Another-Customer-726")
        other.save()
        visitor = Client()
        visitor.post(reverse("customers:login"), {"email": other.email, "password": "Another-Customer-726"})
        self.assertEqual(visitor.get(self.checkout).status_code, 404)
        self.assertEqual(visitor.post(self.checkout, self.data).status_code, 404)
        self.assertEqual(self.client.post(self.checkout, self.data).status_code, 302)
        self.assertFalse(MockPayment.objects.exists())
        receipt = self.browser.post(self.checkout, self.data).url
        self.assertEqual(visitor.get(receipt).status_code, 404)
        self.assertRedirects(Client().get(receipt), reverse("customers:login"))
        self.assertEqual(self.browser.post(receipt).status_code, 405)

    def test_delivery_required_and_suspension_blocks_writes(self):
        self.assertEqual(self.browser.get(self.checkout).status_code, 404)
        self.assertEqual(self.client.get(self.manage).status_code, 404)
        self.assertNotContains(self.browser.get(self.detail), self.checkout)
        self.deliver()
        protected = Client(enforce_csrf_checks=True)
        protected.cookies = self.browser.cookies.copy()
        self.assertEqual(protected.post(self.checkout, self.data).status_code, 403)
        self.company.is_active = False
        self.company.save()
        self.assertEqual(self.browser.post(self.checkout, self.data).status_code, 403)
        self.assertNotContains(self.browser.get(self.detail), self.checkout)
        self.assertFalse(MockPayment.objects.exists())

    def test_reversal_keeps_old_receipt_and_replacement_is_separate(self):
        self.deliver()
        income = DailyIncome.objects.create(vehicle=self.vehicle, date=timezone.localdate(), amount=4500,
                                            currency="INR", created_by=self.admin)
        receipt = self.browser.post(self.checkout, self.data).url
        original = MockPayment.objects.get()
        self.booking.refresh_from_db()
        data = {"action": "reverse", "receipt": original.reference,
                "revision": self.booking.review_revision, "reason": "Internal correction"}
        self.assertContains(self.client.post(self.manage, {**data, "reason": " "}), "This field is required")
        self.assertEqual(self.client.post(self.manage, {**data, "receipt": "DEMO-WRONG"}).status_code, 400)
        self.assertRedirects(self.client.post(self.manage, data), self.manage)
        self.client.post(self.manage, data)
        original.refresh_from_db()
        self.assertEqual(original.reversed_by, self.admin)
        self.assertEqual(original.reversal_reason, "Internal correction")
        self.assertContains(self.browser.get(receipt), "Mock payment reversed")
        self.assertContains(self.browser.get(self.detail), "Awaiting payment confirmation")
        self.browser.post(self.checkout, self.data)
        self.assertFalse(self.booking.active_payment)
        self.booking.refresh_from_db()
        replacement = {"action": "record", "method": "cash", "revision": self.booking.review_revision}
        self.assertRedirects(self.client.post(self.manage, replacement), self.manage)
        self.client.post(self.manage, replacement)
        self.assertEqual(self.booking.payments.count(), 2)
        self.assertEqual(self.booking.active_payment.recorded_by, self.admin)
        self.assertEqual(self.booking.active_payment.method, "cash")
        self.assertContains(self.client.get(self.manage), "Internal correction")
        inbox = self.browser.get(reverse("customers:notifications"))
        self.assertContains(inbox, "Mock payment confirmed", count=2)
        self.assertContains(inbox, "Mock payment reversed", count=1)
        self.assertNotContains(inbox, "Internal correction")
        for url in [receipt, self.detail, self.dashboard]:
            self.assertNotContains(self.browser.get(url), "Internal correction")
        self.assertContains(self.browser.get(self.detail), original.reference)
        self.assertContains(self.browser.get(self.detail), self.booking.active_payment.reference)
        self.assertEqual(self.company.audit_events.filter(action="Mock payment reversed").count(), 1)
        income.refresh_from_db()
        self.assertEqual(income.amount, 4500)
        self.assertEqual(DailyIncome.objects.count(), 1)
        self.assertFalse(PaymentRecord.objects.exists())

    def test_admin_scope_time_and_atomic_rollback(self):
        self.deliver()
        other = Company.objects.create(name="Other")
        outsider = User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN)
        visitor = Client()
        visitor.force_login(outsider)
        data = {"action": "record", "method": "transfer", "revision": self.booking.review_revision}
        self.assertEqual(visitor.post(self.manage, data).status_code, 404)
        self.assertEqual(self.staff.post(self.manage, data).status_code, 403)
        future = (timezone.now() + timedelta(days=1)).isoformat()
        self.assertContains(self.client.post(self.manage, {**data, "paid_at": future}), "no later than now")
        with patch("bookings.payments.record_admin_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(self.manage, data)
        self.assertFalse(MockPayment.objects.exists())
        self.assertFalse(self.booking.events.filter(kind="mock_payment").exists())
