import os
from urllib.parse import urlsplit

from dotenv import load_dotenv

# Repository root (holds .env, docs/ and the local serviceAccountKey.json).
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

load_dotenv(os.path.join(PROJECT_ROOT, ".env"))


def _int_env(name, default, minimum=1, maximum=None):
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum} to {maximum}" if maximum is not None else f"at least {minimum}"
        raise ValueError(f"{name} must be {bounds}")
    return value


def _validate_url(name, value):
    parsed = urlsplit(value)
    try:
        valid_port = parsed.port is None or 1 <= parsed.port <= 65535
    except ValueError:
        valid_port = False
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or not valid_port
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError(f"{name} must be an absolute HTTP(S) URL without credentials or query parameters")


def _validate_origin(origin):
    parsed = urlsplit(origin)
    try:
        valid_port = parsed.port is None or 1 <= parsed.port <= 65535
    except ValueError:
        valid_port = False
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or not valid_port
            or parsed.username or parsed.password or parsed.path
            or parsed.query or parsed.fragment):
        raise ValueError(f"ALLOWED_ORIGINS entries must be HTTP(S) origins: {origin!r}")

# ================= ENVIRONMENT =================
# APP_ENV=development enables Flask debug mode and local CORS origins.
# Unset defaults to production; other values are rejected.
APP_ENV = os.getenv("APP_ENV", "production").strip().lower()
if APP_ENV not in ("development", "production"):
    raise ValueError("APP_ENV must be 'development' or 'production'")
IS_DEVELOPMENT = APP_ENV == "development"
DEBUG = IS_DEVELOPMENT

HOST = os.getenv("HOST", "127.0.0.1" if IS_DEVELOPMENT else "0.0.0.0").strip()
if not HOST.strip():
    raise ValueError("HOST must not be empty")
PORT = _int_env("PORT", 5000, minimum=1, maximum=65535)

# ================= CORS =================
# Browsers only (Flutter web). Mobile apps are not affected by CORS.
# Comma-separated list of exact origins, e.g. "https://app.example.com".
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
for _origin in ALLOWED_ORIGINS:
    _validate_origin(_origin)

# ================= REQUEST SIZE =================
# Largest request body accepted, in bytes; bigger ones get 413 before they are read.
# The largest legitimate body is a meal photo: up to 2 MB of base64 plus JSON.
MAX_REQUEST_BYTES = _int_env("MAX_REQUEST_BYTES", 3 * 1024 * 1024, minimum=1024)

# Flutter web dev server runs on a random localhost port.
DEV_ORIGIN_PATTERNS = [r"^http://localhost(:\d+)?$", r"^http://127\.0\.0\.1(:\d+)?$"]


def firebase_credentials_problem():
    """Why Firebase credentials are unusable, or None if they look fine."""
    if FIREBASE_SERVICE_ACCOUNT_JSON:
        import json
        try:
            json.loads(FIREBASE_SERVICE_ACCOUNT_JSON)
        except ValueError:
            return "FIREBASE_SERVICE_ACCOUNT_JSON is not valid JSON"
        return None
    if not os.path.isfile(FIREBASE_CREDENTIALS):
        return (f"no Firebase credentials: set FIREBASE_SERVICE_ACCOUNT_JSON "
                f"or provide a key file at {FIREBASE_CREDENTIALS}")
    return None


def cors_origins():
    return ALLOWED_ORIGINS + (DEV_ORIGIN_PATTERNS if IS_DEVELOPMENT else [])


# ================= AUTH =================
# Also reject tokens of users whose sessions were revoked (e.g. password
# change, account disabled). Costs one extra Firebase lookup per request.
_auth_check_revoked = os.getenv("AUTH_CHECK_REVOKED", "true").strip().lower()
if _auth_check_revoked not in ("true", "false"):
    raise ValueError("AUTH_CHECK_REVOKED must be 'true' or 'false'")
AUTH_CHECK_REVOKED = _auth_check_revoked == "true"
# With Redis, the user record that check needs (disabled flag, tokens-valid-after
# time) is reused for this many seconds instead of being fetched on every request.
# A revocation or disabled account then takes effect within this time; without the
# check at all, a token stays valid until it expires (up to 1 h). 0 = no caching.
AUTH_REVOCATION_CACHE_SECONDS = _int_env("AUTH_REVOCATION_CACHE_SECONDS", 300, minimum=0, maximum=3600)


