"""Standard JSON API error responses and the app-wide error handlers."""
import logging

from flask import g, jsonify, request
from werkzeug.exceptions import HTTPException

from doctor_me.core.rate_limiter import RateLimitExceeded

logger = logging.getLogger(__name__)


def error_response(message, code, status=400, details=None):
    body = {"error": message, "code": code}
    if details:
        body["details"] = details
    return jsonify(body), status


def register_error_handlers(app):
    """Never return exception details to clients; they are logged server-side."""

    @app.errorhandler(RateLimitExceeded)
    def handle_rate_limit(e):
        response = jsonify({
            "error": "Rate limit exceeded",
            "code": "rate_limited",
            "retryAfter": e.retry_after,
        })
        response.status_code = 429
        response.headers["Retry-After"] = str(e.retry_after)
        return response

    @app.errorhandler(HTTPException)
    def handle_http_error(e):
        code = e.name.lower().replace(" ", "_") if e.name else "http_error"
        return error_response(e.description or e.name, code, e.code)

    @app.errorhandler(Exception)
    def handle_unexpected_error(e):
        logger.exception("Unhandled error on %s %s", request.method, request.path,
                         extra={"request_id": getattr(g, "request_id", None)})
        return error_response("Internal server error", "internal_server_error", 500)
