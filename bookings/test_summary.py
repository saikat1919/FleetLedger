import json
import uuid
from datetime import UTC, timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from .models import Booking
from .summary import CHANGE, CONFLICT, DELAY, PICKUP, QUOTE, UPDATE
from .test_dispatch import DispatchTestCase


@override_settings(GROQ_API_KEY="dummy-key-for-tests")
class DispatchSummaryTests(DispatchTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(cache.clear)
        self.url = reverse("bookings:dispatch_summary")
        self.generate = {"action": "generate"}
        clock = patch("bookings.summary.timezone", wraps=timezone)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.clock.now.return_value = self.start.replace(hour=12)

    def enable_ai(self):
        self.company.dispatch_ai_allowed = True
        self.company.save()
        self.client.post(self.url, {"action": "settings", "dispatch_ai_enabled": "on", "progress_interval_minutes": 60})

    def new_request(self):
        booking = Booking.objects.get(pk=self.booking.pk)
        booking.pk = None
        booking.submission_id = uuid.uuid4()
        booking.reference = "FL-SECOND"
        booking.status = "requested"
        booking.review_revision = 0
        booking.save()
        return booking

    def test_local_day_empty_summary_and_dashboard_links(self):
        self.enable_ai()
        midnight = self.start.replace(hour=0, minute=1).astimezone(UTC)
        self.clock.now.return_value = midnight - timedelta(minutes=2)
        self.assertNotContains(self.client.get(self.url), self.booking.reference)
        self.clock.now.return_value = midnight
        with patch("bookings.dispatch_ai.groq_focus") as model:
            page = self.client.post(self.url, self.generate)
            model.assert_not_called()
        self.assertContains(page, "No dispatch issues")
        self.assertContains(page, self.review)
        self.assertContains(page, "10:00 AM")
        self.assertEqual(page.context["dispatch"]["date"], self.start.date())
        self.assertContains(self.client.get(reverse("bookings:queue")), self.url)
        self.assertContains(self.staff.get(reverse("bookings:assigned")), self.url)

    def test_combines_reasons_once_and_keeps_previous_day_overruns(self):
        self.post("to_pickup")
        self.post("delay", note="Queue at depot", eta=self.at_hour(16))
        self.clock.now.return_value = self.start + timedelta(days=1)
        with patch("bookings.schedule.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.clock.now.return_value
            page = self.client.post(self.url, self.generate)
        dispatch = page.context["dispatch"]
        self.assertEqual(len(dispatch["attention"]), 1)
        for category in [PICKUP, DELAY, CONFLICT, UPDATE]:
            self.assertEqual(dispatch["counts"][category], 1)
        for value in ["later than agreed", "delivery time has passed", "Queue at depot", "4:00 PM", "Rule-based summary"]:
            self.assertContains(page, value)

    def test_delayed_incident_with_no_eta_and_progress_threshold(self):
        self.post("to_pickup")
        url = reverse("bookings:incidents", args=[self.booking.reference])
        with patch("bookings.incidents.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.now
            self.staff.post(url, {"action": "report", "revision": 3, "slot": self.slot.pk, "category": "breakdown",
                                  "impact": "delayed", "details": "Internal driver log", "explanation": "Road closed"})
        self.post("update", note="Waiting for access", eta_unavailable="on")
        self.client.post(self.url, {"action": "settings", "progress_interval_minutes": 120})
        result = self.staff.get(self.url)
        self.assertContains(result, "Road closed")
        self.assertContains(result, "ETA unavailable")
        self.assertContains(result, "Waiting for access")
        self.assertNotContains(result, "Internal driver log")
        self.assertEqual(result.context["dispatch"]["counts"][DELAY], 1)
        self.assertEqual(result.context["dispatch"]["counts"][UPDATE], 0)
        self.clock.now.return_value = self.now + timedelta(hours=2)
        self.assertEqual(self.staff.get(self.url).context["dispatch"]["counts"][UPDATE], 1)

    def test_changes_expired_quotes_filters_and_role_scope(self):
        second = self.new_request()
        self.client.post(reverse("bookings:quote", args=[second.reference]), {
            **self.data, "pickup_start": self.at_hour(16), "pickup_end": self.at_hour(17),
            "delivery_start": self.at_hour(18), "delivery_end": self.at_hour(19),
        })
        second.quotes.update(expires_at=timezone.now() - timedelta(hours=1))
        self.booking.changes.create(kind="cancel", customer=self.customer, reason="Customer private note")
        page = self.client.get(self.url)
        self.assertContains(page, "Quote expired")
        dispatch = page.context["dispatch"]
        self.assertEqual([row["reference"] for row in dispatch["attention"]], [self.booking.reference, second.reference])
        self.assertEqual(dispatch["counts"][CHANGE], 1)
        self.assertEqual(dispatch["counts"][QUOTE], 1)
        for filters in [{"vehicle": self.vehicle.pk}, {"manager": self.manager.pk}]:
            page = self.client.get(self.url, filters)
            self.assertContains(page, self.booking.reference)
            self.assertNotContains(page, second.reference)
        assigned = self.staff.get(self.url, {"manager": self.admin.pk})
        self.assertContains(assigned, self.progress)
        for value in [second.reference, QUOTE, CHANGE, "Customer private note", self.review, "3500.25"]:
            self.assertNotContains(assigned, value)
        other = Company.objects.create(name="Separate fleet")
        outsider = User.objects.create_user(username="outside", company=other, role=UserRole.COMPANY_ADMIN)
        self.client.force_login(outsider)
        self.assertNotContains(self.client.get(self.url), self.booking.reference)
        self.assertNotContains(self.client.get(self.url, {"vehicle": self.vehicle.pk}), self.vehicle.vehicle_code)
        self.assertEqual(self.browser.get(self.url).status_code, 302)
        self.client.force_login(User.objects.create_superuser(username="platform"))
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_overlapping_reservations_flag_both_jobs_without_repeating_either(self):
        second = self.new_request()
        self.client.post(reverse("bookings:quote", args=[second.reference]), {
            **self.data, "pickup_start": self.at_hour(16), "pickup_end": self.at_hour(17),
            "delivery_start": self.at_hour(18), "delivery_end": self.at_hour(19),
        })
        self.browser.post(reverse("bookings:accept_quote", args=[second.reference, 1]))
        self.slot.ends_at = self.start.replace(hour=17)
        self.slot.save(update_fields=["ends_at"])
        dispatch = self.client.get(self.url).context["dispatch"]
        self.assertEqual(dispatch["counts"][CONFLICT], 2)
        self.assertCountEqual([row["reference"] for row in dispatch["attention"]], [self.booking.reference, second.reference])

    def test_model_receives_only_anonymous_facts_and_feedback_is_scoped(self):
        self.enable_ai()
        self.post("to_pickup", note="Private field value", public_vehicle_label="Van 12")
        with patch("fleetledger.groq.HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps({"1": UPDATE})}}]}).encode()
            page = self.client.post(self.url, self.generate)
        connection.assert_called_once_with("api.groq.com", timeout=10)
        method, path, payload, headers = connection.return_value.request.call_args.args
        self.assertEqual((method, path), ("POST", "/openai/v1/chat/completions"))
        self.assertEqual(headers["Authorization"], "Bearer dummy-key-for-tests")
        body = json.loads(payload)
        self.assertEqual(body["model"], "openai/gpt-oss-20b")
        self.assertTrue(body["response_format"]["json_schema"]["strict"])
        self.assertNotIn("dummy-key-for-tests", payload)
        self.assertNotContains(page, "dummy-key-for-tests")
        for private in ["Private field value", self.booking.reference, self.company.name, self.driver.name,
                        self.booking.pickup_phone, self.customer.email, "Van 12"]:
            self.assertNotIn(private, payload)
        self.assertContains(page, "Groq AI suggestions")
        self.assertContains(page, "Post a progress update")
        result = page.context["dispatch"]["result"]
        log = self.company.audit_events.get(pk=result)
        self.assertEqual(log.actor, self.admin)
        self.assertIn("openai/gpt-oss-20b", log.details)
        self.assertNotIn("dummy-key-for-tests", log.details)
        self.assertNotIn("Private field value", log.details)
        data = {"action": "flag", "result": result}
        self.assertEqual(self.staff.post(self.url, data).status_code, 404)
        self.assertRedirects(self.client.post(self.url, data), self.url)
        self.assertTrue(self.company.audit_events.filter(action="Dispatch summary flagged").exists())

    @override_settings(GROQ_API_KEY="")
    def test_missing_key_keeps_offline_summary(self):
        self.enable_ai()
        with patch("fleetledger.groq.HTTPSConnection") as connection:
            page = self.client.post(self.url, self.generate)
            connection.assert_not_called()
        self.assertContains(page, "No Groq API key configured")
        self.assertContains(page, "Rule-based summary")

    def test_groq_errors_do_not_expose_response_or_key(self):
        self.enable_ai()
        with patch("fleetledger.groq.HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value
            for status, content in [(401, b"private provider error"), (429, b"private provider error"),
                                    (200, b'{"choices": []}'), (200, b"invalid json")]:
                response.status = status
                response.read.return_value = content
                page = self.client.post(self.url, self.generate)
                self.assertContains(page, "Rule-based summary")
                self.assertNotContains(page, "private provider error")
                self.assertNotContains(page, "dummy-key-for-tests")

    def test_transfer_mid_generation_removes_all_trip_data(self):
        self.enable_ai()

        def transfer(jobs):
            self.vehicle.assignments.filter(role="manager").update(ended_at=timezone.now())
            return {"1": PICKUP}

        with patch("bookings.dispatch_ai.groq_focus", side_effect=transfer):
            page = self.staff.post(self.url, self.generate)
        self.assertContains(page, "access changed")
        self.assertNotContains(page, self.booking.reference)
        self.assertNotContains(page, self.vehicle.vehicle_code)
        self.assertNotContains(page, "Groq AI suggestions")
        self.assertEqual(self.staff.get(self.progress).status_code, 404)

    @override_settings(DISPATCH_HOURLY_LIMIT=2)
    def test_invalid_model_timeout_and_quota_fall_back_to_facts(self):
        self.enable_ai()
        with patch("bookings.dispatch_ai.groq_focus", side_effect=[{"1": "Invented issue"}, TimeoutError]) as model:
            for outcome in ["invalid", "unavailable", "limit"]:
                page = self.client.post(self.url, self.generate)
                self.assertEqual(page.context["dispatch"]["outcome"], outcome)
                self.assertContains(page, "Rule-based summary")
                self.assertContains(page, self.booking.reference)
                self.assertNotContains(page, "Invented issue")
            self.assertEqual(model.call_count, 2)

    def test_generation_permissions_switches_and_csrf(self):
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.admin)
        self.assertEqual(protected.post(self.url, self.generate).status_code, 403)
        options = {"action": "settings", "progress_interval_minutes": 25, "dispatch_ai_enabled": "on"}
        self.assertEqual(self.staff.post(self.url, options).status_code, 403)
        self.client.post(self.url, options)
        self.company.refresh_from_db()
        self.assertFalse(self.company.dispatch_ai_enabled)
        with patch("bookings.dispatch_ai.groq_focus") as model:
            self.assertContains(self.client.post(self.url, self.generate), "Rule-based summary")
            self.enable_ai()
            Company.objects.filter(pk=self.company.pk).update(dispatch_ai_allowed=False)
            self.assertContains(self.staff.post(self.url, self.generate), "Rule-based summary")
            model.assert_not_called()
