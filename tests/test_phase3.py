from datetime import datetime, timedelta, timezone

import pytest

from doctor_me.api import meals as meals_api
from doctor_me.core import catalog
from doctor_me.integrations import llm_client
from doctor_me.services import meal_nutrition_service, red_flag_gate
from tests.conftest import ALICE, BOB

UTC = timezone.utc
NOW = datetime(2026, 10, 8, 6, 30, tzinfo=UTC)


# ---------------- red-flag gate ----------------
@pytest.mark.parametrize("symptom,profile,expected", [
    ({"symptomType": "chest_pain", "severity": 2}, None, "red_flag_symptom:chest_pain"),
    ({"symptomType": "headache", "severity": 9}, None, "very_high_severity"),
    ({"symptomType": "fever", "severity": 4, "startedAt": NOW - timedelta(days=4)}, None, "prolonged_fever"),
    ({"symptomType": "headache", "severity": 7, "onset": "sudden"}, None, "sudden_severe_headache"),
    ({"symptomType": "dizziness", "severity": 3}, {"medical": {"diabetes": {"lastSugar": "140"}}},
     "condition_combination:diabetes+dizziness"),
])
def test_red_flag_rules(symptom, profile, expected):
    result = red_flag_gate.evaluate(symptom, profile, now=NOW)
    assert result["redFlag"] is True and result["riskLevel"] == "high"
    assert expected in result["reasons"]
    assert result["rulesStatus"] == "pending_clinical_review"


@pytest.mark.parametrize("symptom,profile", [
    ({"symptomType": "headache", "severity": 6}, None),
    ({"symptomType": "fever", "severity": 4, "startedAt": NOW - timedelta(days=2)}, None),
    ({"symptomType": "fever", "severity": 4, "startedAt": NOW - timedelta(days=5), "endedAt": NOW}, None),
    ({"symptomType": "headache", "severity": 6, "onset": "sudden"}, None),
    ({"symptomType": "dizziness", "severity": 3}, {"medical": {"diabetes": None}}),
])
def test_no_red_flag(symptom, profile):
    result = red_flag_gate.evaluate(symptom, profile, now=NOW)
    assert result["redFlag"] is False and result["reasons"] == []


# ---------------- symptoms API ----------------
def test_add_symptom_stores_canonical_entry(client, fake_db, fixed_now):
    res = client.post("/api/health/symptoms", headers=ALICE,
                      json={"symptomType": "headache", "severity": 6, "onset": "gradual", "notes": "after lunch"})
    assert res.status_code == 201
    body = res.get_json()
    assert body["redFlag"]["redFlag"] is False
    stored = fake_db.read(f"symptoms/alice/entries/{body['id']}")
    assert stored["symptomType"] == "headache" and stored["severity"] == 6
    assert stored["localDate"] == "2026-10-08" and stored["endedAt"] is None
    assert stored["schemaVersion"] == 1 and stored["source"] == "manual"


def test_chatbot_severity_word_and_duration(client, fake_db, fixed_now):
    res = client.post("/api/health/symptoms", headers=ALICE, json={
        "symptomType": "fever", "severityWord": "moderate", "durationBucket": "more_than_week", "source": "chatbot"})
    body = res.get_json()
    assert res.status_code == 201
    assert body["symptom"]["severity"] == catalog.SEVERITY_WORDS["moderate"] == 5
    assert body["symptom"]["localDate"] == "2026-09-30"          # started ~8 days ago
    assert "prolonged_fever" in body["redFlag"]["reasons"]


def test_red_flag_symptom_is_flagged_and_stored(client, fake_db, fixed_now):
    body = client.post("/api/health/symptoms", headers=ALICE,
                       json={"symptomType": "breathing_difficulty", "severity": 4}).get_json()
    assert body["redFlag"]["redFlag"] is True
    assert fake_db.read(f"symptoms/alice/entries/{body['id']}")["redFlag"]["redFlag"] is True


@pytest.mark.parametrize("payload", [
    {"symptomType": "unicorn_flu", "severity": 3},
    {"symptomType": "headache"},                         # no severity
    {"symptomType": "headache", "severity": 11},
    {"symptomType": "headache", "severity": 3, "hack": 1},  # unknown field
    {"symptomType": "headache", "severity": 3, "notes": "x" * 501},
])
def test_invalid_symptoms_rejected(client, fake_db, payload):
    res = client.post("/api/health/symptoms", headers=ALICE, json=payload)
    assert res.status_code == 400
    assert res.get_json()["error"] == "Invalid request"


