import hashlib

from django.contrib import messages
from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import Case, When
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from bookings.forms import BookingSearchForm
from bookings.models import Booking, BookingQuote, CompanyBookingProfile
from bookings.quotes import expire_quotes
from .forms import CustomerPasswordChangeForm, ProfileForm, RegistrationForm, SignInForm
from .models import CustomerAccount
from .sessions import current_customer, end_session, start_session
from .terms import TERMS_VERSION


def company_page(request):
    slug = request.GET.get("company")
    if not slug:
        return None
    return CompanyBookingProfile.objects.filter(
        slug=slug, is_published=True, company__is_active=True,
    ).first()


def account_url(name, request, page):
    query = {}
    if page:
        query["company"] = page.slug
        if request.GET.get("request_vehicle") == "1":
            query["request_vehicle"] = "1"
    return reverse(name, query=query)


def attempt_key(request, action, email=""):
    address = request.META.get("REMOTE_ADDR", "")
    digest = hashlib.sha256(f"{address}:{email}".encode()).hexdigest()
    return f"customers:{action}:{digest}"


def count_attempt(key):
    if cache.add(key, 1, timeout=15 * 60):
        return 1
    return cache.incr(key)


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def register(request):
    page = company_page(request)
    if "company" in request.GET and not page:
        return render(request, "bookings/unavailable.html", status=404)

    form = RegistrationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if count_attempt(attempt_key(request, "register")) > 10:
            return render(request, "customers/limited.html", {"page": page}, status=429)
        if form.is_valid():
            data = form.cleaned_data
            # Keep existing accounts unchanged and show everyone the same confirmation.
            CustomerAccount.objects.get_or_create(
                email=data["email"],
                defaults={
                    "full_name": data["full_name"],
                    "phone": data["phone"],
                    "password": make_password(data["password"]),
                    "terms_version": TERMS_VERSION,
                },
            )
            return redirect(account_url("customers:registered", request, page))

    return render(request, "customers/register.html", {
        "form": form, "page": page, "terms_version": TERMS_VERSION,
        "login_url": account_url("customers:login", request, page),
    })


@never_cache
@require_GET
def registered(request):
    page = company_page(request)
    return render(request, "customers/registered.html", {
        "page": page, "login_url": account_url("customers:login", request, page),
    })


def after_sign_in(request, page):
    if page and request.GET.get("request_vehicle") == "1":
        return redirect("bookings:request", slug=page.slug)
    if page:
        return redirect("bookings:public", slug=page.slug)
    return redirect("customers:my_bookings")


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def sign_in(request):
    page = company_page(request)
    if current_customer(request):
        return after_sign_in(request, page)

    form = SignInForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"].lower()
        password = form.cleaned_data["password"]
        key = attempt_key(request, "login", email)
        if cache.get(key, 0) >= 5:
            return render(request, "customers/limited.html", {"page": page, "login": True}, status=429)

        customer = CustomerAccount.objects.filter(email=email).first()
        if not customer:
            # Keep password hashing time similar for unknown addresses.
            make_password(password)
        elif customer.check_password(password) and customer.is_active:
            cache.delete(key)
            customer.last_login = timezone.now()
            customer.save(update_fields=["last_login"])
            start_session(request, customer)
            return after_sign_in(request, page)

        count_attempt(key)
        form.add_error(None, "The email or password is incorrect.")

    return render(request, "customers/login.html", {
        "form": form, "page": page, "register_url": account_url("customers:register", request, page),
    })


@never_cache
@require_POST
def sign_out(request):
    end_session(request)
    return redirect("customers:login")


@never_cache
@require_GET
def my_bookings(request):
    customer = current_customer(request)
    if not customer:
        return redirect("customers:login")
    expire_quotes(customer.bookings.all())
    view = request.GET.get("view", "all")
    if view not in ("active", "history"):
        view = "all"
    statuses = {"all": Booking.Status, "active": Booking.ACTIVE_BOOKINGS, "history": Booking.HISTORY}
    form = BookingSearchForm(request.GET, statuses[view])
    open_quotes = BookingQuote.objects.filter(booking__customer=customer, status=BookingQuote.Status.OPEN)
    quotes_first = Case(When(pk__in=open_quotes.values("booking_id"), then=0),
                        When(status__in=Booking.ACTIVE_TRIPS, then=1), default=2)
    bookings = customer.bookings.select_related("company", "delivery", "failure")
    bookings = bookings.prefetch_related("quotes", "changes", "events", "payments")
    bookings = form.filter_bookings(bookings).order_by(quotes_first, "-requested_at", "-pk")
    results = Paginator(bookings, 10).get_page(request.GET.get("p"))
    return render(request, "customers/my_bookings.html", {
        "customer": customer, "page": company_page(request), "bookings": results, "view": view, "form": form,
        "recent_notices": customer.unread_notifications[:3],
    })


@never_cache
@require_GET
def notifications(request):
    customer = current_customer(request)
    if not customer:
        return redirect("customers:login")
    expire_quotes(customer.bookings.all())
    unread_only = request.GET.get("unread") == "1"
    unread = customer.unread_notifications
    notices = unread if unread_only else customer.notifications
    # A new notice arriving after the page loads should stay unread.
    through = unread.order_by("-pk").values_list("pk", flat=True).first()
    results = Paginator(notices, 10).get_page(request.GET.get("p"))
    return render(request, "customers/notifications.html", {
        "customer": customer, "page": company_page(request), "notices": results,
        "unread_only": unread_only, "through": through,
    })


@never_cache
@require_POST
def mark_read(request, pk, mark_all=False):
    customer = current_customer(request)
    if not customer:
        return redirect("customers:login")
    notice = get_object_or_404(customer.notifications, pk=pk)
    unread = customer.unread_notifications
    if mark_all:
        unread = unread.filter(pk__lte=notice.pk)
    else:
        unread = unread.filter(pk=notice.pk)
    unread.update(read_at=timezone.now())
    return redirect(reverse("customers:notifications", query=request.GET))


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def profile(request):
    customer = current_customer(request)
    if not customer:
        return redirect("customers:login")

    page = company_page(request)
    form = ProfileForm(
        request.POST if request.method == "POST" else None,
        initial={"full_name": customer.full_name, "phone": customer.phone},
    )
    if request.method == "POST" and form.is_valid():
        customer.full_name = form.cleaned_data["full_name"]
        customer.phone = form.cleaned_data["phone"]
        customer.save(update_fields=["full_name", "phone"])
        messages.success(request, "Your profile has been updated.")
        query = {"company": page.slug} if page else None
        return redirect(reverse("customers:profile", query=query))

    return render(request, "customers/profile.html", {"customer": customer, "form": form, "page": page})


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def change_password(request):
    customer = current_customer(request)
    if not customer:
        return redirect("customers:login")

    form = CustomerPasswordChangeForm(customer, request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        old_hash = customer.password
        form.save(commit=False)
        updated = CustomerAccount.objects.filter(
            pk=customer.pk, password=old_hash, state=CustomerAccount.State.ACTIVE,
        ).update(password=customer.password)
        if not updated:
            end_session(request)
            return redirect("customers:login")
        start_session(request, customer)
        messages.success(request, "Your password has been changed.")
        return redirect("customers:my_bookings")

    return render(request, "customers/change_password.html", {"form": form, "customer": customer})
