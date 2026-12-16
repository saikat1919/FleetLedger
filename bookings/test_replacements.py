from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from employees.models import Attendance, Employee
from .models import BookingReservation
from .replacements import minimum_capacity
from .test_quotes import QuoteTestCase


class ReplacementTests(QuoteTestCase):
    def setUp(self):
        super().setUp()
        self.client.post(self.issue, self.data)
        self.browser = self.customer_browser()
        self.browser.post(reverse("bookings:accept_quote", args=[self.booking.reference, 1]))
        self.original = self.booking.reservations.get()
        self.replace = reverse("bookings:replace", args=[self.booking.reference])
        self.schedule = reverse("bookings:schedule")
        self.assigned = reverse("bookings:assigned")
        self.backup = self.company.vehicles.create(
            vehicle_code="Spare van", registration_number="DEF-731", vehicle_type="Covered van", opening_odometer=0,
        )
        self.other_account = User.objects.create_user(username="new-manager", company=self.company)
        self.new_driver = self.company.employees.create(
            employee_code="D2", name="Second driver", role=Employee.Role.DRIVER, joining_date=timezone.now().date(),
        )
        self.new_manager = self.company.employees.create(
            employee_code="M2", name="Second manager", role=Employee.Role.MANAGER,
            manager_account=self.other_account, joining_date=timezone.now().date(),
        )
        for employee in [self.new_driver, self.new_manager]:
            self.backup.assignments.create(employee=employee, role=employee.role, started_at=timezone.now(),
                                           started_by=self.admin)
        form = self.client.get(self.replace).context["form"]
        self.data = {
            "candidate": next(iter(form.candidates)), "usable_capacity_kg": "2100", "confirm": "on",
            "reason": "Internal maintenance", "slot": self.original.pk, "revision": 2,
        }

    def test_replacement_retains_quote_and_history_and_is_safe_to_retry(self):
        quote = self.original.quote
        response = self.client.post(self.replace, {**self.data, "amount": "5", "ends_at": self.at_hour(12)}, follow=True)
        self.assertRedirects(response, self.review)
        self.assertContains(response, "Internal maintenance")
        self.assertContains(response, "Spare van")
        self.assertContains(response, "Private truck")
        self.client.post(self.replace, self.data)
        self.original.refresh_from_db()
        current = self.booking.reservations.get(released_at=None)
        self.assertEqual(self.booking.reservations.count(), 2)
        self.assertEqual(current.assigned_at, self.original.released_at)
        self.assertEqual(current.assigned_by, self.admin)
        self.assertEqual(current.vehicle, self.backup)
        self.assertEqual(current.manager, self.new_manager)
        self.assertEqual(current.driver, self.new_driver)
        self.assertEqual(current.usable_capacity_kg, 2100)
        self.assertEqual(current.starts_at, self.original.starts_at)
        self.assertEqual(current.ends_at, self.original.ends_at)
        self.assertEqual(current.quote, quote)
        self.assertEqual(current.accepted_at, self.original.accepted_at)
        self.assertEqual(current.accepted_by, self.customer)
        self.assertEqual(self.company.audit_events.filter(action="Booking assignment replaced").count(), 1)
        self.assertNotContains(self.client.get(self.schedule), "Needs attention")
        receipt = self.browser.get(self.detail)
        self.assertContains(receipt, "3500.25 INR")
        for private in ["Spare van", "Private truck", "Second driver", "Internal maintenance", "Second manager"]:
            self.assertNotContains(receipt, private)

    def test_admin_history_matches_original_archived_and_replacement_vehicles(self):
        self.client.post(self.replace, self.data)
        decision = reverse("bookings:admin_change", args=[self.booking.reference])
        self.client.post(decision, {"revision": 3, "action": "cancel", "reason": "Route closed"})
        self.vehicle.is_archived = True
        self.vehicle.save()
        queue = reverse("bookings:queue")
        for vehicle in [self.vehicle, self.backup]:
            result = self.client.get(queue, {"stage": "history", "vehicle": vehicle.pk, "status": "cancelled"})
            self.assertEqual(list(result.context["bookings"]), [self.booking])
            self.assertContains(result, "Private truck (archived)")
        other = Company.objects.create(name="Other company")
        foreign = other.vehicles.create(vehicle_code="Hidden van", registration_number="GHI-222",
                                        vehicle_type="Van", opening_odometer=0)
        result = self.client.get(queue, {"stage": "history", "vehicle": foreign.pk})
        self.assertNotContains(result, "Hidden van")
        self.assertEqual(list(result.context["bookings"]), [])

    def test_vehicle_change_after_dispatch_removes_the_old_public_id(self):
        progress = reverse("bookings:progress", args=[self.booking.reference])
        with patch("bookings.dispatch.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.original.starts_at
            self.client.post(progress, {"action": "to_pickup", "revision": 2, "slot": self.original.pk,
                                        "public_vehicle_label": "Van 12"})
        self.assertContains(self.browser.get(self.detail), "Van 12")
        self.client.post(self.replace, {**self.data, "revision": 3})
        page = self.browser.get(self.detail)
        self.assertContains(page, "The vehicle has changed")
        self.assertNotContains(page, "Van 12")
        self.assertNotContains(page, "Spare van")
        self.assertNotContains(page, "Internal maintenance")

    def test_driver_only_change_resolves_assignment_warning(self):
        self.backup.assignments.filter(role="driver").update(ended_at=timezone.now())
        self.vehicle.assignments.filter(role="driver").update(ended_at=timezone.now())
        self.vehicle.assignments.create(employee=self.new_driver, role="driver", started_at=timezone.now(),
                                        started_by=self.admin)
        self.assertContains(self.client.get(self.schedule), "Needs attention")
        self.client.post(self.replace, self.data)
        self.assertIsNone(BookingReservation.objects.get().released_at)
        form = self.client.get(self.replace).context["form"]
        self.client.post(self.replace, {**self.data, "candidate": next(iter(form.candidates))})
        slot = self.booking.reservations.get(released_at=None)
        self.assertEqual(slot.vehicle, self.vehicle)
        self.assertEqual(slot.driver, self.new_driver)
        self.assertEqual(slot.manager, self.manager)
        self.assertNotContains(self.client.get(self.schedule), "Needs attention")

    def test_manager_access_moves_with_current_assignment_and_vehicle(self):
        old = Client()
        old.force_login(self.account)
        new = Client()
        new.force_login(self.other_account)
        self.assertContains(old.get(reverse("staff_home")), self.assigned)
        self.assertContains(old.get(self.assigned), self.booking.reference)
        self.assertNotContains(new.get(self.assigned), self.booking.reference)
        self.client.post(self.replace, self.data)
        self.assertNotContains(old.get(self.assigned), self.booking.pickup_phone)
        page = new.get(self.assigned)
        self.assertIn("no-store", page["Cache-Control"])
        self.assertContains(page, self.booking.delivery_phone)
        for private in ["3500.25", self.customer.email, "Internal maintenance", "Private truck"]:
            self.assertNotContains(page, private)
        self.backup.assignments.filter(role="manager").update(ended_at=timezone.now())
        self.backup.assignments.create(employee=self.manager, role="manager", started_at=timezone.now(),
                                       started_by=self.admin)
        self.assertNotContains(new.get(self.assigned), self.booking.reference)
        self.assertContains(old.get(self.assigned), self.booking.reference)

    def test_incompatible_capacity_type_or_missing_confirmation(self):
        for invalid in [{"usable_capacity_kg": "1999"}, {"confirm": ""}, {"reason": "  "}]:
            result = self.client.post(self.replace, {**self.data, **invalid})
            self.assertTrue(result.context["form"].errors)
        self.backup.vehicle_type = "Pickup"
        self.backup.save()
        self.assertContains(self.client.post(self.replace, self.data), "No alternative assignments")
        self.assertIsNone(BookingReservation.objects.get().released_at)
        self.original.quote.capacity = "1,500 kg"
        self.assertEqual(minimum_capacity(self.original), 1500)
        self.original.quote.capacity = "Four pallets"
        self.assertEqual(minimum_capacity(self.original), Decimal("20.25"))

    def test_late_block_leave_and_archive_prevent_replacement(self):
        self.company.availability_blocks.create(
            vehicle=self.backup, reason="Repair", starts_at=self.original.ends_at - timedelta(minutes=10),
            ends_at=self.original.ends_at, created_by=self.admin,
        )
        self.assertContains(self.client.post(self.replace, self.data), "Vehicle blocked")
        self.company.availability_blocks.update(cancelled_at=timezone.now())
        self.new_driver.leaves.create(start_date=self.start.date(), end_date=self.start.date(),
                                      leave_type=Attendance.Status.PAID_LEAVE, approved_by=self.admin)
        self.assertContains(self.client.post(self.replace, self.data), "approved leave")
        self.backup.is_archived = True
        self.backup.save()
        self.assertNotContains(self.client.get(self.replace), "Spare van")
        self.assertIsNone(BookingReservation.objects.get().released_at)

    def test_roles_csrf_and_current_reservation_required(self):
        other = Company.objects.create(name="Other")
        other_admin = User.objects.create_user(username="other", role=UserRole.COMPANY_ADMIN, company=other)
        visitor = Client()
        visitor.force_login(other_admin)
        self.assertEqual(visitor.post(self.replace, self.data).status_code, 404)
        visitor.force_login(self.account)
        self.assertEqual(visitor.post(self.replace, self.data).status_code, 403)
        self.assertEqual(self.browser.post(self.replace, self.data).status_code, 302)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.admin)
        self.assertEqual(protected.post(self.replace, self.data).status_code, 403)
        self.client.post(self.replace, {**self.data, "slot": 0})
        self.client.post(self.replace, {**self.data, "revision": 0})
        self.assertIsNone(BookingReservation.objects.get().released_at)
        self.booking.quotes.update(pickup_end=timezone.now())
        self.assertRedirects(self.client.post(self.replace, self.data), self.review)
        self.assertIsNone(BookingReservation.objects.get().released_at)

    def test_failure_rolls_back_original_release(self):
        with patch("bookings.replacements.record_admin_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(self.replace, self.data)
        self.assertIsNone(BookingReservation.objects.get().released_at)

    def test_cancellation_after_replacement_releases_only_the_current_slot(self):
        self.client.post(self.replace, self.data)
        self.original.refresh_from_db()
        replaced_at = self.original.released_at
        decision = reverse("bookings:admin_change", args=[self.booking.reference])
        self.client.post(decision, {"revision": 3, "action": "cancel", "reason": "Route closed"})
        self.original.refresh_from_db()
        self.assertEqual(self.original.released_at, replaced_at)
        self.assertIn("Internal maintenance", self.original.release_reason)
        self.assertFalse(self.booking.reservations.filter(released_at=None).exists())
        self.assertEqual(self.booking.reservations.get(vehicle=self.backup).release_reason, "Cancelled")
        self.assertNotContains(self.client.get(self.review), "Replace vehicle or driver")
        self.assertContains(self.client.get(self.review), "Assignment history")
