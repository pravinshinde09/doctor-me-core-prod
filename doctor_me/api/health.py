"""/api/health/* – data capture endpoints (FutureImplementation.md §31, Phase 3).

All endpoints require a Firebase ID token; the user is always g.uid.
"""
import logging
from datetime import date as Date
from datetime import timedelta

from flask import Blueprint, g, jsonify, request
from pydantic import ValidationError

from doctor_me.core import catalog, timeutil
from doctor_me.core.auth import require_auth
from doctor_me.core.errors import error_response
from doctor_me.repositories import health_entries_repository as entries
from doctor_me.repositories import profile_repository
from doctor_me.schemas.health import ActivityIn, DateQuery, HydrationIn, SymptomIn, SymptomPatch
from doctor_me.services import analysis_service, daily_summary_service, pattern_engine, red_flag_gate

logger = logging.getLogger(__name__)
health_bp = Blueprint("health", __name__)

ACTIVE_SYMPTOM_WINDOW_DAYS = 30


@health_bp.errorhandler(ValidationError)
def _invalid(e):
    details = [{"field": ".".join(str(p) for p in err["loc"]), "message": err["msg"]} for err in e.errors()]
    return error_response("Invalid request", "invalid_request", 400, details)


def _body(schema):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValidationError.from_exception_data("body", [{"type": "dict_type", "loc": ("body",), "input": data}])
    data.pop("userId", None)  # legacy; identity comes from the token (checked in require_auth)
    return schema.model_validate(data)


def _date_arg(tz_name):
    q = DateQuery.model_validate({"date": request.args.get("date")})
    return q.date or timeutil.today_local(tz_name).isoformat()


def _public(entry):
    """JSON-safe copy (datetimes as ISO strings)."""
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in entry.items()}


# ---------------- symptoms ----------------
@health_bp.route("/symptoms", methods=["POST"])
@require_auth
def add_symptom():
    s = _body(SymptomIn)
    tz_name = profile_repository.get_timezone(g.uid)
    now = timeutil.utcnow()
    started = timeutil.as_utc(s.startedAt) or now - timedelta(days=catalog.DURATION_BUCKETS.get(s.durationBucket, 0))
    if started > now:
        started = now

    symptom = {
        "symptomType": s.symptomType,
        "severity": s.severity,
        "severityScale": "0-10",
        "onset": s.onset,
        "durationBucket": s.durationBucket,
        "startedAt": started,
        "endedAt": None,
        "localDate": timeutil.local_date(started, tz_name),
        "timezone": tz_name,
        "notes": s.notes,
        "source": s.source,
    }
    gate = red_flag_gate.evaluate(symptom, profile_repository.get_profile(g.uid), now=now)
    symptom["redFlag"] = gate
    entry_id, stored = entries.add(entries.SYMPTOMS, g.uid, symptom)
    if gate["redFlag"]:
        logger.info("Red flag on symptom %s (%s)", entry_id, ",".join(gate["reasons"]))
    return jsonify({"id": entry_id, "symptom": _public(stored), "redFlag": gate}), 201


@health_bp.route("/symptoms/<entry_id>", methods=["PATCH"])
@require_auth
def update_symptom(entry_id):
    patch = _body(SymptomPatch)
    if entries.get(entries.SYMPTOMS, g.uid, entry_id) is None:
        return jsonify({"error": "Not found"}), 404
    changes = {}
    if patch.ended is not None:
        changes["endedAt"] = timeutil.utcnow() if patch.ended else None
    if patch.severity is not None:
        changes["severity"] = patch.severity
    if patch.notes is not None:
        changes["notes"] = patch.notes
    if changes:
        entries.update(entries.SYMPTOMS, g.uid, entry_id, changes)
    return jsonify({"id": entry_id, "symptom": _public(entries.get(entries.SYMPTOMS, g.uid, entry_id))})


@health_bp.route("/symptoms", methods=["GET"])
@require_auth
def list_symptoms():
    """Symptoms that started on `date` (default: today) plus all still-active ones."""
    tz_name = profile_repository.get_timezone(g.uid)
    day = _date_arg(tz_name)
    window_start = (timeutil.today_local(tz_name) - timedelta(days=ACTIVE_SYMPTOM_WINDOW_DAYS)).isoformat()
    recent = entries.list_for_dates(entries.SYMPTOMS, g.uid, min(window_start, day), max(day, timeutil.today_local(tz_name).isoformat()))
    return jsonify({
        "date": day,
        "entries": [_public(e) for e in recent if e.get("localDate") == day],
        "active": [_public(e) for e in recent if not e.get("endedAt")],
    })


# ---------------- hydration ----------------
@health_bp.route("/hydration", methods=["POST"])
@require_auth
def add_hydration():
    h = _body(HydrationIn)
    tz_name = profile_repository.get_timezone(g.uid)
    logged = timeutil.as_utc(h.loggedAt) or timeutil.utcnow()
    day = timeutil.local_date(logged, tz_name)
    entry_id, stored = entries.add(entries.HYDRATION, g.uid, {
        "amountMl": h.amountMl, "loggedAt": logged, "localDate": day, "timezone": tz_name,
    })
    total = sum(e.get("amountMl", 0) for e in entries.list_for_dates(entries.HYDRATION, g.uid, day, day))
    return jsonify({"id": entry_id, "entry": _public(stored), "totalMl": total}), 201


