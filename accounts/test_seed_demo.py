from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings

from bookings.comparisons import ComparisonForm, compare
from bookings.models import BookingRevenue, MockPayment
from customers.models import CustomerAccount
from employees.models import PayrollRun
from .models import Company, User


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class DemoTests(TestCase):
    @patch("accounts.management.commands.seed_demo.getpass", return_value="temporary-test-input")
    def test_seed_once_and_preserve_platform_admin(self, password):
        platform = User.objects.create_superuser(username="platform", password="platform-test-input")
        call_command("seed_demo", stdout=StringIO())
        call_command("seed_demo", stdout=StringIO())
        password.assert_called_once()
        platform.refresh_from_db()
        self.assertTrue(platform.check_password("platform-test-input"))
        self.assertEqual(Company.objects.count(), 2)
        self.assertEqual(User.objects.count(), 7)
        self.assertEqual(CustomerAccount.objects.count(), 4)
        for account in [*User.objects.exclude(pk=platform.pk), *CustomerAccount.objects.all()]:
            self.assertTrue(account.check_password(password.return_value))
        for company in Company.objects.all():
            self.assertTrue(company.booking_profile.is_published)
            self.assertEqual(PayrollRun.objects.filter(closed_month__company=company).count(), 2)
            self.assertEqual(company.bookings.filter(status="in_transit").count(), 1)
            self.assertEqual(company.bookings.filter(status="quoted", quotes__status="open").count(), 1)
            ready = company.bookings.get(status="requested", feasibility_checked_at__isnull=False)
            initial = ComparisonForm(ready).initial
            form = ComparisonForm(ready, initial)
            self.assertTrue(form.is_valid(), form.errors)
            self.assertGreaterEqual(compare(ready, form.cleaned_data)["count"], 3)
        self.assertEqual(BookingRevenue.objects.filter(income=None).count(), 2)
        self.assertEqual(MockPayment.objects.count(), 24)
        for revenue in BookingRevenue.objects.exclude(income=None).select_related("income"):
            self.assertEqual(revenue.vehicle_id, revenue.income.vehicle_id)
            self.assertEqual(revenue.recognition_date, revenue.income.date)
            self.assertGreaterEqual(revenue.income.amount, revenue.amount)
