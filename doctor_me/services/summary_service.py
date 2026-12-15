from collections import Counter

from doctor_me.core import catalog, timeutil
from doctor_me.repositories import daily_report_repository, profile_repository


def get_filtered_reports(user_id: str, period: str):
    """Reports in the period, one per local date, normalised from legacy and
    canonical documents. Accepts period keys (last_7_days ...) and the legacy
    week/month/year values."""
    period = catalog.normalize_period(period, default="last_30_days")
    tz_name = profile_repository.get_timezone(user_id)
    start, end = timeutil.period_range(period, tz_name)
    return daily_report_repository.list_reports(user_id, start.isoformat(), end.isoformat())

def calculate_summary(reports):
    if not reports:
        return {
            "avgMood": None,
            "avgWaterIntake": 0,
            "avgSleepDuration": 0,
            "avgStepCount": 0,
            "avgStressLevel": None,
            "avgProductivity": None
        }

    def most_common(lst):
        return Counter(lst).most_common(1)[0][0]

    avgMood = most_common([r.get('mood', 'N/A') for r in reports])
    avgWaterIntake = sum(float(r.get('waterIntake') or 0) for r in reports) / len(reports)
    # Canonical field is sleepDurationHours; 'sleepDuration' is the old name.
    avgSleepDuration = sum(float(r.get('sleepDurationHours', r.get('sleepDuration')) or 0) for r in reports) / len(reports)
    avgStepCount = sum(int(r.get('steps') or 0) for r in reports) / len(reports)

    avgStressLevel = most_common([r.get('overallStressLevel', 'N/A') for r in reports])
    avgProductivity = most_common([r.get('overallProductivity', 'N/A') for r in reports])

    return {
        "avgMood": avgMood,
        "avgWaterIntake": round(avgWaterIntake, 1),
        "avgSleepDuration": round(avgSleepDuration, 1),
        "avgStepCount": int(avgStepCount),
        "avgStressLevel": avgStressLevel,
        "avgProductivity": avgProductivity
    }
