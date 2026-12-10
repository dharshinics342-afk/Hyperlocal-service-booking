"""UTC conversion and calendar/booking interval checks."""

from datetime import datetime, timedelta, timezone
import math


ACTIVE_BOOKING_STATUSES = ("pending", "confirmed", "in_progress")


def validate_duration_hours(value):
    """Return a supported service duration in quarter-hour increments."""
    try:
        duration = float(value)
    except (TypeError, ValueError):
        raise ValueError("Enter a valid duration in hours.") from None
    if not math.isfinite(duration) or not 0.25 <= duration <= 24:
        raise ValueError("Duration in hours must be between 0.25 and 24.")
    if not math.isclose(duration * 4, round(duration * 4), rel_tol=0, abs_tol=1e-9):
        raise ValueError("Duration must use 15-minute increments.")
    return duration


def parse_local_datetime(value, offset_minutes):
    """Convert an HTML datetime-local value and browser offset to UTC."""
    if not value:
        raise ValueError("Choose a date and time.")
    try:
        local_time = datetime.strptime(value, "%Y-%m-%dT%H:%M")
        offset = int(offset_minutes)
    except (TypeError, ValueError):
        raise ValueError("Enter a valid date and time.") from None
    if not -840 <= offset <= 840:
        raise ValueError("The selected time zone offset is invalid.")
    utc_time = (local_time + timedelta(minutes=offset)).replace(tzinfo=timezone.utc)
    return utc_time


def parse_utc_datetime(value):
    """Parse a stored UTC time, accepting legacy naive strings as UTC."""
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("Stored date and time is invalid.") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def utc_text(value):
    """Format a datetime as a consistent, sortable UTC SQLite string."""
    return parse_utc_datetime(value).isoformat(timespec="seconds")


def interval_end(start, duration_hours):
    """Return the end time for a duration in hours."""
    return parse_utc_datetime(start) + timedelta(hours=float(duration_hours))


def intervals_overlap(start_a, end_a, start_b, end_b):
    """Use half-open intervals so adjacent slots and bookings can touch."""
    return parse_utc_datetime(start_a) < parse_utc_datetime(end_b) and parse_utc_datetime(end_a) > parse_utc_datetime(start_b)


def worker_available_for_slot(db, worker_id, requested_start, requested_end):
    """Check worker status, full slot coverage, and existing booking conflicts."""
    worker = db.execute(
        "SELECT is_available FROM worker_profiles WHERE user_id = ?", (worker_id,)
    ).fetchone()
    if worker is None or not worker["is_available"]:
        return False

    start = parse_utc_datetime(requested_start)
    end = parse_utc_datetime(requested_end)
    slots = db.execute(
        "SELECT starts_at, ends_at FROM worker_availability WHERE worker_id = ?",
        (worker_id,),
    ).fetchall()
    covered = False
    for slot in slots:
        try:
            if parse_utc_datetime(slot["starts_at"]) <= start and parse_utc_datetime(slot["ends_at"]) >= end:
                covered = True
                break
        except ValueError:
            continue
    if not covered:
        return False

    bookings = db.execute(
        """SELECT scheduled_at, scheduled_end FROM bookings
           WHERE worker_id = ? AND status IN ('pending', 'confirmed', 'in_progress')""",
        (worker_id,),
    ).fetchall()
    for booking in bookings:
        if booking["scheduled_end"] is None:
            # The old schema has no end time. Reserve conservatively until its
            # status changes instead of guessing a legacy booking duration.
            return False
        try:
            if intervals_overlap(
                booking["scheduled_at"], booking["scheduled_end"], start, end
            ):
                return False
        except ValueError:
            return False
    return True


def worker_has_booking_overlap(db, worker_id, start, end):
    """Return True if an active booking overlaps, including unknown old ends."""
    bookings = db.execute(
        """SELECT scheduled_at, scheduled_end FROM bookings
           WHERE worker_id = ? AND status IN ('pending', 'confirmed', 'in_progress')""",
        (worker_id,),
    ).fetchall()
    for booking in bookings:
        if booking["scheduled_end"] is None:
            return True
        try:
            if intervals_overlap(booking["scheduled_at"], booking["scheduled_end"], start, end):
                return True
        except ValueError:
            return True
    return False
