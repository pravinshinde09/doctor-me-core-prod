from datetime import date, datetime, timedelta, timezone

import pytest

from doctor_me.services import daily_summary_service as svc
from doctor_me.services import trigger_service
from doctor_me.services.trigger_service import UNKNOWN
from tests.conftest import ALICE

UTC = timezone.utc
TZ = "Asia/Kolkata"
REPORT = {
    "date": "2026-10-08", "sleepDurationHours": 5.0, "sleepQuality": "poor", "sleepInterruptions": "frequent",
    "feelingAfterWaking": "tired", "totalScreenTimeHours": 7.0, "screenBeforeSleep": True,
    "dinnerToSleepGapMinutes": 60, "dinnerType": "heavy", "outdoorExposure": False,
    "bowelMovementStatus": "constipated", "noSymptomsConfirmed": False,
}


def day(**kw):
    args = dict(day="2026-10-08", report=None, meals=[], symptoms=[], hydration=[], activities=[], tz_name=TZ)
    args.update(kw)
    return svc.build_day(**args)


# ---------------- pure summary + triggers ----------------
def test_empty_day_is_all_unknown_never_false():
    s = day()
    assert not any(s["completeness"].values())
    assert set(s["triggers"].values()) == {UNKNOWN}
    assert s["noSymptomsConfirmed"] is False


def test_full_report_triggers():
    t = day(report=REPORT)["triggers"]
    for name in ("short_sleep", "poor_sleep_quality", "frequent_sleep_interruptions", "high_screen_time",
                 "screen_before_sleep", "late_dinner", "heavy_dinner", "no_outdoor_exposure", "constipation"):
        assert t[name] is True, name
    # report says nothing about food tags, water or activity
    assert t["oily_food"] == UNKNOWN and t["low_hydration"] == UNKNOWN and t["no_exercise"] == UNKNOWN


def test_report_with_missing_numbers_is_unknown_for_those_triggers():
    t = day(report={**REPORT, "sleepDurationHours": None, "totalScreenTimeHours": None})["triggers"]
    assert t["short_sleep"] == UNKNOWN and t["high_screen_time"] == UNKNOWN
    assert t["poor_sleep_quality"] is True


def test_food_tags_known_only_for_tagged_entries():
    legacy_untagged = {"mealType": "lunch", "tags": [], "nutrition": {"protein": 5}}
    assert day(meals=[legacy_untagged])["triggers"]["oily_food"] == UNKNOWN

    tagged_clean = {"mealType": "lunch", "tags": [], "tagsSource": "ai", "nutrition": {}}
    assert day(meals=[tagged_clean])["triggers"]["oily_food"] is False

    fried = {"mealType": "dinner", "tags": ["fried"], "tagsSource": "user", "nutrition": {}}
    chai = {"mealType": "snacks", "tags": ["caffeine"], "tagsSource": "ai", "nutrition": {}}
    t = day(meals=[fried, chai, chai, chai])["triggers"]
    assert t["oily_food"] is True and t["high_caffeine"] is True and t["spicy_food"] is False


def test_skipped_meals():
    skipped = {"mealType": "breakfast", "skipped": True}
    s = day(meals=[skipped])
    assert s["triggers"]["skipped_meal"] is True
    assert s["nutrition"]["mealCount"] == 0 and s["nutrition"]["skippedMeals"] == ["breakfast"]
    assert day(meals=[{"mealType": "lunch", "tagsSource": "ai"}])["triggers"]["skipped_meal"] is False


def test_low_hydration_fixed_threshold_and_personal_baseline():
    water = [{"amountMl": 1200}]
    assert day(hydration=water)["triggers"]["low_hydration"] is True             # < 1500 default
    assert day(hydration=water, hydration_baseline_ml=1500)["triggers"]["low_hydration"] is False  # >= 70% of 1500
    assert day(hydration=water, hydration_baseline_ml=2000)["triggers"]["low_hydration"] is True   # < 1400


