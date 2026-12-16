from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from bookings.models import Booking
from .forms import ManagerCreationForm, StaffPasswordChangeForm
from .models import User, UserRole, record_admin_change
from .dashboard import dashboard_context


@never_cache
@login_required
def staff_home(request):
    if request.user.role == UserRole.PLATFORM_ADMIN:
        return redirect("admin:index")
    context = dashboard_context(request.user, request.GET)
    if request.user.role == UserRole.COMPANY_ADMIN:
        context["recovery_count"] = request.user.company.bookings.filter(
            recovery_pending=True, status__in=Booking.ACTIVE_BOOKINGS,
        ).count()
    return render(request, "accounts/home.html", context)


def company_managers(user):
    if user.role != UserRole.COMPANY_ADMIN:
        raise PermissionDenied
    return User.objects.filter(company_id=user.company_id, role=UserRole.MANAGER)


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def manage_managers(request):
    managers = company_managers(request.user)
    manager = User(company_id=request.user.company_id, role=UserRole.MANAGER, must_change_password=True)
    form = ManagerCreationForm(request.POST if request.method == "POST" else None, instance=manager)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                form.save()
                record_admin_change(request.user, "Manager account created", manager.username)
        except IntegrityError:
            if not User.objects.filter(username=manager.username).exists():
                raise
            form.add_error("username", "This username is already in use.")
        else:
            messages.success(request, "Manager account created.")
            return redirect("manage_managers")
    return render(request, "accounts/managers.html", {"managers": managers.order_by("username"), "form": form})


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def reset_manager_password(request, manager_id):
    manager = get_object_or_404(company_managers(request.user), pk=manager_id, is_active=True)
    form = SetPasswordForm(manager, request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        form.save(commit=False)
        manager.must_change_password = True
        with transaction.atomic():
            manager.save(update_fields=["password", "must_change_password"])
            record_admin_change(request.user, "Temporary password set", manager.username)
        messages.success(request, f"Temporary password set for {manager.username}.")
        return redirect("manage_managers")
    return render(request, "accounts/reset_password.html", {"form": form, "manager": manager})


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def change_staff_password(request):
    user = request.user
    form = StaffPasswordChangeForm(user, request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        previous_hash = user.password
        form.save(commit=False)
        # A concurrent admin reset takes precedence over an older change request.
        with transaction.atomic():
            updated = User.objects.filter(pk=user.pk, password=previous_hash).update(
                password=user.password, must_change_password=False
            )
            if updated and user.company_id:
                record_admin_change(user, "Password changed", user.username)
        if updated:
            update_session_auth_hash(request, user)
            messages.success(request, "Your password has been changed.")
            return redirect("staff_home")
        form.add_error(None, "Your credentials changed. Sign in again.")
    return render(request, "accounts/change_password.html", {"form": form})
