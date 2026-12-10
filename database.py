"""Shared SQLAlchemy database connections with SQLite bootstrap support."""

import sqlite3
from pathlib import Path

from flask import current_app, g
from sqlalchemy import URL, create_engine, event, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from database_urls import prepare_database_url


class DatabaseRow:
    """Expose SQLAlchemy rows with the mapping and positional access used by the app."""

    def __init__(self, row):
        self._row = row

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._row[key]
        return self._row._mapping[key]

    def __iter__(self):
        return iter(tuple(self._row))

    def __len__(self):
        return len(self._row)

    def keys(self):
        return self._row._mapping.keys()


class DatabaseResult:
    """Small result adapter retaining the existing fetch/rowcount interface."""

    def __init__(self, result):
        self._result = result
        self.lastrowid = getattr(result, "lastrowid", None)
        self.rowcount = result.rowcount

    def fetchone(self):
        row = self._result.fetchone()
        return None if row is None else DatabaseRow(row)

    def fetchall(self):
        return [DatabaseRow(row) for row in self._result.fetchall()]

    def __iter__(self):
        for row in self._result:
            yield DatabaseRow(row)

    def first(self):
        return self.fetchone()

    def scalar(self):
        return self._result.scalar()


def _qmark_parameters(sql, parameters):
    """Translate DB-API question-mark binds to SQLAlchemy named binds.

    Question marks inside SQL strings and comments are left untouched. All
    application SQL uses positional qmark parameters, so this adapter lets the
    existing statements run through SQLAlchemy on both target dialects.
    """
    if not parameters:
        return sql, {}
    if isinstance(parameters, dict):
        return sql, parameters

    values = tuple(parameters)
    output = []
    binds = {}
    quote = None
    line_comment = False
    block_comment = False
    index = 0
    bind_number = 0
    while index < len(sql):
        char = sql[index]
        following = sql[index + 1] if index + 1 < len(sql) else ""
        if line_comment:
            output.append(char)
            if char in "\r\n":
                line_comment = False
        elif block_comment:
            output.append(char)
            if char == "*" and following == "/":
                output.append(following)
                index += 1
                block_comment = False
        elif quote:
            output.append(char)
            if char == quote:
                if following == quote:
                    output.append(following)
                    index += 1
                else:
                    quote = None
        elif char == "-" and following == "-":
            output.extend((char, following))
            index += 1
            line_comment = True
        elif char == "/" and following == "*":
            output.extend((char, following))
            index += 1
            block_comment = True
        elif char in ("'", '"'):
            quote = char
            output.append(char)
        elif char == "?":
            if bind_number >= len(values):
                raise ValueError("SQL parameter count does not match the query.")
            name = f"p{bind_number}"
            output.append(f":{name}")
            binds[name] = values[bind_number]
            bind_number += 1
        else:
            output.append(char)
        index += 1

    if bind_number != len(values):
        raise ValueError("SQL parameter count does not match the query.")
    return "".join(output), binds


class DatabaseConnection:
    """Request-scoped wrapper around a SQLAlchemy Core Connection."""

    def __init__(self, connection):
        self.connection = connection

    @property
    def dialect_name(self):
        return self.connection.dialect.name

    def execute(self, statement, parameters=()):
        if not isinstance(statement, str):
            result = self.connection.execute(statement, parameters or {})
            return DatabaseResult(result)

        if statement.strip().upper() == "BEGIN IMMEDIATE":
            self.begin_immediate()
            return DatabaseResult(_EmptyResult())

        query, binds = _qmark_parameters(statement, parameters)
        return DatabaseResult(self.connection.execute(text(query), binds))

    def begin_immediate(self):
        """Serialize SQLite slot/booking writes; PostgreSQL triggers lock workers."""
        if self.dialect_name == "sqlite":
            raw_connection = self.connection.connection.driver_connection
            # sqlite3 does not start a DBAPI transaction for SELECTs. Issue its
            # write reservation explicitly, even when SQLAlchemy has autobegun.
            if not raw_connection.in_transaction:
                self.connection.exec_driver_sql("BEGIN IMMEDIATE")
        elif not self.connection.in_transaction():
            self.connection.begin()

    def lock_worker(self, worker_id):
        """Acquire the PostgreSQL worker mutex used by booking/slot guards."""
        if self.dialect_name == "postgresql":
            from sqlalchemy import select

            from models import worker_profiles

            self.execute(
                select(worker_profiles.c.user_id)
                .where(worker_profiles.c.user_id == worker_id)
                .with_for_update()
            ).fetchone()

    def lock_booking(self, booking_id):
        """Serialize OTP issue/consumption for one booking on PostgreSQL."""
        if self.dialect_name == "postgresql":
            from sqlalchemy import select

            from models import bookings

            self.execute(
                select(bookings.c.id)
                .where(bookings.c.id == booking_id)
                .with_for_update()
            ).fetchone()

    def commit(self):
        self.connection.commit()

    def rollback(self):
        if self.connection.in_transaction():
            self.connection.rollback()

    def close(self):
        self.connection.close()