def test_hydration_baseline_needs_seven_days():
    assert trigger_service.hydration_baseline([2000] * 6 + [None] * 8) is None
    assert trigger_service.hydration_baseline([1800, 2000, 2200, 2000, 1900, 2100, 2000]) == 2000


def test_symptoms_active_across_days_and_check_in():
    fever = {"id": "s1", "symptomType": "fever", "severity": 5, "localDate": "2026-10-06", "endedAt": None}
    ended = {"id": "s2", "symptomType": "acidity", "severity": 3, "localDate": "2026-10-05",
             "endedAt": datetime(2026, 10, 6, 5, tzinfo=UTC)}
    s = day(symptoms=[fever, ended])
    assert [x["type"] for x in s["symptoms"]] == ["fever"]
    assert s["completeness"]["symptomCheckIn"] is True

    confirmed = day(report={**REPORT, "noSymptomsConfirmed": True})
    assert confirmed["noSymptomsConfirmed"] is True and confirmed["completeness"]["symptomCheckIn"] is True
    # a recorded symptom overrides a contradictory "no symptoms" tick
    assert day(report={**REPORT, "noSymptomsConfirmed": True}, symptoms=[fever])["noSymptomsConfirmed"] is False


def test_no_exercise_never_inferred_true():
    assert day(activities=[{"activityType": "walk", "minutes": 20}])["triggers"]["no_exercise"] is False
    assert day(report=REPORT)["triggers"]["no_exercise"] == UNKNOWN


def test_nutrition_totals():
    meals = [{"mealType": "lunch", "nutrition": {"protein": 10, "carbs": 20.5}},
             {"mealType": "dinner", "nutrition": {"protein": "5"}}]
    assert day(meals=meals)["nutrition"]["totals"]["protein"] == 15.0


def test_aggregate_uses_known_values_only():
    days = [day(report=REPORT, hydration=[{"amountMl": 1000}]),
            day(day="2026-10-07", report={**REPORT, "sleepDurationHours": 7.0}),
            day(day="2026-10-06")]
    agg = svc.aggregate(days)
    assert agg["days"] == 3 and agg["daysWithAnyData"] == 2
    assert agg["avgSleepHours"] == 6.0      # (5 + 7) / 2, empty day excluded
    assert agg["avgWaterMl"] == 1000.0      # only the day with water logged
    assert agg["triggerDays"]["short_sleep"] == 1


# ---------------- endpoints + storage ----------------
def seed_day(fake_db):
    fake_db.seed("daily_reports/alice/reports/2026-10-08", {**REPORT, "schemaVersion": 2})
    fake_db.seed("meals/alice/entries/m1", {"mealType": "lunch", "localDate": "2026-10-08", "tags": ["oily"],
                                            "tagsSource": "ai", "eatenAt": datetime(2026, 10, 8, 6, tzinfo=UTC),
                                            "nutrition": {"protein": 12}})
    fake_db.seed("hydration/alice/entries/h1", {"amountMl": 900, "localDate": "2026-10-08"})
    fake_db.seed("symptoms/alice/entries/s1", {"symptomType": "headache", "severity": 6,
                                               "localDate": "2026-10-08", "endedAt": None})


def test_today_endpoint_builds_and_stores_summary(client, fake_db, fixed_now):
    seed_day(fake_db)
    res = client.get("/api/health/today", headers=ALICE)
    assert res.status_code == 200
    s = res.get_json()
    assert s["date"] == "2026-10-08"
    assert s["triggers"]["oily_food"] is True and s["triggers"]["low_hydration"] is True
    assert s["symptoms"][0]["type"] == "headache"
    stored = fake_db.read("daily_health_summaries/alice/days/2026-10-08")
    assert stored["contentHash"] and stored["triggers"] == s["triggers"]


