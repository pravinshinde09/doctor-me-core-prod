"""HTTP layer: thin blueprints that parse requests, call services and shape responses."""


def register_blueprints(app):
    from doctor_me.api.account import account_bp
    from doctor_me.api.chat import chat_bp
    from doctor_me.api.health import health_bp
    from doctor_me.api.meals import meal_bp
    from doctor_me.api.reports import reports_bp
    from doctor_me.api.system import system_bp

    app.register_blueprint(system_bp)
    app.register_blueprint(chat_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(meal_bp, url_prefix="/api")
    app.register_blueprint(health_bp, url_prefix="/api/health")
    app.register_blueprint(account_bp, url_prefix="/api/account")
