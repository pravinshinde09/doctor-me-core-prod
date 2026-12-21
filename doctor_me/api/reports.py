"""/analyze (daily note) and /summary (daily-report averages)."""
import logging

from flask import Blueprint, g, jsonify, request

from doctor_me import config
from doctor_me.core.auth import require_auth
from doctor_me.core.rate_limiter import enforce as enforce_rate_limit
from doctor_me.integrations.llm_client import LLMError
from doctor_me.repositories import profile_repository
from doctor_me.services import chat_context
from doctor_me.services.daily_note_service import generate_daily_note
from doctor_me.services.summary_service import calculate_summary, get_filtered_reports

logger = logging.getLogger(__name__)
reports_bp = Blueprint("reports", __name__)

DAILY_NOTE_MAX_BODY_BYTES = 20_000


# Daily note: the day's data in, a short friendly note out.
# Sends health data to the AI, so it needs the user's AI consent like /api/health/analyze.
# Reply: {"status": "success", "note": str, "input": <request body>}
@reports_bp.route("/analyze", methods=["POST"])
@require_auth
def analyze():
    if request.content_length and request.content_length > DAILY_NOTE_MAX_BODY_BYTES:
        return jsonify({"error": "Request too large"}), 413
    # A chunked body states no size, so the check above does not see it.
    if len(request.get_data()) > DAILY_NOTE_MAX_BODY_BYTES:
        return jsonify({"error": "Request too large"}), 413
    data = request.get_json(silent=True)
    if not data or not isinstance(data, dict):
        return jsonify({"error": "No input data provided"}), 400
    if not chat_context.has_ai_consent(profile_repository.get_profile(g.uid)):
        return jsonify({"error": "AI features require the user's consent", "code": "consent_required"}), 403
    # Each request makes up to DAILY_NOTE_MAX_MEALS + 1 AI calls.
    enforce_rate_limit(g.uid, "note", config.AI_RATE_LIMIT_NOTE, config.AI_RATE_LIMIT_WINDOW_SECONDS)
    try:
        note = generate_daily_note(data)
        return jsonify({"status": "success", "note": note, "input": data})
    except LLMError:
        logger.warning("daily note AI unavailable", extra={"request_id": g.request_id})
        return jsonify({"error": "AI service unavailable"}), 503
    except Exception:
        logger.exception("daily note failed")
        return jsonify({"error": "Internal server error"}), 500


@reports_bp.route("/summary", methods=["GET"])
@require_auth
def summary():
    period = request.args.get("period", "month")
    reports = get_filtered_reports(g.uid, period)
    return jsonify(calculate_summary(reports))
