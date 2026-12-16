from django.contrib import admin
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from bookings.models import Booking
from .forms import CompanyCreationForm
from .models import AuditEvent, Company, User, UserRole

platform_admin = admin.AdminSite()
platform_admin.site_header = "FleetLedger Platform Administration"
platform_admin.site_title = "FleetLedger"
platform_admin.index_title = "Company Administration and Customer Access"


@admin.register(Company, site=platform_admin)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("name", "id", "currency", "time_zone", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name",)
    readonly_fields = ("id", "dispatch_usage", "profit_usage", "receipt_usage", "update_usage", "quote_usage")

    @admin.display(description="Quote comparisons")
    def quote_usage(self, obj):
        events = obj.audit_events
        checks = events.filter(action="Quote history checked").count()
        insufficient = events.filter(action="Quote history insufficient").count()
        attempts = events.filter(action__startswith="Quote AI · ")
        generated = attempts.filter(action="Quote AI · generated").count()
        flags = events.filter(action="Quote comparison flagged").count()
        return (f"{checks} comparable · {insufficient} insufficient · {generated} AI highlights · "
                f"{attempts.count() - generated} unavailable or stale · {flags} flagged")

    @admin.display(description="Customer update drafts")
    def update_usage(self, obj):
        events = obj.audit_events.filter(action__startswith="Update AI · ")
        generated = events.filter(action="Update AI · generated").count()
        approved = obj.audit_events.filter(action="Update draft published").count()
        flagged = obj.audit_events.filter(action="Update draft flagged").count()
        return f"{generated} generated · {events.count() - generated} fallback or stale · {approved} published · {flagged} flagged"

    @admin.display(description="Receipt scans")
    def receipt_usage(self, obj):
        events = obj.audit_events.filter(action__startswith="Receipt scan · ")
        linked = obj.audit_events.filter(action="Receipt linked").count()
        flags = obj.audit_events.filter(action="Receipt flagged").count()
        return f"{events.count()} attempts · {linked} linked · {flags} flagged"

    @admin.display(description="Profit AI usage")
    def profit_usage(self, obj):
        events = obj.audit_events.filter(action__startswith="Profit AI · ")
        successes = events.filter(action="Profit AI · generated").count()
        flags = obj.audit_events.filter(action="Profit explanation flagged").count()
        return f"{successes} generated · {events.count() - successes} unavailable or stale · {flags} flagged"

    @admin.display(description="Dispatch AI usage")
    def dispatch_usage(self, obj):
        events = obj.audit_events.filter(action__startswith="Dispatch AI · ")
        successes = events.filter(action="Dispatch AI · generated").count()
        reports = obj.audit_events.filter(action="Dispatch summary flagged").count()
        return f"{successes} generated · {events.count() - successes} unavailable or stale · {reports} flagged"

    def get_fields(self, request, obj=None):
        if obj is not None:
            return ("id", "name", "currency", "time_zone", "is_active", "dispatch_ai_allowed", "dispatch_usage",
                    "profit_ai_allowed", "profit_usage", "receipt_ai_allowed", "receipt_usage",
                    "update_ai_allowed", "update_usage", "quote_ai_allowed", "quote_usage")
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
        reactivated = change and "is_active" in form.changed_data and obj.is_active
        if reactivated:
            obj.reactivated_at = timezone.now()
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
            if reactivated:
                obj.bookings.filter(status__in=[Booking.Status.QUOTED, *Booking.SCHEDULED]).update(
                    recovery_pending=True, review_revision=F("review_revision") + 1,
                )
        elif form.has_changed():
            action = "Company settings updated"
        else:
            return
        AuditEvent.objects.create(company=obj, actor=request.user, action=action, target=obj.name)

    def has_delete_permission(self, request, obj=None):
        return False
