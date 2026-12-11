from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from employees.models import Employee, company_today
from .models import Assignment, Vehicle


class AssignmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="River Transport")
        cls.other = Company.objects.create(name="Hill Transport")
        cls.admin = User.objects.create_user(username="river-admin", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.login = User.objects.create_user(username="river-manager", company=cls.company)
        cls.manager = Employee.objects.create(
            company=cls.company, role="manager", manager_account=cls.login,
            employee_code="M1", name="Alex", joining_date=company_today(cls.company),
        )
        cls.driver = cls.make_driver(cls.company, "D1")
        cls.truck = cls.make_vehicle(cls.company, "River-01")
        cls.van = cls.make_vehicle(cls.company, "River-02")

    @staticmethod
    def make_driver(company, code):
        return Employee.objects.create(company=company, role="driver", employee_code=code,
                                       name=code, joining_date=company_today(company))

    @staticmethod
    def make_vehicle(company, code):
        return Vehicle.objects.create(company=company, vehicle_code=code, registration_number=code,
                                      vehicle_type="Truck", opening_odometer=0)

    def setUp(self):
        self.client.force_login(self.admin)

    def assign(self, vehicle, role, employee=None):
        url = reverse("vehicles:assign_" + role, args=[vehicle.pk])
        return self.client.post(url, {role + "-employee": employee.pk if employee else ""})

    def test_driver_conflict_replacement_and_retry(self):
        self.assign(self.truck, "driver", self.driver)
        self.assign(self.truck, "driver", self.driver)
        self.assertEqual(Assignment.objects.count(), 1)
        self.assign(self.van, "driver", self.driver)
        self.assertFalse(self.van.assignments.exists())
        new_driver = self.make_driver(self.company, "D2")
        self.assign(self.truck, "driver", new_driver)
        previous = self.truck.assignments.get(employee=self.driver)
        current = self.truck.assignments.get(ended_at__isnull=True)
        self.assertEqual(previous.ended_at, current.started_at)
        self.assertEqual(previous.ended_by, self.admin)
        self.assign(self.van, "driver", self.driver)
        self.assertEqual(self.van.assignments.get().employee, self.driver)
        response = self.client.get(reverse("vehicles:assignments", args=[self.truck.pk]))
        self.assertContains(response, new_driver.name)
        self.assertContains(response, reverse("vehicles:assign_driver", args=[self.truck.pk]))

    def test_manager_workspace_and_deactivation(self):
        manager_client = Client()
        manager_client.force_login(self.login)
        self.assign(self.truck, "manager", self.manager)
        self.assign(self.van, "manager", self.manager)
        self.assign(self.truck, "driver", self.driver)
        self.assertContains(manager_client.get(reverse("staff_home")), self.van.vehicle_code)
        self.assign(self.van, "manager")
        response = manager_client.get(reverse("staff_home"))
        self.assertNotContains(response, self.van.vehicle_code)
        self.assertContains(response, self.truck.vehicle_code)
        self.client.post(reverse("employees:deactivate", args=[self.manager.pk]))
        self.assertFalse(self.manager.vehicle_assignments.filter(ended_at__isnull=True).exists())
        self.assertTrue(self.driver.vehicle_assignments.filter(ended_at__isnull=True).exists())
        self.assign(self.truck, "manager", self.manager)
        self.assertFalse(self.manager.vehicle_assignments.filter(ended_at__isnull=True).exists())

    def test_archive_ends_both_assignments_and_restore_keeps_history(self):
        self.assign(self.truck, "manager", self.manager)
        self.assign(self.truck, "driver", self.driver)
        self.client.post(reverse("vehicles:archive", args=[self.truck.pk]))
        self.assign(self.truck, "driver", self.driver)
        self.client.post(reverse("vehicles:restore", args=[self.truck.pk]))
        self.assertEqual(self.truck.assignments.filter(ended_by=self.admin).count(), 2)
        self.assertFalse(self.truck.assignments.filter(ended_at__isnull=True).exists())

    def test_permissions_and_employee_eligibility(self):
        foreign_driver = self.make_driver(self.other, "D3")
        foreign_vehicle = self.make_vehicle(self.other, "Hill-03")
        self.assertEqual(self.assign(foreign_vehicle, "driver", foreign_driver).status_code, 404)
        self.assign(self.truck, "driver", foreign_driver)
        self.assign(self.truck, "manager", self.driver)
        self.client.force_login(self.login)
        self.assertEqual(self.assign(self.truck, "driver", self.driver).status_code, 403)
        self.assertEqual(self.client.get(reverse("vehicles:assignments", args=[self.truck.pk])).status_code, 403)
        self.assertFalse(Assignment.objects.exists())
