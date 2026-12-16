from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Company, User
from bookings.models import CompanyBookingProfile
from .models import CustomerAccount, CustomerAuthToken


class CustomerSignInTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.credentials = {"email": "Sam@Example.com", "password": "Sunny-Parcel-726"}
        cls.customer = CustomerAccount(full_name="Sam Khan", email=cls.credentials["email"],
                                       phone="01700123456", terms_version="demo-1")
        cls.customer.set_password(cls.credentials["password"])
        cls.customer.save()
        cls.company = Company.objects.create(name="Internal company name")
        cls.page = CompanyBookingProfile.objects.create(
            company=cls.company, slug="river", display_name="River Transport", is_published=True,
            contact="dispatch@example.com", service_areas="Dhaka", vehicle_types=[{"name": "Pickup"}],
        )

    def setUp(self):
        self.addCleanup(cache.clear)
        self.login = reverse("staff_login")
        self.logout = reverse("customers:logout")
        self.bookings = reverse("customers:my_bookings")
        self.change = reverse("customers:change_password")
        self.public = reverse("bookings:public", args=["river"])
        self.password_data = {
            "old_password": self.credentials["password"],
            "new_password1": "Silver-Parcel-932",
            "new_password2": "Silver-Parcel-932",
        }

    def test_sign_in_and_sign_out_require_csrf_and_rotate_session(self):
        browser = Client(enforce_csrf_checks=True)
        page = browser.get(self.login)
        old_key = browser.session.session_key
        self.assertEqual(browser.post(self.login, self.credentials).status_code, 403)
        data = {**self.credentials, "csrfmiddlewaretoken": str(page.context["csrf_token"])}
        result = browser.post(self.login, data, follow=True)
        self.assertRedirects(result, self.bookings)
        self.assertContains(result, "Sam Khan")
        self.assertIn("no-store", result["Cache-Control"])
        self.assertNotEqual(browser.session.session_key, old_key)
        self.assertEqual(set(browser.cookies), {"sessionid"})
        self.assertEqual(browser.get(reverse("staff_home")).status_code, 302)
        self.assertEqual(browser.get(self.logout).status_code, 405)
        self.assertEqual(browser.post(self.logout).status_code, 403)
        self.assertEqual(browser.post(self.change, self.password_data).status_code, 403)
        token = str(result.context["csrf_token"])
        self.assertRedirects(browser.post(self.logout, {"csrfmiddlewaretoken": token}), self.login)
        self.assertRedirects(browser.get(self.bookings), self.login)

    def test_company_sign_in_and_return_link(self):
        company_login = self.login + "?company=river"
        self.assertContains(self.client.get(self.public), company_login)
        self.assertContains(self.client.get(company_login), reverse("customers:register") + "?company=river")
        signup = self.client.get(reverse("customers:registered") + "?company=river")
        self.assertContains(signup, company_login)
        result = self.client.post(company_login, self.credentials, follow=True)
        self.assertRedirects(result, self.public)
        self.assertContains(result, self.bookings + "?company=river")
        self.assertContains(result, "Sign out")
        self.assertNotContains(result, "Create account")
        self.assertContains(self.client.get(self.bookings + "?company=river"), self.public)

    def test_unavailable_company_and_external_destination_fall_back_to_bookings(self):
        self.company.is_active = False
        self.company.save()
        url = self.login + "?company=river&next=https://outside.example/"
        result = self.client.post(url, self.credentials, follow=True)
        self.assertRedirects(result, self.bookings)
        self.assertNotContains(result, "River Transport")
        self.assertNotContains(result, "outside.example")

    def test_failed_logins_use_one_message_and_limit_retries(self):
        wrong = {**self.credentials, "password": "Wrong-password-429"}
        unknown = {**self.credentials, "email": "unknown@example.com"}
        for data in [unknown, wrong, wrong, wrong, wrong, wrong]:
            response = self.client.post(self.login, data)
            self.assertContains(response, "The username, email or password is incorrect.")
            self.assertNotContains(response, data["password"])
        result = self.client.post(self.login, {**self.credentials, "email": "sam@example.com"})
        self.assertContains(result, "Return to sign in", status_code=429)
        self.assertRedirects(self.client.get(self.bookings), self.login)
        cache.clear()
        self.assertRedirects(self.client.post(self.login, self.credentials), self.bookings)

    def test_disabled_customer_loses_access_and_cannot_sign_in(self):
        self.client.post(self.login, self.credentials)
        CustomerAccount.objects.update(state=CustomerAccount.State.DISABLED)
        self.assertRedirects(self.client.get(self.bookings), self.login)
        self.assertRedirects(self.client.post(self.change, self.password_data), self.login)
        self.assertContains(self.client.post(self.login, self.credentials), "The username, email or password is incorrect.")
        self.assertNotIn("customer_id", self.client.session)

    def test_customer_sign_in_replaces_staff_session(self):
        manager = User.objects.create_user(username="staff", company=self.company)
        self.client.force_login(manager)
        self.assertRedirects(self.client.get(self.bookings), self.login)
        self.assertRedirects(self.client.post(self.change, self.password_data), self.login)
        self.assertRedirects(self.client.post(self.login, self.credentials), self.bookings)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertRedirects(self.client.post(self.logout), self.login)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertNotIn("customer_id", self.client.session)

    def test_password_change_keeps_this_session_and_ends_others_without_email(self):
        other = Client()
        other.post(self.login, self.credentials)
        self.client.post(self.login, self.credentials)
        result = self.client.post(self.change, self.password_data, follow=True)
        self.assertRedirects(result, self.bookings)
        self.assertContains(result, "Your password has been changed.")
        self.assertRedirects(other.get(self.bookings), self.login)
        self.assertContains(other.post(self.login, self.credentials), "The username, email or password is incorrect.")
        updated = {**self.credentials, "password": self.password_data["new_password1"]}
        self.assertRedirects(other.post(self.login, updated), self.bookings)
        self.assertFalse(mail.outbox)
        self.assertFalse(CustomerAuthToken.objects.exists())

    def test_bad_password_change_keeps_original_password(self):
        self.client.post(self.login, self.credentials)
        for changes in [
            {"old_password": "incorrect"},
            {"new_password2": "mismatch"},
            {"new_password1": "short", "new_password2": "short"},
            {"new_password1": "x" * 129, "new_password2": "x" * 129},
            {"new_password1": self.credentials["password"], "new_password2": self.credentials["password"]},
        ]:
            with self.subTest(fields=changes.keys()):
                page = self.client.post(self.change, {**self.password_data, **changes})
                self.assertTrue(page.context["form"].errors)
                self.assertNotContains(page, self.credentials["password"])
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.check_password(self.credentials["password"]))
        self.assertFalse(mail.outbox)
