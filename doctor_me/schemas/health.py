"""Request schemas for /api/health/* (Pydantic v2). Unknown fields are rejected."""
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from doctor_me.core import catalog

SymptomType = Literal[catalog.SYMPTOM_TYPES]  # type: ignore[valid-type]
Onset = Literal[catalog.ONSETS]  # type: ignore[valid-type]
Source = Literal[catalog.SYMPTOM_SOURCES]  # type: ignore[valid-type]
DurationBucket = Literal[tuple(catalog.DURATION_BUCKETS)]  # type: ignore[valid-type]
ActivityType = Literal[catalog.ACTIVITY_TYPES + (catalog.NO_ACTIVITY,)]  # type: ignore[valid-type]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SymptomIn(_Strict):
    symptomType: SymptomType
    severity: Optional[int] = Field(default=None, ge=0, le=10)
    # Chatbot sends words; mapped to the approved 0-10 scale.
    severityWord: Optional[Literal[tuple(catalog.SEVERITY_WORDS)]] = None  # type: ignore[valid-type]
    onset: Optional[Onset] = None
    durationBucket: Optional[DurationBucket] = None
    startedAt: Optional[datetime] = None
    notes: str = Field(default="", max_length=500)
    source: Source = "manual"

    @model_validator(mode="after")
    def _severity(self):
        if self.severity is None and self.severityWord is not None:
            self.severity = catalog.SEVERITY_WORDS[self.severityWord]
        if self.severity is None:
            raise ValueError("severity (0-10) or severityWord is required")
        return self


class SymptomPatch(_Strict):
    ended: Optional[bool] = None
    severity: Optional[int] = Field(default=None, ge=0, le=10)
    notes: Optional[str] = Field(default=None, max_length=500)


class HydrationIn(_Strict):
    amountMl: int = Field(ge=1, le=5000)
    loggedAt: Optional[datetime] = None


class ActivityIn(_Strict):
    activityType: ActivityType
    minutes: int = Field(ge=0, le=600)
    loggedAt: Optional[datetime] = None

    @model_validator(mode="after")
    def _none_means_zero(self):
        # "none" is the explicit "no exercise today" check-in: exactly 0 minutes.
        if (self.activityType == catalog.NO_ACTIVITY) != (self.minutes == 0):
            raise ValueError('minutes must be 0 for "none" and 1-600 otherwise')
        return self


class DateQuery(_Strict):
    date: Optional[str] = None

    @field_validator("date")
    @classmethod
    def _iso(cls, v):
        if v is None:
            return v
        try:
            datetime.strptime(v, "%Y-%m-%d")
        except ValueError:
            raise ValueError("date must be YYYY-MM-DD")
        return v
