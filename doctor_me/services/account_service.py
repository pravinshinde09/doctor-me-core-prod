"""Consent, data export and account deletion (FutureImplementation.md §27). Phase 8.

USER_ROOTS is the single list of every per-user location. Export and deletion
both use it, so a new collection cannot be exported but forgotten at deletion
(or vice versa). tests/test_phase8.py checks it against every collection the
backend writes.

!!! CONSENT_TEXT and retention periods are placeholders pending legal review (§43 Q9). !!!
"""
import logging
from datetime import datetime

from firebase_admin import auth as firebase_auth

from doctor_me import config
from doctor_me.core import cache, timeutil
from doctor_me.integrations.firebase import get_app, get_db

logger = logging.getLogger(__name__)

# (collection, export?)  ->  path {collection}/{uid} (document + all sub-collections)
USER_ROOTS = (
    ("profiles", True),
    ("daily_reports", True),
    ("meals", True),
    ("symptoms", True),
    ("hydration", True),
    ("activities", True),
    ("daily_health_summaries", True),
    ("health_patterns", True),
    ("ai_predictions", True),
    ("ai_analysis_logs", True),
    ("users", True),             # legacy chat history (users/{uid}/chats)
    ("usage", False),            # internal quota counters
    ("food_detections", False),  # 24 h AI cache
    ("rate_limits", False),      # transient AI request windows
)

CONSENT_TEXT = {  # PLACEHOLDER pending legal review; bump config.CONSENT_VERSION when it changes
    "en": ("To create AI insights, Doctor Me sends a minimised summary of your recorded data (symptoms, sleep, "
           "meals, water, activity and relevant health conditions, without your name, email, phone, address or "
           "date of birth) to an external AI provider (OpenRouter and the model provider it uses). Insights are "
           "general wellness information, not a medical diagnosis. You can withdraw consent at any time under "
           "Privacy & data."),
    "hi": ("एआई जानकारी बनाने के लिए, डॉक्टर मी आपके दर्ज डेटा (लक्षण, नींद, भोजन, पानी, गतिविधि और संबंधित स्वास्थ्य "
           "स्थितियाँ; आपका नाम, ईमेल, फ़ोन, पता या जन्मतिथि नहीं) का संक्षिप्त सारांश एक बाहरी एआई प्रदाता (OpenRouter और "
           "उसके द्वारा उपयोग किया गया मॉडल प्रदाता) को भेजता है। यह सामान्य स्वास्थ्य जानकारी है, चिकित्सीय निदान नहीं। "
           "आप \"गोपनीयता और डेटा\" में कभी भी सहमति वापस ले सकते हैं।"),
}
RECENT_LOGIN_SECONDS = 10 * 60


# ---------------- consent ----------------
def consent_status(uid, db=None):
    db = db or get_db()
    snap = db.collection("profiles").document(uid).get()
    consent = ((snap.to_dict() or {}).get("aiConsent") or {}) if snap.exists else {}
    accepted = consent.get("version") == config.CONSENT_VERSION and consent.get("acceptedAt") is not None
    at = consent.get("acceptedAt")
    return {"accepted": accepted, "currentVersion": config.CONSENT_VERSION,
            "acceptedVersion": consent.get("version"),
            "acceptedAt": at.isoformat() if hasattr(at, "isoformat") else at,
            "text": CONSENT_TEXT}


def set_consent(uid, accepted, db=None):
    db = db or get_db()
    value = {"version": config.CONSENT_VERSION, "acceptedAt": timeutil.utcnow()} if accepted else None
    db.collection("profiles").document(uid).set({"aiConsent": value}, merge=True)
    return consent_status(uid, db)


# ---------------- export ----------------
def _jsonable(v):
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def _dump_document(ref):
    snap = ref.get()
    node = {"data": _jsonable(snap.to_dict()) if snap.exists else None}
    subs = {}
    for col in ref.collections():
        # list_documents() also returns "phantom" documents (no fields, only
        # sub-collections), which stream() skips; their children must be exported too.
        subs[col.id] = {d.id: _dump_document(d) for d in col.list_documents()}
    if subs:
        node["collections"] = subs
    return node


def export(uid, db=None):
    db = db or get_db()
    data = {name: _dump_document(db.collection(name).document(uid)) for name, include in USER_ROOTS if include}
    return {"exportedAt": timeutil.utcnow().isoformat(), "schema": "doctor-me-export-v1", "data": data}


# ---------------- deletion ----------------
def recent_login(auth_time):
    return isinstance(auth_time, (int, float)) and timeutil.utcnow().timestamp() - auth_time <= RECENT_LOGIN_SECONDS


def delete_account(uid, db=None, delete_auth_user=None):
    """Delete every per-user document, then the Firebase Auth user.
    Returns {"deletedRoots": [...], "authUserDeleted": bool}."""
    db = db or get_db()
    for name, _ in USER_ROOTS:
        db.recursive_delete(db.collection(name).document(uid))
    logger.info("Deleted all Firestore data for a user account")   # no uid in logs
    deleter = delete_auth_user or (lambda u: firebase_auth.delete_user(u, app=get_app()))
    try:
        deleter(uid)
        auth_deleted = True
    except firebase_auth.UserNotFoundError:
        auth_deleted = True
    except Exception:
        logger.exception("Firestore data deleted but the Firebase Auth user could not be deleted")
        auth_deleted = False
    # Cached copies (incl. the auth check's user record) must not outlive the account.
    cache.invalidate_user(uid, cache.ALL_USER_ENTRIES)
    return {"deletedRoots": [name for name, _ in USER_ROOTS], "authUserDeleted": auth_deleted}