@health_bp.route("/hydration", methods=["GET"])
@require_auth
def list_hydration():
    day = _date_arg(profile_repository.get_timezone(g.uid))
    items = entries.list_for_dates(entries.HYDRATION, g.uid, day, day)
    return jsonify({"date": day, "totalMl": sum(e.get("amountMl", 0) for e in items),
                    "entries": [_public(e) for e in items]})


@health_bp.route("/hydration/<entry_id>", methods=["DELETE"])
@require_auth
def delete_hydration(entry_id):
    if not entries.delete(entries.HYDRATION, g.uid, entry_id):
        return jsonify({"error": "Not found"}), 404
    return jsonify({"deleted": entry_id})


# ---------------- activities ----------------
@health_bp.route("/activities", methods=["POST"])
@require_auth
def add_activity():
    a = _body(ActivityIn)
    tz_name = profile_repository.get_timezone(g.uid)
    logged = timeutil.as_utc(a.loggedAt) or timeutil.utcnow()
    entry_id, stored = entries.add(entries.ACTIVITIES, g.uid, {
        "activityType": a.activityType, "minutes": a.minutes, "loggedAt": logged,
        "localDate": timeutil.local_date(logged, tz_name), "timezone": tz_name,
    })
    return jsonify({"id": entry_id, "entry": _public(stored)}), 201


@health_bp.route("/activities", methods=["GET"])
@require_auth
def list_activities():
    day = _date_arg(profile_repository.get_timezone(g.uid))
    items = entries.list_for_dates(entries.ACTIVITIES, g.uid, day, day)
    return jsonify({"date": day, "totalMinutes": sum(e.get("minutes", 0) for e in items),
                    "entries": [_public(e) for e in items]})


@health_bp.route("/activities/<entry_id>", methods=["DELETE"])
@require_auth
def delete_activity(entry_id):
    if not entries.delete(entries.ACTIVITIES, g.uid, entry_id):
        return jsonify({"error": "Not found"}), 404
    return jsonify({"deleted": entry_id})


# ---------------- daily summaries (Phase 4) ----------------
@health_bp.route("/today", methods=["GET"])
@require_auth
def today_summary():
    """Summary for one local day (default today)."""
    tz_name = profile_repository.get_timezone(g.uid)
    day = Date.fromisoformat(_date_arg(tz_name))
    [summary] = daily_summary_service.get_range(g.uid, day, day, tz_name)
    return jsonify(summary)


@health_bp.route("/history", methods=["GET"])
@require_auth
def history():
    """Summaries for [from, to] plus range aggregate. Without `from`, the range is
    the `days` (default 7) days ending at `to` (default today). Maximum 90 days."""
    tz_name = profile_repository.get_timezone(g.uid)
    today = timeutil.today_local(tz_name)
    try:
        end = Date.fromisoformat(request.args.get("to") or today.isoformat())
        span = int(request.args.get("days") or 7)  # used when `from` is absent
        start = Date.fromisoformat(request.args.get("from") or (end - timedelta(days=span - 1)).isoformat())
    except ValueError:
        return jsonify({"error": "from/to must be YYYY-MM-DD and days a number"}), 400
    if start > end:
        return jsonify({"error": "from must not be after to"}), 400
    if (end - start).days + 1 > daily_summary_service.MAX_RANGE_DAYS:
        return jsonify({"error": f"range exceeds {daily_summary_service.MAX_RANGE_DAYS} days"}), 400
    if end > today:
        end = today
        if start > end:
            return jsonify({"from": start.isoformat(), "to": end.isoformat(), "days": [],
                            "aggregate": daily_summary_service.aggregate([])})
    days = daily_summary_service.get_range(g.uid, start, end, tz_name)
    return jsonify({"from": start.isoformat(), "to": end.isoformat(), "days": days,
                    "aggregate": daily_summary_service.aggregate(days)})


# ---------------- patterns (Phase 5) ----------------
PATTERN_FIELDS = ("trigger", "symptomType", "lagDays", "counts", "eligibleDays", "score", "lift",
                  "strength", "status", "confoundedWith", "firstObservedAt", "lastObservedAt",
                  "evidenceDates", "userFeedback")


