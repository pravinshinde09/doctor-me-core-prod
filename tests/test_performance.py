"""Response-time measures: parallel Firestore reads and per-operation AI reasoning."""
import time

import pytest

from doctor_me import config
from doctor_me.core.concurrency import run_parallel
from doctor_me.integrations import llm_client


def test_run_parallel_returns_results_in_call_order():
    assert run_parallel(lambda: 1, lambda: "two", lambda: [3]) == [1, "two", [3]]
    assert run_parallel(lambda: "only") == ["only"]
    assert run_parallel() == []


def test_run_parallel_runs_calls_at_the_same_time():
    def slow():
        time.sleep(0.2)
        return True

    started = time.perf_counter()
    assert run_parallel(slow, slow, slow, slow) == [True] * 4
    assert time.perf_counter() - started < 0.6   # sequential would take 0.8 s


def test_run_parallel_reraises_a_failure():
    def boom():
        raise ValueError("read failed")

    with pytest.raises(ValueError, match="read failed"):
        run_parallel(lambda: 1, boom)


def test_run_parallel_can_nest():
    assert run_parallel(lambda: run_parallel(lambda: 1, lambda: 2), lambda: 3) == [[1, 2], 3]


@pytest.mark.parametrize("operation", ["chat", "meal_nutrition", "food_image_detection"])
def test_quick_operations_turn_reasoning_off_by_default(monkeypatch, operation):
    monkeypatch.setattr(config, "LLM_QUICK_REASONING_EFFORT", "none")
    monkeypatch.setattr(config, "LLM_REASONING_EFFORT", "low")
    assert llm_client._models("m", operation)["reasoning"] == {"enabled": False}


def test_analysis_keeps_its_own_reasoning_effort(monkeypatch):
    monkeypatch.setattr(config, "LLM_QUICK_REASONING_EFFORT", "none")
    monkeypatch.setattr(config, "LLM_REASONING_EFFORT", "low")
    assert llm_client._models("m", "health_analysis")["reasoning"] == {"effort": "low"}


def test_empty_effort_leaves_reasoning_to_the_provider(monkeypatch):
    monkeypatch.setattr(config, "LLM_QUICK_REASONING_EFFORT", "")
    assert "reasoning" not in llm_client._models("m", "chat")


def test_quick_operation_payloads_carry_their_reasoning(monkeypatch):
    monkeypatch.setattr(config, "LLM_QUICK_REASONING_EFFORT", "none")
    sent = []
    monkeypatch.setattr(llm_client, "_request_completion",
                        lambda payload, *_: (sent.append(payload), ('{"food_name":"Idli"}', {}))[1])
    llm_client.call_vision_llm("aW1hZ2U=")
    llm_client.call_llm("prompt", operation="meal_nutrition")
    assert [p["reasoning"] for p in sent] == [{"enabled": False}, {"enabled": False}]


def test_chat_over_the_rate_limit_never_calls_the_ai(app, client, fake_db, monkeypatch):
    # /chat builds the health context while the rate limit is checked; the
    # limit must still stop the request before any AI call.
    from doctor_me.services import chat_service
    from tests.conftest import ALICE

    calls = []
    monkeypatch.setattr(chat_service, "chat_with_llm",
                        lambda *a, **k: calls.append(1) or "ok")
    monkeypatch.setattr(config, "AI_RATE_LIMIT_CHAT", 1)
    monkeypatch.setitem(app.config, "RATE_LIMIT_ENABLED", True)

    first = client.post("/chat", json={"message": "hi"}, headers=ALICE)
    second = client.post("/chat", json={"message": "hi again"}, headers=ALICE)
    assert (first.status_code, second.status_code) == (200, 429)
    assert calls == [1]


def test_chat_without_a_message_is_rejected_before_any_work(client, monkeypatch):
    from doctor_me.services import chat_service
    from tests.conftest import ALICE

    monkeypatch.setattr(chat_service, "health_context",
                        lambda *a: pytest.fail("context built for an invalid request"))
    assert client.post("/chat", json={}, headers=ALICE).status_code == 400
