from datetime import datetime, time, timedelta
from getpass import getpass
from random import Random
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import Company, User, UserRole, record_admin_change
from bookings.demo import create_bookings
from bookings.models import CompanyBookingProfile
from customers.models import CustomerAccount
from customers.terms import TERMS_VERSION
from employees.models import Attendance, PaymentRecord, PayrollRun
from employees.payroll import monthly_payroll, payroll_snapshot
from operations.models import ClosedMonth, DailyIncome, DailyMileage, Expense


DAY = timedelta(days=1)
ZONE = ZoneInfo("Asia/Dhaka")
CUSTOMERS = ["Sadia Rahman", "Tanvir Hasan", "Nabila Islam", "Imran Kabir"]
VEHICLES = ["Covered van", "Pickup", "Covered van", "Truck", "Pickup"]
CAPACITY = {"Covered van": "2 tonnes", "Pickup": "1 tonne", "Truck": "5 tonnes"}
TEAMS = {
    "padma": ["Farhana Alam", "Arif Chowdhury", "Jamal Mia", "Sohel Rana", "Rakib Islam", "Babul Ahmed", "Rafiqul Haque"],
    "meghna": ["Nusrat Jahan", "Hasib Karim", "Asif Hossain", "Sumon Ali", "Faisal Islam", "Kamal Uddin", "Sabbir Ahmed"],
}


def create_customers(password, joined):
    customers = []
    for number, name in enumerate(CUSTOMERS, 1):
        email = name.split()[0].lower() + "@example.com"
        customer = CustomerAccount(full_name=name, email=email, phone=f"0170000000{number}", terms_version=TERMS_VERSION)
        customer.set_password(password)
        customer.save()
        CustomerAccount.objects.filter(pk=customer.pk).update(accepted_at=joined)
        customers.append(customer)
    return customers


def create_team(company, slug, admin, password, joined):
    staff = []
    for number, name in enumerate(TEAMS[slug], 1):
        account = None
        role = "manager" if number <= 2 else "driver"
        if role == "manager":
            account = User.objects.create_user(
                username=f"{slug}_manager{number}", company=company, role=UserRole.MANAGER,
                password=password, date_joined=joined, first_name=name.split()[0],
            )
        employee = company.employees.create(
            employee_code=f"{role[0].upper()}{number:02}", name=name, role=role,
            manager_account=account, joining_date=joined.date(),
        )
        if number == 1:
            pay = {"pay_type": "hybrid", "monthly_salary": 24000, "commission_percent": 2}
        elif number == 4:
            pay = {"pay_type": "commission", "commission_percent": 18}
        elif number in (3, 5):
            pay = {"pay_type": "hybrid", "monthly_salary": 16000, "commission_percent": 5}
        else:
            pay = {"pay_type": "fixed", "monthly_salary": 32000 if role == "manager" else 22000}
        employee.pay_plans.create(effective_from=joined.date(), created_by=admin, currency=company.currency, **pay)
        employee.pay_plans.update(created_at=joined)
        staff.append(employee)

    fleet = []
    for index, kind in enumerate(VEHICLES):
        manager = staff[0 if index < 3 else 1]
        driver = staff[index + 2]
        vehicle = company.vehicles.create(
            vehicle_code=f"{slug[:3].upper()}-{101 + index}", vehicle_type=kind,
            registration_number=f"Dhaka Metro TA {15 if slug == 'padma' else 17}-{4201 + index}",
            opening_odometer=24000 + 8300 * index,
        )
        for employee in (manager, driver):
            vehicle.assignments.create(employee=employee, role=employee.role, started_by=admin, started_at=joined)
        fleet.append((vehicle, driver, manager))
    return staff, fleet


