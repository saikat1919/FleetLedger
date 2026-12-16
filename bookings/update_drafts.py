import re
from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from accounts.models import User, UserRole, record_admin_change
from .dispatch import ProgressForm, post_progress
from .models import Booking, DeliveryUpdateDraft
from .schedule import dispatch_slots
from .update_ai import REASONS, STEPS, generate_note


def check_public_text(value):
    if re.search(r"@|https?://|www\.|\d(?:[\s().+-]*\d){6,}", value, re.I):
        raise forms.ValidationError("Leave out contact details. Customers have the company contact in their booking.")
    if re.search(r"\d[:.]\d{2}|\d\s*(?:am|pm)\b", value, re.I):
        raise forms.ValidationError("Use the separate ETA field for delivery times.")


class SourceForm(forms.Form):
    reason = forms.ChoiceField(label="Customer-visible reason", choices=[("", "Choose a reason")])
    custom_reason = forms.CharField(label="Your reason (only for Other)", max_length=75, required=False,
                                    validators=[check_public_text])
    step = forms.ChoiceField(label="Confirmed next step", choices=[("", "Choose a next step")])
    eta = forms.DateTimeField(label="Shareable delivery estimate", required=False,
                              widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M",
                                                         attrs={"type": "datetime-local"}))
    eta_unavailable = forms.BooleanField(label="ETA unavailable", required=False)
    verified = forms.BooleanField(label="I verified these facts and can share them with the customer.")

    def __init__(self, booking, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for key, options in REASONS.items():
            if key == "pickup" and not booking.awaiting_pickup:
                continue
            if key in ("recipient", "access") and not booking.has_cargo:
                continue
            label = "Other · use my own reason" if key == "other" else options[0]
            self.fields["reason"].choices += [(key, label)]
        self.fields["step"].choices += [(key, options[0]) for key, options in STEPS.items()]

    def clean(self):
        data = super().clean()
        if data.get("reason") == "other" and not data.get("custom_reason"):
            self.add_error("custom_reason", "Enter a verified reason for the customer.")
        elif data.get("reason") != "other" and data.get("custom_reason"):
            self.add_error("custom_reason", "Choose Other to use your own reason.")
        eta = data.get("eta")
        if bool(eta) == bool(data.get("eta_unavailable")):
            raise forms.ValidationError("Enter one verified estimate or select ETA unavailable.")
        if eta and (eta <= timezone.now() or eta.year == 9999):
            self.add_error("eta", "Choose a future delivery estimate.")
        return data


class ApprovalForm(forms.Form):
    note = forms.CharField(label="Customer message", max_length=180, validators=[check_public_text],
                           widget=forms.Textarea(attrs={"rows": 5}))
    approved = forms.BooleanField(label="I checked the wording, next step and ETA. Publish this update to the customer.")


def current_slot(user, reference, lock=False):
    if not user.company_id or not user.company.update_ai_allowed or not user.company.update_ai_enabled:
        raise PermissionDenied
    with timezone.override(user.company.time_zone):
        slots = dispatch_slots(user).filter(booking__recovery_pending=False)
        if lock:
            slots = slots.select_for_update()
        return get_object_or_404(slots, booking__reference=reference)


def snapshot(slot):
    booking = slot.booking
    latest = booking.latest_progress
    return {
        "slot": slot.pk, "revision": booking.review_revision, "status": booking.status,
        "event": latest.pk if latest else None,
        "eta": latest.eta.isoformat() if latest and latest.eta else "",
        "unavailable": bool(latest and latest.eta_unavailable),
    }


def show_page(request, slot, source=None, draft=None, approval=None):
    booking = slot.booking
    latest = booking.latest_progress
    if source is None and draft is None:
        eta = latest.eta if latest and latest.eta and latest.eta > timezone.now() else None
        source = SourceForm(booking, initial={"eta": eta, "eta_unavailable": not eta})
    public_incident = booking.events.filter(kind="incident", incident__closed_at=None).order_by("-pk").first()
    return render(request, "bookings/update_draft.html", {
        "slot": slot, "booking": booking, "latest": latest, "incident": public_incident,
        "source": source, "draft": draft, "approval": approval,
    })


def stale(request, reference):
    messages.warning(request, "The trip changed or this draft expired. Check the current facts and make a new draft.")
    return redirect("bookings:update_draft", reference=reference)


def prepare(request, slot):
    user = request.user
    booking = slot.booking
    if request.POST.get("slot") != str(slot.pk) or request.POST.get("revision") != str(booking.review_revision):
        return stale(request, booking.reference)
    source = SourceForm(booking, request.POST)
    if not source.is_valid():
        return show_page(request, slot, source=source)
    facts = source.cleaned_data
    before = snapshot(slot)
    eta = facts["eta"]
    note, outcome, elapsed = generate_note(user.company, booking.get_status_display(), facts["reason"],
                                           facts["step"], bool(eta), facts["custom_reason"])
    # Do not hold a database lock while waiting for Groq.
    with transaction.atomic():
        fresh = get_object_or_404(User.objects.select_related("company"), pk=user.pk, company=user.company,
                                  role=user.role, is_active=True)
        slot = current_slot(fresh, booking.reference, lock=True)
        details = f"v1 · Groq · {settings.GROQ_MODEL} · {elapsed} ms"
        if snapshot(slot) != before or (eta and eta <= timezone.now()):
            record_admin_change(fresh, "Update AI · stale", booking.reference, details)
            return stale(request, booking.reference)
        draft = DeliveryUpdateDraft.objects.create(
            reservation=slot, author=fresh, revision=booking.review_revision, source_event_id=before["event"], eta=eta,
            content={"source": before, "reason": facts["custom_reason"] or REASONS[facts["reason"]][0],
                     "step": STEPS[facts["step"]][0],
                     "note": note, "outcome": outcome},
        )
        record_admin_change(fresh, f"Update AI · {outcome}", f"{booking.reference} · draft {draft.pk}", details)
    return show_page(request, slot, draft=draft, approval=ApprovalForm(initial={"note": note}))


def close_draft(draft, status, event=None):
    draft.status = status
    draft.approved_event = event
    draft.content = {}
    draft.save(update_fields=["status", "approved_event", "content"])


@transaction.atomic
def review(request, reference, action):
    user = request.user
    slot = current_slot(user, reference, lock=True)
    pk = request.POST.get("draft", "")
    if not pk.isdecimal() or len(pk) > 18:
        return HttpResponseBadRequest("Choose a draft to review.")
    draft = get_object_or_404(DeliveryUpdateDraft.objects.select_for_update(), pk=pk, author=user, reservation=slot)
    target = f"{reference} · draft {draft.pk}"
    if draft.approved_event_id:
        messages.info(request, "This update was already published.")
        return redirect("bookings:progress", reference=reference)
    if draft.status != "ready":
        return stale(request, reference)
    if action == "discard":
        close_draft(draft, "discarded")
        record_admin_change(user, "Update draft discarded", target)
        return redirect("bookings:progress", reference=reference)
    if draft.content["source"] != snapshot(slot) or (draft.eta and draft.eta <= timezone.now()):
        close_draft(draft, "stale")
        record_admin_change(user, "Update draft stale", target)
        return stale(request, reference)
    if action == "flag":
        record_admin_change(user, "Update draft flagged", target)
        messages.success(request, "Flagged for review. Nothing has been published.")
        return show_page(request, slot, draft=draft, approval=ApprovalForm(initial={"note": request.POST.get("note", "")}))

    approval = ApprovalForm(request.POST)
    if approval.is_valid():
        # Reuse the normal progress rules. Only the saved ETA and reviewed note can be posted.
        note = approval.cleaned_data["note"]
        form = ProgressForm(slot, user.role == UserRole.COMPANY_ADMIN, {
            "action": "delay" if slot.booking.status == Booking.Status.CONFIRMED else "update",
            "note": note, "eta": draft.eta, "eta_unavailable": not draft.eta,
        })
        if form.is_valid():
            event = post_progress(slot, user, form.cleaned_data)
            edited = note != draft.content["note"]
            close_draft(draft, "published", event)
            record_admin_change(user, "Update draft published", target, f"Event {event.pk} · edited {edited}")
            messages.success(request, "Customer update published.")
            return redirect("bookings:progress", reference=reference)
        approval.add_error(None, "Check the trip time and ETA in Trip progress before posting.")
    return show_page(request, slot, draft=draft, approval=approval)


@never_cache
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def update_draft(request, reference):
    slot = current_slot(request.user, reference)
    with timezone.override(slot.booking.time_zone):
        DeliveryUpdateDraft.objects.filter(
            reservation__booking__company=request.user.company, status="ready",
            created_at__lt=timezone.now() - timedelta(hours=1),
        ).update(status="expired", content={})
        if request.method == "GET":
            return show_page(request, slot)
        action = request.POST.get("action")
        if action == "generate":
            return prepare(request, slot)
        if action in ("publish", "discard", "flag"):
            return review(request, reference, action)
        return HttpResponseBadRequest("Choose a customer update action.")
