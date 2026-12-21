import logging
import math
from datetime import timedelta

from flask import Blueprint, g, jsonify, request

from doctor_me import config
from doctor_me.core import catalog, timeutil
from doctor_me.core.auth import require_auth
from doctor_me.core.rate_limiter import enforce as enforce_rate_limit
from doctor_me.integrations.llm_client import UNKNOWN_FOOD, LLMError
from doctor_me.repositories import meal_repository, profile_repository
from doctor_me.services.meal_nutrition_service import (
    get_nutrition_from_image_base64,
    get_nutrition_from_llm,
    has_image_nutrition,
)
from doctor_me.services.meal_service import save_meal

logger = logging.getLogger(__name__)

meal_bp = Blueprint("meal", __name__)

# ~2 MB image after base64 encoding (the app should compress before upload).
MAX_IMAGE_BASE64_CHARS = 2_800_000
IMAGE_TYPES = ("jpeg", "png")
# Typed meals. The food name, unit and quantity go into the AI prompt and the shared cache key.
MAX_FOOD_CHARS = 100
MAX_UNIT_CHARS = 20
MAX_QUANTITY_CHARS = 20
MAX_QUANTITY = 100_000
MAX_DETECTION_ID_CHARS = 100
DETECTION_TTL = timedelta(hours=24)


def _image_error(image_base64, image_type):
    if not image_base64:
        return jsonify({"error": "No image provided"}), 400
    if len(image_base64) > MAX_IMAGE_BASE64_CHARS:
        return jsonify({"error": "Image too large (max 2 MB)"}), 413
    if image_type not in IMAGE_TYPES:
        return jsonify({"error": "imageType must be jpeg or png"}), 400
    return None


def _meal_input_error(food, quantity, unit, detection_id):
    """Message for the first invalid field, or None."""
    if not isinstance(food, str) or len(food) > MAX_FOOD_CHARS:
        return f"food must be text of at most {MAX_FOOD_CHARS} characters"
    if not isinstance(unit, str) or len(unit) > MAX_UNIT_CHARS:
        return f"unit must be text of at most {MAX_UNIT_CHARS} characters"
    if isinstance(quantity, bool) or not isinstance(quantity, (str, int, float)) \
            or (isinstance(quantity, str) and len(quantity) > MAX_QUANTITY_CHARS):
        return "quantity must be a number or short text"
    number = timeutil.to_number(quantity)
    if number is not None and not (math.isfinite(number) and 0 <= number <= MAX_QUANTITY):
        return f"quantity must be between 0 and {MAX_QUANTITY}"
    if detection_id is not None and not (isinstance(detection_id, str)
                                         and 0 < len(detection_id) <= MAX_DETECTION_ID_CHARS
                                         and "/" not in detection_id):
        return "detectionId is invalid"
    return None


def _detections(uid):
    return meal_repository.get_db().collection("food_detections").document(uid).collection("items")


# ---------------- DETECT FOOD ----------------
@meal_bp.route("/detect-food", methods=["POST"])
@require_auth
def detect_food():
    """Detect food and nutrition in one vision call when valid; cache for 24 h.
    Incomplete nutrition estimates fall back to a separate nutrition call."""
    try:
        enforce_rate_limit(g.uid, "image", config.AI_RATE_LIMIT_IMAGE,
                           config.AI_RATE_LIMIT_WINDOW_SECONDS)
        data = request.get_json(silent=True) or {}
        image_base64 = data.get("imageBase64")
        image_type = data.get("imageType", "jpeg")
        error = _image_error(image_base64, image_type)
        if error:
            return error

        detected = get_nutrition_from_image_base64(image_base64, image_type)
        if detected.get("food_name") == UNKNOWN_FOOD:
            return jsonify({"error": "Food detection failed"}), 422

        food_name = detected["food_name"]
        nutrition = detected if has_image_nutrition(detected) else get_nutrition_from_llm(food_name)
        nutrients = {n: nutrition.get(n, 0) for n in meal_repository.NUTRIENTS}
        tags = catalog.normalize_tags(nutrition.get("tags"), food_name)

        now = timeutil.utcnow()
        ref = _detections(g.uid).document()
        ref.set({"foodName": food_name, "quantity": 1, "unit": "serving", "nutrition": nutrients,
                 "tags": tags, "createdAt": now, "expiresAt": now + DETECTION_TTL})

        return jsonify({"detectionId": ref.id, "food_name": food_name, **nutrients, "tags": tags})

    except LLMError:
        logger.warning("detect-food AI unavailable", extra={"request_id": g.request_id})
        return jsonify({"error": "AI service unavailable"}), 503
    except Exception:
        logger.exception("detect-food failed")
        return jsonify({"error": "Internal server error"}), 500


def _load_detection(uid, detection_id):
    snap = _detections(uid).document(detection_id).get()
    if not snap.exists:
        return None
    d = snap.to_dict() or {}
    expires = timeutil.as_utc(d.get("expiresAt"))
    return d if expires and expires > timeutil.utcnow() else None


def _is_default_portion(quantity, unit):
    q = timeutil.to_number(quantity)
    return (q is None or q == 1) and (unit in (None, "", "serving"))


