"""003 – Profiles: translated/Hindi-digit values -> stable values.

- medical.bmiCategory label (EN or HI) -> code (underweight|normal|overweight|obese).
- dob, age, mobile, medical.weight, medical.height: Devanagari digits -> ASCII.
Only changed fields are written. Nothing is deleted.
"""
from doctor_me.core import catalog, timeutil

NAME = "003_profile_codes"

def _changes(raw):
    changes = {}
    for field in ("dob", "age", "mobile"):
        v = raw.get(field)
        if isinstance(v, str) and timeutil.ascii_digits(v) != v:
            changes[field] = timeutil.ascii_digits(v)
    medical = raw.get("medical") or {}
    for field in ("weight", "height"):
        v = medical.get(field)
        if isinstance(v, str) and timeutil.ascii_digits(v) != v:
            changes[f"medical.{field}"] = timeutil.ascii_digits(v)
    cat = medical.get("bmiCategory")
    if isinstance(cat, str) and cat not in catalog.BMI_CATEGORIES:
        code = catalog.LEGACY_BMI_LABELS.get(cat.strip())
        if code:
            changes["medical.bmiCategory"] = code
    return changes

def plan(db, uid):
    snap = db.collection("profiles").document(uid).get()
    if not snap.exists:
        return [], {"profiles": 0}
    changes = _changes(snap.to_dict() or {})
    stats = {"profiles": 1, "fields_changed": sorted(changes)}
    return ([("update", f"profiles/{uid}", changes)] if changes else []), stats


def users(db):
    return [d.id for d in db.collection("profiles").stream()]
