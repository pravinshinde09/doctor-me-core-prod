"""Deterministic red-flag gate (FutureImplementation.md §16 [1]).

Runs on every recorded symptom, before any AI. A red flag means: tell the user
to seek medical care now, set riskLevel=high, and skip pattern speculation.

!!! RULES_STATUS = "pending_clinical_review" !!!
These rules are a conservative engineering placeholder. They MUST be reviewed
and signed off by a qualified medical professional before production use
(FutureImplementation.md §43, question 5). Do not loosen them without review.
"""
from datetime import timedelta

from doctor_me.core import timeutil

RULES_VERSION = "2026-10-08.1"
RULES_STATUS = "pending_clinical_review"

RED_FLAG_SYMPTOMS = {"chest_pain", "breathing_difficulty", "fainting", "blood_in_stool_or_vomit", "confusion"}
SEVERITY_THRESHOLD = 9            # any symptom at or above this (0-10 scale)
FEVER_MAX_DAYS = 3                # fever lasting longer than this
SUDDEN_HEADACHE_SEVERITY = 7      # sudden-onset headache at or above this
# (profile condition, symptom) combinations that warrant prompt evaluation.
CONDITION_COMBINATIONS = {
    ("diabetes", "dizziness"),
    ("diabetes", "fainting"),
    ("heartDisease", "dizziness"),
    ("highBP", "headache"),
}


def _conditions(profile):
    medical = (profile or {}).get("medical") or {}
    return {k for k, v in medical.items() if v not in (None, False, "")}


def evaluate(symptom, profile=None, now=None):
    """Return {redFlag, riskLevel, reasons[], rulesVersion, rulesStatus} for one symptom.

    `symptom` uses canonical fields: symptomType, severity (0-10), onset, startedAt, endedAt.
    """
    now = now or timeutil.utcnow()
    stype = symptom.get("symptomType")
    severity = symptom.get("severity") or 0
    reasons = []

    if stype in RED_FLAG_SYMPTOMS:
        reasons.append(f"red_flag_symptom:{stype}")
    if severity >= SEVERITY_THRESHOLD:
        reasons.append("very_high_severity")
    started = timeutil.as_utc(symptom.get("startedAt"))
    if (stype == "fever" and started and not symptom.get("endedAt")
            and now - started > timedelta(days=FEVER_MAX_DAYS)):
        reasons.append("prolonged_fever")
    if stype == "headache" and symptom.get("onset") == "sudden" and severity >= SUDDEN_HEADACHE_SEVERITY:
        reasons.append("sudden_severe_headache")
    for condition in sorted(_conditions(profile)):
        if (condition, stype) in CONDITION_COMBINATIONS:
            reasons.append(f"condition_combination:{condition}+{stype}")

    return {
        "redFlag": bool(reasons),
        "riskLevel": "high" if reasons else "unknown",
        "reasons": reasons,
        "rulesVersion": RULES_VERSION,
        "rulesStatus": RULES_STATUS,
    }
