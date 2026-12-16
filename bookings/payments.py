from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import record_admin_change
from customers.sessions import current_customer
from employees.working_calendar import admin_company
from .models import Booking, MockPayment


class CheckoutForm(forms.Form):
    method = forms.ChoiceField(
        label="Demo payment method", widget=forms.RadioSelect,
        choices=[("card", "Card"), ("wallet", "Mobile wallet"), ("transfer", "Bank transfer")],
    )


class CollectionForm(forms.Form):
    method = forms.ChoiceField(label="Demo payment method",
                               choices=[("cash", "Cash"), ("transfer", "Bank transfer"), ("other", "Other")])
    paid_at = forms.DateTimeField(label="Simulated payment time (leave blank for now)", required=False,
                                  widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))

    def clean_paid_at(self):
        now = timezone.now()
        paid_at = self.cleaned_data["paid_at"] or now
        if paid_at > now:
            raise forms.ValidationError("Choose a time no later than now.")
        return paid_at


class ReversalForm(forms.Form):
    reason = forms.CharField(label="Reason for reversal (staff only)", max_length=200,
                             widget=forms.Textarea(attrs={"rows": 3}))


def delivered_booking(bookings, reference):
    booking = get_object_or_404(bookings.select_for_update().prefetch_related("quotes"), reference=reference,
                                status=Booking.Status.DELIVERED, delivery__isnull=False)
    if not booking.agreed_quote:
        raise Http404
    return booking


def payment_event(booking, payment, label, admin=None):
    booking.review_revision += 1
    booking.save(update_fields=["review_revision"])
    booking.events.create(
        kind="mock_payment", actor=admin,
        message=f"{label} · {payment.amount:.2f} {payment.currency} · {payment.reference}",
    )
    if admin:
        record_admin_change(admin, label, booking.reference, payment.reference + " " + payment.reversal_reason)


def record_payment(booking, data, customer=None, admin=None):
    # The accepted quote is the only source for the total, even on a simulated payment.
    quote = booking.agreed_quote
    payment = booking.payments.create(
        amount=quote.amount, currency=quote.currency, method=data["method"],
        paid_at=data.get("paid_at") or timezone.now(), customer=customer, recorded_by=admin,
    )
    payment_event(booking, payment, "Mock payment confirmed", admin)
    return payment


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def checkout(request, reference):
    customer = current_customer(request)
    if not customer:
        return redirect("customers:login")
    booking = delivered_booking(customer.bookings, reference)
    if not booking.company.is_active:
        raise PermissionDenied
    payment = booking.active_payment
    if payment:
        return redirect("bookings:payment_receipt", receipt=payment.reference)

    form = CheckoutForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if request.POST.get("revision") != str(booking.review_revision):
            messages.warning(request, "The booking changed. Review the current amount before paying.")
            return redirect("bookings:checkout", reference=reference)
        if form.is_valid():
            action = request.POST.get("action")
            if action == "confirm":
                payment = record_payment(booking, form.cleaned_data, customer=customer)
                return redirect("bookings:payment_receipt", receipt=payment.reference)
            if action == "decline":
                form.add_error(None, "Mock payment declined. No payment was recorded. You can try again.")
            else:
                return HttpResponseBadRequest("Choose a demo payment action.")
    return render(request, "bookings/checkout.html", {
        "customer": customer, "booking": booking, "quote": booking.agreed_quote, "form": form,
    })


@never_cache
@require_GET
def payment_receipt(request, receipt):
    customer = current_customer(request)
    if not customer:
        return redirect("customers:login")
    payment = get_object_or_404(MockPayment.objects.select_related("booking"), reference=receipt,
                                booking__customer=customer, booking__status=Booking.Status.DELIVERED)
    return render(request, "bookings/payment_receipt.html", {
        "customer": customer, "booking": payment.booking, "payment": payment,
    })


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def manage_payments(request, reference):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    booking = delivered_booking(company.bookings, reference)
    payment = booking.active_payment
    with timezone.override(booking.time_zone):
        data = request.POST if request.method == "POST" else None
        form = ReversalForm(data) if payment else CollectionForm(data)
        if request.method == "POST":
            action = request.POST.get("action")
            if request.POST.get("revision") != str(booking.review_revision):
                messages.warning(request, "The booking changed. Check the current payment status.")
                return redirect("bookings:manage_payments", reference=reference)
            if payment and (action != "reverse" or request.POST.get("receipt") != payment.reference):
                return HttpResponseBadRequest("Select the current mock payment to reverse.")
            if not payment and action != "record":
                return HttpResponseBadRequest("There is no active mock payment.")
            if form.is_valid():
                if payment:
                    payment.reversed_by = request.user
                    payment.reversed_at = timezone.now()
                    payment.reversal_reason = form.cleaned_data["reason"]
                    payment.save(update_fields=["reversed_at", "reversed_by", "reversal_reason"])
                    payment_event(booking, payment, "Mock payment reversed", request.user)
                    messages.success(request, "Mock payment reversed. You can now record a replacement.")
                else:
                    record_payment(booking, form.cleaned_data, admin=request.user)
                    messages.success(request, "Mock payment confirmed.")
                return redirect("bookings:manage_payments", reference=reference)
        return render(request, "bookings/manage_payments.html", {
            "booking": booking, "payment": payment, "quote": booking.agreed_quote, "form": form,
            "history": booking.payments.select_related("recorded_by", "reversed_by"),
        })
