from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.text import slugify
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import record_admin_change
from customers.sessions import current_customer
from employees.working_calendar import admin_company
from .forms import BookingPageForm, VehicleTypeFormSet
from .models import CompanyBookingProfile


def show_page(request, profile, preview=False):
    contact = profile.contact
    if "@" in contact:
        contact_url = "mailto:" + quote(contact, safe="@+")
    else:
        contact_url = "tel:" + "".join(c for c in contact if c.isdigit() or c == "+")
    return render(request, "bookings/public.html", {
        "display_name": profile.display_name, "service_areas": profile.service_areas,
        "pickup_areas": profile.pickup_areas, "delivery_areas": profile.delivery_areas,
        "contact": contact, "contact_url": contact_url, "vehicle_types": profile.vehicle_types,
        "preview": preview, "slug": profile.slug,
        "customer": None if preview else current_customer(request),
    })


@never_cache
@require_GET
def public_page(request, slug):
    profile = CompanyBookingProfile.objects.filter(slug=slug, is_published=True, company__is_active=True).first()
    if not profile:
        return render(request, "bookings/unavailable.html", status=404)
    return show_page(request, profile)


def read_vehicle_types(formset):
    options = []
    names = set()
    for form in formset:
        data = form.cleaned_data
        if not data or data["DELETE"]:
            continue
        name = data["name"].casefold()
        if name in names:
            form.add_error("name", "This vehicle type is already listed.")
        else:
            names.add(name)
            options.append({"name": data["name"], "capacity": data["capacity"], "description": data["description"]})
    return options


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def page_settings(request):
    company = admin_company(request)
    if not company.is_active:
        raise PermissionDenied
    profile = CompanyBookingProfile.objects.filter(company=company).first()
    if not profile:
        profile = CompanyBookingProfile(company=company, display_name=company.name, slug=slugify(company.name)[:80])

    public_url = ""
    if profile.is_published:
        public_url = request.build_absolute_uri(reverse("bookings:public", args=[profile.slug]))

    data = request.POST if request.method == "POST" else None
    form = BookingPageForm(data, instance=profile)
    types = VehicleTypeFormSet(data, initial=profile.vehicle_types, prefix="types")
    if data is not None:
        action = data.get("action")
        if data.get("revision") != str(profile.revision):
            messages.error(request, "This page changed in another tab. Review the latest version before saving.")
            return redirect("bookings:settings")
        if action == "unpublish":
            if profile.is_published:
                profile.is_published = False
                profile.revision += 1
                profile.save(update_fields=["is_published", "revision"])
                record_admin_change(request.user, "Booking page unpublished", profile.slug)
                messages.success(request, "Booking page unpublished. Your settings are saved.")
            return redirect("bookings:settings")
        if action not in ("draft", "preview", "publish") or (action == "draft" and profile.is_published):
            return HttpResponseBadRequest("Choose a valid booking page action.")

        if action != "draft":
            form.fields["service_areas"].required = True
            form.fields["contact"].required = True
        if types.is_valid():
            profile.vehicle_types = read_vehicle_types(types)
            if action != "draft" and not profile.vehicle_types:
                form.add_error(None, "Add at least one vehicle type before previewing or publishing.")
        if form.is_valid() and types.is_valid():
            if action == "preview":
                return show_page(request, profile, preview=True)
            label = "Booking page draft saved"
            if action == "publish":
                label = "Booking page updated" if profile.is_published else "Booking page published"
            profile.is_published = action == "publish"
            profile.revision += 1
            try:
                with transaction.atomic():
                    profile.save()
            except IntegrityError:
                if not CompanyBookingProfile.objects.filter(slug=profile.slug).exclude(pk=profile.pk).exists():
                    raise
                form.add_error("slug", "This page address is taken. Choose another one.")
            else:
                record_admin_change(request.user, label, profile.slug)
                messages.success(request, label + ".")
                return redirect("bookings:settings")

    return render(request, "bookings/settings.html", {
        "form": form, "types": types, "profile": profile, "public_url": public_url,
        "url_prefix": request.build_absolute_uri("/book/"),
    })
