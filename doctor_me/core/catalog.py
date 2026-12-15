"""Stable identifiers (never translated) and legacy-value mappings.

See FutureImplementation.md §3, §4, §8. Translations live only in the app.
"""
import re

DEFAULT_TIMEZONE = "Asia/Kolkata"  # approved default for users without profile.timezone

# ---------------- meals ----------------
MEAL_TYPES = ("breakfast", "lunch", "dinner", "snacks")

# Legacy collection names / labels the app used to send (EN + HI from assets/lang).
LEGACY_MEAL_NAMES = {
    "breakfast": "breakfast", "Breakfast": "breakfast", "नाश्ता": "breakfast",
    "lunch": "lunch", "Lunch": "lunch", "दोपहर का भोजन": "lunch",
    "dinner": "dinner", "Dinner": "dinner", "रात का भोजन": "dinner",
    "snacks": "snacks", "Snacks": "snacks", "स्नैक्स": "snacks",
}


def normalize_meal_type(value):
    """Return a canonical meal type, or None if unknown."""
    if value is None:
        return None
    return LEGACY_MEAL_NAMES.get(str(value).strip())


# ---------------- periods ----------------
PERIODS = ("today", "yesterday", "last_7_days", "last_30_days")

LEGACY_PERIODS = {
    "today": "today", "Today": "today", "आज": "today",
    "yesterday": "yesterday", "Yesterday": "yesterday", "कल": "yesterday",
    "last_7_days": "last_7_days", "Last 7 Days": "last_7_days", "पिछले 7 दिन": "last_7_days", "week": "last_7_days",
    "last_30_days": "last_30_days", "Last 30 Days": "last_30_days", "पिछले 30 दिन": "last_30_days", "month": "last_30_days",
    "year": "last_365_days",
}


def normalize_period(value, default="last_30_days"):
    if value is None:
        return default
    return LEGACY_PERIODS.get(str(value).strip(), default)


# ---------------- daily report enums ----------------
REPORT_ENUMS = {
    "sleepQuality": (("poor", "fair", "good", "excellent"), "sleep_quality_", "good"),
    "sleepInterruptions": (("none", "occasional", "frequent", "severe"), "interruptions_", "none"),
    "feelingAfterWaking": (("refreshed", "okay", "tired", "very_tired"), "feeling_", "refreshed"),
    "bowelMovementStatus": (("normal", "constipated", "loose"), "bowel_", "normal"),
    "dinnerType": (("heavy", "balanced", "light", "fasting"), "dinner_", "balanced"),
    "postDinnerActivity": (("rest", "walk", "exercise", "work"), "activity_", "rest"),
}


def normalize_report_enum(field, value):
    """Accept canonical ('good') or legacy UI-prefixed ('sleep_quality_good')."""
    allowed, prefix, default = REPORT_ENUMS[field]
    if isinstance(value, str):
        v = value[len(prefix):] if value.startswith(prefix) else value
        if v in allowed:
            return v
    return default


# ---------------- symptoms ----------------
# Approved mapping of chatbot severity words to the 0-10 scale.
SEVERITY_WORDS = {"mild": 3, "moderate": 5, "severe": 8}

SYMPTOM_TYPES = (
    "headache", "acidity", "stomach_pain", "bloating", "nausea", "fatigue",
    "constipation", "loose_motion", "fever", "body_pain", "sleep_problem",
    "low_mood", "anxiety", "stress", "dizziness",
    # red-flag types (see services/red_flag_gate.py)
    "chest_pain", "breathing_difficulty", "fainting", "blood_in_stool_or_vomit", "confusion",
    "other",
)

# Chatbot option keys -> symptom types.
CHATBOT_SYMPTOMS = {
    "fever": "fever", "headache": "headache", "headache_body_pain": "headache",
    "stomach_pain": "stomach_pain", "stomach_issues": "stomach_pain",
    "fatigue": "fatigue", "weakness_fatigue": "fatigue", "sleep_problems": "sleep_problem",
    "stress": "stress", "anxiety": "anxiety", "low_mood": "low_mood", "other_option": "other",
}

DURATION_BUCKETS = {"today": 0, "days_2_3": 2, "more_than_week": 8}  # days ago (estimate)
ONSETS = ("sudden", "gradual")
SYMPTOM_SOURCES = ("manual", "chatbot", "daily_report")

# ---------------- hydration / activity ----------------
ACTIVITY_TYPES = ("walk", "exercise", "yoga", "sport", "other")
# Explicit "no exercise today" (0 minutes). Missing activity is NOT the same.
NO_ACTIVITY = "none"

# ---------------- food tags ----------------
FOOD_TAGS = (
    "oily", "fried", "spicy", "sugary", "caffeine", "dairy",
    "processed", "high_fiber", "high_protein", "heavy", "packaged",
)
# Deterministic backup for the caffeine tag (whole words, so "steak" is not "tea").
CAFFEINE_KEYWORDS = ("tea", "chai", "coffee", "cola", "energy drink", "espresso", "latte", "cappuccino")
_CAFFEINE_RE = re.compile(r"\b(" + "|".join(re.escape(k) for k in CAFFEINE_KEYWORDS) + r")\b", re.IGNORECASE)


def normalize_tags(tags, food=None):
    """Keep only catalog tags (deduplicated, catalog order); add caffeine by keyword."""
    if isinstance(tags, str):
        tags = [tags]
    wanted = {str(t).strip().lower() for t in (tags or []) if isinstance(t, str)}
    if food and _CAFFEINE_RE.search(str(food)):
        wanted.add("caffeine")
    return [t for t in FOOD_TAGS if t in wanted]

# ---------------- profile ----------------
BMI_CATEGORIES = ("underweight", "normal", "overweight", "obese")
LEGACY_BMI_LABELS = {
    "Underweight": "underweight", "Normal": "normal", "Overweight": "overweight", "Obese": "obese",
    "कम वजन": "underweight", "सामान्य": "normal", "अधिक वजन": "overweight", "मोटापा": "obese",
}
