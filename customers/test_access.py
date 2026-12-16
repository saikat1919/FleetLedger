from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from accounts.models import User
from bookings.test_dispatch import DispatchTestCase
from .models import CustomerAccount


class CustomerAccessTests(DispatchTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(cache.clear)
        self.platform = User.objects.create_superuser(username="platform")
        self.operator = Client()
        self.operator.force_login(self.platform)
        self.accounts = reverse("admin:customers_customeraccount_changelist")
        self.edit = reverse("admin:customers_customeraccount_change", args=[self.customer.pk])
        self.history = reverse("admin:customers_customeraccount_history", args=[self.customer.pk])
        self.login = reverse("staff_login")
        self.credentials = {"email": self.customer.email, "password": "Sunny-Parcel-726"}

    def test_disabling_ends_all_sessions_but_staff_can_continue_delivery(self):
        idle = self.customer_browser()
        self.assertIn("customer_id", idle.session)
        self.assertRedirects(self.operator.post(self.edit, {"state": "disabled"}), self.accounts)
        self.assertRedirects(self.browser.get(self.detail), self.login)
        self.assertContains(self.browser.post(self.login, self.credentials), "The username, email or password is incorrect.")
        self.assertRedirects(self.client.get(self.detail), self.login)
        self.assertEqual(self.client.session["_auth_user_id"], str(self.admin.pk))
        self.assertNotIn("customer_version", self.client.session)
        self.assertContains(self.client.get(self.review), self.booking.reference)
        self.assertRedirects(self.post("to_pickup", self.staff), self.progress)
        self.assertRedirects(self.operator.post(self.edit, {"state": "active"}), self.accounts)
        self.assertRedirects(idle.get(self.detail), self.login)
        self.assertRedirects(idle.post(self.login, self.credentials), reverse("customers:my_bookings"))
        self.assertContains(idle.get(self.detail), "On the way to pickup")
        self.assertEqual(set(idle.cookies), {"sessionid"})

    def test_platform_can_search_and_only_edit_state_with_history(self):
        self.assertContains(self.operator.get(reverse("admin:index")), self.accounts)
        for query in [self.customer.email.upper(), str(self.customer.pk)]:
            self.assertContains(self.operator.get(self.accounts, {"q": query}), self.edit)
        self.assertNotContains(self.operator.get(self.accounts, {"state__exact": "disabled"}), self.edit)
        data = {"state": "disabled", "email": "other@example.com", "password": "changed",
                "phone": "12345678", "full_name": "Changed", "session_version": 99}
        self.operator.post(self.edit, data)
        self.operator.post(self.edit, data)
        customer = CustomerAccount.objects.get(pk=self.customer.pk)
        self.assertEqual(customer.session_version, 1)
        for field in ["email", "password", "phone", "full_name"]:
            self.assertEqual(getattr(customer, field), getattr(self.customer, field))
        self.assertContains(self.operator.get(self.accounts, {"state__exact": "disabled"}), self.edit)
        self.operator.post(self.edit, {"state": "active"})
        history = self.operator.get(self.history)
        self.assertContains(history, "Customer sign-in disabled")
        self.assertContains(history, "Customer sign-in reactivated")
        self.assertEqual(LogEntry.objects.filter(user=self.platform).count(), 2)
        for page in [self.operator.get(self.accounts), self.operator.get(self.edit), history]:
            for private in [self.customer.phone, self.customer.password, self.booking.reference, self.booking.goods,
                            self.booking.delivery_address, self.booking.delivery_phone, "3500.25", "Private driver"]:
                self.assertNotContains(page, private)
        self.assertEqual(self.operator.get(self.review).status_code, 403)

    def test_restricted_actions_and_form_validation(self):
        for browser in [self.staff, self.client, self.browser, Client()]:
            response = browser.post(self.edit, {"state": "disabled"})
            self.assertRedirects(response, reverse("admin:login") + "?next=" + self.edit, fetch_redirect_response=False)
        add = reverse("admin:customers_customeraccount_add")
        delete = reverse("admin:customers_customeraccount_delete", args=[self.customer.pk])
        self.assertEqual(self.operator.post(add, {"state": "active"}).status_code, 403)
        self.assertEqual(self.operator.post(delete, {"post": "yes"}).status_code, 403)
        self.assertEqual(self.operator.get(self.accounts, {"phone": "1234567"}).status_code, 400)
        self.assertContains(self.operator.post(self.edit, {"state": "invalid"}), "Select a valid choice")
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.platform)
        self.assertEqual(protected.post(self.edit, {"state": "disabled"}).status_code, 403)
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.is_active)
        self.assertFalse(LogEntry.objects.exists())

    def test_failed_history_write_rolls_back_access_change(self):
        with patch("customers.admin.CustomerAccountAdmin.log_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.operator.post(self.edit, {"state": "disabled"})
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.is_active)
        self.assertEqual(self.customer.session_version, 0)
        self.assertContains(self.browser.get(self.detail), self.booking.reference)
