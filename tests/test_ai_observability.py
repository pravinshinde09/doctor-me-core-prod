import logging

import pytest
import requests
from flask import g

from doctor_me.integrations import llm_client

PRIVATE_TEXT = "private-health-detail-789"
PRIVATE_KEY = "private-api-key-456"


class _Response:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        return None

    def json(self):
        return self.body


def _ai_records(caplog, event):
    return [record for record in caplog.records if record.getMessage() == event]


def test_ai_success_logs_safe_provider_metrics_and_fallback(app, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="doctor_me.integrations.llm_client")
    monkeypatch.setattr(llm_client, "OPENROUTER_KEY", PRIVATE_KEY)
    monkeypatch.setattr(llm_client._session, "post", lambda *_args, **_: _Response({
        "model": "fallback-model",
        "choices": [{"message": {"content": "safe response"}}],
        "usage": {"prompt_tokens": 23, "completion_tokens": 11},
    }))

    with app.test_request_context("/chat"):
        g.request_id = "request-123"
        content, usage = llm_client.chat_completion(
            [{"role": "user", "content": PRIVATE_TEXT}],
            "requested-model",
            timeout=1,
            operation="chat",
        )

    assert content == "safe response"
    assert usage["prompt_tokens"] == 23
    [record] = _ai_records(caplog, "ai_request_completed")
    assert record.request_id == "request-123"
    assert record.ai_provider == "openrouter"
    assert record.ai_operation == "chat"
    assert record.ai_requested_model == "requested-model"
    assert record.ai_model == "fallback-model"
    assert record.ai_fallback_used is True
    assert record.ai_status == "success"
    assert record.ai_input_tokens == 23
    assert record.ai_output_tokens == 11
    assert PRIVATE_TEXT not in caplog.text
    assert PRIVATE_KEY not in caplog.text


def test_ai_failure_logs_safe_reason_without_request_content(caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="doctor_me.integrations.llm_client")

    def timeout(*_args, **_):
        raise requests.Timeout(PRIVATE_TEXT)

    monkeypatch.setattr(llm_client._session, "post", timeout)
    with pytest.raises(llm_client.LLMError, match="timeout"):
        llm_client.chat_completion(
            [{"role": "user", "content": PRIVATE_TEXT}],
            "requested-model",
            timeout=1,
            operation="chat",
        )

    [record] = _ai_records(caplog, "ai_request_completed")
    assert record.ai_status == "failure"
    assert record.ai_error_code == "timeout"
    assert record.ai_operation == "chat"
    assert PRIVATE_TEXT not in caplog.text
    assert PRIVATE_KEY not in caplog.text


def test_chat_and_meal_operations_can_select_distinct_models(monkeypatch):
    seen = []

    def fake_completion(messages, model, *_args, **_):
        seen.append(model)
        return "ok", {}

    monkeypatch.setattr(llm_client, "chat_completion", fake_completion)
    monkeypatch.setattr(llm_client, "MEAL_MODEL", "meal-fast-model")
    monkeypatch.setattr(llm_client, "CHAT_MODEL", "chat-fast-model")
    llm_client.call_llm("nutrition prompt", operation="meal_nutrition")
    llm_client.chat_with_llm([{"role": "user", "content": "hello"}])
    assert seen == ["meal-fast-model", "chat-fast-model"]


def test_json_log_lines_keep_exception_tracebacks():
    import json
    import sys

    from doctor_me.core.observability import JsonFormatter

    try:
        raise FileNotFoundError("serviceAccountKey.json")
    except FileNotFoundError:
        record = logging.LogRecord("doctor_me", logging.ERROR, __file__, 1,
                                   "Unhandled error", None, sys.exc_info())
    record.request_id = "request-123"
    line = json.loads(JsonFormatter().format(record))
    assert line["message"] == "Unhandled error"
    assert line["request_id"] == "request-123"
    assert "Traceback" in line["exception"]
    assert "FileNotFoundError: serviceAccountKey.json" in line["exception"]
