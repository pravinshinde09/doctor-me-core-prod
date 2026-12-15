"""/chat/stream: the assistant's reply is sent as it is written (server-sent events)."""
import json
import logging
import socket
import sys
import threading
import time

import pytest
import requests

from doctor_me.integrations import llm_client
from doctor_me.integrations.llm_client import LLMError
from doctor_me.services import chat_service
from tests.conftest import ALICE


def events(res):
    """[(event, data)] from a text/event-stream body."""
    out = []
    for block in res.get_data(as_text=True).strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


# ---------------- endpoint ----------------
def test_stream_sends_pieces_then_done(client, monkeypatch):
    seen = {}

    def fake(msgs, language="en", **_):
        seen["msgs"], seen["language"] = msgs, language
        return iter(["Rest ", "and drink ", "पानी."])

    monkeypatch.setattr(chat_service, "stream_chat_with_llm", fake)
    res = client.post("/chat/stream", json={"message": "hi", "language": "hi",
                                            "history": [{"role": "assistant", "content": "Hello"}]},
                      headers=ALICE)
    assert res.status_code == 200
    assert res.mimetype == "text/event-stream"
    assert res.headers["Cache-Control"] == "no-cache"
    assert events(res) == [
        ("delta", {"text": "Rest "}), ("delta", {"text": "and drink "}), ("delta", {"text": "पानी."}),
        ("done", {"personalized": False}),
    ]
    assert seen["language"] == "hi"
    assert seen["msgs"] == [{"role": "assistant", "content": "Hello"}, {"role": "user", "content": "hi"}]


def test_stream_refused_before_reply_is_a_json_503(client, monkeypatch):
    def refused(*_a, **_k):
        raise LLMError("http_429")
    monkeypatch.setattr(chat_service, "stream_chat_with_llm", refused)
    res = client.post("/chat/stream", json={"message": "hi"}, headers=ALICE)
    assert res.status_code == 503
    assert res.get_json() == {"error": "AI service unavailable"}


def test_stream_failing_part_way_ends_with_error_event(client, monkeypatch):
    def pieces():
        yield "Rest "
        raise LLMError("stream_error")
    monkeypatch.setattr(chat_service, "stream_chat_with_llm", lambda *_a, **_k: pieces())
    res = client.post("/chat/stream", json={"message": "hi"}, headers=ALICE)
    assert events(res) == [("delta", {"text": "Rest "}), ("error", {"error": "AI service unavailable"})]


@pytest.mark.parametrize("body", [{"message": "  "}, {"message": 5}, {}, ["message"]])
def test_stream_validates_body_like_chat(client, body):
    assert client.post("/chat/stream", json=body, headers=ALICE).status_code == 400
    assert client.post("/chat", json=body, headers=ALICE).status_code == 400


def test_stream_requires_auth(client):
    assert client.post("/chat/stream", json={"message": "hi"}).status_code == 401


def test_stream_is_rate_limited_before_any_ai_call(client, app, monkeypatch):
    from doctor_me.core import rate_limiter

    def limited(*_a, **_k):
        raise rate_limiter.RateLimitExceeded(30)
    monkeypatch.setattr("doctor_me.api.chat.enforce_rate_limit", limited)
    monkeypatch.setattr(chat_service, "stream_chat_with_llm",
                        lambda *_a, **_k: pytest.fail("AI called despite the rate limit"))
    res = client.post("/chat/stream", json={"message": "hi"}, headers=ALICE)
    assert res.status_code == 429


# ---------------- provider stream parsing ----------------
class _StreamResponse:
    def __init__(self, lines, status=200):
        self.lines, self.status, self.closed = lines, status, False

    def raise_for_status(self):
        if self.status >= 400:
            res = requests.Response()
            res.status_code = self.status
            raise requests.HTTPError(response=res)

    def iter_lines(self):
        for line in self.lines:
            yield line.encode("utf-8")

    def close(self):
        self.closed = True


def _sse(chunk):
    return "data: " + json.dumps(chunk, ensure_ascii=False)


def _delta(text):
    return _sse({"model": "m", "choices": [{"delta": {"content": text}}]})


def _provider(monkeypatch, response):
    sent = {}

    def post(url, headers=None, json=None, timeout=None, stream=False):
        sent.update(payload=json, stream=stream)
        return response

    monkeypatch.setattr(llm_client._session, "post", post)
    return sent


def test_stream_parses_provider_events(monkeypatch):
    res = _StreamResponse([
        ": OPENROUTER PROCESSING", "",
        _delta("\n "), _delta("Drink "), "", _delta("पानी"), _delta(""),
        _sse({"choices": [{"delta": {}}], "usage": {"prompt_tokens": 5, "completion_tokens": 3}}),
        "data: [DONE]",
    ])
    sent = _provider(monkeypatch, res)
    pieces = list(llm_client.stream_chat_with_llm(["hi"], language="hi"))
    assert pieces == ["Drink ", "पानी"]          # leading whitespace dropped
    assert sent["stream"] is True and sent["payload"]["stream"] is True
    assert "Hindi" in sent["payload"]["messages"][0]["content"]
    assert res.closed


