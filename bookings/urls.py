from django.urls import path

from . import changes, corrections, dispatch, incidents, payments, quote_review, quotes, replacements, requests, revenue, review, schedule, summary, update_drafts, views

app_name = "bookings"
urlpatterns = [
    path("booking-page/", views.page_settings, name="settings"),
    path("booking-schedule/", schedule.schedule, name="schedule"),
    path("booking-revenue/", revenue.revenue_queue, name="revenue"),
    path("booking-revenue/<slug:reference>/", revenue.reconcile, name="reconcile"),
    path("assigned-bookings/", summary.assigned_bookings, name="assigned"),
    path("dispatch-summary/", summary.dispatch_summary, name="dispatch_summary"),
    path("trips/<slug:reference>/progress/", dispatch.progress, name="progress"),
    path("trips/<slug:reference>/draft/", update_drafts.update_draft, name="update_draft"),
    path("trips/<slug:reference>/incidents/", incidents.incidents, name="incidents"),
    path("booking-schedule/blocks/<int:pk>/remove/", schedule.cancel_block, name="cancel_block"),
    path("booking-requests/", review.queue, name="queue"),
    path("booking-requests/<slug:reference>/", review.request_detail, name="review"),
    path("booking-requests/<slug:reference>/events/<int:pk>/correct/", corrections.correct_event, name="correct_event"),
    path("booking-requests/<slug:reference>/payments/", payments.manage_payments, name="manage_payments"),
    path("booking-requests/<slug:reference>/quote/", quotes.prepare_quote, name="quote"),
    path("booking-requests/<slug:reference>/comparisons/", quote_review.compare_quotes, name="compare_quotes"),
    path("booking-requests/<slug:reference>/propose/", quotes.prepare_quote, {"reschedule": True}, name="propose"),
    path("booking-requests/<slug:reference>/change/", changes.admin_change, name="admin_change"),
    path("booking-requests/<slug:reference>/replace/", replacements.replace, name="replace"),
    path("book/<slug:slug>/", views.public_page, name="public"),
    path("book/<slug:slug>/request/", requests.request_vehicle, name="request"),
    path("customers/bookings/<slug:reference>/", requests.detail, name="detail"),
    path("customers/bookings/<slug:reference>/checkout/", payments.checkout, name="checkout"),
    path("customers/payments/<slug:receipt>/", payments.payment_receipt, name="payment_receipt"),
    path("customers/bookings/<slug:reference>/change/", changes.customer_change, name="customer_change"),
    path("customers/bookings/<slug:reference>/quotes/<int:revision>/accept/", quotes.accept_quote,
         name="accept_quote"),
    path("customers/bookings/<slug:reference>/quotes/<int:revision>/decline/", quotes.decline_quote,
         name="decline_quote"),
]
