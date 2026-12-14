from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from employees.models import Employee, company_today
from vehicles.models import Assignment, Vehicle
from .models import ClosedMonth, DailyMileage, MileageChange


class MileageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise")
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.today = company_today(cls.company)
        employee = Employee.objects.create(company=cls.company, manager_account=cls.manager, role="manager",
                                           employee_code="M1", name="Sam", joining_date=cls.today - timedelta(days=7))
        cls.vehicle = Vehicle.objects.create(company=cls.company, vehicle_code="Truck 1", vehicle_type="Truck",
                                             registration_number="T1", opening_odometer=100)
        Assignment.objects.create(vehicle=cls.vehicle, employee=employee, role="manager", started_by=cls.admin,
                                  started_at=timezone.now() - timedelta(days=6))

    def setUp(self):
        self.client.force_login(self.manager)

    def submit(self, day, reading=None, **fields):
        data = {"date": day, "status": "none" if reading is None else "reading",
                "closing_odometer": "" if reading is None else reading, "action": "add", **fields}
        return self.client.post(reverse("mileage:save", args=[self.vehicle.pk]), data, follow=True)

    def test_backfill_recalculates_across_no_movement_and_missing_days(self):
        old = self.today - timedelta(days=4)
        self.assertContains(self.submit(self.today, "180.55"), "Daily distance 80.55 km")
        self.assertContains(self.submit(self.today - timedelta(days=2)), "Daily distance 0.00 km")
        self.assertContains(self.submit(old, 181), "cannot exceed")
        self.assertContains(self.submit(old, 99), "must be at least")
        self.assertContains(self.submit(old, 120), "Daily distance 20.00 km")
        self.assertContains(self.client.get(reverse("mileage:list")), "Total recorded distance 60.55 km")
        self.client.force_login(self.admin)
        entry = DailyMileage.objects.get(date=old)
        edit = {"version": f"{entry.pk}-1", "reason": "Checked logbook"}
        self.submit(old, 130, action="correct", **edit)
        self.assertContains(self.client.get(reverse("mileage:list")), "Daily distance 50.55 km")
        self.assertContains(self.submit(old, action="remove", **edit), "This entry changed")
        self.submit(old, action="remove", version=f"{entry.pk}-2", reason="Wrong vehicle")
        self.assertContains(self.client.get(reverse("mileage:list")), "Daily distance 80.55 km")
        self.assertEqual(MileageChange.objects.get(action="remove").previous_reading, Decimal("130"))

    def test_pending_no_movement_and_manager_permissions(self):
        home = reverse("staff_home")
        self.assertContains(self.client.get(home), "mileage is pending")
        self.submit(self.today, status="reading")
        self.submit(self.today, 100, status="none")
        self.assertFalse(DailyMileage.objects.exists())
        self.assertContains(self.submit(self.today), "Daily distance 0.00 km")
        self.assertNotContains(self.client.get(home), "mileage is pending")
        self.submit(self.today, 100)
        self.assertEqual(self.submit(self.today, 105, action="correct").status_code, 403)
        self.assertIsNone(DailyMileage.objects.get().closing_odometer)
        self.assertEqual(MileageChange.objects.count(), 1)
        self.assertEqual(self.submit(self.today - timedelta(days=10)).status_code, 404)
        self.submit(self.today + timedelta(days=1))
        self.assertEqual(DailyMileage.objects.count(), 1)

    def test_finalized_distance_is_protected_across_month_boundary(self):
        self.client.force_login(self.admin)
        first = self.today.replace(day=1)
        earlier = first - timedelta(days=1)
        self.submit(first, 160)
        ClosedMonth.objects.create(company=self.company, month_start=first)
        self.assertContains(self.submit(earlier, 120), "alter the distance for a finalized month")
        self.assertContains(self.submit(earlier, 100), "Daily distance 0.00 km")
        entry = DailyMileage.objects.get(date=first)
        self.submit(first, action="remove", version=f"{entry.pk}-1", reason="Duplicate")
        self.assertTrue(DailyMileage.objects.filter(pk=entry.pk).exists())

    def test_other_company_cannot_see_or_submit_and_archived_vehicle_keeps_history(self):
        self.submit(self.today, 150)
        other = Company.objects.create(name="Other company")
        self.client.force_login(User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN))
        self.assertNotContains(self.client.get(reverse("mileage:list")), "Truck 1")
        self.assertEqual(self.submit(self.today).status_code, 404)
        self.vehicle.is_archived = True
        self.vehicle.save()
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("mileage:list")), "Daily distance 50.00 km")
        self.assertEqual(self.submit(self.today - timedelta(days=1)).status_code, 404)

    def test_vehicle_edit_preserves_baseline_after_first_entry(self):
        self.submit(self.today, 150)
        self.client.force_login(self.admin)
        self.client.post(reverse("vehicles:edit", args=[self.vehicle.pk]), {
            "vehicle_code": "Renamed truck", "registration_number": "T1", "vehicle_type": "Truck",
            "opening_odometer": 140,
        })
        self.vehicle.refresh_from_db()
        self.assertEqual(self.vehicle.vehicle_code, "Renamed truck")
        self.assertEqual(self.vehicle.opening_odometer, 100)
        self.assertContains(self.client.get(reverse("mileage:list")), "Daily distance 50.00 km")