def test_stream_refused_request_raises_before_iterating(monkeypatch):
    _provider(monkeypatch, _StreamResponse([], status=429))
    with pytest.raises(LLMError, match="http_429"):
        llm_client.stream_chat_with_llm(["hi"])


def test_stream_timeout_raises_before_iterating(monkeypatch):
    def timeout(*_a, **_k):
        raise requests.Timeout()
    monkeypatch.setattr(llm_client._session, "post", timeout)
    with pytest.raises(LLMError, match="timeout"):
        llm_client.stream_chat_with_llm(["hi"])


@pytest.mark.parametrize(("lines", "code"), [
    ([_delta("Hi"), _sse({"error": {"code": 429, "message": "rate limited upstream"}})], "stream_error_429"),
    ([_delta("  "), "data: [DONE]"], "empty_reply"),
    ([_delta("Hi"), "data: {not json"], "JSONDecodeError"),
])
def test_stream_failures_part_way_raise_from_the_iterator(monkeypatch, lines, code):
    res = _StreamResponse(lines)
    _provider(monkeypatch, res)
    with pytest.raises(LLMError, match=code):
        list(llm_client.stream_chat_with_llm(["hi"]))
    assert res.closed


def test_stream_logs_first_token_time_without_content(app, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="doctor_me.integrations.llm_client")
    _provider(monkeypatch, _StreamResponse([_delta("secret reply"), "data: [DONE]"]))
    list(llm_client.stream_chat_with_llm(["my private symptom"]))
    [record] = [r for r in caplog.records if r.getMessage() == "ai_request_completed"]
    assert record.ai_status == "success" and record.ai_operation == "chat"
    assert isinstance(record.ai_first_token_ms, int)
    text = json.dumps(record.__dict__, default=str)
    assert "secret reply" not in text and "my private symptom" not in text


# ---------------- total time limit ----------------
class _SlowStream(_StreamResponse):
    """Each line arrives `step` seconds (on a fake clock) after the previous one."""
    def __init__(self, lines, clock, step):
        super().__init__(lines)
        self.clock, self.step = clock, step

    def iter_lines(self):
        for line in self.lines:
            self.clock[0] += self.step
            yield line.encode("utf-8")


def _fake_clock(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(llm_client, "time", type("T", (), {"perf_counter": staticmethod(lambda: clock[0])}))
    return clock


def test_stream_kept_open_past_the_limit_is_abandoned(monkeypatch):
    # Keep-alive comments every 20 s never trip the 60 s read timeout; the total limit stops it.
    monkeypatch.setattr(llm_client.config, "LLM_STREAM_MAX_SECONDS", 90)
    clock = _fake_clock(monkeypatch)
    res = _SlowStream([_delta("Hi")] + [": OPENROUTER PROCESSING"] * 10 + ["data: [DONE]"], clock, step=20)
    _provider(monkeypatch, res)
    pieces = llm_client.stream_chat_with_llm(["hi"])
    assert next(pieces) == "Hi"
    with pytest.raises(LLMError, match="stream_timeout"):
        list(pieces)
    assert res.closed


def test_stream_finishing_within_the_limit_is_kept(monkeypatch):
    monkeypatch.setattr(llm_client.config, "LLM_STREAM_MAX_SECONDS", 90)
    clock = _fake_clock(monkeypatch)
    _provider(monkeypatch, _SlowStream([_delta("Hi "), _delta("there"), "data: [DONE]"], clock, step=29))
    assert list(llm_client.stream_chat_with_llm(["hi"])) == ["Hi ", "there"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not wake a waiting read; CI runs this on Linux")
@pytest.mark.parametrize("chunked", [True, False])
def test_silent_provider_is_stopped_at_the_limit(monkeypatch, chunked):
    """A real connection to a local server that sends one piece, then nothing. The
    read timeout (30 s) must not decide when the reply ends; the total limit (1 s) does."""
    piece = (_delta("Hi" + " " * 600) + "\n\n").encode("utf-8")   # fills the 512-byte read buffer
    release = threading.Event()

    def serve(listener):
        conn, _ = listener.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n")
            if chunked:
                conn.sendall(b"Transfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n" % (len(piece), piece))
            else:
                conn.sendall(b"Connection: close\r\n\r\n" + piece)
            release.wait(30)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        server = threading.Thread(target=serve, args=(listener,), daemon=True)
        server.start()
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/"
        # Session.send, because conftest blocks every other way to make a request.
        monkeypatch.setattr(llm_client._session, "post", lambda *_a, json=None, **_k: requests.Session().send(
            requests.Request("POST", url, json=json).prepare(), stream=True, timeout=30))
        monkeypatch.setattr(llm_client.config, "LLM_STREAM_MAX_SECONDS", 1)
        started = time.perf_counter()
        with pytest.raises(LLMError, match="stream_timeout"):
            list(llm_client.stream_chat_with_llm(["hi"]))
        took = time.perf_counter() - started
        release.set()
        server.join(5)
    assert 0.9 < took < 5
