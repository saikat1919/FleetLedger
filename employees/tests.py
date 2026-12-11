from datetime import timedelta

from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from .models import Employee, company_today


class EmployeeRegisterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="River Transport")
        cls.other = Company.objects.create(name="Hill Transport")
        cls.admin = User.objects.create_user(username="admin", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.other_manager = User.objects.create_user(username="other-manager", company=cls.other)
        cls.driver_data = {
            "employee_code": "E-1", "name": "Sam", "role": Employee.Role.DRIVER,
            "joining_date": "2025-01-10", "phone": "01700000000",
        }

    def setUp(self):
        self.client.force_login(self.admin)
        self.add_url = reverse("employees:add")

    def test_create_driver_and_edit_contact_without_changing_identity(self):
        response = self.client.post(self.add_url, {**self.driver_data, "company": self.other.pk}, follow=True)
        self.assertContains(response, "Sam")
        employee = self.company.employees.get()
        self.assertIsNone(employee.manager_account_id)
        url = reverse("employees:edit", args=[employee.pk])
        self.client.post(url, {"name": "Sam Ali", "phone": "123", "role": "manager", "company": self.other.pk})
        employee.refresh_from_db()
        self.assertEqual(employee.name, "Sam Ali")
        self.assertEqual(employee.phone, "123")
        self.assertEqual(employee.role, Employee.Role.DRIVER)
        self.assertEqual(employee.company, self.company)

    def test_invalid_roles_accounts_dates_and_duplicate_ids(self):
        for role, account in [
            ("manager", ""), ("manager", self.other_manager.pk),
            ("manager", self.admin.pk), ("driver", self.manager.pk),
        ]:
            response = self.client.post(self.add_url, {**self.driver_data, "role": role, "manager_account": account})
            self.assertIn("manager_account", response.context["form"].errors)
        tomorrow = company_today(self.company) + timedelta(days=1)
        response = self.client.post(self.add_url, {**self.driver_data, "joining_date": tomorrow})
        self.assertIn("joining_date", response.context["form"].errors)
        Employee.objects.create(company=self.other, **self.driver_data)
        self.assertEqual(self.client.post(self.add_url, self.driver_data).status_code, 302)
        response = self.client.post(self.add_url, {**self.driver_data, "employee_code": "e-1"})
        self.assertIn("employee_code", response.context["form"].errors)

    def test_manager_link_and_deactivation(self):
        data = {**self.driver_data, "role": "manager", "manager_account": self.manager.pk}
        self.assertEqual(self.client.post(self.add_url, data).status_code, 302)
        response = self.client.post(self.add_url, {**data, "employee_code": "E-2"})
        self.assertIn("manager_account", response.context["form"].errors)

        employee = self.company.employees.get()
        staff = Client()
        staff.force_login(self.manager)
        self.assertEqual(staff.get(reverse("staff_home")).status_code, 200)
        url = reverse("employees:deactivate", args=[employee.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url)
        self.client.post(url)
        employee.refresh_from_db()
        self.manager.refresh_from_db()
        self.assertEqual(employee.deactivation_date, company_today(self.company))
        self.assertFalse(self.manager.is_active)
        self.assertEqual(staff.get(reverse("staff_home")).status_code, 302)
        self.assertContains(self.client.get(reverse("employees:list"), {"status": "inactive"}), "Sam")
        self.assertEqual(self.client.get(reverse("reset_manager_password", args=[self.manager.pk])).status_code, 404)

    def test_company_and_role_boundaries(self):
        employee = Employee.objects.create(company=self.other, **self.driver_data)
        self.assertNotContains(self.client.get(reverse("employees:list")), employee.name)
        for page in ["edit", "deactivate"]:
            self.assertEqual(self.client.post(reverse(f"employees:{page}", args=[employee.pk])).status_code, 404)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(self.add_url, self.driver_data).status_code, 403)
        self.client.force_login(User.objects.create_superuser(username="platform"))
        self.assertEqual(self.client.get(reverse("employees:list")).status_code, 403)
