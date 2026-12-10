"""Booking authorization and live messaging tests."""

import tempfile
import unittest
from pathlib import Path

from flask import Flask, render_template, session
from flask_socketio import SocketIO

from config import Config
from database import init_app, init_db
from routes.auth import auth_bp
from routes.availability import availability_bp
from routes.bookings import bookings_bp
from routes.chat import chat_bp, register_socketio_events
from routes.services import services_bp


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class BookingChatTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        self.database_path = Path(handle.name)
        handle.close()
        self.app = Flask(
            "booking_chat_test",
            root_path=str(PROJECT_ROOT),
            template_folder=str(PROJECT_ROOT / "templates"),
            static_folder=str(PROJECT_ROOT / "static"),
        )
        self.app.config.from_object(Config)
        self.app.config.update(TESTING=True, DATABASE_PATH=self.database_path)
        init_app(self.app)
        self.app.register_blueprint(auth_bp)
        self.app.register_blueprint(availability_bp)
        self.app.register_blueprint(bookings_bp)
        self.app.register_blueprint(chat_bp)
        self.app.register_blueprint(services_bp)

        @self.app.get("/")
        def home():
            return render_template("home.html", account=session.get("account"))

        self.socketio = SocketIO(self.app, async_mode="threading")
        register_socketio_events(self.socketio)

        with self.app.app_context():
            init_db()
            from database import get_db

            db = get_db()
            db.execute(
                "INSERT INTO users(role, full_name, email, password_hash) VALUES ('customer', 'Customer One', 'customer@example.test', 'hash')"
            )
            self.customer_id = db.execute(
                "SELECT id FROM users WHERE email = 'customer@example.test'"
            ).fetchone()[0]
            db.execute(
                "INSERT INTO users(role, full_name, email, password_hash) VALUES ('customer', 'Customer Two', 'other@example.test', 'hash')"
            )
            self.other_customer_id = db.execute(
                "SELECT id FROM users WHERE email = 'other@example.test'"
            ).fetchone()[0]
            db.execute(
                "INSERT INTO users(role, full_name, email, password_hash) VALUES ('worker', 'Worker One', 'worker@example.test', 'hash')"
            )
            self.worker_id = db.execute(
                "SELECT id FROM users WHERE email = 'worker@example.test'"
            ).fetchone()[0]
            db.execute(
                "INSERT INTO worker_profiles(user_id, service_category) VALUES (?, 'Plumbing')",
                (self.worker_id,),
            )
            db.execute(
                "INSERT INTO users(role, full_name, email, password_hash) VALUES ('worker', 'Worker One', 'worker-duplicate@example.test', 'hash')"
            )
            self.duplicate_worker_id = db.execute(
                "SELECT id FROM users WHERE email = 'worker-duplicate@example.test'"
            ).fetchone()[0]
            db.execute(
                "INSERT INTO worker_profiles(user_id, service_category) VALUES (?, 'Plumbling')",
                (self.duplicate_worker_id,),
            )
            db.execute(
                """INSERT INTO bookings
                   (customer_id, worker_id, service_category, service_address,
                    scheduled_at, scheduled_end, estimated_cost, status)
                   VALUES (?, ?, 'Plumbing', '1 Main Street',
                           '2030-04-01T10:00:00+00:00', '2030-04-01T11:00:00+00:00',
                           100, 'confirmed')""",
                (self.customer_id, self.worker_id),
            )
            self.booking_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute(
                """INSERT INTO chat_messages(booking_id, sender_id, message)
                   VALUES (?, ?, 'Earlier message')""",
                (self.booking_id, self.customer_id),
            )
            db.commit()

    def tearDown(self):
        self.database_path.unlink(missing_ok=True)

    def signed_in_client(self, role, user_id, name):
        client = self.app.test_client()
        with client.session_transaction() as current_session:
            current_session["user_id"] = user_id
            current_session["role"] = role
            current_session["account"] = {"full_name": name, "role": role}
            current_session["csrf_token"] = "chat-test-csrf"
        return client

    def test_only_booking_participants_can_open_chat_and_history(self):
        path = f"/bookings/{self.booking_id}/chat"
        self.assertEqual(self.app.test_client().get(path).status_code, 302)
        customer = self.signed_in_client("customer", self.customer_id, "Customer One")
        worker = self.signed_in_client("worker", self.worker_id, "Worker One")
        outsider = self.signed_in_client("customer", self.other_customer_id, "Customer Two")

        customer_response = customer.get(path)
        worker_response = worker.get(path)
        self.assertEqual(customer_response.status_code, 200)
        self.assertEqual(worker_response.status_code, 200)
        self.assertIn(b"Earlier message", customer_response.data)
        self.assertIn(b"Earlier message", worker_response.data)
        self.assertIn(b"Worker One", customer_response.data)
        self.assertIn(b"Customer One", worker_response.data)
        self.assertIn(b"method=\"post\"", customer_response.data)
        self.assertIn(b"name=\"csrf_token\"", customer_response.data)
        self.assertIn(b"/chat/messages", customer_response.data)
        self.assertEqual(outsider.get(path).status_code, 404)
        self.assertIn(b"https://cdn.socket.io/4.8.4/socket.io.min.js", customer_response.data)
        chat_script = self.app.test_client().get("/static/js/chat.js")
        self.assertEqual(chat_script.status_code, 200)
        chat_script.close()

    def test_http_fallback_saves_message_and_broadcasts_to_connected_worker(self):
        customer = self.signed_in_client("customer", self.customer_id, "Customer One")
        worker = self.signed_in_client("worker", self.worker_id, "Worker One")
        worker_socket = self.socketio.test_client(
            self.app,
            namespace="/chat",
            flask_test_client=worker,
            query_string=f"booking_id={self.booking_id}",
        )
        self.assertTrue(worker_socket.is_connected("/chat"))
        worker_socket.get_received("/chat")

        outsider = self.signed_in_client("customer", self.other_customer_id, "Customer Two")
        self.assertEqual(
            outsider.post(
                f"/bookings/{self.booking_id}/chat/messages",
                data={"csrf_token": "chat-test-csrf", "message": "Not allowed"},
            ).status_code,
            404,
        )
        self.assertEqual(
            customer.post(
                f"/bookings/{self.booking_id}/chat/messages",
                data={"message": "Missing CSRF"},
            ).status_code,
            400,
        )

        response = customer.post(
            f"/bookings/{self.booking_id}/chat/messages",
            data={"csrf_token": "chat-test-csrf", "message": "Sent over the fallback."},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"/bookings/{self.booking_id}/chat", response.headers["Location"])
        events = worker_socket.get_received("/chat")
        delivered = [
            event["args"][0]
            for event in events
            if event["name"] == "new_message"
        ]
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]["message"], "Sent over the fallback.")

        with self.app.app_context():
            from database import get_db

            stored = get_db().execute(
                "SELECT sender_id, message FROM chat_messages WHERE booking_id = ? ORDER BY id DESC LIMIT 1",
                (self.booking_id,),
            ).fetchone()
            self.assertEqual(tuple(stored), (self.customer_id, "Sent over the fallback."))
        customer_response = customer.get(response.headers["Location"])
        self.assertIn(b"Sent over the fallback.", customer_response.data)
        worker_socket.disconnect(namespace="/chat")

    def test_chat_inbox_lists_only_the_signed_in_users_bookings(self):
        customer = self.signed_in_client("customer", self.customer_id, "Customer One")
        worker = self.signed_in_client("worker", self.worker_id, "Worker One")
        outsider = self.signed_in_client("customer", self.other_customer_id, "Customer Two")
        customer_response = customer.get("/chats")
        worker_response = worker.get("/chats")
        outsider_response = outsider.get("/chats")

        self.assertEqual(customer_response.status_code, 200)
        self.assertIn(b"Worker One", customer_response.data)
        self.assertIn(f"/bookings/{self.booking_id}/chat".encode(), customer_response.data)
        self.assertIn(b"Generate OTP", customer_response.data)
        self.assertIn(f"/bookings/{self.booking_id}/completion-otp".encode(), customer_response.data)
        self.assertEqual(worker_response.status_code, 200)
        self.assertIn(b"Customer One", worker_response.data)
        self.assertIn(b"Verify OTP", worker_response.data)
        self.assertEqual(outsider_response.status_code, 200)
        self.assertIn(b"No booking conversations yet", outsider_response.data)
        self.assertNotIn(b"Worker One", outsider_response.data)

    def test_booking_and_chat_are_linked_to_assigned_worker_account_id(self):
        with self.app.app_context():
            from database import get_db

            booking = get_db().execute(
                "SELECT customer_id, worker_id FROM bookings WHERE id = ?",
                (self.booking_id,),
            ).fetchone()
            self.assertEqual(tuple(booking), (self.customer_id, self.worker_id))
            self.assertNotEqual(self.worker_id, self.duplicate_worker_id)

        customer = self.signed_in_client("customer", self.customer_id, "Customer One")
        assigned_worker = self.signed_in_client("worker", self.worker_id, "Worker One")
        same_name_worker = self.signed_in_client(
            "worker", self.duplicate_worker_id, "Worker One"
        )
        self.assertIn(b"Worker One", customer.get("/chats").data)
        self.assertIn(
            f"/bookings/{self.booking_id}/chat".encode(),
            assigned_worker.get("/chats").data,
        )
        self.assertIn(b"Earlier message", assigned_worker.get(
            f"/bookings/{self.booking_id}/chat"
        ).data)
        self.assertIn(b"No booking conversations yet", same_name_worker.get("/chats").data)
        self.assertEqual(
            same_name_worker.get(f"/bookings/{self.booking_id}/chat").status_code,
            404,
        )

    def test_socket_chat_persists_and_delivers_messages_to_both_participants(self):
        customer = self.signed_in_client("customer", self.customer_id, "Customer One")
        worker = self.signed_in_client("worker", self.worker_id, "Worker One")
        customer_socket = self.socketio.test_client(
            self.app,
            namespace="/chat",
            flask_test_client=customer,
            query_string=f"booking_id={self.booking_id}",
        )
        worker_socket = self.socketio.test_client(
            self.app,
            namespace="/chat",
            flask_test_client=worker,
            query_string=f"booking_id={self.booking_id}",
        )
        self.assertTrue(customer_socket.is_connected("/chat"))
        self.assertTrue(worker_socket.is_connected("/chat"))
        customer_socket.get_received("/chat")
        worker_socket.get_received("/chat")

        customer_socket.emit(
            "send_message", {"message": "  I will be there at ten.  "}, namespace="/chat"
        )
        customer_events = customer_socket.get_received("/chat")
        worker_events = worker_socket.get_received("/chat")
        sent_by_customer = [
            event["args"][0]
            for event in customer_events
            if event["name"] == "new_message"
        ]
        received_by_worker = [
            event["args"][0]
            for event in worker_events
            if event["name"] == "new_message"
        ]
        self.assertEqual(len(sent_by_customer), 1)
        self.assertEqual(len(received_by_worker), 1)
        self.assertEqual(sent_by_customer[0]["message"], "I will be there at ten.")
        self.assertEqual(received_by_worker[0], sent_by_customer[0])
        self.assertEqual(sent_by_customer[0]["sender_id"], self.customer_id)

        with self.app.app_context():
            from database import get_db

            row = get_db().execute(
                "SELECT booking_id, sender_id, message FROM chat_messages WHERE id = ?",
                (sent_by_customer[0]["id"],),
            ).fetchone()
            self.assertEqual(
                tuple(row),
                (self.booking_id, self.customer_id, "I will be there at ten."),
            )

        customer_socket.disconnect(namespace="/chat")
        worker_socket.disconnect(namespace="/chat")

    def test_connection_authorization_and_message_content_validation(self):
        outsider = self.signed_in_client("customer", self.other_customer_id, "Customer Two")
        rejected = self.socketio.test_client(
            self.app,
            namespace="/chat",
            flask_test_client=outsider,
            query_string=f"booking_id={self.booking_id}",
        )
        self.assertFalse(rejected.is_connected("/chat"))

        customer = self.signed_in_client("customer", self.customer_id, "Customer One")
        socket_client = self.socketio.test_client(
            self.app,
            namespace="/chat",
            flask_test_client=customer,
            query_string=f"booking_id={self.booking_id}",
        )
        self.assertTrue(socket_client.is_connected("/chat"))
        socket_client.get_received("/chat")

        socket_client.emit("send_message", {"message": "   "}, namespace="/chat")
        socket_client.emit("send_message", {"message": ["not", "text"]}, namespace="/chat")
        socket_client.emit("send_message", {"message": "x" * 1001}, namespace="/chat")
        errors = [
            event["args"][0]["error"]
            for event in socket_client.get_received("/chat")
            if event["name"] == "chat_error"
        ]
        self.assertEqual(len(errors), 3)
        self.assertTrue(all("message" in error.lower() for error in errors))

        with self.app.app_context():
            from database import get_db

            self.assertEqual(
                get_db().execute(
                    "SELECT COUNT(*) FROM chat_messages WHERE booking_id = ?",
                    (self.booking_id,),
                ).fetchone()[0],
                1,
            )
        socket_client.disconnect(namespace="/chat")

    def test_messages_are_rendered_as_text_and_foreign_booking_is_not_accessible(self):
        with self.app.app_context():
            from database import get_db

            db = get_db()
            db.execute(
                "UPDATE chat_messages SET message = '<script>alert(1)</script>' WHERE booking_id = ?",
                (self.booking_id,),
            )
            db.commit()
        customer = self.signed_in_client("customer", self.customer_id, "Customer One")
        response = customer.get(f"/bookings/{self.booking_id}/chat")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"&lt;script&gt;", response.data)
        self.assertNotIn(b"<script>alert(1)</script>", response.data)
        self.assertFalse(
            self.socketio.test_client(
                self.app,
                namespace="/chat",
                flask_test_client=customer,
                query_string="booking_id=999999",
            ).is_connected("/chat")
        )


if __name__ == "__main__":
    unittest.main()
