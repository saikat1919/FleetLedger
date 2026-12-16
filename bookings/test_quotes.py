import uuid
from datetime import timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from customers.models import CustomerAccount
from employees.models import Attendance, Employee, Leave
from vehicles.models import Assignment
from .models import Booking, BookingQuote


class QuoteTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="River Transport", currency="INR", time_zone="Asia/Kolkata")
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.account = User.objects.create_user(username="manager", company=cls.company)
        cls.customer = CustomerAccount(full_name="Sam", email="sam@example.com", phone="01700123456",
                                       terms_version="demo-1")
        cls.customer.set_password("Sunny-Parcel-726")
        cls.customer.save()
        now = timezone.now()
        cls.start = (now + timedelta(days=2)).astimezone(ZoneInfo(cls.company.time_zone))
        cls.start = cls.start.replace(hour=9, minute=0, second=0, microsecond=0)
        cls.booking = Booking.objects.create(
            company=cls.company, customer=cls.customer, submission_id=uuid.uuid4(), terms_version="demo-1",
            company_name=cls.company.name, company_contact="dispatch@example.com", time_zone=cls.company.time_zone,
            pickup_start=cls.start, pickup_end=cls.start + timedelta(hours=1), feasibility_checked_at=now,
            pickup_address="Lake Road", pickup_area="Dhaka", pickup_name="Sam", pickup_phone="01700123456",
            delivery_address="Station Road", delivery_area="Savar", delivery_name="Receiver",
            delivery_phone="01800333444", goods="Bottles", weight_kg="20.25", package_count=4,
            vehicle_type="Help me choose",
        )
        cls.vehicle = cls.company.vehicles.create(vehicle_code="Private truck", registration_number="ABC-123",
                                                  vehicle_type="Covered van", opening_odometer=0)
        cls.driver = cls.company.employees.create(
            employee_code="DR", name="Private driver", role=Employee.Role.DRIVER, joining_date=now.date(),
        )
        cls.manager = cls.company.employees.create(
            employee_code="MG", name="Private manager", role=Employee.Role.MANAGER,
            manager_account=cls.account, joining_date=now.date(),
        )
        for employee in [cls.driver, cls.manager]:
            cls.vehicle.assignments.create(employee=employee, role=employee.role, started_at=now, started_by=cls.admin)

    def setUp(self):
        self.client.force_login(self.admin)
        self.issue = reverse("bookings:quote", args=[self.booking.reference])
        self.review = reverse("bookings:review", args=[self.booking.reference])
        self.detail = reverse("bookings:detail", args=[self.booking.reference])
        self.decline = reverse("bookings:decline_quote", args=[self.booking.reference, 1])
        page = self.client.get(self.issue)
        candidate = next(iter(page.context["form"].candidates))
        self.data = {
            "candidate": candidate, "capacity": "2 tonnes", "revision": 0, "currency": "INR",
            "pickup_start": self.at_hour(10), "pickup_end": self.at_hour(11),
            "delivery_start": self.at_hour(11), "delivery_end": self.at_hour(15),
            "turnaround_minutes": "30", "expires_at": self.at_hour(8),
            "amount": "3500.25", "service": "Transport and unloading", "terms": "Pay on delivery",
        }

    def at_hour(self, hour):
        return self.start.replace(hour=hour).strftime("%Y-%m-%dT%H:%M")

    def customer_browser(self):
        browser = Client()
        browser.post(reverse("customers:login"), {"email": self.customer.email, "password": "Sunny-Parcel-726"})
        return browser