class _EmptyResult:
    """Result shape returned for the BEGIN IMMEDIATE compatibility command."""

    rowcount = -1
    lastrowid = None

    @staticmethod
    def fetchone():
        return None

    @staticmethod
    def fetchall():
        return []

    @staticmethod
    def scalar():
        return None


def init_app(app):
    """Create an app-scoped SQLAlchemy engine and register request cleanup."""
    backend = app.config.get("DATABASE_BACKEND", "sqlite")
    if backend == "postgresql":
        database_url = app.config.get("DATABASE_URL")
        if not database_url:
            raise RuntimeError("PostgreSQL was selected but DATABASE_URL is missing.")
        engine_url, connection_options = prepare_database_url(database_url.strip())
        engine = create_engine(engine_url, pool_pre_ping=True, **connection_options)
    elif backend == "sqlite":
        database_path = Path(app.config["DATABASE_PATH"])
        engine = create_engine(
            URL.create("sqlite", database=str(database_path)),
            connect_args={"timeout": 10},
            # A request connection closes its DBAPI connection on teardown;
            # this also keeps temporary test databases removable on Windows.
            poolclass=NullPool,
        )

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute("PRAGMA busy_timeout = 10000")
            cursor.close()
    else:
        raise ValueError(f"Unsupported database backend: {backend}")

    app.extensions["database_engine"] = engine
    app.teardown_appcontext(close_db)


def get_db():
    """Return this request's SQLAlchemy connection adapter."""
    if "db" not in g:
        engine = current_app.extensions.get("database_engine")
        if engine is None:
            raise RuntimeError("The database engine was not initialized for this Flask app.")
        g.db = DatabaseConnection(engine.connect())
    return g.db


def close_db(_error=None):
    """Close the current request connection (rolling back unfinished work)."""
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def init_db():
    """Bootstrap/migrate only the local SQLite database using schema.sql."""
    engine = current_app.extensions["database_engine"]
    if engine.dialect.name != "sqlite":
        # PostgreSQL schema changes are explicit Alembic operations. Never
        # run a SQLite schema script or implicitly migrate production data.
        return

    connection = get_db().connection.connection.driver_connection
    with current_app.open_resource("schema.sql") as schema_file:
        connection.executescript(schema_file.read().decode("utf-8"))
    _migrate_step4(connection)


