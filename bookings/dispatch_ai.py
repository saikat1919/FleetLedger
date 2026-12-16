from http.client import HTTPException
from time import monotonic

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from accounts.models import AuditEvent
from fleetledger.groq import structured_reply


def groq_focus(jobs):
    # Only send anonymous job numbers and the allowed issues for each job.
    choices = {key: {"type": "string", "enum": job["issues"]} for key, job in jobs.items()}
    schema = {"type": "object", "properties": choices, "required": list(jobs), "additionalProperties": False}
    instructions = ("Choose one issue per job to address first. Prioritize blocked dispatch, "
                    "delayed cargo and missing progress. Return JSON mapping each job number to an exact issue label.")
    return structured_reply("dispatch_priorities", instructions, jobs, schema, settings.DISPATCH_TIMEOUT)


def generate_focus(user, dispatch):
    company = user.company
    if not (company.dispatch_ai_allowed and company.dispatch_ai_enabled and settings.GROQ_API_KEY):
        return [], "off", 0
    # shortcut: process-local quota for the single-server demo, use a shared cache for multiple workers.
    key = f"dispatch:{company.pk}:{timezone.now():%Y%m%d%H}"
    cache.add(key, 0, 3600)
    if cache.incr(key) > settings.DISPATCH_HOURLY_LIMIT:
        return [], "limit", 0
    jobs = {}
    for index, row in enumerate(dispatch["attention"][:3], start=1):
        jobs[str(index)] = {
            "status": row["status"], "issues": list(row["issues"]), "dispatch_on_hold": row.get("hold", False),
            "eta_recorded": bool(row.get("eta")), "overdue": row["due"] <= dispatch["checked"],
        }
    start = monotonic()
    focus = []
    try:
        result = groq_focus(jobs)
        if not isinstance(result, dict) or result.keys() != jobs.keys():
            raise ValueError
        for key, job in jobs.items():
            if result[key] not in job["issues"]:
                raise ValueError
            focus.append(result[key])
        outcome = "generated"
    except (OSError, HTTPException):
        focus, outcome = [], "unavailable"
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        focus, outcome = [], "invalid"
    return focus, outcome, round((monotonic() - start) * 1000)


def record_result(user, dispatch, outcome, elapsed):
    vehicle = dispatch["vehicle"]
    manager = dispatch["manager"]
    scope = f"{dispatch['date']} · {user.role} · vehicle {vehicle.pk if vehicle else 'all'} · manager {manager.pk if manager else 'all'}"
    details = f"v2 · {elapsed} ms · {min(3, len(dispatch['attention']))} jobs · Groq · {settings.GROQ_MODEL}"
    return AuditEvent.objects.create(company=user.company, actor=user, action=f"Dispatch AI · {outcome}",
                                     target=scope, details=details)
