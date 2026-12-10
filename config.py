"""Environment-based configuration for local and production use."""

import os
import secrets
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
APP_ENV = os.environ.get("APP_ENV", "development").strip().lower()


class Config:
    """Default Flask configuration."""

    APP_ENV = APP_ENV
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

