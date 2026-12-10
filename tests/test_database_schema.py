"""Disposable-database checks for the portable SQLAlchemy/Alembic schema."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects import postgresql

from models import metadata


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_COLUMNS = {
    "users": {"id", "role", "full_name", "email", "password_hash", "phone", "created_at"},
    "worker_profiles": {
        "user_id", "service_category", "description", "hourly_rate", "latitude", "longitude", "is_available"
    },
    "worker_availability": {"id", "worker_id", "starts_at", "ends_at"},
    "bookings": {
        "id", "customer_id", "worker_id", "service_category", "service_address", "scheduled_at",
        "scheduled_end", "estimated_cost", "status", "otp_hash", "otp_expires_at", "created_at"
    },
    "reviews": {"id", "booking_id", "customer_id", "worker_id", "rating", "review_text", "created_at"},
    "chat_messages": {"id", "booking_id", "sender_id", "message", "sent_at"},
}


class PortableSchemaTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="hyperlocal-schema-")
        self.db_path = Path(self.temp_dir.name) / "schema-test.sqlite3"
        self.url = "sqlite:///" + self.db_path.as_posix()
        self.config = Config(str(ROOT / "alembic.ini"))
        self.config.set_main_option("script_location", str(ROOT / "migrations"))
        self.config.set_main_option("sqlalchemy.url", self.url)
        command.upgrade(self.config, "head")
        self.engine = create_engine(self.url)

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

    def tearDown(self):
        self.engine.dispose()
        self.temp_dir.cleanup()

    def create_accounts_and_slot(self, connection):
        connection.execute(
            text("INSERT INTO users(role,full_name,email,password_hash) VALUES ('customer','Customer','c@example.test','hash')")
        )
        connection.execute(
            text("INSERT INTO users(role,full_name,email,password_hash) VALUES ('worker','Worker','w@example.test','hash')")
        )
        connection.execute(
            text("INSERT INTO worker_profiles(user_id,service_category) VALUES (2,'Plumbing')")
        )
        connection.execute(
            text("INSERT INTO worker_availability(worker_id,starts_at,ends_at) VALUES (2,'2030-01-01T09:00','2030-01-01T12:00')")
        )

    def insert_booking(self, connection, start, end, status="pending"):
        connection.execute(
            text("""INSERT INTO bookings(customer_id,worker_id,service_category,service_address,
                scheduled_at,scheduled_end,estimated_cost,status,otp_hash,otp_expires_at)
                VALUES (1,2,'Plumbing','Example address',:start,:end,50,:status,'otp-hash','2030-01-01T10:00')"""),
            {"start": start, "end": end, "status": status},
        )

    def test_migration_creates_expected_tables_columns_indexes_and_relationships(self):
        inspector = inspect(self.engine)
        self.assertEqual(set(inspector.get_table_names()), set(EXPECTED_COLUMNS) | {"alembic_version"})
        for table, expected in EXPECTED_COLUMNS.items():
            self.assertEqual({col["name"] for col in inspector.get_columns(table)}, expected, table)
        expected_indexes = {
            "idx_workers_category_available",
            "idx_availability_worker_time",
            "idx_bookings_customer_created",
            "idx_bookings_worker_created",
            "idx_bookings_worker_interval",
            "idx_chat_booking_sent",
        }
        actual_indexes = {
            index["name"]
            for table in EXPECTED_COLUMNS
            if table != "users"
            for index in inspector.get_indexes(table)
        }
        self.assertTrue(expected_indexes.issubset(actual_indexes))
        with self.engine.connect() as connection:
            indexes = connection.exec_driver_sql("PRAGMA index_list('users')").fetchall()
        self.assertIn("uq_users_email_ci", {row[1] for row in indexes})
        self.assertEqual(len(inspector.get_foreign_keys("chat_messages")), 2)
        self.assertEqual(len(inspector.get_foreign_keys("reviews")), 3)
        self.assertEqual(
            {tuple(constraint["column_names"]) for constraint in inspector.get_unique_constraints("worker_availability")},
            {("worker_id", "starts_at", "ends_at")},
        )
        self.assertEqual(
            {tuple(constraint["column_names"]) for constraint in inspector.get_unique_constraints("reviews")},
            {("booking_id",)},
        )

    def test_email_uniqueness_is_case_insensitive(self):
        with self.engine.begin() as connection:
            connection.execute(text("INSERT INTO users(role,full_name,email,password_hash) VALUES ('customer','A','Same@Example.test','hash')"))
            with self.assertRaises(IntegrityError):
                connection.execute(text("INSERT INTO users(role,full_name,email,password_hash) VALUES ('worker','B','same@example.test','hash')"))

    def test_availability_and_booking_overlap_guards(self):
        with self.engine.begin() as connection:
            self.create_accounts_and_slot(connection)
            with self.assertRaises(IntegrityError):
                connection.execute(text("INSERT INTO worker_availability(worker_id,starts_at,ends_at) VALUES (2,'2030-01-01T11:00','2030-01-01T13:00')"))

        with self.engine.begin() as connection:
            self.insert_booking(connection, "2030-01-01T09:30", "2030-01-01T10:30")
            with self.assertRaises(IntegrityError):
                self.insert_booking(connection, "2030-01-01T10:00", "2030-01-01T11:00")

    def test_interval_validation_slot_mutation_protection_and_cancelled_overlap(self):
        with self.engine.begin() as connection:
            self.create_accounts_and_slot(connection)
            with self.assertRaises(IntegrityError):
                self.insert_booking(connection, "2030-01-01T10:00", "2030-01-01T10:00")

        with self.engine.begin() as connection:
            self.insert_booking(connection, "2030-01-01T09:30", "2030-01-01T10:30")
            with self.assertRaises(IntegrityError):
                connection.execute(text("DELETE FROM worker_availability WHERE worker_id=2"))

        with self.engine.begin() as connection:
            connection.execute(text("UPDATE bookings SET status='cancelled' WHERE worker_id=2"))
            connection.execute(text("DELETE FROM worker_availability WHERE worker_id=2"))

    def test_postgresql_schema_compiles_and_overlap_guards_are_defined(self):
        # Compile the full Alembic revision offline for PostgreSQL without a
        # live server; PostgreSQL integration can use a separate disposable DB.
        from sqlalchemy.schema import CreateIndex, CreateTable

        statements = [str(CreateTable(table).compile(dialect=postgresql.dialect())) for table in metadata.sorted_tables]
        statements.extend(
            str(CreateIndex(index).compile(dialect=postgresql.dialect()))
            for table in metadata.tables.values()
            for index in table.indexes
        )
        self.assertTrue(any("worker_availability" in statement for statement in statements))
        self.assertTrue(any("lower(email)" in statement.lower() for statement in statements))
        for database_url in (
            "postgresql://",
            "postgresql+pg8000://localhost/service?sslmode=require&channel_binding=require",
        ):
            with self.subTest(driver=database_url.split(":", 1)[0]):
                pg_config = Config(str(ROOT / "alembic.ini"))
                pg_config.set_main_option("script_location", str(ROOT / "migrations"))
                pg_config.set_main_option("sqlalchemy.url", "sqlite://")
                output = io.StringIO()
                with patch.dict("os.environ", {"DATABASE_URL": database_url}), contextlib.redirect_stdout(output):
                    command.upgrade(pg_config, "head", sql=True)
                pg_sql = output.getvalue()
                self.assertIn("CREATE OR REPLACE FUNCTION hyperlocal_guard_intervals()", pg_sql)
                self.assertIn("FOR UPDATE", pg_sql)
                self.assertIn("CREATE TRIGGER trg_booking_guard", pg_sql)


if __name__ == "__main__":
    unittest.main()
