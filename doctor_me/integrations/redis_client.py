"""Optional Redis connection (fast counters and caches).

Redis is optional: when REDIS_URL is empty, get_redis() returns None and
callers keep using Firestore. Timeouts are short so a slow or unreachable Redis
costs a request at most ~1 s before the caller falls back.
"""
import redis

from doctor_me import config

# Raised by the client for connection problems, timeouts and server errors.
RedisError = redis.RedisError

_client = None


def get_redis():
    """Return the shared Redis client, or None when REDIS_URL is not set.

    Creating the client does not connect; the first command does.
    """
    global _client
    if not config.REDIS_URL:
        return None
    if _client is None:
        _client = redis.Redis.from_url(
            config.REDIS_URL,
            socket_connect_timeout=config.REDIS_TIMEOUT_SECONDS,
            socket_timeout=config.REDIS_TIMEOUT_SECONDS,
            health_check_interval=30,
            decode_responses=True,
        )
    return _client
