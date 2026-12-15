import json

import firebase_admin
from firebase_admin import credentials, firestore

from doctor_me import config

_db = None


def _credentials_source():
    """The key as a dict (FIREBASE_SERVICE_ACCOUNT_JSON) or a file path."""
    if config.FIREBASE_SERVICE_ACCOUNT_JSON:
        return json.loads(config.FIREBASE_SERVICE_ACCOUNT_JSON)
    return config.FIREBASE_CREDENTIALS


def get_app():
    """Initialise the Firebase Admin app on first use and return it."""
    if not firebase_admin._apps:
        return firebase_admin.initialize_app(credentials.Certificate(_credentials_source()))
    return firebase_admin.get_app()


def get_db():
    """Return the shared Firestore client, initialising Firebase on first use."""
    global _db
    if _db is None:
        get_app()
        _db = firestore.client()
    return _db
