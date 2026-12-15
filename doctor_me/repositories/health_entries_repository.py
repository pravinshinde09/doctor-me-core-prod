"""Per-user health entries: {collection}/{uid}/entries/{id}.

Used for symptoms, hydration and activities (FutureImplementation.md §8).
Every entry carries localDate/timezone computed at write time.
"""
from google.cloud.firestore_v1 import FieldFilter

from doctor_me.core import timeutil
from doctor_me.integrations.firebase import get_db

SYMPTOMS, HYDRATION, ACTIVITIES = "symptoms", "hydration", "activities"


def _entries(collection, uid, db=None):
    return (db or get_db()).collection(collection).document(uid).collection("entries")


def add(collection, uid, data, db=None):
    ref = _entries(collection, uid, db).document()
    body = {**data, "schemaVersion": 1, "createdAt": timeutil.utcnow()}
    ref.set(body)
    return ref.id, body


def get(collection, uid, entry_id, db=None):
    snap = _entries(collection, uid, db).document(entry_id).get()
    return snap.to_dict() if snap.exists else None


def update(collection, uid, entry_id, changes, db=None):
    _entries(collection, uid, db).document(entry_id).update({**changes, "updatedAt": timeutil.utcnow()})


def delete(collection, uid, entry_id, db=None):
    """Hard delete of the user's own entry (e.g. an accidental water log)."""
    ref = _entries(collection, uid, db).document(entry_id)
    if not ref.get().exists:
        return False
    ref.delete()
    return True


def list_for_dates(collection, uid, start, end, db=None):
    """Entries with localDate in [start, end] (inclusive), oldest first, with `id`."""
    docs = (_entries(collection, uid, db)
            .where(filter=FieldFilter("localDate", ">=", start))
            .where(filter=FieldFilter("localDate", "<=", end))
            .stream())
    items = [{"id": d.id, **(d.to_dict() or {})} for d in docs]
    return sorted(items, key=lambda e: str(e.get("createdAt") or ""))
