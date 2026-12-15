"""Compact, minimised AI context for one analysis (FutureImplementation.md §14, §15).

Only relevant data is included, in this priority order:
  1. today  2. current symptom(s)  3. same-symptom history  4. active patterns for
  those symptoms  5. recent days (7)  6. patterns whose trigger is present today
  7. older days only if they share a current symptom  8. earlier AI analyses, as
  codes only (no AI-written text), so today's answer can build on them.
No identifiers (uid, name, email, phone, address, DOB) ever enter the context.
Dismissed patterns are never included.
"""
import hashlib
import json
from datetime import date as Date
from datetime import timedelta

from google.cloud.firestore_v1.base_query import FieldFilter

from doctor_me.core.concurrency import run_parallel
from doctor_me.integrations.firebase import get_db
from doctor_me.services import daily_summary_service, pattern_engine

CONTEXT_VERSION = 2         # 2: previousAnalyses
HISTORY_WINDOW_DAYS = 30
RECENT_DAYS = 7
MAX_PATTERNS = 5
MAX_PREVIOUS_ANALYSES = 3
MAX_PREDICTIONS_READ = 30   # several analyses per day are possible
MAX_CHARS = 12_000          # ≈ 3,000 tokens; earlier analyses, then oldest history are dropped first

RELEVANT_CONDITIONS = (
    "diabetes", "highBP", "heartDisease", "acidity", "asthma", "migraine", "constipation",
    "liver", "urinary", "gynecological", "jointPain", "tuberculosis", "cancer",
)
GAP_CODES = {
    "dailyReport": "no_daily_report", "meals": "no_meals_logged", "hydration": "no_water_logged",
    "activity": "no_activity_logged", "symptomCheckIn": "no_symptom_check_in",
}


# ---------------- profile minimisation ----------------
def _age_band(profile):
    try:
        age = int(str(profile.get("age", "")).strip())
    except ValueError:
        return None
    if age < 18:
        return "under_18"
    if age >= 70:
        return "70_plus"
    low = age // 10 * 10
    return f"{low}-{low + 9}"


def minimal_profile(profile):
    """Age band, sex, relevant chronic conditions, food type. Nothing identifying."""
    profile = profile or {}
    medical = profile.get("medical") or {}
    sex = str(profile.get("gender") or "").strip().lower() or None
    food = str(profile.get("foodType") or "").strip().lower() or None
    return {
        "ageBand": _age_band(profile),
        "sex": sex if sex in ("male", "female", "other") else None,
        "conditions": [c for c in RELEVANT_CONDITIONS if medical.get(c) not in (None, False, "")],
        "foodType": food,
    }


# ---------------- day compaction ----------------
def _true_triggers(day):
    return sorted(t for t, v in day["triggers"].items() if v is True)


def compact_day(day, full=False):
    """Small, AI-friendly view of a daily summary. Unknown values are omitted."""
    c = day["completeness"]
    out = {"date": day["date"]}
    if day["sleep"]["durationHours"] is not None:
        out["sleepHours"] = day["sleep"]["durationHours"]
    if c["hydration"]:
        out["waterMl"] = day["hydration"]["totalMl"]
    if c["activity"]:
        out["exerciseMinutes"] = day["activity"]["exerciseMinutes"]
    if c["meals"]:
        out["mealCount"] = day["nutrition"]["mealCount"]
        if day["nutrition"]["tagCounts"]:
            out["foodTags"] = day["nutrition"]["tagCounts"]
        if day["nutrition"]["skippedMeals"]:
            out["skippedMeals"] = day["nutrition"]["skippedMeals"]
    out["factors"] = _true_triggers(day)
    out["symptoms"] = [s["type"] for s in day["symptoms"] if s.get("startedOn") == day["date"]]
    if full:
        if day["sleep"]["quality"]:
            out["sleepQuality"] = day["sleep"]["quality"]
        if day["lifestyle"]["screenTimeHours"] is not None:
            out["screenTimeHours"] = day["lifestyle"]["screenTimeHours"]
        if day["lifestyle"]["dinnerToSleepGapMinutes"] is not None:
            out["dinnerToSleepGapMinutes"] = day["lifestyle"]["dinnerToSleepGapMinutes"]
    return out


def _compact_pattern(p):
    counts = p.get("counts") or {}
    return {
        "patternId": p["id"],
        "trigger": p["trigger"],
        "symptom": p["symptomType"],
        "strength": p.get("strength"),
        "daysWithTriggerAndSymptom": counts.get("triggerWithSymptom", 0),
        "daysWithTrigger": counts.get("triggerWithSymptom", 0) + counts.get("triggerWithoutSymptom", 0),
        "confoundedWith": p.get("confoundedWith") or [],
    }


