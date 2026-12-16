from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from customers.models import CustomerAccount
from customers.sessions import current_customer, start_session
from customers.views import account_url, after_sign_in, attempt_key, company_page, count_attempt
from .forms import SignInForm
from .models import User, UserRole


def legacy_login(request):
    # Keep bookmarks and forms opened before the shared sign-in page working.
    if request.method == "POST":
        return sign_in(request)
    return redirect(reverse("staff_login", query=request.GET))


def staff_destination(user, next_url):
    if user.must_change_password:
        return redirect("staff_password_change")
    if user.role == UserRole.PLATFORM_ADMIN:
        if next_url.startswith(reverse("admin:index")) and next_url != reverse("admin:login"):
            return redirect(next_url)
        return redirect("admin:index")
    if next_url and not next_url.startswith(("/admin/", "/customers/", "/login/", "/logout/")):
        return redirect(next_url)
    return redirect("staff_home")


def check_credentials(request, username, password, page, next_url):
    key = None
    if "@" in username:
        email = username.lower()
        key = attempt_key(request, "login", email)
        if cache.get(key, 0) >= 5:
            return render(request, "accounts/locked.html", {
                "login_url": account_url("staff_login", request, page),
            }, status=429)

        customer = CustomerAccount.objects.filter(email=email).first()
        if customer and customer.check_password(password) and customer.is_active:
            cache.delete(key)
            customer.last_login = timezone.now()
            customer.save(update_fields=["last_login"])
            if request.user.is_authenticated:
                logout(request)
            elif "customer_id" in request.session and request.session["customer_id"] != customer.pk:
                request.session.flush()
            start_session(request, customer)
            return after_sign_in(request, page)

        # Staff usernames can also contain @. Let Django check those credentials.
        if not User.objects.filter(username=username).exists():
            if not customer:
                make_password(password)
            count_attempt(key)
            return None

    user = authenticate(request, username=username, password=password)
    if user:
        if "customer_id" in request.session:
            request.session.flush()
        login(request, user)
        return staff_destination(user, next_url)
    if key:
        count_attempt(key)
    return None


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def sign_in(request):
    page = company_page(request)
    next_url = request.POST.get("next", request.GET.get("next", ""))
    if not next_url.startswith("/") or not url_has_allowed_host_and_scheme(next_url, allowed_hosts=set()):
        next_url = ""

    if request.method == "GET":
        if current_customer(request) and (page or next_url == reverse("staff_home")):
            return after_sign_in(request, page)
        form = SignInForm()
    else:
        data = request.POST.copy()
        if "username" not in data and "email" in data:
            data["username"] = data["email"]
        form = SignInForm(data)
        if form.is_valid():
            username = form.cleaned_data["username"]
            response = check_credentials(request, username, form.cleaned_data["password"], page, next_url)
            if response:
                return response
            form.add_error(None, "The username, email or password is incorrect.")

    return render(request, "accounts/login.html", {
        "form": form, "page": page, "next": next_url,
        "register_url": account_url("customers:register", request, page),
    })
