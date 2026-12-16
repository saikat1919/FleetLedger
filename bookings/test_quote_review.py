from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from employees.models import company_today
from .models import Booking, BookingQuote, BookingReservation, DeliveryConfirmation
from .test_quotes import QuoteTestCase


@override_settings(GROQ_API_KEY="test-only")
class QuoteReviewTests(QuoteTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.url = reverse("bookings:compare_quotes", args=[self.booking.reference])
        self.today = company_today(self.company)
        self.first = self.today - timedelta(days=179)
        self.filters = {
            "action": "compare", "vehicle_type": "Covered van", "min_weight": "15.19", "max_weight": "25.31",
            "start_date": self.first, "end_date": self.today, "version": self.client.get(self.url).context["version"],
        }

    def delivered(self, price, weight="20", packages=4, at=None, kind="Covered van", currency="INR",
                  status="delivered", quote_status="accepted", pickup="Dhaka", delivery="Savar", company=None):
        at = at or timezone.now() - timedelta(days=1)
        job = Booking.objects.get(pk=self.booking.pk)
        job.pk = None
        job.reference = "FL-" + uuid4().hex[:12]
        job.submission_id = uuid4()
        job.company = company or self.company
        job.status = status
        job.pickup_area, job.delivery_area = pickup, delivery
        job.weight_kg, job.package_count = weight, packages
        job.save()
        quote = BookingQuote.objects.create(
            booking=job, revision=1, status=quote_status, vehicle_type=kind, currency=currency,
            vehicle=self.vehicle, driver=self.driver, manager=self.manager, amount=price,
            issued_at=at - timedelta(days=2), issued_by=self.admin, closed_at=at - timedelta(days=1),
            expires_at=at - timedelta(hours=5), pickup_start=at - timedelta(hours=4),
            pickup_end=at - timedelta(hours=3), delivery_start=at - timedelta(hours=2), delivery_end=at,
            service="Private service terms", terms="Confidential",
        )
        slot = BookingReservation.objects.create(
            booking=job, quote=quote, vehicle=self.vehicle, driver=self.driver, manager=self.manager,
            starts_at=quote.pickup_start, ends_at=at, accepted_by=self.customer, accepted_at=quote.closed_at,
            assigned_at=quote.closed_at, released_at=at,
        )
        DeliveryConfirmation.objects.create(booking=job, reservation=slot, receiver_name="Private receiver",
                                            handed_over_at=at, recorded_by=self.admin, recorded_at=at)
        return job

    def history(self):
        self.delivered("3900.01", "15.19", 2, pickup="  DHAKA ", delivery="sAVAr", kind="covered    VAN")
        self.delivered("5700.12", "25.31", 8)
        self.delivered("4100.77", "20.25", 3)

    def compare(self, **fields):
        return self.client.post(self.url, {**self.filters, **fields})

    def enable_ai(self):
        self.company.quote_ai_allowed = True
        self.company.save()
        self.assertRedirects(self.compare(action="settings", enabled="on"), self.url)

    def test_defaults_normalization_decimal_median_and_evidence(self):
        self.assertContains(self.client.get(self.issue), "Review comparable bookings")
        page = self.client.get(self.url)
        initial = page.context["form"].initial
        self.assertEqual(initial["start_date"], self.first)
        self.assertEqual(initial["end_date"], self.today)
        self.assertEqual((initial["min_weight"], initial["max_weight"]), (Decimal("15.19"), Decimal("25.31")))
        self.assertContains(self.compare(vehicle_type=""), "This field is required")
        self.history()
        page = self.compare()
        report = page.context["report"]
        self.assertEqual(report["count"], 3)
        self.assertEqual((str(report["low"]), str(report["median"]), str(report["high"])),
                         ("3900.01", "4100.77", "5700.12"))
        self.assertContains(page, "5.06 kg lighter")
        self.assertContains(page, "1 fewer package")
        for item in report["rows"]:
            self.assertContains(page, reverse("bookings:review", args=[item["reference"]]))
        for private in ["Lake Road", "Station Road", "Private receiver", "Private service terms", "Sam"]:
            self.assertNotContains(page, private)
        self.delivered("4300.02")
        page = self.compare()
        self.assertEqual(page.context["report"]["median"], Decimal("4200.395"))
        self.assertContains(page, "4200.395")
        self.assertEqual(self.compare(min_weight="20.01").context["report"], {"count": 2})

    @patch("bookings.quote_review.structured_reply")
    def test_wrong_route_tenant_currency_type_and_unfulfilled_quotes(self, model):
        self.enable_ai()
        self.delivered("3900.01")
        self.delivered("5700.12")
        self.delivered("2", company=Company.objects.create(name="Other"))
        self.delivered("3", pickup="Savar", delivery="Dhaka")
        self.delivered("4", kind="Pickup")
        self.delivered("5", currency="USD")
        self.delivered("6", status="confirmed")
        self.delivered("7", quote_status="replaced")
        self.delivered("8", quote_status="declined")
        self.delivered("9", weight="15.18")
        self.delivered("10", weight="25.32")
        page = self.compare(action="highlight")
        self.assertEqual(page.context["report"], {"count": 2})
        self.assertContains(page, "Insufficient comparable bookings")
        for text in ["3900.01", "5700.12", "Median charge", "Highest charge"]:
            self.assertNotContains(page, text)
        model.assert_not_called()
        self.assertFalse(self.booking.quotes.exists())
        self.assertRedirects(self.client.post(self.issue, self.data), self.review)
        self.assertEqual(self.booking.quotes.get().amount, Decimal("3500.25"))
        self.assertContains(self.client.get(self.issue), "Review comparable bookings")

    def test_company_local_day_and_range_validation(self):
        start = datetime.combine(self.first, time.min, tzinfo=ZoneInfo(self.company.time_zone))
        self.delivered("123", at=start)
        self.delivered("124", at=start - timedelta(seconds=1))
        self.assertEqual(self.compare().context["report"], {"count": 1})
        self.assertEqual(self.compare(start_date=self.first - timedelta(days=1)).context["report"], {"count": 2})
        self.assertIsNone(self.compare(min_weight="30").context["report"])
        self.assertIsNone(self.compare(end_date=self.today + timedelta(days=1)).context["report"])
        self.assertIsNone(self.compare(start_date=self.today, end_date=self.first).context["report"])

    def test_changed_request_and_unclear_fields(self):
        self.history()
        Booking.objects.filter(pk=self.booking.pk).update(weight_kg=40, pickup_area="Unknown", vehicle_type="Covered van")
        page = self.compare()
        self.assertContains(page, "request changed")
        self.assertIsNone(page.context["report"])
        self.assertEqual(page.context["form"].initial["min_weight"], 30)
        self.assertEqual(page.context["form"].initial["vehicle_type"], "Covered van")
        self.filters.update(version=page.context["version"], min_weight=30, max_weight=50)
        self.assertIsNone(self.compare().context["report"])
        self.assertEqual(self.compare(pickup_area="Dhaka").context["report"], {"count": 0})

    def test_permissions_and_switches(self):
        self.assertEqual(self.compare(action="settings", enabled="on").status_code, 403)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.admin)
        self.assertEqual(csrf.post(self.url, self.filters).status_code, 403)
        self.client.force_login(self.account)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        other = Company.objects.create(name="Elsewhere")
        admin = User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN)
        self.client.force_login(admin)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.client.force_login(self.admin)
        Booking.objects.filter(pk=self.booking.pk).update(feasibility_checked_at=None)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    @patch("bookings.quote_review.structured_reply", return_value={"example": "1"})
    def test_highlight_only_receives_anonymous_differences_and_feedback(self, model):
        self.history()
        self.compare(action="highlight")
        model.assert_not_called()
        self.enable_ai()
        page = self.compare(action="highlight")
        self.assertContains(page, "Groq highlight")
        report = page.context["report"]
        self.assertEqual(report["example"], report["rows"][0])
        facts = model.call_args.args[2]
        self.assertEqual(facts["1"], {"weight_difference_kg": "0.00", "package_difference": -1})
        for private in [self.booking.reference, "Lake Road", "Dhaka", "5700.12", "Private service terms",
                        self.company.name, self.customer.email, self.booking.pickup_phone]:
            self.assertNotIn(private, str(model.call_args))
        self.assertRedirects(self.compare(action="flag", result=report["result"]), self.url)
        self.assertTrue(self.company.audit_events.filter(action="Quote comparison flagged").exists())
        self.assertFalse(self.booking.events.exists())
        self.assertFalse(self.booking.quotes.exists())

    @override_settings(QUOTE_HOURLY_LIMIT=2)
    @patch("bookings.quote_review.structured_reply", side_effect=[TimeoutError, {"example": "99"}])
    def test_timeout_invalid_result_and_quota(self, model):
        self.history()
        self.enable_ai()
        for outcome in ("unavailable", "invalid", "limit"):
            page = self.compare(action="highlight")
            self.assertEqual(page.context["outcome"], outcome)
            self.assertContains(page, "4100.77")
            self.assertNotIn("example", page.context["report"])
        self.assertEqual(model.call_count, 2)

    def test_stale_result_rechecked_during_generation(self):
        self.history()
        self.enable_ai()

        def new_delivery(*args):
            self.delivered("5000")
            return {"example": "1"}

        with patch("bookings.quote_review.structured_reply", side_effect=new_delivery):
            page = self.compare(action="highlight")
        self.assertEqual(page.context["outcome"], "stale")
        self.assertEqual(page.context["report"]["count"], 4)
        self.assertNotIn("example", page.context["report"])
