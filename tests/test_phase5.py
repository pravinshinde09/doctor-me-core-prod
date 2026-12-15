from datetime import date, datetime, timedelta, timezone

import pytest

from doctor_me.services import pattern_engine as pe
from tests.conftest import ALICE

UTC = timezone.utc
TODAY = date(2026, 10, 8)   # fixed_now is 2026-10-08 12:00 IST


def mk(i, triggers=None, onset=(), ongoing=(), checkin=True):
    """Synthetic daily summary for day i (0 = oldest)."""
    d = (TODAY - timedelta(days=30 - i)).isoformat()
    symptoms = [{"symptomId": f"{t}{i}", "type": t, "startedOn": d} for t in onset]
    symptoms += [{"symptomId": f"old-{t}", "type": t, "startedOn": "2026-01-01"} for t in ongoing]
    all_triggers = {t: "unknown" for t in pe.trigger_service.TRIGGERS}
    all_triggers.update(triggers or {})
    return {"date": d, "triggers": all_triggers, "symptoms": symptoms,
            "completeness": {"symptomCheckIn": checkin or bool(symptoms), "dailyReport": True}}


def worked_example_days():
    """Plan §13: T on 5 days (S on 4 of them); 20 other days, S on 2."""
    days = []
    for i in range(5):
        days.append(mk(i, {"low_hydration": True}, onset=["headache"] if i < 4 else []))
    for i in range(5, 25):
        days.append(mk(i, {"low_hydration": False}, onset=["headache"] if i < 7 else []))
    return days


# ---------------- pure algorithm ----------------
def test_plan_worked_example():
    r = pe.analyse_pair(worked_example_days(), "low_hydration", "headache")
    assert r["counts"] == {"triggerWithSymptom": 4, "triggerWithoutSymptom": 1,
                           "noTriggerWithSymptom": 2, "noTriggerWithoutSymptom": 18}
    assert (r["score"], r["lift"]) == (0.46, 5.24)
    assert r["strength"] == "moderate" and r["status"] == "active"
    assert len(r["evidence"]) == 4 and r["evidence"][0]["symptomIds"] == ["headache0"]


@pytest.mark.parametrize("a,b,c,d,expected", [
    (5, 0, 0, 20, "strong"), (4, 1, 2, 18, "moderate"), (3, 2, 4, 15, "weak"), (3, 3, 9, 9, None),
])
def test_strength_labels(a, b, c, d, expected):
    assert pe.strength(*pe.score_counts(a, b, c, d)) == expected


def test_minimum_support_keeps_candidate():
    few = worked_example_days()[:10]          # only 10 eligible days
    r = pe.analyse_pair(few, "low_hydration", "headache")
    assert r["eligibleDays"] == 10 and r["status"] == "candidate" and r["strength"] is None


def test_unknown_trigger_and_missing_check_in_days_are_excluded():
    days = worked_example_days()
    days.append(mk(25, {"low_hydration": "unknown"}, onset=["headache"]))   # trigger unknown
    days.append(mk(26, {"low_hydration": False}, checkin=False))            # outcome unknown
    r = pe.analyse_pair(days, "low_hydration", "headache")
    assert r["eligibleDays"] == 25


def test_ongoing_symptom_days_are_neither_yes_nor_no():
    days = [mk(0, {"low_hydration": True}, ongoing=["headache"])]
    r = pe.analyse_pair(days, "low_hydration", "headache")
    assert r["eligibleDays"] == 0


def test_next_day_lag_for_screen_before_sleep():
    days = [mk(0, {"screen_before_sleep": True}), mk(1, {"screen_before_sleep": False}, onset=["headache"])]
    r = pe.analyse_pair(days, "screen_before_sleep", "headache")
    assert r["counts"]["triggerWithSymptom"] == 1          # day-0 exposure, day-1 onset
    assert r["counts"]["noTriggerWithSymptom"] == 0        # day 1's own window runs past the data


def test_confounding_is_reported():
    days = worked_example_days()
    for d in days[:5]:
        d["triggers"]["short_sleep"] = True               # always together with low water
    r = pe.analyse_pair(days, "low_hydration", "headache")
    assert r["confoundedWith"] == ["short_sleep"]


def test_analyse_only_returns_pairs_that_co_occurred():
    results = pe.analyse(worked_example_days())
    assert {(r["trigger"], r["symptomType"]) for r in results} == {("low_hydration", "headache")}


