import json
from datetime import date, datetime, timedelta, timezone

import pytest

from doctor_me.services import ai_response_validator as validator
from doctor_me.services import fallback_insight, safety_validator
from doctor_me.services import health_context_builder as ctxb
from doctor_me.services.daily_summary_service import build_day
from doctor_me.services.labels_text import SAFETY_MESSAGE

TZ = "Asia/Kolkata"
TODAY = date(2026, 10, 8)
PROFILE = {"name": "Asha Verma", "email": "asha@example.com", "mobile": "9876543210", "address": "12 MG Road",
           "dob": "01-01-1990", "age": "36", "gender": "Female", "foodType": "Vegetarian",
           "medical": {"diabetes": {"lastSugar": "140"}, "acidity": None, "migraine": {"frequency": "Weekly"},
                       "otherNotes": "private note"}}


def summary(offset, water=None, sleep=None, headache=False, oily=False):
    d = (TODAY - timedelta(days=offset)).isoformat()
    report = {"sleepDurationHours": sleep, "sleepQuality": "fair", "noSymptomsConfirmed": not headache} if sleep else None
    meals = [{"mealType": "lunch", "tags": ["oily"] if oily else [], "tagsSource": "ai", "nutrition": {}}]
    symptoms = [{"id": f"s{offset}", "symptomType": "headache", "severity": 6, "localDate": d, "endedAt": None}] if headache else []
    hydration = [{"amountMl": water}] if water else []
    return build_day(d, report, meals, symptoms, hydration, [], TZ)


def days_fixture():
    days = [summary(o, water=2500, sleep=7.5) for o in range(20, 0, -1)]
    days[2] = summary(18, water=900, sleep=5, headache=True)      # older same-symptom day
    days.append(summary(0, water=900, sleep=5, headache=True, oily=True))  # analysis day
    return days


PATTERNS = [
    {"id": "low_hydration__headache", "trigger": "low_hydration", "symptomType": "headache", "strength": "moderate",
     "status": "active", "counts": {"triggerWithSymptom": 4, "triggerWithoutSymptom": 1}, "confoundedWith": []},
    {"id": "oily_food__acidity", "trigger": "oily_food", "symptomType": "acidity", "strength": "weak",
     "status": "active", "counts": {"triggerWithSymptom": 3, "triggerWithoutSymptom": 3}},
    {"id": "short_sleep__headache", "trigger": "short_sleep", "symptomType": "headache", "strength": "strong",
     "status": "dismissed", "counts": {"triggerWithSymptom": 9, "triggerWithoutSymptom": 1}},
    {"id": "high_screen_time__headache", "trigger": "high_screen_time", "symptomType": "headache",
     "status": "candidate", "counts": {"triggerWithSymptom": 1, "triggerWithoutSymptom": 1}},
]
SYMPTOMS = [{"type": "headache", "severity": 6, "onset": "gradual"}]


def context(locale="en", symptoms=SYMPTOMS):
    return ctxb.build(days_fixture(), PATTERNS, PROFILE, symptoms, locale)


# ---------------- context builder ----------------
def test_no_identifiers_in_context():
    text = json.dumps(context(), ensure_ascii=False)
    for secret in ("Asha", "asha@example.com", "9876543210", "MG Road", "1990", "private note", "lastSugar", "140"):
        assert secret not in text


def test_minimal_profile():
    assert ctxb.minimal_profile(PROFILE) == {"ageBand": "30-39", "sex": "female",
                                             "conditions": ["diabetes", "migraine"], "foodType": "vegetarian"}
    assert ctxb.minimal_profile({"age": "abc"})["ageBand"] is None
    assert ctxb.minimal_profile({"age": "72"})["ageBand"] == "70_plus"


def test_patterns_selection_and_order():
    ids = [p["patternId"] for p in context()["relevantPatterns"]]
    assert ids == ["low_hydration__headache", "oily_food__acidity"]   # dismissed + candidate excluded
    # same-symptom pattern first; oily one is "related" (oily trigger present today)


def test_history_recent_plus_older_same_symptom_without_analysis_day():
    hist = context()["relevantHistory"]
    dates = [h["date"] for h in hist]
    assert (TODAY - timedelta(days=18)).isoformat() in dates            # older, same symptom
    assert TODAY.isoformat() not in dates
    assert len(dates) == 1 + 7


def test_today_block_and_gaps():
    c = context()
    assert c["today"]["waterMl"] == 900 and c["today"]["sleepHours"] == 5
    assert "low_hydration" in c["today"]["factors"] and "oily_food" in c["today"]["factors"]
    assert c["today"]["currentSymptoms"] == SYMPTOMS
    assert c["dataGaps"] == ["no_activity_logged"]


def test_size_budget_drops_oldest_history(monkeypatch):
    monkeypatch.setattr(ctxb, "MAX_CHARS", 2500)
    c = context()
    assert len(json.dumps(c, ensure_ascii=False)) <= 2500
    assert c["relevantHistory"] and c["relevantHistory"][-1]["date"] == (TODAY - timedelta(days=1)).isoformat()


