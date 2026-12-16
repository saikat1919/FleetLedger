import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import Client
from django.urls import reverse

from accounts.models import Company, User, UserRole
from employees.models import PayrollRun
from operations.models import ClosedMonth, DailyIncome, IncomeChange
from operations.reports import vehicle_csv
from .models import Booking, BookingRevenue
from .test_dispatch import DispatchTestCase


class RevenueTests(DispatchTestCase):
    def setUp(self):
        super().setUp()
        self.day = date(2026, 2, 2)
        self.month = self.day.replace(day=1)
        self.zone = ZoneInfo(self.company.time_zone)
        self.now = datetime(2026, 2, 1, 23, 30, tzinfo=self.zone)
        self.company.employees.update(joining_date=self.month)
        self.vehicle.assignments.update(started_at=self.now - timedelta(hours=1))
        for employee in [self.driver, self.manager]:
            employee.pay_plans.create(pay_type="commission", commission_percent=10, effective_from=self.month,
                                      currency="INR", created_by=self.admin)
        self.queue = reverse("bookings:revenue", query={"month": "2026-02"})
        self.url = reverse("bookings:reconcile", args=[self.booking.reference])
        self.save = reverse("operations:save_income", args=[self.vehicle.pk])
        self.payroll = reverse("employees:payroll", query={"month": "2026-02"})
        self.finalize = reverse("employees:finalize_payroll")

    def deliver(self, amount="8000.00"):
        # Move the test reservation to a completed month and deliver just after local midnight.
        self.slot.quote.amount = Decimal(amount)
        self.slot.quote.save(update_fields=["amount"])
        self.slot.starts_at = self.now
        self.slot.assigned_at = self.now
        self.slot.ends_at = self.now + timedelta(hours=3)
        self.slot.save()
        self.post("to_pickup")
        self.post("picked_up")
        self.post("in_transit")
        self.post("deliver", receiver_name="Sam", handed_over_at="2026-02-02T00:15")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "delivered")

    def income(self, amount, currency="INR"):
        return DailyIncome.objects.create(vehicle=self.vehicle, date=self.day, amount=amount, currency=currency,
                                          created_by=self.admin)

    def submit(self, action, **data):
        version = self.client.get(self.url).context["version"]
        return self.client.post(self.url, {"action": action, "confirm": "yes", "version": version, **data},
                                follow=True)

    def assert_reports(self):
        self.assertEqual(DailyIncome.objects.get().amount, 12000)
        summary = self.client.get(reverse("company_report"), {"month": "2026-02"}).context
        self.assertEqual(summary["totals"]["INR"]["income"], 12000)
        self.assertEqual(summary["results"][0]["totals"]["INR"]["income"], 12000)
        csv = vehicle_csv(summary["results"], self.month, self.day)
        self.assertContains(csv, "Recorded,12000.00", count=1)
        lines = self.client.get(self.payroll).context["lines"]
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertEqual(line["commission"], 1200)

    def test_add_once_on_local_delivery_day_and_keep_mock_payments_separate(self):
        self.income(4000)
        self.deliver()
        item = self.booking.revenue
        self.assertEqual(item.recognition_date, self.day)
        self.assertEqual(item.vehicle, self.vehicle)
        self.assertContains(self.client.get(self.queue), "Pending review")
        page = self.client.get(self.url)
        self.assertContains(page, "12000.00 INR")
        data = {"action": "add", "confirm": "yes", "version": page.context["version"], "amount": "9"}
        self.client.post(self.url, data)
        self.client.post(self.url, data)
        self.assertEqual(IncomeChange.objects.count(), 1)
        self.assertContains(self.client.get(self.queue), "Added to daily income")
        item.refresh_from_db()
        self.assertEqual(item.linked_by, self.admin)
        self.assertEqual(item.income.linked_amount, 8000)
        self.assert_reports()
        self.browser.post(reverse("bookings:checkout", args=[self.booking.reference]),
                          {"action": "confirm", "method": "card", "revision": self.booking.review_revision})
        self.assertContains(self.client.get(self.queue), "Paid (demo)")
        self.assert_reports()
        self.assertNotContains(self.browser.get(self.detail), "Reconciled")

    def test_profit_explanation_only_counts_reconciled_income_once(self):
        self.income(4000)
        self.deliver()
        DailyIncome.objects.create(vehicle=self.vehicle, date=self.month, amount=1000,
                                   currency="INR", created_by=self.admin)
        data = {"vehicle": self.vehicle.pk, "action": "compare", "period": "custom",
                "earlier_start": self.month, "earlier_end": self.month,
                "later_start": self.day, "later_end": self.day}
        url = reverse("explain_change")
        page = self.client.post(url, data)
        self.assertContains(page, "awaiting reconciliation")
        self.assertEqual(page.context["report"]["comparisons"]["INR"]["difference"], 3000)
        self.submit("add")
        page = self.client.post(url, data)
        self.assertNotContains(page, "awaiting reconciliation")
        self.assertEqual(page.context["report"]["comparisons"]["INR"]["difference"], 11000)
        self.browser.post(reverse("bookings:checkout", args=[self.booking.reference]),
                          {"action": "confirm", "method": "card", "revision": self.booking.review_revision})
        self.assertEqual(self.client.post(url, data).context["report"], page.context["report"])

    def test_included_charge_leaves_daily_total_and_reversal_preserves_it(self):
        entry = self.income(12000)
        self.deliver()
        self.assertContains(self.submit("link"), "Already included in daily income")
        self.assert_reports()
        self.assertContains(self.submit("reverse", reason="Wrong mode"), "Wrong mode")
        entry.refresh_from_db()
        self.assertEqual(entry.amount, 12000)
        self.assertEqual(entry.linked_amount, 0)
        self.assertContains(self.client.get(self.url), "Link without adding")

    def test_no_income_replacement_and_new_entries_are_reversible(self):
        entry = self.income(None)
        self.deliver("3500.25")
        self.assertContains(self.submit("add"), "Enter a reason")
        self.submit("add", reason="Overnight service")
        entry.refresh_from_db()
        self.assertEqual(entry.amount, Decimal("3500.25"))
        self.assertIn("Overnight service", IncomeChange.objects.get().reason)
        self.submit("reverse", reason="Review again")
        entry.refresh_from_db()
        self.assertIsNone(entry.amount)
        entry.delete()
        self.submit("add")
        self.assertEqual(DailyIncome.objects.get().amount, Decimal("3500.25"))
        self.submit("reverse", reason="Incorrect inclusion")
        self.assertFalse(DailyIncome.objects.exists())
        self.assertFalse(BookingRevenue.objects.get().income_id)

    def test_stale_daily_edits_and_insufficient_totals_are_rejected(self):
        entry = self.income(4000)
        self.deliver()
        stale = self.client.get(self.url).context["version"]
        self.assertContains(self.submit("link"), "must cover all linked charges")
        data = {"date": self.day, "action": "correct", "status": "income", "amount": "9000",
                "version": f"{entry.pk}-1", "reason": "Full daily total"}
        self.client.post(self.save, data)
        self.assertContains(self.submit("add", version=stale), "day or booking changed")
        self.submit("link")
        entry.refresh_from_db()
        data["version"] = f"{entry.pk}-{entry.revision}"
        for change in [{"amount": "7999.99"}, {"amount": "", "status": "none"}, {"action": "remove"}]:
            self.client.post(self.save, {**data, **change})
            entry.refresh_from_db()
            self.assertEqual(entry.amount, 9000)
        self.client.post(self.save, {**data, "amount": "10000"})
        entry.refresh_from_db()
        self.assertEqual(entry.amount, 10000)
        self.assertEqual(entry.linked_amount, 8000)

    def test_second_booking_cannot_claim_the_same_portion_of_income(self):
        self.income(10000)
        self.deliver()
        self.submit("link")
        other = Booking.objects.get(pk=self.booking.pk)
        other.pk = None
        other.reference = "FL-OTHER"
        other.submission_id = uuid.uuid4()
        other.save()
        quote = self.slot.quote
        quote.pk = None
        quote.booking = other
        quote.save()
        slot = self.booking.reservations.get()
        slot.pk = None
        slot.booking = other
        slot.quote = quote
        slot.save()
        other.delivery = self.booking.delivery
        other.delivery.pk = None
        other.delivery.reservation = slot
        other.delivery.save()
        BookingRevenue.objects.create(booking=other, vehicle=self.vehicle, recognition_date=self.day,
                                      amount=8000, currency="INR")
        self.url = reverse("bookings:reconcile", args=[other.reference])
        self.assertContains(self.submit("link"), "must cover all linked charges")
        self.submit("add")
        self.assertEqual(DailyIncome.objects.get().amount, 18000)
        self.assertEqual(DailyIncome.objects.get().linked_amount, 16000)

    def test_archived_vehicle_and_mismatched_currency_leave_income_unchanged(self):
        self.income(4000, currency="USD")
        self.deliver()
        self.assertIn("currency differs", self.booking.revenue.exception)
        self.assertContains(self.submit("add"), "currency differs")
        self.vehicle.is_archived = True
        self.vehicle.save()
        self.assertContains(self.submit("add"), "unavailable or archived")
        self.assertEqual(DailyIncome.objects.get().amount, 4000)
        self.assertFalse(IncomeChange.objects.exists())

    def test_month_close_blocks_an_old_reversal_and_later_payment_preserves_payroll(self):
        self.deliver()
        self.submit("add")
        reversal = {"action": "reverse", "reason": "Check original total", "confirm": "yes",
                    "version": self.client.get(self.url).context["version"]}
        version = self.client.get(self.payroll).context["version"]
        self.client.post(self.finalize, {"month": "2026-02", "version": version, "confirm": "yes"})
        run = PayrollRun.objects.get()
        self.assertFalse(run.unresolved_bookings)
        result = self.client.post(self.url, reversal, follow=True)
        self.assertContains(result, "month is finalized")
        self.browser.post(reverse("bookings:checkout", args=[self.booking.reference]),
                          {"action": "confirm", "method": "card", "revision": self.booking.review_revision})
        self.assertTrue(self.booking.active_payment)
        self.assertEqual(DailyIncome.objects.get().amount, 8000)
        self.assertEqual(BookingRevenue.objects.get().recognition_date, self.day)
        self.assertEqual(list(run.lines.values_list("commission", flat=True)), [800, 800])

    def test_post_after_payroll_preview_invalidates_the_old_confirmation(self):
        self.deliver()
        version = self.client.get(self.payroll).context["version"]
        self.submit("add")
        result = self.client.post(self.finalize, {
            "month": "2026-02", "version": version, "confirm": "yes",
            "review_bookings": "yes", "booking_reason": "Review delayed",
        }, follow=True)
        self.assertContains(result, "Payroll changed")
        self.assertFalse(ClosedMonth.objects.exists())

    def test_delivery_correction_requires_review_and_reversal_before_changing_days(self):
        self.deliver()
        self.submit("add")
        event = self.booking.events.get(kind="delivered")
        url = reverse("bookings:correct_event", args=[self.booking.reference, event.pk])
        data = {"reason": "Checked log", "revision": self.booking.review_revision, "note": "Handed over at gate",
                "occurred_at": "2026-02-01T23:45"}
        self.assertContains(self.client.post(url, data), "Review the change")
        data["confirm_date"] = "on"
        self.assertContains(self.client.post(url, data), "reverse the existing")
        self.assertEqual(DailyIncome.objects.get().amount, 8000)
        self.submit("reverse", reason="Incorrect delivery day")
        self.assertRedirects(self.client.post(url, data), self.review)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.revenue.recognition_date, self.month)
        self.assertIsNone(self.booking.revenue.income_id)
        self.assertFalse(DailyIncome.objects.exists())
        self.assertEqual(self.booking.delivery.remarks, data["note"])
        self.assertEqual(self.booking.delivery.handed_over_at, event.corrections.get().occurred_at)
        event.refresh_from_db()
        self.assertEqual(event.occurred_at.astimezone(self.zone).date(), self.day)
        self.assertContains(self.browser.get(self.detail), "11:45:00 PM")
        self.assertNotContains(self.browser.get(self.detail), "Checked log")
        self.submit("add")
        self.assertEqual(DailyIncome.objects.get().date, self.month)

    def test_same_day_correction_leaves_link_and_original_remarks_intact(self):
        self.deliver()
        self.submit("add")
        event = self.booking.events.get(kind="delivered")
        url = reverse("bookings:correct_event", args=[self.booking.reference, event.pk])
        data = {"reason": "Receipt check", "revision": self.booking.review_revision, "note": "Dock 2"}
        self.assertRedirects(self.client.post(url, data), self.review)
        self.client.post(url, {"revision": self.booking.review_revision + 1, "reason": "Driver log",
                               "occurred_at": "2026-02-02T00:25"})
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.delivery.remarks, "Dock 2")
        self.assertEqual(self.booking.delivery.handed_over_at.astimezone(self.zone).minute, 25)
        self.assertEqual(self.booking.revenue.income, DailyIncome.objects.get())
        self.assertEqual(IncomeChange.objects.count(), 1)
        self.assertEqual(event.corrections.count(), 2)
        self.assertEqual(event.corrections.order_by("pk").first().customer_note, "Dock 2")

    def test_delivery_correction_protects_both_months_and_strict_handover_order(self):
        self.deliver()
        event = self.booking.events.get(kind="delivered")
        url = reverse("bookings:correct_event", args=[self.booking.reference, event.pk])
        data = {"reason": "Log review", "revision": self.booking.review_revision, "confirm_date": "on"}
        response = self.client.post(url, {**data, "occurred_at": "2026-02-01T23:30"})
        self.assertContains(response, "Handover must follow")
        for month in [date(2026, 3, 1), self.month]:
            ClosedMonth.objects.create(company=self.company, month_start=month)
            response = self.client.post(url, {**data, "occurred_at": "2026-03-01T09:00"})
            self.assertContains(response, "month is finalized")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.revenue.recognition_date, self.day)
        self.assertIn("2026-02-02", self.booking.revenue.exception)
        self.assertFalse(event.corrections.exists())
        self.assertEqual(self.booking.delivery.handed_over_at, event.occurred_at)

    def test_late_delivery_in_a_locked_month_is_an_exception(self):
        ClosedMonth.objects.create(company=self.company, month_start=self.month)
        self.deliver()
        self.assertIn("finalized", self.booking.revenue.exception)
        self.assertContains(self.client.get(self.queue + "&state=Exception"), self.booking.reference)
        self.assertContains(self.submit("add"), "month is finalized")
        self.assertFalse(DailyIncome.objects.exists())

    def test_payroll_requires_current_review_and_retains_the_reason(self):
        old = self.client.get(self.payroll).context["version"]
        self.deliver()
        page = self.client.get(self.payroll)
        self.assertContains(page, self.booking.reference)
        data = {"month": "2026-02", "version": page.context["version"], "confirm": "yes"}
        self.assertNotEqual(old, data["version"])
        self.client.post(self.finalize, data)
        self.assertFalse(PayrollRun.objects.exists())
        data.update(review_bookings="yes", booking_reason="Original invoice under review")
        self.client.post(self.finalize, {**data, "version": old})
        self.assertFalse(PayrollRun.objects.exists())
        self.client.post(self.finalize, data)
        run = PayrollRun.objects.get()
        self.assertEqual(run.unresolved_bookings[0]["reference"], self.booking.reference)
        self.assertContains(self.client.get(self.payroll), "Original invoice under review")
        self.submit("add")
        self.assertFalse(DailyIncome.objects.exists())

    def test_company_isolation_and_atomic_rollback(self):
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.deliver()
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.admin)
        self.assertEqual(protected.post(self.url, {"action": "add"}).status_code, 403)
        self.assertEqual(self.staff.get(self.queue).status_code, 403)
        self.assertEqual(self.staff.post(self.url).status_code, 403)
        other = Company.objects.create(name="Other")
        user = User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN)
        outsider = Client()
        outsider.force_login(user)
        self.assertEqual(outsider.get(self.url).status_code, 404)
        self.assertNotContains(outsider.get(self.queue), self.booking.reference)
        with patch("bookings.revenue.record_admin_change", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.submit("add")
        self.assertFalse(DailyIncome.objects.exists())
        self.assertFalse(IncomeChange.objects.exists())
        self.assertIsNone(BookingRevenue.objects.get().income_id)
