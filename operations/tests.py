from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from employees.models import Employee, company_today
from vehicles.models import Assignment, Vehicle
from .models import ClosedMonth, DailyIncome, IncomeChange


class DailyIncomeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise")
        cls.admin = User.objects.create_user(username="owner", role=UserRole.COMPANY_ADMIN, company=cls.company)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.today = company_today(cls.company)
        cls.employee = Employee.objects.create(
            company=cls.company, role="manager", manager_account=cls.manager, employee_code="M1",
            name="Sam", joining_date=cls.today - timedelta(days=30),
        )
        cls.vehicle = Vehicle.objects.create(company=cls.company, vehicle_code="Truck 01",
                                             registration_number="T-1", vehicle_type="Truck", opening_odometer=0)
        cls.assignment = Assignment.objects.create(vehicle=cls.vehicle, employee=cls.employee, role="manager",
                                                    started_at=timezone.now() - timedelta(days=2), started_by=cls.admin)

    def setUp(self):
        self.client.force_login(self.manager)
        self.url = reverse("operations:save_income", args=[self.vehicle.pk])
        self.data = {"date": self.today, "status": "income", "amount": "12000.50", "action": "add"}

    def test_manager_submit_once_and_cannot_correct(self):
        self.assertContains(self.client.get(reverse("staff_home")), "income is pending")
        response = self.client.post(self.url, self.data, follow=True)
        self.assertContains(response, "12000.50 BDT")
        self.client.post(self.url, {**self.data, "amount": "210"})
        self.assertEqual(DailyIncome.objects.get().amount, Decimal("12000.50"))
        self.assertEqual(IncomeChange.objects.count(), 1)
        self.assertNotContains(self.client.get(reverse("staff_home")), "income is pending")
        for action in ["correct", "remove"]:
            self.assertEqual(self.client.post(self.url, {**self.data, "action": action}).status_code, 403)

    def test_explicit_no_income_and_amount_validation(self):
        for fields in [{"amount": ""}, {"amount": "0"}, {"amount": "-2"}, {"amount": "1.001"}, {"status": "none"}]:
            self.client.post(self.url, {**self.data, **fields})
        self.assertFalse(DailyIncome.objects.exists())
        self.client.post(self.url, {**self.data, "status": "none", "amount": ""})
        self.assertIsNone(DailyIncome.objects.get().amount)

    def test_assignment_dates_and_current_access(self):
        self.client.post(self.url, {**self.data, "date": self.today + timedelta(days=1)})
        old = self.today - timedelta(days=4)
        self.assertEqual(self.client.post(self.url, {**self.data, "date": old}).status_code, 404)
        self.assertNotContains(self.client.get(reverse("operations:income"), {"date": old}), "Truck 01")
        self.assertFalse(DailyIncome.objects.exists())
        self.client.post(self.url, {**self.data, "date": self.today - timedelta(days=1)})
        self.assertEqual(DailyIncome.objects.count(), 1)
        self.assignment.ended_at = timezone.now()
        self.assignment.save()
        self.assertEqual(self.client.post(self.url, self.data).status_code, 404)
        self.assertNotContains(self.client.get(reverse("operations:income")), "Truck 01")

    def test_admin_corrections_and_removal_keep_audit(self):
        self.client.post(self.url, self.data)
        entry = DailyIncome.objects.get()
        self.client.force_login(self.admin)
        edit = {**self.data, "action": "correct", "status": "none", "amount": "",
                "version": f"{entry.pk}-1", "reason": "Recorded against wrong truck"}
        self.client.post(self.url, edit)
        entry.refresh_from_db()
        self.assertIsNone(entry.amount)
        self.assertEqual(entry.created_by, self.manager)
        change = IncomeChange.objects.get(action="correct")
        self.assertEqual(change.previous_amount, Decimal("12000.50"))
        self.assertEqual(change.reason, edit["reason"])
        self.assertEqual(change.actor, self.admin)
        self.client.post(self.url, {**edit, "action": "remove"})
        self.assertTrue(DailyIncome.objects.exists())
        self.client.post(self.url, {**edit, "action": "remove", "version": f"{entry.pk}-2"})
        self.assertFalse(DailyIncome.objects.exists())
        self.assertEqual(IncomeChange.objects.count(), 3)

    def test_finalized_month_blocks_all_writes(self):
        self.client.post(self.url, self.data)
        entry = DailyIncome.objects.get()
        ClosedMonth.objects.create(company=self.company, month_start=self.today.replace(day=1))
        self.client.force_login(self.admin)
        for action in ["add", "correct", "remove"]:
            response = self.client.post(self.url, {
                **self.data, "amount": "120", "action": action, "version": f"{entry.pk}-1", "reason": "Adjustment",
            }, follow=True)
            self.assertContains(response, "This month is finalized.")
        self.assertEqual(IncomeChange.objects.count(), 1)
        self.assertEqual(DailyIncome.objects.get().amount, Decimal("12000.50"))

    def test_tenant_role_and_archive_boundaries(self):
        other = Company.objects.create(name="River")
        self.client.force_login(User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN))
        self.assertEqual(self.client.post(self.url, self.data).status_code, 404)
        self.client.force_login(User.objects.create_superuser(username="platform"))
        self.assertEqual(self.client.get(reverse("operations:income")).status_code, 403)
        self.client.force_login(self.admin)
        self.vehicle.is_archived = True
        self.vehicle.save()
        self.assertEqual(self.client.post(self.url, self.data).status_code, 404)
        self.assertFalse(DailyIncome.objects.exists())
