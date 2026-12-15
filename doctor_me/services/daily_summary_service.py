"""Daily health summaries (FutureImplementation.md §12).

daily_health_summaries/{uid}/days/{YYYY-MM-DD}, derived and backend-written.

Strategy: every request rebuilds the requested days from ~6 range queries
(one per source), so results are never stale, including client-side edits of
daily reports. Only days whose content changed are written back, so the stored
copy stays current for the pattern engine and the app without extra writes.
"""
import hashlib
import json
from collections import Counter, defaultdict
from datetime import date as Date
from datetime import timedelta

from google.cloud.firestore_v1 import FieldFilter

from doctor_me.core import timeutil
from doctor_me.core.concurrency import run_parallel
from doctor_me.integrations.firebase import get_db
from doctor_me.repositories import daily_report_repository, meal_repository
from doctor_me.repositories import health_entries_repository as entries
from doctor_me.services import trigger_service

SUMMARY_VERSION = 1
MAX_RANGE_DAYS = 90
BASELINE_DAYS = 14
SYMPTOM_LOOKBACK_DAYS = 30


# ---------------- pure building blocks ----------------
def _active_on(symptom, day, tz_name):
    start = symptom.get("localDate")
    ended = symptom.get("endedAt")
    end = timeutil.local_date(ended, tz_name) if ended else None
    return bool(start) and start <= day and (end is None or end >= day)


def build_day(day, report, meals, symptoms, hydration, activities, tz_name, hydration_baseline_ml=None):
    """One day's summary from already-filtered source records (pure function)."""
    eaten = [m for m in meals if not m.get("skipped")]
    tagged = [m for m in eaten if "tagsSource" in m]
    tag_counts = Counter(t for m in tagged for t in m.get("tags") or [])
    totals = {n: round(sum(float((m.get("nutrition") or {}).get(n) or 0) for m in eaten), 1)
              for n in meal_repository.NUTRIENTS}
    active = [s for s in symptoms if _active_on(s, day, tz_name)]
    exercise = sum(int(a.get("minutes") or 0) for a in activities)
    r = report or {}

    summary = {
        "date": day,
        "summaryVersion": SUMMARY_VERSION,
        "timezone": tz_name,
        "sleep": {
            "durationHours": r.get("sleepDurationHours"),
            "quality": r.get("sleepQuality") if report else None,
            "interruptions": r.get("sleepInterruptions") if report else None,
            "feelingAfterWaking": r.get("feelingAfterWaking") if report else None,
        },
        "nutrition": {
            "mealCount": len(eaten),
            "skippedMeals": sorted({m.get("mealType") for m in meals if m.get("skipped")}),
            "taggedMealCount": len(tagged),
            "tagCounts": dict(sorted(tag_counts.items())),
            "totals": totals,
        },
        "hydration": {"totalMl": sum(int(h.get("amountMl") or 0) for h in hydration), "entries": len(hydration)},
        "activity": {
            "exerciseMinutes": exercise,
            "activities": dict(sorted(Counter(a.get("activityType") for a in activities).items())),
            "outdoorExposure": r.get("outdoorExposure") if report else None,
            # Explicit "no exercise today" check-in, and nothing else logged.
            "noExerciseConfirmed": exercise == 0 and any(a.get("activityType") == "none" for a in activities),
        },
        "lifestyle": {
            "screenTimeHours": r.get("totalScreenTimeHours"),
            "screenBeforeSleep": r.get("screenBeforeSleep") if report else None,
            "dinnerToSleepGapMinutes": r.get("dinnerToSleepGapMinutes"),
            "dinnerType": r.get("dinnerType") if report else None,
        },
        "bowelMovementStatus": r.get("bowelMovementStatus") if report else None,
        "symptoms": [
            {"symptomId": s.get("id"), "type": s.get("symptomType"), "severity": s.get("severity"),
             # Onset day: the pattern engine counts a symptom once, on the day it started.
             "startedOn": s.get("localDate"),
             "redFlag": bool((s.get("redFlag") or {}).get("redFlag"))}
            for s in sorted(active, key=lambda s: (s.get("localDate") or "", s.get("id") or ""))
        ],
        "noSymptomsConfirmed": bool(r.get("noSymptomsConfirmed")) and not active,
        "completeness": {
            "dailyReport": report is not None,
            "meals": bool(meals),
            "hydration": bool(hydration),
            "activity": bool(activities),
            # The symptom status of the day is known only if something was
            # recorded or the user explicitly confirmed "no symptoms".
            "symptomCheckIn": bool(active) or bool(r.get("noSymptomsConfirmed")),
        },
    }
    summary["triggers"] = trigger_service.compute(summary, hydration_baseline_ml)
    return summary


