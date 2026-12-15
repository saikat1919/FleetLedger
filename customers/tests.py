from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Company, User
from bookings.models import CompanyBookingProfile
from .models import CustomerAccount, CustomerAuthToken


class RegistrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Internal name")
        cls.page = CompanyBookingProfile.objects.create(
            company=cls.company, slug="river", display_name="River Transport", contact="dispatch@example.com",
            service_areas="Dhaka", vehicle_types=[{"name": "Pickup"}], is_published=True,
        )

    def setUp(self):
        self.addCleanup(cache.clear)
        self.register = reverse("customers:register")
        self.company_signup = self.register + "?company=river"
        self.registered = reverse("customers:registered")
        self.data = {
            "full_name": "Sam Khan", "phone": "+880 1700-123456", "email": " Sam@Example.COM ",
            "password": "Sunny-Parcel-726", "confirm_password": "Sunny-Parcel-726", "accept_terms": "on",
        }

    def test_signup_from_public_page_is_active_immediately(self):
        public = reverse("bookings:public", args=["river"])
        self.assertContains(self.client.get(public), self.company_signup)
        form = self.client.get(self.company_signup)
        self.assertContains(form, "Service terms and privacy notice")
        self.assertContains(form, "River Transport")
        self.assertNotContains(form, "verify your email")
        self.assertNotContains(form, "Resend")

        result = self.client.post(self.company_signup, self.data, follow=True)
        self.assertRedirects(result, self.registered + "?company=river")
        self.assertContains(result, "Registration complete")
        self.assertContains(result, public)
        customer = CustomerAccount.objects.get()
        self.assertTrue(customer.is_active)
        self.assertIsNone(customer.verified_at)
        self.assertEqual(customer.email, "sam@example.com")
        self.assertTrue(customer.check_password(self.data["password"]))
        self.assertTrue(customer.terms_version)
        self.assertIsNotNone(customer.accepted_at)
        self.assertFalse(CustomerAuthToken.objects.exists())
        self.assertFalse(mail.outbox)
        self.assertNotIn("registration_email", self.client.session)
        self.assertFalse(User.objects.exists())
        self.assertEqual(self.client.get(reverse("staff_home")).status_code, 302)

    def test_registration_requires_csrf_and_uses_only_the_session_cookie(self):
        browser = Client(enforce_csrf_checks=True)
        page = browser.get(self.register)
        self.assertEqual(browser.post(self.register, self.data).status_code, 403)
        self.assertFalse(CustomerAccount.objects.exists())
        data = {**self.data, "csrfmiddlewaretoken": str(page.context["csrf_token"])}
        result = browser.post(self.register, data, follow=True)
        self.assertRedirects(result, self.registered)
        self.assertNotContains(result, "Return to company page")
        self.assertEqual(set(browser.cookies), {"sessionid"})

    def test_duplicate_email_does_not_replace_credentials_or_reveal_account(self):
        self.assertRedirects(self.client.post(self.register, self.data), self.registered)
        duplicate = {**self.data, "full_name": "Someone else", "email": "sam@example.com",
                     "password": "Changed-Password-496", "confirm_password": "Changed-Password-496"}
        self.assertRedirects(self.client.post(self.register, duplicate), self.registered)
        self.assertFalse(mail.outbox)
        customer = CustomerAccount.objects.get()
        self.assertEqual(customer.full_name, self.data["full_name"])
        self.assertTrue(customer.check_password(self.data["password"]))
        self.client.post(self.register, {**self.data, "email": "other@example.com"})
        self.assertEqual(CustomerAccount.objects.filter(phone=self.data["phone"]).count(), 2)

    def test_invalid_fields_and_unpublished_entry(self):
        for invalid in [{"email": "bad"}, {"phone": "abc"}, {"accept_terms": ""}, {"full_name": "  "},
                        {"confirm_password": "different"}, {"password": "123", "confirm_password": "123"}]:
            with self.subTest(fields=invalid.keys()):
                page = self.client.post(self.register, {**self.data, **invalid})
                self.assertTrue(page.context["form"].errors)
                self.assertNotContains(page, self.data["password"])
        self.page.is_published = False
        self.page.save()
        self.assertEqual(self.client.post(self.company_signup, self.data).status_code, 404)
        self.assertFalse(CustomerAccount.objects.exists())
        self.assertFalse(mail.outbox)

    def test_registration_cannot_reactivate_a_disabled_account(self):
        self.client.post(self.register, self.data)
        CustomerAccount.objects.update(state=CustomerAccount.State.DISABLED)
        self.assertRedirects(self.client.post(self.register, self.data), self.registered)
        self.assertFalse(CustomerAccount.objects.get().is_active)

    def test_confirmation_hides_suspended_company(self):
        response = self.client.post(self.company_signup, self.data)
        self.company.is_active = False
        self.company.save()
        result = self.client.get(response.url + "&next=https://outside.example/")
        self.assertContains(result, "Registration complete")
        self.assertNotContains(result, "River Transport")
        self.assertNotContains(result, "outside.example")

    def test_old_verification_routes_are_unavailable(self):
        for url in ["/customers/check-email/", "/customers/verify/", "/customers/leave/"]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url, {}).status_code, 404)
        self.assertFalse(mail.outbox)

    def test_registration_attempt_limit(self):
        for _ in range(10):
            self.client.post(self.company_signup, {})
        result = self.client.post(self.company_signup, self.data)
        self.assertContains(result, self.company_signup, status_code=429)
        self.assertFalse(CustomerAccount.objects.exists())