def test_non_json_body_rejected(client, fake_db):
    res = client.post("/api/health/symptoms", headers=ALICE, data="x", content_type="text/plain")
    assert res.status_code == 400


def test_end_symptom_and_list_active(client, fake_db, fixed_now):
    sid = client.post("/api/health/symptoms", headers=ALICE,
                      json={"symptomType": "acidity", "severity": 4}).get_json()["id"]
    listed = client.get("/api/health/symptoms", headers=ALICE).get_json()
    assert [e["id"] for e in listed["entries"]] == [sid] and [e["id"] for e in listed["active"]] == [sid]

    res = client.patch(f"/api/health/symptoms/{sid}", headers=ALICE, json={"ended": True})
    assert res.status_code == 200 and res.get_json()["symptom"]["endedAt"] is not None
    assert client.get("/api/health/symptoms", headers=ALICE).get_json()["active"] == []


def test_cannot_touch_another_users_symptom(client, fake_db, fixed_now):
    sid = client.post("/api/health/symptoms", headers=ALICE,
                      json={"symptomType": "acidity", "severity": 4}).get_json()["id"]
    assert client.patch(f"/api/health/symptoms/{sid}", headers=BOB, json={"ended": True}).status_code == 404
    assert client.get("/api/health/symptoms", headers=BOB).get_json()["entries"] == []


def test_symptom_list_rejects_bad_date(client, fake_db):
    assert client.get("/api/health/symptoms?date=08-10-2026", headers=ALICE).status_code == 400


# ---------------- hydration & activities ----------------
def test_hydration_total_and_undo(client, fake_db, fixed_now):
    first = client.post("/api/health/hydration", headers=ALICE, json={"amountMl": 250}).get_json()
    second = client.post("/api/health/hydration", headers=ALICE, json={"amountMl": 500}).get_json()
    assert second["totalMl"] == 750
    assert client.get("/api/health/hydration", headers=ALICE).get_json()["totalMl"] == 750

    assert client.delete(f"/api/health/hydration/{first['id']}", headers=ALICE).status_code == 200
    assert client.get("/api/health/hydration", headers=ALICE).get_json()["totalMl"] == 500
    assert client.delete(f"/api/health/hydration/{second['id']}", headers=BOB).status_code == 404


@pytest.mark.parametrize("amount", [0, -5, 6000, "lots"])
def test_hydration_validation(client, fake_db, amount):
    assert client.post("/api/health/hydration", headers=ALICE, json={"amountMl": amount}).status_code == 400


def test_activities(client, fake_db, fixed_now):
    assert client.post("/api/health/activities", headers=ALICE,
                       json={"activityType": "walk", "minutes": 30}).status_code == 201
    assert client.post("/api/health/activities", headers=ALICE,
                       json={"activityType": "yoga", "minutes": 15}).status_code == 201
    body = client.get("/api/health/activities", headers=ALICE).get_json()
    assert body["totalMinutes"] == 45 and len(body["entries"]) == 2
    assert client.post("/api/health/activities", headers=ALICE,
                       json={"activityType": "flying", "minutes": 5}).status_code == 400


def test_health_endpoints_require_auth(client):
    for method, path in [("post", "/api/health/symptoms"), ("get", "/api/health/hydration"),
                         ("post", "/api/health/activities"), ("delete", "/api/health/hydration/x")]:
        assert getattr(client, method)(path).status_code == 401


# ---------------- food tags & detection reuse ----------------
class LLMSpy:
    """Counts AI calls and returns fixed results."""

    def __init__(self, monkeypatch, food="Aloo Paratha", complete_nutrition=True):
        self.vision = self.text = 0
        monkeypatch.setattr(meals_api, "get_nutrition_from_image_base64", self._vision)
        monkeypatch.setattr(meals_api, "get_nutrition_from_llm", self._text)
        self.food = food
        self.complete_nutrition = complete_nutrition

    def _vision(self, *_):
        self.vision += 1
        result = {"food_name": self.food}
        if self.complete_nutrition:
            result.update({"protein": 8, "carbs": 60, "fat": 18, "fiber": 4, "sugar": 3,
                           "tags": ["oily", "fried", "bogus"]})
        return result

    def _text(self, food, *_):
        self.text += 1
        return {"protein": 8, "carbs": 60, "fat": 18, "fiber": 4, "sugar": 3, "tags": ["oily", "fried", "bogus"]}


