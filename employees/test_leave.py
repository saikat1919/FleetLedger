from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from operations.models import ClosedMonth
from vehicles.models import Assignment, Vehicle
from .models import Attendance, AttendanceChange, Leave


class LeaveTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise", time_zone="Asia/Dhaka")
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.today = date(2026, 1, 6)  # Tuesday
        cls.tomorrow = cls.today + timedelta(days=1)
        cls.now = datetime(2026, 1, 6, 17, 59, tzinfo=timezone.utc)
        cls.company.weekly_schedules.create(effective_from=cls.today, working_days=[0, 1, 2, 3, 4])
        cls.driver = cls.company.employees.create(
            role="driver", name="Ahmed", employee_code="D1", joining_date=cls.today
        )
        cls.supervisor = cls.company.employees.create(
            role="manager", manager_account=cls.manager, name="Sam", employee_code="M1", joining_date=cls.today
        )
        vehicle = Vehicle.objects.create(company=cls.company, vehicle_code="Truck 1", opening_odometer=0)
        for employee in [cls.driver, cls.supervisor]:
            Assignment.objects.create(vehicle=vehicle, employee=employee, role=employee.role,
                                      started_at=cls.now - timedelta(hours=1), started_by=cls.admin)

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.now)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.client.force_login(self.admin)
        self.url = reverse("employees:leave")
        self.sheet = reverse("employees:attendance")
        self.data = {"employee": self.driver.pk, "leave_type": "Paid Leave",
                     "start_date": self.today, "end_date": self.tomorrow}

    def driver_row(self, day):
        response = self.client.get(self.sheet, {"date": day})
        return next(row for row in response.context["rows"] if row["employee"] == self.driver)

    def test_today_approval_and_past_correction(self):
        self.assertContains(self.client.get(reverse("staff_home")), "Employee leave")
        self.assertRedirects(self.client.post(self.url, self.data), self.url)
        self.assertEqual(Leave.objects.get().approved_by, self.admin)
        self.client.force_login(self.manager)
        row = self.driver_row(self.today)
        self.assertEqual(row["status"], "Paid Leave")
        self.assertEqual(row["choices"], [])
        self.clock.return_value = self.now + timedelta(minutes=1)
        self.client.force_login(self.admin)
        row = self.driver_row(self.today)
        self.assertEqual(row["status"], "Paid Leave")
        self.client.post(self.sheet, {"date": self.today, f"status_{self.driver.pk}": "Present",
                                      f"version_{self.driver.pk}": row["version"]})
        self.assertEqual(self.driver_row(self.today)["status"], "Present")
        self.assertEqual(AttendanceChange.objects.get().previous_status, "Paid Leave")
        self.assertEqual(self.driver_row(self.tomorrow)["status"], "Paid Leave")

    def test_future_edit_and_cancel_preserve_the_original_approval(self):
        future = {**self.data, "start_date": self.tomorrow}
        self.client.post(self.url, future)
        old = Leave.objects.get()
        edit = reverse("employees:edit_leave", args=[old.pk])
        self.assertContains(self.client.get(edit), 'value="2026-01-07"')
        update = {**future, "employee": self.supervisor.pk, "leave_type": "Unpaid Leave",
                  "end_date": self.tomorrow + timedelta(days=1)}
        self.assertRedirects(self.client.post(edit, update), self.url)
        self.client.post(edit, update)
        old.refresh_from_db()
        self.assertEqual(old.cancelled_by, self.admin)
        replacement = Leave.objects.get(cancelled_at__isnull=True)
        self.assertEqual(replacement.replaces, old)
        self.assertEqual(replacement.employee, self.driver)
        self.assertEqual(replacement.leave_type, "Unpaid Leave")
        self.assertEqual(Leave.objects.count(), 2)
        cancel = reverse("employees:cancel_leave", args=[replacement.pk])
        self.assertEqual(self.client.get(cancel).status_code, 405)
        self.assertRedirects(self.client.post(cancel), self.url)
        self.clock.return_value = self.now + timedelta(minutes=1)
        self.assertEqual(self.driver_row(self.tomorrow)["status"], "Pending")

    def test_start_date_locks_changes_at_local_midnight(self):
        self.client.post(self.url, {**self.data, "start_date": self.tomorrow, "leave_type": "Unpaid Leave"})
        leave = Leave.objects.get()
        self.clock.return_value = self.now + timedelta(minutes=1)
        self.client.post(reverse("employees:cancel_leave", args=[leave.pk]))
        self.client.post(reverse("employees:edit_leave", args=[leave.pk]), {**self.data, "start_date": self.tomorrow})
        self.assertIsNone(Leave.objects.get().cancelled_at)
        self.assertEqual(self.driver_row(self.tomorrow)["status"], "Unpaid Leave")

    def test_working_days_follow_holidays_and_schedule_changes(self):
        end = self.today + timedelta(days=9)
        response = self.client.post(self.url, {**self.data, "end_date": end}, follow=True)
        self.assertContains(response, "8 scheduled working days")
        self.company.holidays.create(date=self.tomorrow, name="Closure")
        self.company.weekly_schedules.create(effective_from=self.tomorrow, working_days=[2, 3])
        self.assertContains(self.client.get(self.url), "4 scheduled working days")
        self.clock.return_value = self.now + timedelta(days=4)
        self.client.force_login(self.admin)
        self.assertEqual(self.driver_row(self.tomorrow)["status"], "Company Holiday")
        self.assertEqual(self.driver_row(self.today + timedelta(days=2))["status"], "Paid Leave")
        self.assertEqual(self.driver_row(self.today + timedelta(days=3))["status"], "Day Off")

    def test_invalid_dates_conflicts_and_finalized_month(self):
        saturday = self.today + timedelta(days=4)
        for fields in [
            {"start_date": self.today - timedelta(days=1)}, {"end_date": self.today - timedelta(days=1)},
            {"start_date": saturday, "end_date": saturday}, {"leave_type": "Present"},
        ]:
            response = self.client.post(self.url, {**self.data, **fields})
            self.assertTrue(response.context["form"].errors)
        ClosedMonth.objects.create(company=self.company, month_start=date(2026, 2, 1))
        response = self.client.post(self.url, {**self.data, "end_date": date(2026, 3, 2)})
        self.assertContains(response, "finalized month")
        Attendance.objects.create(employee=self.driver, date=self.today, status="Present")
        self.assertContains(self.client.post(self.url, self.data), "Attendance is already recorded")
        self.assertFalse(Leave.objects.exists())
        future = {**self.data, "start_date": self.tomorrow}
        self.client.post(self.url, future)
        self.assertContains(self.client.post(self.url, self.data), "already has approved leave")
        edit = reverse("employees:edit_leave", args=[Leave.objects.get().pk])
        self.assertContains(self.client.post(edit, self.data), "Attendance is already recorded")
        self.assertIsNone(Leave.objects.get().cancelled_at)

    def test_deactivation_cancels_future_leave_and_prevents_approval(self):
        self.client.post(self.url, {**self.data, "start_date": self.tomorrow})
        self.client.post(reverse("employees:deactivate", args=[self.driver.pk]))
        self.assertEqual(Leave.objects.get().cancelled_by, self.admin)
        self.client.post(self.url, self.data)
        self.assertFalse(Leave.objects.filter(cancelled_at__isnull=True).exists())

    def test_only_admin_of_employee_company_can_manage_leave(self):
        self.client.post(self.url, self.data)
        leave = Leave.objects.get()
        cancel = reverse("employees:cancel_leave", args=[leave.pk])
        edit = reverse("employees:edit_leave", args=[leave.pk])
        for user in [self.manager, User.objects.create_superuser(username="platform")]:
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
            self.assertEqual(self.client.post(cancel).status_code, 403)
        other = Company.objects.create(name="Other")
        self.client.force_login(User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN))
        self.assertNotContains(self.client.get(self.url), self.driver.name)
        self.assertEqual(self.client.get(edit).status_code, 404)
        self.assertEqual(self.client.post(cancel).status_code, 404)
        self.assertIn("employee", self.client.post(self.url, self.data).context["form"].errors)
