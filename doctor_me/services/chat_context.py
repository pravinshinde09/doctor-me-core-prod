"""Personal health context for the chatbot (only with the user's AI consent).

The same minimised data as the AI analysis (health_context_builder): age band,
sex, relevant conditions, food type, the last few days of logged data and active
patterns. No identifiers (uid, name, email, phone, address, DOB) are included.
Patterns are read as stored, never recomputed, so the chat stays fast.
"""
import json
from datetime import timedelta

from doctor_me import config
from doctor_me.core import cache, timeutil
from doctor_me.core.concurrency import run_parallel
from doctor_me.integrations.firebase import get_db
from doctor_me.repositories import profile_repository
from doctor_me.services import daily_summary_service
from doctor_me.services import health_context_builder as ctxb

CHAT_DAYS = 7               # today + the 6 days before
MAX_PATTERNS = 3
MAX_CHARS = 4_000           # ≈ 1,000 tokens; oldest days are dropped first


def has_ai_consent(profile):
    consent = (profile or {}).get("aiConsent") or {}
    return consent.get("version") == config.CONSENT_VERSION and consent.get("acceptedAt") is not None


def build(days, patterns, profile):
    """Context from summaries (oldest → newest, last = today) and stored patterns.
    Days without any logged data are left out. Pure function."""
    today = days[-1]
    recent = [ctxb.compact_day(d) for d in days[:-1] if any(d["completeness"].values())]
    order = {"strong": 0, "moderate": 1, "weak": 2}
    active = sorted((p for p in patterns if p.get("status") == "active"),
                    key=lambda p: order.get(p.get("strength"), 3))
    context = {
        "profile": ctxb.minimal_profile(profile),
        "today": {
            **ctxb.compact_day(today, full=True),
            "currentSymptoms": [
                {k: v for k, v in {"type": s.get("type"), "severity": s.get("severity")}.items() if v is not None}
                for s in today["symptoms"]
            ],
        },
        "recentDays": recent,
        "patterns": [{"trigger": p.get("trigger"), "symptom": p.get("symptomType"), "strength": p.get("strength")}
                     for p in active[:MAX_PATTERNS]],
        "notLoggedToday": [ctxb.GAP_CODES[k] for k, v in today["completeness"].items()
                           if not v and k in ctxb.GAP_CODES],
    }
    while len(json.dumps(context, ensure_ascii=False)) > MAX_CHARS and context["recentDays"]:
        context["recentDays"].pop(0)
    return context


def _stored_patterns(uid, db):
    col = db.collection("health_patterns").document(uid).collection("patterns")
    return [{"id": d.id, **(d.to_dict() or {})} for d in col.stream()]


def build_for_user(uid, db=None):
    """Context for this user's chat, or None without AI consent.

    The profile (and so AI consent) is always read fresh. The day summaries and
    patterns, which cost several reads, are reused from the cache for a short
    time (config.CHAT_CONTEXT_CACHE_SECONDS) within the same local day.
    """
    db = db or get_db()
    profile = profile_repository.get_profile(uid, db=db)
    if not has_ai_consent(profile):
        return None
    tz_name = profile.get("timezone") or profile_repository.get_timezone(uid, db=db)
    today = timeutil.today_local(tz_name)

    key = cache.user_key(cache.CHAT_CONTEXT, uid)
    cached = cache.get_json(key)
    if isinstance(cached, dict) and cached.get("date") == today.isoformat():
        context = cached["context"]
        context["profile"] = ctxb.minimal_profile(profile)
        return context

    days, patterns = run_parallel(
        lambda: daily_summary_service.get_range(
            uid, today - timedelta(days=CHAT_DAYS - 1), today, tz_name, db=db),
        lambda: _stored_patterns(uid, db),
    )
    context = build(days, patterns, profile)
    cache.set_json(key, {"date": today.isoformat(), "context": context},
                   config.CHAT_CONTEXT_CACHE_SECONDS)
    return context
