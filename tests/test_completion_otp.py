"""Service completion OTP generation, authorization, and verification tests."""

from datetime import datetime, timedelta, timezone
import re
import tempfile
import unittest
from pathlib import Path

from flask import Flask, render_template, session
from werkzeug.security import check_password_hash

from config import Config
from database import init_app, init_db
from routes.auth import auth_bp
from routes.availability import availability_bp
from routes.bookings import bookings_bp
from routes.chat import chat_bp
from routes.services import services_bp


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class CompletionOtpTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        self.database_path = Path(handle.name)
        handle.close()
        self.app = Flask(
            "completion_otp_test",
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
                """INSERT INTO users(role, full_name, email, password_hash)
                   VALUES ('worker', 'Worker Two', 'worker2@example.test', 'hash')"""
            )
            self.other_worker_id = db.execute(
                "SELECT id FROM users WHERE email = 'worker2@example.test'"
            ).fetchone()[0]
            db.execute(
                "INSERT INTO worker_profiles(user_id, service_category) VALUES (?, 'Plumbing')",
                (self.other_worker_id,),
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
            db.commit()

    def tearDown(self):
        self.database_path.unlink(missing_ok=True)

    def signed_in_client(self, role, user_id, name):
        client = self.app.test_client()
        with client.session_transaction() as current_session:
            current_session["user_id"] = user_id
            current_session["role"] = role
            current_session["account"] = {"full_name": name, "role": role}
            current_session["csrf_token"] = "completion-test-csrf"
        return client

    def generate_otp(self, client=None):
        client = client or self.signed_in_client(
            "customer", self.customer_id, "Customer One"
        )
        response = client.post(
            f"/bookings/{self.booking_id}/completion-otp",
            data={"csrf_token": "completion-test-csrf"},
        )
        return response, re.search(rb'data-issued-otp>(\d{6})<', response.data).group(1).decode()

    def booking(self):
        with self.app.app_context():
            from database import get_db

            return get_db().execute(
                "SELECT status, otp_hash, otp_expires_at FROM bookings WHERE id = ?",
                (self.booking_id,),
            ).fetchone()

    def test_secure_otp_generation_hash_storage_and_expiry(self):
        response, otp = self.generate_otp()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertRegex(otp, r"^\d{6}$")

        booking = self.booking()
        self.assertEqual(booking["status"], "confirmed")
        self.assertNotEqual(booking["otp_hash"], otp)
        self.assertTrue(check_password_hash(booking["otp_hash"], otp))
        expiry = datetime.fromisoformat(booking["otp_expires_at"])
        remaining = expiry - datetime.now(timezone.utc)
        self.assertGreater(remaining.total_seconds(), 0)
        self.assertLessEqual(remaining, timedelta(minutes=15, seconds=2))

        duplicate = self.signed_in_client("customer", self.customer_id, "Customer One")
        duplicate_response = duplicate.post(
            f"/bookings/{self.booking_id}/completion-otp",
            data={"csrf_token": "completion-test-csrf"},
        )
        self.assertEqual(duplicate_response.status_code, 409)
        self.assertEqual(self.booking()["otp_hash"], booking["otp_hash"])

    def test_expired_code_is_rejected_and_customer_can_generate_a_fresh_code(self):
        _, old_code = self.generate_otp()
        with self.app.app_context():
            from database import get_db

            expired = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(
                timespec="seconds"
            )
            get_db().execute(
                "UPDATE bookings SET otp_expires_at = ? WHERE id = ?",
                (expired, self.booking_id),
            )
            get_db().commit()

        worker = self.signed_in_client("worker", self.worker_id, "Worker One")
        rejected = worker.post(
            f"/bookings/{self.booking_id}/completion-verify",
            data={"csrf_token": "completion-test-csrf", "otp": old_code},
        )
        self.assertEqual(rejected.status_code, 400)
        self.assertIn(b"incorrect or expired", rejected.data)
        self.assertEqual(self.booking()["status"], "confirmed")

        fresh_response, fresh_code = self.generate_otp()
        self.assertEqual(fresh_response.status_code, 200)
        self.assertNotEqual(old_code, fresh_code)

    def test_wrong_code_does_not_complete_booking_or_consume_current_code(self):
        _, otp = self.generate_otp()
        wrong_code = "000000" if otp != "000000" else "000001"
        worker = self.signed_in_client("worker", self.worker_id, "Worker One")
        response = worker.post(
            f"/bookings/{self.booking_id}/completion-verify",
            data={"csrf_token": "completion-test-csrf", "otp": wrong_code},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"incorrect or expired", response.data)
        booking = self.booking()
        self.assertEqual(booking["status"], "confirmed")
        self.assertIsNotNone(booking["otp_hash"])
        self.assertIsNotNone(booking["otp_expires_at"])

    def test_only_assigned_customer_and_worker_can_generate_or_verify(self):
        path = f"/bookings/{self.booking_id}/completion"
        self.assertEqual(self.app.test_client().get(path).status_code, 302)
        other_customer = self.signed_in_client(
            "customer", self.other_customer_id, "Customer Two"
        )
        other_worker = self.signed_in_client(
            "worker", self.other_worker_id, "Worker Two"
        )
        assigned_worker = self.signed_in_client(
            "worker", self.worker_id, "Worker One"
        )
        assigned_customer = self.signed_in_client(
            "customer", self.customer_id, "Customer One"
        )

        chat_entry = assigned_customer.get("/chats")
        self.assertIn(
            f"/bookings/{self.booking_id}/completion-otp".encode(), chat_entry.data
        )
        self.assertIn(b"Generate OTP", chat_entry.data)
        self.assertEqual(other_customer.get(path).status_code, 404)
        self.assertEqual(other_worker.get(path).status_code, 404)
        self.assertEqual(
            assigned_worker.post(
                f"/bookings/{self.booking_id}/completion-otp",
                data={"csrf_token": "completion-test-csrf"},
            ).status_code,
            404,
        )
        self.assertEqual(
            assigned_customer.post(
                f"/bookings/{self.booking_id}/completion-verify",
                data={"csrf_token": "completion-test-csrf", "otp": "123456"},
            ).status_code,
            404,
        )
        self.assertEqual(
            other_worker.post(
                f"/bookings/{self.booking_id}/completion-verify",
                data={"csrf_token": "completion-test-csrf", "otp": "123456"},
            ).status_code,
            404,
        )

    def test_correct_code_completes_booking_once_and_cannot_be_reused(self):
        issued_response, otp = self.generate_otp()
        self.assertIn(b"Your verification code", issued_response.data)
        worker = self.signed_in_client("worker", self.worker_id, "Worker One")
        verification_page = worker.get(f"/bookings/{self.booking_id}/completion")
        self.assertEqual(verification_page.status_code, 200)
        self.assertIn(b'name="otp"', verification_page.data)
        path = f"/bookings/{self.booking_id}/completion-verify"
        response = worker.post(
            path,
            data={"csrf_token": "completion-test-csrf", "otp": otp},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"/bookings/{self.booking_id}/completion", response.headers["Location"])
        booking = self.booking()
        self.assertEqual(booking["status"], "completed")
        self.assertIsNone(booking["otp_hash"])
        self.assertIsNone(booking["otp_expires_at"])

        completed_page = worker.get(f"/bookings/{self.booking_id}/completion")
        self.assertEqual(completed_page.status_code, 200)
        self.assertIn(b"Booking completed", completed_page.data)
        repeated = worker.post(
            path,
            data={"csrf_token": "completion-test-csrf", "otp": otp},
        )
        self.assertEqual(repeated.status_code, 409)
        self.assertEqual(self.booking()["status"], "completed")

    def test_completed_booking_does_not_show_generate_otp_action(self):
        with self.app.app_context():
            from database import get_db

            db = get_db()
            db.execute("UPDATE bookings SET status = 'completed' WHERE id = ?", (self.booking_id,))
            db.commit()
        customer = self.signed_in_client("customer", self.customer_id, "Customer One")
        response = customer.get("/chats")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"Generate OTP", response.data)
        self.assertIn(b"Service completion", response.data)

    def test_csrf_and_malformed_codes_are_rejected(self):
        self.assertEqual(
            self.signed_in_client("customer", self.customer_id, "Customer One")
            .post(f"/bookings/{self.booking_id}/completion-otp")
            .status_code,
            400,
        )
        _, otp = self.generate_otp()
        worker = self.signed_in_client("worker", self.worker_id, "Worker One")
        response = worker.post(
            f"/bookings/{self.booking_id}/completion-verify",
            data={"csrf_token": "completion-test-csrf", "otp": "12AB56"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.booking()["status"], "confirmed")
        self.assertIsNotNone(otp)


if __name__ == "__main__":
    unittest.main()
