import csv
from datetime import date, datetime, timezone
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from employees.models import Attendance, PaymentRecord, PayrollLine
from vehicles.models import Vehicle
from .models import ClosedMonth, CompanyTransaction, DailyIncome, Expense


class CompanyFinanceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise")
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.start = date(2026, 2, 1)
        cls.day = date(2026, 2, 2)
        cls.company.weekly_schedules.create(effective_from=cls.start, working_days=[0, 1, 2, 3, 4])
        cls.driver = cls.company.employees.create(role="driver", employee_code="D1", name="Sam", joining_date=cls.start)
        cls.driver.pay_plans.create(pay_type="fixed", effective_from=cls.start, monthly_salary=20000,
                                    currency="BDT", created_by=cls.admin)
        Attendance.objects.create(employee=cls.driver, date=cls.day, status="Present")
        cls.truck = Vehicle.objects.create(company=cls.company, vehicle_code="Truck 1", opening_odometer=0,
                                           is_archived=True)
        DailyIncome.objects.create(vehicle=cls.truck, date=cls.day, amount=12000, currency="BDT", created_by=cls.admin)
        for kind, amount in [("road", 3000), ("fuel", 2500), ("garage", 1000)]:
            Expense.objects.create(vehicle=cls.truck, date=cls.day, kind=kind, amount=amount,
                                   currency="BDT", created_by=cls.admin)

    def setUp(self):
        # March has just started in Dhaka.
        clock = patch("django.utils.timezone.now", return_value=datetime(2026, 2, 28, 18, 1, tzinfo=timezone.utc))
        clock.start()
        self.addCleanup(clock.stop)
        self.client.force_login(self.admin)
        self.report = reverse("company_report")
        self.add = reverse("company_transaction_add")
        self.month = {"month": "2026-02"}

    def data(self, **fields):
        return {"action": "save", "date": self.day, "kind": "income", "details": "Storage fees",
                "amount": "240.50", "submission_id": str(uuid4()), **fields}

    def download(self, kind):
        response = self.client.get(self.report, {**self.month, "download": kind})
        self.assertIn("attachment", response["Content-Disposition"])
        return list(csv.DictReader(StringIO(response.content.decode())))

    def confirmation(self):
        page = self.client.get(reverse("employees:payroll"), self.month)
        return {**self.month, "version": page.context["version"], "confirm": "yes"}

    def test_vehicle_correction_after_payroll_review_requires_a_fresh_confirmation(self):
        confirmation = self.confirmation()
        garage = Expense.objects.get(kind="garage")
        edit = reverse("expenses:edit", args=[self.truck.pk, self.day, garage.pk])
        response = self.client.post(edit, {
            "action": "correct", "revision": garage.revision, "kind": "garage",
            "amount": "950.00", "reason": "Final invoice received",
        })
        self.assertEqual(response.status_code, 302)
        garage.refresh_from_db()
        self.assertEqual(garage.amount, 950)

        # Garage costs change company profit even though the fixed salary stays the same.
        finalize = reverse("employees:finalize_payroll")
        self.client.post(finalize, confirmation)
        self.assertFalse(ClosedMonth.objects.exists())
        self.client.post(finalize, self.confirmation())
        self.assertEqual(self.download("summary")[0]["Net profit"], "4550.00")

    def test_company_profit_recognizes_payroll_once(self):
        self.assertContains(self.client.get(reverse("staff_home")), "Company profit and loss")
        self.client.post(self.add, self.data())
        self.client.post(self.add, self.data(kind="overhead", details="Office rent", amount="100.25"))
        page = self.client.get(self.report, self.month)
        self.assertContains(page, "Profit before payroll (provisional)")
        self.assertContains(page, "Estimated payroll · 1000.00 BDT")
        self.assertContains(page, "Truck 1")
        self.assertNotContains(page, "Company net profit")
        self.assertEqual(page.context["totals"]["BDT"]["before_payroll"], Decimal("5640.25"))
        self.assertEqual(self.download("summary")[0]["Net profit"], "")
        self.client.post(reverse("employees:finalize_payroll"), self.confirmation())
        line = PayrollLine.objects.get()
        self.assertEqual(line.payable, 1000)
        page = self.client.get(self.report, self.month)
        self.assertContains(page, "Company net profit")
        self.assertContains(page, "4640.25 BDT")
        self.assertNotContains(page, "Correct or remove")
        before = self.download("summary")
        self.assertEqual(before[0]["Finalized payroll"], "1000.00")
        self.assertEqual(before[0]["Net profit"], "4640.25")
        self.client.post(reverse("employees:mark_paid", args=[line.pk]), {"confirm": "yes"})
        self.assertEqual(PaymentRecord.objects.count(), 1)
        self.assertEqual(self.download("summary"), before)

    def test_corrections_retries_audit_and_transaction_export(self):
        form = self.client.get(self.add).context["form"]
        data = self.data(submission_id=str(form["submission_id"].value()), currency="USD")
        self.assertEqual(self.client.post(self.add, data).status_code, 302)
        self.client.post(self.add, data)
        original = CompanyTransaction.objects.get()
        self.assertEqual(original.currency, "BDT")
        edit = reverse("company_transaction_edit", args=[original.pk])
        edit_page = self.client.get(edit)
        self.assertContains(edit_page, "Storage fees")
        correction = self.data(kind="overhead", details="=Rent", amount="6000.01")
        self.assertContains(self.client.post(edit, correction), "Enter a reason")
        correction["reason"] = "Wrong category"
        self.client.post(edit, correction)
        self.client.post(edit, correction)
        original.refresh_from_db()
        self.assertEqual(original.removed_by, self.admin)
        self.assertEqual(original.reason, "Wrong category")
        self.assertEqual(CompanyTransaction.objects.count(), 2)
        corrected = original.replacement
        page = self.client.get(self.report, self.month)
        self.assertContains(page, "Wrong category")
        self.assertContains(page, "-500.01")
        rows = self.download("transactions")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Details"], "'=Rent")
        self.assertEqual(rows[0]["Amount"], "6000.01")
        remove = reverse("company_transaction_edit", args=[corrected.pk])
        self.client.post(remove, {"action": "remove", "reason": "Cancelled invoice"})
        self.assertEqual(self.download("transactions"), [])
        self.assertEqual(self.download("summary")[0]["Profit before payroll"], "5500.00")

    def test_closed_month_blocks_creating_changing_removing_and_moving_entries(self):
        self.client.post(self.add, self.data())
        old = CompanyTransaction.objects.get()
        self.client.post(self.add, self.data(date=date(2026, 3, 1)))
        new = CompanyTransaction.objects.latest("pk")
        ClosedMonth.objects.create(company=self.company, month_start=self.start)
        self.client.post(self.add, self.data())
        self.client.post(reverse("company_transaction_edit", args=[old.pk]), self.data(date=date(2026, 3, 1), reason="Move"))
        self.client.post(reverse("company_transaction_edit", args=[old.pk]), {"action": "remove", "reason": "Mistake"})
        self.client.post(reverse("company_transaction_edit", args=[new.pk]), self.data(reason="Move"))
        self.assertEqual(CompanyTransaction.objects.filter(removed_at__isnull=True).count(), 2)
        self.assertEqual(CompanyTransaction.objects.count(), 2)
        self.assertContains(self.client.get(self.report, self.month), "payroll archive is missing")
        self.assertEqual(self.download("summary")[0]["Net profit"], "")

    def test_invalid_dates_amounts_and_details(self):
        for fields in [{"date": "2026-03-02"}, {"amount": "0"}, {"amount": "-2"}, {"amount": "5.001"},
                       {"details": "  "}, {"kind": "road"}, {"submission_id": "invalid"}]:
            with self.subTest(fields=fields):
                page = self.client.post(self.add, self.data(**fields))
                self.assertTrue(page.context["form"].errors)
        self.assertFalse(CompanyTransaction.objects.exists())
        for month in ["2026-04", "wrong"]:
            page = self.client.get(self.report, {"month": month, "download": "summary"})
            self.assertTrue(page.context["form"].errors)
        self.assertEqual(self.client.get(self.report).context["start"], date(2026, 3, 1))

    def test_separate_currencies_and_stale_finalization(self):
        previous = self.confirmation()
        self.company.currency = "USD"
        self.company.save()
        self.client.post(self.add, self.data())
        self.client.post(reverse("employees:finalize_payroll"), previous)
        self.assertFalse(ClosedMonth.objects.exists())
        totals = self.client.get(self.report, self.month).context["totals"]
        self.assertEqual(totals["USD"]["before_payroll"], Decimal("240.50"))
        self.assertEqual(totals["BDT"]["before_payroll"], 5500)
        self.assertEqual(len(self.download("summary")), 2)

    def test_only_company_admin_can_read_write_or_export(self):
        self.client.post(self.add, self.data())
        edit = reverse("company_transaction_edit", args=[CompanyTransaction.objects.get().pk])
        other = Company.objects.create(name="River")
        self.client.force_login(User.objects.create_user(username="other", role=UserRole.COMPANY_ADMIN, company=other))
        self.assertNotContains(self.client.get(self.report, self.month), "Storage fees")
        self.assertEqual(self.download("transactions"), [])
        self.assertEqual(self.client.post(edit, self.data(reason="Incorrect")).status_code, 404)
        for user in [User.objects.create_user(username="manager", company=self.company),
                     User.objects.create_superuser(username="platform")]:
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.report).status_code, 403)
            self.assertEqual(self.client.get(self.report, {"download": "summary"}).status_code, 403)
            self.assertEqual(self.client.post(self.add, self.data()).status_code, 403)
            self.assertEqual(self.client.get(edit).status_code, 403)
