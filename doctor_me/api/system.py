"""Operational endpoints: liveness, readiness and the OpenAPI document. No auth."""
import logging
import os

from flask import Blueprint, current_app, g, jsonify

from doctor_me import config
from doctor_me.integrations.firebase import get_db
from doctor_me.integrations.redis_client import RedisError, get_redis

logger = logging.getLogger(__name__)
system_bp = Blueprint("system", __name__)

OPENAPI_SPEC = os.path.join(config.PROJECT_ROOT, "docs", "openapi.json")


@system_bp.route("/openapi.json", methods=["GET"])
def openapi_spec():
    with open(OPENAPI_SPEC, encoding="utf-8") as f:
        return current_app.response_class(f.read(), mimetype="application/json")


# Liveness probe for the host (Render health check). No auth, no external calls.
@system_bp.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok"})


# Readiness probe for the host: verifies credentials are configured and
# Firestore can answer a read. It is separate from /healthz because liveness
# must remain successful while a dependency is temporarily unavailable.
@system_bp.route("/readyz", methods=["GET"])
def readyz():
    credentials_problem = config.firebase_credentials_problem()
    if credentials_problem:
        logger.warning("readiness check failed: Firebase credentials unavailable",
                       extra={"request_id": getattr(g, "request_id", None)})
        return jsonify({"status": "not_ready", "firebase": "not_configured"}), 503
    try:
        get_db().document("_readiness/check").get()
    except Exception:
        logger.warning("readiness check failed: Firestore unavailable",
                       extra={"request_id": getattr(g, "request_id", None)})
        return jsonify({"status": "not_ready", "firebase": "unavailable"}), 503

    body = {"status": "ready", "firebase": "ok"}
    # Redis is optional (Firestore is the fallback), so it is reported but
    # never makes the service not-ready.
    client = get_redis()
    if client is not None:
        try:
            client.ping()
            body["redis"] = "ok"
        except RedisError:
            logger.warning("readiness check: Redis unavailable, using Firestore fallback",
                           extra={"request_id": getattr(g, "request_id", None)})
            body["redis"] = "unavailable"
    return jsonify(body)
