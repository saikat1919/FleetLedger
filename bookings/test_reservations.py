import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from customers.models import CustomerAccount
from employees.models import Attendance, Employee, Leave
from vehicles.models import Assignment
from .models import AvailabilityBlock, Booking, BookingQuote, BookingReservation
from .test_quotes import QuoteTestCase


class ReservationTests(QuoteTestCase):
    def setUp(self):
        super().setUp()
        self.accept = reverse("bookings:accept_quote", args=[self.booking.reference, 1])
        self.schedule = reverse("bookings:schedule")
        self.block = {"vehicle": self.vehicle.pk, "reason": "Internal repairs",
                      "starts_at": self.at_hour(14), "ends_at": self.at_hour(16)}
        self.client.post(self.issue, self.data)
        self.browser = self.customer_browser()

    def another_request(self):
        booking = Booking.objects.get(pk=self.booking.pk)
        booking.pk = None
        booking.reference = "FL-SECOND"
        booking.submission_id = uuid.uuid4()
        booking.status = Booking.Status.REQUESTED
        booking.review_revision = 0
        booking.save()
        return reverse("bookings:quote", args=[booking.reference])

    def test_accept_records_exact_quote_once_and_preserves_privacy(self):
        page = self.browser.get(self.detail)
        for value in [self.accept, "Accept and book", "3500.25 INR", "Pay on delivery", "Estimated delivery"]:
            self.assertContains(page, value)
        result = self.browser.post(self.accept, {"amount": "1", "turnaround_minutes": "0"}, follow=True)
        self.assertRedirects(result, self.detail)
        self.assertContains(result, "Confirmed pickup")
        for private in ["Private truck", "Private driver", "Private manager", "Accept and book", self.decline]:
            self.assertNotContains(result, private)
        slot = BookingReservation.objects.get()
        self.assertEqual(slot.booking, self.booking)
        self.assertEqual(slot.accepted_by, self.customer)
        self.assertEqual(slot.quote.status, "accepted")
        self.assertEqual(slot.quote.revision, 1)
        self.assertEqual(str(slot.quote.amount), "3500.25")
        self.assertEqual(slot.quote.service, self.data["service"])
        self.assertEqual(slot.quote.closed_at, slot.accepted_at)
        self.assertEqual(slot.vehicle, self.vehicle)
        self.assertEqual(slot.driver, self.driver)
        self.assertEqual(slot.starts_at, self.start + timedelta(hours=1))
        self.assertEqual(slot.ends_at, self.start + timedelta(hours=6, minutes=30))
        self.assertRedirects(self.browser.post(self.accept), self.detail)
        self.browser.post(self.decline)
        self.client.post(self.issue, {**self.data, "revision": 2})
        self.assertEqual(BookingReservation.objects.get(), slot)
        self.assertEqual(BookingQuote.objects.count(), 1)
        self.assertEqual(self.booking.events.count(), 2)
        self.assertEqual(Booking.objects.get().status, "confirmed")
        self.assertContains(self.browser.get(reverse("customers:my_bookings")), "Confirmed pickup")
        self.assertContains(self.client.get(self.review), "Reservation confirmed")
        queue = self.client.get(reverse("bookings:queue"), {"stage": "confirmed"})
        self.assertContains(queue, self.booking.reference)
        self.assertContains(self.client.get(self.schedule), "Private driver")

    def test_stale_revision_and_expired_quote_do_not_book(self):
        self.client.post(self.issue, {**self.data, "revision": 1, "amount": "3800"})
        self.assertContains(self.browser.post(self.accept, follow=True), "Review the new offer")
        self.assertEqual(Booking.objects.get().status, "quoted")
        latest = reverse("bookings:accept_quote", args=[self.booking.reference, 2])
        BookingQuote.objects.filter(revision=2).update(expires_at=timezone.now())
        self.assertRedirects(self.browser.post(latest), self.detail)
        self.assertEqual(Booking.objects.get().status, "requested")
        self.assertEqual(BookingQuote.objects.get(revision=2).status, "expired")
        self.assertFalse(BookingReservation.objects.exists())

    def test_overlapping_quotes_only_one_can_be_confirmed(self):
        second = self.another_request()
        self.client.post(second, self.data)
        self.assertEqual(BookingQuote.objects.filter(status="open").count(), 2)
        self.browser.post(self.accept)
        url = reverse("bookings:accept_quote", args=["FL-SECOND", 1])
        result = self.browser.post(url, follow=True)
        self.assertContains(result, "Availability changed")
        self.assertNotContains(result, self.booking.reference)
        self.assertEqual(BookingReservation.objects.get().booking, self.booking)
        losing = Booking.objects.get(reference="FL-SECOND")
        self.assertEqual(losing.status, "requested")
        self.assertIsNone(losing.feasibility_checked_at)
        self.assertEqual(losing.quotes.get().status, "unavailable")
        self.assertContains(self.client.get(reverse("bookings:queue"), {"stage": "new"}), losing.reference)

    def test_turnaround_conflict_and_exact_boundary(self):
        self.browser.post(self.accept)
        second = self.another_request()
        data = {**self.data, "pickup_start": self.at_hour(15), "pickup_end": self.at_hour(16),
                "delivery_start": self.at_hour(17), "delivery_end": self.at_hour(18)}
        self.assertContains(self.client.post(second, data), "already reserved")
        data["pickup_start"] = self.at_hour(15).replace("15:00", "15:30")
        self.assertEqual(self.client.post(second, data).status_code, 302)
        self.browser.post(reverse("bookings:accept_quote", args=["FL-SECOND", 1]))
        self.assertEqual(BookingReservation.objects.count(), 2)

    def test_moved_driver_still_reserved_and_new_driver_cannot_take_reserved_vehicle(self):
        self.browser.post(self.accept)
        second = self.another_request()
        other = self.company.vehicles.create(vehicle_code="Van", registration_number="DEF-456",
                                             vehicle_type="Van", opening_odometer=0)
        replacement = self.company.employees.create(employee_code="DR2", name="Replacement", role="driver",
                                                    joining_date=timezone.now().date())
        Assignment.objects.filter(employee=self.driver).update(ended_at=timezone.now())
        for vehicle, employee in [(other, self.driver), (other, self.manager), (self.vehicle, replacement)]:
            vehicle.assignments.create(employee=employee, role=employee.role, started_at=timezone.now(),
                                       started_by=self.admin)
        candidates = self.client.get(second).context["form"].candidates
        self.assertEqual(len(candidates), 2)
        for key, (vehicle, driver, manager) in candidates.items():
            response = self.client.post(second, {**self.data, "candidate": key})
            resource = "Driver" if vehicle == other else "Vehicle"
            self.assertContains(response, resource + " already reserved")
        self.assertContains(self.client.get(self.schedule), "Needs attention")

    def test_leave_returns_for_review(self):
        Leave.objects.create(employee=self.driver, leave_type=Attendance.Status.PAID_LEAVE,
                             start_date=self.start.date(), end_date=self.start.date(), approved_by=self.admin)
        self.browser.post(self.accept)
        self.assertEqual(BookingQuote.objects.get().status, "unavailable")
        self.assertFalse(BookingReservation.objects.exists())

    def test_inactive_manager_prevents_confirmation(self):
        self.account.is_active = False
        self.account.save()
        self.browser.post(self.accept)
        self.assertEqual(Booking.objects.get().status, "requested")
        self.assertFalse(BookingReservation.objects.exists())

    def test_block_before_acceptance_is_private_and_prevents_booking(self):
        self.assertRedirects(self.client.post(self.schedule, self.block), self.schedule)
        self.assertContains(self.client.post(self.issue, {**self.data, "revision": 1}), "Internal repairs")
        page = self.browser.post(self.accept, follow=True)
        self.assertNotContains(page, "Internal repairs")
        self.assertContains(page, "Availability changed")
        self.assertFalse(BookingReservation.objects.exists())

    def test_block_after_confirmation_flags_without_releasing(self):
        self.browser.post(self.accept)
        data = {**self.block, "vehicle": "", "driver": self.driver.pk}
        result = self.client.post(self.schedule, data, follow=True)
        self.assertContains(result, "Needs attention")
        self.assertContains(result, "Driver blocked")
        self.assertIsNone(BookingReservation.objects.get().released_at)
        self.assertEqual(Booking.objects.get().status, "confirmed")
        url = reverse("bookings:cancel_block", args=[AvailabilityBlock.objects.get().pk])
        self.assertNotContains(self.client.post(url, follow=True), "Needs attention")

    def test_company_and_customer_scope_and_csrf(self):
        self.assertEqual(self.browser.get(self.accept).status_code, 405)
        self.assertEqual(self.browser.get(self.schedule).status_code, 302)
        protected = Client(enforce_csrf_checks=True)
        protected.cookies = self.browser.cookies.copy()
        self.assertEqual(protected.post(self.accept).status_code, 403)
        self.assertEqual(self.client.post(self.accept).status_code, 302)
        other = Company.objects.create(name="Other")
        admin = User.objects.create_user(username="other", role=UserRole.COMPANY_ADMIN, company=other)
        other_staff = Client()
        other_staff.force_login(admin)
        other_staff.post(self.schedule, self.block)
        self.assertFalse(AvailabilityBlock.objects.exists())
        self.client.post(self.schedule, self.block)
        url = reverse("bookings:cancel_block", args=[AvailabilityBlock.objects.get().pk])
        self.assertEqual(other_staff.post(url).status_code, 404)
        self.company.is_active = False
        self.company.save()
        self.assertEqual(self.browser.post(self.accept).status_code, 403)
        self.assertFalse(BookingReservation.objects.exists())

    def test_only_the_active_booking_owner_can_accept(self):
        other = CustomerAccount(full_name="Another customer", email="other@example.com",
                                phone="01700123456", terms_version="demo-1")
        other.set_password("Another-Customer-726")
        other.save()
        visitor = Client()
        visitor.post(reverse("customers:login"), {"email": other.email, "password": "Another-Customer-726"})
        self.assertEqual(visitor.post(self.accept, {"customer": self.customer.pk}).status_code, 404)
        self.customer.state = CustomerAccount.State.DISABLED
        self.customer.save()
        self.assertEqual(self.browser.post(self.accept).status_code, 302)
        self.assertFalse(BookingReservation.objects.exists())
        self.assertEqual(BookingQuote.objects.get().status, "open")

    def test_invalid_blocks_do_not_change_the_schedule(self):
        for change in [{"vehicle": ""}, {"driver": self.driver.pk}, {"ends_at": self.at_hour(13)}, {"reason": " "}]:
            page = self.client.post(self.schedule, {**self.block, **change})
            self.assertTrue(page.context["form"].errors)
        self.assertFalse(AvailabilityBlock.objects.exists())

    def test_partial_failure_rolls_back_confirmation(self):
        with patch("bookings.quotes.BookingEvent.objects.create", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.browser.post(self.accept)
        self.assertFalse(BookingReservation.objects.exists())
        self.assertEqual(Booking.objects.get().status, "quoted")
        self.assertEqual(BookingQuote.objects.get().status, "open")
