from doctor_me import config
from doctor_me.core import cache, catalog
from doctor_me.integrations.firebase import get_db


def get_timezone(uid, db=None):
    """User's IANA timezone from profiles/{uid}.timezone, else the default.

    Read on almost every request, so it is reused from Redis for
    config.TIMEZONE_CACHE_SECONDS (read from Firestore every time without Redis).
    """
    key = cache.user_key(cache.TIMEZONE, uid)
    cached = cache.get_json(key)
    if isinstance(cached, str) and cached:
        return cached
    db = db or get_db()
    snap = db.collection("profiles").document(uid).get()
    tz_name = ((snap.to_dict() or {}).get("timezone") if snap.exists else None) or catalog.DEFAULT_TIMEZONE
    cache.set_json(key, tz_name, config.TIMEZONE_CACHE_SECONDS)
    return tz_name


def get_profile(uid, db=None):
    """profiles/{uid} as a dict ({} if missing)."""
    db = db or get_db()
    snap = db.collection("profiles").document(uid).get()
    return (snap.to_dict() or {}) if snap.exists else {}
