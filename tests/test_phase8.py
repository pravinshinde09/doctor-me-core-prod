import json
import os
import re
from datetime import datetime, timedelta, timezone

from doctor_me import config
from doctor_me.services import account_service, ai_provider
from maintenance import purge
from tests.conftest import ALICE, ALICE_RECENT, BOB
from tests.test_phase7 import FakeProvider, good_answer

UTC = timezone.utc
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------- coverage of export / deletion ----------------
def test_every_collection_written_by_the_backend_is_covered():
    """Static scan: any top-level collection used in backend code must be in USER_ROOTS."""
    used = set()
    for folder, _, files in os.walk(ROOT):
        if any(skip in folder for skip in ("tests", "venv", ".venv", "__pycache__", "migrations", "evals")):
            continue
        for f in files:
            if f.endswith(".py"):
                text = open(os.path.join(folder, f), encoding="utf-8").read()
                used |= set(re.findall(r'(?:db|get_db\(\))\.collection\("([a-z_]+)"\)', text))
    roots = {name for name, _ in account_service.USER_ROOTS}
    assert used, "scan found nothing; regex out of date?"
    assert used <= roots, f"not covered by export/deletion: {used - roots}"


# ---------------- consent ----------------
def test_consent_lifecycle_controls_ai_analysis(client, fake_db, fixed_now, monkeypatch):
    monkeypatch.setattr(ai_provider, "_provider", FakeProvider(good_answer(), good_answer()))
    fake_db.seed("profiles/alice", {"name": "Asha"})
    status = client.get("/api/account/consent", headers=ALICE).get_json()
    assert status["accepted"] is False and status["currentVersion"] == config.CONSENT_VERSION
    assert "OpenRouter" in status["text"]["en"] and "OpenRouter" in status["text"]["hi"]
    assert client.post("/api/health/analyze", json={}, headers=ALICE).status_code == 403

    assert client.post("/api/account/consent", json={}, headers=ALICE).status_code == 400
    accepted = client.post("/api/account/consent", json={"accept": True}, headers=ALICE).get_json()
    assert accepted["accepted"] is True and accepted["acceptedAt"]
    assert fake_db.read("profiles/alice")["name"] == "Asha"          # merge, profile untouched
    assert client.post("/api/health/analyze", json={}, headers=ALICE).status_code == 200

    assert client.delete("/api/account/consent", headers=ALICE).get_json()["accepted"] is False
    assert client.post("/api/health/analyze", json={}, headers=ALICE).status_code == 403


def test_consent_version_bump_requires_new_consent(client, fake_db, fixed_now, monkeypatch):
    client.post("/api/account/consent", json={"accept": True}, headers=ALICE)
    monkeypatch.setattr(config, "CONSENT_VERSION", "2099-01-01")
    assert client.get("/api/account/consent", headers=ALICE).get_json()["accepted"] is False


# ---------------- export ----------------
def seed_user(db, uid):
    db.seed(f"profiles/{uid}", {"name": uid, "createdAt": datetime(2026, 10, 1, tzinfo=UTC)})
    db.seed(f"daily_reports/{uid}/reports/2026-10-08", {"date": "2026-10-08"})
    db.seed(f"meals/{uid}/entries/m1", {"food": "Poha"})
    db.seed(f"meals/{uid}/Lunch/legacy1", {"food": "old"})
    db.seed(f"symptoms/{uid}/entries/s1", {"symptomType": "headache"})
    db.seed(f"health_patterns/{uid}", {"computedAt": datetime(2026, 10, 8, tzinfo=UTC)})
    db.seed(f"health_patterns/{uid}/patterns/p1/evidence/2026-10-01", {"date": "2026-10-01"})
    db.seed(f"ai_predictions/{uid}/predictions/x", {"status": "completed"})
    db.seed(f"usage/{uid}/days/2026-10-08", {"analyses": 1})
    db.seed(f"food_detections/{uid}/items/d1", {"foodName": "x"})
    db.seed(f"users/{uid}/chats/c1", {"text": "hi"})


def test_export_contains_all_user_data_and_nothing_else(client, fake_db, fixed_now):
    seed_user(fake_db, "alice")
    seed_user(fake_db, "bob")
    res = client.get("/api/account/export", headers=ALICE)
    assert res.status_code == 200 and "attachment" in res.headers["Content-Disposition"]
    data = res.get_json()["data"]
    assert data["profiles"]["data"]["name"] == "alice"
    assert data["profiles"]["data"]["createdAt"].startswith("2026-10-01")
    assert set(data["meals"]["collections"]) == {"entries", "Lunch"}
    assert data["health_patterns"]["collections"]["patterns"]["p1"]["collections"]["evidence"]["2026-10-01"]
    assert data["users"]["collections"]["chats"]["c1"]["data"]["text"] == "hi"
    assert "usage" not in data and "food_detections" not in data
    assert "bob" not in json.dumps(data)


