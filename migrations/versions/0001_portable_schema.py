"""Create the portable application schema and overlap safeguards.

This revision is for an empty database. It intentionally does not inspect,
copy, stamp, or modify the existing application SQLite database.
"""

from alembic import op
import sqlalchemy as sa


revision = "0001_portable_schema"
down_revision = None
branch_labels = None
depends_on = None


_SQLITE_GUARDS = (
    """CREATE TRIGGER trg_availability_no_overlap_insert BEFORE INSERT ON worker_availability
       WHEN EXISTS (SELECT 1 FROM worker_availability x WHERE x.worker_id=NEW.worker_id
         AND NEW.starts_at<x.ends_at AND NEW.ends_at>x.starts_at)
       BEGIN SELECT RAISE(ABORT, 'availability slot overlaps another slot'); END""",
    """CREATE TRIGGER trg_availability_no_overlap_update BEFORE UPDATE OF worker_id,starts_at,ends_at ON worker_availability
       WHEN EXISTS (SELECT 1 FROM worker_availability x WHERE x.worker_id=NEW.worker_id AND x.id!=NEW.id
         AND NEW.starts_at<x.ends_at AND NEW.ends_at>x.starts_at)
       BEGIN SELECT RAISE(ABORT, 'availability slot overlaps another slot'); END""",
    """CREATE TRIGGER trg_availability_no_booking_insert BEFORE INSERT ON worker_availability
       WHEN EXISTS (SELECT 1 FROM bookings b WHERE b.worker_id=NEW.worker_id
         AND b.status IN ('pending','confirmed','in_progress')
         AND (b.scheduled_end IS NULL OR (NEW.starts_at<b.scheduled_end AND NEW.ends_at>b.scheduled_at)))
       BEGIN SELECT RAISE(ABORT, 'availability slot overlaps an active booking'); END""",
    """CREATE TRIGGER trg_availability_no_booking_update BEFORE UPDATE OF worker_id,starts_at,ends_at ON worker_availability
       WHEN EXISTS (SELECT 1 FROM bookings b WHERE b.worker_id=NEW.worker_id
         AND b.status IN ('pending','confirmed','in_progress')
         AND (b.scheduled_end IS NULL OR (NEW.starts_at<b.scheduled_end AND NEW.ends_at>b.scheduled_at)))
       BEGIN SELECT RAISE(ABORT, 'availability slot overlaps an active booking'); END""",
    """CREATE TRIGGER trg_availability_no_booking_delete BEFORE DELETE ON worker_availability
       WHEN EXISTS (SELECT 1 FROM bookings b WHERE b.worker_id=OLD.worker_id
         AND b.status IN ('pending','confirmed','in_progress')
         AND (b.scheduled_end IS NULL OR (OLD.starts_at<b.scheduled_end AND OLD.ends_at>b.scheduled_at)))
       BEGIN SELECT RAISE(ABORT, 'availability slot contains an active booking'); END""",
    """CREATE TRIGGER trg_booking_interval_insert BEFORE INSERT ON bookings
       WHEN NEW.status IN ('pending','confirmed','in_progress')
         AND (NEW.scheduled_end IS NULL OR NEW.scheduled_end<=NEW.scheduled_at)
       BEGIN SELECT RAISE(ABORT, 'booking end time must follow its start time'); END""",
    """CREATE TRIGGER trg_booking_overlap_insert BEFORE INSERT ON bookings
       WHEN NEW.status IN ('pending','confirmed','in_progress') AND EXISTS (
         SELECT 1 FROM bookings x WHERE x.worker_id=NEW.worker_id
         AND x.status IN ('pending','confirmed','in_progress')
         AND (x.scheduled_end IS NULL OR (x.scheduled_at<NEW.scheduled_end AND x.scheduled_end>NEW.scheduled_at)))
       BEGIN SELECT RAISE(ABORT, 'booking overlaps an active booking'); END""",
    """CREATE TRIGGER trg_booking_interval_update BEFORE UPDATE OF worker_id,scheduled_at,scheduled_end,status ON bookings
       WHEN NEW.status IN ('pending','confirmed','in_progress')
         AND (NEW.scheduled_end IS NULL OR NEW.scheduled_end<=NEW.scheduled_at)
       BEGIN SELECT RAISE(ABORT, 'booking end time must follow its start time'); END""",
    """CREATE TRIGGER trg_booking_overlap_update BEFORE UPDATE OF worker_id,scheduled_at,scheduled_end,status ON bookings
       WHEN NEW.status IN ('pending','confirmed','in_progress') AND EXISTS (
         SELECT 1 FROM bookings x WHERE x.id!=NEW.id AND x.worker_id=NEW.worker_id
         AND x.status IN ('pending','confirmed','in_progress')
         AND (x.scheduled_end IS NULL OR (x.scheduled_at<NEW.scheduled_end AND x.scheduled_end>NEW.scheduled_at)))
       BEGIN SELECT RAISE(ABORT, 'booking overlaps an active booking'); END""",
)


