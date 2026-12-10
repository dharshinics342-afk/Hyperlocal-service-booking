"""Production startup must use PostgreSQL and avoid local SQLite storage."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import create_app


class ProductionDeploymentConfigTests(unittest.TestCase):
    def _config(self, temp_dir, *, backend, database_url):
        instance_dir = Path(temp_dir) / "instance"

        class TestConfig:
            APP_ENV = "production"
            SECRET_KEY = "test-only-secret"
            DATABASE_BACKEND = backend
            DATABASE_URL = database_url
            INSTANCE_DIR = instance_dir
            DATABASE_PATH = instance_dir / "must-not-be-used.sqlite3"
            SOCKETIO_ASYNC_MODE = "threading"
            DEBUG = True
            SESSION_COOKIE_SECURE = False

        return TestConfig

    def test_production_rejects_sqlite_before_engine_or_filesystem_access(self):
        with tempfile.TemporaryDirectory(prefix="hyperlocal-prod-sqlite-") as temp_dir:
            config = self._config(temp_dir, backend="sqlite", database_url=None)
            with patch("database.create_engine") as create_engine:
                with self.assertRaisesRegex(RuntimeError, "DATABASE_URL to a PostgreSQL"):
                    create_app(config)
            create_engine.assert_not_called()
            self.assertFalse(Path(temp_dir, "instance").exists())

    def test_production_postgresql_skips_sqlite_initialization(self):
        with tempfile.TemporaryDirectory(prefix="hyperlocal-prod-postgres-") as temp_dir:
            config = self._config(
                temp_dir,
                backend="postgresql",
                database_url="postgresql://user:password@db.example.test/service",
            )
            fake_engine = Mock()
            fake_engine.dialect.name = "postgresql"
            with patch("database.create_engine", return_value=fake_engine):
                app = create_app(config)

            fake_engine.connect.assert_not_called()
            self.assertFalse(Path(temp_dir, "instance").exists())
            self.assertEqual(app.config["SOCKETIO_ASYNC_MODE"], "threading")
            self.assertFalse(app.config["DEBUG"])
            self.assertTrue(app.config["SESSION_COOKIE_SECURE"])


if __name__ == "__main__":
    unittest.main()
