"""Environment-based configuration for local and production use."""

import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit


BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
APP_ENV = os.environ.get("APP_ENV", "development").strip().lower()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip() or None


def database_backend_for_url(database_url):
    """Select PostgreSQL when DATABASE_URL is a PostgreSQL URL; otherwise SQLite."""
    if not database_url:
        return "sqlite"

    scheme = urlsplit(database_url.strip()).scheme.lower()
    if scheme in {
        "postgres",
        "postgresql",
        "postgresql+psycopg",
        "postgresql+pg8000",
    }:
        return "postgresql"
    raise ValueError("DATABASE_URL must use a PostgreSQL URL scheme.")


DATABASE_BACKEND = database_backend_for_url(DATABASE_URL)


class Config:
    """Default Flask configuration."""

    APP_ENV = APP_ENV
    DATABASE_URL = DATABASE_URL
    DATABASE_BACKEND = DATABASE_BACKEND
    # A temporary random key keeps local development convenient. Production
    # startup is rejected unless SECRET_KEY is supplied by the environment.
    SECRET_KEY = os.environ.get("SECRET_KEY") or (
        None if APP_ENV == "production" else secrets.token_hex(32)
    )
    DEBUG = APP_ENV == "development" and os.environ.get("FLASK_DEBUG", "true").lower() == "true"
    INSTANCE_DIR = INSTANCE_DIR
    DATABASE_PATH = INSTANCE_DIR / "hyperlocal_service_booking.sqlite3"
    SOCKETIO_ASYNC_MODE = "threading"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = (
        APP_ENV == "production"
        or os.environ.get("COOKIE_SECURE", "false").lower() == "true"
    )

