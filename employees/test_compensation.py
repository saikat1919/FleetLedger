from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from .models import Employee


class CompensationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="River Transport")
        cls.admin = User.objects.create_user(username="admin", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.driver = Employee.objects.create(
            company=cls.company, employee_code="D1", name="Sam", role="driver", joining_date=date(2026, 12, 4)
        )

    def setUp(self):
        self.client.force_login(self.admin)
        self.page = reverse("employees:compensation", args=[self.driver.pk])
        self.save_url = reverse("employees:save_pay_plan", args=[self.driver.pk])
        self.date_patch = patch("employees.compensation.company_today", return_value=date(2026, 12, 11))
        self.today = self.date_patch.start()
        self.addCleanup(self.date_patch.stop)

    def submit(self, pay_type, salary="", percent="", effective="2026-12-04"):
        return self.client.post(self.save_url, {
            "pay_type": pay_type, "monthly_salary": salary,
            "commission_percent": percent, "effective_from": effective,
        })

    def test_initial_and_next_month_terms(self):
        self.assertRedirects(self.submit("fixed", "24000.50"), self.page)
        initial = self.driver.pay_plans.get()
        self.assertEqual(initial.monthly_salary, Decimal("24000.50"))
        self.assertEqual(initial.created_by, self.admin)
        self.assertEqual(initial.currency, "BDT")
        self.assertIsNone(self.driver.compensation_on(date(2026, 12, 3)))
        self.assertRedirects(self.submit("hybrid", "18000", "6.25", "2027-01-01"), self.page)
        scheduled = self.driver.pay_plans.get(effective_from=date(2027, 1, 1))
        self.assertEqual(scheduled.commission_percent, Decimal("6.25"))
        self.assertEqual(self.driver.compensation_on(date(2026, 12, 31)), initial)
        self.assertEqual(self.driver.compensation_on(date(2027, 1, 1)), scheduled)
        self.today.return_value = date(2027, 1, 1)
        self.client.post(reverse("employees:cancel_pay_plan", args=[self.driver.pk, scheduled.pk]))
        self.assertEqual(self.driver.compensation_on(date(2027, 1, 1)), scheduled)
        self.assertContains(self.client.get(self.page), "6.25%")

    def test_cancel_pending_change_and_submit_replacement(self):
        self.submit("commission", percent="15")
        self.submit("fixed", "20000", effective="2027-01-01")
        self.submit("fixed", "20000", effective="2027-01-01")
        pending = self.driver.pay_plans.get(effective_from=date(2027, 1, 1))
        self.client.post(reverse("employees:cancel_pay_plan", args=[self.driver.pk, pending.pk]))
        pending.refresh_from_db()
        self.assertEqual(pending.cancelled_by, self.admin)
        self.assertEqual(self.driver.compensation_on(date(2027, 1, 1)).pay_type, "commission")
        self.submit("commission", percent="20", effective="2027-01-01")
        self.assertEqual(self.driver.compensation_on(date(2027, 1, 1)).commission_percent, 20)

    def test_scheduling_uses_company_local_month_boundary(self):
        self.submit("fixed", "500")
        self.date_patch.stop()
        instant = datetime(2026, 12, 31, 18, 1, tzinfo=timezone.utc)
        with patch("django.utils.timezone.now", return_value=instant):
            self.client.force_login(self.admin)
            response = self.client.get(self.page)
            self.assertEqual(response.context["effective_from"], date(2027, 2, 1))

    def test_invalid_terms_and_tampered_effective_date(self):
        for pay_type, salary, rate in [
            ("fixed", "", ""), ("fixed", "500", "1"), ("commission", "20", "5"),
            ("hybrid", "50", ""), ("commission", "", "100.01"), ("fixed", "-1", ""),
        ]:
            with self.subTest(pay_type=pay_type, salary=salary, rate=rate):
                self.assertTrue(self.submit(pay_type, salary, rate).context["form"].errors)
        self.submit("fixed", "1000", effective="2026-11-01")
        self.assertFalse(self.driver.pay_plans.exists())

    def test_deactivation_preserves_earned_terms_and_cancels_future_change(self):
        self.submit("fixed", "8000")
        self.submit("fixed", "9000", effective="2027-01-01")
        with patch("employees.views.company_today", return_value=date(2026, 12, 15)):
            self.client.post(reverse("employees:deactivate", args=[self.driver.pk]))
        self.driver.refresh_from_db()
        self.assertEqual(self.driver.compensation_on(date(2026, 12, 15)).monthly_salary, 8000)
        self.assertIsNone(self.driver.compensation_on(date(2026, 12, 16)))
        self.assertTrue(self.driver.pay_plans.filter(cancelled_by=self.admin).exists())
        self.submit("fixed", "7000", effective="2027-01-01")
        self.assertEqual(self.driver.pay_plans.count(), 2)

    def test_only_company_admin_can_access_pay_terms(self):
        other = Company.objects.create(name="Hill Transport")
        other_admin = User.objects.create_user(username="other-admin", company=other, role=UserRole.COMPANY_ADMIN)
        self.client.force_login(other_admin)
        self.assertEqual(self.client.get(self.page).status_code, 404)
        self.assertEqual(self.submit("fixed", "500").status_code, 404)
        for user in [
            User.objects.create_user(username="manager", company=self.company),
            User.objects.create_superuser(username="platform"),
        ]:
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.page).status_code, 403)
            self.assertEqual(self.submit("fixed", "500").status_code, 403)