def create_ledger(company, admin, staff, fleet, start, today):
    rng = Random(company.name)
    working_days = [0, 1, 2, 3, 5, 6]
    company.weekly_schedules.create(effective_from=start, working_days=working_days)
    holiday = start + 15 * DAY
    company.holidays.create(date=holiday, name="Company anniversary")
    leave_day = start + 9 * DAY
    if leave_day.weekday() == 4:
        leave_day += DAY
    staff[-1].leaves.create(leave_type="Paid Leave", start_date=leave_day, end_date=leave_day, approved_by=admin)
    readings = [vehicle.opening_odometer for vehicle, driver, manager in fleet]
    attendance, income, expenses, mileage = [], [], [], []
    day = start
    while day <= today:
        working = day.weekday() in working_days and day != holiday
        if working:
            for employee in staff:
                if employee == staff[-1] and day == leave_day:
                    continue
                attendance.append(Attendance(employee=employee, date=day, status="Present"))
        for index, (vehicle, driver, manager) in enumerate(fleet):
            # Leave the active trips open for entry during the demonstration.
            if day == today and index < 2:
                continue
            actor = manager.manager_account
            active = working and not (day == leave_day and driver == staff[-1])
            amount = None
            if active:
                amount = [7200, 5000, 7600, 11000, 5300][index] + rng.randrange(-1000, 1800, 50)
                readings[index] += rng.randint(70, 190)
                costs = [("fuel", "Diesel", rng.randrange(1100, 2500, 50)), ("road", "Toll", rng.randrange(150, 550, 25))]
                if day.day == index + 5:
                    costs.append(("garage", "Oil and filter change", rng.randrange(1700, 4800, 100)))
                for kind, category, cost in costs:
                    expenses.append(Expense(vehicle=vehicle, date=day, kind=kind, category=category, amount=cost,
                                            currency=company.currency, created_by=actor))
            income.append(DailyIncome(vehicle=vehicle, date=day, amount=amount, currency=company.currency, created_by=actor))
            mileage.append(DailyMileage(vehicle=vehicle, date=day, closing_odometer=readings[index] if active else None,
                                        created_by=actor))
        if day.day in (1, 5, 12):
            kind, details, value = {
                1: ("overhead", "Office rent", 25000), 5: ("income", "Warehouse storage fees", 8500),
                12: ("overhead", "Utilities and internet", 4800),
            }[day.day]
            company.transactions.create(date=day, kind=kind, details=details, amount=value,
                                        currency=company.currency, created_by=admin)
        day += DAY
    Attendance.objects.bulk_create(attendance)
    DailyIncome.objects.bulk_create(income)
    Expense.objects.bulk_create(expenses)
    DailyMileage.objects.bulk_create(mileage)


def archive_month(company, admin, month, next_month, today, fully_paid):
    payroll = monthly_payroll(company, month, today)
    if payroll["incomplete"] or payroll["unresolved_bookings"]:
        raise CommandError("Demo payroll has incomplete records.")
    rows, version = payroll_snapshot(company, payroll)
    closed = ClosedMonth.objects.create(company=company, month_start=month)
    run = PayrollRun.objects.create(closed_month=closed, finalized_by=admin, working_days=payroll["working_days"],
                                    missing_calendar=payroll["missing_calendar"], handovers=payroll["handovers"])
    finalized = datetime.combine(next_month, time(10), ZONE)
    PayrollRun.objects.filter(pk=run.pk).update(finalized_at=finalized)
    for index, row in enumerate(rows):
        line = run.lines.create(**row)
        if fully_paid or index > 0:
            PaymentRecord.objects.create(line=line, amount=line.payable, paid_by=admin)
            PaymentRecord.objects.filter(line=line).update(paid_at=finalized + DAY)


class Command(BaseCommand):
    help = "Create local demo companies and customers once, preserving the platform administrator."

    def handle(self, *args, **options):
        if Company.objects.exists() or CustomerAccount.objects.exists():
            self.stdout.write("Existing company or customer data found. Nothing changed.")
            return
        password = getpass("Shared demo password: ")
        if not password:
            raise CommandError("A password is required.")
        with transaction.atomic():
            now = timezone.localtime(timezone.now(), ZONE).replace(microsecond=0)
            today = now.date()
            months = [today.replace(day=1)]
            for _ in range(3):
                months.insert(0, (months[0] - DAY).replace(day=1))
            joined = datetime.combine(months[0], time.min, ZONE)
            customers = create_customers(password, joined)
            for slug, name in [("padma", "Padma Freight"), ("meghna", "Meghna Logistics")]:
                company = Company.objects.create(
                    name=name, time_zone=ZONE.key, currency="BDT",
                    dispatch_ai_allowed=True, dispatch_ai_enabled=True, profit_ai_allowed=True, profit_ai_enabled=True,
                    receipt_ai_allowed=True, receipt_ai_enabled=True, update_ai_allowed=True, update_ai_enabled=True,
                    quote_ai_allowed=True, quote_ai_enabled=True,
                )
                admin = User.objects.create_user(username=f"{slug}_admin", password=password, company=company,
                                                 role=UserRole.COMPANY_ADMIN, date_joined=joined)
                page = CompanyBookingProfile.objects.create(
                    company=company, display_name=name, slug=slug, contact=f"{slug}@example.com", is_published=True,
                    service_areas="Dhaka, Savar, Gazipur, Narayanganj and Chattogram", revision=1,
                    vehicle_types=[{"name": kind, "capacity": capacity, "description": "Local and intercity freight"}
                                   for kind, capacity in CAPACITY.items()],
                )
                staff, fleet = create_team(company, slug, admin, password, joined)
                create_ledger(company, admin, staff, fleet, months[0], today)
                create_bookings(page, admin, fleet, customers, now)
                archive_month(company, admin, months[0], months[1], today, fully_paid=True)
                archive_month(company, admin, months[1], months[2], today, fully_paid=False)
                record_admin_change(admin, "Demo data created", name)
        self.stdout.write(self.style.SUCCESS("Created two demo companies, six staff logins and four customers."))
