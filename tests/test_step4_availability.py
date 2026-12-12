"""Calendar, booking, and service-matching tests for Step 4."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import sqlite3
import tempfile
import unittest
from pathlib import Path

from flask import Flask, render_template, session

from config import Config
from database import init_app, init_db
from routes.auth import auth_bp
from routes.availability import availability_bp
from routes.bookings import bookings_bp
from routes.chat import chat_bp
from routes.services import services_bp


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Step4AvailabilityTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        self.database_path = Path(handle.name)
        handle.close()
        self.app = Flask(
            "step4_availability_test",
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
                "INSERT INTO users(role,full_name,email,password_hash) VALUES ('customer','Customer','customer@example.test','hash')"
            )
            self.customer_id = db.execute(
                "SELECT id FROM users WHERE email='customer@example.test'"
            ).fetchone()[0]
            db.execute(
                "INSERT INTO users(role,full_name,email,password_hash) VALUES ('worker','Worker One','worker1@example.test','hash')"
            )
            self.worker_id = db.execute(
                "SELECT id FROM users WHERE email='worker1@example.test'"
            ).fetchone()[0]
            db.execute(
                "INSERT INTO worker_profiles(user_id,service_category,hourly_rate,latitude,longitude) VALUES (?, 'Plumbing', 120, 0, 0)",
                (self.worker_id,),
            )
            db.execute(
                "INSERT INTO users(role,full_name,email,password_hash) VALUES ('worker','Worker Two','worker2@example.test','hash')"
            )
            self.other_worker_id = db.execute(
                "SELECT id FROM users WHERE email='worker2@example.test'"
            ).fetchone()[0]
            db.execute(
                "INSERT INTO worker_profiles(user_id,service_category,hourly_rate) VALUES (?, 'Plumbing', 150)",
                (self.other_worker_id,),
            )
            db.commit()

        future = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(days=2)
        future = future.replace(minute=0) + timedelta(hours=1)
        self.start = future
        self.start_local = future.strftime("%Y-%m-%dT%H:%M")
        self.end = future + timedelta(hours=3)
        self.end_local = self.end.strftime("%Y-%m-%dT%H:%M")

    def tearDown(self):
        self.database_path.unlink(missing_ok=True)

    def signed_in_client(self, role, user_id):
        client = self.app.test_client()
        with client.session_transaction() as current_session:
            current_session["user_id"] = user_id
            current_session["role"] = role
            current_session["account"] = {"full_name": "Test", "role": role}
            current_session["csrf_token"] = "test-csrf-token"
        return client

    def add_slot(self, client, starts_at=None, ends_at=None):
        return client.post(
            "/availability/slots",
            data={
                "csrf_token": "test-csrf-token",
                "starts_at": starts_at or self.start_local,
                "ends_at": ends_at or self.end_local,
                "start_offset": "0",
                "end_offset": "0",
            },
            follow_redirects=True,
        )

    def test_worker_can_add_view_and_remove_owned_slots(self):
        worker = self.signed_in_client("worker", self.worker_id)
        response = self.add_slot(worker)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Availability slot added", response.data)
        week_of = self.start.date().isoformat()
        response = worker.get(f"/availability?week_of={week_of}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Loading local time", response.data)

        from database import get_db

        with self.app.app_context():
            slot_id = get_db().execute(
                "SELECT id FROM worker_availability WHERE worker_id = ?", (self.worker_id,)
            ).fetchone()[0]
        response = worker.post(
            f"/availability/slots/{slot_id}/delete",
            data={"csrf_token": "test-csrf-token"},
            follow_redirects=True,
        )
        self.assertIn(b"Availability slot removed", response.data)

        owner = self.signed_in_client("worker", self.worker_id)
        self.add_slot(owner)
        with self.app.app_context():
            slot_id = get_db().execute(
                "SELECT id FROM worker_availability WHERE worker_id = ?", (self.worker_id,)
            ).fetchone()[0]
        other_worker = self.signed_in_client("worker", self.other_worker_id)
        response = other_worker.post(
            f"/availability/slots/{slot_id}/delete",
            data={"csrf_token": "test-csrf-token"},
            follow_redirects=True,
        )
        self.assertIn(b"not found on your calendar", response.data)

    def test_slot_overlap_is_rejected_but_adjacent_slot_is_allowed(self):
        worker = self.signed_in_client("worker", self.worker_id)
        self.add_slot(worker)
        overlap_start = (self.start + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        overlap_end = (self.end + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        response = self.add_slot(worker, overlap_start, overlap_end)
        self.assertIn(b"overlaps another availability slot", response.data)

        adjacent_start = self.end_local
        adjacent_end = (self.end + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        response = self.add_slot(worker, adjacent_start, adjacent_end)
        self.assertIn(b"Availability slot added", response.data)

    def test_calendar_role_and_csrf_protection(self):
        customer = self.signed_in_client("customer", self.customer_id)
        response = customer.get("/availability")
        self.assertEqual(response.status_code, 302)
        response = customer.post("/availability/slots", data={"csrf_token": "test-csrf-token"})
        self.assertEqual(response.status_code, 302)

        worker = self.signed_in_client("worker", self.worker_id)
        response = worker.post(
            "/availability/slots",
            data={"starts_at": self.start_local, "ends_at": self.end_local},
            follow_redirects=True,
        )
        self.assertIn(b"form session expired", response.data)

    def test_invalid_slot_times_are_rejected(self):
        worker = self.signed_in_client("worker", self.worker_id)
        reversed_end = (self.start - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        response = self.add_slot(worker, self.start_local, reversed_end)
        self.assertIn(b"slot end must be after its start", response.data)

        past = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        response = self.add_slot(worker, past, self.start_local)
        self.assertIn(b"must start in the future", response.data)

        response = worker.post(
            "/availability/slots",
            data={
                "csrf_token": "test-csrf-token",
                "starts_at": self.start_local,
                "ends_at": self.end_local,
                "start_offset": "1000",
                "end_offset": "0",
            },
            follow_redirects=True,
        )
        self.assertIn(b"time zone offset is invalid", response.data)

    def test_requested_time_validation_and_slot_filtering(self):
        worker = self.signed_in_client("worker", self.worker_id)
        self.add_slot(worker)
        customer = self.signed_in_client("customer", self.customer_id)

        invalid_queries = (
            ("requested_at=not-a-date&timezone_offset=0", b"Enter a valid date and time"),
            (f"requested_at={self.start_local}", b"Enter a valid date and time"),
            ("requested_at=2020-01-01T10%3A00&timezone_offset=0", b"Choose a future date and time"),
        )
        for query, message in invalid_queries:
            response = customer.get(
                f"/services?service_category=Plumbing&duration_hours=1&{query}"
            )
            self.assertIn(message, response.data)

        response = customer.get(
            f"/services?service_category=Plumbing&duration_hours=1.1&requested_at={self.start_local}&timezone_offset=0"
        )
        self.assertIn(b"Duration must use 15-minute increments", response.data)

        outside_slot = (self.end + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        response = customer.get(
            f"/services?service_category=Plumbing&duration_hours=1&requested_at={outside_slot}&timezone_offset=0"
        )
        self.assertIn(b"No plumbing pros available at that time", response.data)
        self.assertIn(b"No open slot at selected time", response.data)

    def test_time_specific_matching_and_booking_end_time(self):
        worker = self.signed_in_client("worker", self.worker_id)
        self.add_slot(worker)
        local_search = self.start.strftime("%Y-%m-%dT%H:%M")
        customer = self.signed_in_client("customer", self.customer_id)
        response = customer.get(
            f"/services?service_category=Plumbing&duration_hours=1&requested_at={local_search}&timezone_offset=0"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Worker One", response.data)
        self.assertIn(b"Available for selected time", response.data)

        with customer.session_transaction() as current_session:
            csrf = current_session["csrf_token"]
        start_text = self.start.isoformat(timespec="seconds")
        response = customer.post(
            "/bookings/request",
            data={
                "csrf_token": csrf,
                "worker_id": self.worker_id,
                "service_category": "Plumbing",
                "requested_start": start_text,
                "duration_hours": "1.5",
                "service_address": "123 Test Street",
            },
        )
        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.database_path)
        try:
            booking = connection.execute(
                "SELECT scheduled_at, scheduled_end, estimated_cost, status FROM bookings"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(booking[0], start_text)
        self.assertEqual(booking[1], (self.start + timedelta(hours=1.5)).isoformat(timespec="seconds"))
        self.assertEqual(booking[2:], (180, "pending"))

    def test_booking_rechecks_slot_and_rejects_overlaps_but_allows_adjacent(self):
        worker = self.signed_in_client("worker", self.worker_id)
        self.add_slot(worker)
        customer = self.signed_in_client("customer", self.customer_id)

        def request_booking(start, duration="1"):
            return customer.post(
                "/bookings/request",
                data={
                    "csrf_token": "test-csrf-token",
                    "worker_id": str(self.worker_id),
                    "service_category": "Plumbing",
                    "requested_start": start.isoformat(timespec="seconds"),
                    "duration_hours": duration,
                    "service_address": "123 Test Street",
                },
            )

        self.assertEqual(request_booking(self.start).status_code, 302)
        conflict = request_booking(self.start + timedelta(minutes=30))
        with customer.session_transaction() as current_session:
            self.assertTrue(current_session.get("_flashes"))
        self.assertEqual(conflict.status_code, 302)
        adjacent = request_booking(self.start + timedelta(hours=1))
        self.assertEqual(adjacent.status_code, 302)
        connection = sqlite3.connect(self.database_path)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 2)
        finally:
            connection.close()

    def test_reserved_slot_cannot_be_removed_and_completed_booking_releases_time(self):
        worker = self.signed_in_client("worker", self.worker_id)
        self.add_slot(worker)
        customer = self.signed_in_client("customer", self.customer_id)
        customer.post(
            "/bookings/request",
            data={
                "csrf_token": "test-csrf-token",
                "worker_id": str(self.worker_id),
                "service_category": "Plumbing",
                "requested_start": self.start.isoformat(timespec="seconds"),
                "duration_hours": "1",
                "service_address": "123 Test Street",
            },
        )
        with self.app.app_context():
            from database import get_db

            db = get_db()
            slot_id = db.execute(
                "SELECT id FROM worker_availability WHERE worker_id = ?", (self.worker_id,)
            ).fetchone()[0]
        response = worker.post(
            f"/availability/slots/{slot_id}/delete",
            data={"csrf_token": "test-csrf-token"},
            follow_redirects=True,
        )
        self.assertIn(b"active booking", response.data)

        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute("UPDATE bookings SET status='completed'")
            connection.commit()
        finally:
            connection.close()
        response = worker.post(
            f"/availability/slots/{slot_id}/delete",
            data={"csrf_token": "test-csrf-token"},
            follow_redirects=True,
        )
        self.assertIn(b"Availability slot removed", response.data)

    def test_simultaneous_requests_reserve_only_once(self):
        worker = self.signed_in_client("worker", self.worker_id)
        self.add_slot(worker)
        barrier = __import__("threading").Barrier(2)

        def submit():
            customer = self.signed_in_client("customer", self.customer_id)
            barrier.wait()
            return customer.post(
                "/bookings/request",
                data={
                    "csrf_token": "test-csrf-token",
                    "worker_id": str(self.worker_id),
                    "service_category": "Plumbing",
                    "requested_start": self.start.isoformat(timespec="seconds"),
                    "duration_hours": "1",
                    "service_address": "123 Test Street",
                },
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(lambda _index: submit(), range(2)))
        self.assertEqual(statuses, [302, 302])
        connection = sqlite3.connect(self.database_path)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 1)
        finally:
            connection.close()

    def test_customer_role_is_required_to_create_booking(self):
        worker = self.signed_in_client("worker", self.worker_id)
        response = worker.post("/bookings/request", data={"csrf_token": "test-csrf-token"})
        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.database_path)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 0)
        finally:
            connection.close()

        customer = self.signed_in_client("customer", self.customer_id)
        response = customer.post(
            "/bookings/request",
            data={
                "worker_id": str(self.worker_id),
                "service_category": "Plumbing",
                "requested_start": self.start.isoformat(timespec="seconds"),
                "duration_hours": "1",
                "service_address": "123 Test Street",
            },
        )
        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.database_path)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 0)
        finally:
            connection.close()

    def test_step3_estimates_locations_ratings_and_alternatives_remain_available(self):
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute(
                """INSERT INTO bookings
                   (customer_id, worker_id, service_category, service_address,
                    scheduled_at, scheduled_end, estimated_cost, status)
                   VALUES (?, ?, 'Plumbing', 'Review address', '2030-01-01T10:00:00+00:00',
                           '2030-01-01T11:00:00+00:00', 120, 'completed')""",
                (self.customer_id, self.worker_id),
            )
            booking_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
            connection.execute(
                "INSERT INTO reviews(booking_id,customer_id,worker_id,rating,review_text) VALUES (?,?,?,4,'Good work')",
                (booking_id, self.customer_id, self.worker_id),
            )
            connection.commit()
        finally:
            connection.close()
        client = self.app.test_client()
        response = client.get(
            "/services?service_category=Plumbing&duration_hours=2&latitude=0&longitude=0"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"240.00", response.data)
        self.assertIn(b"300.00", response.data)
        self.assertIn("★ 4.0".encode(), response.data)
        self.assertIn(b"0.0 km away", response.data)
        self.assertIn(b"Alternative pros", response.data)
        self.assertIn(b"Worker Two", response.data)

    def test_customer_and_worker_registration_and_login_regression(self):
        customer = self.app.test_client()
        response = customer.get("/auth/customer/register")
        self.assertEqual(response.status_code, 200)
        with customer.session_transaction() as current_session:
            token = current_session["csrf_token"]
        response = customer.post(
            "/auth/customer/register",
            data={
                "csrf_token": token,
                "full_name": "Registered Customer",
                "email": "new-customer@example.test",
                "password": "secure-pass-123",
                "confirm_password": "secure-pass-123",
            },
        )
        self.assertEqual(response.status_code, 302)
        with customer.session_transaction() as current_session:
            self.assertEqual(current_session["role"], "customer")

        customer_login = self.app.test_client()
        customer_login.get("/auth/customer/login")
        with customer_login.session_transaction() as current_session:
            token = current_session["csrf_token"]
        response = customer_login.post(
            "/auth/customer/login",
            data={"csrf_token": token, "email": "NEW-CUSTOMER@example.test", "password": "secure-pass-123"},
        )
        self.assertEqual(response.status_code, 302)
        with customer_login.session_transaction() as current_session:
            self.assertEqual(current_session["role"], "customer")

        worker = self.app.test_client()
        worker.get("/auth/worker/register")
        with worker.session_transaction() as current_session:
            token = current_session["csrf_token"]
        response = worker.post(
            "/auth/worker/register",
            data={
                "csrf_token": token,
                "full_name": "Registered Worker",
                "email": "new-worker@example.test",
                "service_category": "Painting",
                "hourly_rate": "350",
                "latitude": "12.9",
                "longitude": "77.6",
                "password": "secure-pass-456",
                "confirm_password": "secure-pass-456",
            },
        )
        self.assertEqual(response.status_code, 302)
        worker_login = self.app.test_client()
        worker_login.get("/auth/worker/login")
        with worker_login.session_transaction() as current_session:
            token = current_session["csrf_token"]
        response = worker_login.post(
            "/auth/worker/login",
            data={"csrf_token": token, "email": "new-worker@example.test", "password": "secure-pass-456"},
        )
        self.assertEqual(response.status_code, 302)
        with worker_login.session_transaction() as current_session:
            self.assertEqual(current_session["role"], "worker")


if __name__ == "__main__":
    unittest.main()
