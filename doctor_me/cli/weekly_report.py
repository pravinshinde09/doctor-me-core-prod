from doctor_me.integrations.llm_client import call_llm


def generate_weekly_report(df):
    if df is None or len(df) < 7:
        return (
            "Weekly report is not available yet. "
            "Please enter health data for at least 7 days."
        )

    last_7 = df.tail(7).to_dict(orient="records")

    prompt = f"""
You are a friendly health expert.

Rules:
- Simple language
- 3–4 short sentences
- 2 bullet points: Do’s and Don’ts
- Positive and supportive

Data:
{last_7}

Return ONLY the summary.
"""

    return call_llm(prompt, operation="weekly_report")


def generate_weekly_report_from_df(df):
    return generate_weekly_report(df)
