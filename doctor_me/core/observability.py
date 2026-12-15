"""Structured JSON logging and per-request IDs.

Every log line is one JSON object. Requests get an ID (returned in the
X-Request-ID header) that is attached to request and AI-call log lines.
"""
import json
import logging
import time
import uuid

from flask import g, has_request_context, request

logger = logging.getLogger(__name__)

# Extra fields copied from a log record into the JSON line when present.
LOG_FIELDS = (
    "request_id", "method", "path", "status", "duration_ms", "ai_operation", "ai_provider",
    "ai_model", "ai_requested_model", "ai_fallback_used", "ai_status", "ai_error_code",
    "ai_latency_ms", "ai_first_token_ms", "ai_input_tokens", "ai_output_tokens", "ai_attempt", "ai_attempts",
    "ai_attempt_outcome",
)


class JsonFormatter(logging.Formatter):
    def format(self, record):
        data = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in LOG_FIELDS:
            value = getattr(record, key, None)
            if value is not None:
                data[key] = value
        # logger.exception()/exc_info=True: keep the traceback, inside the same JSON line.
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            data["stack"] = self.formatStack(record.stack_info)
        return json.dumps(data, ensure_ascii=False, default=str)


def configure_logging(debug=False):
    logging.basicConfig(level=logging.DEBUG if debug else logging.INFO, format="%(message)s")
    for handler in logging.getLogger().handlers:
        handler.setFormatter(JsonFormatter())


def current_request_id():
    """The ID of the request being handled, or None outside a request."""
    return getattr(g, "request_id", None) if has_request_context() else None


def register_request_hooks(app):
    @app.before_request
    def start_request():
        g.request_id = uuid.uuid4().hex
        g.request_started = time.perf_counter()

    @app.after_request
    def finish_request(response):
        duration_ms = int((time.perf_counter() - getattr(g, "request_started", time.perf_counter())) * 1000)
        response.headers["X-Request-ID"] = g.request_id
        logger.info("request_completed", extra={
            "request_id": g.request_id,
            "method": request.method,
            "path": request.path,
            "status": response.status_code,
            "duration_ms": duration_ms,
        })
        return response