def test_detection_reused_without_ai_calls(client, fake_db, fixed_now, monkeypatch):
    spy = LLMSpy(monkeypatch)
    det = client.post("/api/detect-food", headers=ALICE, json={"imageBase64": "abc", "imageType": "jpeg"}).get_json()
    assert det["tags"] == ["oily", "fried"] and det["detectionId"]
    assert (spy.vision, spy.text) == (1, 0)

    res = client.post("/api/add-meal", headers=ALICE, json={
        "mealType": "breakfast", "detectionId": det["detectionId"], "food": "aloo paratha", "quantity": "1"})
    assert res.status_code == 200
    assert (spy.vision, spy.text) == (1, 0)            # reused: no extra AI calls
    entry = fake_db.read(fake_db.paths("meals/alice/entries")[0])
    assert entry["detectedByAi"] is True and entry["tags"] == ["oily", "fried"] and entry["tagsSource"] == "ai"
    assert entry["nutrition"]["fat"] == 18.0


def test_changed_portion_recalculates_once_without_vision(client, fake_db, fixed_now, monkeypatch):
    spy = LLMSpy(monkeypatch)
    det = client.post("/api/detect-food", headers=ALICE, json={"imageBase64": "abc"}).get_json()
    client.post("/api/add-meal", headers=ALICE, json={
        "mealType": "lunch", "detectionId": det["detectionId"], "food": "Aloo Paratha", "quantity": "2", "unit": "piece"})
    assert (spy.vision, spy.text) == (1, 1)


def test_detection_falls_back_to_nutrition_call_when_vision_estimate_is_incomplete(
        client, fake_db, fixed_now, monkeypatch):
    spy = LLMSpy(monkeypatch, complete_nutrition=False)
    response = client.post("/api/detect-food", headers=ALICE, json={"imageBase64": "abc"})
    assert response.status_code == 200
    assert response.get_json()["protein"] == 8
    assert (spy.vision, spy.text) == (1, 1)


def test_image_nutrition_parser_normalizes_valid_estimate(monkeypatch):
    monkeypatch.setattr(meal_nutrition_service, "call_vision_llm", lambda *_: (
        '{"food_name":"Masala Chai","protein":2,"carbs":8,"fat":1,"fiber":0,"sugar":6,'
        '"tags":["sugary","unknown"]}'))
    detected = meal_nutrition_service.get_nutrition_from_image_base64("image")
    assert detected == {
        "food_name": "Masala Chai", "protein": 2, "carbs": 8, "fat": 1,
        "fiber": 0, "sugar": 6, "tags": ["sugary", "caffeine"],
    }
    assert meal_nutrition_service.has_image_nutrition(detected)


def test_image_nutrition_parser_leaves_incomplete_estimate_for_fallback(monkeypatch):
    monkeypatch.setattr(meal_nutrition_service, "call_vision_llm", lambda *_: (
        '{"food_name":"Rice","protein":4,"carbs":"20","fat":1}'))
    detected = meal_nutrition_service.get_nutrition_from_image_base64("image")
    assert detected == {"food_name": "Rice", "protein": 4, "fat": 1, "tags": []}
    assert not meal_nutrition_service.has_image_nutrition(detected)


def test_vision_client_passes_model_nutrition_through(monkeypatch):
    # Regression: the client used to replace the model's nutrients with zeros,
    # which then counted as a complete estimate (photo meals saved with 0 g).
    monkeypatch.setattr(llm_client, "_request_completion", lambda *_: (
        '```json\n{"food_name":"Poha","protein":5,"carbs":40,"fat":7,"fiber":3,'
        '"sugar":2,"tags":["oily"]}\n```', "model"))
    detected = meal_nutrition_service.get_nutrition_from_image_base64("image")
    assert detected == {"food_name": "Poha", "protein": 5, "carbs": 40, "fat": 7,
                        "fiber": 3, "sugar": 2, "tags": ["oily"]}