# ---------------- storage + API (seeded raw data) ----------------
def seed_raw(fake_db, n_days=25):
    """Same shape as the worked example, as real app data: water + headaches + check-ins."""
    for i in range(n_days):
        d = TODAY - timedelta(days=n_days - 1 - i)
        ds = d.isoformat()
        low = i < 5
        headache = (i < 4) or (5 <= i < 7)
        fake_db.seed(f"hydration/alice/entries/h{i}", {"amountMl": 1000 if low else 2500, "localDate": ds})
        if headache:
            fake_db.seed(f"symptoms/alice/entries/s{i}", {
                "symptomType": "headache", "severity": 5, "localDate": ds,
                "endedAt": datetime(d.year, d.month, d.day, 12, tzinfo=UTC)})
        else:
            fake_db.seed(f"daily_reports/alice/reports/{ds}", {"schemaVersion": 2, "date": ds,
                                                                "noSymptomsConfirmed": True})


def test_patterns_endpoint_finds_and_stores_pattern(client, fake_db, fixed_now):
    seed_raw(fake_db)
    body = client.get("/api/health/patterns", headers=ALICE).get_json()
    [p] = body["patterns"]
    assert p["id"] == "low_hydration__headache" and p["strength"] == "moderate"
    assert p["counts"]["triggerWithSymptom"] == 4
    assert body["meta"]["insufficientData"] is False and body["meta"]["checkInDays"] == 25
    stored = fake_db.paths("health_patterns/alice/patterns/low_hydration__headache/evidence")
    assert len(stored) == 4


def test_insufficient_data_meta(client, fake_db, fixed_now):
    seed_raw(fake_db, n_days=6)
    body = client.get("/api/health/patterns", headers=ALICE).get_json()
    assert body["patterns"] == [] and body["meta"]["insufficientData"] is True


def test_check_in_progress_updates_at_once_while_data_is_insufficient(client, fake_db, fixed_now):
    def check_in_days():
        return client.get("/api/health/patterns", headers=ALICE).get_json()["meta"]["checkInDays"]

    assert check_in_days() == 0
    today = TODAY.isoformat()
    fake_db.seed(f"daily_reports/alice/reports/{today}",
                 {"schemaVersion": 2, "date": today, "noSymptomsConfirmed": True})
    assert check_in_days() == 1   # not the 24 h old count


def test_dismissal_survives_recompute_and_can_be_restored(client, fake_db, fixed_now):
    seed_raw(fake_db)
    client.get("/api/health/patterns", headers=ALICE)
    assert client.post("/api/health/patterns/low_hydration__headache/dismiss", headers=ALICE).status_code == 200

    assert client.get("/api/health/patterns?refresh=true", headers=ALICE).get_json()["patterns"] == []
    all_ = client.get("/api/health/patterns?status=all", headers=ALICE).get_json()["patterns"]
    assert all_[0]["status"] == "dismissed" and all_[0]["userFeedback"] == "not_relevant"

    assert client.post("/api/health/patterns/low_hydration__headache/restore", headers=ALICE).status_code == 200
    assert client.get("/api/health/patterns", headers=ALICE).get_json()["patterns"][0]["status"] == "active"


def test_unknown_pattern_404_and_other_users_isolated(client, fake_db, fixed_now):
    from tests.conftest import BOB
    seed_raw(fake_db)
    client.get("/api/health/patterns", headers=ALICE)
    assert client.post("/api/health/patterns/nope/dismiss", headers=ALICE).status_code == 404
    assert client.post("/api/health/patterns/low_hydration__headache/dismiss", headers=BOB).status_code == 404
    assert client.get("/api/health/patterns", headers=BOB).get_json()["patterns"] == []


def test_recompute_only_after_24h(client, fake_db, fixed_now, monkeypatch):
    seed_raw(fake_db)
    calls = []
    real = pe.recompute
    monkeypatch.setattr(pe, "recompute", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    client.get("/api/health/patterns", headers=ALICE)
    client.get("/api/health/patterns", headers=ALICE)
    assert len(calls) == 1

    from doctor_me.core import timeutil
    monkeypatch.setattr(timeutil, "utcnow", lambda: fixed_now + timedelta(hours=25))
    client.get("/api/health/patterns", headers=ALICE)
    assert len(calls) == 2


def test_pattern_becomes_stale_when_no_longer_observed(fake_db, fixed_now):
    seed_raw(fake_db)
    pe.recompute("alice", "Asia/Kolkata")
    for i in range(7):   # remove every headache
        fake_db.docs.pop(("symptoms", "alice", "entries", f"s{i}"), None)
    pe.recompute("alice", "Asia/Kolkata")
    assert fake_db.read("health_patterns/alice/patterns/low_hydration__headache")["status"] == "stale"


def test_patterns_require_auth(client):
    assert client.get("/api/health/patterns").status_code == 401
