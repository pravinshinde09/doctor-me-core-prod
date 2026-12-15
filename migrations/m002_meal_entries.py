"""002 – Meals: meals/{uid}/{MealName}/{id} -> meals/{uid}/entries/{id}.

- MealName (English or Hindi label) -> mealType code; unknown names -> "unknown" (reported).
- localDate computed from the UTC timestamp in the user's timezone
  (profiles/{uid}.timezone, else catalog.DEFAULT_TIMEZONE).
- The canonical entry keeps the legacy document ID; existing entries are never overwritten.
- Legacy docs get `migratedTo` (re-runs skip them; readers stop double counting). Nothing is deleted.
"""
from doctor_me.core import catalog
from doctor_me.repositories import meal_repository
from doctor_me.repositories.profile_repository import get_timezone

NAME = "002_meal_entries"

def plan(db, uid):
    user = db.collection("meals").document(uid)
    tz_name = get_timezone(uid, db=db)
    existing = {d.id for d in user.collection(meal_repository.ENTRIES).stream()}
    writes = []
    stats = {"timezone": tz_name, "legacy_docs": 0, "already_migrated": 0,
             "no_timestamp": 0, "unknown_meal_name": 0, "entry_exists": 0}

    for sub in user.collections():
        if sub.id == meal_repository.ENTRIES:
            continue
        known = catalog.normalize_meal_type(sub.id) is not None
        for doc in sub.stream():
            raw = doc.to_dict() or {}
            if raw.get("migratedTo"):
                stats["already_migrated"] += 1
                continue
            entry = meal_repository.normalize_legacy(raw, sub.id, tz_name)
            if entry is None:
                stats["no_timestamp"] += 1
                continue
            stats["legacy_docs"] += 1
            if not known:
                stats["unknown_meal_name"] += 1
            if doc.id in existing:
                stats["entry_exists"] += 1
            else:
                writes.append(("create", f"meals/{uid}/entries/{doc.id}",
                               {**entry, "createdAt": raw.get("timestamp"),
                                "migratedFrom": f"{sub.id}/{doc.id}"}))
            writes.append(("mark", f"meals/{uid}/{sub.id}/{doc.id}",
                           {"migratedTo": f"entries/{doc.id}"}))
    return writes, stats


def users(db):
    return [d.id for d in db.collection("meals").list_documents()]
