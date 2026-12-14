from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from operations.models import ClosedMonth, DailyIncome, Expense
from vehicles.models import Assignment, Vehicle
from .models import Attendance, Leave, PaymentRecord, PayPlan, PayrollAdjustment, PayrollLine, PayrollRun


class PayrollTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise")
        cls.admin = User.objects.create_user(username="owner", role=UserRole.COMPANY_ADMIN, company=cls.company)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.start = date(2026, 2, 1)  # Four full weeks, 20 weekdays.
        cls.monday = date(2026, 2, 2)
        cls.tuesday = date(2026, 2, 3)
        cls.company.weekly_schedules.create(effective_from=cls.start, working_days=[0, 1, 2, 3, 4])
        cls.driver = cls.company.employees.create(role="driver", employee_code="D1", name="Ahmed", joining_date=cls.start)
        cls.supervisor = cls.company.employees.create(
            role="manager", manager_account=cls.manager, employee_code="M1", name="Sam", joining_date=cls.start
        )
        cls.truck = Vehicle.objects.create(company=cls.company, vehicle_code="Truck 1", opening_odometer=0)

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse("employees:payroll")
        clock = patch("employees.payroll.company_today", return_value=date(2026, 3, 2))
        self.today = clock.start()
        self.addCleanup(clock.stop)

    def plan(self, employee, salary=0, rate=0, start=None, currency="BDT"):
        pay_type = PayPlan.Type.FIXED
        if rate:
            pay_type = PayPlan.Type.HYBRID if salary else PayPlan.Type.COMMISSION
        return employee.pay_plans.create(
            pay_type=pay_type, monthly_salary=salary, commission_percent=rate, currency=currency,
            created_by=self.admin, effective_from=start or employee.joining_date,
        )

    def assign(self, employee, start, end=None, vehicle=None):
        zone = ZoneInfo(self.company.time_zone)
        return Assignment.objects.create(
            vehicle=vehicle or self.truck, employee=employee, role=employee.role, started_by=self.admin,
            started_at=datetime.combine(start, time.min, tzinfo=zone),
            ended_at=datetime.combine(end, time.min, tzinfo=zone) if end else None,
        )

    def income(self, day, amount, vehicle=None):
        DailyIncome.objects.create(vehicle=vehicle or self.truck, date=day, amount=amount,
                                   currency="BDT", created_by=self.admin)

    def expense(self, day, kind, amount, removed=False, currency="BDT"):
        Expense.objects.create(vehicle=self.truck, date=day, amount=amount, kind=kind,
                               currency=currency, created_by=self.admin, removed=removed)

    def preview(self):
        return self.client.get(self.url, {"month": "2026-02"})

    def review(self):
        self.plan(self.driver, salary=20000, rate=10)
        self.plan(self.supervisor, rate=5)
        self.assign(self.driver, self.start)
        self.income(self.monday, 500)
        Attendance.objects.create(employee=self.driver, date=self.monday, status="Present")
        self.client.post(self.url, self.adjustment())
        page = self.preview()
        self.assertContains(page, "Finalize and lock month")
        return {"month": "2026-02", "version": page.context["version"], "confirm": "yes"}

    def test_finalized_snapshot_and_full_payment_are_recorded_once(self):
        data = self.review()
        finalize = reverse("employees:finalize_payroll")
        response = self.client.post(finalize, data, follow=True)
        self.assertContains(response, "Finalized payroll · 1150.25 BDT")
        self.assertContains(response, "Holiday shift")
        self.assertContains(response, "No payment due")
        self.assertNotContains(response, "Add adjustment")
        self.assertNotContains(response, "Finalize and lock month")
        self.client.post(finalize, data)
        run = PayrollRun.objects.get()
        self.assertEqual(run.finalized_by, self.admin)
        self.assertEqual(run.closed_month, ClosedMonth.objects.get())
        self.assertEqual(run.lines.count(), 2)
        line = run.lines.get(employee=self.driver)
        self.assertEqual(line.fixed, 1000)
        self.assertEqual(line.commission, 50)
        self.assertEqual(line.adjustment_total, Decimal("100.25"))
        self.assertEqual(line.counts["Present"], 1)
        self.assertEqual(line.details[0]["vehicle"], "Truck 1")
        self.assertEqual(line.payable, Decimal("1150.25"))

        paid = reverse("employees:mark_paid", args=[line.pk])
        self.assertEqual(self.client.get(paid).status_code, 405)
        self.assertEqual(self.client.post(paid, {}).status_code, 400)
        self.assertEqual(self.client.post(paid, {"amount": 10, "confirm": "yes"}).status_code, 400)
        zero = run.lines.get(employee=self.supervisor)
        self.assertEqual(self.client.post(reverse("employees:mark_paid", args=[zero.pk]), {"confirm": "yes"}).status_code, 400)
        self.assertFalse(PaymentRecord.objects.exists())
        self.client.post(paid, {"confirm": "yes"})
        payment = PaymentRecord.objects.get()
        self.assertEqual(payment.amount, line.payable)
        self.assertEqual(payment.paid_by, self.admin)
        self.client.post(paid, {"confirm": "yes"})
        self.assertEqual(PaymentRecord.objects.get().paid_at, payment.paid_at)
        activity = self.client.get(reverse("activity_history"), {"area": "payroll"})
        self.assertContains(activity, "Payroll finalized", count=1)
        self.assertContains(activity, "Payroll adjusted", count=1)
        self.assertContains(activity, "Salary marked paid", count=1)
        self.assertContains(activity, f"month=2026-02#employee-{self.driver.pk}")
        self.driver.name = "Renamed employee"
        self.driver.save()
        self.truck.vehicle_code = "Renamed truck"
        self.truck.save()
        self.driver.pay_plans.update(commission_percent=20)
        with patch("employees.payroll.monthly_payroll", side_effect=AssertionError("Recalculated archive")):
            archive = self.preview()
        self.assertContains(archive, "Paid in full")
        self.assertContains(archive, "Ahmed")
        self.assertContains(archive, "Truck 1")
        self.assertContains(archive, "10.00% commission")
        self.assertNotContains(archive, "Renamed")
        self.assertEqual(archive.context["totals"], {"BDT": Decimal("1150.25")})

    def test_stale_unconfirmed_incomplete_and_current_payroll_cannot_close(self):
        finalize = reverse("employees:finalize_payroll")
        self.assertEqual(self.client.get(finalize).status_code, 405)
        self.assertNotContains(self.preview(), "Finalize and lock month")
        self.client.post(finalize, {"month": "2026-02", "confirm": "yes"})
        data = self.review()
        self.assertEqual(self.client.post(finalize, {**data, "confirm": ""}).status_code, 400)
        self.today.return_value = date(2026, 2, 28)
        self.assertNotContains(self.preview(), "Finalize and lock month")
        self.client.post(finalize, data)
        self.today.return_value = date(2026, 3, 1)
        self.client.post(self.url, self.adjustment(amount="50"))
        self.assertContains(self.client.post(finalize, data, follow=True), "Payroll changed")
        self.assertFalse(ClosedMonth.objects.exists())
        data["version"] = self.preview().context["version"]
        self.client.post(finalize, data)
        self.assertEqual(PayrollRun.objects.count(), 1)

    def test_batch_failure_rolls_back_both_payroll_and_month_lock(self):
        data = self.review()
        original_save = PayrollLine.save

        def fail_second_line(line, *args, **kwargs):
            if line.employee_id == self.supervisor.pk:
                raise RuntimeError("Second line failed")
            return original_save(line, *args, **kwargs)

        with patch.object(PayrollLine, "save", fail_second_line):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse("employees:finalize_payroll"), data)
        self.assertFalse(ClosedMonth.objects.exists())
        self.assertFalse(PayrollRun.objects.exists())
        self.assertFalse(PayrollLine.objects.exists())

    def test_missing_initial_terms_can_be_resolved_for_a_departed_employee(self):
        self.driver.deactivation_date = self.tuesday
        self.driver.save()
        self.plan(self.supervisor, rate=5)
        self.assertNotContains(self.preview(), "Finalize and lock month")
        page = self.client.get(reverse("employees:compensation", args=[self.driver.pk]))
        self.assertContains(page, "Set initial terms")
        self.client.post(reverse("employees:save_pay_plan", args=[self.driver.pk]), {
            "pay_type": "fixed", "monthly_salary": 20000, "effective_from": self.start,
        })
        self.assertContains(self.preview(), "Finalize and lock month")
        self.assertEqual(self.driver.pay_plans.get().effective_from, self.start)

    def test_finalized_month_blocks_operational_changes_and_backdated_hires(self):
        self.client.post(reverse("employees:finalize_payroll"), self.review())
        response = self.client.post(self.url, self.adjustment())
        self.assertContains(response, "This month is finalized")
        self.assertEqual(PayrollAdjustment.objects.count(), 1)
        entry = {"date": self.tuesday, "action": "add", "status": "none"}
        self.client.post(reverse("operations:save_income", args=[self.truck.pk]), entry)
        self.client.post(reverse("mileage:save", args=[self.truck.pk]), entry)
        self.assertEqual(self.truck.daily_incomes.count(), 1)
        self.assertFalse(self.truck.daily_mileage.exists())
        response = self.client.post(reverse("employees:attendance"), {"date": self.monday})
        self.assertEqual(response.status_code, 403)
        hire = {"joining_date": self.monday, "role": "driver", "name": "Ben", "employee_code": "D2"}
        self.assertContains(self.client.post(reverse("employees:add"), hire), "finalized month")
        self.assertEqual(self.company.employees.count(), 2)

    def test_finalization_and_payments_are_company_admin_only(self):
        data = self.review()
        finalize = reverse("employees:finalize_payroll")
        platform = User.objects.create_superuser(username="platform")
        for user in [platform, self.manager]:
            self.client.force_login(user)
            self.assertEqual(self.client.post(finalize, data).status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(finalize, data)
        line = PayrollLine.objects.get(employee=self.driver)
        paid = reverse("employees:mark_paid", args=[line.pk])
        for user in [platform, self.manager]:
            self.client.force_login(user)
            self.assertEqual(self.client.post(paid, {"confirm": "yes"}).status_code, 403)
        other = Company.objects.create(name="Other")
        self.client.force_login(User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN))
        self.assertNotContains(self.preview(), "Ahmed")
        self.assertEqual(self.client.post(paid, {"confirm": "yes"}).status_code, 404)
        self.client.post(finalize, data)
        self.assertFalse(ClosedMonth.objects.filter(company=other).exists())
        self.assertFalse(PaymentRecord.objects.exists())

    def adjustment(self, **fields):
        return {
            "month": "2026-02", "employee": self.driver.pk, "kind": "bonus", "amount": "100.25",
            "reason": "Holiday shift", "submission_id": str(uuid4()), **fields,
        }

    def test_adjustments_change_hybrid_pay_once_and_preserve_history(self):
        self.plan(self.driver, salary=20000, rate=10)
        self.assign(self.driver, self.start)
        self.income(self.monday, 500)
        Attendance.objects.create(employee=self.driver, date=self.monday, status="Present")
        page = self.preview()
        form = page.context["lines"][0]["adjustment_form"]
        token = str(form["submission_id"].value())
        self.assertContains(page, token)
        bonus = self.adjustment(submission_id=token, currency="USD")
        self.assertEqual(self.client.post(self.url, bonus).status_code, 302)
        self.client.post(self.url, bonus)
        saved = PayrollAdjustment.objects.get()
        self.assertEqual(saved.month_start, self.start)
        self.assertEqual(saved.created_by, self.admin)
        self.assertEqual(saved.currency, "BDT")
        self.assertEqual(saved.reason, "Holiday shift")
        self.assertEqual(saved.amount, Decimal("100.25"))
        deduction = self.adjustment(kind="deduction", amount="50.50", reason="Correct shift allowance")
        page = self.client.post(self.url, deduction, follow=True)
        self.assertContains(page, "Holiday shift")
        self.assertContains(page, "Correct shift allowance")
        self.assertContains(page, "-50.50 BDT")
        self.assertContains(page, "owner")
        self.assertEqual(page.context["lines"][0]["adjustment_total"], Decimal("49.75"))
        self.assertEqual(page.context["totals"], {"BDT": Decimal("1099.75")})
        self.assertNotContains(self.client.get(self.url), "Holiday shift")

    def test_deduction_limit_zero_pay_and_later_attendance_correction(self):
        self.plan(self.driver, salary=20000)
        mark = Attendance.objects.create(employee=self.driver, date=self.monday, status="Present")
        self.client.post(self.url, self.adjustment(kind="deduction", amount="600"))
        excessive = self.adjustment(kind="deduction", amount="400.01")
        self.assertContains(self.client.post(self.url, excessive), "negative pay")
        self.assertEqual(PayrollAdjustment.objects.count(), 1)
        exact = self.adjustment(kind="deduction", amount="400")
        self.client.post(self.url, exact)
        self.client.post(self.url, exact)
        self.assertEqual(self.preview().context["lines"][0]["payable"], 0)
        mark.status = "Absent"
        mark.save()
        page = self.preview()
        self.assertContains(page, "Deductions exceed earnings by 1000.00 BDT")
        self.assertNotIn("payable", page.context["lines"][0])
        self.assertEqual(page.context["totals"], {})
        self.client.post(self.url, self.adjustment(amount="1000", reason="Reverse deductions"))
        self.assertEqual(self.preview().context["lines"][0]["payable"], 0)
        self.assertEqual(PayrollAdjustment.objects.count(), 3)

    def test_adjustment_validation_and_month_locks(self):
        self.plan(self.driver, rate=5)
        for fields in [
            {"amount": "0"}, {"amount": "-1"}, {"amount": "1.001"}, {"reason": "   "},
            {"reason": "x" * 251}, {"submission_id": "invalid"}, {"kind": "unknown"},
        ]:
            with self.subTest(fields=fields):
                page = self.client.post(self.url, self.adjustment(**fields))
                self.assertTrue(page.context["lines"][0]["adjustment_form"].errors)
        for month in ["invalid", "2026-04"]:
            page = self.client.post(self.url, self.adjustment(month=month))
            self.assertTrue(page.context["form"].errors)
        ClosedMonth.objects.create(company=self.company, month_start=self.start)
        self.assertContains(self.client.post(self.url, self.adjustment()), "This month is finalized")
        self.assertFalse(PayrollAdjustment.objects.exists())

    def test_adjustments_require_company_admin_and_eligible_employee(self):
        self.plan(self.driver, salary=20000, currency="USD")
        other = Company.objects.create(name="Other")
        stranger = other.employees.create(role="driver", employee_code="D1", name="Private", joining_date=self.start)
        self.plan(stranger, salary=20000)
        for employee in [self.supervisor, stranger]:
            response = self.client.post(self.url, self.adjustment(employee=employee.pk))
            self.assertEqual(response.status_code, 404)
        for user in [self.manager, User.objects.create_superuser(username="platform")]:
            self.client.force_login(user)
            self.assertEqual(self.client.post(self.url, self.adjustment()).status_code, 403)
        self.assertFalse(PayrollAdjustment.objects.exists())
        self.client.force_login(self.admin)
        self.driver.deactivation_date = self.tuesday
        self.driver.save()
        self.assertEqual(self.client.post(self.url, self.adjustment(month="2026-03")).status_code, 404)
        self.client.post(self.url, self.adjustment())
        self.assertEqual(self.preview().context["totals"], {"USD": Decimal("100.25")})

    def test_srs_commissions_and_daily_loss_floor(self):
        self.plan(self.supervisor, rate=6)
        self.plan(self.driver, salary=20000, rate=30)
        self.assign(self.driver, self.start)
        self.assign(self.supervisor, self.start)
        self.income(self.monday, 12000)
        self.expense(self.monday, "road", 1200)
        self.expense(self.monday, "road", 1800)
        self.expense(self.monday, "fuel", 2500)
        self.expense(self.monday, "garage", 1000)
        self.expense(self.monday, "road", 5000, removed=True)
        self.income(self.tuesday, 100)
        self.expense(self.tuesday, "road", 200)
        Attendance.objects.create(employee=self.driver, date=self.monday, status="Present")
        response = self.preview()
        driver, manager = response.context["lines"]
        self.assertEqual(driver["commission"], 1950)
        self.assertEqual(manager["commission"], 540)
        self.assertEqual(driver["payable"], 2950)
        self.assertEqual(manager["commission_days"], 1)
        self.assertEqual(response.context["totals"], {"BDT": 3490})
        self.assertContains(response, "3490.00 BDT")
        self.assertContains(response, "6500.00")

    def test_salary_hire_leave_holiday_and_deactivation(self):
        self.driver.joining_date = self.monday
        self.driver.deactivation_date = date(2026, 2, 9)
        self.driver.save()
        self.plan(self.driver, salary=19000)
        self.company.holidays.create(date=self.tuesday, name="Closure")
        for day in [self.monday, self.tuesday, date(2026, 2, 7), date(2026, 2, 10)]:
            Attendance.objects.create(employee=self.driver, date=day, status="Present")
        for day, status in [(4, "Paid Leave"), (5, "Unpaid Leave")]:
            Leave.objects.create(employee=self.driver, start_date=date(2026, 2, day), end_date=date(2026, 2, day),
                                 leave_type=status, approved_by=self.admin)
        response = self.preview()
        driver = response.context["lines"][0]
        self.assertEqual(response.context["working_days"], 19)
        self.assertEqual(driver["counts"]["Present"], 3)
        self.assertEqual(driver["counts"]["Absent"], 1)
        self.assertEqual(driver["counts"]["Unpaid Leave"], 1)
        self.assertEqual(driver["payable_days"], 2)
        self.assertEqual(driver["fixed"], 2000)

    def test_multiple_vehicles_holiday_commission_and_midnight_boundary(self):
        self.plan(self.supervisor, rate=10)
        self.assign(self.supervisor, self.start, self.monday)
        second = Vehicle.objects.create(company=self.company, vehicle_code="Truck 2", opening_odometer=0, is_archived=True)
        self.assign(self.supervisor, self.start, self.tuesday, second)
        self.income(self.start, "100.05")
        self.income(self.start, "200.05", second)
        self.income(self.monday, 9000)
        self.income(self.tuesday, 10000, second)
        self.supervisor.deactivation_date = self.tuesday
        self.supervisor.save()
        manager = self.preview().context["lines"][1]
        self.assertEqual(manager["commission"], Decimal("30.02"))
        self.assertEqual(manager["commission_days"], 1)
        self.assertEqual(len(manager["details"]), 2)

    def test_same_day_handover_credits_only_last_driver(self):
        other = self.company.employees.create(role="driver", employee_code="D2", name="Ben", joining_date=self.start)
        self.plan(self.driver, rate=25)
        self.plan(other, rate=10)
        first = self.assign(self.driver, self.start, self.tuesday)
        first.ended_at -= timedelta(hours=4)
        first.save()
        second = self.assign(other, self.tuesday)
        second.started_at = first.ended_at
        second.save()
        self.income(self.start, 100)
        self.income(self.monday, 2000)
        page = self.preview()
        driver, replacement, manager = page.context["lines"]
        self.assertEqual(driver["commission"], 25)
        self.assertEqual(replacement["commission"], 200)
        self.assertContains(page, "Review same-day handovers")
        self.assertIn("Ben", page.context["handovers"][0])
        other.pay_plans.update(pay_type="fixed", commission_percent=0, monthly_salary=1000)
        self.assertContains(self.preview(), "Review same-day handovers")

    def test_mid_month_joining_and_schedule_change(self):
        self.driver.joining_date = date(2026, 2, 16)
        self.driver.save()
        self.company.weekly_schedules.create(effective_from=self.driver.joining_date, working_days=[0, 1, 2])
        self.plan(self.driver, salary=16000)
        Leave.objects.create(employee=self.driver, start_date=self.driver.joining_date, end_date=date(2026, 2, 28),
                             leave_type="Paid Leave", approved_by=self.admin)
        response = self.preview()
        driver = response.context["lines"][0]
        self.assertEqual(response.context["working_days"], 16)
        self.assertEqual(driver["payable_days"], 6)
        self.assertEqual(driver["fixed"], 6000)

    def test_current_month_uses_earned_days_and_historical_pay_plan(self):
        self.today.return_value = self.monday
        self.plan(self.driver, salary=12345)
        self.plan(self.driver, salary=30000, start=date(2026, 3, 1))
        for day in [self.monday, self.tuesday]:
            Attendance.objects.create(employee=self.driver, date=day, status="Present")
        page = self.client.get(self.url)
        self.assertEqual(page.context["through"], self.monday)
        self.assertEqual(page.context["lines"][0]["fixed"], Decimal("617.25"))
        self.assertContains(page, "Missing pay plan")
        self.assertTrue(page.context["incomplete"])
        self.today.return_value = date(2026, 3, 2)
        self.assertEqual(self.preview().context["lines"][0]["fixed"], Decimal("1234.50"))

    def test_missing_calendar_and_currency_conflict_require_review(self):
        self.company.weekly_schedules.all().delete()
        self.plan(self.driver, salary=20000)
        self.plan(self.supervisor, rate=6)
        self.assign(self.supervisor, self.start)
        self.income(self.monday, 12000)
        self.expense(self.monday, "road", 200, currency="USD")
        page = self.preview()
        self.assertContains(page, "Needs working calendar")
        self.assertContains(page, "Review currency")
        self.assertEqual(page.context["totals"], {})

    def test_permissions_month_validation_and_tenant_isolation(self):
        other = Company.objects.create(name="Other")
        other.employees.create(role="driver", employee_code="D1", name="Private", joining_date=self.start)
        self.assertContains(self.client.get(reverse("staff_home")), "Monthly payroll preview")
        self.assertNotContains(self.preview(), "Private")
        ClosedMonth.objects.create(company=self.company, month_start=self.start)
        self.assertContains(self.preview(), "This month is finalized")
        for month in ["2026-04", "2026-13", "invalid"]:
            page = self.client.get(self.url, {"month": month})
            self.assertTrue(page.context["form"].errors)
        for user in [self.manager, User.objects.create_superuser(username="platform")]:
            self.client.force_login(user)
            self.assertEqual(self.preview().status_code, 403)
