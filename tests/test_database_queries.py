"""Tests for SQLAlchemy query adaptation using isolated databases."""

import tempfile
import unittest
from pathlib import Path

from flask import Flask
from sqlalchemy import insert, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from config import BASE_DIR
from database import _qmark_parameters, get_db, init_app, init_db
from models import users


class SharedDatabaseQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="hyperlocal-query-")
        self.database_path = Path(self.temp_dir.name) / "query-test.sqlite3"
        self.app = Flask(__name__)
        self.app.root_path = str(BASE_DIR)
        self.app.config.update(
            DATABASE_BACKEND="sqlite",
            DATABASE_PATH=self.database_path,
        )
        init_app(self.app)
        with self.app.app_context():
            init_db()

    def tearDown(self):
        engine = self.app.extensions["database_engine"]
        engine.dispose()
        self.temp_dir.cleanup()

    def test_positional_parameters_and_hybrid_row_mappings(self):
        with self.app.app_context():
            row = get_db().execute(
                "SELECT ? AS value, '?' AS literal -- ? is not a bind\n",
                ("mapped",),
            ).fetchone()
            self.assertEqual(row[0], "mapped")
            self.assertEqual(row["value"], "mapped")
            self.assertEqual(dict(row), {"value": "mapped", "literal": "?"})

    def test_core_insert_returning_and_case_insensitive_constraint(self):
        with self.app.app_context():
            db = get_db()
            user_id = db.execute(
                insert(users)
                .values(role="customer", full_name="Customer", email="Customer@Example.test", password_hash="hash")
                .returning(users.c.id)
            ).scalar()
            self.assertGreater(user_id, 0)
            with self.assertRaises(IntegrityError):
                db.execute(
                    insert(users).values(
                        role="worker", full_name="Worker", email="customer@example.test", password_hash="hash"
                    )
                )
            db.rollback()

    def test_immediate_transaction_rollback_and_affected_row_count(self):
        with self.app.app_context():
            db = get_db()
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO users(role,full_name,email,password_hash) VALUES (?,?,?,?)",
                ("customer", "Temporary", "temporary@example.test", "hash"),
            )
            db.rollback()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)
            db.execute(
                "INSERT INTO users(role,full_name,email,password_hash) VALUES (?,?,?,?)",
                ("customer", "Persisted", "persisted@example.test", "hash"),
            )
            db.commit()
            result = db.execute(
                "UPDATE users SET full_name=? WHERE email=?",
                ("Updated", "persisted@example.test"),
            )
            self.assertEqual(result.rowcount, 1)
            db.commit()

    def test_qmark_queries_compile_for_postgresql_dialect(self):
        query, parameters = _qmark_parameters(
            "SELECT id FROM users WHERE email = ? AND role = ?", ("a@example.test", "customer")
        )
        compiled = text(query).compile(dialect=postgresql.dialect())
        self.assertIn("%(p0)s", str(compiled))
        self.assertIn("%(p1)s", str(compiled))
        self.assertEqual(parameters, {"p0": "a@example.test", "p1": "customer"})


if __name__ == "__main__":
    unittest.main()