# ---------------- deletion ----------------
def test_delete_requires_confirmation_and_recent_login(client, fake_db, fixed_now):
    seed_user(fake_db, "alice")
    assert client.delete("/api/account", json={}, headers=ALICE_RECENT).status_code == 400
    res = client.delete("/api/account", json={"confirm": "DELETE"}, headers=ALICE)   # old sign-in
    assert res.status_code == 403
    assert res.get_json()["code"] == "recent_login_required"
    assert fake_db.read("profiles/alice") is not None


def test_delete_removes_everything_for_that_user_only(client, fake_db, monkeypatch):
    seed_user(fake_db, "alice")
    seed_user(fake_db, "bob")
    deleted_auth = []
    monkeypatch.setattr(account_service.firebase_auth, "delete_user", lambda uid, app=None: deleted_auth.append(uid))
    monkeypatch.setattr(account_service, "get_app", lambda: None)

    res = client.delete("/api/account", json={"confirm": "DELETE"}, headers=ALICE_RECENT)

    assert res.status_code == 200 and res.get_json()["authUserDeleted"] is True
    assert deleted_auth == ["alice"]
    assert not any("alice" in k for k in fake_db.docs)
    assert sum("bob" in k for k in fake_db.docs) == 11


def test_auth_deletion_failure_is_reported(client, fake_db, monkeypatch):
    seed_user(fake_db, "alice")

    def fail(uid, app=None):
        raise RuntimeError("auth service down")

    monkeypatch.setattr(account_service.firebase_auth, "delete_user", fail)
    monkeypatch.setattr(account_service, "get_app", lambda: None)
    body = client.delete("/api/account", json={"confirm": "DELETE"}, headers=ALICE_RECENT).get_json()
    assert body["authUserDeleted"] is False and not any("alice" in k for k in fake_db.docs)


def test_account_endpoints_require_auth(client):
    for method, path in [("get", "/api/account/consent"), ("get", "/api/account/export"), ("delete", "/api/account")]:
        assert getattr(client, method)(path).status_code == 401


# ---------------- feedback ----------------
def test_feedback(client, fake_db, fixed_now):
    fake_db.seed("ai_predictions/alice/predictions/p1", {"status": "completed"})
    fake_db.seed("ai_predictions/alice/pr edictions/p2", {"status": "pending"})
    url = "/api/health/predictions/{}/feedback"
    assert client.post(url.format("p1"), json={"feedback": "helpful"}, headers=ALICE).status_code == 200
    assert fake_db.read("ai_predictions/alice/predictions/p1")["userFeedback"] == "helpful"
    assert client.post(url.format("p1"), json={"feedback": None}, headers=ALICE).status_code == 200
    assert client.post(url.format("p1"), json={"feedback": "love it"}, headers=ALICE).status_code == 400
    assert client.post(url.format("p1"), json={}, headers=ALICE).status_code == 400
    assert client.post(url.format("p2"), json={"feedback": "helpful"}, headers=ALICE).status_code == 404
    assert client.post(url.format("p1"), json={"feedback": "helpful"}, headers=BOB).status_code == 404


# ---------------- retention ----------------
def test_purge_removes_only_expired_items(fake_db, fixed_now):
    old = fixed_now - timedelta(days=config.LOG_RETENTION_DAYS + 1)
    fake_db.seed("ai_analysis_logs/alice/logs/old", {"createdAt": old})
    fake_db.seed("ai_analysis_logs/alice/logs/new", {"createdAt": fixed_now - timedelta(days=1)})
    fake_db.seed("food_detections/alice/items/expired", {"expiresAt": fixed_now - timedelta(hours=1)})
    fake_db.seed("food_detections/alice/items/live", {"expiresAt": fixed_now + timedelta(hours=1)})

    assert purge.run(fake_db, apply=False, out=lambda *_: None) == {
        "ai_analysis_logs": 1,
        "food_detections": 1,
        "rate_limits": 0,
    }
    assert len(fake_db.docs) == 4                                     # dry run deletes nothing
    purge.run(fake_db, apply=True, out=lambda *_: None)
    assert fake_db.paths("ai_analysis_logs") == ["ai_analysis_logs/alice/logs/new"]
    assert fake_db.paths("food_detections") == ["food_detections/alice/items/live"]


def test_purge_removes_old_rate_limit_windows(fake_db, fixed_now):
    current_window = int(fixed_now.timestamp() // config.AI_RATE_LIMIT_WINDOW_SECONDS)
    fake_db.seed("rate_limits/alice/windows/chat-old",
                 {"window": current_window - 10, "count": 1})
    fake_db.seed("rate_limits/alice/windows/chat-current",
                 {"window": current_window, "count": 1})

    targets = purge.plan(fake_db, now=fixed_now)
    assert len(targets["rate_limits"]) == 1
