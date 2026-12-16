from django.contrib.auth.views import LoginView, LogoutView
from django.urls import include, path

from accounts.admin import platform_admin
from accounts import activity, views
from operations import company_finance, explanations, reports, transactions

urlpatterns = [
    path("", views.staff_home, name="staff_home"),
    path("activity/", activity.history, name="activity_history"),
    path("", include("bookings.urls")),
    path("customers/", include("customers.urls")),
    path("vehicles/", include("vehicles.urls")),
    path("income/", include("operations.urls")),
    path("expenses/", include("operations.expense_urls")),
    path("mileage/", include("operations.mileage_urls")),
    path("reports/vehicles/", reports.vehicle_report, name="vehicle_report"),
    path("reports/transactions/", transactions.transaction_report, name="transaction_report"),
    path("reports/company/", company_finance.report, name="company_report"),
    path("reports/explain/", explanations.explain_change, name="explain_change"),
    path("company/transactions/add/", company_finance.entry, name="company_transaction_add"),
    path("company/transactions/<int:pk>/", company_finance.entry, name="company_transaction_edit"),
    path("employees/", include("employees.urls")),
    path("managers/", views.manage_managers, name="manage_managers"),
    path("managers/<int:manager_id>/reset-password/", views.reset_manager_password, name="reset_manager_password"),
    path("password/change/", views.change_staff_password, name="staff_password_change"),
    path("login/", LoginView.as_view(template_name="accounts/login.html"), name="staff_login"),
    path("logout/", LogoutView.as_view(), name="staff_logout"),
    path("admin/", platform_admin.urls),
]
