from datetime import timedelta
from html import escape

from django.test import Client
from django.urls import reverse

from bookings.models import AvailabilityBlock, Booking, CompanyBookingProfile
from bookings.test_quotes import QuoteTestCase
from employees.models import Attendance, Leave


class CompanySearchTests(QuoteTestCase):
    def setUp(self):
        super().setUp()
        self.profile = CompanyBookingProfile.objects.create(
            company=self.company, slug="river", display_name="River Freight",
            service_areas="Dhaka, Savar", contact="info@example.com", is_published=True,
            vehicle_types=[{"name": "Covered van", "capacity": "2 tonnes"},
                           {"name": "Pickup", "capacity": "1,000 kg"}, {"name": "Truck"}],
        )
        self.url = reverse("customers:find_companies")
        self.public = reverse("bookings:public", args=["river"])
        self.request_url = reverse("bookings:request", args=["river"])
        self.browser = self.customer_browser()
        self.search = {
            "pickup_area": "Dhaka", "delivery_area": "Savar",
            "vehicle_type": "Covered van", "weight_kg": "1500", "pickup_date": self.start.date(),
        }

    def test_company_name_is_not_a_search_filter(self):
        response = self.browser.get(self.url, {**self.search, "name": "Old bookmark"})
        self.assertNotContains(response, 'name="name"')
        self.assertContains(response, "Find vehicles")
        self.assertContains(response, "River Freight")

    def test_dashboard_and_privacy(self):
        self.assertContains(self.browser.get(reverse("customers:my_bookings")), self.url)
        for client in [Client(), self.client]:
            self.assertRedirects(client.get(self.url), reverse("staff_login"), fetch_redirect_response=False)
        response = self.browser.get(self.url)
        self.assertContains(response, "River Freight")
        self.assertContains(response, self.request_url)
        self.assertNotContains(response, "Private driver")
        self.assertNotContains(response, "Private truck")
        self.assertNotContains(response, "ABC-123")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(self.browser.post(self.url).status_code, 405)

    def test_visibility_and_direction_are_managed_on_public_page(self):
        settings = reverse("bookings:settings")
        data = {
            "action": "publish", "revision": 0, "slug": "river", "display_name": "River Freight",
            "service_areas": "Dhaka, Savar", "pickup_areas": "Dhaka", "delivery_areas": "Savar",
            "contact": "info@example.com", "types-TOTAL_FORMS": 1, "types-INITIAL_FORMS": 1,
            "types-0-name": "Covered van", "types-0-capacity": "2 tonnes",
        }
        self.assertRedirects(self.client.post(settings, data), settings)
        hidden = self.browser.get(self.url)
        self.assertNotContains(hidden, "River Freight")
        self.assertNotContains(hidden, "Covered van")
        self.assertContains(self.browser.get(self.public), self.request_url)
        self.client.post(settings, {**data, "revision": 1, "show_in_search": "on"})
        self.assertContains(self.browser.get(self.url, self.search), "River Freight")
        self.assertNotContains(self.browser.get(self.url, {"pickup_area": "Savar"}), "River Freight")
        self.assertNotContains(self.browser.get(self.url, {"delivery_area": "Dhaka"}), "River Freight")
        self.company.is_active = False
        self.company.save()
        self.assertNotContains(self.browser.get(self.url), "River Freight")
        self.company.is_active = True
        self.company.save()
        self.profile.is_published = False
        self.profile.save()
        self.assertNotContains(self.browser.get(self.url), "River Freight")
        self.assertEqual(self.browser.get(self.request_url).status_code, 404)

    def test_weight_must_fit_the_selected_type(self):
        data = {"vehicle_type": "Pickup", "weight_kg": "1000"}
        self.assertContains(self.browser.get(self.url, data), "River Freight")
        self.assertContains(self.browser.get(self.url, {**data, "weight_kg": "1000.01"}), "No matching companies")
        self.assertContains(self.browser.get(self.url, {**data, "vehicle_type": "Truck"}), "No matching companies")
        for invalid in [{"weight_kg": 0}, {"pickup_date": "2000-01-01"}, {"vehicle_type": "Unknown"}]:
            self.assertTrue(self.browser.get(self.url, invalid).context["form"].errors)

    def test_search_through_profile_review_and_submission(self):
        results = self.browser.get(self.url, self.search)
        query = results.context["results"][0]["query"]
        url = self.request_url + "?" + query
        self.assertContains(results, escape(url))
        self.assertContains(self.browser.get(self.public + "?" + query), escape(url))
        page = self.browser.get(url)
        self.assertContains(page, 'value="Covered van" selected')
        self.assertContains(page, 'value="' + self.at_hour(9) + '"')
        fields = page.context["form"].initial
        self.assertEqual(fields["pickup_area"], "Dhaka")
        self.assertEqual(fields["delivery_area"], "Savar")
        self.assertEqual(fields["weight_kg"], "1500")
        self.assertEqual(fields["pickup_phone"], self.customer.phone)
        review = self.browser.post(url, {
            **fields, "draft": page.context["draft"], "action": "review", "pickup_address": "1 Lake Road",
            "delivery_address": "2 Park Road", "delivery_name": "Sam", "delivery_phone": "01811111111",
            "package_count": 2, "goods": "Books", "weight_kg": "1400",
        })
        self.assertTemplateUsed(review, "bookings/review.html")
        self.browser.post(url, {"action": "submit", "draft": review.context["draft"], "accept_terms": "on"})
        booking = Booking.objects.exclude(pk=self.booking.pk).get()
        self.assertEqual(booking.customer, self.customer)
        self.assertEqual(booking.company, self.company)
        self.assertEqual(booking.weight_kg, 1400)
        self.assertEqual(booking.status, Booking.Status.REQUESTED)
        self.assertFalse(booking.reservations.exists())

    def test_date_checks_crew_leave_blocks_and_reservations(self):
        day = self.start.replace(hour=0)
        self.client.post(self.issue, self.data)
        self.browser.post(reverse("bookings:accept_quote", args=[self.booking.reference, 1]))
        self.assertTrue(self.booking.reservations.exists())
        block = AvailabilityBlock.objects.create(
            company=self.company, vehicle=self.vehicle, starts_at=day, ends_at=self.start + timedelta(hours=1),
            created_by=self.admin, reason="Maintenance",
        )
        result = self.browser.get(self.url, self.search)
        self.assertIn("15%3A30", result.context["results"][0]["query"])
        block.ends_at = day + timedelta(days=1)
        block.save()
        self.assertContains(self.browser.get(self.url, self.search), "No matching companies")
        self.assertContains(self.browser.get(self.url), "River Freight")
        block.cancelled_at = self.start
        block.save()
        Leave.objects.create(employee=self.driver, leave_type=Attendance.Status.PAID_LEAVE,
                             start_date=day.date(), end_date=day.date(), approved_by=self.admin)
        self.assertContains(self.browser.get(self.url, self.search), "No matching companies")
        self.vehicle.is_archived = True
        self.vehicle.save()
        data = {**self.search, "pickup_date": day.date() + timedelta(days=1)}
        self.assertContains(self.browser.get(self.url, data), "No matching companies")
