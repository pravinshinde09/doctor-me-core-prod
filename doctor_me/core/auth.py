"""Firebase ID-token authentication for Flask routes.

Usage:
    @app.route("/thing")
    @require_auth
    def thing():
        uid = g.uid   # verified Firebase UID; never read userId from the request
"""
import logging
from functools import wraps

from firebase_admin import auth as firebase_auth
from flask import g, request

from doctor_me import config
from doctor_me.core import cache
from doctor_me.core.errors import error_response
from doctor_me.integrations.firebase import get_app

logger = logging.getLogger(__name__)


def _bearer_token():
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def _claimed_user_id():
    """userId still sent by older app versions (query or JSON body)."""
    claimed = request.args.get("userId")
    if claimed is None and request.is_json:
        body = request.get_json(silent=True)
        if isinstance(body, dict):
            claimed = body.get("userId")
    return claimed


class AuthUnavailable(Exception):
    """Firebase cannot be initialised (missing or invalid service-account key)."""


def verify_token(token):
    """Return the decoded token, or raise a firebase_admin auth error.
    Raises AuthUnavailable when Firebase itself is not configured, so a server
    problem is never reported to the client as a bad token."""
    try:
        get_app()
    except (OSError, ValueError) as e:  # key file missing/unreadable, or key JSON invalid
        raise AuthUnavailable(type(e).__name__) from e
    decoded = firebase_auth.verify_id_token(token)   # signature, expiry, audience
    if config.AUTH_CHECK_REVOKED:
        _check_not_revoked(decoded)
    return decoded


def _auth_user_state(uid):
    """The parts of the Firebase user record the revocation check needs, reused
    from Redis for AUTH_REVOCATION_CACHE_SECONDS (fetched every time without Redis)."""
    key = cache.user_key(cache.AUTH_USER, uid)
    state = cache.get_json(key)
    if not isinstance(state, dict):
        user = firebase_auth.get_user(uid)
        state = {"disabled": bool(user.disabled),
                 "validAfterMs": int(user.tokens_valid_after_timestamp or 0)}
        cache.set_json(key, state, config.AUTH_REVOCATION_CACHE_SECONDS)
    return state


def _check_not_revoked(decoded):
    """Same rule as verify_id_token(check_revoked=True): the account is not
    disabled, and the token was issued after the user's sessions were last revoked."""
    state = _auth_user_state(decoded["uid"])
    if state.get("disabled"):
        raise firebase_auth.UserDisabledError("The user record is disabled.")
    if int(decoded.get("iat") or 0) * 1000 < int(state.get("validAfterMs") or 0):
        raise firebase_auth.RevokedIdTokenError("The Firebase ID token has been revoked.")


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        token = _bearer_token()
        if token is None:
            return error_response("Authentication required", "authentication_required", 401)

        try:
            decoded = verify_token(token)
        except (firebase_auth.InvalidIdTokenError, firebase_auth.UserDisabledError,
                firebase_auth.UserNotFoundError, ValueError):
            # Covers expired and revoked tokens (subclasses of InvalidIdTokenError)
            # and tokens of deleted accounts (no user record left).
            return error_response("Invalid or expired token", "invalid_or_expired_token", 401)
        except firebase_auth.CertificateFetchError:
            logger.exception("Could not fetch Firebase public keys")
            return error_response("Authentication service unavailable",
                                  "authentication_unavailable", 503)
        except AuthUnavailable:
            logger.error("Firebase is not configured; cannot verify tokens (see /readyz)",
                         exc_info=True)
            return error_response("Authentication service unavailable",
                                  "authentication_unavailable", 503)

        g.uid = decoded["uid"]
        # Seconds since epoch of the actual sign-in (unchanged by token refresh).
        g.auth_time = decoded.get("auth_time")

        # Transition period: older clients still send userId. It is never used,
        # but a mismatch means the client is trying to act as another user.
        claimed = _claimed_user_id()
        if claimed is not None and claimed != g.uid:
            logger.warning("userId mismatch on %s %s", request.method, request.path)
            return error_response("Forbidden", "forbidden", 403)

        return fn(*args, **kwargs)

    return wrapper
