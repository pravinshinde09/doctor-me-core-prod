import pytest
from firebase_admin import auth as firebase_auth

from doctor_me.api import meals as meals_api
from doctor_me.api import reports as reports_api
from doctor_me.core import auth as auth_module
from tests.conftest import ALICE, BOB

# The real verifier, captured before the autouse fixture swaps in the fake.
REAL_VERIFY_TOKEN = auth_module.verify_token

PROTECTED = [
    ("post", "/chat", {"message": "hi"}),
    ("get", "/summary", None),
    ("post", "/api/detect-food", {"imageBase64": "abc"}),
    ("post", "/api/add-meal", {"food": "rice", "meal": "Lunch"}),
    ("get", "/api/meal-summary", None),
    ("post", "/analyze", {"sleepDurationHours": 7}),
]


def call(client, method, path, body=None, headers=None):
    if method == "get":
        return client.get(path, headers=headers)
    return client.post(path, json=body, headers=headers)


# ---------------- 401: missing / bad tokens ----------------
@pytest.mark.parametrize("method,path,body", PROTECTED)
def test_every_endpoint_requires_token(client, method, path, body):
    res = call(client, method, path, body)
    assert res.status_code == 401
    assert res.get_json() == {
        "error": "Authentication required",
        "code": "authentication_required",
    }


@pytest.mark.parametrize("header", [
    "token-alice",            # missing scheme
    "Basic token-alice",      # wrong scheme
    "Bearer ",                # empty token
])
def test_malformed_authorization_header(client, header):
    res = client.get("/summary", headers={"Authorization": header})
    assert res.status_code == 401


@pytest.mark.parametrize("token", ["garbage", "expired", "revoked"])
def test_invalid_expired_and_revoked_tokens_rejected(client, token):
    res = client.get("/summary", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 401
    assert res.get_json() == {
        "error": "Invalid or expired token",
        "code": "invalid_or_expired_token",
    }


def test_auth_service_outage_returns_503(client, monkeypatch):
    def outage(_):
        raise firebase_auth.CertificateFetchError("down", cause=None)

    monkeypatch.setattr(auth_module, "verify_token", outage)
    res = client.get("/summary", headers=ALICE)
    assert res.status_code == 503


@pytest.mark.parametrize("problem", [
    FileNotFoundError("serviceAccountKey.json"),   # no key file
    ValueError("Invalid service account"),         # malformed key JSON
])
def test_missing_firebase_credentials_return_503_not_401_or_500(client, monkeypatch, problem):
    def broken_get_app():
        raise problem

    monkeypatch.setattr(auth_module, "verify_token", REAL_VERIFY_TOKEN)
    monkeypatch.setattr(auth_module, "get_app", broken_get_app)
    res = client.get("/summary", headers=ALICE)
    assert res.status_code == 503
    assert res.get_json() == {
        "error": "Authentication service unavailable",
        "code": "authentication_unavailable",
    }


# ---------------- 403: impersonation attempts ----------------
def test_query_user_id_of_another_user_is_forbidden(client, monkeypatch):
    monkeypatch.setattr(reports_api, "get_filtered_reports", lambda uid, p: [])
    res = client.get("/summary?userId=bob", headers=ALICE)
    assert res.status_code == 403


def test_body_user_id_of_another_user_is_forbidden(client):
    res = client.post("/api/add-meal", json={"userId": "bob", "food": "rice", "meal": "Lunch"}, headers=ALICE)
    assert res.status_code == 403


def test_matching_user_id_from_old_clients_is_accepted(client, monkeypatch):
    monkeypatch.setattr(reports_api, "get_filtered_reports", lambda uid, p: [])
    res = client.get("/summary?userId=alice", headers=ALICE)
    assert res.status_code == 200


# ---------------- data is scoped to the token's uid ----------------
def test_add_meal_saves_under_token_uid(client, monkeypatch):
    saved = {}
    monkeypatch.setattr(meals_api, "get_nutrition_from_llm", lambda *a: {"protein": 1})
    monkeypatch.setattr(meals_api, "save_meal", lambda user_id, *a, **k: saved.setdefault("uid", user_id))

    res = client.post("/api/add-meal", json={"food": "rice", "meal": "Lunch"}, headers=BOB)

    assert res.status_code == 200
    assert saved["uid"] == "bob"


def test_meal_summary_reads_only_token_uid(client, fake_db, fixed_now):
    from datetime import datetime, timezone
    noon = datetime(2026, 10, 8, 6, 30, tzinfo=timezone.utc)
    fake_db.seed("meals/alice/entries/a1", {"mealType": "lunch", "localDate": "2026-10-08",
                                            "eatenAt": noon, "nutrition": {"protein": 10}})
    fake_db.seed("meals/bob/entries/b1", {"mealType": "lunch", "localDate": "2026-10-08",
                                          "eatenAt": noon, "nutrition": {"protein": 99}})

    res = client.get("/api/meal-summary?period=today", headers=ALICE)

    assert res.status_code == 200
    assert sum(res.get_json()["protein"]) == 10
