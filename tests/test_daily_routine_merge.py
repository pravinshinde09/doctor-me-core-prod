"""Changes merged from origin/daily_routine (Siddhi Kamble, 2026-03/04),
adapted to the current backend: daily note (/analyze), empty meal summary,
Firestore daily entries."""
from datetime import datetime, timezone

import pytest

from doctor_me.cli import daily_entry_storage
from doctor_me.services import daily_note_service
from tests.conftest import ALICE
from tests.test_chat_context import CONSENT

UTC = timezone.utc
DAY = {
    "sleepDurationHours": 6.5, "sleepQuality": "good",
    "meals": [{"meal_type": "lunch", "food_name": "dal rice"}],
    "hydration": [{"time": "10:00", "amount": 500, "unit": "ml"}],
    "mood_energy": [{"mood": 4, "energy": 3}, {"mood": 2, "energy": 3}],
    "physical_activity": [{"activity": "walk", "duration_minutes": 30}],
}


@pytest.fixture
def fake_llm(monkeypatch):
    """Scripted call_llm/classify (no network); records prompts."""
    calls = {"prompts": [], "reply": "Good day. Do: drink water. Don't: skip lunch."}

    def call_llm(prompt, **_kwargs):
        calls["prompts"].append(prompt)
        return calls["reply"]

    monkeypatch.setattr(daily_note_service, "call_llm", call_llm)
    monkeypatch.setattr(daily_note_service, "classify_meal_with_llm", lambda meal: "Healthy")
    return calls


# ---------------- daily note (pure) ----------------
def test_daily_note_uses_summaries(fake_llm):
    note = daily_note_service.generate_daily_note(DAY)
    assert note == fake_llm["reply"]
    prompt = fake_llm["prompts"][0]
    assert '"sleep_duration_hours": 6.5' in prompt and '"avg_mood": 3.0' in prompt
    assert '"activity_minutes": 30.0' in prompt and '"llm_category": "Healthy"' in prompt


def test_daily_note_falls_back_when_ai_fails(fake_llm):
    fake_llm["reply"] = ""                      # local call_llm returns "" on failure
    assert daily_note_service.generate_daily_note({}).startswith("Your data looks incomplete today")


def test_daily_note_is_capped(fake_llm):
    fake_llm["reply"] = "x" * 900
    assert len(daily_note_service.generate_daily_note(DAY)) == 500


def test_daily_note_does_not_log_health_data(fake_llm, capsys):
    daily_note_service.generate_daily_note(DAY)
    assert "dal rice" not in capsys.readouterr().out


# ---------------- POST /analyze ----------------
def test_analyze_requires_consent(client, fake_db, fake_llm):
    fake_db.seed("profiles/alice", {"name": "Asha"})
    res = client.post("/analyze", json=DAY, headers=ALICE)
    assert res.status_code == 403 and res.get_json()["code"] == "consent_required"
    assert fake_llm["prompts"] == []


def test_analyze_returns_note(client, fake_db, fake_llm):
    fake_db.seed("profiles/alice", CONSENT)
    res = client.post("/analyze", json=DAY, headers=ALICE)
    assert res.status_code == 200
    body = res.get_json()
    assert body["status"] == "success" and body["note"] == fake_llm["reply"] and body["input"] == DAY


def test_analyze_rejects_empty_and_huge_bodies(client, fake_db, fake_llm):
    fake_db.seed("profiles/alice", CONSENT)
    assert client.post("/analyze", json={}, headers=ALICE).status_code == 400
    assert client.post("/analyze", json=[1, 2], headers=ALICE).status_code == 400
    big = {"notes": "x" * 30_000}
    assert client.post("/analyze", json=big, headers=ALICE).status_code == 413
    assert fake_llm["prompts"] == []


def test_analyze_error_does_not_leak(client, fake_db, monkeypatch):
    fake_db.seed("profiles/alice", CONSENT)

    def boom(_row):
        raise RuntimeError("secret-internal-detail")

    from doctor_me.api import reports as reports_api
    monkeypatch.setattr(reports_api, "generate_daily_note", boom)
    res = client.post("/analyze", json=DAY, headers=ALICE)
    assert res.status_code == 500 and "secret-internal-detail" not in res.get_data(as_text=True)


# ---------------- meal summary ----------------
def test_meal_summary_without_meals_is_empty(client, fake_db, fixed_now):
    body = client.get("/api/meal-summary?period=last_7_days", headers=ALICE).get_json()
    assert body and all(v == [] for v in body.values())


def test_meal_summary_with_meals_keeps_buckets(client, fake_db, fixed_now):
    fake_db.seed("meals/alice/entries/a1", {"mealType": "lunch", "localDate": "2026-10-08",
                                            "eatenAt": datetime(2026, 10, 8, 6, 30, tzinfo=UTC),
                                            "nutrition": {"protein": 10}})
    protein = client.get("/api/meal-summary?period=last_7_days", headers=ALICE).get_json()["protein"]
    assert len(protein) == 7 and protein[-1] == 10


# ---------------- daily_entry_storage (CLI daily entries) ----------------
class _Query:
    """Minimal stand-in for a Firestore query chain."""

    def __init__(self, store, path):
        self.store, self.path, self.n = store, path, None

    def collection(self, name):
        return _Query(self.store, f"{self.path}/{name}")

    def document(self, doc_id):
        return _Query(self.store, f"{self.path}/{doc_id}")

    def set(self, data):
        self.store[self.path] = dict(data)

    def order_by(self, field, direction):
        assert field == "timestamp" and direction == daily_entry_storage.firestore.Query.DESCENDING
        return self

    def limit(self, n):
        self.n = n
        return self

    def stream(self):
        docs = sorted((v for k, v in self.store.items() if k.startswith(self.path + "/")),
                      key=lambda d: d["timestamp"], reverse=True)[: self.n]
        return [type("Snap", (), {"to_dict": lambda self, d=d: d})() for d in docs]


def test_daily_entries_use_firestore_oldest_first(monkeypatch):
    store = {}
    monkeypatch.setattr(daily_entry_storage, "get_db", lambda: _Query(store, ""))
    for i in range(3):
        daily_entry_storage.save_daily_entry("alice", {"i": i, "timestamp": None})
        # make timestamps distinct and increasing
        key = next(k for k, v in store.items() if v["i"] == i)
        store[key]["timestamp"] = f"2026-10-0{i + 1}T00:00:00"
    assert all(k.startswith("/users/alice/daily_entries/") for k in store)
    assert [e["i"] for e in daily_entry_storage.get_last_n_entries("alice", 2)] == [1, 2]
