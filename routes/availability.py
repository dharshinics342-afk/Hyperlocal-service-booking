"""Worker-owned calendar and availability slot routes."""

from datetime import date, datetime, time, timedelta, timezone

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy.exc import IntegrityError

from database import get_db
from security import csrf_token, require_role, valid_csrf
from services.scheduling import (
    intervals_overlap,
    parse_local_datetime,
    parse_utc_datetime,
    utc_text,
    worker_has_booking_overlap,
)


availability_bp = Blueprint("availability", __name__)


def _week_range():
    """Return the selected Monday and its UTC interval for the calendar."""
    requested_week = request.args.get("week_of", "").strip()
    try:
        selected = date.fromisoformat(requested_week) if requested_week else date.today()
    except ValueError:
        selected = date.today()
    monday = selected - timedelta(days=selected.weekday())
    start = datetime.combine(monday, time.min, tzinfo=timezone.utc)
    end = start + timedelta(days=7)
    return monday, utc_text(start), utc_text(end)


@availability_bp.get("/availability")
def calendar():
    """Show a worker's own weekly availability agenda."""
    denied = require_role("worker", "auth.worker_login")
    if denied:
        return denied
    worker_id = session["user_id"]
    monday, week_start, week_end = _week_range()
    rows = get_db().execute(
        "SELECT id, starts_at, ends_at FROM worker_availability WHERE worker_id = ?",
        (worker_id,),
    ).fetchall()
    slots = []
    for row in rows:
        try:
            starts = parse_utc_datetime(row["starts_at"])
            ends = parse_utc_datetime(row["ends_at"])
        except ValueError:
            continue
        if starts < parse_utc_datetime(week_end) and ends > parse_utc_datetime(week_start):
            slots.append({"id": row["id"], "starts_at": utc_text(starts), "ends_at": utc_text(ends)})
    slots.sort(key=lambda slot: slot["starts_at"])
    return render_template(
        "availability.html",
        slots=slots,
        week_start=monday,
        previous_week=(monday - timedelta(days=7)).isoformat(),
        next_week=(monday + timedelta(days=7)).isoformat(),
        csrf_token=csrf_token(),
    )


@availability_bp.post("/availability/slots")
def create_slot():
    """Create a future availability slot for the signed-in worker."""
    denied = require_role("worker", "auth.worker_login")
    if denied:
        return denied
    if not valid_csrf(request.form):
        flash("Your form session expired. Please try again.", "error")
        return redirect(url_for("availability.calendar"))

    try:
        local_start = request.form.get("starts_at", "")
        start = parse_local_datetime(local_start, request.form.get("start_offset", ""))
        end = parse_local_datetime(
            request.form.get("ends_at", ""), request.form.get("end_offset", "")
        )
        now = datetime.now(timezone.utc)
        if start <= now:
            raise ValueError("Availability must start in the future.")
        if end <= start:
            raise ValueError("The slot end must be after its start.")
        start_text, end_text = utc_text(start), utc_text(end)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("availability.calendar"))

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        db.lock_worker(session["user_id"])
        existing = db.execute(
            "SELECT starts_at, ends_at FROM worker_availability WHERE worker_id = ?",
            (session["user_id"],),
        ).fetchall()
        for slot in existing:
            if intervals_overlap(slot["starts_at"], slot["ends_at"], start_text, end_text):
                raise ValueError("This slot overlaps another availability slot.")
        if worker_has_booking_overlap(db, session["user_id"], start_text, end_text):
            raise ValueError("This time overlaps an active booking and cannot be opened.")
        db.execute(
            "INSERT INTO worker_availability(worker_id, starts_at, ends_at) VALUES (?, ?, ?)",
            (session["user_id"], start_text, end_text),
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        flash(str(exc), "error")
        return redirect(url_for("availability.calendar"))
    except IntegrityError:
        db.rollback()
        flash("This slot overlaps an existing slot or booking.", "error")
        return redirect(url_for("availability.calendar"))

    flash("Availability slot added.", "success")
    return redirect(url_for("availability.calendar", week_of=local_start[:10]))


@availability_bp.post("/availability/slots/<int:slot_id>/delete")
def delete_slot(slot_id):
    """Remove one of the signed-in worker's unreserved slots."""
    denied = require_role("worker", "auth.worker_login")
    if denied:
        return denied
    if not valid_csrf(request.form):
        flash("Your form session expired. Please try again.", "error")
        return redirect(url_for("availability.calendar"))

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        db.lock_worker(session["user_id"])
        slot = db.execute(
            "SELECT id, starts_at, ends_at FROM worker_availability WHERE id = ? AND worker_id = ?",
            (slot_id, session["user_id"]),
        ).fetchone()
        if slot is None:
            raise ValueError("That availability slot was not found on your calendar.")
        if worker_has_booking_overlap(db, session["user_id"], slot["starts_at"], slot["ends_at"]):
            raise ValueError("A slot with an active booking cannot be removed.")
        db.execute("DELETE FROM worker_availability WHERE id = ?", (slot_id,))
        db.commit()
    except ValueError as exc:
        db.rollback()
        flash(str(exc), "error")
        return redirect(url_for("availability.calendar"))
    except IntegrityError:
        db.rollback()
        flash("A slot with an active booking cannot be removed.", "error")
        return redirect(url_for("availability.calendar"))

    flash("Availability slot removed.", "success")
    requested_week = request.form.get("week_of", "")
    return redirect(url_for("availability.calendar", week_of=requested_week or None))
