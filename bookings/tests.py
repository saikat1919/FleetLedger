from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Company, User, UserRole
from .models import CompanyBookingProfile


class BookingPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Internal company name")
        cls.admin = User.objects.create_user(username="private-owner", role=UserRole.COMPANY_ADMIN, company=cls.company)
        cls.manager = User.objects.create_user(username="dispatcher", company=cls.company)
        cls.platform = User.objects.create_superuser(username="platform")
        cls.other = Company.objects.create(name="Other company")
        cls.other_admin = User.objects.create_user(username="other-admin", role=UserRole.COMPANY_ADMIN, company=cls.other)
        cls.company.vehicles.create(vehicle_code="Internal truck", registration_number="ABC-123",
                                    opening_odometer=100, vehicle_type="Refrigerated", notes="Private fleet notes")

    def setUp(self):
        self.client.force_login(self.admin)
        self.visitor = Client()
        self.editor = reverse("bookings:settings")
        self.public = reverse("bookings:public", args=["river-transport"])
        self.data = {
            "action": "publish", "revision": 0, "slug": "River-Transport", "display_name": "River Transport",
            "service_areas": "Dhaka and Savar", "contact": "+880 1700-123456",
            "types-TOTAL_FORMS": 2, "types-INITIAL_FORMS": 0,
            "types-0-name": "Covered van", "types-0-capacity": "3 tonnes", "types-0-description": "Dry cargo",
            "types-1-name": "Pickup",
        }

    def test_draft_and_preview_are_private(self):
        self.assertContains(self.client.get(reverse("staff_home")), self.editor)
        self.assertContains(self.client.get(self.editor), "Unpublished")
        self.assertFalse(CompanyBookingProfile.objects.exists())
        self.assertEqual(self.visitor.get(self.public).status_code, 404)
        draft = {**self.data, "action": "draft", "types-TOTAL_FORMS": 0, "service_areas": "", "contact": ""}
        self.assertRedirects(self.client.post(self.editor, draft), self.editor)
        profile = self.company.booking_profile
        self.assertFalse(profile.is_published)
        self.assertEqual(profile.vehicle_types, [])
        preview = self.client.post(self.editor, {**self.data, "action": "preview", "revision": 1})
        self.assertContains(preview, "Private preview")
        self.assertContains(preview, "Covered van")
        self.assertIn("no-store", preview["Cache-Control"])
        profile.refresh_from_db()
        self.assertEqual(profile.contact, "")
        self.assertEqual(profile.revision, 1)
        self.assertNotContains(self.visitor.get(self.public), "River Transport", status_code=404)

    def test_public_page_only_shows_published_fields(self):
        self.assertRedirects(self.client.post(self.editor, self.data), self.editor)
        self.assertContains(self.client.get(self.editor), f"http://testserver{self.public}")
        page = self.visitor.get(self.public)
        for text in ["River Transport", "Dhaka and Savar", "tel:+8801700123456", "Covered van",
                     "3 tonnes", "Dry cargo", "Pickup", "Request a vehicle", "Sign in"]:
            self.assertContains(page, text)
        for private in ["Internal company name", "ABC-123", "Private fleet notes", "Refrigerated",
                        "Internal truck", "private-owner", "dispatcher", "Private preview", self.editor]:
            self.assertNotContains(page, private)
        self.assertIn("no-store", page["Cache-Control"])
        self.assertFalse(page.cookies)
        self.assertEqual(self.visitor.post(self.public, self.data).status_code, 405)
        self.assertEqual(self.company.audit_events.get().action, "Booking page published")

    def test_invalid_details_duplicate_types_and_removing_last_type(self):
        for changes in [
            {"display_name": " "}, {"slug": "two words"}, {"contact": ""}, {"contact": "not a phone"},
            {"service_areas": "  "}, {"types-TOTAL_FORMS": 0}, {"types-1-name": " covered VAN "},
            {"types-0-name": ""}, {"types-0-DELETE": "on", "types-1-DELETE": "on"},
        ]:
            with self.subTest(changes=changes):
                page = self.client.post(self.editor, {**self.data, **changes})
                self.assertContains(page, "errorlist")
                self.assertFalse(CompanyBookingProfile.objects.exists())
        self.assertFalse(self.company.audit_events.exists())

    def test_edit_preview_rollback_and_unpublish(self):
        self.client.post(self.editor, self.data)
        data = {**self.data, "revision": 1, "contact": "dispatch@example.com",
                "types-INITIAL_FORMS": 2, "types-0-DELETE": "on", "types-1-description": "<b>Small loads</b>"}
        preview = self.client.post(self.editor, {**data, "action": "preview"})
        self.assertContains(preview, "mailto:dispatch@example.com")
        self.assertNotContains(self.visitor.get(self.public), "dispatch@example.com")
        self.client.post(self.editor, {**data, "types-1-DELETE": "on"})
        self.assertContains(self.visitor.get(self.public), "Covered van")
        self.assertRedirects(self.client.post(self.editor, data), self.editor)
        page = self.visitor.get(self.public)
        self.assertContains(page, "&lt;b&gt;Small loads&lt;/b&gt;")
        self.assertNotContains(page, "Covered van")
        self.client.post(self.editor, {"action": "unpublish", "revision": 1})
        self.assertEqual(self.visitor.get(self.public).status_code, 200)
        self.client.post(self.editor, {"action": "unpublish", "revision": 2})
        self.assertEqual(self.visitor.get(self.public).status_code, 404)
        self.assertContains(self.client.get(self.editor), "dispatch@example.com")
        self.assertEqual(self.company.audit_events.count(), 3)

    def test_only_own_company_admin_can_manage_and_addresses_are_unique(self):
        self.assertEqual(self.visitor.get(self.editor).status_code, 302)
        for user in [self.manager, self.platform]:
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.editor).status_code, 403)
            self.assertEqual(self.client.post(self.editor, self.data).status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(self.editor, {**self.data, "company": self.other.pk})
        self.assertEqual(CompanyBookingProfile.objects.get().company, self.company)
        self.client.force_login(self.other_admin)
        other_editor = self.client.get(self.editor)
        self.assertNotContains(other_editor, 'value="Covered van"')
        self.assertNotContains(other_editor, "Dry cargo")
        taken = self.client.post(self.editor, {**self.data, "slug": "RIVER-transport"})
        self.assertContains(taken, "This page address is taken")
        self.assertEqual(CompanyBookingProfile.objects.count(), 1)
        self.company.is_active = False
        self.company.save()
        self.assertNotContains(self.visitor.get(self.public), "River Transport", status_code=404)
        self.company.is_active = True
        self.company.save()
        self.assertContains(self.visitor.get(self.public), "River Transport")
