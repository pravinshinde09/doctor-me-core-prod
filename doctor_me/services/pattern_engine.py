"""Health pattern engine (FutureImplementation.md §13). Deterministic, explainable.

For each (trigger T, symptom S) it builds a 2x2 table over eligible days:

                 S onset in lag window   no S onset (status known)
    T present          a                         b
    T absent           c                         d

Eligible day: T is known (not "unknown") and the outcome is known:
  * present = S *started* on a day in T's lag window (onset, not "still ongoing");
  * absent  = every day in the window has a symptom check-in and no S onset;
  * days where S was ongoing from earlier, or check-ins are missing, are excluded.

Score (v1):  rateT = (a+1)/(a+b+2), rateNotT = (c+1)/(c+d+2)   (Laplace)
             lift = rateT / rateNotT, difference = rateT - rateNotT
             score = clamp(difference * min(1, a/5), 0, 1)
Strength:    strong (score >= .5 and lift >= 2) | moderate (>= .3) | weak (>= .15)
Minimum support (else "candidate"): eligible >= 14, T-days (a+b) >= 4, a >= 3.
Confounding: another trigger True on >= 80% of T-present eligible days.

This is an observed association in the user's own records, NOT a medically
validated probability and NOT a cause. Bump ALGORITHM_VERSION on any change.
"""
import hashlib
import json
from datetime import timedelta

from doctor_me.core import timeutil
from doctor_me.core.concurrency import run_parallel
from doctor_me.integrations.firebase import get_db
from doctor_me.services import daily_summary_service, trigger_service
from doctor_me.services.trigger_service import UNKNOWN

ALGORITHM_VERSION = 1
WINDOW_DAYS = 90
MIN_ELIGIBLE_DAYS = 14
MIN_TRIGGER_DAYS = 4
MIN_CO_OCCURRENCES = 3
CONFOUND_RATIO = 0.8
REFRESH_AFTER = timedelta(hours=24)
MAX_EVIDENCE = 30


# ---------------- pure scoring ----------------
def score_counts(a, b, c, d):
    rate_t = (a + 1) / (a + b + 2)
    rate_not_t = (c + 1) / (c + d + 2)
    lift = rate_t / rate_not_t
    score = max(0.0, min(1.0, (rate_t - rate_not_t) * min(1.0, a / 5)))
    return round(score, 2), round(lift, 2)


def strength(score, lift):
    if score >= 0.5 and lift >= 2:
        return "strong"
    if score >= 0.3:
        return "moderate"
    if score >= 0.15:
        return "weak"
    return None


def _onsets(day, symptom):
    return [s for s in day["symptoms"] if s.get("type") == symptom and s.get("startedOn") == day["date"]]


def _ongoing(day, symptom):
    return any(s.get("type") == symptom and s.get("startedOn") != day["date"] for s in day["symptoms"])


def outcome(days, i, symptom, lags):
    """("present", symptomIds) | ("absent", []) | (None, []) if unknown/ambiguous."""
    window = [days[i + lag] for lag in lags if i + lag < len(days)]
    if len(window) < len(lags):
        return None, []                       # window runs past the data
    ids = [s.get("symptomId") for d in window for s in _onsets(d, symptom)]
    if ids:
        return "present", ids
    if any(_ongoing(d, symptom) for d in window):
        return None, []                       # still ill from before: neither yes nor no
    if all(d["completeness"]["symptomCheckIn"] for d in window):
        return "absent", []
    return None, []


def analyse_pair(days, trigger, symptom):
    """Counts, score and evidence for one (trigger, symptom) pair. `days` are
    consecutive daily summaries, oldest first."""
    lags = trigger_service.LAG_DAYS[trigger]
    a = b = c = d = 0
    evidence, t_days = [], []
    for i, day in enumerate(days):
        t = day["triggers"].get(trigger, UNKNOWN)
        if t == UNKNOWN:
            continue
        result, ids = outcome(days, i, symptom, lags)
        if result is None:
            continue
        if t is True:
            t_days.append(day)
            if result == "present":
                a += 1
                evidence.append({"date": day["date"], "symptomIds": ids,
                                 "dailyReportId": day["date"] if day["completeness"]["dailyReport"] else None})
            else:
                b += 1
        elif result == "present":
            c += 1
        else:
            d += 1

    eligible = a + b + c + d
    score, lift = score_counts(a, b, c, d)
    supported = eligible >= MIN_ELIGIBLE_DAYS and (a + b) >= MIN_TRIGGER_DAYS and a >= MIN_CO_OCCURRENCES
    label = strength(score, lift) if supported else None

    confounded = []
    if len(t_days) >= MIN_TRIGGER_DAYS:
        for other in trigger_service.TRIGGERS:
            if other != trigger:
                share = sum(1 for x in t_days if x["triggers"].get(other) is True) / len(t_days)
                if share >= CONFOUND_RATIO:
                    confounded.append(other)

    return {
        "trigger": trigger,
        "symptomType": symptom,
        "lagDays": list(lags),
        "counts": {"triggerWithSymptom": a, "triggerWithoutSymptom": b,
                   "noTriggerWithSymptom": c, "noTriggerWithoutSymptom": d},
        "eligibleDays": eligible,
        "score": score,
        "lift": lift,
        "strength": label,
        "status": "active" if label else "candidate",
        "confoundedWith": confounded,
        "evidence": evidence[-MAX_EVIDENCE:],
        "firstObservedAt": evidence[0]["date"] if evidence else None,
        "lastObservedAt": evidence[-1]["date"] if evidence else None,
    }


