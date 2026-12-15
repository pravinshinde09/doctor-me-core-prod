"""Personalised health analysis (FutureImplementation.md §16–§22, §35). Phase 7.

run() returns (http_status, body). Flow:
  consent → resolve symptoms → red-flag shortcut (no AI) → context + hash →
  idempotency (return stored result) → concurrency guard → daily quota →
  up to 2 AI attempts, each validated + safety-checked → else deterministic
  fallback → store prediction + audit log.
Predictions are never overwritten once final. Logs never contain the prompt,
the health context or the API key.
"""
import hashlib
import logging
import re
import time
import uuid
from datetime import timedelta

from google.cloud import firestore

from doctor_me import config
from doctor_me.core import timeutil
from doctor_me.core.concurrency import run_parallel
from doctor_me.core.observability import current_request_id
from doctor_me.integrations.firebase import get_db
from doctor_me.repositories import health_entries_repository as entries
from doctor_me.repositories import profile_repository
from doctor_me.services import (
    ai_provider,
    ai_response_validator,
    daily_summary_service,
    fallback_insight,
    pattern_engine,
    safety_validator,
)
from doctor_me.services import health_context_builder as ctxb

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2
PENDING_TIMEOUT = timedelta(minutes=2)
FINAL_STATUSES = ("completed", "fallback", "red_flag")
WORKFLOW_VERSION = "direct-v1"


class AnalysisError(Exception):
    def __init__(self, status, code, message):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


def _predictions(db, uid):
    return db.collection("ai_predictions").document(uid).collection("predictions")


def _has_consent(profile):
    consent = profile.get("aiConsent") or {}
    return consent.get("version") == config.CONSENT_VERSION and consent.get("acceptedAt") is not None


def _resolve_symptoms(uid, symptom_ids, today_summary, db):
    """[{symptomId, type, severity, onset, redFlag}] from ids, else today's active symptoms."""
    if symptom_ids:
        found = []
        for sid in symptom_ids:
            s = entries.get(entries.SYMPTOMS, uid, sid, db=db)
            if s is None:
                raise AnalysisError(404, "symptom_not_found", f"Symptom {sid} not found")
            found.append({"symptomId": sid, "type": s.get("symptomType"), "severity": s.get("severity"),
                          "onset": s.get("onset"), "redFlag": bool((s.get("redFlag") or {}).get("redFlag"))})
        return found
    return [{"symptomId": s.get("symptomId"), "type": s["type"], "severity": s.get("severity"),
             "redFlag": bool(s.get("redFlag"))} for s in today_summary["symptoms"]]


def _key(uid, client_key, day, symptoms, context_hash, prompt_version):
    if client_key:
        raw = f"{uid}|client|{client_key}"
    else:
        ids = ",".join(sorted(str(s.get("symptomId") or s["type"]) for s in symptoms))
        raw = f"{uid}|{day}|{ids}|{context_hash}|{prompt_version}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _safe_provider_error(error):
    value = str(error)
    if value == "timeout" or re.fullmatch(r"http_(\d{3}|error)", value):
        return value
    return "provider_error"


def _request_id():
    return current_request_id()


def _log_analysis_attempt(attempt, outcome, provider_name, requested_model, model, started,
                          usage=None, error_code=None):
    usage = usage or {}
    logger.info("ai_analysis_attempt_completed", extra={
        "request_id": _request_id(),
        "ai_operation": "health_analysis",
        "ai_provider": provider_name,
        "ai_requested_model": requested_model,
        "ai_model": model,
        "ai_fallback_used": bool(model and requested_model and model != requested_model),
        "ai_attempt": attempt,
        "ai_attempt_outcome": outcome,
        "ai_error_code": error_code,
        "ai_latency_ms": int((time.monotonic() - started) * 1000),
        "ai_input_tokens": _valid_token_count(usage.get("prompt_tokens")),
        "ai_output_tokens": _valid_token_count(usage.get("completion_tokens")),
    })


