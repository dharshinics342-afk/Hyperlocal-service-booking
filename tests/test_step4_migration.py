"""Migration tests for the Step 4 additive SQLite changes."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from flask import Flask

from config import Config
from database import init_app, init_db


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Step4MigrationTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        self.database_path = Path(handle.name)
        handle.close()
        self.app = Flask(
            "step4_migration_test",
            root_path=str(PROJECT_ROOT),
            template_folder=str(PROJECT_ROOT / "templates"),
        )
        self.app.config.from_object(Config)
        self.app.config.update(TESTING=True, DATABASE_PATH=self.database_path)
        init_app(self.app)

    def tearDown(self):
        self.database_path.unlink(missing_ok=True)

    def make_legacy_database(self):
        schema = (PROJECT_ROOT / "schema.sql").read_text(encoding="utf-8")
        schema = schema.replace("    scheduled_end TEXT,\n", "")
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.executescript(schema)
            connection.execute(
                """INSERT INTO users(role, full_name, email, password_hash, phone)
                   VALUES ('customer', 'Customer One', 'customer@example.test', 'hash-c', '5550001')"""
            )
            customer_id = connection.execute(
                "SELECT id FROM users WHERE email='customer@example.test'"
            ).fetchone()[0]
            connection.execute(
                """INSERT INTO users(role, full_name, email, password_hash, phone)
                   VALUES ('worker', 'Worker One', 'worker@example.test', 'hash-w', '5550002')"""
            )
            worker_id = connection.execute(
                "SELECT id FROM users WHERE email='worker@example.test'"
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO worker_profiles(user_id, service_category, hourly_rate, latitude, longitude) VALUES (?, 'Plumbing', 500, 12.9, 77.6)",
                (worker_id,),
            )
            connection.execute(
                """INSERT INTO bookings
                   (customer_id, worker_id, service_category, service_address, scheduled_at,
                    estimated_cost, status, otp_hash, otp_expires_at)
                   VALUES (?, ?, 'Plumbing', 'Old address', '2030-04-01 10:00', 500,
                           'pending', 'preserved-otp-hash', '2030-04-01 10:30')""",
                (customer_id, worker_id),
            )
            connection.execute(
                """INSERT INTO worker_availability(worker_id, starts_at, ends_at)
                   VALUES (?, '2030-04-01T09:00:00+00:00', '2030-04-01T12:00:00+00:00')""",
                (worker_id,),
            )
            booking_id = connection.execute("SELECT id FROM bookings").fetchone()[0]
            connection.execute(
                "INSERT INTO reviews(booking_id, customer_id, worker_id, rating, review_text) VALUES (?, ?, ?, 5, 'Preserved review')",
                (booking_id, customer_id, worker_id),
            )
            connection.execute(
                "INSERT INTO chat_messages(booking_id, sender_id, message) VALUES (?, ?, 'Preserved chat')",
                (booking_id, customer_id),
            )
            connection.commit()
        finally:
            connection.close()

    def test_legacy_data_is_preserved_and_migration_is_repeatable(self):
        self.make_legacy_database()
        with self.app.app_context():
            init_db()
            init_db()
            from database import get_db

            db = get_db()
            booking = db.execute(
                """SELECT scheduled_at, scheduled_end, status, otp_hash, otp_expires_at
                   FROM bookings"""
            ).fetchone()
            self.assertEqual(booking[0], "2030-04-01 10:00")
            self.assertIsNone(booking[1])
            self.assertEqual(booking[2:], ("pending", "preserved-otp-hash", "2030-04-01 10:30"))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM users").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM worker_profiles").fetchone()[0], 1)
            self.assertEqual(
                tuple(db.execute("SELECT email, phone FROM users WHERE role='customer'").fetchone()),
                ("customer@example.test", "5550001"),
            )
            self.assertEqual(
                tuple(db.execute("SELECT service_category, hourly_rate, latitude, longitude FROM worker_profiles").fetchone()),
                ("Plumbing", 500.0, 12.9, 77.6),
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM worker_availability").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT review_text FROM reviews").fetchone()[0], "Preserved review")
            self.assertEqual(db.execute("SELECT message FROM chat_messages").fetchone()[0], "Preserved chat")
            from services.scheduling import worker_available_for_slot

            self.assertFalse(
                worker_available_for_slot(
                    db,
                    db.execute("SELECT user_id FROM worker_profiles").fetchone()[0],
                    "2030-04-01T09:30:00+00:00",
                    "2030-04-01T10:00:00+00:00",
                )
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(bookings)")}
            self.assertIn("scheduled_end", columns)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_fresh_schema_contains_booking_end_time_and_guards(self):
        with self.app.app_context():
            init_db()
            from database import get_db

            db = get_db()
            columns = {row[1] for row in db.execute("PRAGMA table_info(bookings)")}
            self.assertIn("scheduled_end", columns)
            triggers = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger'"
                )
            }
            self.assertIn("trg_booking_overlap_insert", triggers)
            self.assertIn("trg_availability_no_overlap_insert", triggers)


if __name__ == "__main__":
    unittest.main()
