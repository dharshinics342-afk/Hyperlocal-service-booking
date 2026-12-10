"""Customer booking requests with atomic availability and overlap checks."""

import secrets
from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, flash, make_response, redirect, render_template, request, session, url_for
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db
from security import authenticated_user, csrf_token, require_role, valid_csrf
from services.matching import estimate_hourly_cost
from services.scheduling import ACTIVE_BOOKING_STATUSES, interval_end, parse_utc_datetime, utc_text, validate_duration_hours, worker_available_for_slot


bookings_bp = Blueprint("bookings", __name__)
COMPLETION_OTP_MINUTES = 15


def _booking_for_user(db, booking_id, user):
    """Return a booking only to its assigned customer or worker account."""
    booking = db.execute(
        """SELECT b.*, customer.full_name AS customer_name,
                  customer.role AS customer_role,
                  worker.full_name AS worker_name,
                  worker.role AS worker_role
           FROM bookings AS b
           JOIN users AS customer ON customer.id = b.customer_id
           JOIN users AS worker ON worker.id = b.worker_id
           WHERE b.id = ?""",
        (booking_id,),
    ).fetchone()
    if booking is None:
        return None
    is_customer = (
        user["role"] == "customer"
        and booking["customer_id"] == user["id"]
        and booking["customer_role"] == "customer"
    )
    is_worker = (
        user["role"] == "worker"
        and booking["worker_id"] == user["id"]
        and booking["worker_role"] == "worker"
    )
    return booking if is_customer or is_worker else None


def _render_completion_page(booking, user, *, issued_otp=None, error=None, status=200):
    """Render the booking OTP view without exposing stored OTP hashes."""
    expires_at = None
    otp_active = False
    if booking["otp_hash"] and booking["otp_expires_at"]:
        try:
            expires_at = parse_utc_datetime(booking["otp_expires_at"])
            otp_active = expires_at > datetime.now(timezone.utc)
        except ValueError:
            otp_active = False
    response = make_response(
        render_template(
            "completion_otp.html",
            booking=booking,
            current_role=user["role"],
            csrf_token=csrf_token(),
            issued_otp=issued_otp,
            otp_active=otp_active,
            expires_at=expires_at,
            error=error,
        ),
        status,
    )
    if issued_otp is not None:
        response.headers["Cache-Control"] = "no-store"
    return response


@bookings_bp.get("/bookings/<int:booking_id>/completion")
def completion_page(booking_id):
    """Show the completion OTP actions to the two booking participants."""
    user = authenticated_user()
    if user is None:
        return redirect(url_for("auth.customer_login"))
    booking = _booking_for_user(get_db(), booking_id, user)
    if booking is None:
        abort(404)
    return _render_completion_page(booking, user)


@bookings_bp.post("/bookings/<int:booking_id>/completion-otp")
def generate_completion_otp(booking_id):
    """Let the assigned customer create a short-lived completion code."""
    user = authenticated_user("customer")
    if user is None:
        abort(404)
    if not valid_csrf(request.form):
        abort(400)

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        db.lock_booking(booking_id)
        booking = _booking_for_user(db, booking_id, user)
        if booking is None:
            db.rollback()
            abort(404)
        if booking["status"] not in ACTIVE_BOOKING_STATUSES:
            db.rollback()
            return _render_completion_page(
                booking, user, error="A code can only be generated for an active booking.", status=409
            )
        if booking["otp_hash"] and booking["otp_expires_at"]:
            try:
                still_active = parse_utc_datetime(booking["otp_expires_at"]) > datetime.now(timezone.utc)
            except ValueError:
                still_active = False
            if still_active:
                db.rollback()
                return _render_completion_page(
                    booking,
                    user,
                    error="A code is already active. Use the code already shared or wait for it to expire.",
                    status=409,
                )

        otp = f"{secrets.randbelow(1_000_000):06d}"
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=COMPLETION_OTP_MINUTES)
        expires_text = expires_at.isoformat(timespec="seconds")
        otp_hash = generate_password_hash(otp)
        cursor = db.execute(
            """UPDATE bookings
               SET otp_hash = ?, otp_expires_at = ?
               WHERE id = ? AND status IN ('pending', 'confirmed', 'in_progress')""",
            (otp_hash, expires_text, booking_id),
        )
        if cursor.rowcount != 1:
            db.rollback()
            return _render_completion_page(
                booking, user, error="This booking is no longer active.", status=409
            )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        booking = _booking_for_user(db, booking_id, user)
        if booking is None:
            abort(404)
        return _render_completion_page(
            booking, user,
            error="The verification code could not be created. Please try again.",
            status=500,
        )

    booking = _booking_for_user(db, booking_id, user)
    return _render_completion_page(booking, user, issued_otp=otp)


