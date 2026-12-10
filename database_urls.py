"""Shared PostgreSQL URL preparation for Flask and Alembic."""

import ssl

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def prepare_database_url(database_url):
    """Return a SQLAlchemy URL and connection options for a configured driver.

    Bare PostgreSQL URLs keep the project's psycopg default. Explicit driver
    URLs are preserved. pg8000 uses a verified TLS context because it accepts
    ``ssl_context`` rather than libpq's ``sslmode`` connection option.
    """
    try:
        url = make_url(database_url)
    except ArgumentError:
        raise ValueError("DATABASE_URL must be a valid SQLAlchemy database URL.") from None
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")

    if url.drivername != "postgresql+pg8000":
        return url, {}

    query = dict(url.query)
    sslmode = query.pop("sslmode", None)
    if isinstance(sslmode, tuple):
        sslmode = sslmode[-1] if sslmode else None
    if sslmode and str(sslmode).lower() not in {"require", "verify-ca", "verify-full"}:
        raise ValueError("pg8000 database connections require verified TLS.")

    # These are libpq client options, not pg8000 DBAPI arguments. TLS is still
    # verified below; pg8000 does not expose a channel_binding connection flag.
    query.pop("channel_binding", None)
    url = url.set(query=query)
    return url, {"connect_args": {"ssl_context": ssl.create_default_context()}}
