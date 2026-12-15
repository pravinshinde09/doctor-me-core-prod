"""Parse, schema-check and ground an AI analysis response (FutureImplementation.md §20).

validate(raw_text, context) -> (response_dict | None, issues[])
  * None means unusable (unparseable / schema invalid / nothing grounded left):
    the caller retries once, then uses the deterministic fallback.
  * Grounding removes, never invents: unknown patternIds, contributors whose
    factor is not in the trigger catalog, observations quoting numbers that are
    not in the context. The pattern *strength* is never taken from the AI.
  * Last, codes and ISO dates left in the texts are put into words (plain_text), so
    the safety check sees exactly what the user will read.
"""
import json
import re
from typing import List, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from doctor_me.core import timeutil
from doctor_me.services import plain_text, red_flag_gate, trigger_service
from doctor_me.services.health_context_builder import pattern_ids

SCHEMA_VERSION = "1.0"
Basis = Literal["today_data", "user_pattern", "general_knowledge"]
Category = Literal["hydration", "sleep", "nutrition", "activity", "stress", "screen_time",
                   "routine", "medical_attention", "other"]


class _Lenient(BaseModel):
    # Extra keys (e.g. an AI-invented "confidence" or "strength") are dropped.
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class Observation(_Lenient):
    fact: str = Field(min_length=1, max_length=200)
    source: str = Field(default="", max_length=60)


class Contributor(_Lenient):
    factor: str = Field(min_length=1, max_length=60)
    basis: List[Basis] = Field(default_factory=list, max_length=3)
    patternIds: List[str] = Field(default_factory=list, max_length=5)
    explanation: str = Field(min_length=1, max_length=300)


class Recommendation(_Lenient):
    category: Category = "other"
    text: str = Field(min_length=1, max_length=200)


class AnalysisResponse(_Lenient):
    schemaVersion: str = SCHEMA_VERSION
    locale: Literal["en", "hi"] = "en"
    summary: str = Field(min_length=1, max_length=400)
    observations: List[Observation] = Field(default_factory=list, max_length=6)
    possibleContributors: List[Contributor] = Field(default_factory=list, max_length=5)
    recommendations: List[Recommendation] = Field(default_factory=list, max_length=5)
    dataGaps: List[str] = Field(default_factory=list, max_length=5)
    riskLevel: Literal["low", "moderate", "high"]
    needsMedicalAttention: bool
    medicalSafetyMessage: str = Field(default="", max_length=300)


# ---------------- parsing ----------------
def parse_json(text):
    """Strict JSON, else one repair: strip code fences / take the outermost {...}."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    cleaned = text.replace("```json", "").replace("```", "")
    match = re.search(r"\{[\s\S]*\}", cleaned)
    if match:
        try:
            return json.loads(match.group())
        except ValueError:
            return None
    return None


# ---------------- grounding ----------------
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_ISO_DATE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")


def context_numbers(obj, out=None):
    out = set() if out is None else out
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        out.add(round(float(obj), 1))
    elif isinstance(obj, dict):
        for v in obj.values():
            context_numbers(v, out)
    elif isinstance(obj, list):
        for v in obj:
            context_numbers(v, out)
    return out


def context_dates(context):
    """The days the context describes; quoting one of them is not an invented number."""
    return {d["date"] for d in [context["today"], *context.get("relevantHistory", [])] if d.get("date")}


def _numbers_grounded(text, allowed, dates=()):
    text = _ISO_DATE.sub(lambda m: " " if m.group() in dates else m.group(), timeutil.ascii_digits(text))
    found = [round(float(n), 1) for n in _NUMBER.findall(text.replace(",", ""))]
    return all(n in allowed for n in found)


def validate(raw_text, context):
    issues = []
    data = parse_json(raw_text)
    if not isinstance(data, dict):
        return None, ["unparseable_json"]
    try:
        resp = AnalysisResponse.model_validate(data)
    except ValidationError as e:
        return None, [f"schema:{'.'.join(map(str, err['loc']))}:{err['type']}" for err in e.errors()]

    known_patterns = pattern_ids(context)
    # Context values plus the documented rule thresholds (e.g. "< 6 h" in factor names).
    allowed_numbers = context_numbers(context) | context_numbers(dict(trigger_service.THRESHOLDS)) | {
        round(float(n), 1) for n in (red_flag_gate.SEVERITY_THRESHOLD, red_flag_gate.FEVER_MAX_DAYS,
                                     red_flag_gate.SUDDEN_HEADACHE_SEVERITY)}

    known_dates = context_dates(context)
    observations = []
    for o in resp.observations:
        if _numbers_grounded(o.fact, allowed_numbers, known_dates):
            observations.append(o)
        else:
            issues.append("observation_number_not_in_context")

    contributors = []
    for c in resp.possibleContributors:
        if c.factor not in trigger_service.TRIGGERS:
            issues.append(f"unknown_factor:{c.factor}")
            continue
        valid_ids = [p for p in c.patternIds if p in known_patterns]
        if len(valid_ids) != len(c.patternIds):
            issues.append("unknown_pattern_id")
        basis = [b for b in dict.fromkeys(c.basis) if b != "user_pattern" or valid_ids]
        if not basis:
            basis = ["today_data"] if c.factor in context["today"].get("factors", []) else ["general_knowledge"]
        contributors.append(c.model_copy(update={"patternIds": valid_ids, "basis": basis}))

    resp = resp.model_copy(update={
        "schemaVersion": SCHEMA_VERSION,
        "locale": context.get("locale", "en"),
        "observations": observations,
        "possibleContributors": contributors,
    })
    return plain_text.clean_response(resp.model_dump(), resp.locale), issues
