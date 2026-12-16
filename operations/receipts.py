from datetime import timedelta
from hashlib import sha256
from http.client import HTTPException
from time import monotonic
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from accounts.models import User, UserRole, record_admin_change
from employees.models import company_today
from employees.working_calendar import admin_company, finalized
from .forms import ExpenseForm, IncomeDateForm, ReceiptReviewForm
from .models import Receipt
from .receipt_scan import clean_image, duplicate_key, scan_image
from .views import operating_vehicles


def enabled(company):
    return company.is_active and company.receipt_ai_allowed and company.receipt_ai_enabled


def expire_drafts(company):
    cutoff = timezone.now() - timedelta(days=settings.RECEIPT_DRAFT_DAYS)
    Receipt.objects.filter(company=company, expense=None, uploaded_at__lt=cutoff).delete()


def can_view(user, receipt):
    if user.company_id != receipt.company_id or not user.company.is_active:
        return False
    if user.role == UserRole.COMPANY_ADMIN:
        return True
    if user.role != UserRole.MANAGER or (not receipt.expense_id and receipt.uploaded_by_id != user.pk):
        return False
    return operating_vehicles(user, receipt.day, Q()).filter(pk=receipt.vehicle_id).exists()


def get_receipt(user, pk):
    try:
        pk = UUID(str(pk))
    except ValueError:
        raise Http404
    receipt = get_object_or_404(Receipt, pk=pk, company_id=user.company_id, vehicle__company_id=user.company_id)
    if not can_view(user, receipt):
        raise Http404
    if not receipt.expense_id and receipt.uploaded_at < timezone.now() - timedelta(days=settings.RECEIPT_DRAFT_DAYS):
        raise Http404
    return receipt


def draft_url(receipt):
    return reverse("expenses:add", args=[receipt.vehicle_id, receipt.day], query={"receipt": receipt.pk})


def existing_receipt(request, receipt):
    if not can_view(request.user, receipt):
        messages.warning(request, "This image needs company admin review.")
        return redirect("expenses:list")
    if receipt.expense_id:
        messages.info(request, "This receipt already has a linked expense.")
        return redirect("expenses:receipt", pk=receipt.pk)
    return redirect(draft_url(receipt))


def reviewed_values(review, currency):
    data = review.cleaned_data
    values = {"vendor": data["vendor"], "number": data["number"].upper(),
              "date": str(data["date"] or ""), "currency": currency,
              "total": f'{data["total"]:.2f}' if data["total"] else ""}
    values["match_key"] = duplicate_key(values)
    return values


def possible_duplicate(receipt, reviewed=None):
    keys = {receipt.match_key}
    if reviewed:
        keys.add(duplicate_key(reviewed))
    keys.discard("")
    if not keys:
        return False
    matches = Receipt.objects.filter(Q(match_key__in=keys) | Q(reviewed_fields__match_key__in=list(keys)),
                                     company=receipt.company).exclude(pk=receipt.pk)
    return matches.order_by("uploaded_at").values_list("pk", flat=True).first()


def expense_page(request, vehicle, day, form, token, entry=None, reason="", receipt=None, review=None):
    if receipt and review is None:
        initial = receipt.facts if receipt.facts["currency"] == request.user.company.currency else {}
        review = ReceiptReviewForm(initial=initial)
    return render(request, "operations/expense_form.html", {
        "vehicle": vehicle, "day": day, "form": form, "entry": entry, "token": token, "reason": reason,
        "back_url": reverse("expenses:list", query={"date": day}),
        "scan_enabled": enabled(request.user.company), "limit": settings.RECEIPT_LIMIT_MB,
        "receipt": receipt, "review": review, "duplicate": receipt and possible_duplicate(receipt),
    })


def show_draft(request, receipt, values):
    facts = receipt.facts
    if facts["currency"] == request.user.company.currency:
        if not values.get("kind"):
            values["kind"] = facts["kind"]
        if not values.get("category") and values["kind"] == facts["kind"]:
            values["category"] = facts["category"]
        if not values.get("amount") and values["kind"] in ("road", "garage"):
            values["amount"] = facts["total"]
    return expense_page(request, receipt.vehicle, receipt.day, ExpenseForm(initial=values), receipt.pk, receipt=receipt)


