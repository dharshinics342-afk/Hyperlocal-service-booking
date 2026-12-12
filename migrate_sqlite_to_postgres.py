"""Explicit, one-time migration from a read-only SQLite file to PostgreSQL.

This tool never reads DATABASE_URL. The target must be supplied separately in
MIGRATION_DATABASE_URL, and the target schema must already be at the Phase 2
Alembic revision with no application records.
"""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.exc import SQLAlchemyError

from database_urls import prepare_database_url
from models import bookings, chat_messages, reviews, users, worker_availability, worker_profiles


BASELINE_REVISION ="0002_fix_real_precision"
TABLES = (users, worker_profiles, worker_availability, bookings, reviews, chat_messages)
TABLES_BY_NAME = {table.name: table for table in TABLES}
SEQUENCE_TABLES = (users, worker_availability, bookings, reviews, chat_messages)
HASH_COLUMNS = {
    "users": ("password_hash",),
    "bookings": ("otp_hash",),
}


class MigrationError(RuntimeError):
    """Raised when the source or target is unsafe or inconsistent."""


def load_sqlite_snapshot(source_path):
    """Read every app row through a read-only SQLite URI and return a snapshot."""
    source = Path(source_path).expanduser().resolve(strict=True)
    if not source.is_file():
        raise MigrationError("The SQLite source must be an existing database file.")
    uri = source.as_uri() + "?mode=ro"
    connection = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        if connection.execute("PRAGMA query_only").fetchone()[0] != 1:
            raise MigrationError("SQLite did not enter query-only mode.")

        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise MigrationError(f"SQLite integrity check failed: {integrity}")
        fk_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise MigrationError(f"SQLite source has foreign-key violations: {len(fk_errors)}")

        actual_tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        expected_tables = set(TABLES_BY_NAME)
        if actual_tables != expected_tables:
            missing = sorted(expected_tables - actual_tables)
            unexpected = sorted(actual_tables - expected_tables)
            raise MigrationError(
                f"SQLite tables do not match the reviewed schema; missing={missing}, unexpected={unexpected}."
            )

        snapshot = {}
        for table in TABLES:
            expected_columns = [column.name for column in table.columns]
            actual_columns = [
                row[1]
                for row in connection.execute(f'PRAGMA table_info("{table.name}")').fetchall()
            ]
            if set(actual_columns) != set(expected_columns):
                raise MigrationError(
                    f"SQLite columns for {table.name} do not match the shared schema."
                )
            primary_key = [column.name for column in table.primary_key.columns]
            columns_sql = ", ".join(f'"{name}"' for name in expected_columns)
            order_sql = ", ".join(f'"{name}"' for name in primary_key)
            rows = connection.execute(
                f'SELECT {columns_sql} FROM "{table.name}" ORDER BY {order_sql}'
            ).fetchall()
            snapshot[table.name] = [dict(row) for row in rows]
        return snapshot
    except sqlite3.Error as exc:
        raise MigrationError(f"Could not safely read the SQLite source: {exc}") from exc
    finally:
        if connection is not None:
            connection.close()


def _require_empty_target_schema(table_names, table_counts, revision):
    """Reject an unprepared schema, an unexpected table, or any target rows."""
    expected_names = set(TABLES_BY_NAME) | {"alembic_version"}
    if set(table_names) != expected_names:
        missing = sorted(expected_names - set(table_names))
        unexpected = sorted(set(table_names) - expected_names)
        raise MigrationError(
            "PostgreSQL must contain only the Phase 2 schema; "
            f"missing={missing}, unexpected={unexpected}. Run Alembic on a new empty database first."
        )
    if revision != BASELINE_REVISION:
        raise MigrationError(
            f"PostgreSQL schema revision must be {BASELINE_REVISION}; found {revision!r}."
        )
    nonempty = {name: count for name, count in table_counts.items() if count}
    if nonempty:
        raise MigrationError(f"PostgreSQL target contains records and will not be changed: {nonempty}.")


def _lock_target_tables(connection, schema_name):
    preparer = connection.dialect.identifier_preparer
    qualified = ", ".join(
        f"{preparer.quote_schema(schema_name)}.{preparer.quote(table.name)}"
        for table in TABLES
    )
    qualified += f", {preparer.quote_schema(schema_name)}.{preparer.quote('alembic_version')}"
    connection.exec_driver_sql(f"LOCK TABLE {qualified} IN ACCESS EXCLUSIVE MODE")