def aggregate(days):
    """Range statistics over known values only (unknown/missing days are excluded)."""
    def avg(values):
        values = [v for v in values if v is not None]
        return round(sum(values) / len(values), 1) if values else None

    logged = [d for d in days if any(d["completeness"].values())]
    symptom_days = [d for d in days if d["symptoms"]]
    return {
        "days": len(days),
        "daysWithAnyData": len(logged),
        "avgSleepHours": avg(d["sleep"]["durationHours"] for d in days),
        "avgWaterMl": avg(d["hydration"]["totalMl"] for d in days if d["completeness"]["hydration"]),
        "totalExerciseMinutes": sum(d["activity"]["exerciseMinutes"] for d in days),
        "avgScreenTimeHours": avg(d["lifestyle"]["screenTimeHours"] for d in days),
        "mealsLogged": sum(d["nutrition"]["mealCount"] for d in days),
        "symptomDays": len(symptom_days),
        "symptomFreeDays": sum(1 for d in days if d["noSymptomsConfirmed"]),
        "topSymptoms": [t for t, _ in Counter(s["type"] for d in days for s in d["symptoms"]).most_common(3)],
        "triggerDays": {
            name: sum(1 for d in days if d["triggers"].get(name) is True)
            for name in trigger_service.TRIGGERS
        },
    }


def _content_hash(summary):
    return hashlib.sha256(json.dumps(summary, sort_keys=True, default=str).encode()).hexdigest()


# ---------------- orchestration ----------------
def _by_date(items, key="localDate"):
    grouped = defaultdict(list)
    for item in items:
        grouped[item.get(key)].append(item)
    return grouped


def compute_range(uid, start: Date, end: Date, tz_name, db=None):
    """Summaries for every day in [start, end] (inclusive), oldest first."""
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise ValueError(f"range exceeds {MAX_RANGE_DAYS} days")
    s, e = start.isoformat(), end.isoformat()
    base_start = (start - timedelta(days=BASELINE_DAYS)).isoformat()
    sym_start = (start - timedelta(days=SYMPTOM_LOOKBACK_DAYS)).isoformat()

    report_list, meal_list, symptoms, hydration_list, activity_list = run_parallel(
        lambda: daily_report_repository.list_reports(uid, s, e, db=db),
        lambda: meal_repository.list_entries(uid, s, e, tz_name, db=db),
        lambda: entries.list_for_dates(entries.SYMPTOMS, uid, sym_start, e, db=db),
        lambda: entries.list_for_dates(entries.HYDRATION, uid, base_start, e, db=db),
        lambda: entries.list_for_dates(entries.ACTIVITIES, uid, s, e, db=db),
    )
    reports = {r["date"]: r for r in report_list}
    meals = _by_date(meal_list)
    hydration = _by_date(hydration_list)
    activities = _by_date(activity_list)

    daily_water = {d: sum(int(h.get("amountMl") or 0) for h in items) for d, items in hydration.items()}
    out = []
    for day in timeutil.date_span(start, end):
        d = Date.fromisoformat(day)
        previous = [daily_water.get((d - timedelta(days=i)).isoformat()) for i in range(1, BASELINE_DAYS + 1)]
        out.append(build_day(
            day, reports.get(day), meals.get(day, []), symptoms, hydration.get(day, []),
            activities.get(day, []), tz_name, trigger_service.hydration_baseline(previous),
        ))
    return out


def get_range(uid, start: Date, end: Date, tz_name, db=None):
    """Compute and write back only changed days. Returns the summaries."""
    db = db or get_db()
    col = db.collection("daily_health_summaries").document(uid).collection("days")

    def stored_hashes():
        return {d.id: (d.to_dict() or {}).get("contentHash") for d in
                col.where(filter=FieldFilter("date", ">=", start.isoformat()))
                .where(filter=FieldFilter("date", "<=", end.isoformat())).stream()}

    days, stored = run_parallel(
        lambda: compute_range(uid, start, end, tz_name, db=db),
        stored_hashes,
    )
    batch, pending = db.batch(), 0
    for summary in days:
        h = _content_hash(summary)
        if stored.get(summary["date"]) != h:
            batch.set(col.document(summary["date"]), {**summary, "contentHash": h, "computedAt": timeutil.utcnow()})
            pending += 1
    if pending:
        batch.commit()
    return days
