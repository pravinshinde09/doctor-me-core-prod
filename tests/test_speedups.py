"""Fewer Firestore/Firebase round trips per request: cached auth revocation check,
cached timezone, and range-only reads once legacy data is migrated."""
from types import SimpleNamespace

import pytest
from firebase_admin import auth as firebase_auth

from doctor_me import config
from doctor_me.core import auth, cache
from doctor_me.repositories import daily_report_repository, meal_repository, profile_repository
from doctor_me.services import account_service
from migrations import run as runner
from tests.test_migrations import seeded

# conftest replaces verify_token in every test; keep the real one.
REAL_VERIFY_TOKEN = auth.verify_token


# ---------------- auth revocation check ----------------
@pytest.fixture
def firebase_user(monkeypatch):
    """Fake Firebase: tokens are valid and issued at iat=2000 s; counts get_user calls."""
    user = SimpleNamespace(disabled=False, tokens_valid_after_timestamp=1_000_000, calls=0)

    def get_user(uid):
        user.calls += 1
        return user

    monkeypatch.setattr(auth, "get_app", lambda: None)
    monkeypatch.setattr(firebase_auth, "verify_id_token", lambda token, **_: {"uid": "alice", "iat": 2000})
    monkeypatch.setattr(firebase_auth, "get_user", get_user)
    monkeypatch.setattr(config, "AUTH_CHECK_REVOKED", True)
    return user


def test_revocation_check_is_cached_in_redis(firebase_user, fake_redis):
    assert REAL_VERIFY_TOKEN("t")["uid"] == "alice"
    assert REAL_VERIFY_TOKEN("t")["uid"] == "alice"
    assert firebase_user.calls == 1
    assert 0 < fake_redis.ttl(cache.user_key(cache.AUTH_USER, "alice")) <= config.AUTH_REVOCATION_CACHE_SECONDS


def test_revocation_check_without_redis_asks_firebase_every_time(firebase_user):
    REAL_VERIFY_TOKEN("t")
    REAL_VERIFY_TOKEN("t")
    assert firebase_user.calls == 2


def test_revoked_and_disabled_users_are_rejected(firebase_user):
    firebase_user.tokens_valid_after_timestamp = 3_000_000   # revoked after the token was issued
    with pytest.raises(firebase_auth.RevokedIdTokenError):
        REAL_VERIFY_TOKEN("t")
    firebase_user.tokens_valid_after_timestamp = 0
    firebase_user.disabled = True
    with pytest.raises(firebase_auth.UserDisabledError):
        REAL_VERIFY_TOKEN("t")


def test_check_can_be_turned_off(firebase_user, monkeypatch):
    monkeypatch.setattr(config, "AUTH_CHECK_REVOKED", False)
    REAL_VERIFY_TOKEN("t")
    assert firebase_user.calls == 0


def test_token_of_deleted_account_is_401(client, monkeypatch):
    def deleted(_token):
        raise firebase_auth.UserNotFoundError("no user")
    monkeypatch.setattr(auth, "verify_token", deleted)
    res = client.get("/api/health/symptoms", headers={"Authorization": "Bearer token-alice"})
    assert res.status_code == 401


# ---------------- timezone ----------------
def test_timezone_is_cached_in_redis(fake_db, fake_redis):
    fake_db.seed("profiles/alice", {"timezone": "Europe/London"})
    assert profile_repository.get_timezone("alice") == "Europe/London"
    fake_db.seed("profiles/alice", {"timezone": "Asia/Tokyo"})
    assert profile_repository.get_timezone("alice") == "Europe/London"   # reused until the TTL
    cache.invalidate_user("alice", (cache.TIMEZONE,))
    assert profile_repository.get_timezone("alice") == "Asia/Tokyo"


def test_timezone_without_redis_is_read_every_time(fake_db):
    fake_db.seed("profiles/alice", {"timezone": "Europe/London"})
    assert profile_repository.get_timezone("alice") == "Europe/London"
    fake_db.seed("profiles/alice", {"timezone": "Asia/Tokyo"})
    assert profile_repository.get_timezone("alice") == "Asia/Tokyo"


def test_timezone_cache_does_not_touch_health_data_invalidation(fake_db, fake_redis):
    """Ordinary writes clear only the health-data entries, not timezone/auth."""
    fake_redis.set(cache.user_key(cache.TIMEZONE, "alice"), '"Europe/London"')
    cache.invalidate_user("alice")
    assert fake_redis.get(cache.user_key(cache.TIMEZONE, "alice")) is not None


def test_account_deletion_clears_every_cached_entry(fake_db, fake_redis):
    for entry in cache.ALL_USER_ENTRIES:
        fake_redis.set(cache.user_key(entry, "alice"), "{}")
    fake_redis.set(cache.user_key(cache.TIMEZONE, "bob"), '"Asia/Kolkata"')
    account_service.delete_account("alice", delete_auth_user=lambda _uid: None)
    assert all(fake_redis.get(cache.user_key(e, "alice")) is None for e in cache.ALL_USER_ENTRIES)
    assert fake_redis.get(cache.user_key(cache.TIMEZONE, "bob")) is not None


# ---------------- legacy data migrated ----------------
class CountingDB:
    """Wraps the fake DB and records every collection path that is streamed."""

    def __init__(self, db):
        self.db, self.streamed = db, []

    def __getattr__(self, name):
        return getattr(self.db, name)

    def collection(self, name):
        return _Counting(self.db.collection(name), self.streamed)


class _Counting:
    def __init__(self, inner, log):
        self.inner, self.log = inner, log

    def __getattr__(self, name):
        attr = getattr(self.inner, name)
        if name == "stream":
            def stream(*a, **k):
                self.log.append((getattr(self.inner, "path", None), bool(getattr(self.inner, "filters", ()))))
                return attr(*a, **k)
            return stream
        if callable(attr):
            return lambda *a, **k: _Counting(attr(*a, **k), self.log)
        return attr


@pytest.mark.parametrize("migrated", [False, True])
def test_readers_give_the_same_result_with_and_without_the_flag(monkeypatch, migrated):
    db = seeded()
    runner.run(db, ["001", "002"], apply=True, out=lambda *_: None)
    monkeypatch.setattr(config, "LEGACY_DATA_MIGRATED", migrated)

    dates = [r["date"] for r in daily_report_repository.list_reports("alice", "2026-10-01", "2026-10-08", db=db)]
    assert dates == ["2026-10-06", "2026-10-07"]
    assert [r["date"] for r in daily_report_repository.list_reports(
        "alice", "2026-10-07", "2026-10-07", db=db)] == ["2026-10-07"]

    entries = meal_repository.list_entries("alice", "2026-10-01", "2026-10-08", "Asia/Kolkata", db=db)
    assert sorted(e["food"] for e in entries) == ["?", "Poha"]


def test_migrated_flag_reads_only_the_range_and_skips_legacy_meals(monkeypatch):
    db = seeded()
    runner.run(db, ["001", "002"], apply=True, out=lambda *_: None)
    monkeypatch.setattr(config, "LEGACY_DATA_MIGRATED", True)
    counting = CountingDB(db)

    daily_report_repository.list_reports("alice", "2026-10-01", "2026-10-08", db=counting)
    meal_repository.list_entries("alice", "2026-10-01", "2026-10-08", "Asia/Kolkata", db=counting)

    assert len(counting.streamed) == 2                   # one report query + one meal query
    assert all(filtered for _, filtered in counting.streamed)

