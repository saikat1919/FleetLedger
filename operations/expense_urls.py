from django.urls import path

from . import expenses

app_name = "expenses"
urlpatterns = [
    path("", expenses.expense_list, name="list"),
    path("<int:vehicle_id>/<str:day>/add/", expenses.expense_entry, name="add"),
    path("<int:vehicle_id>/<str:day>/<int:entry_id>/", expenses.expense_entry, name="edit"),
]
