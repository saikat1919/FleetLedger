import csv
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from employees.models import PaymentRecord, PayrollLine, PayrollRun
from operations.models import ClosedMonth, Expense


class FleetWorkflowTests(TestCase):
    def setUp(self):
        # Five minutes before the end of February in Dhaka.
        self.now = datetime(2026, 2, 28, 17, 55, tzinfo=timezone.utc)
        clock = patch("django.utils.timezone.now", return_value=self.now)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.day = date(2026, 2, 28)
        self.company = Company.objects.create(name="River Transport")
        admin = User.objects.create_user(username="owner", company=self.company, role=UserRole.COMPANY_ADMIN)
        manager = User.objects.create_user(username="manager", company=self.company)
        self.client.force_login(admin)
        self.manager = Client()
        self.manager.force_login(manager)
        self.client.post(reverse("employees:calendar"), {
            "action": "schedule", "working_days": [5], "effective_from": self.day,
        })
        self.client.post(reverse("vehicles:add"), {
            "vehicle_code": "T1", "registration_number": "D1", "vehicle_type": "Truck", "opening_odometer": 100,
        })
        self.truck = self.company.vehicles.get()
        for role, rate in [("manager", 6), ("driver", 30)]:
            data = {"role": role, "name": role.title(), "employee_code": role, "joining_date": self.day}
            if role == "manager":
                data["manager_account"] = manager.pk
            self.client.post(reverse("employees:add"), data)
            employee = self.company.employees.get(role=role)
            self.client.post(reverse("employees:save_pay_plan", args=[employee.pk]), {
                "pay_type": "commission", "commission_percent": rate, "effective_from": self.day,
            })
            assign = reverse("vehicles:assign_" + role, args=[self.truck.pk])
            self.client.post(assign, {role + "-employee": employee.pk})

    def test_manager_entries_through_month_close_and_payment(self):
        income = reverse("operations:save_income", args=[self.truck.pk])
        self.manager.post(income, {"date": self.day, "action": "add", "status": "income", "amount": 12000})
        mileage = reverse("mileage:save", args=[self.truck.pk])
        self.manager.post(mileage, {"date": self.day, "action": "add", "status": "reading", "closing_odometer": 145})
        expense = reverse("expenses:add", args=[self.truck.pk, self.day])
        for kind, amount in [("road", 3000), ("fuel", 2500), ("garage", 1000)]:
            token = self.manager.get(expense).context["token"]
            entry = {"action": "add", "kind": kind, "amount": amount, "submission_id": token}
            if kind == "road":
                entry["category"] = "Tolls"
            self.manager.post(expense, entry)
            self.manager.post(expense, entry)
        self.assertEqual(Expense.objects.count(), 3)
        sheet = reverse("employees:attendance")
        row, = self.manager.get(sheet).context["rows"]
        driver_id = row["employee"].pk
        self.manager.post(sheet, {"date": self.day, f"status_{driver_id}": "Present",
                                  f"version_{driver_id}": row["version"]})
        dashboard = self.manager.get(reverse("staff_home"))
        self.assertEqual(dashboard.context["distance"], 45)
        self.assertEqual(dashboard.context["totals"]["BDT"]["profit"], 5500)
        self.assertContains(dashboard, "All daily entries complete")

        month = {"month": "2026-02"}
        payroll = reverse("employees:payroll")
        self.assertNotIn("version", self.client.get(payroll, month).context)
        self.clock.return_value = self.now + timedelta(minutes=5)
        review = self.client.get(payroll, month)
        confirmation = {**month, "confirm": "yes", "version": review.context["version"]}
        finalize = reverse("employees:finalize_payroll")
        self.assertEqual(self.manager.post(finalize, confirmation).status_code, 403)
        self.client.post(finalize, confirmation)
        self.client.post(finalize, confirmation)
        self.assertEqual(PayrollRun.objects.count(), 1)
        self.assertEqual(ClosedMonth.objects.count(), 1)
        driver = PayrollLine.objects.get(role="driver")
        self.assertEqual(driver.counts["Present"], 1)
        self.assertEqual(driver.payable, 1950)
        self.assertEqual(PayrollLine.objects.get(role="manager").payable, 540)

        report = reverse("company_report")
        download = {**month, "download": "summary"}
        before = self.client.get(report, download)
        summary = next(csv.DictReader(StringIO(before.content.decode())))
        self.assertEqual(summary["Finalized payroll"], "2490.00")
        self.assertEqual(summary["Net profit"], "3010.00")
        paid = reverse("employees:mark_paid", args=[driver.pk])
        self.client.post(paid, {"confirm": "yes"})
        self.client.post(paid, {"confirm": "yes"})
        self.assertEqual(PaymentRecord.objects.count(), 1)
        self.assertEqual(self.client.get(report, download).content, before.content)

    def test_suspension_stops_existing_sessions_exports_and_writes(self):
        report = reverse("transaction_report")
        filters = {"start_date": self.day, "end_date": self.day, "download": "csv"}
        income = reverse("operations:save_income", args=[self.truck.pk])
        for browser in [self.manager, self.client]:
            response = browser.get(report, filters)
            self.assertIn("attachment", response["Content-Disposition"])
            self.assertIn("no-store", response["Cache-Control"])

        self.company.is_active = False
        self.company.save()
        for browser in [self.manager, self.client]:
            response = browser.get(report, filters)
            self.assertEqual(response.status_code, 302)
            self.assertNotIn("Content-Disposition", response)
            response = browser.post(income, {"date": self.day, "action": "add", "status": "income", "amount": 50})
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.url.startswith(reverse("staff_login")))
        self.assertFalse(self.truck.daily_incomes.exists())
