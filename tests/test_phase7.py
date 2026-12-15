import json
from datetime import datetime, timedelta, timezone

import pytest

from doctor_me import config
from doctor_me.services import ai_provider, analysis_service
from tests.conftest import ALICE, BOB

UTC = timezone.utc
CONSENT = {"aiConsent": {"version": config.CONSENT_VERSION, "acceptedAt": datetime(2026, 10, 1, tzinfo=UTC)}}


class FakeProvider:
    """Scripted AI: returns the next item of `replies` (str) or raises ProviderError."""
    name, model = "fake", "fake-model"

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def analyze(self, context, *, locale, analysis_id, timeout_s):
        self.calls.append({"context": context, "locale": locale, "analysis_id": analysis_id})
        reply = self.replies.pop(0) if self.replies else "garbage"
        if isinstance(reply, Exception):
            raise reply
        return ai_provider.ProviderResult(text=reply, model=self.model,
                                          usage={"prompt_tokens": 1200, "completion_tokens": 300})


def good_answer(**over):
    a = {
        "summary": "Your water intake was low today.",
        "observations": [{"fact": "You recorded 900 ml of water.", "source": "today.hydration"}],
        "possibleContributors": [{"factor": "low_hydration", "basis": ["today_data"], "patternIds": [],
                                  "explanation": "Lower water intake may be relevant."}],
        "recommendations": [{"category": "hydration", "text": "Drink water regularly."}],
        "dataGaps": [], "riskLevel": "low", "needsMedicalAttention": False, "medicalSafetyMessage": "x",
    }
    a.update(over)
    return json.dumps(a)


@pytest.fixture
def seeded(fake_db, fixed_now):
    fake_db.seed("profiles/alice", {**CONSENT, "preferredLocale": "en", "name": "Asha", "age": "36"})
    fake_db.seed("hydration/alice/entries/h1", {"amountMl": 900, "localDate": "2026-10-08"})
    fake_db.seed("symptoms/alice/entries/s1", {"symptomType": "headache", "severity": 6, "localDate": "2026-10-08",
                                               "endedAt": None, "redFlag": {"redFlag": False}})
    return fake_db


def use(monkeypatch, provider):
    monkeypatch.setattr(ai_provider, "_provider", provider)
    return provider


def analyze(client, body=None, headers=ALICE, **kw):
    return client.post("/api/health/analyze", json=body or {}, headers={**headers, **kw})


# ---------------- gates ----------------
def test_requires_auth(client):
    assert client.post("/api/health/analyze", json={}).status_code == 401


def test_requires_current_consent(client, fake_db, fixed_now, monkeypatch):
    provider = use(monkeypatch, FakeProvider(good_answer()))
    fake_db.seed("profiles/alice", {"name": "Asha"})
    res = analyze(client)
    assert res.status_code == 403 and res.get_json()["code"] == "consent_required"
    fake_db.seed("profiles/alice", {"aiConsent": {"version": "old", "acceptedAt": datetime(2026, 1, 1, tzinfo=UTC)}})
    assert analyze(client).status_code == 403
    assert provider.calls == []


@pytest.mark.parametrize("body,status", [
    ({"date": "08-10-2026"}, 400), ({"date": "2026-10-20"}, 400),
    ({"symptomIds": "s1"}, 400), ({"symptomIds": ["x"] * 11}, 400), ({"symptomIds": ["missing"]}, 404),
])
def test_input_validation(client, seeded, monkeypatch, body, status):
    use(monkeypatch, FakeProvider(good_answer()))
    assert analyze(client, body).status_code == status


# ---------------- main paths ----------------
def test_successful_analysis_is_stored_and_logged(client, seeded, monkeypatch):
    provider = use(monkeypatch, FakeProvider(good_answer()))
    res = analyze(client)
    body = res.get_json()
    assert res.status_code == 200 and body["status"] == "completed" and body["duplicate"] is False
    assert body["summary"] == "Your water intake was low today."
    assert body["medicalSafetyMessage"].startswith("This information is for general guidance")
    assert body["provider"] == "fake" and body["model"] == "fake-model" and body["symptomIds"] == ["s1"]
    assert "idempotencyKey" not in body

    # the AI only saw the minimised context
    sent = json.dumps(provider.calls[0]["context"])
    assert "Asha" not in sent and "alice" not in sent and provider.calls[0]["locale"] == "en"

    stored = seeded.read(f"ai_predictions/alice/predictions/{body['predictionId']}")
    assert stored["status"] == "completed" and stored["contextHash"]
    [log_path] = seeded.paths("ai_analysis_logs/alice/logs")
    log = seeded.read(log_path)
    assert log["status"] == "completed" and log["inputTokens"] == 1200 and log["attempts"] == 1
    assert "water" not in json.dumps(log, default=str).lower()          # no health content in logs
    assert seeded.read("usage/alice/days/2026-10-08")["analyses"] == 1


