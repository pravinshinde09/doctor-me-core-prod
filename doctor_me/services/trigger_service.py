"""Deterministic daily triggers (FutureImplementation.md §11).

Each trigger is True, False or UNKNOWN. Missing source data is UNKNOWN, never
False ("missing data is not negative data", §7). Thresholds are configurable
engineering defaults, NOT clinical thresholds; they need review (§43 Q5).
"""
from statistics import median

UNKNOWN = "unknown"

THRESHOLDS = {
    "short_sleep_hours": 6,
    "high_screen_time_hours": 6,
    "late_dinner_gap_minutes": 120,
    "high_caffeine_entries": 3,
    "low_hydration_ml": 1500,          # used when there is no personal baseline
    "low_hydration_baseline_ratio": 0.7,
    "baseline_min_days": 7,
}

# Trigger -> days after the exposure on which a symptom still counts (pattern engine).
LAG_DAYS = {
    "short_sleep": (0,), "poor_sleep_quality": (0,), "frequent_sleep_interruptions": (0,),
    "low_hydration": (0,), "high_screen_time": (0,), "screen_before_sleep": (1,),
    "late_dinner": (0, 1), "heavy_dinner": (0, 1), "oily_food": (0, 1), "spicy_food": (0, 1),
    "high_caffeine": (0,), "skipped_meal": (0,), "no_outdoor_exposure": (0,),
    "no_exercise": (0,), "constipation": (0,),
}
TRIGGERS = tuple(LAG_DAYS)


def hydration_baseline(previous_daily_totals):
    """Median of earlier days that had water logged; None if too few days."""
    values = [v for v in previous_daily_totals if v and v > 0]
    if len(values) < THRESHOLDS["baseline_min_days"]:
        return None
    return median(values)


def _cmp(value, test):
    return UNKNOWN if value is None else bool(test(value))


def compute(summary, hydration_baseline_ml=None):
    """Triggers for one daily summary (see daily_summary_service.build_day)."""
    t = THRESHOLDS
    has_report = summary["completeness"]["dailyReport"]
    sleep, life = summary["sleep"], summary["lifestyle"]
    nutrition = summary["nutrition"]
    tags_known = nutrition["taggedMealCount"] > 0
    tags = nutrition["tagCounts"]

    def from_report(fn):
        return fn() if has_report else UNKNOWN

    def from_tags(fn):
        return fn() if tags_known else UNKNOWN

    water = summary["hydration"]["totalMl"] if summary["completeness"]["hydration"] else None
    if water is None:
        low_hydration = UNKNOWN
    elif hydration_baseline_ml:
        low_hydration = water < t["low_hydration_baseline_ratio"] * hydration_baseline_ml
    else:
        low_hydration = water < t["low_hydration_ml"]

    if nutrition["skippedMeals"]:
        skipped = True
    else:
        skipped = False if summary["completeness"]["meals"] else UNKNOWN

    return {
        "short_sleep": from_report(lambda: _cmp(sleep["durationHours"], lambda v: v < t["short_sleep_hours"])),
        "poor_sleep_quality": from_report(lambda: sleep["quality"] == "poor"),
        "frequent_sleep_interruptions": from_report(lambda: sleep["interruptions"] in ("frequent", "severe")),
        "low_hydration": low_hydration,
        "high_screen_time": from_report(lambda: _cmp(life["screenTimeHours"], lambda v: v >= t["high_screen_time_hours"])),
        "screen_before_sleep": from_report(lambda: bool(life["screenBeforeSleep"])),
        "late_dinner": from_report(lambda: _cmp(life["dinnerToSleepGapMinutes"], lambda v: v < t["late_dinner_gap_minutes"])),
        "heavy_dinner": from_report(lambda: life["dinnerType"] == "heavy"),
        "oily_food": from_tags(lambda: tags.get("oily", 0) + tags.get("fried", 0) > 0),
        "spicy_food": from_tags(lambda: tags.get("spicy", 0) > 0),
        "high_caffeine": from_tags(lambda: tags.get("caffeine", 0) >= t["high_caffeine_entries"]),
        "skipped_meal": skipped,
        "no_outdoor_exposure": from_report(lambda: not summary["activity"]["outdoorExposure"]),
        # True only on the explicit "no exercise today" check-in; any logged
        # activity makes it False; nothing logged stays UNKNOWN (never inferred).
        "no_exercise": (False if summary["activity"]["exerciseMinutes"]
                        else True if summary["activity"].get("noExerciseConfirmed") else UNKNOWN),
        "constipation": from_report(lambda: summary["bowelMovementStatus"] == "constipated"),
    }
