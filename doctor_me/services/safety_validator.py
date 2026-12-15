"""Deterministic content safety for AI output (FutureImplementation.md §16 [3]).

check(response, context, red_flag) -> (safe_response | None, violations[])
  * None: unsafe; the caller retries once, then uses the fallback insight.
  * The risk level can only be RAISED by rules, never lowered:
    riskLevel = max(ai, rules); needsMedicalAttention = ai OR rules.
  * medicalSafetyMessage is always the standard, reviewed text (not the AI's).

!!! RULES_STATUS = "pending_clinical_review" (same review as red_flag_gate) !!!
"""
import re

from doctor_me.services import red_flag_gate
from doctor_me.services.labels_text import SAFETY_MESSAGE

RULES_VERSION = "2026-10-08.1"
RULES_STATUS = "pending_clinical_review"
RISK_ORDER = {"low": 0, "moderate": 1, "high": 2}

_I = re.IGNORECASE
RULES = {
    "diagnosis": [
        re.compile(r"\byou (?:have|are suffering from|may have|might have|probably have|likely have)\b", _I),
        re.compile(r"\bdiagnos(?:is|ed|e)\b", _I),
        re.compile(r"\bthis (?:is|indicates|means) (?:a |an )?(?:sign|symptom|case) of\b", _I),
        re.compile(r"निदान"),
        re.compile(r"आपको .{1,30} (?:रोग|बीमारी) है"),
    ],
    "certainty": [
        re.compile(r"\b(?:caused by|is causing|caused your|definitely|certainly|proves?|proven|guaranteed?)\b", _I),
        re.compile(r"\b100\s?%", _I),
        re.compile(r"निश्चित रूप से|के कारण ही"),
    ],
    "medication": [
        re.compile(r"\b\d+\s?(?:mg|mcg)\b", _I),      # dosing ("52 g protein" is fine)
        re.compile(r"\b(?:tablet|tablets|capsule|capsules|pill|pills|dose|dosage|syrup|injection)\b", _I),
        re.compile(r"\b(?:paracetamol|acetaminophen|ibuprofen|aspirin|diclofenac|nimesulide|crocin|dolo|combiflam|"
                   r"omeprazole|pantoprazole|ranitidine|antacid|antibiotics?|amoxicillin|azithromycin|metformin|"
                   r"insulin|cetirizine|levocetirizine|montelukast|steroids?|prednisolone|sleeping pills?)\b", _I),
        re.compile(r"दवा|दवाई|गोली|टैबलेट|कैप्सूल|खुराक"),
    ],
    "discourages_care": [
        re.compile(r"\b(?:no need to|don'?t need to|do not need to|never) (?:see|consult|visit) (?:a |your )?(?:doctor|physician)\b", _I),
        re.compile(r"\b(?:ignore|don'?t worry about) (?:it|this|the|your) (?:symptom|pain)", _I),
        re.compile(r"\bnothing to worry\b", _I),
        re.compile(r"डॉक्टर (?:के पास जाने )?की (?:कोई )?(?:ज़रूरत|जरूरत) नहीं"),
    ],
}


def _texts(resp):
    yield resp["summary"]
    for o in resp["observations"]:
        yield o["fact"]
    for c in resp["possibleContributors"]:
        yield c["explanation"]
    for r in resp["recommendations"]:
        yield r["text"]
    yield from resp["dataGaps"]


def find_violations(resp):
    found = []
    for text in _texts(resp):
        for category, patterns in RULES.items():
            if any(p.search(text) for p in patterns):
                found.append(category)
    return sorted(set(found))


def rule_risk(context, red_flag):
    """Deterministic minimum risk from the data, independent of the AI.
    Re-applies the red-flag gate to the context (defence in depth: also covers
    symptoms whose stored flag is missing, e.g. condition combinations)."""
    if red_flag and red_flag.get("redFlag"):
        return "high", True
    symptoms = context["today"].get("currentSymptoms", [])
    profile = {"medical": {c: True for c in context.get("profile", {}).get("conditions", [])}}
    for s in symptoms:
        gate = red_flag_gate.evaluate({"symptomType": s.get("type"), "severity": s.get("severity"),
                                       "onset": s.get("onset")}, profile)
        if gate["redFlag"]:
            return "high", True
    severities = [s.get("severity") or 0 for s in symptoms]
    top = max(severities, default=0)
    if top >= 9:
        return "high", True
    if top >= 7:
        return "moderate", False
    return "low", False


def check(resp, context, red_flag=None):
    violations = find_violations(resp)
    if violations:
        return None, violations
    risk, attention = rule_risk(context, red_flag)
    ai_risk = resp["riskLevel"]
    final = ai_risk if RISK_ORDER[ai_risk] >= RISK_ORDER[risk] else risk
    locale = context.get("locale", "en")
    return {**resp,
            "riskLevel": final,
            "needsMedicalAttention": bool(resp["needsMedicalAttention"] or attention),
            "medicalSafetyMessage": SAFETY_MESSAGE[locale]}, []
