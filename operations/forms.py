from decimal import Decimal
from uuid import uuid4

from django import forms
from vehicles.models import Vehicle
from .models import CompanyTransaction, Expense


class CompanyTransactionForm(forms.ModelForm):
    amount = forms.DecimalField(min_value=Decimal("0.01"), max_digits=14, decimal_places=2)
    submission_id = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)

    class Meta:
        model = CompanyTransaction
        fields = ["date", "kind", "amount", "details"]
        labels = {"kind": "Transaction type"}
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}


class VehicleReportForm(forms.Form):
    start_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    end_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    vehicle = forms.ModelChoiceField(queryset=Vehicle.objects.none(), required=False, empty_label="All vehicles")

    def __init__(self, *args, vehicles, today, **kwargs):
        super().__init__(*args, **kwargs)
        self.today = today
        self.fields["vehicle"].queryset = vehicles
        for name in ["start_date", "end_date"]:
            self.fields[name].widget.attrs["max"] = today.isoformat()

    def clean(self):
        data = super().clean()
        start = data.get("start_date")
        end = data.get("end_date")
        if end and end > self.today:
            self.add_error("end_date", "Choose today or an earlier date.")
        if start and end and start > end:
            self.add_error("start_date", "The start date must be on or before the end date.")
        return data


class TransactionReportForm(VehicleReportForm):
    kind = forms.ChoiceField(
        label="Transaction type", required=False,
        choices=[("", "All types"), ("income", "Vehicle income")] + Expense.Kind.choices,
    )


class IncomeDateForm(forms.Form):
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))


class IncomeForm(forms.Form):
    status = forms.ChoiceField(choices=[("income", "Income"), ("none", "No Income")])
    amount = forms.DecimalField(required=False, min_value=Decimal("0.01"), max_digits=14, decimal_places=2)

    def clean(self):
        data = super().clean()
        if data.get("status") == "income" and not data.get("amount") and "amount" not in self.errors:
            self.add_error("amount", "Enter a positive daily amount.")
        if data.get("status") == "none" and data.get("amount") is not None:
            self.add_error("amount", "Leave the amount empty for No Income.")
        return data


class ReceiptReviewForm(forms.Form):
    vendor = forms.CharField(required=False, max_length=80)
    number = forms.CharField(label="Receipt number", required=False, max_length=40)
    date = forms.DateField(label="Receipt date", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    total = forms.DecimalField(label="Receipt total", required=False, min_value=Decimal("0.01"),
                               max_digits=14, decimal_places=2)
    confirmed = forms.BooleanField(label="I checked the vehicle, operating date, category and expense amount. "
                                         "For fuel, I confirm this day’s share.")


class ExpenseForm(forms.ModelForm):
    amount = forms.DecimalField(min_value=Decimal("0.01"), max_digits=14, decimal_places=2)

    class Meta:
        model = Expense
        fields = ["kind", "category", "amount", "details"]
        labels = {"kind": "Expense type", "category": "Category (required for road expenses)"}

    def clean(self):
        data = super().clean()
        if data.get("kind") == Expense.Kind.ROAD and not data.get("category"):
            self.add_error("category", "Enter the road expense category, such as toll or parking.")
        return data


class MileageForm(forms.Form):
    status = forms.ChoiceField(choices=[("reading", "Closing odometer"), ("none", "No Movement")])
    closing_odometer = forms.DecimalField(required=False, min_value=0, max_digits=12, decimal_places=2)

    def clean(self):
        data = super().clean()
        reading = data.get("closing_odometer")
        if data.get("status") == "reading" and reading is None and "closing_odometer" not in self.errors:
            self.add_error("closing_odometer", "Enter the closing odometer in km.")
        if data.get("status") == "none" and reading is not None:
            self.add_error("closing_odometer", "Leave the odometer empty for No Movement.")
        return data
