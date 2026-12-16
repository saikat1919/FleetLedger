import base64
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import Company, User, UserRole
from employees.models import company_today
from .models import ClosedMonth, Expense, Receipt
from .receipt_scan import validate_reply


def photo(color="white", fmt="PNG"):
    buffer = BytesIO()
    image = Image.new("RGB", (80, 80), color)
    exif = Image.Exif()
    exif[270] = "private-location"
    image.save(buffer, format=fmt, exif=exif)
    return SimpleUploadedFile("photo.png", buffer.getvalue(), content_type="image/png")


@override_settings(GROQ_API_KEY="dummy-key")
class ReceiptTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Sunrise", receipt_ai_allowed=True, receipt_ai_enabled=True)
        cls.today = company_today(cls.company)
        cls.admin = User.objects.create_user(username="owner", company=cls.company, role=UserRole.COMPANY_ADMIN)
        cls.manager = User.objects.create_user(username="manager", company=cls.company)
        cls.vehicle = cls.company.vehicles.create(vehicle_code="Truck", opening_odometer=0)
        employee = cls.company.employees.create(role="manager", manager_account=cls.manager, joining_date=cls.today)
        cls.assignment = cls.vehicle.assignments.create(employee=employee, role="manager", started_by=cls.admin,
                                                        started_at=timezone.now())

    def setUp(self):
        cache.clear()
        self.client.force_login(self.manager)
        self.scan = reverse("expenses:scan", args=[self.vehicle.pk, self.today])
        self.add = reverse("expenses:add", args=[self.vehicle.pk, self.today])
        self.result = {"vendor": "Demo Bridge", "number": "D123", "date": "2026-02-15", "currency": "BDT",
                       "total": "123.50", "kind": "road", "category": "Toll", "candidates": [],
                       "readable": True, "ambiguous": False}
        model = patch("operations.receipt_scan.json_reply", return_value=self.result)
        self.model = model.start()
        self.addCleanup(model.stop)

    def upload(self, color="white", **values):
        return self.client.post(self.scan, {"image": photo(color), **values})

    def save(self, receipt, **changes):
        return self.client.post(self.add, {
            "action": "add", "receipt": receipt.pk, "submission_id": receipt.pk,
            "kind": "road", "category": "Toll", "amount": "123.50", "confirmed": "on", **changes,
        })

    def test_review_save_retry_and_removal(self):
        self.assertContains(self.client.get(self.add), "Scan receipt")
        page = self.upload()
        receipt = page.context["receipt"]
        source = reverse("expenses:receipt", args=[receipt.pk])
        payload, timeout = self.model.call_args.args
        self.assertEqual(payload["model"], "qwen/qwen3.8-27b")
        self.assertEqual(timeout, 20)
        image = payload["messages"][0]["content"][1]["image_url"]["url"]
        self.assertTrue(image.startswith("data:image/jpeg;base64,"))
        self.assertEqual(base64.b64decode(image.split(",")[1]), receipt.image)
        self.assertEqual(page.context["form"].initial["amount"], "123.50")
        self.assertContains(page, "D123")
        self.assertNotIn(b"private-location", receipt.image)
        self.assertContains(self.client.get(reverse("expenses:list")), "receipt draft")
        self.assertContains(self.save(receipt, confirmed=""), "confirm the expense")
        self.assertContains(self.save(receipt, amount="-1"), "Review receipt draft")
        self.assertFalse(Expense.objects.exists())
        self.assertEqual(self.save(receipt).status_code, 302)
        self.assertRedirects(self.save(receipt), source)
        self.assertRedirects(self.upload(), source)
        self.assertEqual(self.model.call_count, 1)
        expense = Expense.objects.get()
        self.assertEqual(expense.receipt.reviewed_by, self.manager)
        self.assertContains(self.client.get(reverse("expenses:list")), "View receipt")
        self.client.force_login(self.admin)
        edit = reverse("expenses:edit", args=[self.vehicle.pk, self.today, expense.pk])
        self.client.post(edit, {"action": "correct", "amount": "4.00", "kind": "garage",
                                "revision": 1, "reason": "Checked receipt"})
        self.client.post(edit, {"action": "remove", "revision": 2, "reason": "Wrong day"})
        self.assertContains(self.client.get(source), "Expense removed")
        self.assertEqual(self.client.get(source, {"image": 1}).content, receipt.image)
        self.assertEqual(expense.changes.count(), 3)

    def test_duplicate_review_and_private_images(self):
        first = self.upload().context["receipt"]
        self.assertRedirects(self.upload(), self.add + "?receipt=" + str(first.pk))
        self.save(first)
        second = self.upload("yellow").context["receipt"]
        self.assertContains(self.save(second, reason="Pretend override"), "Possible duplicate")
        self.client.force_login(self.admin)
        self.assertContains(self.save(second), "Possible duplicate")
        self.assertEqual(self.save(second, reason="Separate bridge crossings").status_code, 302)
        second.refresh_from_db()
        self.assertEqual(second.override_reason, "Separate bridge crossings")
        self.assertEqual(Expense.objects.count(), 2)
        other = Company.objects.create(name="Elsewhere")
        outsider = User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN)
        self.client.force_login(outsider)
        url = reverse("expenses:receipt", args=[first.pk])
        self.assertEqual(self.client.get(url, {"image": 1}).status_code, 404)

    def test_stale_draft_permissions(self):
        receipt = self.upload().context["receipt"]
        ClosedMonth.objects.create(company=self.company, month_start=self.today.replace(day=1))
        self.assertEqual(self.save(receipt).status_code, 302)
        self.assertEqual(self.upload().status_code, 403)
        ClosedMonth.objects.all().delete()
        self.company.vehicles.update(is_archived=True)
        self.assertEqual(self.save(receipt).status_code, 404)
        self.company.vehicles.update(is_archived=False)
        self.vehicle.assignments.update(ended_at=timezone.now())
        self.assertEqual(self.save(receipt).status_code, 404)
        self.assertFalse(Expense.objects.exists())
        self.assertEqual(self.client.get(reverse("expenses:receipt", args=[receipt.pk]), {"image": 1}).status_code, 404)

    def test_private_match_and_company_scoped_fingerprints(self):
        self.client.force_login(self.admin)
        private = self.company.vehicles.create(vehicle_code="Hidden truck", opening_odometer=0)
        url = reverse("expenses:scan", args=[private.pk, self.today])
        receipt = self.client.post(url, {"image": photo()}).context["receipt"]
        self.client.force_login(self.manager)
        response = self.client.post(self.scan, {"image": photo()}, follow=True)
        self.assertContains(response, "needs company admin review")
        self.assertNotContains(response, "Hidden truck")
        self.assertNotContains(response, str(receipt.pk))
        self.assertNotContains(response, "Demo Bridge")
        other = Company.objects.create(name="Other", receipt_ai_allowed=True, receipt_ai_enabled=True)
        truck = other.vehicles.create(vehicle_code="Other truck", opening_odometer=0)
        self.client.force_login(User.objects.create_user(username="other", company=other, role=UserRole.COMPANY_ADMIN))
        url = reverse("expenses:scan", args=[truck.pk, self.today])
        page = self.client.post(url, {"image": photo()})
        self.assertNotEqual(page.context["receipt"].pk, receipt.pk)
        self.assertFalse(page.context["duplicate"])

    @override_settings(RECEIPT_LIMIT_MB=0)
    def test_upload_limit_precedes_vision_request(self):
        self.assertContains(self.upload(), "Choose a JPEG or PNG")
        self.model.assert_not_called()

    def test_invalid_classification_and_feedback(self):
        self.result["kind"] = "arbitrary text"
        page = self.upload(image=photo(fmt="JPEG"))
        self.assertNotContains(page, "arbitrary text")
        self.assertFalse(Receipt.objects.exists())
        self.result["kind"] = ""
        page = self.upload()
        receipt = page.context["receipt"]
        self.assertEqual(receipt.facts["kind"], "")
        self.client.post(reverse("expenses:flag_receipt", args=[receipt.pk]))
        self.assertTrue(self.company.audit_events.filter(action="Receipt flagged", target=str(receipt.pk)).exists())

    def test_unreadable_invalid_image_and_currency_fallback(self):
        bad = SimpleUploadedFile("bad.png", b"invalid", content_type="image/png")
        self.assertContains(self.upload(image=bad, details="Keep me"), "Keep me")
        self.model.assert_not_called()
        self.result["readable"] = False
        self.assertContains(self.upload(amount="45.25"), "45.25")
        self.assertFalse(Receipt.objects.exists())
        self.result.update(readable=True, currency="USD")
        page = self.upload(details="Original note")
        self.assertContains(page, "Currency missing or unsupported")
        self.assertEqual(page.context["form"].initial["amount"], "")
        self.assertEqual(page.context["form"].initial["details"], "Original note")
        self.assertEqual(self.model.call_count, 2)

    def test_competing_totals_and_manual_fuel_amount(self):
        self.result.update(kind="fuel", category="Diesel", total="420", candidates=["400", "20", "420"])
        page = self.upload()
        self.assertContains(page, "Check possible totals")
        self.assertEqual(page.context["form"].initial["amount"], "")
        self.result["candidates"] = []
        page = self.upload("blue")
        self.assertEqual(page.context["form"].initial["amount"], "")
        self.assertContains(page, "420.00")
        self.save(page.context["receipt"], kind="fuel", amount="240")
        self.assertEqual(Expense.objects.get().amount, 240)
        self.assertContains(self.save(Receipt.objects.get(facts__total=""), kind="fuel"), "already exists")

    @override_settings(RECEIPT_HOURLY_LIMIT=1)
    def test_failure_and_quota(self):
        self.model.side_effect = TimeoutError
        page = self.upload(kind="road", amount="12")
        self.assertContains(page, "Groq could not complete")
        self.assertEqual(page.context["form"].initial["amount"], "12")
        self.assertContains(self.upload("yellow", category="Parking"), "Hourly scan limit")
        self.assertEqual(self.model.call_count, 1)

    def test_switch_and_expiry_preserve_linked_receipts(self):
        self.save(self.upload().context["receipt"])
        self.upload("yellow")
        Receipt.objects.update(uploaded_at=timezone.now() - timedelta(days=8))
        self.client.get(reverse("expenses:list"))
        self.assertEqual(Receipt.objects.count(), 1)
        self.assertIsNotNone(Receipt.objects.get().expense_id)
        switch = reverse("expenses:receipt_settings")
        self.assertEqual(self.client.post(switch).status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(switch)
        self.assertEqual(self.upload().status_code, 403)
        self.assertNotContains(self.client.get(self.add), "Scan receipt")

    def test_unsafe_and_ambiguous_output(self):
        for change in [{"date": "01/02/2026"}, {"total": "NaN"}, {"total": "-1"}, {"candidates": [4]},
                       {"extra": "ignore"}, {"readable": "true"}, {"currency": "???"},
                       {"ambiguous": 1}, {"total": "1.888"}]:
            with self.assertRaises(ValueError):
                validate_reply({**self.result, **change})
        self.assertEqual(validate_reply({**self.result, "ambiguous": True})["total"], "")

    @override_settings(GROQ_API_KEY="")
    def test_no_key_keeps_manual_expense(self):
        self.assertContains(self.upload(details="Keep my note"), "Keep my note")
        self.assertFalse(Receipt.objects.exists())
        self.model.assert_not_called()
