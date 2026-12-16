from django.test import TestCase
from django.urls import reverse

from customers.models import CustomerAccount
from .models import Company, User, UserRole


class SharedLoginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.url = reverse("staff_login")
        cls.password = "FleetLogin!2026"
        company = Company.objects.create(name="River Transport")
        User.objects.create_superuser(username="platform", password=cls.password)
        User.objects.create_user(username="owner", company=company, role=UserRole.COMPANY_ADMIN,
                                 password=cls.password)
        User.objects.create_user(username="manager@river", company=company, password=cls.password)
        customer = CustomerAccount(email="sam@example.com", full_name="Sam Khan")
        customer.set_password(cls.password)
        customer.save()

    def sign_in(self, username, **extra):
        return self.client.post(self.url, {"username": username, "password": self.password, **extra})

    def test_one_form_and_old_bookmarks(self):
        page = self.client.get(self.url)
        self.assertContains(page, "Username or email")
        self.assertContains(page, 'name="password"', count=1)
        self.assertNotContains(page, 'name="role"')
        self.assertContains(page, reverse("customers:register"))
        self.assertRedirects(self.client.get(reverse("admin:login")), self.url)
        query = "?company=river&request_vehicle=1"
        self.assertRedirects(self.client.get(reverse("customers:login") + query), self.url + query)

    def test_dashboard_follows_credentials_and_switching_removes_previous_access(self):
        self.assertRedirects(self.sign_in("platform"), reverse("admin:index"))
        customer = self.sign_in(" SAM@EXAMPLE.COM ", next="/admin/", role="platform_admin")
        self.assertRedirects(customer, reverse("customers:my_bookings"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)

        owner = self.sign_in("owner", next="/admin/")
        self.assertRedirects(owner, reverse("staff_home"))
        self.assertNotIn("customer_id", self.client.session)
        self.assertRedirects(self.client.get(reverse("customers:my_bookings")), self.url)
        self.assertContains(self.client.get(reverse("staff_home")), "Company Admin")

        manager = self.sign_in("manager@river", next="//outside.example/", role="company_admin")
        self.assertRedirects(manager, reverse("staff_home"))
        self.assertContains(self.client.get(reverse("staff_home")), "Assigned bookings")
        self.assertEqual(self.client.get(reverse("manage_managers")).status_code, 403)
