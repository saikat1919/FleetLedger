from django.urls import path

from . import quotes, requests, review, views

app_name = "bookings"
urlpatterns = [
    path("booking-page/", views.page_settings, name="settings"),
    path("booking-requests/", review.queue, name="queue"),
    path("booking-requests/<slug:reference>/", review.request_detail, name="review"),
    path("booking-requests/<slug:reference>/quote/", quotes.prepare_quote, name="quote"),
    path("book/<slug:slug>/", views.public_page, name="public"),
    path("book/<slug:slug>/request/", requests.request_vehicle, name="request"),
    path("customers/bookings/<slug:reference>/", requests.detail, name="detail"),
    path("customers/bookings/<slug:reference>/quotes/<int:revision>/decline/", quotes.decline_quote,
         name="decline_quote"),
]
