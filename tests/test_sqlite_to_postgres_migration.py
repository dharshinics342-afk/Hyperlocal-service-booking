"""Safe migration tests use temporary SQLite files and an opt-in PG test DB."""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, insert, inspect, select, text
from sqlalchemy.engine import make_url

from config import BASE_DIR
from migrate_sqlite_to_postgres import (
    BASELINE_REVISION,
    MigrationError,
    TABLES,
    _copy_snapshot,
    _postgres_url,
    _postgres_url_and_options,
    _require_empty_target_schema,
    _verify_snapshot,
    load_sqlite_snapshot,
    migrate_sqlite_to_postgres,
)
from models import metadata, users


def _build_sqlite_source(path):
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript((BASE_DIR / "schema.sql").read_text(encoding="utf-8"))
        connection.executemany(
            """INSERT INTO users(id,role,full_name,email,password_hash,phone,created_at)
               VALUES (?,?,?,?,?,?,?)""",
            [
                (4, "customer", "Test Customer", "customer@example.test", "pbkdf2:sha256:customer-hash", None, "2019-02-03 04:05:06"),
                (9, "worker", "Test Worker", "worker@example.test", "scrypt:worker-hash", "+1 555 0100", "2019-02-03 05:06:07"),
            ],
        )
        connection.execute(
            """INSERT INTO worker_profiles(user_id,service_category,description,hourly_rate,latitude,longitude,is_available)
               VALUES (9,'Plumbing','Legacy profile',75.5,12.9716,77.5946,1)"""
        )
        connection.execute(
            "INSERT INTO worker_availability(id,worker_id,starts_at,ends_at) VALUES (13,9,'2019-03-01 08:00:00','2019-03-01 12:00:00')"
        )
        # Legacy active rows can have no end time and naive timestamp text.
        connection.execute(
            """INSERT INTO bookings(id,customer_id,worker_id,service_category,service_address,
               scheduled_at,estimated_cost,status,otp_hash,otp_expires_at,created_at,scheduled_end)
               VALUES (21,4,9,'Plumbing','Old Town','2019-03-02 09:00:00',151.0,'in_progress',
               'pbkdf2:sha256:otp-hash','2019-03-02 09:30:00','2019-02-03 06:07:08',NULL)"""
        )
        connection.execute(
            """INSERT INTO reviews(id,booking_id,customer_id,worker_id,rating,review_text,created_at)
               VALUES (31,21,4,9,5,'Saved review','2019-03-03 07:08:09')"""
        )
        connection.execute(
            """INSERT INTO chat_messages(id,booking_id,sender_id,message,sent_at)
               VALUES (41,21,4,'Saved chat','2019-03-03 08:09:10')"""
        )
        connection.commit()
    finally:
        connection.close()


class SQLiteSourceMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="hyperlocal-migration-")
        self.source_path = Path(self.temp_dir.name) / "source.sqlite3"
        _build_sqlite_source(self.source_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_source_is_read_only_and_original_bytes_and_mtime_stay_unchanged(self):
        original_bytes = self.source_path.read_bytes()
        original_mtime = self.source_path.stat().st_mtime_ns
        snapshot = load_sqlite_snapshot(self.source_path)
        self.assertEqual(snapshot["users"][0]["id"], 4)
        self.assertEqual(self.source_path.read_bytes(), original_bytes)
        self.assertEqual(self.source_path.stat().st_mtime_ns, original_mtime)

        uri = self.source_path.as_uri() + "?mode=ro"
        read_only = sqlite3.connect(uri, uri=True)
        read_only.execute("PRAGMA query_only=ON")
        with self.assertRaises(sqlite3.OperationalError):
            read_only.execute("DELETE FROM users")
        read_only.close()

    def test_naive_timestamps_ids_relationships_and_hashes_are_preserved(self):
        snapshot = load_sqlite_snapshot(self.source_path)
        self.assertEqual([row["id"] for row in snapshot["users"]], [4, 9])
        self.assertEqual(snapshot["bookings"][0]["scheduled_at"], "2019-03-02 09:00:00")
        self.assertIsNone(snapshot["bookings"][0]["scheduled_end"])
        self.assertEqual(snapshot["bookings"][0]["otp_hash"], "pbkdf2:sha256:otp-hash")
        self.assertEqual(snapshot["users"][0]["password_hash"], "pbkdf2:sha256:customer-hash")
        self.assertEqual(snapshot["worker_profiles"][0]["latitude"], 12.9716)
        self.assertEqual(snapshot["worker_profiles"][0]["longitude"], 77.5946)

    def test_snapshot_copy_and_verification_on_a_disposable_target(self):
        snapshot = load_sqlite_snapshot(self.source_path)
        target_path = Path(self.temp_dir.name) / "target.sqlite3"
        target = create_engine("sqlite:///" + target_path.as_posix())

        @event.listens_for(target, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

        try:
            metadata.create_all(target)
            with target.begin() as connection:
                _copy_snapshot(connection, snapshot)
                counts = _verify_snapshot(connection, snapshot)
            self.assertEqual(counts, {name: len(snapshot[name]) for name in snapshot})
            with target.connect() as connection:
                ids = connection.execute(select(users.c.id).order_by(users.c.id)).scalars().all()
                self.assertEqual(ids, [4, 9])
        finally:
            target.dispose()

    def test_target_gate_refuses_any_existing_rows_or_unexpected_tables(self):
        empty_names = {table.name for table in TABLES} | {"alembic_version"}
        zero_counts = {table.name: 0 for table in TABLES}
        _require_empty_target_schema(empty_names, zero_counts, BASELINE_REVISION)
        with self.assertRaisesRegex(MigrationError, "contains records"):
            _require_empty_target_schema(
                empty_names,
                {**zero_counts, "bookings": 1},
                BASELINE_REVISION,
            )
        with self.assertRaisesRegex(MigrationError, "unexpected"):
            _require_empty_target_schema(empty_names | {"customer_data"}, zero_counts, BASELINE_REVISION)

    def test_cli_requires_postgresql_url_and_rejects_non_postgresql_targets(self):
        with self.assertRaisesRegex(MigrationError, "PostgreSQL URL"):
            _postgres_url("sqlite:///target.db")
        with self.assertRaisesRegex(MigrationError, "MIGRATION_DATABASE_URL"):
            migrate_sqlite_to_postgres(self.source_path, "", dry_run=True)

    def test_migration_target_accepts_pg8000_with_verified_tls(self):
        url, options = _postgres_url_and_options(
            "postgresql+pg8000://db.example.test/service"
            "?sslmode=require&channel_binding=require"
        )
        self.assertEqual(url.drivername, "postgresql+pg8000")
        self.assertTrue(options["connect_args"]["ssl_context"].check_hostname)
        self.assertEqual(options["connect_args"]["ssl_context"].verify_mode.name, "CERT_REQUIRED")


@unittest.skipUnless(
    os.environ.get("POSTGRES_MIGRATION_TEST_URL")
    and os.environ.get("ALLOW_DISPOSABLE_POSTGRES_MIGRATION_TESTS") == "1",
    "set a dedicated empty POSTGRES_MIGRATION_TEST_URL and ALLOW_DISPOSABLE_POSTGRES_MIGRATION_TESTS=1",
)
class DisposablePostgreSQLMigrationTests(unittest.TestCase):
    """Destructive cleanup is restricted to an explicitly named disposable test database."""

    def setUp(self):
        self.target_url = os.environ["POSTGRES_MIGRATION_TEST_URL"]
        database_name = (make_url(self.target_url).database or "").lower()
        if "test" not in database_name:
            self.skipTest("PostgreSQL test database name must include 'test'.")
        self.target = create_engine(_postgres_url(self.target_url))
        schema = None
        try:
            with self.target.connect() as connection:
                schema = connection.execute(text("SELECT current_schema()")).scalar_one()
                existing = inspect(connection).get_table_names(schema=schema)
                if existing:
                    self.target.dispose()
                    self.skipTest("PostgreSQL migration test database must start with no tables.")
        except Exception:
            self.target.dispose()
            raise
        self.config = Config(str(BASE_DIR / "alembic.ini"))
        self.config.set_main_option("script_location", str(BASE_DIR / "migrations"))
        self.migrated_schema = False
        self.temp_dir = tempfile.TemporaryDirectory(prefix="hyperlocal-pg-test-")
        self.source_path = Path(self.temp_dir.name) / "source.sqlite3"
        _build_sqlite_source(self.source_path)
        with patch.dict(os.environ, {"DATABASE_URL": self.target_url}):
            command.upgrade(self.config, "head")
        self.migrated_schema = True

    def tearDown(self):
        if getattr(self, "migrated_schema", False):
            with patch.dict(os.environ, {"DATABASE_URL": self.target_url}):
                command.downgrade(self.config, "base")
        if getattr(self, "target", None) is not None:
            self.target.dispose()
        if getattr(self, "temp_dir", None) is not None:
            self.temp_dir.cleanup()

    def test_imports_and_resets_sequences_on_a_disposable_postgres_database(self):
        preview = migrate_sqlite_to_postgres(self.source_path, self.target_url, dry_run=True)
        self.assertEqual(preview["mode"], "dry-run")
        with self.target.connect() as connection:
            self.assertEqual(connection.execute(select(users.c.id)).all(), [])

        result = migrate_sqlite_to_postgres(self.source_path, self.target_url, dry_run=False)
        self.assertEqual(result["mode"], "import")
        self.assertEqual(result["imported_counts"]["users"], 2)
        with self.assertRaisesRegex(MigrationError, "contains records"):
            migrate_sqlite_to_postgres(self.source_path, self.target_url, dry_run=True)
        with self.target.begin() as connection:
            next_id = connection.execute(
                insert(users)
                .values(role="customer", full_name="Next", email="next@example.test", password_hash="hash")
                .returning(users.c.id)
            ).scalar_one()
            self.assertGreater(next_id, 9)


if __name__ == "__main__":
    unittest.main()