def _validate_target_schema(connection):
    schema_name = connection.execute(text("SELECT current_schema()")).scalar_one()
    inspector = inspect(connection)
    table_names = inspector.get_table_names(schema=schema_name)
    relations = connection.execute(
        text(
            """SELECT namespace.nspname, relation.relname
               FROM pg_class AS relation
               JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
               WHERE namespace.nspname NOT IN ('pg_catalog', 'information_schema')
                 AND namespace.nspname NOT LIKE 'pg_temp_%'
                 AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')"""
        )
    ).fetchall()
    expected_relations = set(TABLES_BY_NAME) | {"alembic_version"}
    other_relations = [
        (namespace, relation)
        for namespace, relation in relations
        if namespace != schema_name or relation not in expected_relations
    ]
    if other_relations:
        raise MigrationError(
            "PostgreSQL target has user relations outside its current schema; "
            "use a dedicated empty database."
        )
    revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
    counts = {
        table.name: connection.execute(select(func.count()).select_from(table)).scalar_one()
        for table in TABLES
    }
    _require_empty_target_schema(table_names, counts, revision)
    return schema_name, counts


def _copy_snapshot(connection, snapshot):
    """Insert rows in FK dependency order without transforming stored values."""
    for table in TABLES:
        records = snapshot[table.name]
        if records:
            connection.execute(table.insert(), records)


def _verify_foreign_keys(connection):
    for table in TABLES:
        for foreign_key in table.foreign_keys:
            child_column = foreign_key.parent
            parent_column = foreign_key.column
            parent_table = parent_column.table
            join_condition = child_column == parent_column
            missing_parent = (
                select(func.count())
                .select_from(table.outerjoin(parent_table, join_condition))
                .where(child_column.is_not(None), parent_column.is_(None))
            )
            invalid_count = connection.execute(missing_parent).scalar_one()
            if invalid_count:
                raise MigrationError(
                    f"PostgreSQL foreign-key validation failed for {table.name}.{child_column.name}."
                )



def _verify_snapshot(connection, snapshot):
    counts = {}
    for table in TABLES:
        expected = snapshot[table.name]
        primary_key = list(table.primary_key.columns)
        query = select(table).order_by(*primary_key)
        actual = [
            dict(row)
            for row in connection.execute(query).mappings().all()
        ]
        counts[table.name] = len(actual)

        if len(actual) != len(expected):
            raise MigrationError(
                f"Record count mismatch after import for {table.name}."
            )

        for row_number, (expected_row, actual_row) in enumerate(
            zip(expected, actual), start=1
        ):
            for column in table.columns:
                column_name = column.name
                expected_value = expected_row[column_name]
                actual_value = actual_row[column_name]

                if expected_value != actual_value:
                    raise MigrationError(
                        f"Verification mismatch: table={table.name}, "
                        f"column={column_name}, row={row_number}, "
                        f"SQLite type={type(expected_value).__name__}, "
                        f"PostgreSQL type={type(actual_value).__name__}; "
                        "import rolled back."
                    )

        for column_name in HASH_COLUMNS.get(table.name, ()):
            old_hashes = [row[column_name] for row in expected]
            new_hashes = [row[column_name] for row in actual]
            if old_hashes != new_hashes:
                raise MigrationError(
                    f"Hash values changed during import for "
                    f"{table.name}.{column_name}."
                )

    _verify_foreign_keys(connection)
    return counts


def _reset_identity_sequences(connection):
    preparer = connection.dialect.identifier_preparer
    for table in SEQUENCE_TABLES:
        sequence_name = connection.execute(
            text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
            {"table_name": table.name},
        ).scalar_one_or_none()
        if not sequence_name:
            raise MigrationError(f"Could not find PostgreSQL identity sequence for {table.name}.id.")
        maximum_id = connection.execute(select(func.max(table.c.id))).scalar_one()
        next_id = max(1, int(maximum_id) + 1) if maximum_id is not None else 1
        parts = sequence_name.split(".", 1)
        quoted_sequence = (
            f"{preparer.quote_schema(parts[0])}.{preparer.quote(parts[1])}"
            if len(parts) == 2
            else preparer.quote(sequence_name)
        )
        # ALTER SEQUENCE RESTART is transactional; a failed import rolls the
        # sequence values back together with the inserted rows.
        connection.exec_driver_sql(f"ALTER SEQUENCE {quoted_sequence} RESTART WITH {next_id}")


