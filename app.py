"""Entry point for the Hyperlocal Service Booking Flask application."""

from flask import Flask
from flask_socketio import SocketIO

from config import Config
from database import init_app as init_database_app
from database import init_db
from routes.auth import auth_bp
from routes.availability import availability_bp
from routes.bookings import bookings_bp
from routes.chat import chat_bp, register_socketio_events
from routes.services import services_bp


socketio = SocketIO()


def create_app(config_class=Config):
    """Build and configure the Flask application."""
    app = Flask(__name__)
    app.config.from_object(config_class)

    if app.config.get("APP_ENV") == "production":
        if not app.config.get("SECRET_KEY"):
            raise RuntimeError("Set SECRET_KEY in the production environment before starting the app.")
        if app.config.get("DATABASE_BACKEND", "sqlite") != "postgresql":
            raise RuntimeError("Set DATABASE_URL to a PostgreSQL connection URL in production.")
        # Production protections are enforced even if an environment override
        # or custom config class attempts to enable development settings.
        app.config.update(DEBUG=False, SESSION_COOKIE_SECURE=True)

    # Only create local data directories for SQLite development. Production
    # requires PostgreSQL above and must never initialize or touch SQLite.
    if app.config.get("DATABASE_BACKEND", "sqlite") == "sqlite":
        app.config["INSTANCE_DIR"].mkdir(parents=True, exist_ok=True)
        app.config["DATABASE_PATH"].parent.mkdir(parents=True, exist_ok=True)

    init_database_app(app)
    socketio.init_app(app, async_mode=app.config["SOCKETIO_ASYNC_MODE"])
    register_socketio_events(socketio)
    app.register_blueprint(auth_bp)
    app.register_blueprint(availability_bp)
    app.register_blueprint(bookings_bp)
    app.register_blueprint(chat_bp)
    app.register_blueprint(services_bp)

    @app.get("/")
    def home():
        """Show the service introduction and authentication entry points."""
        from flask import render_template, session

        return render_template("home.html", account=session.get("account"))

    with app.app_context():
        init_db()

    return app


app = create_app()


if __name__ == "__main__":
    if app.config["APP_ENV"] == "production":
        raise RuntimeError("Run production with the Gunicorn command in DEPLOYMENT.md.")
    socketio.run(app, debug=app.config["DEBUG"])