def test_bad_json_is_retried_once(client, seeded, monkeypatch):
    provider = use(monkeypatch, FakeProvider("not json at all", good_answer()))
    body = analyze(client).get_json()
    assert body["status"] == "completed" and len(provider.calls) == 2
    log = seeded.read(seeded.paths("ai_analysis_logs/alice/logs")[0])
    assert log["attempts"] == 2
    assert log["inputTokens"] == 2400 and log["outputTokens"] == 600


@pytest.mark.parametrize("replies", [
    (good_answer(summary="You have migraine."), good_answer(summary="Take paracetamol.")),   # unsafe twice
    (ai_provider.ProviderError("timeout"), ai_provider.ProviderError("http_503")),            # outage
    ("garbage", "still garbage"),                                                              # invalid twice
])
def test_falls_back_deterministically(client, seeded, monkeypatch, replies):
    use(monkeypatch, FakeProvider(*replies))
    body = analyze(client).get_json()
    assert body["status"] == "fallback"
    assert body["summary"] == "You recorded Headache today."
    log = seeded.read(seeded.paths("ai_analysis_logs/alice/logs")[0])
    assert log["status"] == "fallback" and log["attempts"] == 2 and log["issues"]


def test_fallback_is_retried_on_the_same_data(client, seeded, monkeypatch, caplog):
    err = ai_provider.ProviderError("http_401")
    provider = use(monkeypatch, FakeProvider(err, err, good_answer()))
    first = analyze(client).get_json()
    assert first["status"] == "fallback"
    assert any(getattr(record, "ai_error_code", None) == "http_401" for record in caplog.records)
    second = analyze(client).get_json()
    assert second["status"] == "completed" and second["duplicate"] is False and len(provider.calls) == 3


def test_red_flag_skips_ai_and_quota(client, seeded, monkeypatch):
    provider = use(monkeypatch, FakeProvider(good_answer()))
    seeded.seed("symptoms/alice/entries/s1", {"symptomType": "chest_pain", "severity": 3, "localDate": "2026-10-08",
                                              "endedAt": None, "redFlag": {"redFlag": True}})
    body = analyze(client).get_json()
    assert body["status"] == "red_flag" and body["riskLevel"] == "high" and body["needsMedicalAttention"] is True
    assert body["recommendations"][0]["category"] == "medical_attention"
    assert provider.calls == [] and seeded.read("usage/alice/days/2026-10-08") is None


def test_risk_raised_over_ai_answer(client, seeded, monkeypatch):
    seeded.seed("symptoms/alice/entries/s1", {"symptomType": "headache", "severity": 9, "localDate": "2026-10-08",
                                              "endedAt": None, "redFlag": {"redFlag": False}})
    use(monkeypatch, FakeProvider(good_answer(riskLevel="low")))
    body = analyze(client).get_json()
    assert body["riskLevel"] == "high" and body["needsMedicalAttention"] is True


# ---------------- idempotency, concurrency, quota ----------------
def test_identical_request_returns_stored_result_without_ai(client, seeded, monkeypatch):
    provider = use(monkeypatch, FakeProvider(good_answer(), good_answer(summary="different")))
    first = analyze(client).get_json()
    second = analyze(client).get_json()
    assert second["duplicate"] is True and second["predictionId"] == first["predictionId"]
    assert second["summary"] == first["summary"] and len(provider.calls) == 1
    assert seeded.read("usage/alice/days/2026-10-08")["analyses"] == 1


def test_todays_analysis_uses_previous_days_and_analyses(client, seeded, monkeypatch):
    provider = use(monkeypatch, FakeProvider(good_answer(), good_answer(), good_answer()))
    seeded.seed("hydration/alice/entries/y1", {"amountMl": 700, "localDate": "2026-10-07"})
    seeded.seed("ai_predictions/bob/predictions/b1", {
        "analysisDate": "2026-10-07", "status": "completed", "createdAt": datetime(2026, 10, 7, tzinfo=UTC),
        "possibleContributors": [{"factor": "short_sleep"}]})
    assert analyze(client, {"date": "2026-10-07"}).get_json()["status"] == "completed"
    assert provider.calls[0]["context"]["previousAnalyses"] == []

    assert analyze(client).get_json()["status"] == "completed"
    sent = provider.calls[1]["context"]
    assert [d["waterMl"] for d in sent["relevantHistory"]] == [700]
    assert [(a["date"], a["suggestedFactors"]) for a in sent["previousAnalyses"]] == [("2026-10-07", ["low_hydration"])]

    # today's own result is not fed back, so repeating the request stays free
    assert analyze(client).get_json()["duplicate"] is True and len(provider.calls) == 2


