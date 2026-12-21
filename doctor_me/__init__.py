"""Doctor-me core API (Flask).

Use the application factory; nothing is started at import time:

    from doctor_me import create_app
    app = create_app()
"""
import logging

from flask import Flask, Request, abort, request
from flask_cors import CORS

from doctor_me import config

logger = logging.getLogger(__name__)


class SizeLimitedRequest(Request):
    """Refuses a body sent without a Content-Length (chunked) that reaches
    MAX_CONTENT_LENGTH. Werkzeug stops reading there but returns the cut-off body
    as if it were complete, so the route would see broken or partial JSON."""

    def get_data(self, *args, **kwargs):
        data = super().get_data(*args, **kwargs)
        limit = self.max_content_length
        if limit is not None and self.content_length is None and len(data) >= limit:
            abort(413, description="Request too large")
        return data


def create_app(overrides=None):
    """Build and configure the Flask app.

    `overrides` updates app.config, e.g. {"TESTING": True, "RATE_LIMIT_ENABLED": False}.
    """
    from doctor_me.api import register_blueprints
    from doctor_me.core.cache import register_cache_invalidation
    from doctor_me.core.errors import register_error_handlers
    from doctor_me.core.observability import configure_logging, register_request_hooks

    config.validate_config(require_ai_key=True)
    configure_logging(debug=config.DEBUG)
    _log_startup_warnings()

    app = Flask(__name__)
    app.config.update(
        DEBUG=config.DEBUG,
        RATE_LIMIT_ENABLED=True,
        # Bodies without a Content-Length (chunked): see SizeLimitedRequest.
        MAX_CONTENT_LENGTH=config.MAX_REQUEST_BYTES,
    )
    if overrides:
        app.config.update(overrides)

    app.request_class = SizeLimitedRequest
    # Only listed origins (plus localhost in development) may call the API from a browser.
    CORS(app, origins=config.cors_origins())
    register_request_hooks(app)
    _register_security_headers(app)
    _register_size_limit(app)
    register_cache_invalidation(app)
    register_error_handlers(app)
    register_blueprints(app)
    return app


def _register_security_headers(app):
    @app.after_request
    def add_security_headers(response):
        # A JSON API: nothing may be sniffed as HTML, framed, or kept in a cache
        # (answers hold health data). A route's own Cache-Control (the chat stream) is kept.
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        headers.setdefault("Referrer-Policy", "no-referrer")
        headers.setdefault("Cache-Control", "no-store")
        if not config.IS_DEVELOPMENT:
            headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response


def _register_size_limit(app):
    @app.before_request
    def reject_large_body():
        # Before auth and before the body is read: a stated size over the limit
        # is refused at once instead of being loaded into memory first.
        limit = app.config.get("MAX_CONTENT_LENGTH")
        if limit and request.content_length and request.content_length > limit:
            abort(413, description="Request too large")


def _log_startup_warnings():
    # Firebase starts lazily on the first request; say clearly at boot if it can't.
    firebase_problem = config.firebase_credentials_problem()
    if firebase_problem:
        logger.error("Firebase is not configured (%s). Authenticated endpoints will fail.", firebase_problem)
    if not config.IS_DEVELOPMENT and not config.ALLOWED_ORIGINS:
        logger.info("ALLOWED_ORIGINS is empty: browser (web) clients are blocked; mobile apps are unaffected.")