def _valid_token_count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _reserve_analysis(db, uid, ref, usage_ref, base, today):
    """Atomically reserve quota and the pending prediction in Firestore."""
    def decide(prediction_snap, usage_snap):
        if prediction_snap.exists:
            existing = prediction_snap.to_dict() or {}
            if existing.get("status") in ("completed", "red_flag"):
                return existing
            created = timeutil.as_utc(existing.get("createdAt"))
            if existing.get("status") == "pending" and created:
                if timeutil.utcnow() - created < PENDING_TIMEOUT:
                    raise AnalysisError(409, "analysis_in_progress",
                                        "This analysis is already running")

        used = ((usage_snap.to_dict() or {}).get("analyses", 0)
                if usage_snap.exists else 0)
        if used >= config.ANALYSIS_DAILY_LIMIT:
            raise AnalysisError(429, "daily_limit_reached",
                                "Daily analysis limit reached")
        return None

    if hasattr(db, "transaction"):
        # @transactional begins the transaction, retries on contention, and
        # rolls back when decide() raises AnalysisError.
        @firestore.transactional
        def reserve(transaction):
            prediction_snapshot = ref.get(transaction=transaction)
            usage_snapshot = usage_ref.get(transaction=transaction)
            existing = decide(prediction_snapshot, usage_snapshot)
            if existing is not None:
                return existing
            usage = usage_snapshot.to_dict() or {}
            transaction.set(usage_ref, {"analyses": int(usage.get("analyses", 0)) + 1,
                                        "updatedAt": base["createdAt"]})
            transaction.set(ref, {**base, "status": "pending"})
            return None

        return reserve(db.transaction())

    # Compatibility path for the in-memory test Firestore.
    existing = decide(ref.get(), usage_ref.get())
    if existing is not None:
        return existing
    usage = usage_ref.get().to_dict() or {}
    usage_ref.set({"analyses": int(usage.get("analyses", 0)) + 1,
                   "updatedAt": base["createdAt"]})
    ref.set({**base, "status": "pending"})
    return None


def _public(prediction):
    out = {k: v for k, v in prediction.items() if k not in ("idempotencyKey",)}
    for k in ("createdAt", "completedAt"):
        if hasattr(out.get(k), "isoformat"):
            out[k] = out[k].isoformat()
    return out


def run(uid, day=None, symptom_ids=None, locale=None, client_key=None, db=None, provider=None):
    db = db or get_db()
    provider = provider or ai_provider.get_provider()
    profile = profile_repository.get_profile(uid, db=db)
    if not _has_consent(profile):
        raise AnalysisError(403, "consent_required", "AI analysis requires the user's consent")

    tz_name = profile.get("timezone") or profile_repository.get_timezone(uid, db=db)
    today = timeutil.today_local(tz_name)
    day = day or today
    if day > today:
        raise AnalysisError(400, "future_date", "Cannot analyse a future date")
    locale = locale if locale in ("en", "hi") else (profile.get("preferredLocale") if profile.get("preferredLocale") in ("en", "hi") else "en")

    days, (_, patterns), predictions = run_parallel(
        lambda: daily_summary_service.get_range(
            uid, day - timedelta(days=ctxb.HISTORY_WINDOW_DAYS), day, tz_name, db=db),
        lambda: pattern_engine.get_patterns(uid, tz_name, db=db),
        lambda: ctxb.load_previous_predictions(uid, day, db=db),
    )
    symptoms = _resolve_symptoms(uid, symptom_ids, days[-1], db)
    context = ctxb.build(days, patterns, profile, symptoms, locale, predictions)
    chash = ctxb.context_hash(context)
    key = _key(uid, client_key, day.isoformat(), symptoms, chash, config.PROMPT_VERSION)
    pid = key[:32]
    ref = _predictions(db, uid).document(pid)
    now = timeutil.utcnow()

    base = {
        "predictionId": pid, "idempotencyKey": key, "analysisDate": day.isoformat(),
        "symptomIds": [s.get("symptomId") for s in symptoms if s.get("symptomId")],
        "locale": locale, "promptVersion": config.PROMPT_VERSION, "contextVersion": ctxb.CONTEXT_VERSION,
        "contextHash": chash, "workflowVersion": WORKFLOW_VERSION, "createdAt": now, "userFeedback": None,
        "patternStrengths": {p["patternId"]: p.get("strength") for p in context["relevantPatterns"]},
    }

    # Red flag: seek-care, no AI and no quota use
    if any(s.get("redFlag") for s in symptoms):
        result = fallback_insight.build(context, red_flag={"redFlag": True})
        return 200, _finish(db, uid, ref, base, result, "red_flag", provider_name=None, model=None,
                            requested_model=None,
                            attempts=0, issues=[], usage={}, started=time.monotonic())

    # Quota and pending state are reserved atomically to prevent duplicate work.
    usage_ref = db.collection("usage").document(uid).collection("days").document(today.isoformat())
    existing = _reserve_analysis(db, uid, ref, usage_ref, base, today)
    if existing is not None:
        return 200, {**_public(existing), "duplicate": True}

    started = time.monotonic()
    analysis_id = f"ana_{uuid.uuid4().hex[:16]}"
    issues, usage, result = [], {}, None
    response_model = getattr(provider, "model", None)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        attempt_started = time.monotonic()
        try:
            out = provider.analyze(context, locale=locale, analysis_id=analysis_id, timeout_s=config.ANALYSIS_TIMEOUT)
        except ai_provider.ProviderError as e:
            error_code = _safe_provider_error(e)
            issues.append(f"attempt{attempt}:provider_error:{error_code}")
            _log_analysis_attempt(attempt, "provider_error", provider.name, getattr(provider, "model", None),
                                  response_model, attempt_started, error_code=error_code)
            continue
        response_model = out.model or response_model
        attempt_usage = out.usage or {}
        for token_key in ("prompt_tokens", "completion_tokens"):
            token_count = _valid_token_count(attempt_usage.get(token_key))
            if token_count is not None:
                usage[token_key] = usage.get(token_key, 0) + token_count
        validated, problems = ai_response_validator.validate(out.text, context)
        issues += [f"attempt{attempt}:{p}" for p in problems]
        if validated is None:
            _log_analysis_attempt(attempt, "response_rejected", provider.name, getattr(provider, "model", None),
                                  response_model, attempt_started, attempt_usage)
            continue
        safe, violations = safety_validator.check(validated, context)
        if safe is None:
            issues += [f"attempt{attempt}:unsafe:{v}" for v in violations]
            _log_analysis_attempt(attempt, "safety_rejected", provider.name, getattr(provider, "model", None),
                                  response_model, attempt_started, attempt_usage)
            continue
        result = safe
        _log_analysis_attempt(attempt, "accepted", provider.name, getattr(provider, "model", None),
                              response_model, attempt_started, attempt_usage)
        break

    status = "completed" if result is not None else "fallback"
    if result is None:
        result = fallback_insight.build(context)
    return 200, _finish(db, uid, ref, base, result, status, provider_name=provider.name,
                        model=response_model, requested_model=getattr(provider, "model", None),
                        attempts=attempt, issues=issues,
                        usage=usage, started=started, analysis_id=analysis_id)


