from datetime import timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import Company, UserRole, record_admin_change
from operations.models import ClosedMonth
from .forms import CompanyHolidayForm, WeeklyScheduleForm
from .models import company_today


class CalendarDateForm(forms.Form):
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))


def schedule_on(company, day):
    return company.weekly_schedules.filter(effective_from__lte=day).order_by("-effective_from").first()


def calendar_day(company, day, include_holiday_name=True):
    holiday = company.holidays.filter(date=day).first()
    if holiday:
        return f"Company Holiday ({holiday.name})" if include_holiday_name else "Company Holiday"
    return scheduled_day(day, schedule_on(company, day))


def scheduled_day(day, schedule):
    if schedule is None:
        return "Schedule not configured"
    if day.weekday() in schedule.working_days:
        return "Working day"
    return "Day Off"


def count_working_days(start, end, schedules, holidays):
    # Work backwards from the newest schedule to the one active on the start date.
    if end < start:
        return 0
    total = 0
    for schedule in schedules:
        if schedule.effective_from > end:
            continue
        first = max(start, schedule.effective_from)
        weeks, extra_days = divmod((end - first).days + 1, 7)
        total += weeks * len(schedule.working_days)
        for offset in range(extra_days):
            if (first.weekday() + offset) % 7 in schedule.working_days:
                total += 1
        for holiday in holidays:
            if first <= holiday <= end and holiday.weekday() in schedule.working_days:
                total -= 1
        if first == start:
            break
        end = first - timedelta(days=1)
    return total


def admin_company(request):
    if request.user.role != UserRole.COMPANY_ADMIN:
        raise PermissionDenied
    if request.method == "POST":
        return Company.objects.select_for_update().get(pk=request.user.company_id)
    return request.user.company


def finalized(company, day):
    return ClosedMonth.objects.filter(company=company, month_start=day.replace(day=1)).exists()


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def calendar_page(request):
    company = admin_company(request)
    today = company_today(company)
    current = schedule_on(company, today)
    effective = today + timedelta(days=1) if current else today
    scheduled = company.weekly_schedules.filter(effective_from=effective).first()
    displayed = scheduled or current
    weekly_form = WeeklyScheduleForm(initial={"working_days": displayed.working_days if displayed else []})
    holiday_form = CompanyHolidayForm()

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "schedule":
            weekly_form = WeeklyScheduleForm(request.POST)
            if weekly_form.is_valid():
                if request.POST.get("effective_from") != effective.isoformat():
                    weekly_form.add_error(None, "The effective date changed. Review it before saving.")
                elif finalized(company, effective):
                    weekly_form.add_error(None, "This month is finalized.")
                else:
                    days = sorted(set(weekly_form.cleaned_data["working_days"]))
                    if current and days == current.working_days:
                        if scheduled:
                            scheduled.delete()
                            record_admin_change(request.user, "Scheduled working days cancelled", str(effective))
                    elif not scheduled or days != scheduled.working_days:
                        schedule, _ = company.weekly_schedules.update_or_create(
                            effective_from=effective, defaults={"working_days": days}
                        )
                        record_admin_change(request.user, "Working days set", str(effective), schedule.weekday_names)
                    messages.success(request, "Working days saved.")
                    return redirect("employees:calendar")
        elif action == "holiday":
            holiday_form = CompanyHolidayForm(request.POST)
            if holiday_form.is_valid():
                day = holiday_form.cleaned_data["date"]
                if day < today or finalized(company, day):
                    holiday_form.add_error("date", "Choose today or a future date in an open month.")
                elif company.holidays.filter(date=day).exists():
                    holiday_form.add_error("date", "A holiday already exists on this date.")
                else:
                    company.holidays.create(**holiday_form.cleaned_data)
                    record_admin_change(request.user, "Holiday added", str(day))
                    messages.success(request, "Holiday added.")
                    return redirect("employees:calendar")
        else:
            return HttpResponseBadRequest("Choose a calendar action.")

    date_form = CalendarDateForm(request.GET if "date" in request.GET else {"date": today}, auto_id="lookup_%s")
    status = calendar_day(company, date_form.cleaned_data["date"]) if date_form.is_valid() else None
    return render(request, "employees/calendar.html", {
        "today": today, "date_form": date_form, "status": status, "effective": effective,
        "weekly_form": weekly_form, "holiday_form": holiday_form,
        "schedules": company.weekly_schedules.order_by("-effective_from"),
        "holidays": company.holidays.order_by("date"),
    })


@login_required
@require_POST
@transaction.atomic
def remove_holiday(request, pk):
    company = admin_company(request)
    holiday = get_object_or_404(company.holidays, pk=pk)
    if holiday.date < company_today(company) or finalized(company, holiday.date):
        messages.error(request, "This holiday is part of the calendar history.")
    else:
        record_admin_change(request.user, "Holiday removed", str(holiday.date))
        holiday.delete()
        messages.success(request, "Holiday removed.")
    return redirect("employees:calendar")
