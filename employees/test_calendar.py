from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from operations.models import ClosedMonth
from .working_calendar import calendar_day


class CalendarTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise", time_zone="Asia/Dhaka")
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.other = Company.objects.create(name="Other")
        cls.today = date(2026, 1, 6)  # Tuesday in Dhaka, still Monday in UTC.
        cls.tomorrow = cls.today + timedelta(days=1)

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=datetime(2026, 1, 5, 19, tzinfo=timezone.utc))
        clock.start()
        self.addCleanup(clock.stop)
        self.client.force_login(self.admin)
        self.url = reverse("employees:calendar")

    def save_days(self, effective, days):
        return self.client.post(self.url, {"action": "schedule", "effective_from": effective, "working_days": days})

    def add_holiday(self, day, name="Fleet holiday"):
        return self.client.post(self.url, {"action": "holiday", "date": day, "name": name})

    def test_initial_schedule_and_next_day_change_preserve_history(self):
        self.assertContains(self.client.get(reverse("staff_home")), "Company working calendar")
        self.assertContains(self.client.get(self.url), "Schedule not configured")
        self.assertRedirects(self.save_days(self.today, [1, 2]), self.url)
        self.assertContains(self.client.get(self.url), "Working day")
        self.assertContains(self.save_days(self.today, [4]), "effective date changed")
        self.assertRedirects(self.save_days(self.tomorrow, [3, 4]), self.url)
        self.assertRedirects(self.save_days(self.tomorrow, [4]), self.url)
        self.assertEqual(self.company.weekly_schedules.count(), 2)
        self.assertContains(self.client.get(self.url, {"date": self.tomorrow}), "Day Off")
        self.assertEqual(calendar_day(self.company, self.today), "Working day")
        self.assertEqual(calendar_day(self.company, self.today - timedelta(days=1)), "Schedule not configured")
        # Restoring the original selection cancels tomorrow's pending change.
        self.save_days(self.tomorrow, [1, 2])
        self.assertEqual(self.company.weekly_schedules.count(), 1)
        self.assertEqual(calendar_day(self.company, self.tomorrow), "Working day")

    def test_holiday_overrides_week_and_can_be_removed(self):
        self.save_days(self.today, [1])
        for day in [self.today, self.tomorrow]:
            self.assertRedirects(self.add_holiday(day), self.url)
            self.assertContains(self.client.get(self.url, {"date": day}), "Company Holiday (Fleet holiday)")
            self.assertContains(self.add_holiday(day), "already exists")
            holiday = self.company.holidays.get(date=day)
            self.assertRedirects(self.client.post(reverse("employees:remove_holiday", args=[holiday.pk])), self.url)
        self.assertEqual(calendar_day(self.company, self.today), "Working day")
        self.assertEqual(calendar_day(self.company, self.tomorrow), "Day Off")

    def test_invalid_dates_days_and_closed_months(self):
        past = self.today - timedelta(days=1)
        self.add_holiday(past)
        self.save_days(self.today, [7])
        self.assertFalse(self.company.holidays.exists())
        self.assertFalse(self.company.weekly_schedules.exists())
        holiday = self.company.holidays.create(date=past, name="Earlier holiday")
        self.client.post(reverse("employees:remove_holiday", args=[holiday.pk]))
        self.assertTrue(self.company.holidays.filter(pk=holiday.pk).exists())
        self.add_holiday(self.today)
        ClosedMonth.objects.create(company=self.company, month_start=self.today.replace(day=1))
        self.assertContains(self.save_days(self.today, [0]), "finalized")
        self.add_holiday(self.tomorrow)
        today_holiday = self.company.holidays.get(date=self.today)
        self.client.post(reverse("employees:remove_holiday", args=[today_holiday.pk]))
        self.assertFalse(self.company.holidays.filter(date=self.tomorrow).exists())
        self.assertTrue(self.company.holidays.filter(pk=today_holiday.pk).exists())

    def test_only_company_admin_can_manage_own_calendar(self):
        other_holiday = self.other.holidays.create(date=self.tomorrow, name="Private holiday")
        remove = reverse("employees:remove_holiday", args=[other_holiday.pk])
        self.assertNotContains(self.client.get(self.url), "Private holiday")
        self.assertEqual(self.client.post(remove).status_code, 404)
        for user in [self.manager, User.objects.create_superuser(username="platform")]:
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(self.save_days(self.today, [0]).status_code, 403)
            self.assertEqual(self.add_holiday(self.tomorrow).status_code, 403)
            self.assertEqual(self.client.post(remove).status_code, 403)
