"""Personalised chatbot: the user's minimised health log is sent to the AI
only with AI consent, never with identifiers, and never breaks the chat."""
import json
from datetime import datetime, timezone

import pytest

from doctor_me import config
from doctor_me.integrations import llm_client
from doctor_me.services import chat_context, chat_service
from tests.conftest import ALICE
from tests.test_phase4 import REPORT, day

UTC = timezone.utc
CONSENT = {"aiConsent": {"version": config.CONSENT_VERSION, "acceptedAt": datetime(2026, 10, 1, tzinfo=UTC)}}
PROFILE = {"name": "Asha Verma", "email": "asha@example.com", "phone": "+919999999999", "dob": "1990-01-01",
           "age": "36", "gender": "Female", "medical": {"migraine": True}, "timezone": "Asia/Kolkata"}


@pytest.fixture
def seeded(fake_db, fixed_now):
    """Alice (consented): 5 h of sleep and a headache today, water 2 days ago, one active pattern."""
    fake_db.seed("profiles/alice", {**PROFILE, **CONSENT})
    fake_db.seed("daily_reports/alice/reports/2026-10-08", {**REPORT, "schemaVersion": 2})
    fake_db.seed("hydration/alice/entries/h1", {"amountMl": 1500, "localDate": "2026-10-06"})
    fake_db.seed("symptoms/alice/entries/s1", {"symptomType": "headache", "severity": 6, "localDate": "2026-10-08",
                                               "endedAt": None, "redFlag": {"redFlag": False}})
    fake_db.seed("health_patterns/alice/patterns/short_sleep__headache",
                 {"status": "active", "trigger": "short_sleep", "symptomType": "headache", "strength": "strong"})
    fake_db.seed("health_patterns/alice/patterns/late_dinner__headache",
                 {"status": "dismissed", "trigger": "late_dinner", "symptomType": "headache", "strength": "strong"})
    return fake_db


def capture(monkeypatch):
    seen = {}

    def fake(msgs, language="en", health_context=None):
        seen["context"] = health_context
        return "ok"

    monkeypatch.setattr(chat_service, "chat_with_llm", fake)
    return seen


# ---------------- /chat ----------------
def test_chat_uses_health_log_with_consent(client, seeded, monkeypatch):
    seen = capture(monkeypatch)
    res = client.post("/chat", json={"message": "why do I have a headache?"}, headers=ALICE)

    assert res.status_code == 200 and res.get_json() == {"reply": "ok", "personalized": True}
    ctx = seen["context"]
    assert ctx["today"]["sleepHours"] == 5.0
    assert ctx["today"]["currentSymptoms"] == [{"type": "headache", "severity": 6}]
    assert ctx["recentDays"] == [{"date": "2026-10-06", "waterMl": 1500, "factors": [], "symptoms": []}]
    assert ctx["patterns"] == [{"trigger": "short_sleep", "symptom": "headache", "strength": "strong"}]
    assert ctx["profile"] == {"ageBand": "30-39", "sex": "female", "conditions": ["migraine"], "foodType": None}
    assert "no_water_logged" in ctx["notLoggedToday"]


def test_chat_health_log_has_no_identifiers(client, seeded, monkeypatch):
    seen = capture(monkeypatch)
    client.post("/chat", json={"message": "hi"}, headers=ALICE)
    sent = json.dumps(seen["context"])
    for secret in ("alice", "Asha", "asha@example.com", "+919999999999", "1990-01-01"):
        assert secret not in sent, secret


def test_chat_without_consent_is_general(client, seeded, monkeypatch):
    seeded.seed("profiles/alice", PROFILE)                       # no aiConsent
    seen = capture(monkeypatch)
    res = client.post("/chat", json={"message": "hi"}, headers=ALICE)
    assert res.get_json()["personalized"] is False and seen["context"] is None


def test_chat_with_old_consent_version_is_general(client, seeded, monkeypatch):
    seeded.seed("profiles/alice", {**PROFILE, "aiConsent": {"version": "old", "acceptedAt": datetime(2026, 1, 1, tzinfo=UTC)}})
    seen = capture(monkeypatch)
    client.post("/chat", json={"message": "hi"}, headers=ALICE)
    assert seen["context"] is None


