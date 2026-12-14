from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .forms import PayPlanForm
from .models import company_today
from .views import company_employees
from .working_calendar import admin_company, finalized


def compensation_page(request, employee, form):
    today = company_today(employee.company)
    plans = employee.pay_plans.select_related("created_by", "cancelled_by").order_by("-effective_from", "-pk")
    pending = plans.filter(cancelled_at__isnull=True, effective_from__gt=today).first()
    current = employee.compensation_on(employee.deactivation_date or today)
    effective_from = next_effective_date(employee, today)
    return render(request, "employees/compensation.html", {
        "employee": employee, "current": current, "pending": pending, "plans": plans,
        "form": form, "effective_from": effective_from,
    })


def next_effective_date(employee, today):
    if not employee.pay_plans.filter(cancelled_at__isnull=True).exists():
        return employee.joining_date
    return (today.replace(day=28) + timedelta(days=4)).replace(day=1)


@never_cache
@login_required
@require_GET
def overview(request, pk):
    employee = get_object_or_404(company_employees(request.user), pk=pk)
    return compensation_page(request, employee, PayPlanForm())


@never_cache
@login_required
@require_POST
@transaction.atomic
def save_plan(request, pk):
    company = admin_company(request)
    employee = get_object_or_404(company_employees(request.user).select_for_update(), pk=pk)
    today = company_today(employee.company)
    effective_from = next_effective_date(employee, today)
    if finalized(company, effective_from):
        messages.error(request, "The effective month is finalized.")
        return redirect("employees:compensation", pk=pk)
    if employee.deactivation_date and effective_from > employee.deactivation_date:
        messages.error(request, "This employee is inactive.")
        return redirect("employees:compensation", pk=pk)
    if employee.pay_plans.filter(cancelled_at__isnull=True, effective_from__gt=today).exists():
        messages.error(request, "Compensation setup is unavailable. Review the employee’s current and scheduled terms.")
        return redirect("employees:compensation", pk=pk)
    if request.POST.get("effective_from") != effective_from.isoformat():
        messages.error(request, "The effective date has changed. Review the date before saving.")
        return redirect("employees:compensation", pk=pk)

    form = PayPlanForm(request.POST)
    if not form.is_valid():
        return compensation_page(request, employee, form)
    employee.pay_plans.create(
        effective_from=effective_from, created_by=request.user, currency=employee.company.currency,
        **form.cleaned_data,
    )
    messages.success(request, "Compensation terms saved.")
    return redirect("employees:compensation", pk=pk)


@login_required
@require_POST
@transaction.atomic
def cancel_plan(request, pk, plan_id):
    employee = get_object_or_404(company_employees(request.user).select_for_update(), pk=pk)
    plan = get_object_or_404(employee.pay_plans, pk=plan_id)
    if plan.cancelled_at is None and plan.effective_from > company_today(employee.company):
        plan.cancelled_at = timezone.now()
        plan.cancelled_by = request.user
        plan.save(update_fields=["cancelled_at", "cancelled_by"])
        messages.success(request, "Scheduled change cancelled.")
    return redirect("employees:compensation", pk=pk)
