from django.contrib.auth.views import LoginView, LogoutView
from django.urls import include, path

from accounts.admin import platform_admin
from accounts import views

urlpatterns = [
    path("", views.staff_home, name="staff_home"),
    path("vehicles/", include("vehicles.urls")),
    path("income/", include("operations.urls")),
    path("expenses/", include("operations.expense_urls")),
    path("employees/", include("employees.urls")),
    path("managers/", views.manage_managers, name="manage_managers"),
    path("managers/<int:manager_id>/reset-password/", views.reset_manager_password, name="reset_manager_password"),
    path("password/change/", views.change_staff_password, name="staff_password_change"),
    path("login/", LoginView.as_view(template_name="accounts/login.html"), name="staff_login"),
    path("logout/", LogoutView.as_view(), name="staff_logout"),
    path("admin/", platform_admin.urls),
]
