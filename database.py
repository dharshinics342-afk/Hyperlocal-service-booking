"""Small SQLite helpers used by the Flask application."""

import sqlite3

from flask import current_app, g


def get_db():
    """Return this request's database connection, creating it if needed."""
    if "db" not in g:
        connection = sqlite3.connect(current_app.config["DATABASE_PATH"], timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        g.db = connection
    return g.db


def close_db(_error=None):
    """Close the request's connection when its application context ends."""
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def init_db():
    """Create the database tables from schema.sql if they do not exist."""
    connection = get_db()
    with current_app.open_resource("schema.sql") as schema_file:
        connection.executescript(schema_file.read().decode("utf-8"))
    _migrate_step4(connection)


def _migrate_step4(connection):
    """Add booking intervals and scheduling safeguards without rebuilding tables."""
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
        connection.execute(
            """CREATE TRIGGER IF NOT EXISTS trg_availability_no_overlap_insert
               BEFORE INSERT ON worker_availability
               WHEN EXISTS (
                   SELECT 1 FROM worker_availability AS existing
                   WHERE existing.worker_id = NEW.worker_id
                     AND NEW.starts_at < existing.ends_at
                     AND NEW.ends_at > existing.starts_at
               )
               BEGIN SELECT RAISE(ABORT, 'availability slot overlaps another slot'); END"""
        )
        connection.execute(
            """CREATE TRIGGER IF NOT EXISTS trg_availability_no_overlap_update
               BEFORE UPDATE OF worker_id, starts_at, ends_at ON worker_availability
               WHEN EXISTS (
                   SELECT 1 FROM worker_availability AS existing
                   WHERE existing.worker_id = NEW.worker_id
                     AND existing.id != NEW.id
                     AND NEW.starts_at < existing.ends_at
                     AND NEW.ends_at > existing.starts_at
               )
               BEGIN SELECT RAISE(ABORT, 'availability slot overlaps another slot'); END"""
        )
        connection.execute(
            """CREATE TRIGGER IF NOT EXISTS trg_availability_no_booking_insert
               BEFORE INSERT ON worker_availability
               WHEN EXISTS (
                   SELECT 1 FROM bookings AS booking
                   WHERE booking.worker_id = NEW.worker_id
                     AND booking.status IN ('pending', 'confirmed', 'in_progress')
                     AND (booking.scheduled_end IS NULL OR
                          (NEW.starts_at < booking.scheduled_end AND NEW.ends_at > booking.scheduled_at))
               )
               BEGIN SELECT RAISE(ABORT, 'availability slot overlaps an active booking'); END"""
        )
        connection.execute(
            """CREATE TRIGGER IF NOT EXISTS trg_availability_no_booking_update
               BEFORE UPDATE OF worker_id, starts_at, ends_at ON worker_availability
               WHEN EXISTS (
                   SELECT 1 FROM bookings AS booking
                   WHERE booking.worker_id = NEW.worker_id
                     AND booking.status IN ('pending', 'confirmed', 'in_progress')
                     AND (booking.scheduled_end IS NULL OR
                          (NEW.starts_at < booking.scheduled_end AND NEW.ends_at > booking.scheduled_at))
               )
               BEGIN SELECT RAISE(ABORT, 'availability slot overlaps an active booking'); END"""
        )
        connection.execute(
            """CREATE TRIGGER IF NOT EXISTS trg_availability_no_booking_delete
               BEFORE DELETE ON worker_availability
               WHEN EXISTS (
                   SELECT 1 FROM bookings AS booking
                   WHERE booking.worker_id = OLD.worker_id
                     AND booking.status IN ('pending', 'confirmed', 'in_progress')
                     AND (booking.scheduled_end IS NULL OR
                          (OLD.starts_at < booking.scheduled_end AND OLD.ends_at > booking.scheduled_at))
               )
               BEGIN SELECT RAISE(ABORT, 'availability slot contains an active booking'); END"""
        )
        connection.execute(
            """CREATE TRIGGER IF NOT EXISTS trg_booking_interval_insert
               BEFORE INSERT ON bookings
               WHEN NEW.status IN ('pending', 'confirmed', 'in_progress')
                    AND (NEW.scheduled_end IS NULL OR NEW.scheduled_end <= NEW.scheduled_at)
               BEGIN SELECT RAISE(ABORT, 'booking end time must follow its start time'); END"""
        )
        connection.execute(
            """CREATE TRIGGER IF NOT EXISTS trg_booking_overlap_insert
               BEFORE INSERT ON bookings
               WHEN NEW.status IN ('pending', 'confirmed', 'in_progress')
                    AND EXISTS (
                        SELECT 1 FROM bookings AS existing
                        WHERE existing.worker_id = NEW.worker_id
                          AND existing.status IN ('pending', 'confirmed', 'in_progress')
                          AND (existing.scheduled_end IS NULL OR
                               (existing.scheduled_at < NEW.scheduled_end
                                AND existing.scheduled_end > NEW.scheduled_at))
                    )
               BEGIN SELECT RAISE(ABORT, 'booking overlaps an active booking'); END"""
        )
        connection.execute(
            """CREATE TRIGGER IF NOT EXISTS trg_booking_interval_update
               BEFORE UPDATE OF worker_id, scheduled_at, scheduled_end, status ON bookings
               WHEN NEW.status IN ('pending', 'confirmed', 'in_progress')
                    AND (NEW.scheduled_end IS NULL OR NEW.scheduled_end <= NEW.scheduled_at)
               BEGIN SELECT RAISE(ABORT, 'booking end time must follow its start time'); END"""
        )
        connection.execute(
            """CREATE TRIGGER IF NOT EXISTS trg_booking_overlap_update
               BEFORE UPDATE OF worker_id, scheduled_at, scheduled_end, status ON bookings
               WHEN NEW.status IN ('pending', 'confirmed', 'in_progress')
                    AND EXISTS (
                        SELECT 1 FROM bookings AS existing
                        WHERE existing.id != NEW.id
                          AND existing.worker_id = NEW.worker_id
                          AND existing.status IN ('pending', 'confirmed', 'in_progress')
                          AND (existing.scheduled_end IS NULL OR
                               (existing.scheduled_at < NEW.scheduled_end
                                AND existing.scheduled_end > NEW.scheduled_at))
                    )
               BEGIN SELECT RAISE(ABORT, 'booking overlaps an active booking'); END"""
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def init_app(app):
    """Register database cleanup with a Flask application."""
    app.teardown_appcontext(close_db)

