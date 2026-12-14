from django.urls import path

from . import attendance, compensation, leave, payroll, views, working_calendar

app_name = "employees"
urlpatterns = [
    path("", views.employee_list, name="list"),
    path("attendance/", attendance.sheet, name="attendance"),
    path("payroll/", payroll.preview, name="payroll"),
    path("payroll/finalize/", payroll.finalize, name="finalize_payroll"),
    path("payroll/<int:pk>/paid/", payroll.mark_paid, name="mark_paid"),
    path("leave/", leave.manage, name="leave"),
    path("leave/<int:pk>/edit/", leave.manage, name="edit_leave"),
    path("leave/<int:pk>/cancel/", leave.cancel, name="cancel_leave"),
    path("calendar/", working_calendar.calendar_page, name="calendar"),
    path("calendar/holidays/<int:pk>/remove/", working_calendar.remove_holiday, name="remove_holiday"),
    path("add/", views.add_employee, name="add"),
    path("<int:pk>/", views.edit_employee, name="edit"),
    path("<int:pk>/compensation/", compensation.overview, name="compensation"),
    path("<int:pk>/compensation/save/", compensation.save_plan, name="save_pay_plan"),
    path("<int:pk>/compensation/<int:plan_id>/cancel/", compensation.cancel_plan, name="cancel_pay_plan"),
    path("<int:pk>/deactivate/", views.deactivate_employee, name="deactivate"),
]
