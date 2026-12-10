"""Phase 1 tests for safe SQLite / PostgreSQL backend selection."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask

from config import BASE_DIR, Config, database_backend_for_url
from database import get_db, init_app
from database_urls import prepare_database_url


class DatabaseBackendSelectionTests(unittest.TestCase):
    def test_missing_database_url_keeps_sqlite_as_the_default(self):
        self.assertEqual(database_backend_for_url(None), "sqlite")
        self.assertEqual(database_backend_for_url(""), "sqlite")
        self.assertEqual(
            Config.DATABASE_PATH,
            BASE_DIR / "instance" / "hyperlocal_service_booking.sqlite3",
        )

    def test_postgresql_url_schemes_select_postgresql(self):
        for url in (
            "postgres://user:pass@example.test:5432/service",
            "postgresql://user:pass@example.test:5432/service",
            "postgresql+psycopg://user:pass@example.test:5432/service",
            "postgresql+pg8000://user:pass@example.test:5432/service",
        ):
            with self.subTest(url=url.split(":", 1)[0]):
                self.assertEqual(database_backend_for_url(url), "postgresql")

    def test_unsupported_database_url_scheme_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "PostgreSQL URL scheme"):
            database_backend_for_url("mysql://db.example.test/service")

    def test_postgresql_selection_never_falls_back_to_sqlite(self):
        app = Flask("postgres_selection_test")
        app.config.update(
            DATABASE_BACKEND="postgresql",
            DATABASE_URL="postgresql://user:pass@example.test:5432/service",
            DATABASE_PATH=":memory:",
        )
        fake_engine = Mock()
        fake_engine.dialect.name = "postgresql"
        fake_engine.connect.side_effect = RuntimeError("mock PostgreSQL connection")
        with patch("database.create_engine", return_value=fake_engine) as create_engine:
            init_app(app)
        create_engine.assert_called_once()
        self.assertEqual(create_engine.call_args.args[0].drivername, "postgresql+psycopg")

        with app.app_context(), self.assertRaisesRegex(RuntimeError, "mock PostgreSQL connection"):
            get_db()

    def test_sqlite_connection_still_works_without_touching_project_database(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            test_path = Path(temp_dir) / "phase1.sqlite3"
            app = Flask("sqlite_backend_test")
            app.config.update(DATABASE_BACKEND="sqlite", DATABASE_PATH=test_path)
            init_app(app)

            with app.app_context():
                connection = get_db()
                self.assertEqual(connection.execute("SELECT 1").fetchone()[0], 1)

    def test_pg8000_engine_uses_verified_tls_without_touching_the_network(self):
        app = Flask("pg8000_backend_test")
        app.config.update(
            DATABASE_BACKEND="postgresql",
            DATABASE_URL=(
                "postgresql+pg8000://db.example.test/service"
                "?sslmode=require&channel_binding=require"
            ),
            DATABASE_PATH=Path("must-not-be-used.sqlite3"),
        )
        fake_engine = Mock()
        fake_engine.dialect.name = "postgresql"
        with patch("database.create_engine", return_value=fake_engine) as create_engine:
            init_app(app)

        create_engine.assert_called_once()
        self.assertEqual(create_engine.call_args.args[0].drivername, "postgresql+pg8000")
        options = create_engine.call_args.kwargs
        self.assertTrue(options["connect_args"]["ssl_context"].check_hostname)
        self.assertEqual(options["connect_args"]["ssl_context"].verify_mode.name, "CERT_REQUIRED")
        self.assertEqual(create_engine.call_args.args[0].query, {})


class DatabaseUrlPreparationTests(unittest.TestCase):
    def test_psycopg_urls_remain_supported_and_default_urls_select_psycopg(self):
        for source in (
            "postgres://db.example.test/service",
            "postgresql://db.example.test/service",
        ):
            url, options = prepare_database_url(source)
            self.assertEqual(url.drivername, "postgresql+psycopg")
            self.assertEqual(options, {})

        url, options = prepare_database_url(
            "postgresql+psycopg://db.example.test/service?sslmode=require"
        )
        self.assertEqual(url.drivername, "postgresql+psycopg")
        self.assertEqual(url.query["sslmode"], "require")
        self.assertEqual(options, {})

    def test_pg8000_url_uses_verified_tls_and_drops_libpq_only_parameters(self):
        url, options = prepare_database_url(
            "postgresql+pg8000://db.example.test/service"
            "?sslmode=require&channel_binding=require&application_name=local_check"
        )

        self.assertEqual(url.drivername, "postgresql+pg8000")
        self.assertEqual(url.query, {"application_name": "local_check"})
        ssl_context = options["connect_args"]["ssl_context"]
        self.assertTrue(ssl_context.check_hostname)
        self.assertEqual(ssl_context.verify_mode.name, "CERT_REQUIRED")

        from sqlalchemy import create_engine

        engine = create_engine(url, **options)
        self.assertEqual(engine.dialect.name, "postgresql")
        self.assertEqual(engine.dialect.driver, "pg8000")
        engine.dispose()

    def test_pg8000_refuses_connection_strings_that_allow_plaintext_fallback(self):
        for mode in ("disable", "allow", "prefer"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "verified TLS"):
                prepare_database_url(
                    f"postgresql+pg8000://db.example.test/service?sslmode={mode}"
                )


if __name__ == "__main__":
    unittest.main()
