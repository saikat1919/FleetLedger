from django.urls import path

from . import views

app_name = "vehicles"
urlpatterns = [
    path("", views.vehicle_list, name="list"),
    path("add/", views.vehicle_form, name="add"),
    path("<int:vehicle_id>/edit/", views.vehicle_form, name="edit"),
    path("<int:vehicle_id>/assignments/", views.assignments, name="assignments"),
    path("<int:vehicle_id>/assignments/manager/", views.change_assignment, {"role": "manager"}, name="assign_manager"),
    path("<int:vehicle_id>/assignments/driver/", views.change_assignment, {"role": "driver"}, name="assign_driver"),
    path("<int:vehicle_id>/archive/", views.set_archive_status, {"archived": True}, name="archive"),
    path("<int:vehicle_id>/restore/", views.set_archive_status, {"archived": False}, name="restore"),
]
