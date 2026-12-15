"""Turn internal codes and ISO dates in AI-written text into words for the user.

    "On 2026-10-06 you recorded short_sleep"  ->  "On 6 October you recorded short sleep"

Dates become calendar dates, not "yesterday": a stored analysis is also read later.
Only codes containing "_" are touched, so ordinary words are never changed.
"""
import re
from datetime import date as Date

from doctor_me.core import catalog
from doctor_me.services import trigger_service
from doctor_me.services.labels_text import TEMPLATES, label

MONTHS = {
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"),
    "hi": ("जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर",
           "अक्टूबर", "नवंबर", "दिसंबर"),
}
_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_CODE = r"(?<![A-Za-z0-9_])[A-Za-z]+(?:_+[A-Za-z]+)+(?![A-Za-z0-9_])"
_CODES = re.compile(rf"([\"`])({_CODE})\1|({_CODE})")      # the code's own quotes go too
_SENTENCE_START = re.compile(r"(?:^|[.!?।]\s+)$")


def _date_words(match, locale):
    try:
        d = Date(*map(int, match.groups()))
    except ValueError:
        return match.group()
    return f"{d.day} {MONTHS[locale][d.month - 1]}"


def _name(code, locale):
    """Words for one code, as they read in the middle of a sentence."""
    if code in trigger_service.TRIGGERS:
        text = label(f"trigger_{code}", locale).split(" (")[0]       # without "(< 6 h)"
    elif code in catalog.SYMPTOM_TYPES:
        text = label(code, locale)
    elif code in TEMPLATES[locale]["gap"]:
        text = TEMPLATES[locale]["gap"][code].rstrip(".।")
    else:
        text = re.sub(r"_+", " ", code)
    return text[:1].lower() + text[1:]


def _code_words(match, locale):
    code = (match.group(2) or match.group(3)).lower()
    trigger, _, symptom = code.partition("__")
    if trigger in trigger_service.TRIGGERS and symptom in catalog.SYMPTOM_TYPES:      # a patternId
        return f"“{_name(trigger, locale)} – {_name(symptom, locale)}”"
    words = _name(code, locale)
    if _SENTENCE_START.search(match.string[:match.start()]):
        words = words[:1].upper() + words[1:]
    return words


def clean(text, locale):
    gap = TEMPLATES[locale]["gap"].get(text.strip().lower())
    if gap:
        return gap
    text = _ISO_DATE.sub(lambda m: _date_words(m, locale), text)
    return _CODES.sub(lambda m: _code_words(m, locale), text)


def clean_response(resp, locale):
    """A validated analysis response with every user-facing text cleaned; code fields
    (factor, patternIds, category, source) stay codes."""
    def each(items, key):
        return [{**item, key: clean(item[key], locale)} for item in items]

    return {**resp,
            "summary": clean(resp["summary"], locale),
            "observations": each(resp["observations"], "fact"),
            "possibleContributors": each(resp["possibleContributors"], "explanation"),
            "recommendations": each(resp["recommendations"], "text"),
            "dataGaps": [clean(g, locale) for g in resp["dataGaps"]]}