def test_changed_data_gives_a_new_analysis(client, seeded, monkeypatch):
    use(monkeypatch, FakeProvider(good_answer(), good_answer()))
    first = analyze(client).get_json()
    seeded.seed("hydration/alice/entries/h2", {"amountMl": 1500, "localDate": "2026-10-08"})
    second = analyze(client).get_json()
    assert second["duplicate"] is False and second["predictionId"] != first["predictionId"]


def test_client_idempotency_key(client, seeded, monkeypatch):
    provider = use(monkeypatch, FakeProvider(good_answer(), good_answer()))
    a = analyze(client, **{"Idempotency-Key": "tap-123"}).get_json()
    seeded.seed("hydration/alice/entries/h2", {"amountMl": 1500, "localDate": "2026-10-08"})
    b = analyze(client, **{"Idempotency-Key": "tap-123"}).get_json()
    assert b["duplicate"] is True and b["predictionId"] == a["predictionId"] and len(provider.calls) == 1


def test_in_progress_analysis_returns_409(client, seeded, monkeypatch, fixed_now):
    provider = use(monkeypatch, FakeProvider(good_answer()))
    first = analyze(client).get_json()
    pid = first["predictionId"]
    seeded.seed(f"ai_predictions/alice/predictions/{pid}", {"status": "pending", "createdAt": fixed_now})
    assert analyze(client).status_code == 409

    from doctor_me.core import timeutil
    monkeypatch.setattr(timeutil, "utcnow", lambda: fixed_now + timedelta(minutes=5))   # stuck pending expires
    provider.replies.append(good_answer())
    assert analyze(client).get_json()["status"] == "completed"


def test_daily_limit(client, seeded, monkeypatch):
    monkeypatch.setattr(config, "ANALYSIS_DAILY_LIMIT", 2)
    use(monkeypatch, FakeProvider(*[good_answer()] * 5))
    for i in range(2):
        seeded.seed(f"hydration/alice/entries/x{i}", {"amountMl": 100 + i, "localDate": "2026-10-08"})
        assert analyze(client).status_code == 200
    seeded.seed("hydration/alice/entries/x9", {"amountMl": 5, "localDate": "2026-10-08"})
    res = analyze(client)
    assert res.status_code == 429 and res.get_json()["code"] == "daily_limit_reached"


# ---------------- locale & history ----------------
def test_hindi_locale_from_profile_and_fallback_text(client, seeded, monkeypatch):
    seeded.seed("profiles/alice", {**CONSENT, "preferredLocale": "hi"})
    provider = use(monkeypatch, FakeProvider("x", "y"))
    body = analyze(client).get_json()
    assert provider.calls[0]["locale"] == "hi"
    assert body["locale"] == "hi" and body["summary"] == "आपने आज सिरदर्द दर्ज किया।"


def test_predictions_history_and_isolation(client, seeded, monkeypatch):
    use(monkeypatch, FakeProvider(good_answer()))
    pid = analyze(client).get_json()["predictionId"]
    listed = client.get("/api/health/predictions", headers=ALICE).get_json()["predictions"]
    assert [p["predictionId"] for p in listed] == [pid]
    assert client.get(f"/api/health/predictions/{pid}", headers=ALICE).status_code == 200
    assert client.get(f"/api/health/predictions/{pid}", headers=BOB).status_code == 404
    assert client.get("/api/health/predictions", headers=BOB).get_json()["predictions"] == []


def test_predictions_are_bounded_by_limit(fake_db):
    for i in range(5):
        fake_db.seed(
            f"ai_predictions/alice/predictions/p{i}",
            {"status": "completed", "createdAt": datetime(2026, 10, i + 1, tzinfo=UTC)},
        )

    predictions, next_cursor = analysis_service.list_predictions("alice", limit=2, db=fake_db)
    assert len(predictions) == 2
    assert next_cursor is not None
    next_predictions, _ = analysis_service.list_predictions(
        "alice", limit=2, cursor=next_cursor, db=fake_db
    )
    assert len(next_predictions) <= 2


def test_predictions_limit_is_clamped(client, fake_db):
    response = client.get("/api/health/predictions?limit=999", headers=ALICE)
    assert response.status_code == 200


def test_real_provider_reads_versioned_prompt():
    p = ai_provider.DirectLLMProvider(model="some/model")
    assert "Return ONLY one JSON object" in p.system_prompt and p.model == "some/model"
