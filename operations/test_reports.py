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


class ReportTestCase(TestCase):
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
        self.url = reverse(self.report_name)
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


class VehicleReportTests(ReportTestCase):
    report_name = "vehicle_report"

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


class TransactionReportTests(ReportTestCase):
    report_name = "transaction_report"

    def test_report_and_csv_show_individual_entries(self):
        self.income(self.today, 12000)
        self.income(self.yesterday, None)
        self.expense(self.today, "road", "100.15")
        self.expense(self.today, "road", 200)
        self.expense(self.today, "garage", 500, removed=True)
        self.expense(self.yesterday, "fuel", "25.30", currency="USD")
        self.mileage(self.today, 200)
        self.company.transactions.create(date=self.today, kind="income", amount=800, details="Office",
                                         currency="BDT", created_by=self.admin)
        page = self.client.get(self.url, self.filters)
        self.assertContains(page, "4 transactions")
        self.assertContains(page, "Download CSV")
        self.assertNotContains(page, "Office")
        rows = self.download()
        self.assertEqual([row["Amount"] for row in rows], ["12000.00", "100.15", "200.00", "25.30"])
        self.assertEqual([row["Type"] for row in rows], ["Vehicle income", "Road", "Road", "Daily fuel"])
        self.assertEqual(rows[-1]["Currency"], "USD")
        for entry, row in zip(page.context["rows"], rows):
            self.assertEqual(entry["date"].isoformat(), row["Date"])
            self.assertEqual(entry["amount"], Decimal(row["Amount"]))
            self.assertEqual(entry["vehicle"], row["Vehicle"])
            self.assertEqual(entry["creator"], row["Created by"])

    def test_filters_and_links_preserve_vehicle_and_date(self):
        self.income(self.today, 400)
        self.income(self.today, 300, self.second)
        self.income(self.yesterday, 200)
        self.expense(self.today, "garage", 150)
        self.expense(self.today, "road", 100)
        query = {"vehicle": self.vehicle.pk, "start_date": self.today, "end_date": self.today}
        self.assertEqual([row["Amount"] for row in self.download(**query, kind="income")], ["400.00"])
        self.assertEqual([row["Amount"] for row in self.download(kind="garage")], ["150.00"])
        page = self.client.get(self.url, {**query, "kind": "road"})
        self.assertContains(page, "100.00")
        self.assertNotContains(page, "150.00")
        link = f'{self.url}?start_date={self.today}&amp;end_date={self.today}&amp;vehicle={self.vehicle.pk}'
        self.assertContains(self.client.get(reverse("vehicle_report"), query), link)
        self.assertContains(self.client.get(reverse("staff_home"), {"vehicle": self.vehicle.pk}), link)

    def test_pagination_keeps_filters_and_exports_all_rows(self):
        for amount in range(1, 52):
            self.expense(self.today, "road", amount)
        self.expense(self.today, "garage", 200)
        first = self.client.get(self.url)
        self.assertContains(first, f"start_date={self.today.replace(day=1)}&amp;end_date={self.today}&amp;page=2")
        filters = {**self.filters, "vehicle": self.vehicle.pk, "kind": "road"}
        first = self.client.get(self.url, filters)
        self.assertContains(first, "51 transactions")
        self.assertContains(first, f"vehicle={self.vehicle.pk}&amp;kind=road&amp;page=2")
        second = self.client.get(self.url, {**filters, "page": 2})
        self.assertContains(second, "Page 2 of 2")
        self.assertEqual(len(second.context["rows"]), 1)
        self.assertContains(second, "51.00")
        self.assertEqual(len(self.download(**filters, page=2)), 51)

    def test_manager_only_sees_eligible_dates_on_current_vehicles(self):
        self.expense(self.yesterday, "road", 500)
        self.income(self.yesterday, 100)
        self.income(self.today, 200, self.second)
        self.expense(self.today, "fuel", 80)
        self.client.force_login(self.manager)
        page = self.client.get(self.url, self.filters)
        self.assertContains(page, "1 transaction")
        self.assertNotContains(page, "Truck 2")
        self.assertEqual([row["Amount"] for row in self.download()], ["80.00"])
        self.assignment.ended_at = self.midnight + timedelta(seconds=1)
        self.assignment.save()
        self.assertEqual(self.download(), [])

    def test_archived_vehicle_and_spreadsheet_text(self):
        self.vehicle.is_archived = True
        self.vehicle.vehicle_code = "=Truck"
        self.vehicle.save()
        details = ' +Bridge, "ঢাকা"'
        Expense.objects.create(vehicle=self.vehicle, date=self.today, kind="road", amount="25.50",
                               category="@Toll", details=details, currency="BDT", created_by=self.manager)
        row = self.download()[0]
        self.assertEqual(row["Vehicle"], "'=Truck")
        self.assertEqual(row["Category"], "'@Toll")
        self.assertEqual(row["Details"], "'" + details)
        self.assertEqual(row["Created by"], "manager")
        self.client.force_login(self.manager)
        self.assertEqual(self.download(), [])

    def test_invalid_filters_and_unauthorized_downloads(self):
        self.income(self.today, 500)
        other = Company.objects.create(name="Other")
        self.client.force_login(User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN))
        self.assertEqual(self.download(), [])
        for invalid in [{"vehicle": self.vehicle.pk}, {"kind": "overhead"}, {"start_date": "bad"},
                        {"end_date": self.today + timedelta(days=1)}]:
            page = self.client.get(self.url, {**self.filters, **invalid, "download": "csv"})
            self.assertTrue(page.context["form"].errors)
            self.assertNotIn("Content-Disposition", page)
            self.assertNotContains(page, "Truck 1")
        self.client.force_login(User.objects.create_superuser(username="platform"))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(self.url, {**self.filters, "download": "csv"}).status_code, 403)
