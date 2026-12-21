"""Daily note (/analyze): summarises one day's data and asks the AI for a short,
friendly note. Pure Python on purpose: the API must not load pandas/scikit-learn."""
import json
import math
from typing import Any, Dict, List

from doctor_me.integrations.llm_client import call_llm, classify_meal_with_llm

# Each meal is classified by its own AI call, so a request may list only a day's worth.
DAILY_NOTE_MAX_MEALS = 8
DAILY_NOTE_MAX_FOOD_CHARS = 100


def _is_missing(value: Any) -> bool:
    """None or NaN (json.loads accepts NaN; numpy floats are float subclasses)."""
    return value is None or (isinstance(value, float) and math.isnan(value))


def _safe_list(value: Any) -> List[Any]:
    if value is None:
        return []

    if isinstance(value, list):
        return value

    if isinstance(value, tuple):
        return list(value)

    if isinstance(value, dict):
        return [value]

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []

        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return parsed
            if isinstance(parsed, dict):
                return [parsed]
            return [parsed]
        except Exception:
            return [text]

    if _is_missing(value):
        return []

    return [value]


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default

    if _is_missing(value):
        return default

    try:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return default
            return float(text.replace(",", ""))
        return float(value)
    except Exception:
        return default


def _mean(values: List[Any], default: float = 0.0) -> float:
    numeric_values = [_to_float(value, default=None) for value in values]
    numeric_values = [value for value in numeric_values if value is not None]
    if not numeric_values:
        return default
    return float(sum(numeric_values) / len(numeric_values))


def _event_value(event: Any, *keys: str, default: Any = "") -> Any:
    if not isinstance(event, dict):
        return default

    for key in keys:
        value = event.get(key)
        if value not in (None, "", []):
            return value
    return default


def _format_event_summary(event: Any, fields: Dict[str, Any]) -> Dict[str, Any]:
    summary: Dict[str, Any] = {}
    for output_key, input_keys in fields.items():
        if isinstance(input_keys, tuple):
            summary[output_key] = _event_value(event, *input_keys, default="")
        else:
            summary[output_key] = _event_value(event, input_keys, default="")
    return summary