@health_bp.route("/patterns", methods=["GET"])
@require_auth
def list_patterns():
    """Observed trigger-symptom associations (not causes). Query: symptom?,
    status? (active [default] | all), refresh? (true = recompute now)."""
    tz_name = profile_repository.get_timezone(g.uid)
    meta, patterns = pattern_engine.get_patterns(
        g.uid, tz_name, refresh=request.args.get("refresh") == "true", live_progress=True)
    status = request.args.get("status", "active")
    symptom = request.args.get("symptom")
    selected = [p for p in patterns
                if (status == "all" or p.get("status") == status)
                and (symptom is None or p.get("symptomType") == symptom)]
    order = {"strong": 0, "moderate": 1, "weak": 2}
    selected.sort(key=lambda p: (order.get(p.get("strength"), 3), -(p.get("score") or 0)))
    try:
        limit = max(1, min(100, int(request.args.get("limit", 50))))
    except ValueError:
        return jsonify({"error": "limit must be a number"}), 400
    selected = selected[:limit]
    return jsonify({
        "patterns": [{"id": p["id"], **{k: p.get(k) for k in PATTERN_FIELDS}} for p in selected],
        "meta": {
            "computedAt": _public({"t": meta.get("computedAt")})["t"],
            "algorithmVersion": meta.get("algorithmVersion"),
            "windowDays": meta.get("windowDays"),
            "checkInDays": meta.get("checkInDays", 0),
            "minEligibleDays": meta.get("minEligibleDays"),
            "insufficientData": meta.get("checkInDays", 0) < pattern_engine.MIN_ELIGIBLE_DAYS,
        },
    })


@health_bp.route("/patterns/<pattern_id>/dismiss", methods=["POST"])
@require_auth
def dismiss_pattern(pattern_id):
    """User: "not relevant to me". Excluded from AI context, never re-activated automatically."""
    if not pattern_engine.set_status(g.uid, pattern_id, "dismissed", "not_relevant"):
        return jsonify({"error": "Not found"}), 404
    return jsonify({"id": pattern_id, "status": "dismissed"})


@health_bp.route("/patterns/<pattern_id>/restore", methods=["POST"])
@require_auth
def restore_pattern(pattern_id):
    """Undo a dismissal; the status is recomputed from the data immediately."""
    if not pattern_engine.set_status(g.uid, pattern_id, "candidate", None):
        return jsonify({"error": "Not found"}), 404
    pattern_engine.recompute(g.uid, profile_repository.get_timezone(g.uid))
    return jsonify({"id": pattern_id, "restored": True})


# ---------------- AI analysis (Phase 7) ----------------
@health_bp.route("/analyze", methods=["POST"])
@require_auth
def analyze():
    """Body (all optional): {date: YYYY-MM-DD, symptomIds: [..], locale: en|hi}.
    Header Idempotency-Key (optional). Returns the prediction; `duplicate: true`
    when an identical analysis already exists (no AI call, no quota use)."""
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    try:
        day = Date.fromisoformat(body["date"]) if body.get("date") else None
    except (TypeError, ValueError):
        return jsonify({"error": "date must be YYYY-MM-DD"}), 400
    ids = body.get("symptomIds")
    if ids is not None and (not isinstance(ids, list) or len(ids) > 10 or not all(isinstance(i, str) for i in ids)):
        return jsonify({"error": "symptomIds must be a list of up to 10 ids"}), 400
    client_key = request.headers.get("Idempotency-Key")
    if client_key is not None and not (1 <= len(client_key) <= 100):
        return jsonify({"error": "Idempotency-Key must be 1-100 characters"}), 400
    try:
        status, result = analysis_service.run(g.uid, day=day, symptom_ids=ids, locale=body.get("locale"),
                                              client_key=client_key)
    except analysis_service.AnalysisError as e:
        return jsonify({"error": e.message, "code": e.code}), e.status
    return jsonify(result), status


@health_bp.route("/predictions", methods=["GET"])
@require_auth
def list_predictions():
    try:
        limit = max(1, min(50, int(request.args.get("limit", 20))))
    except ValueError:
        return jsonify({"error": "limit must be a number"}), 400
    cursor = request.args.get("cursor")
    if cursor is not None and timeutil.as_utc(cursor) is None:
        return jsonify({"error": "cursor must be an ISO timestamp"}), 400
    predictions, next_cursor = analysis_service.list_predictions(g.uid, limit, cursor=cursor)
    body = {"predictions": predictions}
    if next_cursor:
        body["nextCursor"] = next_cursor
    return jsonify(body)


@health_bp.route("/predictions/<prediction_id>", methods=["GET"])
@require_auth
def get_prediction(prediction_id):
    p = analysis_service.get_prediction(g.uid, prediction_id)
    if p is None:
        return jsonify({"error": "Not found"}), 404
    return jsonify(p)


@health_bp.route("/predictions/<prediction_id>/feedback", methods=["POST"])
@require_auth
def prediction_feedback(prediction_id):
    """Body {"feedback": "helpful" | "not_helpful" | null}. Used to evaluate prompt quality."""
    body = request.get_json(silent=True) or {}
    feedback = body.get("feedback")
    if feedback not in ("helpful", "not_helpful", None) or "feedback" not in body:
        return jsonify({"error": "feedback must be helpful, not_helpful or null"}), 400
    if not analysis_service.set_feedback(g.uid, prediction_id, feedback):
        return jsonify({"error": "Not found"}), 404
    return jsonify({"predictionId": prediction_id, "userFeedback": feedback})
