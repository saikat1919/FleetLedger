from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.models import AuditEvent, User, UserRole, record_admin_change
from employees.models import company_today
from employees.working_calendar import admin_company
from . import profit_ai
from .profit_analysis import compare_profit
from .profit_forms import ComparisonForm, report_defaults


@transaction.atomic
def save_settings(request):
    company = admin_company(request)
    if not company.is_active or not company.profit_ai_allowed:
        raise PermissionDenied
    company.profit_ai_enabled = request.POST.get("enabled") == "on"
    company.save(update_fields=["profit_ai_enabled"])
    record_admin_change(request.user, "Profit settings updated", company.name, f"Groq AI {company.profit_ai_enabled}")
    messages.success(request, "Profit explanation settings saved.")
    return redirect(request.get_full_path())


def current_report(user, data):
    today = company_today(user.company)
    form = ComparisonForm(data, company=user.company, today=today)
    if not form.is_valid():
        return form, None
    report = compare_profit(user, form.cleaned_data["vehicle"], form.cleaned_data["ranges"], today)
    return form, report


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def explain_change(request):
    user = request.user
    if user.role != UserRole.COMPANY_ADMIN or not user.company.is_active:
        raise PermissionDenied
    action = request.POST.get("action")
    if action == "settings":
        return save_settings(request)
    if action == "flag":
        pk = request.POST.get("result", "")
        if not pk.isdecimal() or len(pk) > 18:
            return HttpResponseBadRequest("Choose an explanation to flag.")
        result = get_object_or_404(AuditEvent, pk=pk, actor=user, company=user.company, action="Profit AI · generated")
        record_admin_change(user, "Profit explanation flagged", f"Result {result.pk}")
        messages.success(request, "Explanation flagged for review.")
        return redirect("explain_change")

    outcome = None
    report = None
    if request.method == "GET":
        today = company_today(user.company)
        form = ComparisonForm(company=user.company, today=today, initial=report_defaults(request.GET, today))
    elif action in ("compare", "generate"):
        form, report = current_report(user, request.POST)
    else:
        return HttpResponseBadRequest("Choose a comparison action.")

    if report and action == "generate":
        selected, outcome, elapsed = profit_ai.generate(user.company, report["comparisons"])
        if outcome != "off":
            # Permissions and ledger entries can change during a network request.
            user = get_object_or_404(User.objects.select_related("company"), pk=user.pk, company=user.company,
                                     role=UserRole.COMPANY_ADMIN, is_active=True, company__is_active=True)
            form, latest = current_report(user, request.POST)
            if latest != report or not profit_ai.enabled(user.company):
                outcome = "stale"
            event = profit_ai.record_result(user, report, outcome, elapsed)
            report = latest
            if outcome == "generated":
                report["result"] = event.pk
                for code, rows in selected.items():
                    report["comparisons"][code]["highlights"] = rows

    can_generate = report and profit_ai.enabled(user.company) and any(
        len(item["changed"]) > 1 for item in report["comparisons"].values()
    )
    return render(request, "operations/explain_change.html", {
        "form": form, "company": user.company, "report": report, "outcome": outcome, "can_generate": can_generate,
    })