# ================= FIREBASE =================
# Service-account key. Never commit it. Two ways to supply it:
#  1. FIREBASE_SERVICE_ACCOUNT_JSON = the whole key file's JSON (e.g. a Render env var), or
#  2. GOOGLE_APPLICATION_CREDENTIALS = path to the key file (e.g. a Render secret
#     file at /etc/secrets/serviceAccountKey.json). Defaults to ./serviceAccountKey.json.
FIREBASE_SERVICE_ACCOUNT_JSON = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
FIREBASE_CREDENTIALS = os.getenv(
    "GOOGLE_APPLICATION_CREDENTIALS",
    os.path.join(PROJECT_ROOT, "serviceAccountKey.json"),
)


# ================= AI (FutureImplementation.md §17, §23) =================
# One provider (OpenRouter) called directly; models are configuration.
LLM_API_KEY = os.getenv("LLM_API_KEY") or os.getenv("OPENROUTER_API_KEY")
LLM_URL = os.getenv("LLM_URL", "https://openrouter.ai/api/v1/chat/completions")
_validate_url("LLM_URL", LLM_URL)
# Defaults are free-tier OpenRouter models (the current key has no credits).
# Nemotron 3.5 Super VL accepts text and images, so one model covers chat, food
# photos and analysis. (The previous default, minimax/minimax-m3.1-flash:free,
# was withdrawn on 2026-10-22 and returned 404, so every call first failed on
# it.) Free models are rate-limited (50 requests/day on a free account), are
# often "rate-limited upstream" and can be withdrawn, so every request also
# lists LLM_FALLBACK_MODELS (image-capable) that OpenRouter tries in order.
# Override via .env, e.g. LLM_MODEL=openai/gpt-4o-mini and
# LLM_FALLBACK_MODELS= (empty) to disable fallbacks.
DEFAULT_FREE_MODEL = "nvidia/nemotron-3.5-super-vl:free"
LLM_MODEL = os.getenv("LLM_MODEL", DEFAULT_FREE_MODEL)
LLM_CHAT_MODEL = os.getenv("LLM_CHAT_MODEL") or LLM_MODEL
LLM_MEAL_MODEL = os.getenv("LLM_MEAL_MODEL") or LLM_MODEL
LLM_VISION_MODEL = os.getenv("LLM_VISION_MODEL", DEFAULT_FREE_MODEL)
LLM_ANALYSIS_MODEL = os.getenv("LLM_ANALYSIS_MODEL") or LLM_MODEL
# Reasoning ("thinking") models (incl. the default) spend most of their time and
# tokens thinking before they answer. "none" turns it off, "low" keeps it short;
# empty = provider default. Ignored by models without reasoning.
#   LLM_REASONING_EFFORT        the AI health analysis (long, strictly validated JSON)
#   LLM_QUICK_REASONING_EFFORT  chat, meal nutrition and food photos
# Measured with the default model (2026-12-04): "none" made short answers ~2.5x
# faster; for the analysis, "low" spent the whole 3,000-token budget thinking, so
# the first attempt was rejected and retried (~60 s), while "none" passed
# validation first time (~6 s). The validator, retry and fallback still apply.
_REASONING_EFFORTS = ("", "none", "low", "medium", "high")
LLM_REASONING_EFFORT = os.getenv("LLM_REASONING_EFFORT", "none").strip().lower()
LLM_QUICK_REASONING_EFFORT = os.getenv("LLM_QUICK_REASONING_EFFORT", "none").strip().lower()
for _name, _effort in (("LLM_REASONING_EFFORT", LLM_REASONING_EFFORT),
                       ("LLM_QUICK_REASONING_EFFORT", LLM_QUICK_REASONING_EFFORT)):
    if _effort not in _REASONING_EFFORTS:
        raise ValueError(f"{_name} must be empty, 'none', 'low', 'medium', or 'high'")
