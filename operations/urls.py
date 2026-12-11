from django.urls import path
from . import views

app_name = "operations"
urlpatterns = [
    path("", views.income, name="income"),
    path("<int:vehicle_id>/", views.save_income, name="save_income"),
]
