from django.contrib import admin

from accounts.admin import platform_admin
from .models import CustomerAccount


@admin.register(CustomerAccount, site=platform_admin)
class CustomerAccountAdmin(admin.ModelAdmin):
    list_display = ("id", "email", "state")
    list_filter = ("state",)
    search_fields = ("=email", "=id")
    search_help_text = "Enter a customer ID or the full sign-in email."
    readonly_fields = ("id", "email")
    fieldsets = (
        ("Customer sign-in", {
            "fields": ("id", "email", "state"),
            "description": "Disabling sign-in ends all customer sessions. Existing bookings continue. "
                           "After reactivation the customer must sign in again.",
        }),
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def lookup_allowed(self, lookup, value, request=None):
        # Only allow the status filter, including for manually entered query parameters.
        return lookup == "state__exact"

    def get_queryset(self, request):
        return super().get_queryset(request).only("id", "email", "state", "session_version")

    def save_model(self, request, obj, form, change):
        if "state" in form.changed_data:
            obj.session_version += 1
            obj.save(update_fields=["state", "session_version"])

    def log_change(self, request, obj, message):
        if message:
            action = "Customer sign-in reactivated" if obj.is_active else "Customer sign-in disabled"
            return super().log_change(request, obj, action)
