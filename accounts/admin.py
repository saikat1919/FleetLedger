from django.contrib import admin
from django.db import transaction

from .forms import CompanyCreationForm
from .models import AuditEvent, Company, User, UserRole

platform_admin = admin.AdminSite()
platform_admin.site_header = "FleetLedger Platform Administration"
platform_admin.site_title = "FleetLedger"
platform_admin.index_title = "Company Administration"


@admin.register(Company, site=platform_admin)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("name", "id", "currency", "time_zone", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name",)
    readonly_fields = ("id",)

    def get_fields(self, request, obj=None):
        if obj is not None:
            return ("id", "name", "currency", "time_zone", "is_active")
        return (
            "name",
            "currency",
            "time_zone",
            "admin_username",
            "admin_password",
            "confirm_password",
        )

    def get_form(self, request, obj=None, **kwargs):
        if obj is None:
            kwargs["form"] = CompanyCreationForm
        return super().get_form(request, obj, **kwargs)

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change:
            User.objects.create_user(
                username=form.cleaned_data["admin_username"],
                password=form.cleaned_data["admin_password"],
                company=obj,
                role=UserRole.COMPANY_ADMIN,
            )
            action = "Company created"
        elif "is_active" in form.changed_data:
            action = "Company reactivated" if obj.is_active else "Company suspended"
        elif form.has_changed():
            action = "Company settings updated"
        else:
            return
        AuditEvent.objects.create(company=obj, actor=request.user, action=action, target=obj.name)

    def has_delete_permission(self, request, obj=None):
        return False
