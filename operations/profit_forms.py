import re
from calendar import monthrange
from datetime import date, timedelta

from django import forms

from employees.models import PayrollRun
from vehicles.models import Vehicle


DAY = timedelta(days=1)


def month_end(day):
    return day.replace(day=monthrange(day.year, day.month)[1])


def report_defaults(query, today):
    defaults = {"vehicle": query.get("vehicle"), "period": "month"}
    try:
        start = date.fromisoformat(query.get("start", ""))
        end = date.fromisoformat(query.get("end", ""))
        if start > end or end > today:
            return defaults
        if end == today and start == today.replace(day=1):
            return defaults
        earlier_end = start - DAY
        earlier_start = earlier_end - (end - start)
        if start.day == 1 and end == month_end(start):
            earlier_start = earlier_end.replace(day=1)
    except (ValueError, OverflowError):
        return defaults
    defaults.update(period="custom", earlier_start=earlier_start, earlier_end=earlier_end,
                    later_start=start, later_end=end)
    return defaults


def date_field(label):
    return forms.DateField(label=label, required=False,
                           widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))


class ComparisonForm(forms.Form):
    vehicle = forms.ModelChoiceField(queryset=Vehicle.objects.none(), required=False, empty_label="Whole company",
                                     label="Compare profit for")
    period = forms.ChoiceField(choices=[
        ("week", "This week vs last week (Monday start)"),
        ("month", "This month vs last month"),
        ("finalized", "Latest two finalized months"),
        ("custom", "Custom dates below"),
    ])
    earlier_start = date_field("Earlier period starts")
    earlier_end = date_field("Earlier period ends")
    later_start = date_field("Later period starts")
    later_end = date_field("Later period ends")
    question = forms.CharField(required=False, max_length=180, label="Optional question")

    def __init__(self, *args, company, today, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company
        self.today = today
        self.fields["vehicle"].queryset = company.vehicles.order_by("vehicle_code")

    def resolve_question(self, data):
        question = " ".join(data["question"].lower().replace("’", "'").split()).rstrip("?")
        vehicle = re.fullmatch(
            r"why did (this vehicle|.+)'s operating profit (?:fall|rise|change) (this week|this month)", question
        )
        if vehicle:
            name, period = vehicle.groups()
            chosen = data["vehicle"]
            if name != "this vehicle":
                matches = list(self.fields["vehicle"].queryset.filter(vehicle_code__iexact=name)[:2])
                if len(matches) != 1 or (chosen and chosen != matches[0]):
                    raise forms.ValidationError("Select one matching vehicle and check its exact vehicle ID or name.")
                data["vehicle"] = matches[0]
            if not data["vehicle"]:
                raise forms.ValidationError("Choose the vehicle you mean.")
            data["period"] = period.split()[1]
        elif question == "what drove the change in company net profit between the two finalized months":
            if data["vehicle"]:
                raise forms.ValidationError("Select Whole company to compare net profit.")
            data["period"] = "finalized"
        else:
            raise forms.ValidationError("Use one of the sample questions or clear the question and select both periods.")

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data["question"]:
            self.resolve_question(data)
        period = data["period"]
        if period == "custom":
            dates = [data[key] for key in ("earlier_start", "earlier_end", "later_start", "later_end")]
            if not all(dates):
                raise forms.ValidationError("Choose all four dates for a custom comparison.")
            first, second, third, fourth = dates
            if not first <= second < third <= fourth <= self.today:
                raise forms.ValidationError("Choose two non-overlapping periods in order, ending no later than today.")
        elif period == "finalized":
            months = list(PayrollRun.objects.filter(closed_month__company=self.company)
                          .order_by("-closed_month__month_start").values_list("closed_month__month_start", flat=True)[:2])
            if len(months) < 2 or month_end(months[0]) > self.today:
                raise forms.ValidationError("Two finalized months are needed. Choose another period.")
            third, first = months
            second, fourth = month_end(first), month_end(third)
        else:
            if period == "week":
                third = self.today - DAY * self.today.weekday()
                first = third - DAY * 7
            else:
                third = self.today.replace(day=1)
                first = (third - DAY).replace(day=1)
            days = min((self.today - third).days, (third - first).days)
            if not days:
                raise forms.ValidationError("No full day has elapsed yet. Choose another period or custom dates.")
            second, fourth = first + DAY * (days - 1), third + DAY * (days - 1)
        data["ranges"] = [(first, second), (third, fourth)]
        return data
