from django.urls import path

from . import expenses, receipts

app_name = "expenses"
urlpatterns = [
    path("", expenses.expense_list, name="list"),
    path("receipt-settings/", receipts.settings_view, name="receipt_settings"),
    path("receipt/<uuid:pk>/", receipts.evidence, name="receipt"),
    path("receipt/<uuid:pk>/flag/", receipts.flag, name="flag_receipt"),
    path("<int:vehicle_id>/<str:day>/scan/", receipts.scan, name="scan"),
    path("<int:vehicle_id>/<str:day>/add/", expenses.expense_entry, name="add"),
    path("<int:vehicle_id>/<str:day>/<int:entry_id>/", expenses.expense_entry, name="edit"),
]
