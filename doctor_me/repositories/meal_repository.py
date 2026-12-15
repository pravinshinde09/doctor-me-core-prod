"""Meals.

Canonical (schemaVersion 2): meals/{uid}/entries/{id} with mealType code,
localDate and timezone computed at write time.
Legacy: meals/{uid}/{MealName}/{id} where MealName is the translated label
("Breakfast", "नाश्ता", ...) and only a UTC timestamp is stored.
"""
from datetime import datetime, time, timedelta

from google.cloud.firestore_v1 import FieldFilter

from doctor_me import config
from doctor_me.core import catalog, timeutil
from doctor_me.core.concurrency import run_parallel
from doctor_me.integrations.firebase import get_db

ENTRIES = "entries"
NUTRIENTS = ("protein", "carbs", "fat", "fiber", "sugar")
# Legacy sub-collection names (translated labels) that may exist.
LEGACY_SUBCOLLECTIONS = tuple(k for k in catalog.LEGACY_MEAL_NAMES if k not in catalog.MEAL_TYPES)


def build_entry(meal_type, food, quantity, unit, nutrition, tz_name,
                detected_by_ai=False, eaten_at=None):
    eaten_at = timeutil.as_utc(eaten_at) or timeutil.utcnow()
    qty = timeutil.to_number(quantity)
    return {
        "schemaVersion": 2,
        "mealType": meal_type,
        "food": food,
        "quantity": qty if qty is not None else 1,
        "unit": unit or "serving",
        "nutrition": {n: float(timeutil.to_number((nutrition or {}).get(n)) or 0) for n in NUTRIENTS},
        "tags": [],  # filled from Phase 3 (food tags)
        "detectedByAi": bool(detected_by_ai),
        "eatenAt": eaten_at,
        "localDate": timeutil.local_date(eaten_at, tz_name),
        "timezone": tz_name,
    }


def add_entry(uid, entry, db=None):
    db = db or get_db()
    ref = db.collection("meals").document(uid).collection(ENTRIES).document()
    ref.set({**entry, "createdAt": timeutil.utcnow()})
    return ref.id


def normalize_legacy(raw, subcollection, tz_name):
    """Canonical view of a legacy meal document, or None without a timestamp."""
    ts = timeutil.as_utc((raw or {}).get("timestamp"))
    if ts is None:
        return None
    entry = build_entry(
        catalog.normalize_meal_type(subcollection) or "unknown",
        raw.get("food"), raw.get("quantity"), raw.get("unit"),
        {n: raw.get(n) for n in NUTRIENTS}, tz_name,
        detected_by_ai=raw.get("detected_by_ai"), eaten_at=ts,
    )
    return entry


def list_entries(uid, start, end, tz_name, db=None):
    """Canonical entries with localDate in [start, end] (YYYY-MM-DD, inclusive),
    including not-yet-migrated legacy documents."""
    db = db or get_db()
    user = db.collection("meals").document(uid)

    # Legacy: convert the local date range to UTC instants for the timestamp query.
    zone = timeutil.tz(tz_name)
    start_utc = datetime.combine(datetime.fromisoformat(start).date(), time.min, zone)
    end_utc = datetime.combine(datetime.fromisoformat(end).date() + timedelta(days=1), time.min, zone)

    def canonical():
        return [d.to_dict() for d in user.collection(ENTRIES)
                .where(filter=FieldFilter("localDate", ">=", start))
                .where(filter=FieldFilter("localDate", "<=", end))
                .stream()]

    def legacy(name):
        return lambda: [d.to_dict() or {} for d in user.collection(name)
                        .where(filter=FieldFilter("timestamp", ">=", start_utc))
                        .where(filter=FieldFilter("timestamp", "<", end_utc))
                        .stream()]

    # After migration 002 the legacy collections hold only migrated copies: skip them.
    legacy_names = () if config.LEGACY_DATA_MIGRATED else LEGACY_SUBCOLLECTIONS
    # The canonical and every legacy query run at once (one round trip, not five).
    entries, *legacy_docs = run_parallel(canonical, *(legacy(n) for n in legacy_names))
    for name, docs in zip(legacy_names, legacy_docs):
        for raw in docs:
            if raw.get("migratedTo"):
                continue
            entry = normalize_legacy(raw, name, tz_name)
            if entry and start <= entry["localDate"] <= end:
                entries.append(entry)
    return entries
