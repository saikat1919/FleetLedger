from django.test import TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from .models import Vehicle


class VehicleRegisterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="River Transport")
        cls.other_company = Company.objects.create(name="Hill Transport")
        cls.admin = User.objects.create_user(
            username="river-admin", company=cls.company, role=UserRole.COMPANY_ADMIN
        )
        cls.fields = {
            "vehicle_code": "Truck 01",
            "registration_number": "TEST-102",
            "vehicle_type": "Covered truck",
            "opening_odometer": "1200.75",
        }
        cls.other_vehicle = Vehicle.objects.create(company=cls.other_company, **cls.fields)

    def setUp(self):
        self.client.force_login(self.admin)

    def test_create_edit_archive_and_restore(self):
        data = {**self.fields, "company": self.other_company.pk, "is_archived": True}
        response = self.client.post(reverse("vehicles:add"), data, follow=True)
        self.assertContains(response, "Truck 01")
        vehicle = Vehicle.objects.get(company=self.company)
        self.assertFalse(vehicle.is_archived)
        self.assertEqual(str(vehicle.opening_odometer), "1200.75")
        self.client.post(reverse("vehicles:edit", args=[vehicle.pk]), {**self.fields, "notes": "New tyres"})
        archive = reverse("vehicles:archive", args=[vehicle.pk])
        self.assertEqual(self.client.get(archive).status_code, 405)
        self.client.post(archive)
        self.client.post(archive)
        active = self.client.get(reverse("vehicles:list"))
        self.assertQuerySetEqual(active.context["vehicles"], [])
        archived = self.client.get(reverse("vehicles:list"), {"status": "archived"})
        self.assertContains(archived, "Truck 01")
        self.client.post(reverse("vehicles:restore", args=[vehicle.pk]))
        vehicle.refresh_from_db()
        self.assertFalse(vehicle.is_archived)
        self.assertEqual(vehicle.notes, "New tyres")

    def test_invalid_odometer_and_duplicate_archived_code(self):
        Vehicle.objects.create(company=self.company, is_archived=True, **self.fields)
        response = self.client.post(reverse("vehicles:add"), {
            **self.fields, "vehicle_code": "truck 01", "opening_odometer": "-1",
        })
        self.assertIn("opening_odometer", response.context["form"].errors)
        self.assertIn("vehicle_code", response.context["form"].errors)
        self.assertEqual(self.company.vehicles.count(), 1)

    def test_other_company_vehicles_are_hidden(self):
        self.assertNotContains(self.client.get(reverse("vehicles:list")), "Truck 01")
        for action in ["edit", "archive", "restore"]:
            url = reverse(f"vehicles:{action}", args=[self.other_vehicle.pk])
            self.assertEqual(self.client.post(url, self.fields).status_code, 404)

    def test_manager_and_platform_admin_cannot_manage_company_vehicles(self):
        manager = User.objects.create_user(username="manager", company=self.company)
        platform = User.objects.create_superuser(username="platform")
        for user in [manager, platform]:
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("vehicles:list")).status_code, 403)
            self.assertEqual(self.client.post(reverse("vehicles:add"), self.fields).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("vehicles:list")).status_code, 302)