@bookings_bp.post("/bookings/<int:booking_id>/completion-verify")
def verify_completion_otp(booking_id):
    """Allow only the assigned worker to consume a valid OTP and complete the booking."""
    user = authenticated_user("worker")
    if user is None:
        abort(404)
    if not valid_csrf(request.form):
        abort(400)

    supplied_otp = request.form.get("otp", "").strip()
    if len(supplied_otp) != 6 or not supplied_otp.isascii() or not supplied_otp.isdigit():
        booking = _booking_for_user(get_db(), booking_id, user)
        if booking is None:
            abort(404)
        return _render_completion_page(
            booking, user, error="Enter the six digit code provided by the customer.", status=400
        )

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        db.lock_booking(booking_id)
        booking = _booking_for_user(db, booking_id, user)
        if booking is None:
            db.rollback()
            abort(404)
        if booking["status"] not in ACTIVE_BOOKING_STATUSES:
            db.rollback()
            return _render_completion_page(
                booking, user, error="This booking is already completed or is no longer active.", status=409
            )

        valid = False
        if booking["otp_hash"] and booking["otp_expires_at"]:
            try:
                expiry = parse_utc_datetime(booking["otp_expires_at"])
                valid = (
                    datetime.now(timezone.utc) < expiry
                    and check_password_hash(booking["otp_hash"], supplied_otp)
                )
            except (ValueError, TypeError):
                valid = False
        if not valid:
            db.rollback()
            return _render_completion_page(
                booking, user, error="The code is incorrect or expired. Ask the customer for a current code.", status=400
            )

        cursor = db.execute(
            """UPDATE bookings
               SET status = 'completed', otp_hash = NULL, otp_expires_at = NULL
               WHERE id = ? AND status IN ('pending', 'confirmed', 'in_progress')
                 AND otp_hash = ? AND otp_expires_at = ?""",
            (booking_id, booking["otp_hash"], booking["otp_expires_at"]),
        )
        if cursor.rowcount != 1:
            db.rollback()
            return _render_completion_page(
                booking, user, error="This code has already been used. Ask the customer for a current code.", status=409
            )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        booking = _booking_for_user(db, booking_id, user)
        if booking is None:
            abort(404)
        return _render_completion_page(
            booking, user, error="The code could not be verified. Please try again.", status=500
        )

    return redirect(url_for("bookings.completion_page", booking_id=booking_id))


@bookings_bp.post("/bookings/request")
def create_booking():
    """Create a pending booking for a customer and an open worker slot."""
    denied = require_role("customer", "auth.customer_login")
    if denied:
        return denied
    if not valid_csrf(request.form):
        flash("Your form session expired. Please try again.", "error")
        return redirect(url_for("services.services"))

    try:
        worker_id = int(request.form.get("worker_id", ""))
        duration = validate_duration_hours(request.form.get("duration_hours", ""))
        if worker_id < 1:
            raise ValueError
        requested_start = utc_text(request.form.get("requested_start", ""))
        if datetime.fromisoformat(requested_start).astimezone(timezone.utc) <= datetime.now(timezone.utc):
            flash("Choose a future date and time before requesting a booking.", "error")
            return redirect(url_for("services.services"))
    except (TypeError, ValueError):
        flash("The requested worker, time, or duration is invalid. Please search again.", "error")
        return redirect(url_for("services.services"))

    service_category = request.form.get("service_category", "").strip()
    service_address = request.form.get("service_address", "").strip()
    if not service_category or len(service_category) > 80:
        flash("Choose a valid service category.", "error")
        return redirect(url_for("services.services"))
    if not service_address or len(service_address) > 300:
        flash("Enter a service address between 1 and 300 characters.", "error")
        return redirect(url_for("services.services"))

    requested_end = utc_text(interval_end(requested_start, duration))
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        db.lock_worker(worker_id)
        worker = db.execute(
            """SELECT wp.user_id, wp.service_category, wp.hourly_rate
               FROM worker_profiles AS wp
               JOIN users AS u ON u.id = wp.user_id AND u.role = 'worker'
               WHERE wp.user_id = ? AND lower(trim(wp.service_category)) = lower(trim(?))""",
            (worker_id, service_category),
        ).fetchone()
        if worker is None:
            raise ValueError("That worker does not offer the selected service.")
        if not worker_available_for_slot(db, worker_id, requested_start, requested_end):
            raise ValueError("That worker is no longer available for the selected time. Please search again.")

        estimate = estimate_hourly_cost(worker["hourly_rate"], duration)
        db.execute(
            """INSERT INTO bookings
               (customer_id, worker_id, service_category, service_address,
                scheduled_at, scheduled_end, estimated_cost, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')""",
            (
                session["user_id"],
                worker_id,
                worker["service_category"],
                service_address,
                requested_start,
                requested_end,
                estimate,
            ),
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        flash(str(exc), "error")
        return redirect(url_for("services.services"))
    except IntegrityError:
        db.rollback()
        flash("That time was just reserved or is no longer available. Please search again.", "error")
        return redirect(url_for("services.services"))
    except OperationalError:
        db.rollback()
        flash("We could not reserve that time right now. Please try again.", "error")
        return redirect(url_for("services.services"))

    flash("Your booking request was saved.", "success")
    return redirect(url_for("services.services"))
