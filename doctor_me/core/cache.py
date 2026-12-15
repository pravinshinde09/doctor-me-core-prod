"""Short-lived cache in Redis for data that is expensive to rebuild: per-user entries
(user_key) and entries shared by all users (shared_key), which must hold no user data.

Fail-soft: without REDIS_URL, or when Redis errors, reads miss and writes are
skipped, so callers simply rebuild from Firestore.

Freshness: every successful write request made through this API clears the
user's cached entries (see register_cache_invalidation). Data the app writes
straight to Firestore (profiles, daily_reports) is not seen here, so entries
also expire after a short TTL. Never cache anything whose staleness could
override a privacy decision (e.g. AI consent): check that live.
"""
import hashlib
import json
import logging

from flask import g, request

from doctor_me.integrations.redis_client import RedisError, get_redis

logger = logging.getLogger(__name__)

CHAT_CONTEXT = "chat_context"
AUTH_USER = "auth_user"     # disabled flag + tokens-valid-after time (core.auth)
TIMEZONE = "timezone"       # profiles/{uid}.timezone (profile_repository)
# Per-user entries built from health data; cleared when the user changes their data.
USER_ENTRIES = (CHAT_CONTEXT,)
# Every per-user entry; all are cleared when the account is deleted.
ALL_USER_ENTRIES = (CHAT_CONTEXT, AUTH_USER, TIMEZONE)

# Write endpoints that do not change any cached input (no health data stored).
_NO_DATA_CHANGE_ENDPOINTS = frozenset({
    "chat.chat",            # AI reply only
    "chat.chat_stream",     # AI reply only (streamed)
    "reports.analyze",      # daily note: AI reply only
    "meal.detect_food",     # stores a food-photo detection, not a meal
})


def user_key(entry, uid):
    return f"cache:{entry}:{uid}"


def shared_key(entry, *parts):
    """Key for an entry shared by all users; `parts` are hashed, never stored as text."""
    raw = json.dumps(parts, ensure_ascii=False)
    return f"cache:{entry}:{hashlib.sha256(raw.encode()).hexdigest()}"


def get_json(key):
    client = get_redis()
    if client is None:
        return None
    try:
        raw = client.get(key)
    except RedisError:
        logger.warning("cache read failed; rebuilding from Firestore", exc_info=True)
        return None
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def set_json(key, value, ttl_seconds):
    client = get_redis()
    if client is None or ttl_seconds <= 0:
        return
    try:
        client.set(key, json.dumps(value, ensure_ascii=False), ex=ttl_seconds)
    except RedisError:
        logger.warning("cache write failed", exc_info=True)


def invalidate_user(uid, entries=USER_ENTRIES):
    client = get_redis()
    if client is None:
        return
    try:
        client.delete(*(user_key(entry, uid) for entry in entries))
    except RedisError:
        # Entries still expire on their own after their TTL.
        logger.warning("cache invalidation failed", exc_info=True)

   
def register_cache_invalidation(app):
    @app.after_request
    def invalidate_after_write(response):
        uid = getattr(g, "uid", None)
        if (uid and request.method in ("POST", "PUT", "PATCH", "DELETE")
                and response.status_code < 400
                and request.endpoint not in _NO_DATA_CHANGE_ENDPOINTS):
            invalidate_user(uid)
        return response
