from datetime import datetime, timezone

import pytest

from doctor_me.core import catalog, timeutil
from doctor_me.repositories import daily_report_repository, meal_repository
from tests.conftest import ALICE

UTC = timezone.utc


# ---------------- catalog ----------------
@pytest.mark.parametrize("label,code", [
    ("Breakfast", "breakfast"), ("नाश्ता", "breakfast"), ("दोपहर का भोजन", "lunch"),
    ("रात का भोजन", "dinner"), ("स्नैक्स", "snacks"), ("snacks", "snacks"), ("Brunch", None), (None, None),
])
def test_meal_type_normalisation(label, code):
    assert catalog.normalize_meal_type(label) == code


@pytest.mark.parametrize("value,code", [
    ("today", "today"), ("Today", "today"), ("आज", "today"), ("Last 7 Days", "last_7_days"),
    ("पिछले 30 दिन", "last_30_days"), ("week", "last_7_days"), ("month", "last_30_days"),
    ("year", "last_365_days"), ("nonsense", "last_30_days"),
])
def test_period_normalisation(value, code):
    assert catalog.normalize_period(value) == code


def test_report_enum_accepts_legacy_and_canonical():
    assert catalog.normalize_report_enum("sleepQuality", "sleep_quality_poor") == "poor"
    assert catalog.normalize_report_enum("sleepQuality", "poor") == "poor"
    assert catalog.normalize_report_enum("sleepQuality", "???") == "good"


# ---------------- timeutil ----------------
def test_dates_times_numbers():
    assert timeutil.normalize_date("08-10-2026") == "2026-10-08"
    assert timeutil.normalize_date("०८-१०-२०२६") == "2026-10-08"
    assert timeutil.normalize_date("2026-10-08") == "2026-10-08"
    assert timeutil.normalize_date("31-02-2026") is None
    assert timeutil.normalize_time("10:30 PM") == "22:30"
    assert timeutil.normalize_time("12:05 a.m.") == "00:05"
    assert timeutil.normalize_time("25:00") is None
    assert timeutil.to_number("६.५") == 6.5
    assert timeutil.to_number("") is None
    assert timeutil.to_number(True) is None


def test_utc_evening_is_next_day_in_india():
    assert timeutil.local_date(datetime(2026, 10, 7, 20, 0, tzinfo=UTC), "Asia/Kolkata") == "2026-10-08"


def test_period_range_includes_today(fixed_now):
    start, end = timeutil.period_range("last_7_days", "Asia/Kolkata")
    assert (start.isoformat(), end.isoformat()) == ("2026-10-02", "2026-10-08")
    y = timeutil.period_range("yesterday", "Asia/Kolkata")
    assert y[0] == y[1] and y[0].isoformat() == "2026-10-07"


def test_unknown_timezone_falls_back_to_default():
    assert str(timeutil.tz("Not/AZone")) == catalog.DEFAULT_TIMEZONE


# ---------------- daily reports ----------------
LEGACY_REPORT = {
    "date": "07-10-2026", "sleepTimePreviousNight": "11:00 PM", "wakeUpTime": "6:30 AM",
    "sleepDurationHours": "7.5", "sleepQuality": "sleep_quality_fair",
    "sleepInterruptions": "interruptions_frequent", "totalScreenTimeHours": "5",
    "dinnerToSleepGapMinutes": "90", "dinnerType": "dinner_heavy", "screenBeforeSleep": True,
}


def test_normalize_legacy_report():
    r = daily_report_repository.normalize_report(LEGACY_REPORT)
    assert r["date"] == "2026-10-07"
    assert r["sleepTimePreviousNight"] == "23:00" and r["wakeUpTime"] == "06:30"
    assert r["sleepDurationHours"] == 7.5
    assert r["sleepQuality"] == "fair" and r["sleepInterruptions"] == "frequent"
    assert r["totalScreenTimeHours"] == 5.0 and r["dinnerToSleepGapMinutes"] == 90
    assert r["dinnerType"] == "heavy" and r["screenBeforeSleep"] is True


def test_list_reports_one_per_date_canonical_wins(fake_db):
    base = "daily_reports/alice/reports"
    fake_db.seed(f"{base}/old1", {**LEGACY_REPORT, "createdAt": datetime(2026, 10, 7, 1, tzinfo=UTC)})
    fake_db.seed(f"{base}/old2", {**LEGACY_REPORT, "sleepQuality": "sleep_quality_poor",
                                  "createdAt": datetime(2026, 10, 7, 9, tzinfo=UTC)})
    fake_db.seed(f"{base}/old3", {"date": "06-10-2026", "sleepQuality": "sleep_quality_good"})
    fake_db.seed(f"{base}/2026-10-06", {"schemaVersion": 2, "date": "2026-10-06", "sleepQuality": "excellent"})
    fake_db.seed(f"{base}/gone", {"date": "05-10-2026", "migratedTo": "2026-10-05"})
    fake_db.seed(f"{base}/bad", {"date": "not a date"})

    reports = daily_report_repository.list_reports("alice")

    assert [r["date"] for r in reports] == ["2026-10-06", "2026-10-07"]
    assert reports[0]["sleepQuality"] == "excellent"   # canonical beats legacy
    assert reports[1]["sleepQuality"] == "poor"        # newest legacy duplicate wins
    assert daily_report_repository.list_reports("alice", start="2026-10-07") == [reports[1]]


