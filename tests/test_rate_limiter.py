import pytest

from doctor_me.core.rate_limiter import RateLimitExceeded, enforce


def test_rate_limit_uses_fixed_window(fake_db, monkeypatch):
    monkeypatch.setattr("doctor_me.core.rate_limiter.time.time", lambda: 120)

    enforce("alice", "chat", limit=2, window_seconds=60, db=fake_db)
    enforce("alice", "chat", limit=2, window_seconds=60, db=fake_db)

    with pytest.raises(RateLimitExceeded) as error:
        enforce("alice", "chat", limit=2, window_seconds=60, db=fake_db)

    assert error.value.retry_after == 60
    assert fake_db.read("rate_limits/alice/windows/chat-2")["count"] == 2


def test_rate_limit_resets_for_new_window(fake_db, monkeypatch):
    monkeypatch.setattr("doctor_me.core.rate_limiter.time.time", lambda: 120)
    enforce("alice", "chat", limit=1, window_seconds=60, db=fake_db)

    monkeypatch.setattr("doctor_me.core.rate_limiter.time.time", lambda: 180)
    enforce("alice", "chat", limit=1, window_seconds=60, db=fake_db)

    assert fake_db.read("rate_limits/alice/windows/chat-3")["count"] == 1


# ---------------- Redis store ----------------
def _freeze(monkeypatch, now):
    monkeypatch.setattr("doctor_me.core.rate_limiter.time.time", lambda: now)


def test_redis_rate_limit_uses_fixed_window(fake_redis, monkeypatch):
    _freeze(monkeypatch, 120)

    enforce("alice", "chat", limit=2, window_seconds=60, redis_client=fake_redis)
    enforce("alice", "chat", limit=2, window_seconds=60, redis_client=fake_redis)

    with pytest.raises(RateLimitExceeded) as error:
        enforce("alice", "chat", limit=2, window_seconds=60, redis_client=fake_redis)

    assert error.value.retry_after == 60
    assert fake_redis.get("rate_limit:alice:chat:2") == "3"
    # Keys clean themselves up shortly after the window ends; no purge job needed.
    assert 60 < fake_redis.ttl("rate_limit:alice:chat:2") <= 65


def test_redis_rate_limit_resets_for_new_window(fake_redis, monkeypatch):
    _freeze(monkeypatch, 120)
    enforce("alice", "chat", limit=1, window_seconds=60, redis_client=fake_redis)

    _freeze(monkeypatch, 180)
    enforce("alice", "chat", limit=1, window_seconds=60, redis_client=fake_redis)


def test_redis_counts_users_and_buckets_separately(fake_redis, monkeypatch):
    _freeze(monkeypatch, 120)
    enforce("alice", "chat", limit=1, window_seconds=60, redis_client=fake_redis)
    enforce("bob", "chat", limit=1, window_seconds=60, redis_client=fake_redis)
    enforce("alice", "meal", limit=1, window_seconds=60, redis_client=fake_redis)


def test_configured_redis_is_used_instead_of_firestore(fake_redis, fake_db, monkeypatch):
    _freeze(monkeypatch, 120)

    enforce("alice", "chat", limit=1, window_seconds=60)
    with pytest.raises(RateLimitExceeded):
        enforce("alice", "chat", limit=1, window_seconds=60)

    assert fake_redis.get("rate_limit:alice:chat:2") == "2"
    assert fake_db.paths("rate_limits") == []


def test_unreachable_redis_falls_back_to_firestore(fake_db, monkeypatch, caplog):
    import redis

    class _DownRedis:
        def pipeline(self, transaction=True):
            raise redis.ConnectionError("connection refused")

    monkeypatch.setattr("doctor_me.core.rate_limiter.get_redis", lambda: _DownRedis())
    _freeze(monkeypatch, 120)

    enforce("alice", "chat", limit=1, window_seconds=60)
    with pytest.raises(RateLimitExceeded):
        enforce("alice", "chat", limit=1, window_seconds=60)

    assert fake_db.read("rate_limits/alice/windows/chat-2")["count"] == 1
    assert "falling back to Firestore" in caplog.text


def test_without_redis_url_firestore_is_used(fake_db, monkeypatch):
    from doctor_me.integrations import redis_client

    assert redis_client.get_redis() is None  # REDIS_URL is empty in tests
    _freeze(monkeypatch, 120)
    enforce("alice", "chat", limit=1, window_seconds=60)
    assert fake_db.read("rate_limits/alice/windows/chat-2")["count"] == 1
