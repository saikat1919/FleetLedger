from django.core import mail
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Company, User
from bookings.models import CompanyBookingProfile
from .models import CustomerAccount


class CustomerProfileTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.customer = CustomerAccount(
            full_name="Sam Khan", email="sam@example.com", phone="01700123456", terms_version="demo-1",
        )
        cls.customer.set_password("Sunny-Parcel-726")
        cls.customer.save()
        cls.company = Company.objects.create(name="River Transport")

    def setUp(self):
        self.login = reverse("customers:login")
        self.profile = reverse("customers:profile")
        self.bookings = reverse("customers:my_bookings")
        self.data = {"full_name": "Sam Ahmed", "phone": "+880 1800-123456"}
        self.client.post(self.login, {"email": self.customer.email, "password": "Sunny-Parcel-726"})

    def test_profile_shows_saved_details_and_preserves_company_link(self):
        page = CompanyBookingProfile.objects.create(
            company=self.company, display_name="River Transport", slug="river", is_published=True,
        )
        profile_url = self.profile + "?company=river"
        bookings_url = self.bookings + "?company=river"
        self.assertContains(self.client.get(bookings_url), profile_url)
        form = self.client.get(profile_url)
        self.assertIn("no-store", form["Cache-Control"])
        self.assertContains(form, self.customer.full_name)
        self.assertContains(form, self.customer.phone)
        self.assertContains(form, self.customer.email)
        self.assertNotContains(form, 'name="email"')

        result = self.client.post(profile_url, self.data, follow=True)
        self.assertRedirects(result, profile_url)
        self.assertContains(result, "Your profile has been updated.")
        self.assertContains(result, bookings_url)
        self.assertContains(result, self.data["phone"])
        self.assertContains(self.client.get(bookings_url), self.data["full_name"])
        page.is_published = False
        page.save()
        self.assertNotContains(self.client.get(profile_url), "River Transport")
        self.assertFalse(mail.outbox)

    def test_only_own_contact_details_can_change(self):
        other = CustomerAccount.objects.create(
            full_name="Sara", email="sara@example.com", phone=self.data["phone"], terms_version="demo-1",
        )
        original_password = self.customer.password
        data = {
            **self.data, "customer_id": other.pk, "email": "changed@example.com",
            "state": "disabled", "password": "changed", "terms_version": "other",
        }
        self.assertRedirects(self.client.post(self.profile, data), self.profile)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.full_name, self.data["full_name"])
        self.assertEqual(self.customer.phone, other.phone)
        self.assertEqual(self.customer.email, "sam@example.com")
        self.assertEqual(self.customer.password, original_password)
        self.assertEqual(self.customer.terms_version, "demo-1")
        self.assertTrue(self.customer.is_active)
        other.refresh_from_db()
        self.assertEqual(other.full_name, "Sara")

    def test_invalid_details_leave_saved_profile_unchanged(self):
        for invalid in [{"full_name": "   "}, {"phone": "123"}, {"phone": "bad number"}]:
            with self.subTest(invalid=invalid):
                response = self.client.post(self.profile, {**self.data, **invalid})
                self.assertTrue(response.context["form"].errors)
                self.customer.refresh_from_db()
                self.assertEqual(self.customer.full_name, "Sam Khan")
                self.assertEqual(self.customer.phone, "01700123456")

    def test_profile_requires_active_customer_and_csrf_token(self):
        visitor = Client()
        self.assertRedirects(visitor.get(self.profile), self.login)
        visitor.force_login(User.objects.create_user(username="manager", company=self.company))
        self.assertRedirects(visitor.post(self.profile, self.data), self.login)

        browser = Client(enforce_csrf_checks=True)
        browser.cookies = self.client.cookies.copy()
        self.assertEqual(browser.post(self.profile, self.data).status_code, 403)
        CustomerAccount.objects.update(state=CustomerAccount.State.DISABLED)
        self.assertRedirects(self.client.post(self.profile, self.data), self.login)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.full_name, "Sam Khan")
