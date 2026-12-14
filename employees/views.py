from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import User, UserRole, record_admin_change
from operations.models import ClosedMonth
from .forms import EmployeeContactForm, EmployeeCreationForm
from .models import Employee, company_today
from .working_calendar import admin_company


def company_employees(user):
    if user.role != UserRole.COMPANY_ADMIN:
        raise PermissionDenied
    return Employee.objects.filter(company_id=user.company_id)


@never_cache
@login_required
@require_GET
def employee_list(request):
    inactive = request.GET.get("status") == "inactive"
    employees = company_employees(request.user).filter(deactivation_date__isnull=not inactive)
    return render(request, "employees/list.html", {
        "employees": employees.order_by("name", "employee_code"), "inactive": inactive,
    })


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def add_employee(request):
    employees = company_employees(request.user)
    employee = Employee(company=request.user.company)
    form = EmployeeCreationForm(request.POST if request.method == "POST" else None, instance=employee)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                company = admin_company(request)
                first_month = employee.joining_date.replace(day=1)
                if ClosedMonth.objects.filter(company=company, month_start__gte=first_month).exists():
                    form.add_error("joining_date", "This joining date would change attendance in a finalized month.")
                    return render(request, "employees/form.html", {"form": form, "employee": employee})
                form.save()
                record_admin_change(request.user, "Employee added", employee.employee_code)
        except IntegrityError:
            if employees.filter(employee_code__iexact=employee.employee_code).exists():
                form.add_error("employee_code", "This employee ID is already in use in your company.")
            elif employee.manager_account_id and employees.filter(manager_account_id=employee.manager_account_id).exists():
                form.add_error("manager_account", "This account is already linked to an employee.")
            else:
                raise
        else:
            messages.success(request, "Employee added.")
            return redirect("employees:list")
    return render(request, "employees/form.html", {"form": form, "employee": employee})


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def edit_employee(request, pk):
    employee = get_object_or_404(company_employees(request.user), pk=pk)
    form = EmployeeContactForm(request.POST if request.method == "POST" else None, instance=employee)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            employee.save(update_fields=form.Meta.fields)
            if form.has_changed():
                record_admin_change(request.user, "Employee updated", employee.employee_code,
                                    ", ".join(form.changed_data))
        messages.success(request, "Contact details updated.")
        return redirect("employees:edit", pk=pk)
    return render(request, "employees/form.html", {"form": form, "employee": employee})


@login_required
@require_POST
@transaction.atomic
def deactivate_employee(request, pk):
    employees = company_employees(request.user)
    employee = get_object_or_404(employees.select_for_update(), pk=pk)
    today = company_today(request.user.company)
    changed = employees.filter(pk=pk, deactivation_date__isnull=True).update(deactivation_date=today)
    if changed:
        record_admin_change(request.user, "Employee deactivated", employee.employee_code)
    employee.pay_plans.filter(cancelled_at__isnull=True, effective_from__gt=today).update(
        cancelled_at=timezone.now(), cancelled_by=request.user
    )
    employee.leaves.filter(cancelled_at__isnull=True, start_date__gt=today).update(
        cancelled_at=timezone.now(), cancelled_by=request.user
    )
    employee.vehicle_assignments.filter(ended_at__isnull=True).update(ended_at=timezone.now(), ended_by=request.user)
    if employee.manager_account_id:
        User.objects.filter(pk=employee.manager_account_id, company_id=employee.company_id).update(is_active=False)
    messages.success(request, f"{employee.name} is inactive.")
    return redirect("employees:list")
