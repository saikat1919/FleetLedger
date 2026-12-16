from datetime import timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.db import DatabaseError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company
from customers.models import CustomerAccount
from .models import Booking, BookingEvent, CompanyBookingProfile


class BookingRequestTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Private name", time_zone="Asia/Kolkata")
        cls.page = CompanyBookingProfile.objects.create(
            company=cls.company, slug="river", display_name="River Transport", is_published=True,
            service_areas="Dhaka and Savar", contact="hello@example.com",
            vehicle_types=[{"name": "Covered van", "capacity": "3 tonnes"}],
        )
        cls.credentials = {"email": "sam@example.com", "password": "Sunny-Parcel-726"}
        cls.customer = CustomerAccount(full_name="Sam Khan", email=cls.credentials["email"],
                                       phone="01700123456", terms_version="demo-1")
        cls.customer.set_password(cls.credentials["password"])
        cls.customer.save()

    def setUp(self):
        self.url = reverse("bookings:request", args=["river"])
        self.dashboard = reverse("customers:my_bookings")
        self.login = reverse("customers:login")
        self.client.post(self.login, self.credentials)
        self.start = (timezone.now() + timedelta(days=2)).astimezone(ZoneInfo(self.company.time_zone))
        self.start = self.start.replace(hour=9, minute=0, second=0, microsecond=0)
        self.fields = {
            "pickup_address": "10 Lake Road", "pickup_area": "Dhaka", "pickup_instructions": "Gate 3",
            "pickup_name": "Pickup contact", "pickup_phone": "01700555000",
            "delivery_address": "20 Station Road", "delivery_area": "Savar",
            "delivery_name": "Receiver", "delivery_phone": "01800333444",
            "pickup_start": self.start.strftime("%Y-%m-%dT%H:%M"),
            "pickup_end": (self.start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
            "goods": "Glass bottles", "weight_kg": "20.25", "package_count": "4",
            "vehicle_type": "Covered van", "handling_instructions": "Keep upright",
        }

    def review(self, **changes):
        draft = self.client.get(self.url).context["draft"]
        return self.client.post(self.url, {"draft": draft, "action": "review", **self.fields, **changes})

    def submission(self):
        review = self.review()
        self.assertTemplateUsed(review, "bookings/review.html")
        return {"action": "submit", "draft": review.context["draft"], "accept_terms": "on"}

    def test_request_link_through_sign_in_and_registration(self):
        visitor = Client()
        self.assertContains(visitor.get(reverse("bookings:public", args=["river"])), self.url)
        result = visitor.get(self.url, follow=True)
        query = "?company=river&request_vehicle=1"
        self.assertRedirects(result, self.login + query)
        signup = reverse("customers:register") + query
        self.assertContains(result, signup.replace("&", "&amp;"))
        data = {"full_name": "Sara Ahmed", "phone": "01700333666", "email": "sara@example.com",
                "password": "Sunny-Parcel-726", "confirm_password": "Sunny-Parcel-726", "accept_terms": "on"}
        registered = visitor.post(signup, data, follow=True)
        self.assertContains(registered, self.login + query.replace("&", "&amp;"))
        response = visitor.post(self.login + query, data, follow=True)
        self.assertRedirects(response, self.url)
        self.assertContains(response, "Sara Ahmed")
        self.assertContains(response, data["phone"])
        self.assertContains(response, "3 tonnes")
        self.assertContains(response, "Help me choose")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(set(visitor.cookies), {"sessionid"})

    def test_review_edit_confirm_and_retry(self):
        review = self.review(vehicle_type="Help me choose")
        for value in ["River Transport", "9:00 AM", "Asia/Kolkata", "Gate 3", "Receiver", "Keep upright"]:
            self.assertContains(review, value)
        draft = review.context["draft"]
        edit = self.client.post(self.url, {"draft": draft, "action": "edit"})
        self.assertContains(edit, 'value="10 Lake Road"')
        self.assertContains(edit, 'value="Help me choose" selected')
        edited = self.client.post(self.url, {
            **self.fields, "draft": edit.context["draft"], "action": "review", "package_count": "6",
        })
        data = {"draft": edited.context["draft"], "action": "submit"}
        missing = self.client.post(self.url, data)
        self.assertFormError(missing.context["confirmation"], "accept_terms", "This field is required.")
        self.assertFalse(Booking.objects.exists())

        data.update(accept_terms="on", pickup_name="Unreviewed change")
        receipt = self.client.post(self.url, data, follow=True)
        booking = Booking.objects.get()
        url = reverse("bookings:detail", args=[booking.reference])
        self.assertRedirects(receipt, url)
        self.assertContains(receipt, "Requested")
        self.assertContains(receipt, "Pickup contact")
        self.assertNotContains(receipt, "Private name")
        self.assertEqual(booking.pickup_start, self.start)
        self.assertEqual(booking.package_count, 6)
        self.assertEqual(booking.pickup_name, self.fields["pickup_name"])
        self.assertEqual(booking.customer.full_name, "Sam Khan")
        self.assertEqual(booking.company, self.company)
        self.assertTrue(booking.terms_version)
        self.assertRedirects(self.client.post(self.url, data), url)
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(BookingEvent.objects.count(), 1)
        self.assertEqual(booking.customer.unread_notifications.count(), 1)
        self.assertContains(self.client.get(reverse("customers:notifications")), "Request received.")
        self.assertContains(self.client.get(self.dashboard), url)
        self.assertContains(self.client.get(self.dashboard, {"reference": "ZZZ"}), "No matching bookings")

    def test_invalid_request_preserves_valid_values(self):
        for field, value in [
            ("pickup_address", ""), ("delivery_phone", "abc"), ("pickup_phone", "12"),
            ("package_count", "0"), ("weight_kg", "-1"), ("vehicle_type", "Private truck"),
            ("pickup_start", "2000-01-01T10:00"), ("pickup_end", self.fields["pickup_start"]),
        ]:
            with self.subTest(field=field):
                result = self.review(**{field: value})
                self.assertIn(field, result.context["form"].errors)
                self.assertContains(result, self.fields["delivery_address"])
        self.assertFalse(Booking.objects.exists())

    def test_submission_rechecks_availability_and_time(self):
        data = self.submission()
        with patch("bookings.request_forms.timezone") as clock:
            clock.now.return_value = self.start
            expired = self.client.post(self.url, data)
            self.assertContains(expired, "Choose a future pickup time.")
        self.page.vehicle_types = [{"name": "Pickup"}]
        self.page.save()
        changed = self.client.post(self.url, data)
        self.assertIn("vehicle_type", changed.context["form"].errors)
        self.page.is_published = False
        self.page.save()
        self.assertEqual(self.client.post(self.url, data).status_code, 404)
        self.assertFalse(Booking.objects.exists())

    def test_details_are_private_and_preserve_submitted_contacts(self):
        receipt = self.client.post(self.url, self.submission())
        other = CustomerAccount.objects.create(email="other@example.com", full_name="Another customer",
                                               phone="01722333444", terms_version="demo-1")
        other.set_password(self.credentials["password"])
        other.save()
        visitor = Client()
        visitor.post(self.login, {**self.credentials, "email": other.email})
        self.assertEqual(visitor.get(receipt.url).status_code, 404)
        self.assertNotContains(visitor.get(self.dashboard), Booking.objects.get().reference)
        self.client.post(reverse("customers:profile"), {"full_name": "New name", "phone": "01900112233"})
        self.assertContains(self.client.get(self.url), "New name")
        self.company.is_active = False
        self.company.save()
        self.assertEqual(self.client.get(self.url).status_code, 404)
        detail = self.client.get(receipt.url)
        self.assertContains(detail, "Company service is unavailable")
        self.assertContains(detail, self.fields["pickup_phone"])
        self.assertNotContains(detail, "01900112233")

    def test_rejects_unreviewed_or_tampered_submission(self):
        draft = self.client.get(self.url).context["draft"]
        for token in [draft, draft + "invalid", ""]:
            data = {"action": "submit", "draft": token, "accept_terms": "on", **self.fields}
            self.assertEqual(self.client.post(self.url, data).status_code, 400)
        self.assertFalse(Booking.objects.exists())

    def test_confirmation_needs_csrf_and_current_company_details(self):
        browser = Client(enforce_csrf_checks=True)
        browser.cookies = self.client.cookies.copy()
        form = browser.get(self.url)
        review = browser.post(self.url, {
            **self.fields, "action": "review", "draft": form.context["draft"],
            "csrfmiddlewaretoken": str(form.context["csrf_token"]),
        })
        data = {"action": "submit", "draft": review.context["draft"], "accept_terms": "on"}
        self.assertEqual(browser.post(self.url, data).status_code, 403)
        data["csrfmiddlewaretoken"] = str(review.context["csrf_token"])
        self.page.revision += 1
        self.page.save()
        response = browser.post(self.url, data)
        self.assertContains(response, "Check your choices and review again.")
        self.assertContains(response, "Glass bottles")
        self.assertFalse(Booking.objects.exists())

    def test_failed_timeline_write_rolls_back_and_allows_retry(self):
        data = self.submission()
        with patch("bookings.requests.BookingEvent.objects.create", side_effect=DatabaseError):
            response = self.client.post(self.url, data)
        self.assertContains(response, "Check your details and try again.")
        self.assertContains(response, self.fields["delivery_address"])
        self.assertFalse(Booking.objects.exists())
        data["draft"] = response.context["draft"]
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(BookingEvent.objects.count(), 1)
