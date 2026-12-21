"""Security review 2026-12-21: limits on AI-backed input and response headers."""
import io

import pytest

from doctor_me import config, create_app
from doctor_me.api import meals as meals_api
from doctor_me.api import reports as reports_api
from doctor_me.core import rate_limiter
from doctor_me.services import daily_note_service
from tests.conftest import ALICE
from tests.test_chat_context import CONSENT

DAY = {"meals": [{"meal_type": "lunch", "food_name": "dal rice"}]}


@pytest.fixture
def note_ai(monkeypatch):
    """Counts the daily note's AI calls (no network)."""
    calls = {"classify": [], "note": 0}

    def classify(meal):
        calls["classify"].append(meal)
        return "Healthy"

    def call_llm(_prompt, **_kwargs):
        calls["note"] += 1
        return "A fine day."

    monkeypatch.setattr(daily_note_service, "classify_meal_with_llm", classify)
    monkeypatch.setattr(daily_note_service, "call_llm", call_llm)
    return calls


# ---------------- daily note (/analyze) ----------------
def test_daily_note_is_rate_limited_before_any_ai_call(client, fake_db, note_ai, monkeypatch):
    fake_db.seed("profiles/alice", CONSENT)
    buckets = []

    def limited(uid, bucket, limit, window):
        buckets.append((uid, bucket, limit))
        raise rate_limiter.RateLimitExceeded(30)

    monkeypatch.setattr(reports_api, "enforce_rate_limit", limited)
    res = client.post("/analyze", json=DAY, headers=ALICE)
    assert res.status_code == 429 and res.get_json()["code"] == "rate_limited"
    assert buckets == [("alice", "note", config.AI_RATE_LIMIT_NOTE)]
    assert note_ai == {"classify": [], "note": 0}


def test_daily_note_sends_at_most_a_days_meals_to_the_ai(client, fake_db, note_ai):
    fake_db.seed("profiles/alice", CONSENT)
    meals = [{"food_name": f"food {i} " + "x" * 300} for i in range(200)]
    body = {"meals": meals[:40]}          # stays under the 20 KB body limit
    res = client.post("/analyze", json=body, headers=ALICE)
    assert res.status_code == 200
    assert len(note_ai["classify"]) == daily_note_service.DAILY_NOTE_MAX_MEALS
    assert all(len(m) <= daily_note_service.DAILY_NOTE_MAX_FOOD_CHARS for m in note_ai["classify"])
    assert note_ai["note"] == 1


def test_daily_note_size_limit_also_applies_to_chunked_bodies(client, fake_db, note_ai):
    fake_db.seed("profiles/alice", CONSENT)
    body = b'{"notes": "' + b"x" * 30_000 + b'"}'
    res = client.post("/analyze", input_stream=io.BytesIO(body), content_type="application/json",
                      headers=ALICE,
                      environ_overrides={"wsgi.input_terminated": True, "HTTP_TRANSFER_ENCODING": "chunked"})
    assert res.status_code == 413
    assert note_ai == {"classify": [], "note": 0}


# ---------------- add-meal input ----------------
@pytest.fixture
def meal_ai(monkeypatch, fake_db):
    fake_db.seed("profiles/alice", {"timezone": "Asia/Kolkata"})
    calls = []
    monkeypatch.setattr(meals_api, "get_nutrition_from_llm", lambda *a: calls.append(a) or {"protein": 5})
    return calls


@pytest.mark.parametrize("change", [
    {"food": "x" * (meals_api.MAX_FOOD_CHARS + 1)},
    {"food": ["Dal"]},
    {"food": {"name": "Dal"}},
    {"unit": "u" * (meals_api.MAX_UNIT_CHARS + 1)},
    {"unit": 5},
    {"quantity": "9" * (meals_api.MAX_QUANTITY_CHARS + 1)},
    {"quantity": "-1"},
    {"quantity": "inf"},
    {"quantity": "nan"},
    {"quantity": meals_api.MAX_QUANTITY + 1},
    {"quantity": True},
    {"quantity": [1]},
    {"detectionId": "a/items/b"},
    {"detectionId": "d" * (meals_api.MAX_DETECTION_ID_CHARS + 1)},
    {"detectionId": 7},
])
def test_add_meal_rejects_bad_input_before_the_ai(client, fake_db, meal_ai, change):
    body = {"food": "Dal", "quantity": "1", "unit": "bowl", "mealType": "lunch", **change}
    res = client.post("/api/add-meal", json=body, headers=ALICE)
    assert res.status_code == 400 and "error" in res.get_json()
    assert meal_ai == [] and fake_db.paths("meals/alice/entries") == []


@pytest.mark.parametrize("change", [
    {},
    {"quantity": "250", "unit": "g"},
    {"quantity": 2},
    {"quantity": "आधा"},                  # short text is still allowed
    {"quantity": "२"},                    # Hindi digits
    {"food": "  Poha  "},
    {"food": "x" * meals_api.MAX_FOOD_CHARS},
])
def test_add_meal_accepts_normal_input(client, fake_db, meal_ai, change):
    body = {"food": "Dal", "quantity": "1", "unit": "bowl", "mealType": "lunch", **change}
    res = client.post("/api/add-meal", json=body, headers=ALICE)
    assert res.status_code == 200
    assert len(meal_ai) == 1 and len(fake_db.paths("meals/alice/entries")) == 1


def test_add_meal_skipped_needs_no_food(client, fake_db, meal_ai):
    res = client.post("/api/add-meal", json={"mealType": "lunch", "skipped": True}, headers=ALICE)
    assert res.status_code == 200 and meal_ai == []


# ---------------- response headers ----------------
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


@pytest.mark.parametrize("method, path, headers", [
    ("get", "/healthz", {}),
    ("get", "/api/health/history", {}),                  # 401
    ("get", "/no-such-route", {}),                       # 404
    ("post", "/api/add-meal", ALICE),                    # 400
])
def test_security_headers_on_every_response(client, fake_db, method, path, headers):
    res = getattr(client, method)(path, headers=headers)
    for name, value in SECURITY_HEADERS.items():
        assert res.headers.get(name) == value, name
    assert "default-src 'none'" in res.headers["Content-Security-Policy"]


def test_hsts_only_outside_development(monkeypatch):
    app = create_app({"TESTING": True})
    with app.test_client() as c:
        assert c.get("/healthz").headers["Strict-Transport-Security"].startswith("max-age=")
    monkeypatch.setattr(config, "IS_DEVELOPMENT", True)
    with app.test_client() as c:
        assert "Strict-Transport-Security" not in c.get("/healthz").headers


def test_chat_stream_keeps_its_own_cache_header(client, fake_db, monkeypatch):
    from doctor_me.services import chat_service
    monkeypatch.setattr(chat_service, "stream_reply", lambda *a, **k: (iter(["hi"]), False))
    res = client.post("/chat/stream", json={"message": "hi", "personalize": False}, headers=ALICE)
    assert res.status_code == 200 and res.headers["Cache-Control"] == "no-cache"
    assert res.headers["X-Content-Type-Options"] == "nosniff"
