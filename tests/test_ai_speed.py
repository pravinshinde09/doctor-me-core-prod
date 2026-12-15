"""Fewer and faster AI calls: nutrition cache and kept-open provider connection."""
import json

import pytest
import requests
from urllib3.exceptions import NewConnectionError, ProtocolError

from doctor_me import config
from doctor_me.core import cache
from doctor_me.integrations import llm_client
from doctor_me.services import meal_nutrition_service as nutrition
from tests.conftest import ALICE, BOB

ANSWER = {"protein": 9, "carbs": 40, "fat": 5, "fiber": 6, "sugar": 2, "tags": ["oily", "made_up"]}


@pytest.fixture
def ai(monkeypatch):
    """Scripted nutrition AI; ai.calls counts the real calls."""
    class AI:
        calls, answer = 0, ANSWER

    def call_llm(prompt, operation):
        AI.calls += 1
        return json.dumps(AI.answer)

    monkeypatch.setattr(nutrition, "call_llm", call_llm)
    return AI


# ---------------- nutrition cache ----------------
def test_same_food_and_portion_is_estimated_once(ai, fake_redis):
    first = nutrition.get_nutrition_from_llm("Dal Rice", "1", "serving")
    assert first["tags"] == ["oily"]
    for food, quantity, unit in [("Dal Rice", "1", "serving"), ("  dal   rice ", 1, "Serving"), ("DAL RICE", "१", "serving")]:
        assert nutrition.get_nutrition_from_llm(food, quantity, unit) == first
    assert ai.calls == 1


@pytest.mark.parametrize("other", [("dal rice", "2", "serving"), ("dal rice", "1", "bowl"), ("dal", "1", "serving")])
def test_other_food_or_portion_is_estimated_again(ai, fake_redis, other):
    nutrition.get_nutrition_from_llm("dal rice", "1", "serving")
    nutrition.get_nutrition_from_llm(*other)
    assert ai.calls == 2


def test_cache_stores_no_food_text_and_expires(ai, fake_redis):
    nutrition.get_nutrition_from_llm("my private soup")
    [key] = fake_redis.keys("*")
    assert "soup" not in key and "soup" not in fake_redis.get(key)
    assert 0 < fake_redis.ttl(key) <= config.NUTRITION_CACHE_SECONDS


@pytest.mark.parametrize("bad", [{"protein": 5}, {**ANSWER, "fat": "unknown"}, {**ANSWER, "sugar": -1}])
def test_incomplete_answers_are_not_reused(ai, fake_redis, bad):
    ai.answer = bad
    nutrition.get_nutrition_from_llm("dal rice")
    assert fake_redis.keys("*") == []
    ai.answer = ANSWER
    assert nutrition.get_nutrition_from_llm("dal rice")["protein"] == 9 and ai.calls == 2


def test_works_without_redis_and_when_switched_off(ai, monkeypatch, request):
    nutrition.get_nutrition_from_llm("dal rice")
    nutrition.get_nutrition_from_llm("dal rice")
    assert ai.calls == 2                                   # no Redis: ask every time
    redis = request.getfixturevalue("fake_redis")
    monkeypatch.setattr(config, "NUTRITION_CACHE_SECONDS", 0)
    nutrition.get_nutrition_from_llm("dal rice")
    assert redis.keys("*") == []


def test_repeated_meal_is_saved_without_a_second_ai_call(client, fake_db, fake_redis, ai):
    body = {"mealType": "lunch", "food": "Dal Rice", "quantity": "1", "unit": "serving"}
    for user in (ALICE, ALICE, BOB):                       # a write clears user entries, not this one
        assert client.post("/api/add-meal", json=body, headers=user).status_code == 200
    assert ai.calls == 1
    saved = [fake_db.read(p) for p in fake_db.paths("meals/alice/entries")]
    assert [m["nutrition"]["protein"] for m in saved] == [9, 9] and all(m["tags"] == ["oily"] for m in saved)


def test_shared_key_keeps_parts_apart():
    assert cache.shared_key("n", "a", "bc") != cache.shared_key("n", "ab", "c")


# ---------------- provider connection ----------------
class _Ok:
    def raise_for_status(self):
        return None

    def json(self):
        return {"choices": [{"message": {"content": "hello"}}]}


def post_script(monkeypatch, *steps):
    steps, calls = list(steps), []

    def post(*args, **kwargs):
        calls.append(kwargs)
        step = steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    monkeypatch.setattr(llm_client._session, "post", post)
    return calls


def ask():
    return llm_client.chat_completion([{"role": "user", "content": "hi"}], "m", timeout=1)[0]


DROPPED = requests.ConnectionError(ProtocolError("Connection aborted."))


def test_dropped_idle_connection_is_retried_once(monkeypatch):
    calls = post_script(monkeypatch, DROPPED, _Ok())
    assert ask() == "hello" and len(calls) == 2

    calls = post_script(monkeypatch, DROPPED, DROPPED, _Ok())
    with pytest.raises(llm_client.LLMError):
        ask()
    assert len(calls) == 2


@pytest.mark.parametrize("error", [
    requests.ReadTimeout("slow"), requests.ConnectTimeout("slow"),
    requests.ConnectionError(NewConnectionError(None, "refused")),
])
def test_real_failures_are_not_retried(monkeypatch, error):
    calls = post_script(monkeypatch, error, _Ok())
    with pytest.raises(llm_client.LLMError):
        ask()
    assert len(calls) == 1


def test_connection_lost_while_waiting_for_the_answer_is_not_retried(monkeypatch):
    monkeypatch.setattr(llm_client, "_STALE_CONNECTION_SECONDS", -1)
    calls = post_script(monkeypatch, DROPPED, _Ok())
    with pytest.raises(llm_client.LLMError):
        ask()
    assert len(calls) == 1
