from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from employees.models import Employee
from operations.models import ClosedMonth, DailyIncome, DailyMileage, Expense
from vehicles.models import Assignment, Vehicle
from .models import Company, User, UserRole


class DashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise")
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.today = date(2026, 2, 1)
        cls.yesterday = cls.today - timedelta(days=1)
        cls.now = datetime(2026, 1, 31, 18, 30, tzinfo=timezone.utc)
        cls.truck = Vehicle.objects.create(company=cls.company, vehicle_code="Truck A", opening_odometer=100)
        cls.van = Vehicle.objects.create(company=cls.company, vehicle_code="Van B", opening_odometer=0)
        employee = Employee.objects.create(company=cls.company, employee_code="M1", name="Sam", role="manager",
                                           manager_account=cls.manager, joining_date=cls.yesterday)
        cls.assignment = Assignment.objects.create(vehicle=cls.truck, employee=employee, role="manager",
                                                   started_at=cls.now - timedelta(minutes=15), started_by=cls.admin)
        DailyIncome.objects.create(vehicle=cls.truck, date=cls.today, amount=12000, currency="BDT", created_by=cls.admin)
        DailyMileage.objects.create(vehicle=cls.truck, date=cls.yesterday, closing_odometer=180, created_by=cls.admin)
        DailyMileage.objects.create(vehicle=cls.truck, date=cls.today, closing_odometer=225, created_by=cls.admin)
        for kind, amount in [("road", 3000), ("fuel", 2500), ("garage", 1000)]:
            Expense.objects.create(vehicle=cls.truck, date=cls.today, kind=kind, amount=amount,
                                   currency="BDT", created_by=cls.admin)
        cls.company.transactions.create(date=cls.today, kind="overhead", details="Rent", amount="450.50",
                                        currency="BDT", created_by=cls.admin)

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.client.force_login(self.admin)
        self.url = reverse("staff_home")

    def test_daily_totals_and_direct_reminder_links(self):
        page = self.client.get(self.url)
        self.assertEqual(page.context["day"], self.today)
        self.assertEqual(page.context["distance"], 45)
        self.assertEqual(page.context["totals"]["BDT"]["profit"], 5500)
        self.assertContains(page, "5,049.50 BDT")
        self.assertEqual(page.context["income_count"], 1)
        self.assertEqual(page.context["missing_mileage"], 1)
        for route in ["operations:income", "mileage:list"]:
            path = reverse(route) + "?date=2026-02-01"
            self.assertContains(page, f'{path}#vehicle-{self.van.pk}')
            self.assertContains(self.client.get(path), f'id="vehicle-{self.van.pk}"')
        expenses = reverse("expenses:list") + "?date=2026-02-01"
        self.assertContains(page, f'{expenses}#vehicle-{self.truck.pk}')
        self.assertContains(self.client.get(expenses), f'id="vehicle-{self.truck.pk}"')
        DailyIncome.objects.create(vehicle=self.van, date=self.today, amount=None, currency="BDT", created_by=self.admin)
        DailyMileage.objects.create(vehicle=self.van, date=self.today, closing_odometer=None, created_by=self.admin)
        page = self.client.get(self.url)
        self.assertContains(page, "No Income")
        self.assertContains(page, "No Movement")
        self.assertContains(page, "All daily entries complete")

    def test_filters_and_separate_currencies(self):
        Expense.objects.create(vehicle=self.van, date=self.today, kind="road", amount=70,
                               currency="USD", created_by=self.admin)
        self.assertEqual(self.client.get(self.url).context["totals"]["USD"]["profit"], Decimal("-70.00"))
        page = self.client.get(self.url, {"vehicle": self.van.pk})
        self.assertNotContains(page, "Daily company totals")
        self.assertNotContains(page, "12,000.00")
        self.assertEqual(page.context["active"], 1)
        page = self.client.get(self.url, {"date": self.yesterday, "vehicle": self.truck.pk})
        self.assertEqual(page.context["distance"], 80)
        self.assertEqual(page.context["missing_income"], 1)
        self.assertContains(page, f'?date=2026-01-31#vehicle-{self.truck.pk}')
        for invalid in ["invalid", self.today + timedelta(days=1)]:
            page = self.client.get(self.url, {"date": invalid})
            self.assertTrue(page.context["date_form"].errors)
            self.assertNotIn("totals", page.context)

    def test_manager_only_sees_current_and_date_eligible_vehicles(self):
        self.client.force_login(self.manager)
        page = self.client.get(self.url)
        self.assertContains(page, "Truck A")
        self.assertNotContains(page, "Van B")
        self.assertNotContains(page, "Daily company totals")
        self.assertNotContains(page, "450.50")
        self.assertNotContains(page, "Monthly payroll")
        self.assertEqual(page.context["missing_income"], 0)
        self.assertNotContains(self.client.get(self.url, {"date": self.yesterday}), "Truck A")
        for vehicle, day in [(self.van, self.today), (self.truck, self.yesterday)]:
            page = self.client.get(self.url, {"vehicle": vehicle.pk, "date": day})
            self.assertTrue(page.context["vehicle_form"].errors)
            self.assertNotIn("totals", page.context)
        self.assignment.ended_at = self.now
        self.assignment.save()
        self.assertNotContains(self.client.get(self.url), "Truck A")

    def test_archived_and_closed_rows_never_request_entries(self):
        self.van.is_archived = True
        self.van.save()
        self.assertNotContains(self.client.get(self.url), "Van B")
        DailyIncome.objects.create(vehicle=self.van, date=self.today, amount=100, currency="BDT", created_by=self.admin)
        page = self.client.get(self.url)
        self.assertContains(page, "Archived")
        self.assertEqual(page.context["totals"]["BDT"]["profit"], 5600)
        self.assertEqual(page.context["missing_mileage"], 0)
        ClosedMonth.objects.create(company=self.company, month_start=self.yesterday.replace(day=1))
        page = self.client.get(self.url, {"date": self.yesterday})
        self.assertContains(page, "Finalized month")
        self.assertNotContains(page, "Entry progress")
        self.assertNotContains(page, "income is pending")

    def test_company_isolation_and_platform_redirect(self):
        other = Company.objects.create(name="Another company")
        self.client.force_login(User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN))
        self.assertNotContains(self.client.get(self.url), "Truck A")
        page = self.client.get(self.url, {"vehicle": self.truck.pk})
        self.assertTrue(page.context["vehicle_form"].errors)
        self.assertNotContains(page, "12,000.00")
        self.client.force_login(User.objects.create_superuser(username="platform"))
        self.assertRedirects(self.client.get(self.url), reverse("admin:index"), fetch_redirect_response=False)