def analyse(days):
    """All pairs for symptoms that started at least once in the window."""
    symptoms = sorted({s["type"] for day in days for s in day["symptoms"]
                       if s.get("startedOn") == day["date"] and s.get("type")})
    results = []
    for symptom in symptoms:
        for trigger in trigger_service.TRIGGERS:
            r = analyse_pair(days, trigger, symptom)
            if r["counts"]["triggerWithSymptom"] > 0:   # never co-occurred: nothing to store
                results.append(r)
    return results


def eligible_check_in_days(days):
    return sum(1 for d in days if d["completeness"]["symptomCheckIn"])


# ---------------- storage ----------------
def pattern_id(trigger, symptom):
    return f"{trigger}__{symptom}"


def _hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


class _ChunkedWriter:
    """Batch writer that commits every 400 operations (Firestore limit: 500)."""

    LIMIT = 400

    def __init__(self, db):
        self.db, self.batch, self.pending = db, db.batch(), 0

    def _op(self, name, *args):
        getattr(self.batch, name)(*args)
        self.pending += 1
        if self.pending >= self.LIMIT:
            self.commit()

    def set(self, ref, data):
        self._op("set", ref, data)

    def update(self, ref, data):
        self._op("update", ref, data)

    def delete(self, ref):
        self._op("delete", ref)

    def commit(self):
        if self.pending:
            self.batch.commit()
        self.batch, self.pending = self.db.batch(), 0


def _root(db, uid):
    return db.collection("health_patterns").document(uid)


def recompute(uid, tz_name, db=None):
    """Recompute from the last WINDOW_DAYS of summaries; preserves user dismissals."""
    db = db or get_db()
    today = timeutil.today_local(tz_name)
    days = daily_summary_service.get_range(uid, today - timedelta(days=WINDOW_DAYS - 1), today, tz_name, db=db)
    results = {pattern_id(r["trigger"], r["symptomType"]): r for r in analyse(days)}

    col = _root(db, uid).collection("patterns")
    existing = {d.id: d.to_dict() or {} for d in col.stream()}
    now = timeutil.utcnow()
    batch = _ChunkedWriter(db)

    for pid, r in results.items():
        old = existing.get(pid, {})
        evidence = r.pop("evidence")
        body = {**r, "algorithmVersion": ALGORITHM_VERSION, "windowDays": WINDOW_DAYS}
        if old.get("status") == "dismissed":
            body["status"] = "dismissed"          # user said "not relevant": never re-activate
            body["userFeedback"] = old.get("userFeedback")
        h = _hash({**body, "evidence": evidence})
        if old.get("contentHash") == h:
            continue
        body.update({"contentHash": h, "computedAt": now, "evidenceDates": [e["date"] for e in evidence]})
        batch.set(col.document(pid), body)
        ev_col = col.document(pid).collection("evidence")
        keep = {e["date"] for e in evidence}
        for old_ev in ev_col.stream():
            if old_ev.id not in keep:
                batch.delete(old_ev.reference)
        for e in evidence:
            batch.set(ev_col.document(e["date"]), {**e, "patternId": pid})

    for pid, old in existing.items():                 # no longer observed in the window
        if pid not in results and old.get("status") not in ("stale", "dismissed"):
            batch.update(col.document(pid), {"status": "stale", "computedAt": now})

    batch.set(_root(db, uid), {
        "computedAt": now, "algorithmVersion": ALGORITHM_VERSION, "windowDays": WINDOW_DAYS,
        "checkInDays": eligible_check_in_days(days), "minEligibleDays": MIN_ELIGIBLE_DAYS,
    })
    batch.commit()


def get_patterns(uid, tz_name, refresh=False, live_progress=False, db=None):
    """(meta, patterns). Recomputes if forced, never computed, older than 24 h,
    or computed by an older algorithm version. `live_progress` also recomputes
    while the user has too few check-in days, so "x of 14 days" is up to date."""
    db = db or get_db()

    def read_meta():
        snap = _root(db, uid).get()
        return snap.to_dict() if snap.exists else None

    def read_patterns():
        return [{"id": d.id, **(d.to_dict() or {})} for d in _root(db, uid).collection("patterns").stream()]

    # Usually fresh: read both at once and use them. Re-read only after a recompute.
    meta, patterns = run_parallel(read_meta, read_patterns)
    stale = (
        refresh or meta is None
        or meta.get("algorithmVersion") != ALGORITHM_VERSION
        or timeutil.utcnow() - timeutil.as_utc(meta["computedAt"]) > REFRESH_AFTER
        or (live_progress and meta.get("checkInDays", 0) < MIN_ELIGIBLE_DAYS)
    )
    if stale:
        recompute(uid, tz_name, db=db)
        meta, patterns = run_parallel(read_meta, read_patterns)
    return meta, patterns


def set_status(uid, pid, status, feedback=None, db=None):
    db = db or get_db()
    ref = _root(db, uid).collection("patterns").document(pid)
    if not ref.get().exists:
        return False
    ref.update({"status": status, "userFeedback": feedback, "updatedAt": timeutil.utcnow()})
    return True
