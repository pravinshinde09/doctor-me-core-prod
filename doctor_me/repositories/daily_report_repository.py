"""Daily reports: daily_reports/{uid}/reports/{docId}.

Canonical (schemaVersion 2): docId = YYYY-MM-DD, written by the app.
Legacy: auto-ID docs with dd-MM-yyyy dates, string numbers, prefixed enums.
Readers normalise both; legacy docs already migrated (`migratedTo`) are skipped.
"""
from datetime import datetime, timezone

from google.cloud.firestore_v1 import FieldFilter

from doctor_me import config
from doctor_me.core import catalog, timeutil
from doctor_me.integrations.firebase import get_db

_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def normalize_report(raw):
    """Canonical dict for a stored report (legacy or canonical), or None if the date is unusable."""
    raw = raw or {}
    date = timeutil.normalize_date(raw.get("date"))
    if date is None:
        return None
    sleep = timeutil.normalize_time(raw.get("sleepTimePreviousNight"))
    wake = timeutil.normalize_time(raw.get("wakeUpTime"))
    duration = timeutil.to_number(raw.get("sleepDurationHours"))
    if duration is None and sleep and wake:
        mins = (int(wake[:2]) * 60 + int(wake[3:])) - (int(sleep[:2]) * 60 + int(sleep[3:]))
        duration = round((mins % (24 * 60)) / 60, 1)
    gap = timeutil.to_number(raw.get("dinnerToSleepGapMinutes"))

    report = {
        "schemaVersion": 2,
        "date": date,
        "sleepTimePreviousNight": sleep,
        "wakeUpTime": wake,
        "sleepDurationHours": duration,
        "oralCareMethod": raw.get("oralCareMethod") or "",
        "totalScreenTimeHours": timeutil.to_number(raw.get("totalScreenTimeHours")),
        "screenBeforeSleep": raw.get("screenBeforeSleep") is True,
        "outdoorExposure": raw.get("outdoorExposure") is True,
        "dinnerToSleepGapMinutes": int(round(gap)) if gap is not None else None,
        "notes": raw.get("notes") or "",
        # Daily check-in: explicit "no symptoms today" (absence of entries is NOT this).
        "noSymptomsConfirmed": raw.get("noSymptomsConfirmed") is True,
    }
    for field in catalog.REPORT_ENUMS:
        report[field] = catalog.normalize_report_enum(field, raw.get(field))
    return report


def is_canonical(doc_id, raw):
    return (raw or {}).get("schemaVersion") == 2 and doc_id == (raw or {}).get("date")


def _created(raw):
    ts = (raw or {}).get("createdAt")
    return timeutil.as_utc(ts) if isinstance(ts, datetime) else _EPOCH


def list_reports(uid, start=None, end=None, db=None):
    """One canonical report per date (canonical doc wins over legacy; newest legacy wins
    among duplicates), optionally limited to the inclusive YYYY-MM-DD range."""
    db = db or get_db()
    query = db.collection("daily_reports").document(uid).collection("reports")
    if config.LEGACY_DATA_MIGRATED:
        # Every report has a canonical YYYY-MM-DD `date`, so only the range is read
        # instead of the user's whole history. Legacy dates (dd-MM-yyyy) never fall
        # inside a YYYY-MM-DD range, and migrated legacy docs are skipped anyway.
        if start:
            query = query.where(filter=FieldFilter("date", ">=", start))
        if end:
            query = query.where(filter=FieldFilter("date", "<=", end))
    best = {}  # date -> (rank, createdAt, report)
    for doc in query.stream():
        raw = doc.to_dict() or {}
        if raw.get("migratedTo"):
            continue
        report = normalize_report(raw)
        if report is None:
            continue
        key = (1 if is_canonical(doc.id, raw) else 0, _created(raw))
        current = best.get(report["date"])
        if current is None or key > current[0]:
            best[report["date"]] = (key, report)

    reports = [r for _, r in best.values()]
    if start:
        reports = [r for r in reports if r["date"] >= start]
    if end:
        reports = [r for r in reports if r["date"] <= end]
    return sorted(reports, key=lambda r: r["date"])