def _summarize_meals(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    meals = _safe_list(row.get("meals", []))[:DAILY_NOTE_MAX_MEALS]
    meal_summaries: List[Dict[str, Any]] = []

    for meal in meals:
        if not isinstance(meal, dict):
            meal = {"food_name": meal}

        food_name = str(_event_value(meal, "food_name", "name", "item", default="")).strip()[:DAILY_NOTE_MAX_FOOD_CHARS]
        meal_summaries.append(
            {
                "meal_type": _event_value(meal, "meal_type", "type", default=""),
                "meal_time": _event_value(meal, "meal_time", "time", default=""),
                "food_name": food_name,
                "quantity": _event_value(meal, "quantity", default=""),
                "calories": _event_value(meal, "calories", default=""),
                "protein": _event_value(meal, "protein", default=""),
                "carbs": _event_value(meal, "carbs", default=""),
                "fat": _event_value(meal, "fat", default=""),
                "fiber": _event_value(meal, "fiber", default=""),
                "sugar": _event_value(meal, "sugar", default=""),
                "food_category": _event_value(meal, "food_category", default=""),
                "llm_category": classify_meal_with_llm(food_name),
            }
        )

    return meal_summaries


def _summarize_hydration(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    hydration_events = _safe_list(row.get("hydration", []))
    summaries: List[Dict[str, Any]] = []

    for event in hydration_events:
        summaries.append(
            _format_event_summary(
                event,
                {
                    "time": ("time", "hydration_time", "timestamp"),
                    "amount": ("amount", "quantity", "ml", "liters"),
                    "unit": ("unit",),
                },
            )
        )

    return summaries


def _summarize_mood_energy(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    mood_energy_events = _safe_list(row.get("mood_energy", []))
    summaries: List[Dict[str, Any]] = []

    for event in mood_energy_events:
        summaries.append(
            _format_event_summary(
                event,
                {
                    "time": ("time", "timestamp"),
                    "mood": ("mood",),
                    "energy": ("energy",),
                    "notes": ("notes",),
                },
            )
        )

    return summaries


def _summarize_physical_activity(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    activities = _safe_list(row.get("physical_activity", []))
    summaries: List[Dict[str, Any]] = []

    for event in activities:
        summaries.append(
            _format_event_summary(
                event,
                {
                    "time": ("time", "timestamp"),
                    "activity": ("activity", "activity_type", "name"),
                    "duration_minutes": ("duration_minutes", "duration", "minutes"),
                    "intensity": ("intensity",),
                },
            )
        )

    return summaries


def _summarize_symptoms(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    symptoms = _safe_list(row.get("symptoms", []))
    summaries: List[Dict[str, Any]] = []

    for event in symptoms:
        summaries.append(
            _format_event_summary(
                event,
                {
                    "time": ("time", "timestamp"),
                    "symptom": ("symptom", "name"),
                    "severity": ("severity",),
                    "notes": ("notes",),
                },
            )
        )

    return summaries


def _avg_mood_from_events(mood_energy_events: List[Dict[str, Any]]) -> float:
    return _mean([event.get("mood") for event in mood_energy_events if isinstance(event, dict)])


def _avg_energy_from_events(mood_energy_events: List[Dict[str, Any]]) -> float:
    return _mean([event.get("energy") for event in mood_energy_events if isinstance(event, dict)])


def _total_activity_minutes(activity_events: List[Dict[str, Any]]) -> float:
    total_minutes = 0.0
    for event in activity_events:
        if not isinstance(event, dict):
            continue
        total_minutes += _to_float(event.get("duration_minutes"), 0.0)
    return total_minutes


def _get_sleep_duration(row: Dict[str, Any]) -> float:
    sleep_section = row.get("sleep", {})
    if isinstance(sleep_section, dict):
        return _to_float(
            row.get("sleepDurationHours", sleep_section.get("sleepDurationHours", sleep_section.get("duration_hours", 0.0))),
            0.0,
        )
    return _to_float(row.get("sleepDurationHours", 0.0), 0.0)


def _get_screen_time(row: Dict[str, Any]) -> float:
    lifestyle_section = row.get("lifestyle", {})
    if isinstance(lifestyle_section, dict):
        return _to_float(
            row.get("totalScreenTimeHours", lifestyle_section.get("totalScreenTimeHours", lifestyle_section.get("screen_time", 0.0))),
            0.0,
        )
    return _to_float(row.get("totalScreenTimeHours", 0.0), 0.0)


def build_structured_summaries(row: Dict[str, Any]) -> Dict[str, Any]:
    meal_summaries = _summarize_meals(row)
    hydration_summaries = _summarize_hydration(row)
    mood_energy_summaries = _summarize_mood_energy(row)
    activity_summaries = _summarize_physical_activity(row)
    symptom_summaries = _summarize_symptoms(row)

    return {
        "meal_summaries": meal_summaries,
        "hydration_summaries": hydration_summaries,
        "mood_energy_summaries": mood_energy_summaries,
        "physical_activity_summaries": activity_summaries,
        "symptom_summaries": symptom_summaries,
        "avg_mood": _avg_mood_from_events(mood_energy_summaries),
        "avg_energy": _avg_energy_from_events(mood_energy_summaries),
        "activity_minutes": _total_activity_minutes(activity_summaries),
        "sleep_duration": _get_sleep_duration(row),
        "screen_time": _get_screen_time(row),
    }


def _stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def generate_daily_note(row: dict) -> str:
    structured = build_structured_summaries(row or {})
    fallback_note = "Your data looks incomplete today. Try logging meals, water, and activity for better insights."
    invalid_llm_outputs = {"", "LLM error ❌", "LLM failed ❌"}

    sleep_data = {
        "sleep_duration_hours": structured["sleep_duration"],
        "sleep_quality": row.get("sleepQuality", row.get("sleep_quality", "")),
        "sleep_interruptions": row.get("sleepInterruptions", row.get("sleep_interruptions", "")),
        "feeling_after_waking": row.get("feelingAfterWaking", row.get("feeling_after_waking", "")),
    }

    mood_data = {
        "avg_mood": structured["avg_mood"],
        "avg_energy": structured["avg_energy"],
        "entries": structured["mood_energy_summaries"],
    }

    activity_data = {
        "activity_minutes": structured["activity_minutes"],
        "entries": structured["physical_activity_summaries"],
    }

    meal_summaries = structured["meal_summaries"]
    hydration_summaries = structured["hydration_summaries"]

    prompt = f"""
You are a friendly health guide.

Rules:
- Use simple daily words.
- Do not use medical terms.
- Start with 2-3 short sentences summarizing the day.
- Then provide exactly 2 Do's and exactly 2 Don'ts as short bullet points.
- Be practical, supportive, and easy to follow.

Use these summaries:
- Sleep: {_stringify(sleep_data)}
- Mood/Energy: {_stringify(mood_data)}
- Activity: {_stringify(activity_data)}
- Meals: {_stringify(meal_summaries)}
- Hydration: {_stringify(hydration_summaries)}

Return only the note.
"""

    response = call_llm(prompt, operation="daily_note")

    if response is None:
        return fallback_note

    safe_response = str(response).strip()
    if safe_response in invalid_llm_outputs:
        return fallback_note

    if len(safe_response) > 500:
        safe_response = safe_response[:500].rstrip()

    return safe_response or fallback_note