def test_summary_accepts_period_keys_and_legacy_dates(client, fake_db, fixed_now):
    fake_db.seed("daily_reports/alice/reports/x", {**LEGACY_REPORT})
    fake_db.seed("daily_reports/alice/reports/old", {**LEGACY_REPORT, "date": "01-01-2026"})
    res = client.get("/summary?period=last_7_days", headers=ALICE)
    assert res.status_code == 200
    assert res.get_json()["avgSleepDuration"] == 7.5   # only the in-range report


# ---------------- meals ----------------
def test_add_meal_writes_canonical_entry(client, fake_db, fixed_now, monkeypatch):
    from doctor_me.api import meals as meals_api
    monkeypatch.setattr(meals_api, "get_nutrition_from_llm", lambda *a: {"protein": "7", "carbs": 20})
    fake_db.seed("profiles/alice", {"timezone": "Asia/Kolkata"})

    res = client.post("/api/add-meal", headers=ALICE,
                      json={"food": "Poha", "quantity": "2", "unit": "plate", "mealType": "breakfast"})

    assert res.status_code == 200
    [path] = fake_db.paths("meals/alice/entries")
    entry = fake_db.read(path)
    assert entry["schemaVersion"] == 2 and entry["mealType"] == "breakfast"
    assert entry["quantity"] == 2.0 and entry["unit"] == "plate"
    assert entry["nutrition"] == {"protein": 7.0, "carbs": 20.0, "fat": 0.0, "fiber": 0.0, "sugar": 0.0}
    assert entry["localDate"] == "2026-10-08" and entry["timezone"] == "Asia/Kolkata"


def test_add_meal_accepts_legacy_hindi_label(client, fake_db, fixed_now, monkeypatch):
    from doctor_me.api import meals as meals_api
    monkeypatch.setattr(meals_api, "get_nutrition_from_llm", lambda *a: {})
    res = client.post("/api/add-meal", headers=ALICE, json={"food": "Dal", "meal": "रात का भोजन"})
    assert res.status_code == 200
    assert fake_db.read(fake_db.paths("meals/alice/entries")[0])["mealType"] == "dinner"


def test_add_meal_rejects_unknown_meal_type(client, fake_db):
    res = client.post("/api/add-meal", headers=ALICE, json={"food": "Dal", "mealType": "brunch"})
    assert res.status_code == 400


def test_meal_summary_last_7_days_includes_today_and_legacy(client, fake_db, fixed_now):
    # canonical entry today (local), legacy entry at 20:00 UTC on 7 Oct = 01:30 on 8 Oct in India
    fake_db.seed("meals/alice/entries/e1", {"mealType": "lunch", "localDate": "2026-10-08",
                                            "eatenAt": datetime(2026, 10, 8, 6, tzinfo=UTC),
                                            "nutrition": {"protein": 10}})
    fake_db.seed("meals/alice/नाश्ता/l1", {"food": "x", "protein": 5,
                                            "timestamp": datetime(2026, 10, 7, 20, tzinfo=UTC)})
    fake_db.seed("meals/alice/Dinner/l2", {"food": "y", "protein": 3,
                                           "timestamp": datetime(2026, 10, 2, 10, tzinfo=UTC)})
    fake_db.seed("meals/alice/Dinner/old", {"food": "z", "protein": 100,
                                            "timestamp": datetime(2026, 9, 1, 10, tzinfo=UTC)})

    res = client.get("/api/meal-summary?period=last_7_days", headers=ALICE)

    protein = res.get_json()["protein"]
    assert len(protein) == 7
    assert protein[-1] == 15   # today: canonical 10 + legacy (local next day) 5
    assert protein[0] == 3     # 2 Oct, oldest bucket
    assert sum(protein) == 18  # September entry excluded


def test_meal_summary_today_is_bucketed_by_local_hour(client, fake_db, fixed_now):
    fake_db.seed("meals/alice/entries/e1", {"mealType": "lunch", "localDate": "2026-10-08",
                                            "eatenAt": datetime(2026, 10, 8, 6, 30, tzinfo=UTC),
                                            "nutrition": {"carbs": 40}})
    carbs = client.get("/api/meal-summary?period=Today", headers=ALICE).get_json()["carbs"]
    assert len(carbs) == 24 and carbs[12] == 40   # 06:30 UTC = 12:00 IST


def test_migrated_legacy_meals_are_not_double_counted(client, fake_db, fixed_now):
    fake_db.seed("meals/alice/Lunch/l1", {"protein": 5, "migratedTo": "entries/l1",
                                          "timestamp": datetime(2026, 10, 8, 6, tzinfo=UTC)})
    fake_db.seed("meals/alice/entries/l1", {"mealType": "lunch", "localDate": "2026-10-08",
                                            "eatenAt": datetime(2026, 10, 8, 6, tzinfo=UTC),
                                            "nutrition": {"protein": 5}})
    protein = client.get("/api/meal-summary?period=today", headers=ALICE).get_json()["protein"]
    assert sum(protein) == 5


def test_build_entry_defaults():
    e = meal_repository.build_entry("snacks", "Tea", None, None, None, "Asia/Kolkata",
                                    eaten_at=datetime(2026, 10, 7, 19, tzinfo=UTC))
    assert e["quantity"] == 1 and e["unit"] == "serving" and e["localDate"] == "2026-10-08"
    assert set(e["nutrition"]) == set(meal_repository.NUTRIENTS)
