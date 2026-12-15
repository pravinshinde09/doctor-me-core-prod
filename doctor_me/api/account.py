"""/api/account/* – consent, export, deletion (FutureImplementation.md §27). Phase 8."""
from flask import Blueprint, g, jsonify, request

from doctor_me.core.auth import require_auth
from doctor_me.core.errors import error_response
from doctor_me.services import account_service

account_bp = Blueprint("account", __name__)


@account_bp.route("/consent", methods=["GET"])
@require_auth
def get_consent():
    return jsonify(account_service.consent_status(g.uid))


@account_bp.route("/consent", methods=["POST"])
@require_auth
def accept_consent():
    """Body {"accept": true} records consent to the CURRENT consent version."""
    body = request.get_json(silent=True) or {}
    if body.get("accept") is not True:
        return error_response("Send {\"accept\": true} to give consent",
                              "invalid_consent_confirmation")
    return jsonify(account_service.set_consent(g.uid, True))


@account_bp.route("/consent", methods=["DELETE"])
@require_auth
def withdraw_consent():
    """Withdraw consent: AI analysis stops immediately (403 consent_required)."""
    return jsonify(account_service.set_consent(g.uid, False))


@account_bp.route("/export", methods=["GET"])
@require_auth
def export_data():
    response = jsonify(account_service.export(g.uid))
    response.headers["Content-Disposition"] = "attachment; filename=doctor-me-export.json"
    response.headers["Cache-Control"] = "no-store"
    return response


@account_bp.route("", methods=["DELETE"])
@require_auth
def delete_account():
    """Permanently deletes all data and the login. Body {"confirm": "DELETE"} and a
    sign-in within the last 10 minutes are required."""
    body = request.get_json(silent=True) or {}
    if body.get("confirm") != "DELETE":
        return error_response("Send {\"confirm\": \"DELETE\"} to confirm",
                              "invalid_delete_confirmation")
    if not account_service.recent_login(getattr(g, "auth_time", None)):
        return error_response("Recent sign-in required", "recent_login_required", 403)
    return jsonify(account_service.delete_account(g.uid))