# ---------------- ADD MEAL ----------------
@meal_bp.route("/add-meal", methods=["POST"])
@require_auth
def add_meal():
    """Save a meal. AI calls: 0 when a detection is reused unchanged, 1 (nutrition)
    when food/portion changed or for typed food, 2 only for legacy image uploads."""
    try:
        enforce_rate_limit(g.uid, "meal", config.AI_RATE_LIMIT_MEAL,
                           config.AI_RATE_LIMIT_WINDOW_SECONDS)
        data = request.get_json(silent=True) or {}
        user_id = g.uid
        # New clients send mealType ("breakfast"); older ones send the translated label.
        meal_type = catalog.normalize_meal_type(data.get("mealType") or data.get("meal"))
        if meal_type is None:
            return jsonify({"error": "mealType must be one of: " + ", ".join(catalog.MEAL_TYPES)}), 400

        if data.get("skipped") is True:
            entry_id = save_meal(user_id, meal_type, None, 0, None, {}, tags=[], skipped=True)
            return jsonify({"success": True, "id": entry_id, "skipped": True})

        food = data.get("food") or ""
        quantity = data.get("quantity", "1")
        unit = data.get("unit") or "serving"
        detection_id = data.get("detectionId") or None
        input_error = _meal_input_error(food, quantity, unit, detection_id)
        if input_error:
            return jsonify({"error": input_error}), 400
        food = food.strip()
        image_base64 = data.get("imageBase64")
        detected_by_ai = False

        if detection_id:
            detection = _load_detection(user_id, detection_id)
            if detection is None and not food:
                return jsonify({"error": "Detection expired; please detect again"}), 422
            detected_by_ai = detection is not None
            if detection and (not food or food.lower() == detection["foodName"].lower()) \
                    and _is_default_portion(quantity, unit):
                food_name, nutrition = detection["foodName"], {**detection["nutrition"], "tags": detection["tags"]}
            else:
                food_name = food or detection["foodName"]
                nutrition = get_nutrition_from_llm(food_name, quantity, unit)
        elif image_base64:
            # Legacy clients: image uploaded with the save request.
            image_type = data.get("imageType", "jpeg")
            error = _image_error(image_base64, image_type)
            if error:
                return error
            detected = get_nutrition_from_image_base64(image_base64, image_type)
            if detected.get("food_name") == UNKNOWN_FOOD:
                return jsonify({"error": "Food detection failed"}), 422
            food_name, detected_by_ai = detected["food_name"], True
            nutrition = get_nutrition_from_llm(food_name, quantity, unit)
        else:
            if not food:
                return jsonify({"error": "Food name required"}), 400
            food_name = food
            nutrition = get_nutrition_from_llm(food_name, quantity, unit)

        user_tags = data.get("tags")
        if isinstance(user_tags, list):
            tags, tags_source = catalog.normalize_tags(user_tags), "user"
        else:
            tags, tags_source = catalog.normalize_tags(nutrition.get("tags"), food_name), "ai"

        entry_id = save_meal(user_id, meal_type, food_name, quantity, unit, nutrition,
                             tags=tags, tags_source=tags_source, detected_by_ai=detected_by_ai,
                             detection_id=detection_id if detected_by_ai else None)
        return jsonify({"success": True, "id": entry_id, "food_name": food_name, "tags": tags})

    except LLMError:
        logger.warning("add-meal AI unavailable", extra={"request_id": g.request_id})
        return jsonify({"error": "AI service unavailable"}), 503
    except Exception:
        logger.exception("add-meal failed")
        return jsonify({"error": "Internal server error"}), 500


# ---------------- MEAL SUMMARY (WITH BUCKETS) ----------------
@meal_bp.route("/meal-summary", methods=["GET"])
@require_auth
def meal_summary():
    """Nutrient totals bucketed by the user's local hour (today/yesterday)
    or local day (last 7/30 days, oldest first, today last). With no meals in
    the period every list is empty, so the app shows "No data available"."""
    try:
        user_id = g.uid
        period = catalog.normalize_period(request.args.get("period"), default="today")
        if period not in catalog.PERIODS:
            period = "last_30_days"

        tz_name = profile_repository.get_timezone(user_id)
        start, end = timeutil.period_range(period, tz_name)
        hourly = period in ("today", "yesterday")
        days = timeutil.date_span(start, end)
        bucket_count = 24 if hourly else len(days)
        hist = {n: [0.0] * bucket_count for n in meal_repository.NUTRIENTS}

        zone = timeutil.tz(tz_name)
        has_data = False
        for entry in meal_repository.list_entries(user_id, start.isoformat(), end.isoformat(), tz_name):
            if hourly:
                index = timeutil.as_utc(entry["eatenAt"]).astimezone(zone).hour
            else:
                index = days.index(entry["localDate"])
            for n in meal_repository.NUTRIENTS:
                hist[n][index] += float(entry["nutrition"].get(n, 0) or 0)
            has_data = True

        if not has_data:
            hist = {n: [] for n in meal_repository.NUTRIENTS}
        return jsonify(hist)

    except Exception:
        logger.exception("meal-summary failed")
        return jsonify({"error": "Internal server error"}), 500
