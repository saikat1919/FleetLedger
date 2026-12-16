import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from .models import Booking
from .test_quotes import QuoteTestCase


class DispatchTestCase(QuoteTestCase):
    def setUp(self):
        super().setUp()
        self.client.post(self.issue, self.data)
        self.browser = self.customer_browser()
        self.browser.post(reverse("bookings:accept_quote", args=[self.booking.reference, 1]))
        self.slot = self.booking.reservations.get()
        self.progress = reverse("bookings:progress", args=[self.booking.reference])
        self.cancel = reverse("bookings:admin_change", args=[self.booking.reference])
        self.staff = Client()
        self.staff.force_login(self.account)
        self.now = self.slot.starts_at + timedelta(minutes=15)

    def post(self, action, browser=None, **fields):
        self.booking.refresh_from_db()
        data = {"action": action, "slot": self.slot.pk, "revision": self.booking.review_revision, **fields}
        with patch("bookings.dispatch.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.now
            return (browser or self.client).post(self.progress, data)


class DispatchTests(DispatchTestCase):
    def test_manager_progress_and_customer_tracking(self):
        form = self.staff.get(self.progress)
        self.assertContains(form, "Lake Road")
        for value in ["3500.25", "occurred_at", "audit_reason", "public_vehicle_label"]:
            self.assertNotContains(form, value)
        self.assertRedirects(self.post("to_pickup", self.staff, occurred_at=self.at_hour(10),
                                       public_vehicle_label="Forged ID"), self.progress)
        dispatch = self.booking.events.get(kind="to_pickup")
        self.assertEqual(dispatch.actor, self.account)
        self.assertEqual(dispatch.occurred_at, self.now)
        self.post("picked_up", self.staff)
        self.post("in_transit", self.staff, note="Left the warehouse", eta=self.at_hour(16))
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "in_transit")
        self.assertIsNone(self.booking.reservations.get().released_at)
        for url in [self.detail, reverse("customers:my_bookings")]:
            page = self.browser.get(url)
            for text in ["In transit", "Left the warehouse", "4:00 PM", "Reported", "bookings/tracking.js"]:
                self.assertContains(page, text)
            for text in ["Forged ID", "Private truck", "Private driver", "Request cancellation", "ABC-123"]:
                self.assertNotContains(page, text)
        page = self.browser.get(self.detail)
        self.assertContains(page, "dispatch@example.com")
        self.assertContains(page, "Picked up")
        self.assertContains(self.staff.get(reverse("bookings:assigned")), "Left the warehouse")
        queue = self.client.get(reverse("bookings:queue"), {"stage": "active"})
        self.assertContains(queue, "Left the warehouse")

    def test_out_of_order_and_stale_posts_do_not_advance(self):
        for action in ["picked_up", "in_transit", "update"]:
            self.assertIn("action", self.post(action).context["form"].errors)
        self.post("to_pickup", slot=0)
        self.assertFalse(self.booking.events.filter(kind="to_pickup").exists())
        self.post("to_pickup")
        self.post("to_pickup", revision=2)
        self.post("picked_up", revision=2)
        self.assertEqual(self.booking.events.exclude(kind="").count(), 1)
        self.assertIn("action", self.post("in_transit").context["form"].errors)

    def test_admin_late_milestone_and_private_reason(self):
        self.assertContains(self.post("to_pickup", occurred_at=self.at_hour(10)), "Explain why")
        self.assertContains(self.post("to_pickup", occurred_at=self.at_hour(11), audit_reason="Late"),
                            "no later than now")
        self.post("to_pickup", occurred_at=self.at_hour(10), audit_reason="Internal outage",
                  public_vehicle_label="Blue 7")
        event = self.booking.events.get(kind="to_pickup")
        self.assertEqual(event.occurred_at, self.slot.starts_at)
        self.assertEqual(event.recorded_at, self.now)
        self.assertContains(self.client.get(self.review), "Internal outage")
        page = self.browser.get(self.detail)
        self.assertContains(page, "Blue 7")
        self.assertNotContains(page, "Internal outage")
        self.assertNotContains(self.staff.get(self.progress), "Internal outage")
        self.assertContains(self.post("picked_up", occurred_at=self.at_hour(9), audit_reason="Late"),
                            "last trip update")

    def test_dispatch_requires_valid_time_and_assignment(self):
        self.now = self.slot.starts_at - timedelta(seconds=1)
        self.assertContains(self.post("to_pickup"), "within the reserved period")
        self.now = self.slot.ends_at
        self.assertContains(self.post("to_pickup"), "within the reserved period")
        self.now = self.slot.starts_at
        self.vehicle.assignments.filter(role="driver").update(ended_at=self.now)
        self.assertContains(self.post("to_pickup"), "assignment changed")
        self.assertFalse(self.booking.events.filter(kind="to_pickup").exists())

    def test_block_and_pending_cancellation_prevent_dispatch(self):
        self.booking.changes.create(kind="cancel", customer=self.customer)
        self.assertContains(self.post("to_pickup"), "Resolve the cancellation")
        self.client.post(self.cancel, {"action": "decline_cancel", "reason": "Already loaded", "revision": 2})
        self.client.post(reverse("bookings:schedule"), {
            "vehicle": self.vehicle.pk, "reason": "Internal repairs",
            "starts_at": self.at_hour(14), "ends_at": self.at_hour(16),
        })
        page = self.post("to_pickup", self.staff)
        self.assertContains(page, "driver is unavailable")
        self.assertNotContains(page, "Internal repairs")
        self.assertFalse(self.booking.events.filter(kind="to_pickup").exists())

    def test_only_assigned_manager_and_same_company_admin_can_post(self):
        self.assertEqual(self.post("to_pickup", self.browser).status_code, 302)
        other = Company.objects.create(name="Other")
        outsider = User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN)
        self.client.force_login(outsider)
        self.assertEqual(self.post("to_pickup").status_code, 404)
        self.vehicle.assignments.filter(role="manager").update(ended_at=self.now)
        self.assertEqual(self.post("to_pickup", self.staff).status_code, 404)
        self.assertFalse(self.booking.events.filter(kind="to_pickup").exists())

    def test_delay_requires_reason_and_eta_choice_and_keeps_stage(self):
        self.assertContains(self.post("delay"), "short reason")
        self.assertContains(self.post("delay", note="Traffic"), "Provide an estimate")
        self.assertContains(self.post("delay", note="Traffic", eta=self.at_hour(9)), "future delivery")
        self.assertContains(self.post("delay", note="Traffic", eta=self.at_hour(13), eta_unavailable="on"),
                            "or mark it unavailable")
        self.now = self.slot.quote.pickup_end + timedelta(minutes=1)
        self.post("to_pickup")
        self.assertContains(self.browser.get(self.detail), "Delay beyond the pickup window")
        self.post("delay", note="Traffic", eta_unavailable="on")
        self.assertContains(self.browser.get(self.detail), "ETA unavailable")
        self.post("update", eta=self.at_hour(18))
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "to_pickup")
        self.assertEqual(self.booking.latest_progress.eta, self.start.replace(hour=18))
        self.assertFalse(self.booking.latest_progress.eta_unavailable)
        self.assertContains(self.browser.get(self.detail), "Traffic")

    def test_company_can_only_cancel_before_pickup(self):
        self.post("to_pickup")
        self.assertContains(self.client.get(self.review), "Cancel before pickup")
        self.client.post(self.cancel, {"action": "cancel", "revision": 3, "reason": "Vehicle breakdown"})
        self.assertContains(self.browser.get(self.detail), "Vehicle breakdown")
        self.assertIsNotNone(self.booking.reservations.get().released_at)
        self.assertEqual(self.staff.get(self.progress).status_code, 404)

    def test_after_pickup_cancellation_and_replacement_are_closed(self):
        self.post("to_pickup")
        self.post("picked_up")
        self.client.post(self.cancel, {"action": "cancel", "revision": 4, "reason": "Cancel"})
        self.assertIsNone(self.booking.reservations.get().released_at)
        self.assertRedirects(self.client.get(reverse("bookings:replace", args=[self.booking.reference])), self.review)

    def test_overrun_flags_both_jobs_and_blocks_second_dispatch(self):
        second = Booking.objects.get(pk=self.booking.pk)
        second.pk = None
        second.reference = "FL-SECOND"
        second.submission_id = uuid.uuid4()
        second.status = "requested"
        second.review_revision = 0
        second.save()
        self.client.post(reverse("bookings:quote", args=[second.reference]), {
            **self.data, "pickup_start": self.at_hour(16), "pickup_end": self.at_hour(17),
            "delivery_start": self.at_hour(18), "delivery_end": self.at_hour(19),
        })
        self.browser.post(reverse("bookings:accept_quote", args=[second.reference, 1]))
        later = second.reservations.get()
        self.post("to_pickup")
        self.post("delay", note="Traffic", eta=self.at_hour(16))
        schedule = self.client.get(reverse("bookings:schedule"))
        self.assertContains(schedule, "Possible conflict with FL-SECOND")
        self.assertContains(schedule, "Check the active trip " + self.booking.reference)
        with patch("bookings.dispatch.timezone", wraps=timezone) as clock:
            clock.now.return_value = later.starts_at
            result = self.client.post(reverse("bookings:progress", args=[second.reference]), {
                "action": "to_pickup", "slot": later.pk, "revision": 2,
            })
        self.assertContains(result, "still on another trip")
        self.assertIsNone(self.booking.reservations.get().released_at)
