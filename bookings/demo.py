"""Synthetic trips used by the local seed_demo command."""

from datetime import datetime, time, timedelta
from uuid import uuid4

from customers.terms import TERMS_VERSION
from operations.models import DailyIncome
from .incidents import report_incident
from .models import Booking, BookingRevenue, DeliveryConfirmation


HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


def add_event(job, at, message, actor=None, kind=""):
    job.events.create(message=message, occurred_at=at, recorded_at=at, actor=actor, kind=kind)


def create_trip(page, admin, crew, customer, start, status, price, weight, now, ready=True):
    vehicle, driver, manager = crew
    kind = vehicle.vehicle_type
    destination, goods, capacity = {
        "Covered van": ("Savar", "Cartons of garments", "2 tonnes"),
        "Pickup": ("Gazipur", "Boxed electronics", "1 tonne"),
        "Truck": ("Narayanganj", "Office furniture", "5 tonnes"),
    }[kind]
    requested = min(start - 2 * DAY, now - 5 * HOUR)
    issued = requested + HOUR
    accepted = issued + HOUR
    job = Booking.objects.create(
        company=page.company, customer=customer, submission_id=uuid4(), requested_at=requested,
        reference=f"FL-{page.slug[:3].upper()}-{uuid4().hex[:8].upper()}", terms_version=TERMS_VERSION,
        status=status, feasibility_checked_at=requested + HOUR / 2 if ready else None, review_revision=int(ready),
        company_name=page.display_name, company_contact=page.contact, time_zone=page.company.time_zone,
        pickup_start=start, pickup_end=start + HOUR, pickup_area="Dhaka", pickup_address="Tejgaon warehouse, Gate 2",
        pickup_name=customer.full_name, pickup_phone=customer.phone, pickup_instructions="Use the loading bay.",
        delivery_area=destination, delivery_address=f"Distribution centre, {destination}",
        delivery_name="Amin Hasan", delivery_phone="01800000000", goods=goods, vehicle_type=kind,
        package_count=max(2, weight // 30), weight_kg=weight,
    )
    add_event(job, requested, "Request received. Awaiting company review.")
    if status == "requested":
        return job
    if status == "declined":
        add_event(job, issued, "Request declined. No vehicle was available during the requested window.", admin)
        return job

    open_offer = status == "quoted"
    quote = job.quotes.create(
        revision=1, issued_by=admin, issued_at=issued, expires_at=start - HOUR,
        status="open" if open_offer else "accepted", closed_at=None if open_offer else accepted,
        vehicle=vehicle, manager=manager, driver=driver, vehicle_type=kind, capacity=capacity,
        pickup_start=start, pickup_end=start + HOUR, delivery_start=start + 3 * HOUR, delivery_end=start + 4 * HOUR,
        turnaround_minutes=30, amount=price, currency=page.company.currency, service="Door-to-door freight and unloading",
        terms="Please have a recipient available. Payment after delivery.",
    )
    add_event(job, issued, f"Quote 1 issued for {price:.2f} BDT.", admin)
    job.review_revision += 1
    if open_offer:
        job.save(update_fields=["review_revision"])
        return job

    slot = job.reservations.create(
        quote=quote, accepted_by=customer, accepted_at=accepted, assigned_at=accepted,
        vehicle=vehicle, manager=manager, driver=driver, starts_at=start, ends_at=start + 4.5 * HOUR,
    )
    add_event(job, accepted, f"Booking confirmed. Quote 1 accepted for {price:.2f} BDT.")
    job.review_revision += 1
    if status == "confirmed":
        job.save(update_fields=["review_revision"])
        return job

    job.public_vehicle_label = vehicle.vehicle_code
    actor = manager.manager_account
    for stage, offset in [("to_pickup", 0), ("picked_up", 30), ("in_transit", 45)]:
        add_event(job, start + timedelta(minutes=offset), Booking.Status(stage).label, actor, stage)
        job.review_revision += 1
    if status == "in_transit":
        report_incident(slot, actor, start + 1.5 * HOUR, {
            "category": "other", "impact": "delayed", "details": "Dispatch is checking an alternate route.",
            "explanation": "Traffic near the destination is slowing delivery.",
        })
    else:
        handover = start + 3.5 * HOUR
        DeliveryConfirmation.objects.create(booking=job, reservation=slot, handed_over_at=handover,
                                             receiver_name=job.delivery_name, recorded_by=actor, recorded_at=handover)
        job.release_reservation(handover, actor)
        add_event(job, handover, "Delivered · Handover confirmed by company staff.", actor, "delivered")
        BookingRevenue.objects.create(booking=job, vehicle=vehicle, recognition_date=handover.date(),
                                      amount=price, currency=quote.currency)
    job.review_revision += 1
    job.save(update_fields=["review_revision", "public_vehicle_label"])
    return job


def create_bookings(page, admin, fleet, customers, now):
    if page.slug == "meghna":
        customers = customers[1:] + customers[:1]
    # Historical fares are already part of the recorded daily totals.
    for index, days_ago in enumerate([4, 9, 17, 23, 29, 38, 46, 54, 62, 70, 77, 84]):
        crew = fleet[index % 4]
        income = DailyIncome.objects.filter(vehicle=crew[0], date__lte=now.date() - days_ago * DAY,
                                            amount__isnull=False).order_by("-date").first()
        start = datetime.combine(income.date, time(9), now.tzinfo)
        price = min(income.amount, 3800 + index * 125)
        weight = [780, 560, 920, 1600, 850, 390, 740, 2100, 960, 600, 810, 1900][index]
        job = create_trip(page, admin, crew, customers[index % 4], start, "delivered", price, weight, now)
        job.revenue.income = income
        job.revenue.mode = "link"
        job.revenue.linked_by = admin
        job.revenue.linked_at = start + 5 * HOUR
        job.revenue.save()
        paid = start + 4 * HOUR
        payment = job.payments.create(amount=price, currency="BDT", customer=job.customer, method="wallet",
                                      paid_at=paid, recorded_at=paid)
        add_event(job, paid, f"Mock payment confirmed · {price:.2f} BDT · {payment.reference}", kind="mock_payment")
        job.events.update(read_at=start + 6 * HOUR)

    # Keep a delivery unpaid and unreconciled for the mock checkout and income review.
    create_trip(page, admin, fleet[3], customers[0], now - 5 * HOUR, "delivered", 6800, 1800, now)
    create_trip(page, admin, fleet[0], customers[0], now - 3 * HOUR, "in_transit", 4700, 860, now)
    create_trip(page, admin, fleet[1], customers[1], now - HOUR / 4, "confirmed", 3100, 520, now)
    tomorrow = datetime.combine(now.date() + DAY, time(10), now.tzinfo)
    create_trip(page, admin, fleet[2], customers[0], tomorrow + DAY, "quoted", 4900, 840, now)
    create_trip(page, admin, fleet[2], customers[2], tomorrow + 2 * DAY, "requested", 0, 820, now)
    create_trip(page, admin, fleet[4], customers[3], tomorrow + 3 * DAY, "requested", 0, 450, now, ready=False)
    create_trip(page, admin, fleet[1], customers[2], now - 8 * DAY, "declined", 0, 510, now, ready=False)
    change = create_trip(page, admin, fleet[3], customers[1], tomorrow + 4 * DAY, "confirmed", 7500, 1950, now)
    change.changes.create(kind="reschedule", customer=change.customer, reason="Warehouse opens later.",
                          pickup_start=change.pickup_start + 2 * HOUR, pickup_end=change.pickup_end + 2 * HOUR)
    add_event(change, now, "Reschedule requested. The original schedule remains confirmed.")
