# Production image for Render (Docker runtime) or any container host.
FROM python:3.12.6-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    PORT=10000

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .

# Run as a non-root user.
RUN useradd --create-home appuser && chown -R appuser /app
USER appuser

EXPOSE 10000

# Render sets $PORT. LLM calls can take ~60s plus fallbacks, hence --timeout 120.
# Default to 1 worker with 16 threads (fits Render's 512 MB free plan). Requests
# mostly wait on the AI provider and Firestore, so threads are cheap; with 8, eight
# slow AI calls blocked every other request. Raise WEB_CONCURRENCY on bigger plans.
# Do not switch to gevent: Firestore's gRPC client does not work reliably with it.
CMD ["sh", "-c", "exec gunicorn wsgi:app --bind 0.0.0.0:${PORT} --workers ${WEB_CONCURRENCY:-1} --threads ${GUNICORN_THREADS:-16} --timeout 120 --access-logfile -"]
