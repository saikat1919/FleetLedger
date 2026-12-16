from http.client import HTTPException
from time import monotonic

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from fleetledger.groq import structured_reply


# The model can only combine wording that matches the two facts staff selected.
REASONS = {
    "traffic": ("Traffic is delaying the trip.", "The trip is taking longer because of traffic."),
    "weather": ("Bad weather is delaying the trip.", "The trip is taking longer due to bad weather."),
    "vehicle": ("A vehicle issue is delaying the trip.", "The trip is delayed because of a vehicle issue."),
    "access": ("We could not access the delivery location.", "We could not reach the delivery point."),
    "recipient": ("The recipient was unavailable.", "We could not reach the recipient at delivery."),
    "pickup": ("Pickup has been delayed.", "We’re running late for pickup."),
    "other": ("There is a change to your shipment.", "We have an update about your shipment."),
}
STEPS = {
    "access": ("Please confirm access to the delivery point.", "Please tell us how to access the destination."),
    "recipient": ("Please confirm when the recipient is available.", "Please tell us when the recipient can accept delivery."),
    "support": ("Please contact the company using your booking details.", "Please use the company contact in your booking."),
    "none": ("No action is needed right now.", "You do not need to do anything right now."),
}


def generate_note(company, status, reason, step, has_eta, custom_reason=""):
    choices = {"reason": REASONS[reason], "step": STEPS[step]}
    sentences = {key: options[0] for key, options in choices.items()}
    outcome = "unavailable"
    start = monotonic()
    if settings.GROQ_API_KEY:
        key = f"update:{company.pk}:{timezone.now():%Y%m%d%H}"
        cache.add(key, 0, 3600)
        if cache.incr(key) > settings.UPDATE_HOURLY_LIMIT:
            outcome = "limit"
        else:
            try:
                reply = draft_wording(status, choices, has_eta)
                if not isinstance(reply, dict) or reply.keys() != choices.keys():
                    raise ValueError
                for field, options in choices.items():
                    if reply[field] not in options:
                        raise ValueError
                sentences = reply
                outcome = "generated"
            except (OSError, HTTPException):
                outcome = "unavailable"
            except (ValueError, TypeError, KeyError, IndexError, RecursionError):
                outcome = "invalid"
    opening = custom_reason or sentences["reason"]
    if not opening.endswith((".", "!", "?")):
        opening += "."
    note = opening + " " + sentences["step"]
    if not has_eta and step != "support":
        note += " For help, contact the company in your booking."
    return note, outcome, round((monotonic() - start) * 1000)


def draft_wording(status, choices, has_eta):
    properties = {key: {"type": "string", "enum": list(values)} for key, values in choices.items()}
    schema = {"type": "object", "properties": properties, "required": list(choices), "additionalProperties": False}
    facts = {"status": status, "eta_available": has_eta, "reason": choices["reason"][0], "step": choices["step"][0]}
    instructions = (
        "Draft a concise, courteous shipment update. Choose the clearest approved reason and next step "
        "for this trip stage. A separate field displays the ETA or that it is unavailable."
    )
    return structured_reply("customer_update", instructions, facts, schema, settings.UPDATE_TIMEOUT)