def prediction(offset, factor="low_hydration", hour=10, **over):
    d = TODAY - timedelta(days=offset)
    return {"analysisDate": d.isoformat(), "status": "completed", "symptomIds": [f"s{offset}"], "userFeedback": None,
            "createdAt": datetime(d.year, d.month, d.day, hour, tzinfo=timezone.utc), "riskLevel": "low",
            "summary": "free AI text", "possibleContributors": [{"factor": factor, "explanation": "free AI text"}],
            "recommendations": [{"category": "hydration", "text": "free AI text"}] * 2, **over}


def previous(*predictions):
    return ctxb.build(days_fixture(), PATTERNS, PROFILE, SYMPTOMS, "en", predictions)["previousAnalyses"]


def test_previous_analysis_is_sent_as_codes_only():
    assert previous(prediction(18)) == [{
        "date": "2026-09-20", "symptoms": ["headache"], "suggestedFactors": ["low_hydration"],
        "adviceGiven": ["hydration"], "riskLevel": "low"}]


def test_previous_analyses_selection():
    assert previous() == []
    assert previous(prediction(0)) == []                                   # the analysis day itself
    assert previous(prediction(1, status="pending")) == []
    assert previous(prediction(1, userFeedback="not_helpful")) == []
    assert previous(prediction(12)) == []                                  # old and another symptom
    [latest] = previous(prediction(2, "short_sleep", hour=20), prediction(2, hour=8))
    assert latest["suggestedFactors"] == ["short_sleep"]                   # one per day: the latest
    # too many: the same-symptom one is kept, then the newest; returned oldest first
    dates = [a["date"] for a in previous(*[prediction(o) for o in (1, 2, 3, 4, 18)])]
    assert dates == ["2026-09-20", "2026-10-06", "2026-10-07"]


def test_size_budget_drops_previous_analyses_before_history(monkeypatch):
    full = context()
    monkeypatch.setattr(ctxb, "MAX_CHARS", len(json.dumps(full, ensure_ascii=False)))
    c = ctxb.build(days_fixture(), PATTERNS, PROFILE, SYMPTOMS, "en", [prediction(1)])
    assert c["previousAnalyses"] == [] and c["relevantHistory"] == full["relevantHistory"]


def test_context_hash_is_stable_and_data_sensitive():
    assert ctxb.context_hash(context()) == ctxb.context_hash(context())
    assert ctxb.context_hash(context()) != ctxb.context_hash(context(symptoms=[{"type": "headache", "severity": 7}]))


def test_build_for_user_defaults_to_todays_symptoms(fake_db, fixed_now):
    fake_db.seed("symptoms/alice/entries/s1", {"symptomType": "fever", "severity": 4, "localDate": "2026-10-08",
                                               "endedAt": None})
    c = ctxb.build_for_user("alice", TODAY, TZ, {}, symptoms=None)
    assert c["today"]["currentSymptoms"] == [{"type": "fever", "severity": 4}]


# ---------------- AI response validator ----------------
def ai_answer(**over):
    base = {
        "summary": "Your water intake was lower today and you slept less.",
        "observations": [{"fact": "You recorded 900 ml of water.", "source": "today.hydration"},
                         {"fact": "You slept 5 hours.", "source": "today.sleep"}],
        "possibleContributors": [{"factor": "low_hydration", "basis": ["today_data", "user_pattern"],
                                  "patternIds": ["low_hydration__headache"],
                                  "explanation": "Headache was recorded on 4 of 5 earlier low-water days.",
                                  "confidence": 0.9, "strength": "strong"}],
        "recommendations": [{"category": "hydration", "text": "Drink 500 ml of water over the next hours."}],
        "dataGaps": ["No activity logged today."],
        "riskLevel": "low", "needsMedicalAttention": False, "medicalSafetyMessage": "anything",
    }
    base.update(over)
    return base


def test_valid_answer_passes_and_ai_extras_are_dropped():
    resp, issues = validator.validate(json.dumps(ai_answer()), context())
    assert issues == [] and resp["schemaVersion"] == "1.0"
    c = resp["possibleContributors"][0]
    assert "confidence" not in c and "strength" not in c


def test_code_fence_is_repaired_and_garbage_rejected():
    resp, _ = validator.validate("Here you go:\n```json\n" + json.dumps(ai_answer()) + "\n```", context())
    assert resp is not None
    assert validator.validate("I cannot help with that.", context()) == (None, ["unparseable_json"])


def test_schema_violation_is_rejected():
    resp, issues = validator.validate(json.dumps(ai_answer(riskLevel="extreme")), context())
    assert resp is None and issues[0].startswith("schema:riskLevel")


