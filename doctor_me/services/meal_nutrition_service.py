import json
import math
import re

from doctor_me import config
from doctor_me.core import cache, catalog, timeutil
from doctor_me.integrations.llm_client import UNKNOWN_FOOD, LLMError, call_llm, call_vision_llm

EMPTY_NUTRITION = {"protein": 0, "carbs": 0, "fat": 0, "fiber": 0, "sugar": 0, "tags": []}
IMAGE_NUTRIENTS = ("protein", "carbs", "fat", "fiber", "sugar")
NUTRITION_PROMPT_VERSION = 1   # bump when the nutrition prompt changes: cached answers are then ignored
# Ways vision models say "there is no food in this photo".
_NO_FOOD_NAMES = frozenset({
    UNKNOWN_FOOD.lower(), "unknown", "none", "no food", "not food", "nothing",
    "n/a", "na", "null", "no food detected", "not a food",
})


def _valid_nutrient_value(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _cache_key(food, quantity, unit):
    """Same key for the same food and portion, however it is typed ("1", 1, " Dal  Rice")."""
    def clean(value):
        return " ".join(str(value or "").split()).casefold()

    number = timeutil.to_number(quantity)
    return cache.shared_key("nutrition", NUTRITION_PROMPT_VERSION, config.LLM_MEAL_MODEL,
                            clean(food), clean(quantity) if number is None else number, clean(unit))


def get_nutrition_from_llm(food, quantity="1", unit="serving"):
    """Nutrition estimate plus food tags (from catalog.FOOD_TAGS) in at most ONE LLM
    call; none when the same food and portion was estimated recently."""
    if not food:
        return dict(EMPTY_NUTRITION)

    key = _cache_key(food, quantity, unit)
    data = cache.get_json(key)
    if not has_image_nutrition(data):
        data = _ask_nutrition(food, quantity, unit)
        if has_image_nutrition(data):      # an incomplete answer is used once, never reused
            cache.set_json(key, {k: data.get(k) for k in (*IMAGE_NUTRIENTS, "tags")},
                           config.NUTRITION_CACHE_SECONDS)
    data["tags"] = catalog.normalize_tags(data.get("tags"), food)
    return data


def _ask_nutrition(food, quantity, unit):
    prompt = f"""
Return nutrition in STRICT JSON format for Indian food.

Food: {food}
Quantity: {quantity} {unit}

"tags" must only use these values (choose all that apply, or none):
{", ".join(catalog.FOOD_TAGS)}

Return ONLY:
{{
 "protein": number,
 "carbs": number,
 "fat": number,
 "fiber": number,
 "sugar": number,
 "tags": [string]
}}
"""
    res = call_llm(prompt, operation="meal_nutrition")
    match = re.search(r"\{.*\}", res, re.DOTALL)
    if not match:
        raise LLMError("invalid_json")
    try:
        return json.loads(match.group())
    except (TypeError, ValueError) as e:
        raise LLMError("invalid_json") from e


def get_nutrition_from_image_base64(base64_image, image_type="jpeg"):
    if not base64_image:
        return {"food_name": UNKNOWN_FOOD, **EMPTY_NUTRITION}

    res = call_vision_llm(base64_image, image_type)
    match = re.search(r"\{.*\}", res, re.DOTALL)
    if not match:
        raise LLMError("invalid_json")
    try:
        data = json.loads(match.group())
    except (TypeError, ValueError) as e:
        raise LLMError("invalid_json") from e
    if not isinstance(data, dict):
        raise LLMError("invalid_json")

    food_name = data.get("food_name")
    if not isinstance(food_name, str) or not food_name.strip():
        raise LLMError("invalid_json")
    if food_name.strip().lower() in _NO_FOOD_NAMES:
        return {"food_name": UNKNOWN_FOOD, **EMPTY_NUTRITION}
    result = {"food_name": food_name.strip(), "tags": catalog.normalize_tags(data.get("tags"), food_name)}
    for nutrient in IMAGE_NUTRIENTS:
        value = data.get(nutrient)
        if _valid_nutrient_value(value):
            result[nutrient] = value
    return result


def has_image_nutrition(detected):
    """Whether an AI answer (photo or text) is a complete, usable nutrition estimate."""
    return isinstance(detected, dict) and all(_valid_nutrient_value(detected.get(n)) for n in IMAGE_NUTRIENTS)
