from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from operations.models import ClosedMonth
from vehicles.models import Assignment, Vehicle
from .models import Attendance, AttendanceChange, Employee


class AttendanceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise", time_zone="Asia/Dhaka")
        cls.today = date(2026, 1, 6)
        cls.yesterday = cls.today - timedelta(days=1)
        cls.now = datetime(2026, 1, 6, 17, 59, tzinfo=timezone.utc)
        cls.company.weekly_schedules.create(effective_from=cls.yesterday, working_days=[0, 1])
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.supervisor = cls.company.employees.create(
            role="manager", manager_account=cls.manager, employee_code="M1", name="Sam", joining_date=cls.yesterday
        )
        cls.driver = cls.company.employees.create(
            role="driver", employee_code="D1", name="Ahmed", joining_date=cls.yesterday
        )
        cls.other = cls.company.employees.create(
            role="driver", employee_code="D2", name="Jamal", joining_date=cls.today
        )
        cls.vehicle = Vehicle.objects.create(company=cls.company, vehicle_code="Truck 1", opening_odometer=0)
        for employee in [cls.supervisor, cls.driver]:
            Assignment.objects.create(vehicle=cls.vehicle, role=employee.role, employee=employee,
                                      started_at=cls.now - timedelta(days=1), started_by=cls.admin)

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.now)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.client.force_login(self.manager)
        self.url = reverse("employees:attendance")

    def sheet_data(self, day):
        response = self.client.get(self.url, {"date": day})
        data = {"date": day}
        for row in response.context["rows"]:
            if row["choices"]:
                pk = row["employee"].pk
                data[f"status_{pk}"] = row["status"]
                data[f"version_{pk}"] = row["version"]
        return data

    def test_manager_can_correct_only_own_drivers_until_company_midnight(self):
        self.assertContains(self.client.get(reverse("staff_home")), "Daily attendance")
        page = self.client.get(self.url)
        self.assertContains(page, "Ahmed")
        self.assertNotContains(page, "Jamal")
        self.assertNotContains(page, "Sam")
        data = self.sheet_data(self.today)
        field = f"status_{self.driver.pk}"
        data[field] = "Present"
        self.client.post(self.url, data)
        data = self.sheet_data(self.today)
        data[field] = "Absent"
        self.client.post(self.url, data)
        self.assertEqual(Attendance.objects.get().status, "Absent")
        self.assertEqual(AttendanceChange.objects.count(), 2)
        self.clock.return_value = self.now + timedelta(minutes=1)
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.assertEqual(self.client.get(self.url, {"date": self.today}).status_code, 403)
        self.assertContains(self.client.get(self.url), "Day Off")

    def test_admin_sheet_rollover_audit_and_month_lock(self):
        self.client.force_login(self.admin)
        data = self.sheet_data(self.today)
        self.assertEqual(data[f"status_{self.driver.pk}"], "Pending")
        data[f"status_{self.supervisor.pk}"] = "Present"
        data[f"status_{self.other.pk}"] = "Paid Leave"
        self.client.post(self.url, data)
        self.clock.return_value = self.now + timedelta(minutes=1)
        past = self.sheet_data(self.today)
        self.assertEqual(past[f"status_{self.supervisor.pk}"], "Present")
        self.assertEqual(past[f"status_{self.other.pk}"], "Paid Leave")
        self.assertEqual(past[f"status_{self.driver.pk}"], "Absent")
        past[f"status_{self.driver.pk}"] = "Present"
        self.client.post(self.url, past)
        change = AttendanceChange.objects.get(employee=self.driver)
        self.assertEqual(change.previous_status, "Absent")
        self.assertEqual(change.actor, self.admin)
        ClosedMonth.objects.create(company=self.company, month_start=self.today.replace(day=1))
        self.assertEqual(self.client.post(self.url, past).status_code, 403)
        self.assertNotContains(self.client.get(self.url, {"date": self.today}), "Save attendance")
        self.assertEqual(Attendance.objects.count(), 3)

    def test_changed_manager_cannot_use_old_or_new_sheet_on_transfer_day(self):
        data = self.sheet_data(self.today)
        data[f"status_{self.driver.pk}"] = "Present"
        self.client.post(self.url, data)
        transfer = self.now - timedelta(hours=1)
        self.supervisor.vehicle_assignments.update(ended_at=transfer, ended_by=self.admin)
        new_user = User.objects.create_user(username="second", company=self.company)
        new_manager = self.company.employees.create(
            manager_account=new_user, role="manager", name="Karim", employee_code="M2", joining_date=self.today
        )
        Assignment.objects.create(vehicle=self.vehicle, employee=new_manager, role="manager",
                                  started_at=transfer, started_by=self.admin)
        for user in [self.manager, new_user]:
            self.client.force_login(user)
            self.assertNotContains(self.client.get(self.url), "Ahmed")
            self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.sheet_data(self.today)[f"status_{self.driver.pk}"], "Present")
        self.clock.return_value = self.now + timedelta(days=1)
        self.client.force_login(new_user)
        self.assertContains(self.client.get(self.url), "Ahmed")

    def test_holiday_work_and_correction_restore_automatic_status(self):
        self.company.holidays.create(date=self.today, name="Holiday")
        field = f"status_{self.driver.pk}"
        data = self.sheet_data(self.today)
        self.assertEqual(data[field], "Company Holiday")
        data[field] = "Absent"
        self.assertEqual(self.client.post(self.url, data).status_code, 400)
        data[field] = "Present"
        self.client.post(self.url, data)
        self.assertEqual(self.sheet_data(self.today)[field], "Present")
        self.clock.return_value = self.now + timedelta(days=1)
        self.client.force_login(self.admin)
        data = self.sheet_data(self.today)
        data[field] = "Company Holiday"
        self.client.post(self.url, data)
        self.assertEqual(self.sheet_data(self.today)[field], "Company Holiday")
        self.assertFalse(Attendance.objects.exists())
        self.assertEqual(AttendanceChange.objects.count(), 2)

    def test_stale_sheet_and_unauthorized_rows_cannot_partially_save(self):
        self.client.force_login(self.admin)
        stale = self.sheet_data(self.today)
        stale[f"status_{self.other.pk}"] = "Present"
        self.client.force_login(self.manager)
        data = self.sheet_data(self.today)
        field = f"status_{self.driver.pk}"
        data[field] = "Paid Leave"
        self.assertEqual(self.client.post(self.url, data).status_code, 400)
        data[field] = "Present"
        self.assertEqual(self.client.post(self.url, {**data, "status_999": "Present"}).status_code, 403)
        self.assertFalse(Attendance.objects.exists())
        self.client.post(self.url, data)
        self.client.force_login(self.admin)
        response = self.client.post(self.url, stale, follow=True)
        self.assertContains(response, "Attendance changed")
        self.assertEqual(Attendance.objects.get().employee, self.driver)

    def test_employment_dates_and_company_scope(self):
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(self.url, {"date": self.yesterday}), "Jamal")
        other_company = Company.objects.create(name="Another")
        outsider = Employee.objects.create(company=other_company, role="driver", name="Outsider",
                                           employee_code="D1", joining_date=self.today)
        self.assertNotContains(self.client.get(self.url), "Outsider")
        data = self.sheet_data(self.today)
        data[f"status_{outsider.pk}"] = "Absent"
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.client.post(reverse("employees:deactivate", args=[self.other.pk]))
        self.assertNotIn(f"status_{self.other.pk}", self.sheet_data(self.today))
        self.assertEqual(self.client.get(self.url, {"date": self.today + timedelta(days=1)}).status_code, 403)
        self.client.force_login(User.objects.create_superuser(username="platform"))
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_managers_cannot_replace_leave_and_an_existing_mark_survives_deactivation(self):
        field = f"status_{self.driver.pk}"
        manager_data = self.sheet_data(self.today)
        self.client.force_login(self.admin)
        data = self.sheet_data(self.today)
        data[field] = "Unpaid Leave"
        self.client.post(self.url, data)
        self.client.force_login(self.manager)
        self.assertNotIn(field, self.sheet_data(self.today))
        manager_data[field] = "Absent"
        self.assertEqual(self.client.post(self.url, manager_data).status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(reverse("employees:deactivate", args=[self.driver.pk]))
        self.assertEqual(self.sheet_data(self.today)[field], "Unpaid Leave")
        self.clock.return_value = self.now + timedelta(days=1)
        self.client.force_login(self.admin)
        self.assertNotIn(field, self.sheet_data(self.today + timedelta(days=1)))