def _set_application_triggers(connection, schema_name, *, enabled):
    action = "ENABLE" if enabled else "DISABLE"
    preparer = connection.dialect.identifier_preparer
    for table in TABLES:
        qualified = f"{preparer.quote_schema(schema_name)}.{preparer.quote(table.name)}"
        connection.exec_driver_sql(f"ALTER TABLE {qualified} {action} TRIGGER USER")


def _postgres_url(url):
    normalized, _connection_options = _postgres_url_and_options(url)
    return normalized


def _postgres_url_and_options(url):
    try:
        normalized, connection_options = prepare_database_url(url.strip())
    except (TypeError, ValueError) as exc:
        raise MigrationError("The migration target must be a valid PostgreSQL URL.") from exc
    if normalized.drivername not in {"postgresql+psycopg", "postgresql+pg8000"}:
        raise MigrationError("The migration target must be a PostgreSQL URL using a supported driver.")
    return normalized, connection_options


def migrate_sqlite_to_postgres(source_path, target_url, *, dry_run):
    """Validate and optionally import the source into an empty prepared target."""
    if not target_url:
        raise MigrationError("Set MIGRATION_DATABASE_URL to the explicit migration target.")
    target_url, connection_options = _postgres_url_and_options(target_url)
    snapshot = load_sqlite_snapshot(source_path)
    source_counts = {name: len(rows) for name, rows in snapshot.items()}
    try:
        engine = create_engine(target_url, pool_pre_ping=True, **connection_options)
    except Exception as exc:
        # Avoid echoing a target URL or connection options into the console.
        raise MigrationError(
            f"Could not initialize the PostgreSQL engine ({type(exc).__name__})."
        ) from exc
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                if connection.dialect.name != "postgresql":
                    raise MigrationError("The migration target is not PostgreSQL.")
                if not dry_run:
                    schema_name = connection.execute(text("SELECT current_schema()")).scalar_one()
                    _lock_target_tables(connection, schema_name)
                schema_name, _empty_counts = _validate_target_schema(connection)
                if dry_run:
                    transaction.rollback()
                    return {"mode": "dry-run", "source_counts": source_counts}

                # Keep historical rows exactly as stored, even if an old
                # active booking lacks scheduled_end. PostgreSQL's user-level
                # overlap triggers are temporarily disabled inside this
                # transaction; FK and ordinary table constraints remain on.
                _set_application_triggers(connection, schema_name, enabled=False)
                _copy_snapshot(connection, snapshot)
                _set_application_triggers(connection, schema_name, enabled=True)
                imported_counts = _verify_snapshot(connection, snapshot)
                _reset_identity_sequences(connection)
                transaction.commit()
                return {"mode": "import", "imported_counts": imported_counts}
            except Exception:
                if transaction.is_active:
                    transaction.rollback()
                raise
    except SQLAlchemyError as exc:
        # SQLAlchemy error strings can contain bound rows such as password and
        # OTP hashes, so keep command output free of statement parameters.
        raise MigrationError(
            "PostgreSQL migration failed; its transaction was rolled back. "
            "Inspect protected database logs for details."
        ) from exc
    finally:
        engine.dispose()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Safely dry-run or import a SQLite database into an empty PostgreSQL schema."
    )
    parser.add_argument("--source", required=True, help="Path to the SQLite database file.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Validate source/target without writing.")
    mode.add_argument("--import", dest="do_import", action="store_true", help="Perform the one-time import.")
    args = parser.parse_args(argv)
    target_url = os.environ.get("MIGRATION_DATABASE_URL", "").strip()
    try:
        result = migrate_sqlite_to_postgres(
            args.source,
            target_url,
            dry_run=args.dry_run,
        )
    except (MigrationError, OSError) as exc:
        print(f"Migration stopped safely: {exc}", file=sys.stderr)
        return 2
    if args.dry_run:
        print("Dry run passed; no database records were written.")
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("Import completed and verified.")
        print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