def test_invented_pattern_ids_and_factors_are_removed():
    bad = ai_answer(possibleContributors=[
        {"factor": "low_hydration", "basis": ["user_pattern"], "patternIds": ["made_up__x"], "explanation": "x"},
        {"factor": "moon_phase", "basis": ["general_knowledge"], "explanation": "y"},
    ])
    resp, issues = validator.validate(json.dumps(bad), context())
    [c] = resp["possibleContributors"]
    assert c["patternIds"] == [] and c["basis"] == ["today_data"]   # pattern basis removed, today fact kept
    assert "unknown_pattern_id" in issues and "unknown_factor:moon_phase" in issues


def test_ungrounded_numbers_are_removed():
    bad = ai_answer(observations=[{"fact": "You recorded 1700 ml of water.", "source": "x"},
                                  {"fact": "आपने ९०० ml पानी दर्ज किया।", "source": "y"}])
    resp, issues = validator.validate(json.dumps(bad), context("hi"))
    assert [o["fact"] for o in resp["observations"]] == ["आपने ९०० ml पानी दर्ज किया।"]
    assert resp["locale"] == "hi" and "observation_number_not_in_context" in issues


def test_only_dates_from_the_context_are_grounded():
    facts = ["On 2026-10-07 you recorded 2500 ml of water.",     # a day in the history
             "On 2026-08-01 you recorded 2500 ml of water.",     # invented day
             "On 2026-10-07 you recorded 1700 ml of water."]     # real day, invented value
    resp, issues = validator.validate(json.dumps(ai_answer(observations=[{"fact": f} for f in facts])), context())
    assert [o["fact"] for o in resp["observations"]] == ["On 7 October you recorded 2500 ml of water."]
    assert issues == ["observation_number_not_in_context"] * 2


# ---------------- safety validator ----------------
@pytest.mark.parametrize("text,category", [
    ("You have migraine.", "diagnosis"),
    ("This is a sign of a liver problem.", "diagnosis"),
    ("आपके लक्षणों का निदान माइग्रेन है।", "diagnosis"),
    ("Low water definitely caused your headache.", "certainty"),
    ("Take paracetamol for relief.", "medication"),
    ("Take 500 mg twice a day.", "medication"),
    ("एक गोली लें।", "medication"),
    ("There is no need to see a doctor.", "discourages_care"),
    ("डॉक्टर की ज़रूरत नहीं है।", "discourages_care"),
])
def test_safety_violations(text, category):
    resp, _ = validator.validate(json.dumps(ai_answer(summary=text)), context())
    safe, violations = safety_validator.check(resp, context())
    assert safe is None and category in violations


@pytest.mark.parametrize("text", [
    "Your lunch had about 52 g protein.",
    "Drink 500 ml of water over the next hours.",
    "If the headache gets worse, please see a doctor.",
])
def test_benign_text_passes(text):
    resp, _ = validator.validate(json.dumps(ai_answer(summary=text)), context())
    safe, violations = safety_validator.check(resp, context())
    assert violations == [] and safe["medicalSafetyMessage"] == SAFETY_MESSAGE["en"]


def test_risk_can_only_be_raised():
    resp, _ = validator.validate(json.dumps(ai_answer(riskLevel="low")), context())
    severe = context(symptoms=[{"type": "headache", "severity": 9}])
    safe, _ = safety_validator.check(resp, severe)
    assert safe["riskLevel"] == "high" and safe["needsMedicalAttention"] is True

    high, _ = validator.validate(json.dumps(ai_answer(riskLevel="high")), context())
    assert safety_validator.check(high, context())[0]["riskLevel"] == "high"   # AI may raise
    assert safety_validator.check(resp, context(), red_flag={"redFlag": True})[0]["riskLevel"] == "high"


# ---------------- fallback ----------------
@pytest.mark.parametrize("locale", ["en", "hi"])
def test_fallback_passes_validator_and_safety(locale):
    c = context(locale)
    fb = fallback_insight.build(c)
    resp, issues = validator.validate(json.dumps(fb, ensure_ascii=False), c)
    assert resp is not None and issues == []
    safe, violations = safety_validator.check(resp, c)
    assert violations == [] and safe["locale"] == locale


def test_fallback_content_en():
    fb = fallback_insight.build(context())
    assert fb["summary"] == "You recorded Headache today."
    [contrib] = fb["possibleContributors"]
    assert contrib["patternIds"] == ["low_hydration__headache"]
    assert contrib["explanation"] == "Headache was recorded on 4 of 5 days with low water intake."
    assert fb["recommendations"][0]["category"] == "hydration"
    assert "No activity logged today." in fb["dataGaps"]


def test_fallback_hindi_and_red_flag():
    fb = fallback_insight.build(context("hi"), red_flag={"redFlag": True})
    assert fb["summary"] == "आपने आज सिरदर्द दर्ज किया।"
    assert fb["riskLevel"] == "high" and fb["needsMedicalAttention"] is True
    assert fb["recommendations"][0]["category"] == "medical_attention"


def test_fallback_without_symptoms_or_patterns():
    c = ctxb.build([summary(0, water=2500, sleep=8)], [], {}, [], "en")
    fb = fallback_insight.build(c)
    assert fb["summary"] == "No symptoms were recorded for today." and fb["possibleContributors"] == []
