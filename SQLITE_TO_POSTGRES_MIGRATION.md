# One-time SQLite to PostgreSQL import

The migration utility is deliberately separate from application startup. It
does not use `DATABASE_URL`, and it never opens SQLite for writes.

## Prepare a dedicated PostgreSQL target

Use a new, empty PostgreSQL database dedicated to this import. Install the
application and production requirements, then apply the Phase 2 schema to that
empty database before importing:

```powershell
$env:DATABASE_URL = "postgresql+psycopg://USER:PASSWORD@HOST:5432/EMPTY_DATABASE"
python -m alembic upgrade head
```

Do not point this step at a database containing application or unrelated user
tables. The importer requires the known Phase 2 Alembic revision, the six
application tables, no other user tables, and zero application rows.

## Dry run

Set the migration-only target variable. The tool intentionally ignores the
application's `DATABASE_URL` so it cannot silently choose a production target.

```powershell
$env:MIGRATION_DATABASE_URL = "postgresql+psycopg://USER:PASSWORD@HOST:5432/EMPTY_DATABASE"
python migrate_sqlite_to_postgres.py --source "instance/hyperlocal_service_booking.sqlite3" --dry-run
```

The dry run opens the SQLite file with `mode=ro` and `PRAGMA query_only=ON`,
checks SQLite integrity, foreign keys, tables, and columns, then verifies the
PostgreSQL schema is prepared and empty. It writes no application rows.

## Explicit import

After reviewing a successful dry run, run the explicit import command:

```powershell
python migrate_sqlite_to_postgres.py --source "instance/hyperlocal_service_booking.sqlite3" --import
```

The import locks the target tables, rechecks that the target has no records,
and copies records in foreign-key order within one transaction. It compares
all imported values and IDs, checks foreign keys and hashes, and resets ID
sequences before committing. Any failure rolls back the import. Historical
timestamp text is copied as-is, including timestamps without a timezone
offset. Password hashes and OTP hashes are copied unchanged.

The source SQLite database remains unchanged. Keep a separate backup as part
of normal operations, but do not replace or edit the original source file for
this tool.

## Tests

The default migration tests use disposable SQLite files only. A live PostgreSQL
integration test is opt-in and restricted to a dedicated empty database whose
name contains `test`:

```powershell
$env:POSTGRES_MIGRATION_TEST_URL = "postgresql+psycopg://USER:PASSWORD@HOST:5432/hyperlocal_migration_test"
$env:ALLOW_DISPOSABLE_POSTGRES_MIGRATION_TESTS = "1"
python -m unittest tests.test_sqlite_to_postgres_migration -v
```

That test runs the Alembic baseline, performs the fixture import, checks the
next generated ID, and downgrades the schema it created. Never set the test
variables to a production database.
