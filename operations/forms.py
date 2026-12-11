from decimal import Decimal

from django import forms
from .models import Expense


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
