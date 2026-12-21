# Doctor-me core

Flask API for the Doctor-me health tracker: chat, meals, symptoms/hydration/activity
logging, pattern detection and AI health analysis. Data lives in Firebase (Auth + Firestore);
AI calls go to OpenRouter.

## Run locally

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements-dev.txt
copy .env.example .env            # then fill in OPENROUTER_API_KEY
# put the Firebase service-account key at ./serviceAccountKey.json (never commit it)
python wsgi.py                    # http://127.0.0.1:5000  (or: flask --app wsgi run)
python -m pytest -q               # tests use fakes; no secrets needed
```

## Project structure

```
doctor-me-core/
├── wsgi.py                  # entry point: app = create_app()  (gunicorn wsgi:app)
├── doctor_me/               # the application package
│   ├── __init__.py          # create_app() application factory
│   ├── config.py            # settings from environment variables, validated at startup
│   ├── api/                 # HTTP layer: thin Flask blueprints (parse → service → JSON)
│   │   ├── system.py        #   /healthz /readyz /openapi.json
│   │   ├── chat.py          #   /chat
│   │   ├── reports.py       #   /analyze (daily note), /summary
│   │   ├── meals.py         #   /api/detect-food, /api/add-meal, /api/meal-summary
│   │   ├── health.py        #   /api/health/*
│   │   └── account.py       #   /api/account/*
│   ├── core/                # cross-cutting: auth, errors, logging/request IDs,
│   │                        #   rate limiting, catalog (shared vocabulary), time helpers
│   ├── services/            # business logic (no Flask request objects)
│   ├── repositories/        # Firestore data access
│   ├── schemas/             # Pydantic request models
│   ├── integrations/        # external systems: Firebase, OpenRouter (LLM client)
│   ├── prompts/             # versioned AI prompts
│   └── cli/                 # offline terminal tools (pandas/scikit-learn; not used by the API)
├── migrations/              # one-off Firestore data migrations  (python -m migrations.run)
├── maintenance/             # retention clean-up cron job       (python -m maintenance.purge)
├── evals/                   # offline AI evaluation harness     (python -m evals.run_eval)
├── tests/                   # pytest suite (in-memory Firestore, no network)
└── docs/openapi.json        # API contract, served at /openapi.json
```

Dependencies point one way: `api → services → repositories / integrations`, with
`core` usable from every layer. Routes stay thin; business rules live in services
so they can be tested and reused by the CLI, migrations and evals.

Dependency files: `requirements.txt` (production API), `requirements-cli.txt`
(adds pandas/scikit-learn for `doctor_me/cli`), `requirements-dev.txt` (adds test and lint tools).

## Continuous integration

GitHub Actions runs compilation, Ruff linting, the full pytest suite, and a
Python dependency security audit on pushes and pull requests.

## Deploy to Render

The repo has a `Dockerfile` (gunicorn) and a `render.yaml` blueprint.

1. Render dashboard → **New → Blueprint** → select this repo.
   (Or an existing **Web Service** with runtime **Docker**; then set
   **Health Check Path** to `/healthz` under Settings.)
2. Set environment variables:

   | Variable | Required | Value |
   |---|---|---|
   | `OPENROUTER_API_KEY` | yes | OpenRouter API key |
   | `FIREBASE_SERVICE_ACCOUNT_JSON` | yes | Full contents of the Firebase service-account key file |
   | `APP_ENV` | yes | `production` |
   | `ALLOWED_ORIGINS` | web only | Comma-separated browser origins, e.g. `https://app.example.com` |
   | `WEB_CONCURRENCY` | no | Gunicorn workers (default 1) |
   | `REDIS_URL` | no | Redis for rate-limit counters; the blueprint creates a free Render Key Value and sets it |

   Other optional settings (models, timeouts, limits) are listed in `.env.example`.
3. Deploy, then check `https://<service>.onrender.com/healthz` → `{"status":"ok"}`
   for liveness and `/readyz` for Firebase/Firestore readiness.

The startup log shows `Firebase is not configured (...)` if the key is missing or invalid.
Startup rejects invalid environment values (including non-positive limits/timeouts,
invalid `PORT`, unsupported `APP_ENV`, malformed `LLM_URL`, and non-origin entries
in `ALLOWED_ORIGINS`). The API requires `LLM_API_KEY` or `OPENROUTER_API_KEY`;
Firebase remains a readiness-checked dependency so liveness can start independently.

AI endpoints use per-user rate limits, counted in Redis when `REDIS_URL` is set
and in Firestore otherwise (Firestore is also the automatic fallback if Redis
errors or times out; `/readyz` reports `"redis": "ok"` or `"unavailable"` without
failing readiness). With Redis, the chat's health context (7 days of data and
patterns) is also cached per user for `CHAT_CONTEXT_CACHE_SECONDS` (default
120): any successful backend write by the user clears it, while AI consent and
the profile are always read fresh. Nutrition estimates for the same food, quantity
and unit are reused for `NUTRITION_CACHE_SECONDS` (default 7 days), shared by all
users; only a hash of the food text and the nutrients are stored. Each user's timezone
(`TIMEZONE_CACHE_SECONDS`, default 300) and the Firebase revoked/disabled check
(`AUTH_REVOCATION_CACHE_SECONDS`, default 300) are also reused from Redis, so a
revoked session or disabled account is refused within that time. Defaults are 20 chat
requests, 10 meal requests, 5 image requests and 3 daily notes (`/analyze`) per 60 seconds. Configure
`AI_RATE_LIMIT_WINDOW_SECONDS`, `AI_RATE_LIMIT_CHAT`, `AI_RATE_LIMIT_MEAL`,
`AI_RATE_LIMIT_IMAGE`, and `AI_RATE_LIMIT_NOTE` when needed. Responses include an `X-Request-ID` header
for troubleshooting; request logs are emitted as JSON with latency and status.

The deployed Render cron job runs `python -m maintenance.purge --apply` daily
at 03:00 UTC. Locally, run `python -m maintenance.purge` for a read-only
preview or `python -m maintenance.purge --apply` to delete expired records.

AI performance logs include per-call and overall request latency with the same
request ID. Chat history sent to the model is capped at 6,000 characters, keeping
the newest turns. `LLM_CHAT_MODEL` and `LLM_MEAL_MODEL` can be set independently
from `LLM_MODEL`; use synthetic evaluation and observed latency before changing
production models. Food image detection estimates food and nutrition in one call
when the response is complete, and falls back to a nutrition call if not.

## Secrets

`.env` and `serviceAccountKey.json` are git-ignored and excluded from the Docker image.
If a key is ever committed, rotate it in Firebase Console → Project settings → Service accounts.
