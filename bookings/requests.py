import uuid

from django.core import signing
from django.db import DatabaseError, transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from customers.sessions import current_customer
from customers.terms import TERMS_VERSION
from .changes import RescheduleForm
from .models import BookingEvent, CompanyBookingProfile
from .quotes import expire_quotes
from .request_forms import BookingRequestForm, ConfirmRequestForm


@transaction.atomic
def save_request(form, customer, page, submission_id):
    booking = form.save(commit=False)
    booking.customer = customer
    booking.company = page.company
    booking.company_name = page.display_name
    booking.company_contact = page.contact
    booking.time_zone = page.company.time_zone
    booking.terms_version = TERMS_VERSION
    booking.submission_id = submission_id
    booking.save()
    BookingEvent.objects.create(booking=booking, message="Request received. Awaiting company review.")
    return redirect("bookings:detail", reference=booking.reference)


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def request_vehicle(request, slug):
    customer = current_customer(request)
    if not customer:
        return redirect(reverse("staff_login", query={"company": slug, "request_vehicle": 1}))

    # One form has one submission ID, even when reviewed or submitted twice.
    draft = {"id": uuid.uuid4().hex, "customer": customer.pk, "slug": slug}
    action = request.POST.get("action")
    if request.method == "POST":
        try:
            draft = signing.loads(request.POST.get("draft", ""), salt="booking-request")
        except signing.BadSignature:
            return HttpResponseBadRequest("Reopen the company page and start a new request.")
        if draft["customer"] != customer.pk or draft["slug"] != slug:
            return HttpResponseBadRequest("This request belongs to another account or company.")
        existing = customer.bookings.filter(submission_id=draft["id"]).first()
        if existing:
            return redirect("bookings:detail", reference=existing.reference)

    page = CompanyBookingProfile.objects.select_related("company").filter(
        slug=slug, is_published=True, company__is_active=True,
    ).first()
    if not page or not page.vehicle_types:
        return render(request, "bookings/unavailable.html", status=404)
    if request.method == "POST" and draft["company"] != page.company_id:
        return render(request, "bookings/unavailable.html", status=404)
    draft["company"] = page.company_id
    with timezone.override(page.company.time_zone):
        return shipment_form(request, customer, page, draft, action)


def shipment_form(request, customer, page, draft, action):
    data = None
    if request.method == "POST":
        if action == "review":
            data = request.POST
        elif action in ("edit", "submit") and "fields" in draft:
            # Confirm only the values shown on the signed review page.
            data = draft["fields"]
        else:
            return HttpResponseBadRequest("Review your shipment before submitting.")

    initial = {"pickup_name": customer.full_name, "pickup_phone": customer.phone}
    if request.method == "GET":
        # Search suggestions are editable. The normal request form validates the final values.
        for field in ("pickup_area", "delivery_area", "weight_kg", "pickup_start", "pickup_end", "vehicle_type"):
            if request.GET.get(field):
                initial[field] = request.GET[field]
    form = BookingRequestForm(page, data, initial=initial)
    template = "bookings/request.html"
    confirmation = ConfirmRequestForm(request.POST if action == "submit" else None)
    if action in ("review", "submit") and form.is_valid():
        if action == "review":
            draft["fields"] = {name: data.get(name, "") for name in form.fields}
            draft["revision"] = page.revision
            draft["time_zone"] = page.company.time_zone
            draft["terms"] = TERMS_VERSION
            template = "bookings/review.html"
        elif (draft["revision"] != page.revision or draft["time_zone"] != page.company.time_zone
              or draft["terms"] != TERMS_VERSION):
            form.add_error(None, "The booking details have changed. Check your choices and review again.")
        else:
            template = "bookings/review.html"
            if confirmation.is_valid():
                try:
                    return save_request(form, customer, page, draft["id"])
                except DatabaseError:
                    confirmation.add_error(None, "We couldn’t save your request. Check your details and try again.")

    if template == "bookings/request.html":
        draft.pop("fields", None)
    return render(request, template, {
        "customer": customer, "page": page, "form": form, "confirmation": confirmation, "terms_version": TERMS_VERSION,
        "draft": signing.dumps(draft, salt="booking-request"), "booking": form.instance,
    })


@never_cache
@require_GET
def detail(request, reference):
    customer = current_customer(request)
    if not customer:
        return redirect("staff_login")
    expire_quotes(customer.bookings.all())
    bookings = customer.bookings.filter(reference=reference)
    booking = get_object_or_404(bookings.select_related("company").prefetch_related("quotes", "changes", "events", "payments"))
    return render(request, "bookings/detail.html", {
        "customer": customer, "booking": booking, "reschedule_form": RescheduleForm(),
    })
