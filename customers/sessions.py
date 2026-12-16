from django.middleware.csrf import rotate_token
from django.utils.crypto import constant_time_compare

from .models import CustomerAccount


def start_session(request, customer):
    # Staff authentication uses Django's own keys in the same session.
    request.session.cycle_key()
    request.session["customer_id"] = customer.pk
    request.session["customer_version"] = customer.session_version
    request.session["customer_hash"] = customer.get_session_auth_hash()
    rotate_token(request)


def end_session(request):
    if not request.user.is_authenticated:
        request.session.flush()
        return
    request.session.pop("customer_id", None)
    request.session.pop("customer_version", None)
    request.session.pop("customer_hash", None)
    request.session.cycle_key()
    rotate_token(request)


def current_customer(request):
    customer_id = request.session.get("customer_id")
    if not customer_id:
        return None

    # An idle session must stay signed out even if the account is reactivated.
    customer = CustomerAccount.objects.filter(
        pk=customer_id, state=CustomerAccount.State.ACTIVE, session_version=request.session.get("customer_version", 0),
    ).first()
    saved_hash = request.session.get("customer_hash", "")
    if not customer or not constant_time_compare(saved_hash, customer.get_session_auth_hash()):
        end_session(request)
        return None
    return customer
