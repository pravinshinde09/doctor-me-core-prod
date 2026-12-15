from datetime import datetime, timezone

from doctor_me.repositories import daily_report_repository, meal_repository
from migrations import run as runner
from tests.fake_firestore import FakeDB

UTC = timezone.utc


def seeded():
    db = FakeDB()
    r = "daily_reports/alice/reports"
    db.seed(f"{r}/a", {"date": "07-10-2026", "sleepQuality": "sleep_quality_fair", "sleepDurationHours": "7",
                       "createdAt": datetime(2026, 10, 7, 1, tzinfo=UTC)})
    db.seed(f"{r}/b", {"date": "07-10-2026", "sleepQuality": "sleep_quality_poor", "sleepDurationHours": "6",
                       "createdAt": datetime(2026, 10, 7, 9, tzinfo=UTC)})
    db.seed(f"{r}/c", {"date": "06-10-2026", "sleepQuality": "sleep_quality_good"})
    db.seed(f"{r}/2026-10-06", {"schemaVersion": 2, "date": "2026-10-06", "sleepQuality": "excellent"})
    db.seed(f"{r}/bad", {"date": ""})
    db.seed("meals/alice/नाश्ता/m1", {"food": "Poha", "protein": 5, "quantity": "1",
                                      "timestamp": datetime(2026, 10, 7, 20, tzinfo=UTC)})
    db.seed("meals/alice/Brunch/m2", {"food": "?", "timestamp": datetime(2026, 10, 7, 5, tzinfo=UTC)})
    db.seed("meals/alice/Lunch/m3", {"food": "no ts"})
    db.seed("profiles/alice", {"dob": "०१-०१-१९९०", "age": "३६", "mobile": "9876543210",
                               "medical": {"weight": "७०", "bmiCategory": "सामान्य", "height": "170"}})
    return db


def snapshot(db):
    return {k: v for k, v in db.docs.items()}


def test_dry_run_writes_nothing():
    db = seeded()
    before = {k: dict(v) for k, v in db.docs.items()}
    summary = runner.run(db, ["001", "002", "003"], apply=False, out=lambda *_: None)

    assert {k: dict(v) for k, v in db.docs.items()} == before
    assert summary["001_daily_report_dates"]["writes"] == {"create": 1, "mark": 3}
    assert summary["001_daily_report_dates"]["totals"]["duplicates_merged"] == 1
    assert summary["001_daily_report_dates"]["totals"]["unparseable_date"] == 1
    assert summary["002_meal_entries"]["writes"] == {"create": 2, "mark": 2}
    assert summary["002_meal_entries"]["totals"]["unknown_meal_name"] == 1
    assert summary["002_meal_entries"]["totals"]["no_timestamp"] == 1
    assert summary["003_profile_codes"]["writes"] == {"update": 1}


def test_apply_migrates_and_is_idempotent():
    db = seeded()
    runner.run(db, ["001", "002", "003"], apply=True, out=lambda *_: None)

    # 001: newest duplicate became canonical; existing canonical untouched; legacy marked
    canonical = db.read("daily_reports/alice/reports/2026-10-07")
    assert canonical["schemaVersion"] == 2 and canonical["sleepQuality"] == "poor"
    assert canonical["sleepDurationHours"] == 6.0 and canonical["mergedFrom"] == ["a"]
    assert db.read("daily_reports/alice/reports/2026-10-06")["sleepQuality"] == "excellent"
    assert db.read("daily_reports/alice/reports/c")["migratedTo"] == "2026-10-06"
    assert db.read("daily_reports/alice/reports/bad") == {"date": ""}  # left for manual review

    # 002: Hindi label -> breakfast, local date in IST, legacy kept and marked
    entry = db.read("meals/alice/entries/m1")
    assert entry["mealType"] == "breakfast" and entry["localDate"] == "2026-10-08"
    assert entry["nutrition"]["protein"] == 5.0
    assert db.read("meals/alice/entries/m2")["mealType"] == "unknown"
    assert db.read("meals/alice/नाश्ता/m1")["migratedTo"] == "entries/m1"

    # 003: ASCII digits and BMI code, untouched fields preserved
    profile = db.read("profiles/alice")
    assert profile["dob"] == "01-01-1990" and profile["age"] == "36"
    assert profile["medical"] == {"weight": "70", "bmiCategory": "normal", "height": "170"}

    # Re-run: nothing left to do
    after_first = {k: dict(v) for k, v in db.docs.items()}
    summary = runner.run(db, ["001", "002", "003"], apply=True, out=lambda *_: None)
    assert all(m["writes"] == {} for m in summary.values())
    assert {k: dict(v) for k, v in db.docs.items()} == after_first


def test_readers_do_not_double_count_after_migration(monkeypatch):
    db = seeded()
    runner.run(db, ["001", "002"], apply=True, out=lambda *_: None)
    monkeypatch.setattr(daily_report_repository, "get_db", lambda: db)
    monkeypatch.setattr(meal_repository, "get_db", lambda: db)

    dates = [r["date"] for r in daily_report_repository.list_reports("alice")]
    assert dates == ["2026-10-06", "2026-10-07"]

    entries = meal_repository.list_entries("alice", "2026-10-01", "2026-10-08", "Asia/Kolkata")
    assert sorted(e["food"] for e in entries) == ["?", "Poha"]


def test_apply_requires_matching_project(monkeypatch):
    import pytest

    class FakeApp:
        project_id = "doctorme-real"

    from doctor_me.integrations import firebase as firebase_config
    monkeypatch.setattr(firebase_config, "get_app", lambda: FakeApp())
    monkeypatch.setattr(firebase_config, "get_db", lambda: FakeDB())
    with pytest.raises(SystemExit):
        runner.main(["001", "--apply", "--project", "wrong-project"])
