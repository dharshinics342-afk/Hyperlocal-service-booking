"""Booking-scoped chat pages and Flask-SocketIO events."""

from flask import Blueprint, abort, current_app, flash, get_flashed_messages, redirect, render_template, request, session, url_for
from flask_socketio import emit, join_room
from sqlalchemy import insert
from sqlalchemy.exc import SQLAlchemyError

from database import get_db
from models import chat_messages
from security import authenticated_user, csrf_token, valid_csrf


chat_bp = Blueprint("chat", __name__)
CHAT_NAMESPACE = "/chat"
MAX_MESSAGE_LENGTH = 1000


def _booking_for_participant(booking_id, user_id):
    """Return a booking only when user_id belongs to either side of it."""
    if not isinstance(user_id, int):
        return None
    return get_db().execute(
        """SELECT b.id, b.customer_id, b.worker_id, b.service_category,
                  b.service_address, b.scheduled_at, b.scheduled_end,
                  b.status, customer.full_name AS customer_name,
                  worker.full_name AS worker_name
           FROM bookings AS b
           JOIN users AS customer ON customer.id = b.customer_id
           JOIN users AS worker ON worker.id = b.worker_id
           WHERE b.id = ?
             AND ((b.customer_id = ? AND customer.role = 'customer')
                  OR (b.worker_id = ? AND worker.role = 'worker'))""",
        (booking_id, user_id, user_id),
    ).fetchone()


def _validated_message(value):
    if not isinstance(value, str):
        return None
    message = value.strip()
    if not message or len(message) > MAX_MESSAGE_LENGTH:
        return None
    return message


def _store_message(booking, user, message):
    """Persist one validated message and return its client-safe event data."""
    db = get_db()
    try:
        message_id = db.execute(
            insert(chat_messages)
            .values(booking_id=booking["id"], sender_id=user["id"], message=message)
            .returning(chat_messages.c.id)
        ).scalar()
        db.commit()
        stored = db.execute(
            "SELECT id, sent_at FROM chat_messages WHERE id = ?",
            (message_id,),
        ).fetchone()
    except SQLAlchemyError:
        db.rollback()
        return None
    return {
        "id": stored["id"],
        "booking_id": booking["id"],
        "sender_id": user["id"],
        "sender_name": user["full_name"],
        "message": message,
        "sent_at": stored["sent_at"],
    }


def _broadcast_message(message):
    """Send a saved message to all live clients in its booking room."""
    socketio = current_app.extensions.get("socketio")
    if socketio is not None:
        socketio.emit(
            "new_message",
            message,
            to=f"booking-{message['booking_id']}",
            namespace=CHAT_NAMESPACE,
        )


@chat_bp.get("/chats")
def inbox():
    """List bookings the signed-in customer or worker can chat about."""
    user = authenticated_user()
    if user is None:
        return redirect(url_for("auth.customer_login"))

    bookings = get_db().execute(
        """SELECT b.id, b.service_category, b.scheduled_at, b.status,
                  CASE WHEN b.customer_id = ? THEN worker.full_name
                       ELSE customer.full_name END AS other_name
           FROM bookings AS b
           JOIN users AS customer ON customer.id = b.customer_id
           JOIN users AS worker ON worker.id = b.worker_id
           WHERE (b.customer_id = ? AND customer.role = 'customer')
              OR (b.worker_id = ? AND worker.role = 'worker')
           ORDER BY b.created_at DESC, b.id DESC""",
        (user["id"], user["id"], user["id"]),
    ).fetchall()
    return render_template(
        "chat_inbox.html",
        bookings=bookings,
        csrf_token=csrf_token(),
    )


@chat_bp.get("/bookings/<int:booking_id>/chat")
def booking_chat(booking_id):
    """Render the history and chat controls for one participant booking."""
    user = authenticated_user()
    if user is None:
        return redirect(url_for("auth.customer_login"))

    booking = _booking_for_participant(booking_id, user["id"])
    if booking is None:
        abort(404)

    messages = get_db().execute(
        """SELECT m.id, m.sender_id, m.message, m.sent_at, u.full_name AS sender_name
           FROM chat_messages AS m
           JOIN users AS u ON u.id = m.sender_id
           WHERE m.booking_id = ?
           ORDER BY m.id""",
        (booking_id,),
    ).fetchall()
    chat_errors = get_flashed_messages(category_filter=["error"])
    other_name = booking["worker_name"] if user["id"] == booking["customer_id"] else booking["customer_name"]
    return render_template(
        "chat.html",
        booking=booking,
        messages=messages,
        other_name=other_name,
        current_user_id=user["id"],
        csrf_token=csrf_token(),
        chat_error=chat_errors[-1] if chat_errors else None,
    )


@chat_bp.post("/bookings/<int:booking_id>/chat/messages")
def send_message_fallback(booking_id):
    """Persist and broadcast a chat message when the browser socket is offline."""
    user = authenticated_user()
    if user is None:
        return redirect(url_for("auth.customer_login"))
    if not valid_csrf(request.form):
        abort(400)

    booking = _booking_for_participant(booking_id, user["id"])
    if booking is None:
        abort(404)
    message = _validated_message(request.form.get("message"))
    if message is None:
        flash("Enter a message of 1 to 1000 characters.", "error")
        return redirect(url_for("chat.booking_chat", booking_id=booking_id))

    saved = _store_message(booking, user, message)
    if saved is None:
        flash("Your message could not be saved. Please try again.", "error")
        return redirect(url_for("chat.booking_chat", booking_id=booking_id))
    _broadcast_message(saved)
    return redirect(url_for("chat.booking_chat", booking_id=booking_id))


def register_socketio_events(socketio):
    """Attach authenticated chat events to the supplied Socket.IO app."""

    def get_authorized_booking():
        user_id = session.get("user_id")
        try:
            booking_id = int(request.args.get("booking_id", ""))
        except (TypeError, ValueError):
            return None
        return _booking_for_participant(booking_id, user_id)

    @socketio.on("connect", namespace=CHAT_NAMESPACE)
    def connect_chat(auth=None):
        booking = get_authorized_booking()
        if booking is None:
            return False
        join_room(f"booking-{booking['id']}", namespace=CHAT_NAMESPACE)
        emit("chat_ready", {"booking_id": booking["id"]})

    @socketio.on("send_message", namespace=CHAT_NAMESPACE)
    def send_message(payload):
        booking = get_authorized_booking()
        if booking is None:
            emit("chat_error", {"error": "You are not authorized to access this chat."})
            return
        user = get_db().execute(
            "SELECT id, role, full_name FROM users WHERE id = ?",
            (session.get("user_id"),),
        ).fetchone()
        if user is None or not (
            (user["role"] == "customer" and user["id"] == booking["customer_id"])
            or (user["role"] == "worker" and user["id"] == booking["worker_id"])
        ):
            emit("chat_error", {"error": "You are not authorized to access this chat."})
            return
        message = _validated_message(payload.get("message") if isinstance(payload, dict) else None)
        if message is None:
            emit("chat_error", {"error": f"Enter a message of 1 to {MAX_MESSAGE_LENGTH} characters."})
            return

        saved = _store_message(booking, user, message)
        if saved is None:
            emit("chat_error", {"error": "Your message could not be saved. Please try again."})
            return

        socketio.emit(
            "new_message",
            saved,
            to=f"booking-{booking['id']}",
            namespace=CHAT_NAMESPACE,
        )

    @socketio.on("disconnect", namespace=CHAT_NAMESPACE)
    def disconnect_chat(reason=None):
        return None
