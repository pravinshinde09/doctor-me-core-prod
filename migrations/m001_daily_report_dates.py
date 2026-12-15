"""001 – Daily reports: legacy auto-ID docs -> daily_reports/{uid}/reports/{YYYY-MM-DD}.

- Normalises dates, times, numbers and enums (schemaVersion 2).
- Several legacy reports on one date: the newest (createdAt) becomes canonical;
  the others are listed in `mergedFrom`.
- A canonical doc that already exists is never overwritten.
- Every processed legacy doc gets `migratedTo` (so re-runs skip it). Nothing is deleted.
"""
from datetime import datetime, timezone

from doctor_me.repositories.daily_report_repository import is_canonical, normalize_report

NAME = "001_daily_report_dates"
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def _created(raw):
    ts = raw.get("createdAt")
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    return _EPOCH


def plan(db, uid):
    """Return (writes, stats). writes = [(op, path, data)] with op 'create'|'mark'."""
    col = db.collection("daily_reports").document(uid).collection("reports")
    canonical_ids, by_date, stats = set(), {}, {"unparseable_date": 0, "already_migrated": 0}

    for doc in col.stream():
        raw = doc.to_dict() or {}
        if is_canonical(doc.id, raw):
            canonical_ids.add(doc.id)
            continue
        if raw.get("migratedTo"):
            stats["already_migrated"] += 1
            continue
        report = normalize_report(raw)
        if report is None:
            stats["unparseable_date"] += 1
            continue
        by_date.setdefault(report["date"], []).append((doc, raw, report))

    writes = []
    stats.update(legacy_dates=len(by_date), duplicates_merged=0, canonical_exists=0)
    for date, items in by_date.items():
        items.sort(key=lambda i: _created(i[1]), reverse=True)
        target = f"daily_reports/{uid}/reports/{date}"
        if date in canonical_ids:
            stats["canonical_exists"] += 1
        else:
            newest_doc, newest_raw, report = items[0]
            body = {
                **report,
                "userId": uid,
                "createdAt": newest_raw.get("createdAt"),
                "migratedFrom": newest_doc.id,
            }
            if len(items) > 1:
                body["mergedFrom"] = [d.id for d, _, _ in items[1:]]
                stats["duplicates_merged"] += len(items) - 1 
            writes.append(("create", target, body))
        for doc, _, _ in items:
            writes.append(("mark", f"daily_reports/{uid}/reports/{doc.id}", {"migratedTo": date}))
    return writes, stats


def users(db):
    return [d.id for d in db.collection("daily_reports").list_documents()]
