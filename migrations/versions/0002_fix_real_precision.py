
"""Preserve SQLite REAL precision in PostgreSQL."""

from alembic import op


revision = "0002_fix_real_precision"
down_revision = "0001_portable_schema"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        "ALTER TABLE worker_profiles "
        "ALTER COLUMN hourly_rate TYPE DOUBLE PRECISION "
        "USING hourly_rate::DOUBLE PRECISION"
    )
    op.execute(
        "ALTER TABLE worker_profiles "
        "ALTER COLUMN latitude TYPE DOUBLE PRECISION "
        "USING latitude::DOUBLE PRECISION"
    )
    op.execute(
        "ALTER TABLE worker_profiles "
        "ALTER COLUMN longitude TYPE DOUBLE PRECISION "
        "USING longitude::DOUBLE PRECISION"
    )
    op.execute(
        "ALTER TABLE bookings "
        "ALTER COLUMN estimated_cost TYPE DOUBLE PRECISION "
        "USING estimated_cost::DOUBLE PRECISION"
    )


def downgrade():
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        "ALTER TABLE worker_profiles "
        "ALTER COLUMN hourly_rate TYPE REAL USING hourly_rate::REAL"
    )
    op.execute(
        "ALTER TABLE worker_profiles "
        "ALTER COLUMN latitude TYPE REAL USING latitude::REAL"
    )
    op.execute(
        "ALTER TABLE worker_profiles "
        "ALTER COLUMN longitude TYPE REAL USING longitude::REAL"
    )
    op.execute(
        "ALTER TABLE bookings "
        "ALTER COLUMN estimated_cost TYPE REAL USING estimated_cost::REAL"
    )
