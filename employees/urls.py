from django.urls import path

from . import compensation, views

app_name = "employees"
urlpatterns = [
    path("", views.employee_list, name="list"),
    path("add/", views.add_employee, name="add"),
    path("<int:pk>/", views.edit_employee, name="edit"),
    path("<int:pk>/compensation/", compensation.overview, name="compensation"),
    path("<int:pk>/compensation/save/", compensation.save_plan, name="save_pay_plan"),
    path("<int:pk>/compensation/<int:plan_id>/cancel/", compensation.cancel_plan, name="cancel_pay_plan"),
    path("<int:pk>/deactivate/", views.deactivate_employee, name="deactivate"),
]