_POSTGRES_GUARD_FUNCTION = r"""
CREATE OR REPLACE FUNCTION hyperlocal_guard_intervals() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM user_id FROM worker_profiles WHERE user_id=OLD.worker_id FOR UPDATE;
        IF EXISTS (SELECT 1 FROM bookings b WHERE b.worker_id=OLD.worker_id
            AND b.status IN ('pending','confirmed','in_progress')
            AND (b.scheduled_end IS NULL OR (OLD.starts_at < b.scheduled_end AND OLD.ends_at > b.scheduled_at))) THEN
            RAISE EXCEPTION 'availability slot contains an active booking';
        END IF;
        RETURN OLD;
    END IF;

    IF TG_TABLE_NAME = 'worker_availability' THEN
        IF TG_OP = 'UPDATE' THEN
            PERFORM user_id FROM worker_profiles
              WHERE user_id IN (OLD.worker_id, NEW.worker_id) ORDER BY user_id FOR UPDATE;
        ELSE
            PERFORM user_id FROM worker_profiles WHERE user_id=NEW.worker_id FOR UPDATE;
        END IF;
        IF NEW.ends_at <= NEW.starts_at THEN
            RAISE EXCEPTION 'availability end time must follow start time';
        END IF;
        IF EXISTS (SELECT 1 FROM worker_availability x WHERE x.worker_id=NEW.worker_id
            AND (TG_OP <> 'UPDATE' OR x.id <> NEW.id)
            AND NEW.starts_at < x.ends_at AND NEW.ends_at > x.starts_at) THEN
            RAISE EXCEPTION 'availability slot overlaps another slot';
        END IF;
        IF EXISTS (SELECT 1 FROM bookings b WHERE b.worker_id=NEW.worker_id
            AND b.status IN ('pending','confirmed','in_progress')
            AND (b.scheduled_end IS NULL OR (NEW.starts_at < b.scheduled_end AND NEW.ends_at > b.scheduled_at))) THEN
            RAISE EXCEPTION 'availability slot overlaps an active booking';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        PERFORM user_id FROM worker_profiles
          WHERE user_id IN (OLD.worker_id, NEW.worker_id) ORDER BY user_id FOR UPDATE;
    ELSE
        PERFORM user_id FROM worker_profiles WHERE user_id=NEW.worker_id FOR UPDATE;
    END IF;
    IF NEW.status IN ('pending','confirmed','in_progress') THEN
        IF NEW.scheduled_end IS NULL OR NEW.scheduled_end <= NEW.scheduled_at THEN
            RAISE EXCEPTION 'booking end time must follow its start time';
        END IF;
        IF EXISTS (SELECT 1 FROM bookings x WHERE x.worker_id=NEW.worker_id
            AND x.status IN ('pending','confirmed','in_progress')
            AND (TG_OP <> 'UPDATE' OR x.id <> NEW.id)
            AND (x.scheduled_end IS NULL OR
                 (x.scheduled_at < NEW.scheduled_end AND x.scheduled_end > NEW.scheduled_at))) THEN
            RAISE EXCEPTION 'booking overlaps an active booking';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""


def upgrade():
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("phone", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), server_default=sa.func.current_timestamp(), nullable=False),
        sa.CheckConstraint("role IN ('customer', 'worker')", name="ck_users_role"),
    )
    op.create_index("uq_users_email_ci", "users", [sa.text("lower(email)")], unique=True)

    op.create_table(
        "worker_profiles",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("service_category", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("hourly_rate",  sa.DOUBLE_PRECISION(), server_default="0", nullable=False),
        sa.Column("latitude",  sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("longitude",  sa.DOUBLE_PRECISION(), nullable=True),
        sa.Column("is_available", sa.Integer(), server_default="1", nullable=False),
        sa.CheckConstraint("hourly_rate >= 0", name="ck_worker_profiles_hourly_rate"),
        sa.CheckConstraint("is_available IN (0, 1)", name="ck_worker_profiles_available"),
    )
    op.create_index("idx_workers_category_available", "worker_profiles", ["service_category", "is_available"])

    op.create_table(
        "worker_availability",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("worker_id", sa.Integer(), sa.ForeignKey("worker_profiles.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("starts_at", sa.Text(), nullable=False),
        sa.Column("ends_at", sa.Text(), nullable=False),
        sa.CheckConstraint("ends_at > starts_at", name="ck_worker_availability_interval"),
        sa.UniqueConstraint("worker_id", "starts_at", "ends_at", name="uq_worker_availability_slot"),
    )
    op.create_index("idx_availability_worker_time", "worker_availability", ["worker_id", "starts_at", "ends_at"])

    op.create_table(
        "bookings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("worker_id", sa.Integer(), sa.ForeignKey("worker_profiles.user_id"), nullable=False),
        sa.Column("service_category", sa.Text(), nullable=False),
        sa.Column("service_address", sa.Text(), nullable=False),
        sa.Column("scheduled_at", sa.Text(), nullable=False),
        sa.Column("scheduled_end", sa.Text(), nullable=True),
        sa.Column("estimated_cost",  sa.DOUBLE_PRECISION(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("otp_hash", sa.Text(), nullable=True),
        sa.Column("otp_expires_at", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), server_default=sa.func.current_timestamp(), nullable=False),
        sa.CheckConstraint("estimated_cost >= 0", name="ck_bookings_estimated_cost"),
        sa.CheckConstraint("status IN ('pending','confirmed','in_progress','completed','cancelled')", name="ck_bookings_status"),
    )
    op.create_index("idx_bookings_customer_created", "bookings", ["customer_id", sa.text("created_at DESC")])
    op.create_index("idx_bookings_worker_created", "bookings", ["worker_id", sa.text("created_at DESC")])
    op.create_index("idx_bookings_worker_interval", "bookings", ["worker_id", "status", "scheduled_at", "scheduled_end"])

    op.create_table(
        "reviews",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("booking_id", sa.Integer(), sa.ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("worker_id", sa.Integer(), sa.ForeignKey("worker_profiles.user_id"), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("review_text", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), server_default=sa.func.current_timestamp(), nullable=False),
        sa.CheckConstraint("rating BETWEEN 1 AND 5", name="ck_reviews_rating"),
        sa.UniqueConstraint("booking_id", name="uq_reviews_booking"),
    )

    op.create_table(
        "chat_messages",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("booking_id", sa.Integer(), sa.ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sender_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("sent_at", sa.Text(), server_default=sa.func.current_timestamp(), nullable=False),
    )
    op.create_index("idx_chat_booking_sent", "chat_messages", ["booking_id", "sent_at"])

    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        for statement in _SQLITE_GUARDS:
            op.execute(statement)
    elif dialect == "postgresql":
        op.execute(_POSTGRES_GUARD_FUNCTION)
        op.execute("CREATE TRIGGER trg_availability_guard BEFORE INSERT OR UPDATE ON worker_availability FOR EACH ROW EXECUTE FUNCTION hyperlocal_guard_intervals()")
        op.execute("CREATE TRIGGER trg_availability_delete_guard BEFORE DELETE ON worker_availability FOR EACH ROW EXECUTE FUNCTION hyperlocal_guard_intervals()")
        op.execute("CREATE TRIGGER trg_booking_guard BEFORE INSERT OR UPDATE ON bookings FOR EACH ROW EXECUTE FUNCTION hyperlocal_guard_intervals()")
    else:
        raise RuntimeError(f"Unsupported database dialect for overlap safeguards: {dialect}")


def downgrade():
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        for name in (
            "trg_availability_no_overlap_insert", "trg_availability_no_overlap_update",
            "trg_availability_no_booking_insert", "trg_availability_no_booking_update",
            "trg_availability_no_booking_delete", "trg_booking_interval_insert",
            "trg_booking_overlap_insert", "trg_booking_interval_update", "trg_booking_overlap_update",
        ):
            op.execute(f"DROP TRIGGER IF EXISTS {name}")
    elif dialect == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_availability_guard ON worker_availability")
        op.execute("DROP TRIGGER IF EXISTS trg_availability_delete_guard ON worker_availability")
        op.execute("DROP TRIGGER IF EXISTS trg_booking_guard ON bookings")
        op.execute("DROP FUNCTION IF EXISTS hyperlocal_guard_intervals()")
    op.drop_table("chat_messages")
    op.drop_table("reviews")
    op.drop_table("bookings")
    op.drop_table("worker_availability")
    op.drop_table("worker_profiles")
    op.drop_table("users")
