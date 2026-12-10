"""Service listings, cost estimates, and worker suggestions."""

import math
from datetime import datetime, timezone

from flask import Blueprint, render_template, request

from database import get_db
from security import csrf_token
from services.matching import estimate_hourly_cost, rank_workers
from services.scheduling import interval_end, parse_local_datetime, utc_text, validate_duration_hours, worker_available_for_slot


services_bp = Blueprint("services", __name__)


def _number(value, label, minimum, maximum):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"Enter a valid {label}.") from None
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ValueError(f"{label.capitalize()} must be between {minimum:g} and {maximum:g}.")
    return number


@services_bp.get("/services")
def services():
    """List available service categories and handle estimate/matching searches."""
    db = get_db()
    listings = [dict(row) for row in db.execute(
        """SELECT MIN(service_category) AS category,
                  COUNT(*) AS worker_count,
                  SUM(is_available) AS available_count,
                  MIN(hourly_rate) AS min_rate,
                  MAX(hourly_rate) AS max_rate
           FROM worker_profiles
           GROUP BY lower(trim(service_category))
           ORDER BY lower(trim(service_category))"""
    ).fetchall()]

    selected_category = request.args.get("service_category", "").strip()
    form_data = {
        "duration_hours": request.args.get("duration_hours", "1"),
        "latitude": request.args.get("latitude", "").strip(),
        "longitude": request.args.get("longitude", "").strip(),
        "requested_at": request.args.get("requested_at", "").strip(),
        "timezone_offset": request.args.get("timezone_offset", "").strip(),
    }
    results = None
    error = None
    if selected_category:
        try:
            if len(selected_category) > 80:
                raise ValueError("Choose a service category with at most 80 characters.")
            duration = validate_duration_hours(form_data["duration_hours"])
            latitude_raw = form_data["latitude"]
            longitude_raw = form_data["longitude"]
            if bool(latitude_raw) != bool(longitude_raw):
                raise ValueError("Enter both location coordinates, or leave both blank.")
            latitude = longitude = None
            if latitude_raw:
                latitude = _number(latitude_raw, "latitude", -90, 90)
                longitude = _number(longitude_raw, "longitude", -180, 180)

            requested_start = requested_end = None
            if form_data["requested_at"]:
                requested_start_dt = parse_local_datetime(
                    form_data["requested_at"], form_data["timezone_offset"]
                )
                if requested_start_dt <= datetime.now(timezone.utc):
                    raise ValueError("Choose a future date and time.")
                requested_start = utc_text(requested_start_dt)
                requested_end = utc_text(interval_end(requested_start_dt, duration))

            workers = [dict(row) for row in db.execute(
                """SELECT wp.user_id, u.full_name, wp.service_category, wp.hourly_rate,
                          wp.latitude, wp.longitude, wp.is_available,
                          AVG(r.rating) AS rating, COUNT(r.id) AS review_count
                   FROM worker_profiles AS wp
                   JOIN users AS u ON u.id = wp.user_id AND u.role = 'worker'
                   LEFT JOIN reviews AS r ON r.worker_id = wp.user_id
                   WHERE lower(trim(wp.service_category)) = lower(trim(?))
                   GROUP BY wp.user_id, u.full_name, wp.service_category,
                            wp.hourly_rate, wp.latitude, wp.longitude, wp.is_available
                   ORDER BY u.full_name""",
                (selected_category,),
            ).fetchall()]
            for worker in workers:
                if requested_start is not None:
                    worker["is_available"] = int(
                        worker_available_for_slot(
                            db, worker["user_id"], requested_start, requested_end
                        )
                    )
                worker["slot_available"] = bool(worker["is_available"])
            ranked = rank_workers(workers, latitude, longitude)
            primary = next((worker for worker in ranked if worker["available"]), None)
            alternatives = [worker for worker in ranked if worker is not primary][:5]
            rates = [float(worker["hourly_rate"]) for worker in workers]
            estimate = None
            if rates:
                estimate = {
                    "low": estimate_hourly_cost(min(rates), duration),
                    "high": estimate_hourly_cost(max(rates), duration),
                    "duration": duration,
                }
            results = {
                "primary": primary,
                "alternatives": alternatives,
                "estimate": estimate,
                "worker_count": len(workers),
                "latitude": latitude_raw,
                "longitude": longitude_raw,
                "duration_hours": form_data["duration_hours"],
                "requested_at": form_data["requested_at"],
                "timezone_offset": form_data["timezone_offset"],
                "requested_start": requested_start,
                "requested_end": requested_end,
                "has_requested_time": requested_start is not None,
                "csrf_token": csrf_token() if requested_start is not None else None,
            }
        except ValueError as exc:
            error = str(exc)

    return render_template(
        "services.html",
        listings=listings,
        selected_category=selected_category,
        results=results,
        error=error,
        form_data=form_data,
    )

