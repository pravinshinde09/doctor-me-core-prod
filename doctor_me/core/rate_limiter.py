"""Per-user fixed-window rate limiting for expensive AI operations.

Counters live in Redis when REDIS_URL is set (one INCR per request, keys expire
on their own). Without Redis, or when Redis errors or times out, the same
window is counted atomically in Firestore, so limits always apply.
"""
import logging
import time

from flask import current_app
from google.cloud import firestore

from doctor_me.integrations.firebase import get_db
from doctor_me.integrations.redis_client import RedisError, get_redis

logger = logging.getLogger(__name__)

# Keys outlive their window slightly so a request at the edge is still counted.
REDIS_KEY_GRACE_SECONDS = 5


class RateLimitExceeded(Exception):
    def __init__(self, retry_after):
        super().__init__("rate limit exceeded")
        self.retry_after = max(1, int(retry_after))


def _window(now, window_seconds):
    return int(now // window_seconds)


def enforce(uid, bucket, limit, window_seconds, db=None, redis_client=None):
    """Consume one request from the current window, or raise RateLimitExceeded.

    Passing `db` forces the Firestore store; passing `redis_client` forces Redis.
    """
    if db is None and redis_client is None:
        try:
            if not current_app.config.get("RATE_LIMIT_ENABLED", True):
                return
        except RuntimeError:  # outside an app context (CLI, unit tests): always enforce
            pass

    now = time.time()
    window = _window(now, window_seconds)
    reset_in = window_seconds - int(now % window_seconds)

    if db is None:
        client = redis_client if redis_client is not None else get_redis()
        if client is not None:
            try:
                _enforce_redis(client, uid, bucket, limit, window_seconds, window, reset_in)
                return
            except RedisError:
                logger.warning("Redis rate limit unavailable; falling back to Firestore",
                               exc_info=True)

    _enforce_firestore(db or get_db(), uid, bucket, limit, window, reset_in, now)


def _enforce_redis(client, uid, bucket, limit, window_seconds, window, reset_in):
    key = f"rate_limit:{uid}:{bucket}:{window}"
    pipe = client.pipeline(transaction=True)
    pipe.incr(key)
    pipe.expire(key, window_seconds + REDIS_KEY_GRACE_SECONDS)
    count, _ = pipe.execute()
    if count > limit:
        raise RateLimitExceeded(reset_in)


def _enforce_firestore(db, uid, bucket, limit, window, reset_in, now):
    ref = db.collection("rate_limits").document(uid).collection("windows").document(
        f"{bucket}-{window}"
    )

    if hasattr(db, "transaction"):
        # @transactional begins the transaction, retries on contention, and
        # rolls back when RateLimitExceeded is raised inside it.
        @firestore.transactional
        def consume(transaction):
            snapshot = ref.get(transaction=transaction)
            current = snapshot.to_dict() if snapshot.exists else {}
            count = int(current.get("count", 0))
            if count >= limit:
                raise RateLimitExceeded(reset_in)
            transaction.set(ref, {"bucket": bucket, "count": count + 1,
                                   "window": window, "updatedAt": now})

        consume(db.transaction())
        return

    # Test doubles may not implement transactions. Production Firestore always does.
    current = ref.get().to_dict() or {}
    count = int(current.get("count", 0))
    if count >= limit:
        raise RateLimitExceeded(reset_in)
    ref.set({"bucket": bucket, "count": count + 1, "window": window, "updatedAt": now})
