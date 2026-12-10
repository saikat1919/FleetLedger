from django.urls import path

from . import views

app_name = "vehicles"
urlpatterns = [
    path("", views.vehicle_list, name="list"),
    path("add/", views.vehicle_form, name="add"),
    path("<int:vehicle_id>/edit/", views.vehicle_form, name="edit"),
    path("<int:vehicle_id>/archive/", views.set_archive_status, {"archived": True}, name="archive"),
    path("<int:vehicle_id>/restore/", views.set_archive_status, {"archived": False}, name="restore"),
]
