from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from employees.models import Employee, company_today
from vehicles.models import Assignment, Vehicle
from .models import ClosedMonth, Expense, ExpenseChange


class ExpenseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="River")
        cls.today = company_today(cls.company)
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        employee = Employee.objects.create(company=cls.company, employee_code="M1", role="manager",
                                           name="Sam", manager_account=cls.manager, joining_date=cls.today)
        cls.vehicle = Vehicle.objects.create(company=cls.company, vehicle_code="T1", registration_number="T-1",
                                             vehicle_type="Truck", opening_odometer=0)
        cls.assignment = Assignment.objects.create(employee=employee, vehicle=cls.vehicle, role="manager",
                                                   started_by=cls.admin, started_at=timezone.now())

    def setUp(self):
        self.client.force_login(self.manager)
        self.add = reverse("expenses:add", args=[self.vehicle.pk, self.today])
        self.data = {"kind": "road", "category": "Toll", "amount": "10.50", "details": "Bridge",
                     "action": "add", "submission_id": str(uuid4())}

    def test_individual_expenses_fuel_total_and_retries(self):
        page = self.client.get(self.add)
        self.assertEqual(page.status_code, 200)
        self.data["submission_id"] = page.context["token"]
        self.client.post(self.add, self.data)
        self.client.post(self.add, self.data)
        for kind in ["road", "garage", "garage", "fuel", "fuel"]:
            self.client.post(self.add, {**self.data, "kind": kind, "submission_id": str(uuid4())})
        self.assertEqual(Expense.objects.count(), 5)
        self.assertEqual(ExpenseChange.objects.count(), 5)
        self.assertContains(self.client.get(reverse("expenses:list")), "52.50 BDT")

    def test_invalid_fields_and_dates(self):
        for invalid in [{"category": ""}, {"amount": "-1"}, {"amount": "0"}, {"amount": "9.999"}]:
            response = self.client.post(self.add, {**self.data, **invalid})
            self.assertTrue(response.context["form"].errors)
        for offset, status in [(1, 400), (-2, 404)]:
            url = reverse("expenses:add", args=[self.vehicle.pk, self.today + timedelta(days=offset)])
            self.assertEqual(self.client.post(url, self.data).status_code, status)
        self.assertFalse(Expense.objects.exists())

    def test_admin_correct_remove_and_audit(self):
        self.client.post(self.add, self.data)
        expense = Expense.objects.get()
        edit = reverse("expenses:edit", args=[self.vehicle.pk, self.today, expense.pk])
        correction = {**self.data, "action": "correct", "revision": 1, "amount": "8.25", "reason": "Receipt checked"}
        self.assertEqual(self.client.post(edit, correction).status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(edit, {**correction, "reason": ""})
        self.assertEqual(ExpenseChange.objects.count(), 1)
        self.client.post(edit, correction)
        self.client.post(edit, {**correction, "action": "remove"})
        expense.refresh_from_db()
        self.assertFalse(expense.removed)
        self.assertEqual(expense.amount, Decimal("8.25"))
        self.assertEqual(expense.created_by, self.manager)
        change = ExpenseChange.objects.get(action="correct")
        self.assertEqual(change.before["amount"], "10.50")
        self.assertEqual(change.after["amount"], "8.25")
        self.assertEqual(change.actor, self.admin)
        self.client.post(edit, {**correction, "action": "remove", "revision": 2})
        self.client.post(self.add, self.data)
        self.assertFalse(Expense.objects.filter(removed=False).exists())
        self.assertEqual(ExpenseChange.objects.count(), 3)

    def test_assignment_tenant_and_archive_scope(self):
        self.client.post(self.add, self.data)
        other = Company.objects.create(name="Hill")
        outsider = User.objects.create_user(username="hill", company=other, role=UserRole.COMPANY_ADMIN)
        self.client.force_login(outsider)
        self.assertEqual(self.client.post(self.add, self.data).status_code, 404)
        self.assertNotContains(self.client.get(reverse("expenses:list")), "Bridge")
        self.client.force_login(self.manager)
        self.assignment.ended_at = timezone.now()
        self.assignment.save()
        self.assertEqual(self.client.get(self.add).status_code, 404)
        self.client.force_login(self.admin)
        self.vehicle.is_archived = True
        self.vehicle.save()
        self.client.post(self.add, {**self.data, "submission_id": str(uuid4())})
        self.assertEqual(Expense.objects.count(), 1)
        self.assertContains(self.client.get(reverse("expenses:list")), "10.50 BDT")

    def test_finalized_month_blocks_changes(self):
        self.client.post(self.add, self.data)
        self.client.force_login(self.admin)
        ClosedMonth.objects.create(company=self.company, month_start=self.today.replace(day=1))
        expense = Expense.objects.get()
        edit = reverse("expenses:edit", args=[self.vehicle.pk, self.today, expense.pk])
        for url, action in [(edit, "remove"), (edit, "correct"), (self.add, "add")]:
            response = self.client.post(url, {**self.data, "action": action, "submission_id": str(uuid4()),
                                              "reason": "Receipt checked", "revision": 1}, follow=True)
            self.assertContains(response, "This month is finalized.")
        self.assertEqual(ExpenseChange.objects.count(), 1)