def scan_vehicle(user, vehicle_id, day):
    if not enabled(user.company) or day > company_today(user.company) or finalized(user.company, day):
        raise PermissionDenied
    return get_object_or_404(operating_vehicles(user, day, Q()), pk=vehicle_id, is_archived=False)


@never_cache
@login_required
@require_POST
def scan(request, vehicle_id, day):
    user = request.user
    date_form = IncomeDateForm({"date": day})
    if not date_form.is_valid():
        return HttpResponseBadRequest("Enter a valid date.")
    day = date_form.cleaned_data["date"]
    vehicle = scan_vehicle(user, vehicle_id, day)
    values = {key: request.POST.get(key, "") for key in ExpenseForm.Meta.fields}

    def manual(message):
        messages.warning(request, message)
        return expense_page(request, vehicle, day, ExpenseForm(initial=values), uuid4())

    if request.POST.get("action") == "manual":
        return manual("Receipt detached. Check all amounts before saving manually.")
    try:
        if len(request.FILES.getlist("image")) != 1:
            raise ValidationError("Choose one receipt image.")
        image = clean_image(request.FILES["image"])
    except ValidationError as error:
        return manual(error.messages[0])

    expire_drafts(user.company)
    fingerprint = sha256(image).hexdigest()
    lookup = {"company": user.company, "fingerprint": fingerprint}
    previous = Receipt.objects.filter(**lookup).first()
    if previous:
        return existing_receipt(request, previous)
    if not settings.GROQ_API_KEY:
        return manual("Groq is not configured. Enter the expense manually.")

    start = monotonic()
    key = f"receipt:{user.company_id}:{timezone.now():%Y%m%d%H}"
    cache.add(key, 0, 3600)
    if cache.incr(key) > settings.RECEIPT_HOURLY_LIMIT:
        record_admin_change(user, "Receipt scan · limit", f"Vehicle {vehicle.pk} · {day}")
        return manual("Hourly scan limit reached. Enter the expense manually.")
    facts = None
    try:
        facts = scan_image(image)
        outcome = "generated" if facts else "unreadable"
    except (HTTPException, OSError):
        outcome = "unavailable"
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        outcome = "invalid"
    elapsed = round((monotonic() - start) * 1000)
    details = f"v1 · {settings.GROQ_VISION_MODEL} · {elapsed} ms"

    # Access may change while Groq is processing the image.
    with transaction.atomic():
        fresh = get_object_or_404(User.objects.select_related("company"), pk=user.pk, company=user.company,
                                  role=user.role, is_active=True)
        vehicle = scan_vehicle(fresh, vehicle_id, day)
        if not facts:
            record_admin_change(fresh, f"Receipt scan · {outcome}", f"Vehicle {vehicle.pk} · {day}", details)
            if outcome == "unreadable":
                return manual("Unable to read the receipt. Try another photo or enter the expense manually.")
            return manual("Groq could not complete this scan. Try again or enter the expense manually.")
        receipt, created = Receipt.objects.get_or_create(**lookup, defaults={
            "vehicle": vehicle, "day": day, "uploaded_by": fresh, "image": image,
            "facts": facts, "match_key": duplicate_key(facts),
        })
        if not created:
            return existing_receipt(request, receipt)
        record_admin_change(fresh, f"Receipt scan · {outcome}", str(receipt.pk), details)
    return show_draft(request, receipt, values)


@never_cache
@login_required
@require_GET
def evidence(request, pk):
    receipt = get_receipt(request.user, pk)
    if request.GET.get("image"):
        return HttpResponse(bytes(receipt.image), content_type="image/jpeg")
    if not receipt.expense_id:
        return redirect(draft_url(receipt))
    return render(request, "operations/evidence.html", {"receipt": receipt})


@login_required
@require_POST
@transaction.atomic
def settings_view(request):
    company = admin_company(request)
    if not company.receipt_ai_allowed or not company.is_active:
        raise PermissionDenied
    company.receipt_ai_enabled = request.POST.get("enabled") == "on"
    company.save(update_fields=["receipt_ai_enabled"])
    record_admin_change(request.user, "Receipt settings updated", company.name, str(company.receipt_ai_enabled))
    return redirect("expenses:list")


@login_required
@require_POST
def flag(request, pk):
    receipt = get_receipt(request.user, pk)
    record_admin_change(request.user, "Receipt flagged", str(receipt.pk))
    messages.success(request, "Receipt scan flagged for review.")
    return redirect("expenses:receipt", pk=pk)
