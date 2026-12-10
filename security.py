"""Shared session, role, and CSRF helpers for protected forms."""

import secrets

from flask import flash, session

from database import get_db


def csrf_token():
    """Return a per-session CSRF token, creating one when needed."""
    token = session.get("csrf_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def valid_csrf(form):
    """Check a posted CSRF token using a constant-time comparison."""
    expected = session.get("csrf_token", "")
    supplied = form.get("csrf_token", "")
    return bool(expected and supplied and secrets.compare_digest(expected, supplied))


def authenticated_user(role=None):
    """Return the signed-in database user, optionally requiring a role."""
    user_id = session.get("user_id")
    if not isinstance(user_id, int):
        return None
    user = get_db().execute(
        "SELECT id, role, full_name FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if user is None:
        session.clear()
        return None
    if role is not None and user["role"] != role:
        return None
    return user


def require_role(role, login_endpoint):
    """Return None for an authorized user or a redirect response otherwise."""
    if authenticated_user(role) is not None:
        return None
    flash("Please sign in with the right account type to continue.", "error")
    from flask import redirect, url_for

    return redirect(url_for(login_endpoint))
