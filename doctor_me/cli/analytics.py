"""Offline analytics for the CLI tools (pandas + scikit-learn).

Never imported by the API: these libraries cost ~200 MB of memory per worker.
Install with: pip install -r requirements-cli.txt
"""
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler

from doctor_me.services.daily_note_service import build_structured_summaries

ML_FEATURES = [
    "avg_mood",
    "avg_energy",
    "sleep_duration",
    "screen_time",
    "activity_minutes",
]


def preprocess_csv(df: pd.DataFrame) -> pd.DataFrame:
    num_cols = df.select_dtypes(include=["int64", "float64"]).columns
    df[num_cols] = df[num_cols].fillna(df[num_cols].median())

    text_cols = df.select_dtypes(include=["object"]).columns
    df[text_cols] = df[text_cols].fillna("Unknown")

    return df


def add_day_clusters(df):
    if df.empty:
        return df

    structured_features = df.apply(
        lambda row: pd.Series(build_structured_summaries(row.to_dict())),
        axis=1,
    )

    for column in structured_features.columns:
        df[column] = structured_features[column]

    if len(df) < 3:
        df["Day Type"] = "Insufficient Data"
        return df

    feature_matrix = df[ML_FEATURES].fillna(0).astype(float)
    X = StandardScaler().fit_transform(feature_matrix)
    kmeans = KMeans(n_clusters=3, random_state=42, n_init=10)

    df["Day Cluster"] = kmeans.fit_predict(X)

    df["Day Type"] = df["Day Cluster"].map(
        {
            0: "Balanced Day",
            1: "Low Energy / High Stress",
            2: "High Productivity",
        }
    )

    return df
