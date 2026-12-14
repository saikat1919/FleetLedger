import csv
from datetime import datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from employees.models import Employee, company_today
from vehicles.models import Assignment, Vehicle
from .models import DailyIncome, DailyMileage, Expense


class VehicleReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise")
        cls.admin = User.objects.create_user(username="owner", role=UserRole.COMPANY_ADMIN, company=cls.company)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.today = company_today(cls.company)
        cls.yesterday = cls.today - timedelta(days=1)
        cls.vehicle = Vehicle.objects.create(company=cls.company, vehicle_code="Truck 1", opening_odometer=100)
        cls.second = Vehicle.objects.create(company=cls.company, vehicle_code="Truck 2", opening_odometer=0)
        cls.employee = Employee.objects.create(
            company=cls.company, employee_code="M1", role="manager", manager_account=cls.manager,
            name="Sam", joining_date=cls.today - timedelta(days=10)
        )
        cls.midnight = datetime.combine(cls.today, time.min, tzinfo=ZoneInfo(cls.company.time_zone))
        cls.assignment = Assignment.objects.create(
            vehicle=cls.vehicle, employee=cls.employee, role="manager", started_at=cls.midnight, started_by=cls.admin
        )

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse("vehicle_report")
        self.filters = {"start_date": self.yesterday, "end_date": self.today}

    def income(self, day, amount, vehicle=None):
        DailyIncome.objects.create(vehicle=vehicle or self.vehicle, date=day, amount=amount,
                                   currency="BDT", created_by=self.admin)

    def expense(self, day, kind, amount, currency="BDT", removed=False):
        Expense.objects.create(vehicle=self.vehicle, date=day, kind=kind, amount=amount,
                               currency=currency, created_by=self.admin, removed=removed)

    def mileage(self, day, reading):
        DailyMileage.objects.create(vehicle=self.vehicle, date=day, closing_odometer=reading, created_by=self.admin)

    def download(self, **filters):
        response = self.client.get(self.url, {**self.filters, **filters, "download": "csv"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        return list(csv.DictReader(StringIO(response.content.decode())))

    def test_srs_example_and_filtered_daily_export(self):
        self.income(self.today, 12000)
        self.expense(self.today, "road", 2000)
        self.expense(self.today, "road", 1000)
        self.expense(self.today, "fuel", 2500)
        self.expense(self.today, "garage", 1000)
        self.expense(self.today, "garage", 4500, removed=True)
        self.income(self.today, 22000, self.second)
        self.assertContains(self.client.get(reverse("staff_home")), "Vehicle profit and loss")
        response = self.client.get(self.url, {**self.filters, "vehicle": self.vehicle.pk})
        self.assertContains(response, "Operating profit (before payroll)")
        self.assertContains(response, "5500.00")
        self.assertNotContains(response, "22000.00")
        rows = self.download(vehicle=self.vehicle.pk)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Road"], "3000.00")
        self.assertEqual(rows[0]["Total expenses"], "6500.00")
        self.assertEqual(rows[0]["Operating profit (before payroll)"], "5500.00")

    def test_losses_no_income_and_missing_entries_are_distinct(self):
        self.income(self.yesterday, None)
        self.expense(self.yesterday, "garage", "110.10")
        self.expense(self.today, "road", "11.01")
        self.mileage(self.today, None)
        page = self.client.get(self.url, self.filters)
        self.assertContains(page, "-121.11")
        self.assertContains(page, "Income pending for 1 recorded day")
        self.assertContains(page, "No Movement")
        today, previous = self.download()
        self.assertEqual(today["Income status"], "Pending")
        self.assertEqual(today["Income"], "")
        self.assertEqual(today["Mileage status"], "No Movement")
        self.assertEqual(previous["Income status"], "No Income")
        self.assertEqual(previous["Income"], "0.00")
        self.assertEqual(previous["Mileage status"], "Pending")

    def test_distance_uses_previous_reading_outside_report_and_ignores_no_movement(self):
        earlier = self.yesterday - timedelta(days=1)
        self.mileage(earlier, "135.25")
        self.mileage(self.yesterday, None)
        self.mileage(self.today, "200.50")
        self.income(earlier, 400)
        page = self.client.get(self.url, self.filters)
        self.assertContains(page, "Recorded distance 65.25 km")
        self.assertNotContains(page, "400.00")
        self.assertEqual(self.download()[0]["Distance (km)"], "65.25")
        DailyMileage.objects.filter(date=earlier).update(closing_odometer=150)
        self.assertEqual(self.download()[0]["Distance (km)"], "50.50")

    def test_currency_totals_keep_distance_once(self):
        self.income(self.today, 1000)
        self.expense(self.today, "fuel", "12.50", currency="USD")
        self.mileage(self.today, 135)
        result = self.client.get(self.url, self.filters).context["results"][0]
        self.assertEqual(result["totals"]["BDT"]["profit"], 1000)
        self.assertEqual(result["totals"]["USD"]["profit"], Decimal("-12.50"))
        self.assertEqual(result["distance"], 35)
        rows = self.download()
        self.assertEqual({row["Currency"] for row in rows}, {"BDT", "USD"})
        self.assertEqual(sum(Decimal(row["Distance (km)"] or 0) for row in rows), 35)

    def test_manager_assignment_gaps_and_loss_of_access(self):
        earlier = self.today - timedelta(days=2)
        Assignment.objects.create(vehicle=self.vehicle, employee=self.employee, role="manager",
                                  started_at=self.midnight - timedelta(days=2),
                                  ended_at=self.midnight - timedelta(days=1), started_by=self.admin)
        self.income(earlier, 150)
        self.income(self.yesterday, 200)
        self.expense(self.yesterday, "fuel", 80)
        self.mileage(self.yesterday, 250)
        self.income(self.today, 300)
        self.income(self.today, 400, self.second)
        self.client.force_login(self.manager)
        self.filters["start_date"] = earlier
        page = self.client.get(self.url, self.filters)
        self.assertContains(page, "450.00")
        self.assertNotContains(page, "Truck 2")
        self.assertNotContains(page, self.yesterday.isoformat())
        self.assertEqual([row["Income"] for row in self.download()], ["300.00", "150.00"])
        self.assignment.ended_at = self.midnight + timedelta(seconds=1)
        self.assignment.save()
        self.assertEqual(self.download(), [])

    def test_archived_history_and_tenant_boundaries(self):
        self.vehicle.is_archived = True
        self.vehicle.vehicle_code = "=Truck"
        self.vehicle.save()
        self.income(self.today, 500)
        self.assertContains(self.client.get(self.url), "=Truck (archived)")
        self.assertEqual(self.download()[0]["Vehicle"], "'=Truck")
        self.client.force_login(self.manager)
        self.assertEqual(self.download(), [])
        other = Company.objects.create(name="Other")
        self.client.force_login(User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN))
        self.assertEqual(self.download(), [])
        response = self.client.get(self.url, {**self.filters, "vehicle": self.vehicle.pk, "download": "csv"})
        self.assertIn("vehicle", response.context["form"].errors)
        self.assertNotContains(response, "=Truck")
        self.client.force_login(User.objects.create_superuser(username="platform"))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(self.url, {**self.filters, "download": "csv"}).status_code, 403)

    def test_month_to_date_and_invalid_filters(self):
        page = self.client.get(self.url)
        self.assertEqual(page.context["start"], self.today.replace(day=1))
        self.assertEqual(page.context["end"], self.today)
        self.assertContains(page, "No vehicle entries")
        for fields in [{"start_date": self.today, "end_date": self.yesterday},
                       {"end_date": self.today + timedelta(days=1)}, {"start_date": "bad"}]:
            response = self.client.get(self.url, {**self.filters, **fields, "download": "csv"})
            self.assertTrue(response.context["form"].errors)
            self.assertNotIn("Content-Disposition", response)