def _migrate_step4(connection):
    """Add booking intervals and SQLite safeguards without rebuilding tables."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        booking_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(bookings)").fetchall()
        }
        if "scheduled_end" not in booking_columns:
            connection.execute("ALTER TABLE bookings ADD COLUMN scheduled_end TEXT")

        connection.execute(
            """CREATE INDEX IF NOT EXISTS idx_bookings_worker_interval
               ON bookings(worker_id, status, scheduled_at, scheduled_end)"""
        )
        triggers = (
            """CREATE TRIGGER IF NOT EXISTS trg_availability_no_overlap_insert
               BEFORE INSERT ON worker_availability WHEN EXISTS (
                   SELECT 1 FROM worker_availability AS existing
                   WHERE existing.worker_id=NEW.worker_id
                     AND NEW.starts_at < existing.ends_at AND NEW.ends_at > existing.starts_at)
               BEGIN SELECT RAISE(ABORT, 'availability slot overlaps another slot'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_availability_no_overlap_update
               BEFORE UPDATE OF worker_id, starts_at, ends_at ON worker_availability WHEN EXISTS (
                   SELECT 1 FROM worker_availability AS existing
                   WHERE existing.worker_id=NEW.worker_id AND existing.id != NEW.id
                     AND NEW.starts_at < existing.ends_at AND NEW.ends_at > existing.starts_at)
               BEGIN SELECT RAISE(ABORT, 'availability slot overlaps another slot'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_availability_no_booking_insert
               BEFORE INSERT ON worker_availability WHEN EXISTS (
                   SELECT 1 FROM bookings AS booking WHERE booking.worker_id=NEW.worker_id
                     AND booking.status IN ('pending','confirmed','in_progress')
                     AND (booking.scheduled_end IS NULL OR
                          (NEW.starts_at < booking.scheduled_end AND NEW.ends_at > booking.scheduled_at)))
               BEGIN SELECT RAISE(ABORT, 'availability slot overlaps an active booking'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_availability_no_booking_update
               BEFORE UPDATE OF worker_id, starts_at, ends_at ON worker_availability WHEN EXISTS (
                   SELECT 1 FROM bookings AS booking WHERE booking.worker_id=NEW.worker_id
                     AND booking.status IN ('pending','confirmed','in_progress')
                     AND (booking.scheduled_end IS NULL OR
                          (NEW.starts_at < booking.scheduled_end AND NEW.ends_at > booking.scheduled_at)))
               BEGIN SELECT RAISE(ABORT, 'availability slot overlaps an active booking'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_availability_no_booking_delete
               BEFORE DELETE ON worker_availability WHEN EXISTS (
                   SELECT 1 FROM bookings AS booking WHERE booking.worker_id=OLD.worker_id
                     AND booking.status IN ('pending','confirmed','in_progress')
                     AND (booking.scheduled_end IS NULL OR
                          (OLD.starts_at < booking.scheduled_end AND OLD.ends_at > booking.scheduled_at)))
               BEGIN SELECT RAISE(ABORT, 'availability slot contains an active booking'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_booking_interval_insert
               BEFORE INSERT ON bookings
               WHEN NEW.status IN ('pending','confirmed','in_progress')
                    AND (NEW.scheduled_end IS NULL OR NEW.scheduled_end <= NEW.scheduled_at)
               BEGIN SELECT RAISE(ABORT, 'booking end time must follow its start time'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_booking_overlap_insert
               BEFORE INSERT ON bookings
               WHEN NEW.status IN ('pending','confirmed','in_progress') AND EXISTS (
                   SELECT 1 FROM bookings AS existing WHERE existing.worker_id=NEW.worker_id
                     AND existing.status IN ('pending','confirmed','in_progress')
                     AND (existing.scheduled_end IS NULL OR
                          (existing.scheduled_at < NEW.scheduled_end AND existing.scheduled_end > NEW.scheduled_at)))
               BEGIN SELECT RAISE(ABORT, 'booking overlaps an active booking'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_booking_interval_update
               BEFORE UPDATE OF worker_id, scheduled_at, scheduled_end, status ON bookings
               WHEN NEW.status IN ('pending','confirmed','in_progress')
                    AND (NEW.scheduled_end IS NULL OR NEW.scheduled_end <= NEW.scheduled_at)
               BEGIN SELECT RAISE(ABORT, 'booking end time must follow its start time'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_booking_overlap_update
               BEFORE UPDATE OF worker_id, scheduled_at, scheduled_end, status ON bookings
               WHEN NEW.status IN ('pending','confirmed','in_progress') AND EXISTS (
                   SELECT 1 FROM bookings AS existing WHERE existing.id != NEW.id
                     AND existing.worker_id=NEW.worker_id
                     AND existing.status IN ('pending','confirmed','in_progress')
                     AND (existing.scheduled_end IS NULL OR
                          (existing.scheduled_at < NEW.scheduled_end AND existing.scheduled_end > NEW.scheduled_at)))
               BEGIN SELECT RAISE(ABORT, 'booking overlaps an active booking'); END""",
        )
        for trigger in triggers:
            connection.execute(trigger)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
