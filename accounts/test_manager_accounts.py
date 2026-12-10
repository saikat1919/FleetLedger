from django.test import Client, TestCase
from django.urls import reverse

from .models import Company, User, UserRole


class ManagerAccountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="River Transport")
        cls.admin = User.objects.create_user(
            username="river-admin", company=cls.company, role=UserRole.COMPANY_ADMIN
        )
        cls.manager = User.objects.create_user(username="river-manager", company=cls.company)
        other_company = Company.objects.create(name="Hill Transport")
        cls.other_manager = User.objects.create_user(username="hill-manager", company=other_company)

    def setUp(self):
        self.client.force_login(self.admin)
        self.temporary = "Starting-Access-4531"
        self.new_password = "Chosen-Password-8024"
        self.manager_list = reverse("manage_managers")

    def test_create_manager_and_replace_temporary_password(self):
        response = self.client.post(self.manager_list, {
            "username": "new-manager",
            "password1": self.temporary,
            "password2": self.temporary,
            "role": UserRole.COMPANY_ADMIN,
            "company": self.other_manager.company_id,
        })
        self.assertRedirects(response, self.manager_list)
        manager = User.objects.get(username="new-manager")
        self.assertEqual(manager.company, self.company)
        self.assertEqual(manager.role, UserRole.MANAGER)
        self.assertTrue(manager.must_change_password)
        staff = Client()
        response = staff.post(reverse("staff_login"), {
            "username": manager.username, "password": self.temporary,
        }, follow=True)
        self.assertEqual(response.request["PATH_INFO"], reverse("staff_password_change"))
        self.assertRedirects(staff.get(self.manager_list), reverse("staff_password_change"))
        change = {"old_password": self.temporary, "new_password1": self.temporary,
                  "new_password2": self.temporary}
        self.assertContains(staff.post(reverse("staff_password_change"), change), "different from")
        change.update(new_password1=self.new_password, new_password2=self.new_password)
        self.assertRedirects(staff.post(reverse("staff_password_change"), change), reverse("staff_home"))
        manager.refresh_from_db()
        self.assertTrue(manager.check_password(self.new_password))
        self.assertFalse(manager.must_change_password)

    def test_reset_invalidates_existing_manager_session(self):
        staff = Client()
        staff.force_login(self.manager)
        reset_page = reverse("reset_manager_password", args=[self.manager.pk])
        response = self.client.post(reset_page, {
            "new_password1": self.temporary, "new_password2": self.temporary,
        })
        self.assertRedirects(response, self.manager_list)
        self.assertRedirects(staff.get(reverse("staff_home")), reverse("staff_login") + "?next=/")
        self.manager.refresh_from_db()
        self.assertTrue(self.manager.must_change_password)
        self.assertTrue(self.manager.check_password(self.temporary))

    def test_only_own_company_managers_are_visible_and_resettable(self):
        response = self.client.get(self.manager_list)
        self.assertContains(response, self.manager.username)
        self.assertNotContains(response, self.other_manager.username)
        for account in [self.other_manager, self.admin]:
            url = reverse("reset_manager_password", args=[account.pk])
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(self.manager_list).status_code, 403)
        self.assertEqual(self.client.post(reverse("reset_manager_password", args=[self.manager.pk])).status_code, 403)

    def test_existing_username_cannot_be_created_in_another_company(self):
        response = self.client.post(self.manager_list, {
            "username": self.other_manager.username,
            "password1": self.temporary,
            "password2": self.temporary,
        })
        self.assertIn("username", response.context["form"].errors)
        self.assertEqual(User.objects.filter(username=self.other_manager.username).count(), 1)
