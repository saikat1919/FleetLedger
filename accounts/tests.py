from datetime import timedelta

from axes.models import AccessAttempt, AccessFailureLog
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Company, User, UserRole


class CompanyAccountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.platform_user = User.objects.create_superuser(username="platform")
        cls.company = Company.objects.create(name="Sunrise Transport")
        cls.company_admin = User.objects.create_user(
            username="sunrise-admin",
            password="FleetTest!2026",
            company=cls.company,
            role=UserRole.COMPANY_ADMIN,
        )

    def company_form_data(self):
        return {
            "name": "River Transport",
            "currency": "BDT",
            "time_zone": "Asia/Dhaka",
            "admin_username": "river-admin",
            "admin_password": "RiverFleet!2026",
            "confirm_password": "RiverFleet!2026",
        }

    def test_platform_user_can_create_company_with_first_admin(self):
        self.assertEqual(self.platform_user.role, UserRole.PLATFORM_ADMIN)
        self.assertIsNone(self.platform_user.company_id)
        self.client.force_login(self.platform_user)

        response = self.client.post(reverse("admin:accounts_company_add"), self.company_form_data())

        self.assertEqual(response.status_code, 302)
        company = Company.objects.get(name="River Transport")
        admin = company.users.get()
        self.assertEqual(admin.username, "river-admin")
        self.assertEqual(admin.role, UserRole.COMPANY_ADMIN)
        self.assertTrue(admin.check_password("RiverFleet!2026"))
        self.assertFalse(admin.is_staff)

    def test_duplicate_admin_username_does_not_create_company(self):
        self.client.force_login(self.platform_user)
        data = self.company_form_data()
        data["admin_username"] = self.company_admin.username

        response = self.client.post(reverse("admin:accounts_company_add"), data)

        self.assertContains(response, "This username is already in use.")
        self.assertFalse(Company.objects.filter(name=data["name"]).exists())

    def test_company_admin_cannot_open_platform_company_pages(self):
        self.client.force_login(self.company_admin)

        response = self.client.get(reverse("admin:accounts_company_changelist"))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("admin:login"), response.url)

    def test_suspension_blocks_existing_session_and_new_login(self):
        staff_client = Client()
        login_page = reverse("staff_login")
        credentials = {"username": self.company_admin.username, "password": "FleetTest!2026"}
        self.assertRedirects(staff_client.post(login_page, credentials), reverse("staff_home"))
        staff_page = reverse("admin:index")
        self.assertTrue(staff_client.get(staff_page).wsgi_request.user.is_authenticated)
        self.client.force_login(self.platform_user)
        company_page = reverse("admin:accounts_company_change", args=[self.company.pk])
        data = {
            "name": self.company.name,
            "currency": self.company.currency,
            "time_zone": self.company.time_zone,
        }

        self.assertEqual(self.client.post(company_page, data).status_code, 302)
        self.assertFalse(staff_client.get(staff_page).wsgi_request.user.is_authenticated)
        self.assertFalse(Client().post(login_page, credentials).wsgi_request.user.is_authenticated)
        self.assertTrue(User.objects.filter(pk=self.company_admin.pk).exists())

        data["is_active"] = "on"
        self.assertEqual(self.client.post(company_page, data).status_code, 302)
        self.assertRedirects(Client().post(login_page, credentials), reverse("staff_home"))

    def test_staff_login_shows_own_company_and_logout_ends_session(self):
        home = reverse("staff_home")
        login = reverse("staff_login")
        self.assertRedirects(self.client.get(home), f"{login}?next=/")
        response = self.client.post(login, {
            "username": self.company_admin.username,
            "password": "FleetTest!2026",
            "next": "https://outside.example/",
        }, follow=True)
        self.assertContains(response, self.company.name)
        self.assertContains(response, "Company Admin")
        self.assertEqual(self.client.get(reverse("staff_logout")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("staff_logout")), login)
        self.assertRedirects(self.client.get(home), f"{login}?next=/")

    def test_failed_attempts_share_limit_across_both_login_pages_and_expire(self):
        login = reverse("staff_login")
        admin_login = reverse("admin:login")
        self.platform_user.set_password("PlatformTest!2026")
        self.platform_user.save()
        credentials = {"username": self.platform_user.username, "password": "incorrect"}
        for page in [login, admin_login, login, admin_login]:
            self.assertEqual(self.client.post(page, credentials).status_code, 200)
        self.assertContains(self.client.post(login, credentials), "Sign-in paused", status_code=429)
        self.assertTrue(AccessFailureLog.objects.filter(username=self.platform_user.username).exists())
        credentials["password"] = "PlatformTest!2026"
        self.assertEqual(self.client.post(admin_login, credentials).status_code, 429)
        other_login = {"username": self.company_admin.username, "password": "FleetTest!2026"}
        self.assertRedirects(Client().post(login, other_login), reverse("staff_home"))

        AccessAttempt.objects.update(attempt_time=timezone.now() - timedelta(minutes=16))
        response = self.client.post(admin_login, credentials, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.request["PATH_INFO"], reverse("admin:index"))

    def test_manager_requires_a_company(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create_user(username="unassigned-manager", role=UserRole.MANAGER)

    def test_company_can_only_have_one_admin(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create_user(
                username="second-admin", company=self.company, role=UserRole.COMPANY_ADMIN
            )
