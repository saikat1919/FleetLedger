from uuid import UUID, uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Prefetch, Q
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import Company, UserRole, record_admin_change
from employees.models import company_today
from vehicles.models import Vehicle
from . import receipts
from .forms import ExpenseForm, IncomeDateForm, ReceiptReviewForm
from .models import ClosedMonth, Expense, ExpenseChange, Receipt
from .views import operating_vehicles


def expense_vehicles(user, day):
    return operating_vehicles(user, day, Q(expenses__date=day))


@never_cache
@login_required
@require_GET
def expense_list(request):
    user = request.user
    if user.role == UserRole.PLATFORM_ADMIN:
        raise PermissionDenied
    today = company_today(user.company)
    form = IncomeDateForm(request.GET if "date" in request.GET else {"date": today})
    context = {"date_form": form}
    if form.is_valid():
        day = form.cleaned_data["date"]
        if day > today:
            form.add_error("date", "Choose today or an earlier date.")
        else:
            entries = Expense.objects.filter(date=day, removed=False).select_related("created_by", "receipt").defer(
                "receipt__image").order_by("pk")
            vehicles = expense_vehicles(user, day).order_by("vehicle_code").prefetch_related(
                Prefetch("expenses", queryset=entries, to_attr="day_expenses")
            )
            for vehicle in vehicles:
                vehicle.totals = {}
                for expense in vehicle.day_expenses:
                    currency = expense.currency
                    vehicle.totals[currency] = vehicle.totals.get(currency, 0) + expense.amount
            context.update(day=day, vehicles=vehicles, closed=ClosedMonth.objects.filter(
                company_id=user.company_id, month_start=day.replace(day=1)).exists())
            receipts.expire_drafts(user.company)
            if receipts.enabled(user.company) and not context["closed"]:
                drafts = Receipt.objects.filter(company=user.company, expense=None, day=day, vehicle__in=vehicles,
                                                vehicle__is_archived=False).defer("image").select_related("vehicle")
                if user.role == UserRole.MANAGER:
                    drafts = drafts.filter(uploaded_by=user)
                context["drafts"] = drafts
            if user.role == UserRole.COMPANY_ADMIN:
                context["changes"] = ExpenseChange.objects.filter(
                    expense__vehicle__company_id=user.company_id, expense__date=day,
                ).select_related("actor", "expense__vehicle", "expense__receipt").defer("expense__receipt__image").order_by("-pk")
    return render(request, "operations/expenses.html", context)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def expense_entry(request, vehicle_id, day, entry_id=None):
    user = request.user
    if user.role == UserRole.PLATFORM_ADMIN or (entry_id and user.role != UserRole.COMPANY_ADMIN):
        raise PermissionDenied
    date_form = IncomeDateForm({"date": day})
    if not date_form.is_valid():
        return HttpResponseBadRequest("Enter a valid date.")
    day = date_form.cleaned_data["date"]
    destination = reverse("expenses:list", query={"date": day.isoformat()})
    if day > company_today(user.company):
        return HttpResponseBadRequest("Choose today or an earlier date.")
    if request.method == "POST":
        Company.objects.select_for_update().get(pk=user.company_id)
        get_object_or_404(Vehicle.objects.select_for_update(), pk=vehicle_id, company_id=user.company_id)
    vehicle = get_object_or_404(expense_vehicles(user, day), pk=vehicle_id)
    if ClosedMonth.objects.filter(company_id=user.company_id, month_start=day.replace(day=1)).exists():
        messages.error(request, "This month is finalized.")
        return redirect(destination)
    if not entry_id and vehicle.is_archived:
        messages.error(request, "This vehicle is archived.")
        return redirect(destination)

    receipt = None
    review = None
    receipt_id = request.POST.get("receipt") if request.method == "POST" else request.GET.get("receipt")
    if receipt_id and not entry_id:
        receipt = receipts.get_receipt(user, receipt_id)
        if receipt.vehicle_id != vehicle.pk or receipt.day != day:
            raise Http404
        if receipt.expense_id:
            return redirect("expenses:receipt", pk=receipt.pk)
        if not receipts.enabled(user.company):
            raise PermissionDenied
        if request.method == "GET":
            return receipts.show_draft(request, receipt, {})
        review = ReceiptReviewForm(request.POST)

    entry = None
    before = None
    if entry_id:
        entry = get_object_or_404(Expense, pk=entry_id, vehicle=vehicle, date=day, removed=False)
        before = entry.audit_values()
    form = ExpenseForm(request.POST if request.method == "POST" else None, instance=entry)
    token = request.POST.get("submission_id", "") if request.method == "POST" else str(uuid4())
    reason = request.POST.get("reason", "").strip()
    if request.method == "POST":
        action = request.POST.get("action")
        if action not in (("correct", "remove") if entry_id else ("add",)):
            return HttpResponseBadRequest("Choose a valid action.")
        if receipt:
            if token != str(receipt.pk):
                return HttpResponseBadRequest("Reopen the receipt draft.")
            if not review.is_valid():
                form.add_error(None, "Check the receipt fields and confirm the expense.")
            else:
                reviewed = receipts.reviewed_values(review, user.company.currency)
                if receipts.possible_duplicate(receipt, reviewed):
                    if user.role != UserRole.COMPANY_ADMIN or not 1 <= len(reason) <= 250:
                        form.add_error(None, "Possible duplicate. A company admin must review it and enter a reason.")
                else:
                    reason = ""
        if entry_id and request.POST.get("revision") != str(entry.revision):
            messages.error(request, "This expense changed. Review the latest entry before editing it.")
            return redirect(destination)
        if entry_id and not (1 <= len(reason) <= 250):
            form.add_error(None, "Enter a reason of up to 250 characters.")
        elif action == "remove":
            entry.removed = True
            entry.save(update_fields=["removed"])
            ExpenseChange.objects.create(expense=entry, action=action, actor=user, reason=reason, before=before)
            messages.success(request, "Expense removed.")
            return redirect(destination)
        elif form.is_valid():
            expense = form.save(commit=False)
            if not entry_id:
                try:
                    expense.submission_id = UUID(token)
                except ValueError:
                    return HttpResponseBadRequest("Reopen the expense form and submit again.")
                if vehicle.expenses.filter(submission_id=expense.submission_id).exists():
                    return redirect(destination)
                expense.vehicle = vehicle
                expense.date = day
                expense.currency = user.company.currency
                expense.created_by = user
            fuel_exists = vehicle.expenses.filter(date=day, kind=Expense.Kind.FUEL, removed=False).exclude(pk=entry_id).exists()
            if expense.kind == Expense.Kind.FUEL and fuel_exists:
                form.add_error("kind", "A fuel expense already exists for this vehicle and day.")
            else:
                if entry_id:
                    expense.revision += 1
                expense.save()
                if receipt:
                    receipt.expense = expense
                    receipt.reviewed_fields = reviewed
                    receipt.reviewed_by = user
                    receipt.reviewed_at = timezone.now()
                    receipt.override_reason = reason
                    receipt.save(update_fields=["expense", "reviewed_fields", "reviewed_by", "reviewed_at", "override_reason"])
                    record_admin_change(user, "Receipt linked", str(receipt.pk), f"Expense {expense.pk}")
                ExpenseChange.objects.create(expense=expense, actor=user, action=action, before=before,
                                            after=expense.audit_values(), reason=reason if entry_id or receipt else "")
                messages.success(request, "Expense saved.")
                return redirect(destination)
    return receipts.expense_page(request, vehicle, day, form, token, entry, reason, receipt, review)
