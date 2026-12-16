import secrets

from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole


class LocalSessionTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True, HTTP_HOST="localhost")
        self.password = secrets.token_urlsafe(24)
        self.company = Company.objects.create(name="Sunrise")
        User.objects.create_user(username="owner", password=self.password, company=self.company,
                                 role=UserRole.COMPANY_ADMIN)

    def test_staff_sign_in_and_logout_with_one_cookie(self):
        login = reverse("staff_login")
        page = self.client.get(login)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(set(self.client.cookies), {"sessionid"})
        credentials = {"username": "owner", "password": self.password}
        self.assertEqual(self.client.post(login, credentials).status_code, 403)
        credentials["csrfmiddlewaretoken"] = str(page.context["csrf_token"])
        self.assertRedirects(self.client.post(login, credentials), reverse("staff_home"))
        home = self.client.get(reverse("staff_home"))
        self.assertContains(home, "Sunrise")
        self.assertEqual(set(self.client.cookies), {"sessionid"})
        logout = self.client.post(reverse("staff_logout"), {"csrfmiddlewaretoken": str(home.context["csrf_token"])})
        self.assertRedirects(logout, login, fetch_redirect_response=False)
        self.assertEqual(logout.cookies["sessionid"]["max-age"], 0)
        self.assertEqual(self.client.get(reverse("staff_home")).status_code, 302)

    def test_vehicle_form_and_success_message_use_the_session(self):
        self.client.force_login(self.company.users.get())
        add = reverse("vehicles:add")
        page = self.client.get(add)
        vehicle = {"vehicle_code": "T1", "registration_number": "D1", "vehicle_type": "Truck",
                   "opening_odometer": 100}
        self.assertEqual(self.client.post(add, vehicle).status_code, 403)
        self.assertFalse(self.company.vehicles.exists())
        vehicle["csrfmiddlewaretoken"] = str(page.context["csrf_token"])
        response = self.client.post(add, vehicle, follow=True)
        self.assertContains(response, "Saved vehicle T1.")
        self.assertEqual(self.company.vehicles.count(), 1)
        self.assertNotContains(self.client.get(reverse("vehicles:list")), "Saved vehicle T1.")
        self.assertEqual(set(self.client.cookies), {"sessionid"})

    def test_platform_admin_uses_the_same_session_setup(self):
        User.objects.create_superuser(username="platform", password=self.password)
        login = reverse("staff_login")
        page = self.client.get(login)
        response = self.client.post(login, {
            "username": "platform", "password": self.password,
            "csrfmiddlewaretoken": str(page.context["csrf_token"]),
        }, follow=True)
        self.assertContains(response, "Company Administration")
        self.assertEqual(set(self.client.cookies), {"sessionid"})
