from datetime import date, datetime, timezone
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Company, User, UserRole
from employees.models import PayrollRun
from .models import ClosedMonth, DailyIncome, Expense


@override_settings(GROQ_API_KEY="dummy-test-key")
class ProfitAnalysisTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise")
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.truck = cls.company.vehicles.create(vehicle_code="Truck 1", opening_odometer=0)
        cls.first = date(2026, 1, 1)
        cls.second = date(2026, 2, 1)
        for day, amount in [(cls.first, 20000), (cls.second, 16000)]:
            DailyIncome.objects.create(vehicle=cls.truck, date=day, amount=amount, currency="BDT", created_by=cls.admin)
        for kind, amount in [("fuel", 1500), ("road", 500)]:
            Expense.objects.create(vehicle=cls.truck, date=cls.second, kind=kind, amount=amount,
                                   currency="BDT", created_by=cls.admin)

    def setUp(self):
        cache.clear()
        self.client.force_login(self.admin)
        self.url = reverse("explain_change")
        self.data = {"action": "compare", "period": "custom", "vehicle": self.truck.pk,
                     "earlier_start": self.first, "earlier_end": self.first,
                     "later_start": self.second, "later_end": self.second}

    def compare(self, **fields):
        return self.client.post(self.url, {**self.data, **fields})

    def test_vehicle_example_and_evidence(self):
        page = self.compare()
        self.assertContains(page, "Operating Profit (Before Payroll) (Provisional)")
        self.assertContains(page, "fell by 6,000.00")
        report = page.context["report"]
        item = report["comparisons"]["BDT"]
        self.assertEqual((item["earlier"], item["later"], item["difference"]), (20000, 14000, -6000))
        self.assertEqual([r["effect"] for r in item["factors"]], [-4000, -500, -1500, 0])
        self.assertFalse(report["incomplete"])
        self.assertContains(self.client.get(report["periods"][1]["fuel"]), "1500.00")
        self.assertContains(self.client.get(report["periods"][1]["vehicles"]), "Explain change")
        self.assertContains(self.client.get(reverse("company_report"), {"month": "2026-02"}), "Explain change")

    def test_payroll_once_and_matching_basis(self):
        worker = self.company.employees.create(role="driver", employee_code="1", name="Sam", joining_date=self.first)
        for day, salary in [(self.first, 500), (self.second, 800)]:
            closed = ClosedMonth.objects.create(company=self.company, month_start=day)
            run = PayrollRun.objects.create(closed_month=closed, finalized_by=self.admin, working_days=20,
                                            missing_calendar=False)
            run.lines.create(employee=worker, currency="BDT", monthly_salary=salary, commission_percent=0,
                             payable_days=20, commission_days=0, counts={}, details=[], fixed=salary,
                             commission=0, adjustment_total=0, payable=salary)
        for kind, amount in [("income", "240.55"), ("overhead", "100.25")]:
            self.company.transactions.create(date=self.second, kind=kind, amount=amount,
                                             created_by=self.admin, currency="BDT")
        question = "What drove the change in company net profit between the two finalized months?"
        page = self.compare(vehicle="", question=question)
        report = page.context["report"]
        self.assertEqual(report["basis"], "Net Profit")
        item = report["comparisons"]["BDT"]
        self.assertEqual(str(item["difference"]), "-6159.70")
        self.assertEqual(sum(r["effect"] for r in item["factors"]), item["difference"])
        self.assertEqual(item["factors"][-1]["effect"], -300)
        report = self.compare(vehicle="").context["report"]
        self.assertEqual(report["basis"], "Before Payroll")
        self.assertEqual(str(report["comparisons"]["BDT"]["difference"]), "-5859.70")
        page = self.compare(vehicle="", later_end=date(2026, 3, 1))
        self.assertContains(page, "Before Payroll (Provisional)")
        self.assertEqual(PayrollRun.objects.count(), 2)
        # A salary paid in another currency cannot create a zero before-payroll result.
        run.lines.update(currency="USD")
        report = self.compare(vehicle="", later_end="2026-02-28").context["report"]
        self.assertNotIn("USD", report["periods"][1]["totals"])

    @patch("django.utils.timezone.now", return_value=datetime(2026, 3, 4, 18, 1, tzinfo=timezone.utc))
    def test_elapsed_days_and_questions(self, clock):
        question = "Why did Truck 1’s operating profit fall this week?"
        page = self.compare(vehicle="", question=question)
        report = page.context["report"]
        self.assertEqual(report["vehicle"], self.truck)
        self.assertEqual([(p["start"], p["end"]) for p in report["periods"]], [
            (date(2026, 2, 23), date(2026, 2, 25)), (date(2026, 3, 2), date(2026, 3, 4)),
        ])
        self.assertContains(page, "Missing daily income for 3")
        self.assertContains(page, "Choose periods with financial entries")
        self.assertContains(self.compare(question="Why did this vehicle's operating profit fall this week?",
                                         vehicle=""), "Choose the vehicle")
        self.assertContains(self.compare(question="Can you forecast May?"), "sample questions")
        self.assertContains(self.compare(question=question.replace("Truck 1", "Unknown")), "matching vehicle")
        self.assertContains(self.compare(later_end="2026-03-05"), "partial day")
        self.assertContains(self.compare(later_end="2026-03-06"), "no later than today")
        with patch("operations.explanations.company_today", return_value=date(2026, 3, 31)):
            report = self.compare(period="month").context["report"]
        self.assertEqual([p["days"] for p in report["periods"]], [28, 28])
        clock.return_value = datetime(2026, 3, 1, 18, 1, tzinfo=timezone.utc)
        self.assertContains(self.compare(period="week"), "No full day has elapsed")

    def test_no_income_and_separate_currencies(self):
        DailyIncome.objects.update(amount=None)
        Expense.objects.filter(kind="road").update(currency="USD")
        page = self.compare()
        self.assertContains(page, "Explicit No Income")
        self.assertNotContains(page, "Missing daily income")
        self.assertContains(page, "No comparison for USD")
        self.assertEqual(page.context["report"]["comparisons"]["BDT"]["difference"], -1500)
        Expense.objects.update(removed=True)
        self.assertContains(self.compare(), "Profit was unchanged")

    def test_company_and_role_scope(self):
        other = Company.objects.create(name="Elsewhere")
        foreign = other.vehicles.create(vehicle_code="Foreign", opening_odometer=0)
        self.assertIsNone(self.compare(vehicle=foreign.pk).context["report"])
        self.assertEqual(self.compare(action="settings", enabled="on").status_code, 403)
        manager = User.objects.create_user(username="manager", company=self.company, role=UserRole.MANAGER)
        self.client.force_login(manager)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.compare(action="generate").status_code, 403)

    def enable_ai(self):
        self.company.profit_ai_allowed = True
        self.company.save()
        self.assertRedirects(self.client.post(self.url, {"action": "settings", "enabled": "on"}), self.url)

    @patch("operations.profit_ai.structured_reply")
    def test_validated_highlights_and_audit(self, model):
        self.compare(action="generate")
        model.assert_not_called()
        self.enable_ai()
        model.return_value = {"1": "fuel"}
        page = self.compare(action="generate")
        self.assertContains(page, "Groq AI highlights")
        self.assertEqual(model.call_args.args[2], {"1": {"income": "reduced profit", "fuel": "reduced profit",
                                                        "road": "reduced profit"}})
        pk = page.context["report"]["result"]
        event = self.company.audit_events.get(pk=pk)
        self.assertNotIn("6000", event.target)
        self.assertIn("openai/gpt-oss-20b", event.details)
        self.assertEqual(self.client.post(self.url, {"action": "flag", "result": pk}).status_code, 302)
        self.assertTrue(self.company.audit_events.filter(action="Profit explanation flagged").exists())
        self.assertEqual(DailyIncome.objects.count(), 2)
        self.assertEqual(Expense.objects.count(), 2)
        self.assertFalse(PayrollRun.objects.exists())

    @override_settings(PROFIT_HOURLY_LIMIT=2)
    @patch("operations.profit_ai.structured_reply", side_effect=[{"1": "invented"}, TimeoutError])
    def test_fallback_and_quota(self, model):
        self.enable_ai()
        for outcome in ["invalid", "unavailable", "limit"]:
            page = self.compare(action="generate")
            self.assertEqual(page.context["outcome"], outcome)
            self.assertContains(page, "fell by 6,000.00")
            self.assertNotContains(page, "Groq AI highlights")
        self.assertEqual(model.call_count, 2)

    def test_stale_highlights(self):
        self.enable_ai()

        def change_income(*args):
            DailyIncome.objects.filter(date=self.second).update(amount=17000)
            return {"1": "fuel"}

        with patch("operations.profit_ai.structured_reply", side_effect=change_income):
            page = self.compare(action="generate")
        self.assertEqual(page.context["outcome"], "stale")
        self.assertContains(page, "fell by 5,000.00")
        self.assertNotContains(page, "Groq AI highlights")
