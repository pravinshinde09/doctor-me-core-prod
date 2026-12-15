"""Deterministic insight used when the AI is unavailable or its answer is unusable
or unsafe (FutureImplementation.md §20). Same shape as a validated AI response.

Only facts from the context: observed values, today's factors, and counts from
the user's own active patterns. Contributors are listed ONLY when backed by a
pattern for the current symptom whose trigger is present today.
"""
from doctor_me.services.ai_response_validator import SCHEMA_VERSION
from doctor_me.services.labels_text import SAFETY_MESSAGE, TEMPLATES, TIPS, label
from doctor_me.services.safety_validator import rule_risk

MAX_FACTOR_OBSERVATIONS = 3
MAX_RECOMMENDATIONS = 3


def _mid(text, locale):
    """Lower-case the first letter in English mid-sentence (matches the app's wording)."""
    return text[:1].lower() + text[1:] if locale == "en" and text else text


def _num(v):
    return str(int(v)) if float(v).is_integer() else str(v)


def build(context, red_flag=None):
    locale = context.get("locale", "en")
    t = TEMPLATES[locale]
    today = context["today"]
    symptoms = today.get("currentSymptoms", [])
    symptom_types = {s["type"] for s in symptoms}

    names = ", ".join(label(s["type"], locale) for s in symptoms)
    summary = t["summary_symptom"].format(symptoms=names) if symptoms else t["summary_none"]

    observations = []
    if "sleepHours" in today:
        observations.append({"fact": t["obs_sleep"].format(hours=_num(today["sleepHours"])), "source": "today.sleep"})
    if "waterMl" in today:
        observations.append({"fact": t["obs_water"].format(ml=_num(today["waterMl"])), "source": "today.hydration"})
    if "exerciseMinutes" in today:
        observations.append({"fact": t["obs_exercise"].format(minutes=_num(today["exerciseMinutes"])),
                             "source": "today.activity"})
    for factor in today.get("factors", [])[:MAX_FACTOR_OBSERVATIONS]:
        observations.append({"fact": t["today_factor"].format(trigger=label(f"trigger_{factor}", locale)),
                             "source": "today.factors"})

    contributors = []
    for p in context["relevantPatterns"]:
        if p["symptom"] in symptom_types and p["trigger"] in today.get("factors", []):
            contributors.append({
                "factor": p["trigger"],
                "basis": ["today_data", "user_pattern"],
                "patternIds": [p["patternId"]],
                "explanation": t["pattern"].format(
                    symptom=label(p["symptom"], locale), trigger=_mid(label(f"trigger_{p['trigger']}", locale), locale),
                    a=p["daysWithTriggerAndSymptom"], n=p["daysWithTrigger"]),
            })

    risk, attention = rule_risk(context, red_flag)
    recommendations = []
    if attention:
        recommendations.append({"category": "medical_attention", "text": t["seek_care"]})
    tip_factors = [c["factor"] for c in contributors] + [f for f in today.get("factors", []) if f in TIPS]
    for factor in dict.fromkeys(tip_factors):
        if len(recommendations) >= MAX_RECOMMENDATIONS:
            break
        category, en, hi = TIPS[factor]
        recommendations.append({"category": category, "text": en if locale == "en" else hi})

    return {
        "schemaVersion": SCHEMA_VERSION,
        "locale": locale,
        "summary": summary,
        "observations": observations[:6],
        "possibleContributors": contributors[:5],
        "recommendations": recommendations,
        "dataGaps": [t["gap"][g] for g in context.get("dataGaps", []) if g in t["gap"]][:5],
        "riskLevel": risk,
        "needsMedicalAttention": attention,
        "medicalSafetyMessage": SAFETY_MESSAGE[locale],
    }