def test_vision_client_without_json_means_unknown_food(monkeypatch):
    monkeypatch.setattr(llm_client, "_request_completion", lambda *_: ("I can't tell.", "model"))
    detected = meal_nutrition_service.get_nutrition_from_image_base64("image")
    assert detected["food_name"] == llm_client.UNKNOWN_FOOD


@pytest.mark.parametrize("name", ["none", "None", "unknown", "No food", "N/A"])
def test_no_food_answers_mean_unknown_food(monkeypatch, name):
    monkeypatch.setattr(meal_nutrition_service, "call_vision_llm", lambda *_: (
        f'{{"food_name":"{name}","protein":0,"carbs":0,"fat":0,"fiber":0,"sugar":0}}'))
    detected = meal_nutrition_service.get_nutrition_from_image_base64("image")
    assert detected["food_name"] == llm_client.UNKNOWN_FOOD


def test_detect_food_rejects_no_food_answer(client, monkeypatch):
    monkeypatch.setattr(meal_nutrition_service, "call_vision_llm", lambda *_: (
        '{"food_name":"none","protein":0,"carbs":0,"fat":0,"fiber":0,"sugar":0}'))
    monkeypatch.setattr(meals_api, "get_nutrition_from_image_base64",
                        meal_nutrition_service.get_nutrition_from_image_base64)
    response = client.post("/api/detect-food", headers=ALICE,
                           json={"imageBase64": "aW1hZ2U=", "imageType": "jpeg"})
    assert response.status_code == 422


def test_user_tags_override_ai_tags(client, fake_db, fixed_now, monkeypatch):
    LLMSpy(monkeypatch)
    client.post("/api/add-meal", headers=ALICE, json={"mealType": "snacks", "food": "Masala chai",
                                                      "tags": ["sugary", "nonsense"]})
    entry = fake_db.read(fake_db.paths("meals/alice/entries")[0])
    assert entry["tags"] == ["sugary"] and entry["tagsSource"] == "user"


def test_detection_of_other_user_is_not_reused(client, fake_db, fixed_now, monkeypatch):
    LLMSpy(monkeypatch)
    det = client.post("/api/detect-food", headers=ALICE, json={"imageBase64": "abc"}).get_json()
    res = client.post("/api/add-meal", headers=BOB, json={"mealType": "lunch", "detectionId": det["detectionId"]})
    assert res.status_code == 422


def test_expired_detection(client, fake_db, fixed_now, monkeypatch):
    LLMSpy(monkeypatch)
    det = client.post("/api/detect-food", headers=ALICE, json={"imageBase64": "abc"}).get_json()
    from doctor_me.core import timeutil
    monkeypatch.setattr(timeutil, "utcnow", lambda: NOW + timedelta(hours=25))
    res = client.post("/api/add-meal", headers=ALICE, json={"mealType": "lunch", "detectionId": det["detectionId"]})
    assert res.status_code == 422


def test_detection_failure_is_422(client, fake_db, fixed_now, monkeypatch):
    spy = LLMSpy(monkeypatch, food="Unknown Food")
    res = client.post("/api/detect-food", headers=ALICE, json={"imageBase64": "abc"})
    assert res.status_code == 422 and spy.text == 0


@pytest.mark.parametrize("payload,status", [
    ({"imageBase64": "a" * (meals_api.MAX_IMAGE_BASE64_CHARS + 1)}, 413),
    ({"imageBase64": "abc", "imageType": "gif"}, 400),
])
def test_image_limits(client, fake_db, payload, status):
    assert client.post("/api/detect-food", headers=ALICE, json=payload).status_code == status


def test_skipped_meal_makes_no_ai_call(client, fake_db, fixed_now, monkeypatch):
    spy = LLMSpy(monkeypatch)
    res = client.post("/api/add-meal", headers=ALICE, json={"mealType": "breakfast", "skipped": True})
    assert res.status_code == 200 and res.get_json()["skipped"] is True
    entry = fake_db.read(fake_db.paths("meals/alice/entries")[0])
    assert entry["skipped"] is True and entry["food"] is None and (spy.vision, spy.text) == (0, 0)


def test_tag_normalisation():
    assert catalog.normalize_tags(["Oily", "x", "oily"]) == ["oily"]
    assert catalog.normalize_tags("OILY") == ["oily"]
    assert catalog.normalize_tags(None) == []
    assert catalog.normalize_tags([], "Steak") == []
    assert catalog.normalize_tags([], "masala chai") == ["caffeine"]