def _previous_analyses(days, predictions, current_types):
    """Earlier analyses as codes, oldest → newest. One per day (the latest), from the
    recent days or about a current symptom; same-symptom ones win when there are too
    many. Never the analysis day itself (re-running it must give the same context),
    nor analyses the user marked "not helpful"."""
    today = days[-1]["date"]
    recent_from = (Date.fromisoformat(today) - timedelta(days=RECENT_DAYS)).isoformat()
    symptom_types = {s.get("symptomId"): s.get("type") for day in days for s in day["symptoms"]}

    latest = {}
    for p in predictions:
        day = p.get("analysisDate")
        if (not day or day >= today or p.get("status") not in ("completed", "fallback", "red_flag")
                or p.get("userFeedback") == "not_helpful"):
            continue
        if day not in latest or p["createdAt"] > latest[day]["createdAt"]:
            latest[day] = p

    candidates = []
    for day, p in latest.items():
        types = sorted({symptom_types[i] for i in p.get("symptomIds") or [] if symptom_types.get(i)})
        shares = any(t in current_types for t in types)
        if shares or day >= recent_from:
            candidates.append((shares, day, {
                "date": day,
                "symptoms": types,
                "suggestedFactors": [c["factor"] for c in p.get("possibleContributors") or []],
                "adviceGiven": list(dict.fromkeys(r["category"] for r in p.get("recommendations") or [])),
                "riskLevel": p.get("riskLevel"),
            }))
    chosen = sorted(candidates, key=lambda c: c[:2], reverse=True)[:MAX_PREVIOUS_ANALYSES]
    return sorted((c[2] for c in chosen), key=lambda a: a["date"])


# ---------------- pure builder ----------------
def build(days, patterns, profile, symptoms, locale="en", predictions=()):
    """Context from summaries (oldest → newest, last = analysis day), patterns, the
    current symptoms [{symptomId?, type, severity, onset?}] and the stored earlier
    predictions. Pure function."""
    today = days[-1]
    current_types = sorted({s["type"] for s in symptoms})

    # 3 + 5 + 7: history (never the analysis day itself)
    history = []
    for i, day in enumerate(days[:-1]):
        recent = i >= len(days) - 1 - RECENT_DAYS
        shares = any(s.get("type") in current_types and s.get("startedOn") == day["date"] for s in day["symptoms"])
        has_data = any(day["completeness"].values())
        if (recent and has_data) or shares:
            history.append(compact_day(day))

    # 4 + 6: patterns (active only; dismissed/candidate/stale never sent)
    active = [p for p in patterns if p.get("status") == "active"]
    order = {"strong": 0, "moderate": 1, "weak": 2}
    for_symptom = [p for p in active if p.get("symptomType") in current_types]
    today_triggers = set(_true_triggers(today))
    related = [p for p in active if p not in for_symptom and p.get("trigger") in today_triggers]
    selected = sorted(for_symptom, key=lambda p: order.get(p.get("strength"), 3)) + \
        sorted(related, key=lambda p: order.get(p.get("strength"), 3))

    context = {
        "contextVersion": CONTEXT_VERSION,
        "locale": locale if locale in ("en", "hi") else "en",
        "profile": minimal_profile(profile),
        "today": {
            **compact_day(today, full=True),
            "currentSymptoms": [
                {k: v for k, v in {"type": s["type"], "severity": s.get("severity"), "onset": s.get("onset")}.items()
                 if v is not None}
                for s in symptoms
            ],
        },
        "relevantPatterns": [_compact_pattern(p) for p in selected[:MAX_PATTERNS]],
        "relevantHistory": history,
        "previousAnalyses": _previous_analyses(days, predictions, current_types),
        "dataGaps": [GAP_CODES[k] for k, v in today["completeness"].items() if not v and k in GAP_CODES],
    }

    # Size budget: recorded data matters more than earlier AI output; oldest first.
    for key in ("previousAnalyses", "relevantHistory"):
        while len(json.dumps(context, ensure_ascii=False)) > MAX_CHARS and context[key]:
            context[key].pop(0)
    return context


def context_hash(context):
    return hashlib.sha256(json.dumps(context, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def pattern_ids(context):
    return {p["patternId"] for p in context["relevantPatterns"]}


# ---------------- orchestration ----------------
def load_previous_predictions(uid, day: Date, db=None):
    """Stored predictions for the days before `day` in the history window, newest first."""
    col = (db or get_db()).collection("ai_predictions").document(uid).collection("predictions")
    query = (col.where(filter=FieldFilter("analysisDate", ">=", (day - timedelta(days=HISTORY_WINDOW_DAYS)).isoformat()))
             .where(filter=FieldFilter("analysisDate", "<", day.isoformat()))
             .order_by("analysisDate", direction="DESCENDING")
             .limit(MAX_PREDICTIONS_READ))
    return [d.to_dict() or {} for d in query.stream()]


def build_for_user(uid, day: Date, tz_name, profile, symptoms, locale="en", db=None):
    """Load summaries (with write-back), patterns and earlier predictions, then build the context."""
    days, (_, patterns), predictions = run_parallel(
        lambda: daily_summary_service.get_range(uid, day - timedelta(days=HISTORY_WINDOW_DAYS), day, tz_name, db=db),
        lambda: pattern_engine.get_patterns(uid, tz_name, db=db),
        lambda: load_previous_predictions(uid, day, db=db),
    )
    if not symptoms:   # default: symptoms active on the analysis day
        symptoms = [{"symptomId": s["symptomId"], "type": s["type"], "severity": s.get("severity")}
                    for s in days[-1]["symptoms"]]
    return build(days, patterns, profile, symptoms, locale, predictions)