def test_chat_personalize_false_reads_nothing(client, monkeypatch):
    seen = capture(monkeypatch)

    def must_not_load(*_a, **_k):
        raise AssertionError("health log loaded although personalize=false")

    monkeypatch.setattr(chat_context, "build_for_user", must_not_load)
    res = client.post("/chat", json={"message": "hi", "personalize": False}, headers=ALICE)
    assert res.get_json() == {"reply": "ok", "personalized": False} and seen["context"] is None


def test_chat_still_answers_if_health_log_fails(client, monkeypatch, caplog):
    seen = capture(monkeypatch)

    def broken(*_a, **_k):
        raise RuntimeError("firestore down: secret-detail")

    monkeypatch.setattr(chat_context, "build_for_user", broken)
    res = client.post("/chat", json={"message": "my private symptom"}, headers=ALICE)
    assert res.status_code == 200 and res.get_json()["personalized"] is False
    assert seen["context"] is None
    assert "health context unavailable" in caplog.text and "my private symptom" not in caplog.text


def test_chat_does_not_recompute_patterns(client, seeded, monkeypatch):
    from doctor_me.services import pattern_engine

    def must_not_recompute(*_a, **_k):
        raise AssertionError("chat must not recompute patterns")

    monkeypatch.setattr(pattern_engine, "recompute", must_not_recompute)
    capture(monkeypatch)
    assert client.post("/chat", json={"message": "hi"}, headers=ALICE).get_json()["personalized"] is True


# ---------------- pure builder ----------------
def test_build_skips_empty_days_and_caps_patterns():
    days = [day(day="2026-10-06"), day(day="2026-10-07", report={**REPORT, "date": "2026-10-07"}), day()]
    patterns = [{"status": "active", "trigger": f"t{i}", "symptomType": "headache", "strength": s}
                for i, s in enumerate(["weak", "strong", "moderate", "weak", "strong"])]
    ctx = chat_context.build(days, patterns, {})
    assert [d["date"] for d in ctx["recentDays"]] == ["2026-10-07"]           # empty 10-06 dropped
    assert [p["strength"] for p in ctx["patterns"]] == ["strong", "strong", "moderate"]


def test_build_drops_oldest_days_when_too_large(monkeypatch):
    days = [day(day=f"2026-10-0{i}", report={**REPORT, "date": f"2026-10-0{i}"}) for i in range(1, 9)]
    full = chat_context.build(days, [], {})
    assert len(full["recentDays"]) == 7
    size = lambda c: len(json.dumps(c, ensure_ascii=False))  # noqa: E731
    # Room for today plus exactly one earlier day.
    monkeypatch.setattr(chat_context, "MAX_CHARS", size({**full, "recentDays": full["recentDays"][-1:]}))
    ctx = chat_context.build(days, [], {})
    assert [d["date"] for d in ctx["recentDays"]] == ["2026-10-07"]              # newest kept


# ---------------- prompt ----------------
def test_chat_with_llm_adds_health_log_as_separate_system_message(monkeypatch):
    seen = {}

    def fake(messages, *a, **k):
        seen["m"] = messages
        return "ok", {}

    monkeypatch.setattr(llm_client, "chat_completion", fake)
    llm_client.chat_with_llm(["why tired?"], health_context={"today": {"sleepHours": 5.0}})
    msgs = seen["m"]
    assert [m["role"] for m in msgs] == ["system", "system", "user"]
    assert '"sleepHours":5.0' in msgs[1]["content"] and "Never invent values" in msgs[1]["content"]
    assert "HEALTH_LOG" not in msgs[0]["content"]


def test_chat_with_llm_without_health_log_has_one_system_message(monkeypatch):
    seen = {}

    def fake(messages, *a, **k):
        seen["m"] = messages
        return "ok", {}

    monkeypatch.setattr(llm_client, "chat_completion", fake)
    llm_client.chat_with_llm(["hi"])
    assert [m["role"] for m in seen["m"]] == ["system", "user"]


