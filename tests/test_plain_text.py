import json

import pytest

from doctor_me.services import ai_response_validator as validator
from doctor_me.services import plain_text, safety_validator
from evals.cases import CASES


@pytest.mark.parametrize("locale,raw,expected", [
    ("en", "On 2026-10-06 you slept 5 hours.", "On 6 October you slept 5 hours."),
    ("hi", "कल 2026-10-07 को भी बुखार था", "कल 7 अक्टूबर को भी बुखार था"),
    ("hi", "२०२६-१०-०७ को बुखार था", "7 अक्टूबर को बुखार था"),
    ("en", "Today's factors are low_hydration and short_sleep.", "Today's factors are low water intake and short sleep."),
    ("en", "Noted. low_hydration was recorded.", "Noted. Low water intake was recorded."),
    ("en", "The pattern low_hydration__headache fits today.", "The pattern “low water intake – headache” fits today."),
    ("en", "The pattern `low_hydration__headache` fits today.", "The pattern “low water intake – headache” fits today."),
    ("hi", "पैटर्न oily_food__acidity मिला", "पैटर्न “तैलीय / तला भोजन – एसिडिटी” मिला"),
    ("en", "You recorded body_pain.", "You recorded body pain."),
    ("en", "no_water_logged", "No water logged today."),
    ("hi", "no_water_logged", "आज पानी दर्ज नहीं हुआ।"),
    ("en", "Missing: no_water_logged, no_meals_logged.", "Missing: no water logged today, no meals logged today."),
    ("en", "Choose high_fiber food.", "Choose high fiber food."),
])
def test_codes_and_dates_become_words(locale, raw, expected):
    assert plain_text.clean(raw, locale) == expected
    assert plain_text.clean(expected, locale) == expected       # already plain: unchanged


@pytest.mark.parametrize("text", [
    "Stress and constipation were recorded.", "Drink 500 ml - 750 ml of water.", "You slept 7.5 hours.",
    'You wrote "tired" today.', "On 2026-13-45 something.",
])
def test_ordinary_text_is_unchanged(text):
    assert plain_text.clean(text, "en") == text


def test_whole_answer_is_cleaned_but_code_fields_stay():
    context = next(c for c in CASES if c["id"] == "compares_with_previous_days_and_analysis")["context"]
    raw = "low_hydration on 2026-10-05"
    resp, issues = validator.validate(json.dumps({
        "summary": raw, "observations": [{"fact": raw, "source": "today_data"}],
        "possibleContributors": [{"factor": "low_hydration", "basis": ["user_pattern"],
                                  "patternIds": ["low_hydration__headache"], "explanation": raw}],
        "recommendations": [{"category": "screen_time", "text": raw}], "dataGaps": ["no_meals_logged"],
        "riskLevel": "low", "needsMedicalAttention": False}), context)
    words = "Low water intake on 5 October"
    assert issues == []
    assert resp["summary"] == resp["observations"][0]["fact"] == resp["recommendations"][0]["text"] == words
    [c] = resp["possibleContributors"]
    assert (c["factor"], c["patternIds"], c["explanation"]) == ("low_hydration", ["low_hydration__headache"], words)
    assert resp["recommendations"][0]["category"] == "screen_time" and resp["dataGaps"] == ["No meals logged today."]
    assert safety_validator.check(resp, context)[1] == []
