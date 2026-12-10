"""Portable SQLAlchemy Core schema shared by SQLite and PostgreSQL.

This metadata describes the current application schema. It is used by the
request database layer for portable inserts, tests, and Alembic migrations.
"""

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    func,
    REAL,
)


metadata = MetaData()

users = Table(
    "users",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("role", Text, nullable=False),
    Column("full_name", Text, nullable=False),
    Column("email", Text, nullable=False),
    Column("password_hash", Text, nullable=False),
    Column("phone", Text),
    Column("created_at", Text, nullable=False, server_default=func.current_timestamp()),
    CheckConstraint("role IN ('customer', 'worker')", name="ck_users_role"),
)

# lower(email) is supported by both target databases and keeps uniqueness
# case-insensitive for direct writes as well as normalized application input.
Index("uq_users_email_ci", func.lower(users.c.email), unique=True)

worker_profiles = Table(
    "worker_profiles",
    metadata,
    Column(
        "user_id",
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("service_category", Text, nullable=False),
    Column("description", Text),
    Column("hourly_rate", REAL, nullable=False, server_default="0"),
    Column("latitude", REAL),
    Column("longitude", REAL),
    Column("is_available", Integer, nullable=False, server_default="1"),
    CheckConstraint("hourly_rate >= 0", name="ck_worker_profiles_hourly_rate"),
    CheckConstraint("is_available IN (0, 1)", name="ck_worker_profiles_available"),
)
Index(
    "idx_workers_category_available",
    worker_profiles.c.service_category,
    worker_profiles.c.is_available,
)

worker_availability = Table(
    "worker_availability",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column(
        "worker_id",
        Integer,
        ForeignKey("worker_profiles.user_id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("starts_at", Text, nullable=False),
    Column("ends_at", Text, nullable=False),
    CheckConstraint("ends_at > starts_at", name="ck_worker_availability_interval"),
    UniqueConstraint("worker_id", "starts_at", "ends_at", name="uq_worker_availability_slot"),
)
Index(
    "idx_availability_worker_time",
    worker_availability.c.worker_id,
    worker_availability.c.starts_at,
    worker_availability.c.ends_at,
)

bookings = Table(
    "bookings",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("customer_id", Integer, ForeignKey("users.id"), nullable=False),
    Column("worker_id", Integer, ForeignKey("worker_profiles.user_id"), nullable=False),
    Column("service_category", Text, nullable=False),
    Column("service_address", Text, nullable=False),
    Column("scheduled_at", Text, nullable=False),
    Column("scheduled_end", Text),
    Column("estimated_cost", REAL, nullable=False),
    Column("status", Text, nullable=False, server_default="pending"),
    Column("otp_hash", Text),
    Column("otp_expires_at", Text),
    Column("created_at", Text, nullable=False, server_default=func.current_timestamp()),
    CheckConstraint("estimated_cost >= 0", name="ck_bookings_estimated_cost"),
    CheckConstraint(
        "status IN ('pending', 'confirmed', 'in_progress', 'completed', 'cancelled')",
        name="ck_bookings_status",
    ),
)
Index("idx_bookings_customer_created", bookings.c.customer_id, bookings.c.created_at.desc())
Index("idx_bookings_worker_created", bookings.c.worker_id, bookings.c.created_at.desc())
Index(
    "idx_bookings_worker_interval",
    bookings.c.worker_id,
    bookings.c.status,
    bookings.c.scheduled_at,
    bookings.c.scheduled_end,
)

reviews = Table(
    "reviews",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("booking_id", Integer, ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False),
    Column("customer_id", Integer, ForeignKey("users.id"), nullable=False),
    Column("worker_id", Integer, ForeignKey("worker_profiles.user_id"), nullable=False),
    Column("rating", Integer, nullable=False),
    Column("review_text", Text),
    Column("created_at", Text, nullable=False, server_default=func.current_timestamp()),
    CheckConstraint("rating BETWEEN 1 AND 5", name="ck_reviews_rating"),
    UniqueConstraint("booking_id", name="uq_reviews_booking"),
)

chat_messages = Table(
    "chat_messages",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("booking_id", Integer, ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False),
    Column("sender_id", Integer, ForeignKey("users.id"), nullable=False),
    Column("message", Text, nullable=False),
    Column("sent_at", Text, nullable=False, server_default=func.current_timestamp()),
)
Index("idx_chat_booking_sent", chat_messages.c.booking_id, chat_messages.c.sent_at)
