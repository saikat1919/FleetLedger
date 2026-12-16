from http.client import HTTPException
from time import monotonic

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from accounts.models import AuditEvent
from fleetledger.groq import structured_reply


def enabled(company):
    return company.profit_ai_allowed and company.profit_ai_enabled and bool(settings.GROQ_API_KEY)


def groq_highlights(groups):
    facts = {}
    choices = {}
    for handle, rows in groups.items():
        # Sorted by absolute impact. Keep all amounts, identifiers and user text local.
        facts[handle] = {row["key"]: "raised profit" if row["effect"] > 0 else "reduced profit" for row in rows}
        choices[handle] = {"type": "string", "enum": list(facts[handle])[1:]}
    schema = {"type": "object", "properties": choices, "required": list(groups), "additionalProperties": False}
    instructions = (
        "Each group lists changes in descending order of absolute impact. FleetLedger already highlights the "
        "first item. Choose one OTHER useful factor per group to put that change in context. Prefer an offset "
        "when present, otherwise the next biggest contributor. Return the factor key for each group."
    )
    result = structured_reply("profit_context", instructions, facts, schema, settings.PROFIT_TIMEOUT)
    if not isinstance(result, dict) or result.keys() != groups.keys():
        raise ValueError
    selected = {}
    for handle, rows in groups.items():
        others = {row["key"]: row for row in rows[1:]}
        selected[handle] = [rows[0], others[result[handle]]]
    return selected


def generate(company, comparisons):
    groups = {code: item["changed"] for code, item in comparisons.items() if len(item["changed"]) > 1}
    if not groups or not enabled(company):
        return {}, "off", 0
    key = f"profit:{company.pk}:{timezone.now():%Y%m%d%H}"
    cache.add(key, 0, 3600)
    if cache.incr(key) > settings.PROFIT_HOURLY_LIMIT:
        return {}, "limit", 0
    start = monotonic()
    handles = {str(index): rows for index, rows in enumerate(groups.values(), 1)}
    try:
        highlights = groq_highlights(handles)
        selected = {code: highlights[str(index)] for index, code in enumerate(groups, 1)}
        outcome = "generated"
    except (HTTPException, OSError):
        selected, outcome = {}, "unavailable"
    except (ValueError, KeyError, TypeError, IndexError, RecursionError):
        selected, outcome = {}, "invalid"
    return selected, outcome, round((monotonic() - start) * 1000)


def record_result(user, report, outcome, elapsed):
    vehicle = report["vehicle"]
    scope = f"vehicle {vehicle.pk}" if vehicle else "company"
    dates = " vs ".join(f"{p['start']} to {p['end']}" for p in report["periods"])
    return AuditEvent.objects.create(
        actor=user, company=user.company, action=f"Profit AI · {outcome}",
        target=f"{scope} · {dates} · {report['basis']}",
        details=f"v1 · {elapsed} ms · {len(report['comparisons'])} currencies · Groq · {settings.GROQ_MODEL}",
    )
