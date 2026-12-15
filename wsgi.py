"""WSGI entry point.

Production:  gunicorn wsgi:app
Local:       python wsgi.py          (Flask development server)
"""
import logging

from doctor_me import config, create_app

app = create_app()

if __name__ == "__main__":
    if not config.IS_DEVELOPMENT:
        logging.getLogger(__name__).warning(
            "Running Flask's development server with APP_ENV=%s. "
            "Use a production WSGI server (gunicorn/waitress) for deployments.", config.APP_ENV)
    app.run(host=config.HOST, port=config.PORT, debug=config.DEBUG)
