from django.urls import path

from . import mileage_views

app_name = "mileage"
urlpatterns = [
    path("", mileage_views.mileage, name="list"),
    path("<int:vehicle_id>/", mileage_views.save_mileage, name="save"),
]