LLM_FALLBACK_MODELS = [m.strip() for m in os.getenv(
    "LLM_FALLBACK_MODELS", "google/gemma-4-31b-it:free"
).split(",") if m.strip()]
LLM_TIMEOUT = _int_env("LLM_TIMEOUT", 60)
# LLM_TIMEOUT is the longest wait for the next piece of data, so a slow stream
# (or one kept open with keep-alive comments) could otherwise run without end.
# This caps a streamed chat reply as a whole, from sending the request.
LLM_STREAM_MAX_SECONDS = _int_env("LLM_STREAM_MAX_SECONDS", 90)
ANALYSIS_TIMEOUT = _int_env("ANALYSIS_TIMEOUT", 40)
ANALYSIS_DAILY_LIMIT = _int_env("ANALYSIS_DAILY_LIMIT", 10)
AI_RATE_LIMIT_WINDOW_SECONDS = _int_env("AI_RATE_LIMIT_WINDOW_SECONDS", 60)
AI_RATE_LIMIT_CHAT = _int_env("AI_RATE_LIMIT_CHAT", 20)
AI_RATE_LIMIT_MEAL = _int_env("AI_RATE_LIMIT_MEAL", 10)
AI_RATE_LIMIT_IMAGE = _int_env("AI_RATE_LIMIT_IMAGE", 5)
# Daily note (/analyze): one request can make several AI calls (one per meal).
AI_RATE_LIMIT_NOTE = _int_env("AI_RATE_LIMIT_NOTE", 3)

# ================= REDIS (optional) =================
# When set, AI rate-limit counters live in Redis (fast, self-expiring keys);
# when empty, or if Redis is unreachable, they fall back to Firestore.
# Format: redis://[:password@]host:6379/0, or rediss:// for TLS.
REDIS_URL = os.getenv("REDIS_URL", "").strip()
if REDIS_URL and not REDIS_URL.startswith(("redis://", "rediss://")):
    raise ValueError("REDIS_URL must start with redis:// or rediss://")
REDIS_TIMEOUT_SECONDS = float(os.getenv("REDIS_TIMEOUT_SECONDS", "0.5"))
if REDIS_TIMEOUT_SECONDS <= 0:
    raise ValueError("REDIS_TIMEOUT_SECONDS must be positive")
# How long a user's chat health context is reused (needs Redis). Backend writes
# clear it at once; app-side writes (daily reports, profile) show up within
# this time. 0 = no caching.
CHAT_CONTEXT_CACHE_SECONDS = _int_env("CHAT_CONTEXT_CACHE_SECONDS", 120, minimum=0, maximum=3600)
# How long the AI's nutrition estimate for the same food, quantity and unit is
# reused, for all users (needs Redis; no user data is stored). 0 = no caching.
NUTRITION_CACHE_SECONDS = _int_env("NUTRITION_CACHE_SECONDS", 7 * 86400, minimum=0, maximum=30 * 86400)
# How long a user's timezone (profiles/{uid}.timezone) is reused (needs Redis).
# The app writes the profile straight to Firestore, so a changed timezone is
# picked up within this time. 0 = no caching.
TIMEZONE_CACHE_SECONDS = _int_env("TIMEZONE_CACHE_SECONDS", 300, minimum=0, maximum=3600)

# ================= LEGACY DATA =================
# Set to true only after migrations 001 (daily reports) and 002 (meals) were
# applied in production and no app version still writes the old formats
# (`python -m migrations.run all` shows no writes). Then daily reports are read
# with a date-range query instead of the user's whole history, and the old
# per-meal-name collections are no longer queried.
_legacy_data_migrated = os.getenv("LEGACY_DATA_MIGRATED", "false").strip().lower()
if _legacy_data_migrated not in ("true", "false"):
    raise ValueError("LEGACY_DATA_MIGRATED must be 'true' or 'false'")
LEGACY_DATA_MIGRATED = _legacy_data_migrated == "true"
PROMPT_VERSION = "health_analysis_v3"   # v3: compares today with previous days and earlier analyses
CONSENT_VERSION = "2026-10-08"   # bump when the consent text changes

# ================= RETENTION (FutureImplementation.md §22, §27) =================
# PLACEHOLDER pending legal review (§43 Q9).
LOG_RETENTION_DAYS = _int_env("LOG_RETENTION_DAYS", 90)


def validate_config(require_ai_key=False):
    """Validate cross-setting requirements before the application starts."""
    if require_ai_key and not LLM_API_KEY:
        raise ValueError("LLM_API_KEY or OPENROUTER_API_KEY must be configured")
