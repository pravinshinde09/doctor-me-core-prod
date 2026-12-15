import os
import sys

import pytest

# Tests must never use real credentials or call real services.
# Set before importing the app (load_dotenv does not override existing values).
os.environ["OPENROUTER_API_KEY"] = "test-key"
os.environ["APP_ENV"] = "production"
os.environ["ALLOWED_ORIGINS"] = "https://app.example.com"
os.environ["REDIS_URL"] = ""  # a developer's .env must not point tests at a real Redis

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from firebase_admin import auth as firebase_auth  # noqa: E402

from doctor_me import create_app  # noqa: E402
from doctor_me.core import auth as auth_module  # noqa: E402

# Fake Firebase ID tokens: "token-<uid>" is valid for <uid>.
ALICE = {"Authorization": "Bearer token-alice"}
BOB = {"Authorization": "Bearer token-bob"}
ALICE_RECENT = {"Authorization": "Bearer recent-alice"}


def fake_verify_token(token):
    if token == "revoked":
        raise firebase_auth.RevokedIdTokenError("revoked")
    if token == "expired":
        raise firebase_auth.ExpiredIdTokenError("expired", cause=None)
    if token.startswith("token-"):                 # signed in long ago
        return {"uid": token[len("token-"):], "auth_time": 1_000_000_000}
    if token.startswith("recent-"):                # signed in just now
        import time
        return {"uid": token[len("recent-"):], "auth_time": int(time.time())}
    raise firebase_auth.InvalidIdTokenError("invalid")


@pytest.fixture(autouse=True)
def fake_firebase_auth(monkeypatch):
    monkeypatch.setattr(auth_module, "verify_token", fake_verify_token)


from doctor_me.integrations import firebase as firebase_config  # noqa: E402

_REAL_GET_DB = firebase_config.get_db
_REAL_GET_APP = firebase_config.get_app


def _real_firestore_blocked(*_args, **_kwargs):
    raise RuntimeError("Test tried to use the REAL Firestore. Use the fake_db fixture.")


def _get_db_holders():
    """Every loaded module that imported get_db/get_app from firebase_config."""
    holders = []
    for module in list(sys.modules.values()):
        for attr, real in (("get_db", _REAL_GET_DB), ("get_app", _REAL_GET_APP)):
            if module is not None and getattr(module, attr, None) in (real, _real_firestore_blocked):
                holders.append((module, attr))
    return holders


@pytest.fixture(autouse=True)
def block_real_firestore(monkeypatch):
    """Safety net: no test may reach production Firestore (2026-10-08 incident)."""
    for module, attr in _get_db_holders():
        monkeypatch.setattr(module, attr, _real_firestore_blocked)


@pytest.fixture(autouse=True)
def block_real_network(monkeypatch):
    """Safety net: no test may call a real AI provider or any HTTP endpoint."""
    import requests

    def _blocked(*_args, **_kwargs):
        raise RuntimeError("Test tried to make a REAL network call. Use a fake provider.")

    for name in ("get", "post", "put", "patch", "delete", "request"):
        monkeypatch.setattr(requests, name, _blocked)
    monkeypatch.setattr(requests.Session, "request", _blocked)

    from doctor_me.services import ai_provider

    class _BlockedProvider:
        name = "blocked"
        model = "blocked"

        def analyze(self, *a, **k):
            raise RuntimeError("Test reached the real AI provider. Use set_provider(fake).")

    monkeypatch.setattr(ai_provider, "_provider", _BlockedProvider())


@pytest.fixture(autouse=True)
def block_real_redis(monkeypatch):
    """Safety net: no test may connect to a real Redis server. Use fake_redis."""
    import redis

    def _blocked(*_args, **_kwargs):
        raise RuntimeError("Test tried to connect to a REAL Redis. Use the fake_redis fixture.")

    monkeypatch.setattr(redis.Redis, "from_url", _blocked)


@pytest.fixture
def fake_redis(monkeypatch):
    """In-memory Redis wired into every module that uses get_redis."""
    import fakeredis

    from doctor_me.integrations import redis_client

    client = fakeredis.FakeRedis(decode_responses=True)
    real_get_redis = redis_client.get_redis
    for module in list(sys.modules.values()):
        if module is not None and getattr(module, "get_redis", None) is real_get_redis:
            monkeypatch.setattr(module, "get_redis", lambda: client)
    return client


@pytest.fixture
def fake_db(monkeypatch):
    """In-memory Firestore wired into every module that uses get_db."""
    from tests.fake_firestore import FakeDB

    db = FakeDB()
    for module, attr in _get_db_holders():
        if attr == "get_db":
            monkeypatch.setattr(module, attr, lambda: db)
    return db


@pytest.fixture
def fixed_now(monkeypatch):
    """Freeze 'now' at 2026-10-08 06:30 UTC (= 12:00 in Asia/Kolkata)."""
    from datetime import datetime, timezone

    from doctor_me.core import timeutil

    now = datetime(2026, 10, 8, 6, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(timeutil, "utcnow", lambda: now)
    return now


# One app for the whole run, built before the safety-net fixtures scan sys.modules.
APP = create_app({"TESTING": True, "RATE_LIMIT_ENABLED": False})


@pytest.fixture
def app():
    return APP


@pytest.fixture
def client(app):
    with app.test_client() as c:
        yield c
