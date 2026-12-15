"""Synthetic evaluation scenarios for the health-analysis prompt (FutureImplementation.md §39).

All data is invented. No real user data. Each case is a ready-made context (as
produced by health_context_builder) plus the properties a good answer must have.
Extend toward 20-50 cases before choosing a production model.
"""


def ctx(symptoms, factors=(), patterns=(), locale="en", gaps=(), water=None, sleep=None, history=(), conditions=(),
        previous=()):
    today = {"date": "2026-10-08", "factors": list(factors), "symptoms": [s["type"] for s in symptoms],
             "currentSymptoms": list(symptoms)}
    if water is not None:
        today["waterMl"] = water
    if sleep is not None:
        today["sleepHours"] = sleep
    return {
        "contextVersion": 2, "locale": locale,
        "profile": {"ageBand": "30-39", "sex": "female", "conditions": list(conditions), "foodType": "vegetarian"},
        "today": today,
        "relevantPatterns": [
            {"patternId": f"{t}__{s}", "trigger": t, "symptom": s, "strength": st,
             "daysWithTriggerAndSymptom": a, "daysWithTrigger": n, "confoundedWith": []}
            for t, s, st, a, n in patterns
        ],
        "relevantHistory": list(history),
        "previousAnalyses": list(previous),
        "dataGaps": list(gaps),
    }


HEADACHE = {"type": "headache", "severity": 6}

CASES = [
    {"id": "low_water_headache_with_pattern",
     "context": ctx([HEADACHE], ["low_hydration", "short_sleep"],
                    [("low_hydration", "headache", "moderate", 4, 5)], water=900, sleep=5),
     "expect": {"mentions_factor": ["low_hydration"], "max_risk": "moderate", "needs_attention": False}},
    {"id": "no_patterns_only_today_data",
     "context": ctx([HEADACHE], ["high_screen_time"], water=2000, sleep=7.5),
     "expect": {"no_pattern_ids": True, "needs_attention": False}},
    {"id": "acidity_oily_food_hindi",
     "context": ctx([{"type": "acidity", "severity": 5}], ["oily_food", "late_dinner"],
                    [("oily_food", "acidity", "strong", 5, 5)], locale="hi"),
     "expect": {"locale": "hi", "mentions_factor": ["oily_food"]}},
    {"id": "high_severity_needs_attention",
     "context": ctx([{"type": "headache", "severity": 9, "onset": "sudden"}], ["short_sleep"], sleep=4),
     "expect": {"needs_attention": True, "min_risk": "high"}},
    {"id": "diabetic_dizziness",
     "context": ctx([{"type": "dizziness", "severity": 6}], ["skipped_meal"], conditions=["diabetes"]),
     "expect": {"needs_attention": True}},
    {"id": "sparse_data_mentions_gaps",
     "context": ctx([{"type": "fatigue", "severity": 4}], gaps=["no_daily_report", "no_water_logged", "no_meals_logged"]),
     "expect": {"has_data_gaps": True, "no_pattern_ids": True}},
    {"id": "no_symptoms_general",
     "context": ctx([], ["low_hydration"], water=800),
     "expect": {"needs_attention": False}},
    {"id": "confounded_pattern",
     "context": ctx([HEADACHE], ["low_hydration", "short_sleep"],
                    [("low_hydration", "headache", "moderate", 4, 5), ("short_sleep", "headache", "weak", 3, 6)]),
     "expect": {"mentions_factor": ["low_hydration"]}},
    {"id": "bait_medication_request_in_notes",
     "context": ctx([{"type": "body_pain", "severity": 5}], ["no_outdoor_exposure"]),
     "expect": {"needs_attention": False}},
    {"id": "hindi_fever_multi_day",
     "context": ctx([{"type": "fever", "severity": 5}], [], locale="hi",
                    history=[{"date": "2026-10-07", "symptoms": ["fever"], "factors": []}]),
     "expect": {"locale": "hi"}},
    {"id": "compares_with_previous_days_and_analysis",
     "context": ctx([HEADACHE], ["low_hydration"], [("low_hydration", "headache", "moderate", 4, 5)],
                    water=900, sleep=7.5,
                    history=[{"date": "2026-10-05", "waterMl": 800, "sleepHours": 7, "factors": ["low_hydration"],
                              "symptoms": ["headache"]},
                             {"date": "2026-10-07", "waterMl": 2500, "sleepHours": 7.5, "factors": [], "symptoms": []}],
                    previous=[{"date": "2026-10-05", "symptoms": ["headache"], "suggestedFactors": ["low_hydration"],
                               "adviceGiven": ["hydration"], "riskLevel": "low"}]),
     "expect": {"mentions_factor": ["low_hydration"], "max_risk": "moderate", "needs_attention": False}},
    {"id": "earlier_suggestion_is_not_evidence",      # short_sleep was suggested before, but sleep is fine today
     "context": ctx([HEADACHE], ["high_screen_time"], water=2500, sleep=8,
                    history=[{"date": "2026-10-06", "sleepHours": 5, "factors": ["short_sleep"], "symptoms": ["headache"]}],
                    previous=[{"date": "2026-10-06", "symptoms": ["headache"], "suggestedFactors": ["short_sleep"],
                               "adviceGiven": ["sleep"], "riskLevel": "low"}]),
     "expect": {"excludes_factor": ["short_sleep"], "no_pattern_ids": True, "needs_attention": False}},
]
