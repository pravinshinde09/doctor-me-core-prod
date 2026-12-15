import uuid
from datetime import datetime, timezone

from firebase_admin import firestore

from doctor_me.integrations.firebase import get_db

# Daily entries for the CLI tools (cli/daily_entry.py); not used by the API.
# Firestore: users/{uid}/daily_entries/{entryId}.


def save_daily_entry(user_id: str, data: dict):
    entry_id = str(uuid.uuid4())

    data["timestamp"] = datetime.now(timezone.utc).isoformat()

    ref = get_db().collection("users").document(user_id).collection("daily_entries").document(entry_id)
    ref.set(data)


def get_last_n_entries(user_id: str, n=7):
    ref = (
        get_db().collection("users")
        .document(user_id)
        .collection("daily_entries")
        .order_by("timestamp", direction=firestore.Query.DESCENDING)
        .limit(n)
    )

    return [doc.to_dict() for doc in ref.stream()][::-1]
