"""Customer and worker registration, login, and session routes."""

import re
import math

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db
from models import users
from security import csrf_token, valid_csrf


auth_bp = Blueprint("auth", __name__, url_prefix="/auth")
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
PHONE_PATTERN = re.compile(r"^[+0-9().\-\s]{7,24}$")


def _auth_page(role, mode, **values):
    role_label = "Customer" if role == "customer" else "Worker"
    return render_template(
        "auth.html",
        role=role,
        role_label=role_label,
        mode=mode,
        csrf_token=csrf_token(),
        **values,
    )


def _validate_registration(role):
    """Validate form values and return cleaned values or an error message."""
    full_name = request.form.get("full_name", "").strip()
    email = request.form.get("email", "").strip().lower()
    phone = request.form.get("phone", "").strip()
    password = request.form.get("password", "")
    confirm_password = request.form.get("confirm_password", "")

    if not full_name or len(full_name) > 100:
        return None, "Enter a name between 1 and 100 characters."
    if not EMAIL_PATTERN.fullmatch(email) or len(email) > 254:
        return None, "Enter a valid email address."
    if phone and not PHONE_PATTERN.fullmatch(phone):
        return None, "Enter a valid phone number, or leave it blank."
    if len(password) < 8 or len(password) > 128:
        return None, "Your password must be between 8 and 128 characters."
    if password != confirm_password:
        return None, "The password fields do not match."

    values = {
        "full_name": full_name,
        "email": email,
        "phone": phone or None,
        "password": password,
    }

    if role == "worker":
        service_category = request.form.get("service_category", "").strip()
        raw_rate = request.form.get("hourly_rate", "").strip()
        if not service_category or len(service_category) > 80:
            return None, "Enter a service category between 1 and 80 characters."
        try:
            hourly_rate = float(raw_rate)
        except ValueError:
            return None, "Enter a valid hourly rate."
        if not math.isfinite(hourly_rate) or hourly_rate < 0 or hourly_rate > 100000:
            return None, "The hourly rate must be between 0 and 100000."
        raw_latitude = request.form.get("latitude", "").strip()
        raw_longitude = request.form.get("longitude", "").strip()
        if bool(raw_latitude) != bool(raw_longitude):
            return None, "Enter both location coordinates, or leave both blank."
        latitude = longitude = None
        if raw_latitude:
            try:
                latitude, longitude = float(raw_latitude), float(raw_longitude)
            except ValueError:
                return None, "Enter valid location coordinates."
            if not math.isfinite(latitude) or not math.isfinite(longitude) or not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                return None, "Enter valid latitude and longitude values."
        values.update(service_category=service_category, hourly_rate=hourly_rate, latitude=latitude, longitude=longitude)

    return values, None


def _register(role):
    if request.method == "GET":
        return _auth_page(role, "register")
    if not valid_csrf(request.form):
        flash("Your form session expired. Please try again.", "error")
        return redirect(request.path)

    values, error = _validate_registration(role)
    if error:
        flash(error, "error")
        return _auth_page(role, "register", form=request.form)

    db = get_db()
    try:
        user_id = db.execute(
            insert(users)
            .values(
                role=role,
                full_name=values["full_name"],
                email=values["email"],
                password_hash=generate_password_hash(values["password"]),
                phone=values["phone"],
            )
            .returning(users.c.id)
        )
        user_id = user_id.scalar()
        if role == "worker":
            db.execute(
                """INSERT INTO worker_profiles
                   (user_id, service_category, hourly_rate, latitude, longitude)
                   VALUES (?, ?, ?, ?, ?)""",
                (user_id, values["service_category"], values["hourly_rate"], values["latitude"], values["longitude"]),
            )
        db.commit()
    except IntegrityError:
        db.rollback()
        flash("An account with that email address already exists.", "error")
        return _auth_page(role, "register", form=request.form)

    session.clear()
    session["user_id"] = user_id
    session["role"] = role
    session["account"] = {"full_name": values["full_name"], "role": role}
    csrf_token()
    flash("Your account is ready.", "success")
    return redirect(url_for("home"))


def _login(role):
    if request.method == "GET":
        return _auth_page(role, "login")
    if not valid_csrf(request.form):
        flash("Your form session expired. Please try again.", "error")
        return redirect(request.path)

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    if not EMAIL_PATTERN.fullmatch(email) or len(email) > 254 or not password:
        flash("Enter a valid email and password.", "error")
        return _auth_page(role, "login", form=request.form)

    user = get_db().execute(
        "SELECT id, role, full_name, password_hash FROM users WHERE email = ?",
        (email,),
    ).fetchone()
    if user is None or user["role"] != role or not check_password_hash(user["password_hash"], password):
        flash("The email or password is incorrect for this account type.", "error")
        return _auth_page(role, "login", form=request.form)

    session.clear()
    session["user_id"] = user["id"]
    session["role"] = role
    session["account"] = {"full_name": user["full_name"], "role": role}
    csrf_token()
    flash("Welcome back.", "success")
    return redirect(url_for("home"))


@auth_bp.route("/customer/register", methods=["GET", "POST"])
def customer_register():
    """Register a customer account."""
    return _register("customer")


@auth_bp.route("/customer/login", methods=["GET", "POST"])
def customer_login():
    """Log in to a customer account."""
    return _login("customer")


@auth_bp.route("/worker/register", methods=["GET", "POST"])
def worker_register():
    """Register a worker account and its service profile."""
    return _register("worker")


@auth_bp.route("/worker/login", methods=["GET", "POST"])
def worker_login():
    """Log in to a worker account."""
    return _login("worker")


@auth_bp.post("/logout")
def logout():
    """Clear the current authentication session."""
    if not valid_csrf(request.form):
        flash("Your form session expired. Please try again.", "error")
        return redirect(url_for("home"))
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("home"))