def test_unchanged_summaries_are_not_rewritten(client, fake_db, fixed_now, monkeypatch):
    seed_day(fake_db)
    client.get("/api/health/today", headers=ALICE)
    first = fake_db.read("daily_health_summaries/alice/days/2026-10-08")["computedAt"]

    from doctor_me.core import timeutil
    monkeypatch.setattr(timeutil, "utcnow", lambda: fixed_now + timedelta(minutes=5))
    client.get("/api/health/today", headers=ALICE)
    assert fake_db.read("daily_health_summaries/alice/days/2026-10-08")["computedAt"] == first

    fake_db.seed("hydration/alice/entries/h2", {"amountMl": 1500, "localDate": "2026-10-08"})
    s = client.get("/api/health/today", headers=ALICE).get_json()
    assert s["hydration"]["totalMl"] == 2400 and s["triggers"]["low_hydration"] is False
    assert fake_db.read("daily_health_summaries/alice/days/2026-10-08")["computedAt"] != first


def test_history_default_last_7_days_with_aggregate(client, fake_db, fixed_now):
    seed_day(fake_db)
    body = client.get("/api/health/history", headers=ALICE).get_json()
    assert (body["from"], body["to"]) == ("2026-10-02", "2026-10-08")
    assert len(body["days"]) == 7 and body["days"][-1]["date"] == "2026-10-08"
    assert body["aggregate"]["daysWithAnyData"] == 1 and body["aggregate"]["topSymptoms"] == ["headache"]


@pytest.mark.parametrize("query,status", [
    ("from=2026-10-08&to=2026-10-01", 400),
    ("from=2026-01-01&to=2026-10-08", 400),     # > 90 days
    ("from=08-10-2026", 400),
    ("from=2026-09-10&to=2026-10-08", 200),     # 29 days
    ("days=30", 200),
    ("days=91", 400),
    ("days=abc", 400),
    ("days=0", 400),
])
def test_history_validation(client, fake_db, fixed_now, query, status):
    assert client.get(f"/api/health/history?{query}", headers=ALICE).status_code == status


def test_history_future_end_is_clamped_to_today(client, fake_db, fixed_now):
    body = client.get("/api/health/history?from=2026-10-07&to=2026-10-20", headers=ALICE).get_json()
    assert body["to"] == "2026-10-08" and len(body["days"]) == 2


def test_summary_uses_legacy_report_and_meals(client, fake_db, fixed_now):
    fake_db.seed("daily_reports/alice/reports/legacy1", {"date": "08-10-2026", "sleepDurationHours": "5.5"})
    fake_db.seed("meals/alice/Lunch/l1", {"food": "x", "protein": 4, "timestamp": datetime(2026, 10, 8, 6, tzinfo=UTC)})
    s = client.get("/api/health/today", headers=ALICE).get_json()
    assert s["sleep"]["durationHours"] == 5.5 and s["triggers"]["short_sleep"] is True
    assert s["nutrition"]["mealCount"] == 1 and s["triggers"]["oily_food"] == UNKNOWN   # legacy: no tags


def test_compute_range_rejects_huge_ranges():
    with pytest.raises(ValueError):
        svc.compute_range("alice", date(2026, 1, 1), date(2026, 10, 8), TZ)


def test_history_days_parameter(client, fake_db, fixed_now):
    body = client.get("/api/health/history?days=30", headers=ALICE).get_json()
    assert (body["from"], body["to"], len(body["days"])) == ("2026-09-09", "2026-10-08", 30)


# ---------------- explicit "no exercise today" (follow-up) ----------------
def test_no_exercise_true_only_on_explicit_check_in():
    none = [{"activityType": "none", "minutes": 0}]
    assert day(activities=none)["triggers"]["no_exercise"] is True
    assert day(activities=none)["activity"]["noExerciseConfirmed"] is True
    walked_later = none + [{"activityType": "walk", "minutes": 15}]
    assert day(activities=walked_later)["triggers"]["no_exercise"] is False   # real activity wins
    assert day()["triggers"]["no_exercise"] == UNKNOWN                        # nothing logged


@pytest.mark.parametrize("body,status", [
    ({"activityType": "none", "minutes": 0}, 201),
    ({"activityType": "none", "minutes": 10}, 400),
    ({"activityType": "walk", "minutes": 0}, 400),
])
def test_no_exercise_api_validation(client, fake_db, fixed_now, body, status):
    assert client.post("/api/health/activities", headers=ALICE, json=body).status_code == status
