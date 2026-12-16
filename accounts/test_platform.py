from django.test import TestCase
from django.urls import reverse

from customers.models import CustomerAccount
from .models import Company, User, UserRole


class PlatformDashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(username="platform", password="PlatformTest!2026")
        cls.home = reverse("admin:index")
        cls.login = reverse("staff_login")

    def test_sign_in_preserves_destination_and_sign_out_ends_session(self):
        destination = reverse("admin:accounts_company_add")
        response = self.client.get(destination, follow=True)
        self.assertTemplateUsed(response, "accounts/login.html")
        self.assertContains(response, f'name="next" value="{destination}"')
        response = self.client.post(self.login, {
            "username": "platform", "password": "PlatformTest!2026", "next": destination,
        })
        self.assertRedirects(response, destination)
        self.assertTemplateUsed(self.client.get(self.home), "accounts/platform_dashboard.html")
        response = self.client.post(reverse("admin:logout"), {"next": self.login})
        self.assertRedirects(response, self.login)
        self.assertRedirects(self.client.get(self.home, follow=True), f"{self.login}?next={self.home}")

    def test_dashboard_shows_access_and_permissions_without_customer_details(self):
        company = Company.objects.create(name="River Freight", dispatch_ai_allowed=True)
        Company.objects.create(name="Hill Freight", is_active=False, receipt_ai_allowed=True)
        CustomerAccount.objects.create(email="active@example.com", full_name="Private Customer")
        CustomerAccount.objects.create(email="disabled@example.com", state=CustomerAccount.State.DISABLED)
        self.client.force_login(self.admin)
        response = self.client.get(self.home)
        self.assertEqual(response.context["companies"], {"total": 2, "active": 1, "suspended": 1})
        self.assertEqual(response.context["customers"], {"total": 2, "active": 1, "disabled": 1})
        self.assertIn(("Dispatch summaries", 1), response.context["ai_permissions"])
        self.assertIn(("Receipt scanning", 0), response.context["ai_permissions"])
        self.assertContains(response, reverse("admin:accounts_company_change", args=[company.pk]))
        self.assertContains(response, reverse("admin:customers_customeraccount_changelist") + "?state__exact=disabled")
        self.assertNotContains(response, "Private Customer")
        self.assertNotContains(response, "@example.com")

    def test_empty_dashboard(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.home)
        self.assertContains(response, "Add your first company")
        self.assertContains(response, reverse("admin:accounts_company_add"))

    def test_company_users_cannot_access_dashboard(self):
        company = Company.objects.create(name="River Freight")
        for role in [UserRole.COMPANY_ADMIN, UserRole.MANAGER]:
            user = User.objects.create_user(username=role, role=role, company=company)
            self.client.force_login(user)
            self.assertRedirects(self.client.get(self.home, follow=True), f"{self.login}?next={self.home}")