class QuoteTests(QuoteTestCase):
    def test_quote_and_customer_view(self):
        result = self.client.post(self.issue, self.data, follow=True)
        self.assertRedirects(result, self.review)
        self.assertContains(result, "Private driver")
        self.assertContains(result, "Private manager")
        self.assertContains(result, "Revise quote")
        quote = BookingQuote.objects.get()
        self.assertEqual(quote.driver, self.driver)
        self.assertEqual(quote.manager, self.manager)
        self.assertEqual(quote.vehicle, self.vehicle)
        self.assertEqual(quote.pickup_start, self.start + timedelta(hours=1))
        self.assertEqual(quote.issued_by, self.admin)
        self.assertEqual(self.company.audit_events.get().target, self.booking.reference)
        self.assertContains(self.client.get(reverse("bookings:queue"), {"stage": "quoted"}), self.booking.reference)
        newer = Booking.objects.get(pk=self.booking.pk)
        newer.pk = None
        newer.reference = "FL-NEWER"
        newer.submission_id = uuid.uuid4()
        newer.status = Booking.Status.REQUESTED
        newer.save()
        browser = self.customer_browser()
        dashboard = browser.get(reverse("customers:my_bookings"))
        self.assertEqual(dashboard.context["bookings"][0], self.booking)
        self.assertContains(dashboard, "3500.25 INR")
        self.assertContains(dashboard, "Review quote")
        page = browser.get(self.detail)
        for text in ["Quoted", "3500.25 INR", "2 tonnes", "Covered van", "Pay on delivery",
                     "Transport and unloading", "9:00 AM", "10:00 AM", "8:00 AM", "Asia/Kolkata", self.decline]:
            self.assertContains(page, text)
        for private in ["Private truck", "Private driver", "Private manager", "ABC-123", "turnaround"]:
            self.assertNotContains(page, private)

    def test_revision_replaces_only_current_offer_and_stale_decline_has_no_effect(self):
        self.client.post(self.issue, self.data)
        self.client.post(self.issue, self.data)
        self.assertEqual(BookingQuote.objects.count(), 1)
        self.client.post(self.issue, {**self.data, "revision": 1, "amount": "4000"})
        self.assertEqual(BookingQuote.objects.get(revision=1).status, "superseded")
        self.assertEqual(BookingQuote.objects.get(revision=2).status, "open")
        browser = self.customer_browser()
        self.assertRedirects(browser.post(self.decline), self.detail)
        self.assertEqual(self.booking.quotes.get(status="open").revision, 2)
        decline = reverse("bookings:decline_quote", args=[self.booking.reference, 2])
        browser.post(decline)
        browser.post(decline)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "requested")
        self.assertIsNone(self.booking.feasibility_checked_at)
        self.assertEqual(self.booking.quotes.get(revision=2).status, "declined")
        self.assertEqual(self.booking.events.count(), 3)

    def test_expiry_returns_to_queue_and_cannot_be_declined(self):
        self.client.post(self.issue, self.data)
        browser = self.customer_browser()
        expiry = BookingQuote.objects.get().expires_at
        with patch("bookings.quotes.timezone") as clock:
            clock.now.return_value = expiry
            self.assertNotContains(browser.get(self.detail), self.decline)
            browser.post(self.decline)
            self.assertContains(self.client.get(reverse("bookings:queue"), {"stage": "ready"}), self.booking.reference)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "requested")
        self.assertEqual(BookingQuote.objects.get().status, "expired")
        self.assertEqual(self.booking.events.count(), 2)

    def test_invalid_quotes_are_rejected(self):
        for field, value in [
            ("amount", "0"), ("amount", "-1"), ("amount", "1.234"), ("capacity", " "),
            ("terms", ""), ("service", ""), ("turnaround_minutes", "-1"),
            ("pickup_start", "2000-01-01T12:00"), ("pickup_end", self.at_hour(10)),
            ("delivery_start", self.at_hour(10)), ("delivery_end", self.at_hour(11)),
            ("expires_at", self.at_hour(11)), ("expires_at", "2000-01-01T12:00"),
        ]:
            with self.subTest(field=field, value=value):
                result = self.client.post(self.issue, {**self.data, field: value})
                self.assertIn(field, result.context["form"].errors)
        self.assertContains(self.client.post(self.issue, {**self.data, "currency": "USD"}), "currency changed")
        self.assertFalse(BookingQuote.objects.exists())

    def test_leave_including_turnaround_and_midnight_boundary(self):
        tomorrow = self.start.date() + timedelta(days=1)
        Leave.objects.create(employee=self.driver, start_date=tomorrow, end_date=tomorrow,
                             leave_type=Attendance.Status.PAID_LEAVE, approved_by=self.admin)
        data = {**self.data, "delivery_end": f"{tomorrow}T00:00"}
        self.assertContains(self.client.post(self.issue, data), "approved leave")
        data["turnaround_minutes"] = 0
        self.assertRedirects(self.client.post(self.issue, data), self.review)

    def test_assignment_changes_and_archived_vehicle(self):
        self.vehicle.is_archived = True
        self.vehicle.save()
        self.assertContains(self.client.post(self.issue, self.data), "No eligible vehicles")
        self.vehicle.is_archived = False
        self.vehicle.save()
        self.account.is_active = False
        self.account.save()
        self.assertContains(self.client.post(self.issue, self.data), "No eligible vehicles")
        self.account.is_active = True
        self.account.save()
        Assignment.objects.filter(employee=self.driver).update(ended_at=timezone.now())
        self.vehicle.assignments.create(employee=self.driver, role="driver", started_at=timezone.now(),
                                        started_by=self.admin)
        self.assertContains(self.client.post(self.issue, self.data), "vehicle or crew changed")
        self.assertFalse(BookingQuote.objects.exists())

    def test_role_company_customer_and_feasibility_checks(self):
        other_company = Company.objects.create(name="Other")
        admin = User.objects.create_user(username="other", role=UserRole.COMPANY_ADMIN, company=other_company)
        other = Client()
        other.force_login(self.account)
        self.assertEqual(other.post(self.issue, self.data).status_code, 403)
        other.force_login(admin)
        self.assertEqual(other.post(self.issue, self.data).status_code, 404)
        self.booking.feasibility_checked_at = None
        self.booking.save()
        self.assertRedirects(self.client.post(self.issue, self.data), self.review)
        self.assertFalse(BookingQuote.objects.exists())
        self.booking.feasibility_checked_at = timezone.now()
        self.booking.save()
        self.client.post(self.issue, self.data)
        customer = CustomerAccount(full_name="Other", email="other@example.com", phone="01700123456",
                                   terms_version="demo-1")
        customer.set_password("Sunny-Parcel-726")
        customer.save()
        visitor = Client()
        visitor.post(reverse("customers:login"), {"email": customer.email, "password": "Sunny-Parcel-726"})
        self.assertEqual(visitor.get(self.detail).status_code, 404)
        self.assertEqual(visitor.post(self.decline).status_code, 404)
        self.assertEqual(BookingQuote.objects.get().status, "open")

    def test_company_can_close_quoted_request(self):
        self.client.post(self.issue, self.data)
        data = {"action": "decline", "reason": "Route unavailable.", "revision": 1}
        self.assertRedirects(self.client.post(self.review, data), self.review)
        self.assertEqual(BookingQuote.objects.get().status, "closed")
        self.assertEqual(Booking.objects.get().status, "declined")
        self.assertNotContains(self.customer_browser().get(self.detail), self.decline)

    def test_csrf_and_suspended_company_prevent_changes(self):
        staff = Client(enforce_csrf_checks=True)
        staff.force_login(self.admin)
        self.assertEqual(staff.post(self.issue, self.data).status_code, 403)
        self.client.post(self.issue, self.data)
        browser = self.customer_browser()
        protected = Client(enforce_csrf_checks=True)
        protected.cookies = browser.cookies.copy()
        self.assertEqual(protected.post(self.decline).status_code, 403)
        self.company.is_active = False
        self.company.save()
        self.assertNotContains(browser.get(self.detail), self.decline)
        self.assertEqual(browser.post(self.decline).status_code, 403)
        self.assertEqual(BookingQuote.objects.get().status, "open")

    def test_failed_revision_keeps_the_previous_quote_open(self):
        self.client.post(self.issue, self.data)
        with patch("bookings.quotes.record_admin_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(self.issue, {**self.data, "revision": 1})
        self.assertEqual(BookingQuote.objects.get().status, "open")
        self.assertEqual(self.booking.events.count(), 1)