# ---------------- Redis cache ----------------
from doctor_me.core import cache  # noqa: E402
from doctor_me.services import daily_summary_service  # noqa: E402

CACHE_KEY = cache.user_key(cache.CHAT_CONTEXT, "alice")


def forbid_rebuild(monkeypatch):
    def must_not_rebuild(*_a, **_k):
        raise AssertionError("health log rebuilt although it was cached")

    monkeypatch.setattr(daily_summary_service, "get_range", must_not_rebuild)


def test_chat_context_is_reused_from_cache(client, seeded, fake_redis, monkeypatch):
    seen = capture(monkeypatch)
    client.post("/chat", json={"message": "hi"}, headers=ALICE)
    first = seen["context"]
    assert 0 < fake_redis.ttl(CACHE_KEY) <= config.CHAT_CONTEXT_CACHE_SECONDS

    forbid_rebuild(monkeypatch)
    res = client.post("/chat", json={"message": "and now?"}, headers=ALICE)   # /chat must not clear it
    assert res.get_json()["personalized"] is True and seen["context"] == first


def test_cached_context_is_not_used_after_consent_withdrawn_in_app(client, seeded, fake_redis, monkeypatch):
    seen = capture(monkeypatch)
    client.post("/chat", json={"message": "hi"}, headers=ALICE)
    assert fake_redis.exists(CACHE_KEY)

    seeded.seed("profiles/alice", PROFILE)    # the app writes the profile straight to Firestore
    res = client.post("/chat", json={"message": "hi"}, headers=ALICE)
    assert res.get_json()["personalized"] is False and seen["context"] is None


def test_cached_context_uses_the_current_profile(client, seeded, fake_redis, monkeypatch):
    seen = capture(monkeypatch)
    client.post("/chat", json={"message": "hi"}, headers=ALICE)

    seeded.seed("profiles/alice", {**PROFILE, **CONSENT, "age": "52"})
    forbid_rebuild(monkeypatch)
    client.post("/chat", json={"message": "hi"}, headers=ALICE)
    assert seen["context"]["profile"]["ageBand"] == "50-59"


def test_cached_context_from_another_day_is_rebuilt(client, seeded, fake_redis, monkeypatch):
    fake_redis.set(CACHE_KEY, json.dumps({"date": "2026-10-07", "context": {"stale": True}}))
    seen = capture(monkeypatch)
    client.post("/chat", json={"message": "hi"}, headers=ALICE)
    assert "stale" not in seen["context"] and seen["context"]["today"]["sleepHours"] == 5.0


def test_backend_write_clears_the_users_cache(client, seeded, fake_redis):
    fake_redis.set(CACHE_KEY, "{}")
    fake_redis.set(cache.user_key(cache.CHAT_CONTEXT, "bob"), "{}")

    res = client.delete("/api/account/consent", headers=ALICE)
    assert res.status_code < 400
    assert not fake_redis.exists(CACHE_KEY)
    assert fake_redis.exists(cache.user_key(cache.CHAT_CONTEXT, "bob"))   # other users untouched


def test_rejected_write_keeps_the_cache(client, seeded, fake_redis):
    fake_redis.set(CACHE_KEY, "{}")
    res = client.post("/api/health/hydration", json={}, headers=ALICE)
    assert res.status_code == 400
    assert fake_redis.exists(CACHE_KEY)


def test_chat_still_personalized_when_redis_is_down(client, seeded, monkeypatch):
    import redis

    class _DownRedis:
        def get(self, *_a):
            raise redis.ConnectionError("down")

        def set(self, *_a, **_k):
            raise redis.ConnectionError("down")

    monkeypatch.setattr(cache, "get_redis", lambda: _DownRedis())
    seen = capture(monkeypatch)
    res = client.post("/chat", json={"message": "hi"}, headers=ALICE)
    assert res.get_json()["personalized"] is True and seen["context"]["today"]["sleepHours"] == 5.0