def _finish(db, uid, ref, base, result, status, provider_name, model, requested_model, attempts, issues,
            usage, started, analysis_id=None):
    now = timeutil.utcnow()
    prediction = {
        **base, **result, "status": status, "provider": provider_name, "model": model, "completedAt": now,
        "historicalPatternsUsed": sorted({pid for c in result["possibleContributors"] for pid in c["patternIds"]}),
    }
    # One batched commit (one round trip) for the prediction and its log.
    batch = db.batch()
    batch.set(ref, prediction)
    log_id = analysis_id or f"ana_{uuid.uuid4().hex[:16]}"
    batch.set(db.collection("ai_analysis_logs").document(uid).collection("logs").document(log_id), {
        "predictionId": base["predictionId"], "status": status, "provider": provider_name, "model": model,
        "workflowVersion": WORKFLOW_VERSION, "promptVersion": base["promptVersion"],
        "contextVersion": base["contextVersion"], "attempts": attempts,
        "issues": issues[:20],                                   # codes only, no content
        "inputTokens": usage.get("prompt_tokens"), "outputTokens": usage.get("completion_tokens"),
        "latencyMs": int((time.monotonic() - started) * 1000), "createdAt": now,
    })
    batch.commit()
    logger.info("ai_analysis_completed", extra={
        "request_id": _request_id(),
        "ai_operation": "health_analysis",
        "ai_provider": provider_name,
        "ai_requested_model": requested_model,
        "ai_model": model,
        "ai_fallback_used": bool(model and requested_model and model != requested_model),
        "ai_status": status,
        "ai_attempts": attempts,
        "ai_latency_ms": int((time.monotonic() - started) * 1000),
        "ai_input_tokens": usage.get("prompt_tokens"),
        "ai_output_tokens": usage.get("completion_tokens"),
    })
    if status != "completed":
        logger.warning("AI analysis finished with status %s after %s attempt(s)", status, attempts)
    return {**_public(prediction), "duplicate": False}


def list_predictions(uid, limit=20, cursor=None, db=None):
    """Return a bounded newest-first page and an opaque ISO timestamp cursor."""
    db = db or get_db()
    query = _predictions(db, uid).order_by("createdAt", direction="DESCENDING")
    if cursor:
        cursor_at = timeutil.as_utc(cursor)
        if cursor_at is not None:
            query = query.start_after({"createdAt": cursor_at})
    docs = [d.to_dict() or {} for d in query.limit(limit + 1).stream()]
    docs = [d for d in docs if d.get("status") in FINAL_STATUSES]
    page = docs[:limit]
    next_cursor = None
    if len(docs) > limit:
        last = page[-1].get("createdAt")
        if hasattr(last, "isoformat"):
            next_cursor = last.isoformat()
    return [_public(d) for d in page], next_cursor


def get_prediction(uid, pid, db=None):
    db = db or get_db()
    snap = _predictions(db, uid).document(pid).get()
    return _public(snap.to_dict()) if snap.exists else None


def set_feedback(uid, pid, feedback, db=None):
    """Store 👍/👎 on a final prediction. Returns False if not found / not final."""
    db = db or get_db()
    ref = _predictions(db, uid).document(pid)
    snap = ref.get()
    if not snap.exists or (snap.to_dict() or {}).get("status") not in FINAL_STATUSES:
        return False
    ref.update({"userFeedback": feedback, "feedbackAt": timeutil.utcnow()})
    return True
