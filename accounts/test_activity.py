from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone as django_timezone

from employees.models import AttendanceChange, Leave, PayPlan, company_today
from operations.models import Expense, ExpenseChange, IncomeChange, MileageChange
from vehicles.models import Assignment
from .models import AuditEvent, Company, User, UserRole


class ActivityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise", time_zone="America/New_York")
        cls.admin = User.objects.create_user(username="owner", role=UserRole.COMPANY_ADMIN, company=cls.company)
        cls.manager = User.objects.create_user(username="dispatcher", company=cls.company)
        cls.platform = User.objects.create_superuser(username="platform-owner")
        cls.other = Company.objects.create(name="Other")
        cls.other_admin = User.objects.create_user(username="other-admin", role=UserRole.COMPANY_ADMIN, company=cls.other)
        cls.today = company_today(cls.company)
        cls.truck = cls.company.vehicles.create(vehicle_code="Truck A", opening_odometer=0)
        cls.driver = cls.company.employees.create(role="driver", name="Sam", employee_code="D1",
                                                  joining_date=cls.today - timedelta(days=30))

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse("activity_history")

    def test_company_admin_only_read_only_and_isolated(self):
        self.assertContains(self.client.get(reverse("staff_home")), "Activity history")
        self.assertEqual(Client().get(self.url).status_code, 302)
        self.assertEqual(self.client.post(self.url, {}).status_code, 405)
        for user in [self.manager, self.platform]:
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.other_admin)
        self.client.post(reverse("vehicles:archive", args=[self.truck.pk]))
        self.assertFalse(AuditEvent.objects.exists())
        self.client.force_login(self.admin)
        self.client.post(reverse("vehicles:archive", args=[self.truck.pk]))
        self.client.post(reverse("vehicles:archive", args=[self.truck.pk]))
        self.assertContains(self.client.get(self.url), "Vehicle archived", count=1)
        self.client.force_login(self.other_admin)
        page = self.client.get(self.url, {"company": self.company.pk})
        self.assertContains(page, "No activity matches")
        self.assertNotContains(page, "Truck A")
        self.assertIn("no-store", page["Cache-Control"])

    def test_local_recording_day_and_link_to_correction(self):
        day = date(2026, 1, 10)
        operating_day = day - timedelta(days=3)
        url = reverse("operations:save_income", args=[self.truck.pk])
        data = {"date": operating_day, "status": "income", "amount": "80.00", "action": "add"}
        with patch("django.utils.timezone.now", return_value=datetime(2026, 1, 10, 4, 59, tzinfo=timezone.utc)):
            self.client.post(url, data)
        entry = self.truck.daily_incomes.get()
        with patch("django.utils.timezone.now", return_value=datetime(2026, 1, 10, 5, 0, tzinfo=timezone.utc)):
            self.client.post(url, {**data, "action": "correct", "amount": "100", "version": f"{entry.pk}-1",
                                   "reason": "Checked receipt"})
        page = self.client.get(self.url, {"date": day, "area": "vehicles"})
        self.assertContains(page, "Income corrected")
        self.assertContains(page, "00:00:00")
        self.assertNotContains(page, "Income added")
        change = IncomeChange.objects.get(action="correct")
        link = reverse("operations:income", query={"date": operating_day})
        self.assertContains(page, f"{link}#record-{change.pk}")
        history = self.client.get(link)
        self.assertContains(history, f'id="record-{change.pk}"')
        self.assertContains(history, "Checked receipt")
        previous = self.client.get(self.url, {"date": day - timedelta(days=1)})
        self.assertContains(previous, "Income added")
        self.assertNotContains(previous, "Income corrected")

    def test_login_failures_omit_request_data_and_unrelated_accounts(self):
        for username in [self.manager.username, self.other_admin.username, "unknown-account"]:
            Client().post(reverse("staff_login"), {"username": username, "password": "private-value"},
                          REMOTE_ADDR="192.0.2.10", HTTP_USER_AGENT="Private device")
        page = self.client.get(self.url, {"area": "login"})
        self.assertContains(page, "Failed sign-in</strong>", count=1)
        self.assertContains(page, "dispatcher")
        self.assertContains(page, "Unverified")
        for value in ["private-value", "192.0.2.10", "Private device", "unknown-account", "other-admin"]:
            self.assertNotContains(page, value)
        self.assertNotContains(self.client.get(self.url, {"area": "admin"}), "dispatcher")

    def test_admin_changes_record_only_safe_details(self):
        secret = "Temporary-Access-3829"
        self.client.post(reverse("reset_manager_password", args=[self.manager.pk]),
                         {"new_password1": secret, "new_password2": secret})
        reset = AuditEvent.objects.get()
        self.assertEqual(reset.actor, self.admin)
        self.assertEqual(reset.target, "dispatcher")
        self.assertEqual(reset.details, "")
        self.client.force_login(self.platform)
        url = reverse("admin:accounts_company_change", args=[self.company.pk])
        data = {"name": self.company.name, "currency": "BDT", "time_zone": self.company.time_zone}
        self.client.post(url, data)
        self.client.post(url, {**data, "is_active": "on"})
        self.client.post(url, {**data, "is_active": "on"})
        self.client.force_login(self.admin)
        page = self.client.get(self.url, {"area": "admin"})
        self.assertContains(page, "Company suspended", count=1)
        self.assertContains(page, "Company reactivated", count=1)
        self.assertContains(page, "Temporary password set")
        self.assertNotContains(page, secret)
        self.assertNotContains(page, self.platform.username)
        self.assertEqual(AuditEvent.objects.get(action="Company suspended").actor, self.platform)

    def test_assignment_attendance_leave_and_pay_history(self):
        Assignment.objects.create(vehicle=self.truck, employee=self.driver, role="driver", started_by=self.admin,
                                  started_at=django_timezone.now())
        AttendanceChange.objects.create(employee=self.driver, actor=self.manager, date=self.today,
                                        previous_status="Pending", new_status="Present")
        tomorrow = self.today + timedelta(days=1)
        Leave.objects.create(employee=self.driver, approved_by=self.admin, start_date=tomorrow,
                             end_date=tomorrow, leave_type="Paid Leave")
        PayPlan.objects.create(employee=self.driver, created_by=self.admin, effective_from=tomorrow,
                               pay_type="fixed", monthly_salary=5000, currency="BDT")
        self.client.post(reverse("employees:deactivate", args=[self.driver.pk]))
        page = self.client.get(self.url)
        for label in ["Driver assigned", "Driver unassigned", "Pending → Present", "Leave approved",
                      "Leave cancelled", "Pay plan saved", "Pay plan cancelled", "Employee deactivated"]:
            self.assertContains(page, label)
        self.client.force_login(self.other_admin)
        self.assertContains(self.client.get(self.url), "No activity matches")

    def test_financial_history_and_source_links(self):
        expense = Expense.objects.create(vehicle=self.truck, date=self.today, kind="road", amount=75,
                                         currency="BDT", created_by=self.manager)
        ExpenseChange.objects.create(expense=expense, action="add", actor=self.manager, after=expense.audit_values())
        MileageChange.objects.create(vehicle=self.truck, date=self.today, action="remove", actor=self.admin)
        fields = {"date": self.today, "kind": "income", "currency": "BDT", "created_by": self.admin}
        original = self.company.transactions.create(**fields, details="Original", amount=100,
                                                    removed_by=self.admin, removed_at=django_timezone.now())
        self.company.transactions.create(**fields, details="Corrected", amount=95, replaces=original)
        page = self.client.get(self.url)
        for label in ["Expense added", "Mileage removed", "Transaction added", "Transaction corrected"]:
            self.assertContains(page, label, count=1)
        self.assertNotContains(page, "Transaction removed")
        for item in page.context["page"]:
            link, fragment = item["link"].split("#")
            self.assertContains(self.client.get(link), f'id="{fragment}"')
        self.client.force_login(self.other_admin)
        self.assertContains(self.client.get(self.url), "No activity matches")

    def test_pagination_and_invalid_filters(self):
        for number in range(51):
            self.company.audit_events.create(actor=self.admin, action="Vehicle added", target=f"Truck {number}")
        first = self.client.get(self.url, {"area": "admin"})
        self.assertContains(first, "Page 1 of 2")
        self.assertContains(first, f"area=admin&amp;date={self.today}&amp;page=2")
        self.assertEqual(len(first.context["page"]), 50)
        self.assertContains(self.client.get(self.url, {"area": "admin", "page": 2}), "Page 2 of 2")
        for filters in [{"area": "unknown"}, {"date": "bad"}, {"date": self.today + timedelta(days=1)}]:
            page = self.client.get(self.url, filters)
            self.assertTrue(page.context["form"].errors)
            self.assertNotContains(page, "Vehicle added")
