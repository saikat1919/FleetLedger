from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, User, UserRole
from .models import DeliveryUpdateDraft
from .test_dispatch import DispatchTestCase
from .update_ai import REASONS, STEPS


@override_settings(GROQ_API_KEY="dummy-test-key")
class UpdateDraftTests(DispatchTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.company.update_ai_allowed = True
        self.company.update_ai_enabled = True
        self.company.save()
        self.url = reverse("bookings:update_draft", args=[self.booking.reference])
        self.incidents = reverse("bookings:incidents", args=[self.booking.reference])
        self.post("to_pickup")
        self.post("picked_up")
        self.post("in_transit")
        clock = patch("django.utils.timezone.now", return_value=self.now + timedelta(minutes=15))
        clock.start()
        self.addCleanup(clock.stop)
        # The reserved trip starts two days after the initial sign-in.
        self.client.force_login(self.admin)
        self.staff.force_login(self.account)
        self.browser = self.customer_browser()
        model = patch("bookings.update_ai.structured_reply", return_value={
            "reason": REASONS["recipient"][1], "step": STEPS["access"][0],
        })
        self.model = model.start()
        self.addCleanup(model.stop)

    def generate(self, browser=None, **extra):
        self.booking.refresh_from_db()
        data = {"action": "generate", "slot": self.slot.pk, "revision": self.booking.review_revision,
                "reason": "recipient", "step": "access", "eta_unavailable": "on", "verified": "on", **extra}
        return (browser or self.staff).post(self.url, data)

    def publish(self, draft, browser=None, **extra):
        data = {"action": "publish", "draft": draft.pk, "note": "Please confirm the entrance is open.",
                "approved": "on", **extra}
        return (browser or self.staff).post(self.url, data)

    def report(self, internal=False):
        self.booking.refresh_from_db()
        data = {"action": "report", "revision": self.booking.review_revision, "slot": self.slot.pk,
                "impact": "internal" if internal else "delayed", "category": "recipient",
                "details": "Internal driver log 01612345678", "explanation": "" if internal else "No one answered."}
        self.assertEqual(self.staff.post(self.incidents, data).status_code, 302)

    def test_incident_draft_is_private_until_approved_and_publishes_once(self):
        self.report()
        self.assertContains(self.staff.get(self.progress), "Draft customer update")
        self.assertContains(self.staff.get(self.incidents), "Draft customer update")
        events = self.booking.events.count()
        unread = self.booking.events.filter(read_at=None).count()
        page = self.generate()
        self.assertContains(page, "Review Groq draft")
        self.assertContains(page, "No one answered.")
        self.assertContains(page, "ETA unavailable")
        self.assertNotContains(page, "Internal driver log")
        draft = page.context["draft"]
        self.assertEqual(draft.source_event.incident, self.booking.incidents.get())
        self.assertIn("For help", draft.content["note"])
        payload = str(self.model.call_args)
        for private in ["Internal driver log", "No one answered.", "01612345678", self.driver.name,
                        self.booking.reference, self.booking.company_contact, self.customer.email, self.booking.pickup_phone]:
            self.assertNotIn(private, payload)
        self.assertNotContains(self.browser.get(self.detail), REASONS["recipient"][1])
        self.assertContains(self.publish(draft, approved=""), "This field is required")
        self.assertContains(self.publish(draft, note="Call 01700 333 444"), "Leave out contact details")
        self.assertEqual(self.booking.events.count(), events)
        self.assertRedirects(self.publish(draft), self.progress)
        self.assertRedirects(self.publish(draft), self.progress)
        self.assertEqual(self.booking.events.count(), events + 1)
        self.assertEqual(self.booking.events.filter(read_at=None).count(), unread + 1)
        draft.refresh_from_db()
        self.assertEqual(draft.content, {})
        event = draft.approved_event
        self.assertEqual(event.actor, self.account)
        self.assertTrue(event.eta_unavailable)
        self.assertEqual(event.customer_note, "Please confirm the entrance is open.")
        self.assertContains(self.browser.get(self.detail), event.customer_note)
        self.assertNotContains(self.browser.get(self.detail), "Internal driver log")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "in_transit")
        self.assertEqual(self.company.audit_events.filter(action="Update draft published").count(), 1)

    def test_only_the_verified_estimate_is_used(self):
        self.assertContains(self.generate(eta=self.at_hour(14)), "one verified estimate")
        self.assertContains(self.generate(verified=""), "This field is required")
        self.assertContains(self.generate(eta_unavailable="", eta=self.at_hour(9)), "future delivery estimate")
        self.model.assert_not_called()
        page = self.generate(self.client, eta_unavailable="", eta=self.at_hour(14))
        draft = page.context["draft"]
        self.assertContains(page, "Revised delivery estimate")
        self.assertNotContains(self.browser.get(self.detail), "Please confirm the entrance")
        self.publish(draft, self.client, eta=self.at_hour(19), status="delivered")
        draft.refresh_from_db()
        self.assertEqual(draft.approved_event.eta, draft.eta)
        self.assertEqual(draft.approved_event.kind, "update")
        self.assertEqual(self.client.get(self.url).context["source"].initial["eta"], draft.eta)

    def test_custom_reason_stays_local_and_is_checked(self):
        reason = "The loading bay is closed for maintenance"
        self.assertContains(self.generate(reason="other", custom_reason="Email driver@example.com"), "Leave out contact")
        self.model.assert_not_called()
        self.model.return_value = {"reason": REASONS["other"][0], "step": STEPS["access"][0]}
        page = self.generate(reason="other", custom_reason=reason)
        self.assertIn(reason, page.context["draft"].content["note"])
        self.assertNotIn(reason, str(self.model.call_args))
        self.assertNotContains(self.browser.get(self.detail), reason)

    def test_eta_and_private_incident_changes_force_new_review(self):
        draft = self.generate().context["draft"]
        self.post("update", eta=self.at_hour(14))
        self.assertRedirects(self.publish(draft), self.url)
        draft.refresh_from_db()
        self.assertEqual(draft.status, "stale")
        second = self.generate().context["draft"]
        self.report(internal=True)
        self.assertRedirects(self.publish(second), self.url)
        self.assertFalse(self.booking.events.filter(customer_note__startswith="Please confirm").exists())

    def test_inflight_change_and_expiry(self):
        def change(*args):
            self.report(internal=True)
            return {"reason": REASONS["recipient"][0], "step": STEPS["access"][0]}
        self.model.side_effect = change
        self.assertRedirects(self.generate(), self.url)
        self.assertFalse(DeliveryUpdateDraft.objects.exists())
        self.model.side_effect = None
        draft = self.generate().context["draft"]
        DeliveryUpdateDraft.objects.update(created_at=timezone.now() - timedelta(hours=2))
        self.assertRedirects(self.publish(draft), self.url)
        draft.refresh_from_db()
        self.assertEqual(draft.status, "expired")
        self.assertEqual(draft.content, {})

    def test_author_company_manager_assignment_and_csrf(self):
        draft = self.generate().context["draft"]
        self.assertEqual(self.publish(draft, self.client).status_code, 404)
        other = Company.objects.create(name="Another company", update_ai_allowed=True, update_ai_enabled=True)
        admin = User.objects.create_user(username="outside", company=other, role=UserRole.COMPANY_ADMIN)
        self.client.force_login(admin)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.account)
        self.assertEqual(self.publish(draft, protected).status_code, 403)
        self.vehicle.assignments.filter(role="manager").update(ended_at=timezone.now())
        self.assertEqual(self.publish(draft).status_code, 404)
        self.assertEqual(self.staff.get(self.url).status_code, 404)

    def test_discard_flag_and_switches(self):
        draft = self.generate().context["draft"]
        count = self.booking.events.count()
        self.assertContains(self.publish(draft, action="flag"), "Flagged for review")
        self.assertRedirects(self.publish(draft, action="discard"), self.progress)
        self.assertRedirects(self.publish(draft), self.url)
        self.assertEqual(self.booking.events.count(), count)
        self.assertTrue(self.company.audit_events.filter(action="Update draft flagged").exists())
        self.company.update_ai_allowed = False
        self.company.save()
        self.assertEqual(self.generate().status_code, 403)
        self.assertNotContains(self.staff.get(self.progress), "Draft customer update")
        self.assertContains(self.staff.get(self.progress), "Post update")

    @override_settings(UPDATE_HOURLY_LIMIT=2)
    def test_bad_output_timeout_and_quota_preserve_manual_review(self):
        self.model.side_effect = [{"reason": "Call a private number", "step": "Invented"}, TimeoutError]
        for outcome in ["invalid", "unavailable", "limit"]:
            page = self.generate()
            self.assertContains(page, "Review standard wording")
            self.assertNotContains(page, "Call a private number")
            self.assertEqual(page.context["draft"].content["outcome"], outcome)
            self.assertContains(page, STEPS["access"][0])
        self.assertEqual(self.model.call_count, 2)
