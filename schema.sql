-- Core data model for the requested booking features.
-- Passwords are stored as hashes by the authentication step, never as plain text.

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL CHECK (role IN ('customer', 'worker')),
    full_name TEXT NOT NULL,
    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash TEXT NOT NULL,
    phone TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS worker_profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    service_category TEXT NOT NULL,
    description TEXT,
    hourly_rate REAL NOT NULL DEFAULT 0 CHECK (hourly_rate >= 0),
    latitude REAL,
    longitude REAL,
    is_available INTEGER NOT NULL DEFAULT 1 CHECK (is_available IN (0, 1))
);

CREATE TABLE IF NOT EXISTS worker_availability (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    worker_id INTEGER NOT NULL REFERENCES worker_profiles(user_id) ON DELETE CASCADE,
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    CHECK (ends_at > starts_at),
    UNIQUE (worker_id, starts_at, ends_at)
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES users(id),
    worker_id INTEGER NOT NULL REFERENCES worker_profiles(user_id),
    service_category TEXT NOT NULL,
    service_address TEXT NOT NULL,
    scheduled_at TEXT NOT NULL,
    scheduled_end TEXT,
    estimated_cost REAL NOT NULL CHECK (estimated_cost >= 0),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'confirmed', 'in_progress', 'completed', 'cancelled')),
    otp_hash TEXT,
    otp_expires_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL UNIQUE REFERENCES bookings(id) ON DELETE CASCADE,
    customer_id INTEGER NOT NULL REFERENCES users(id),
    worker_id INTEGER NOT NULL REFERENCES worker_profiles(user_id),
    rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    review_text TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    sender_id INTEGER NOT NULL REFERENCES users(id),
    message TEXT NOT NULL,
    sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_workers_category_available
    ON worker_profiles(service_category, is_available);
CREATE INDEX IF NOT EXISTS idx_availability_worker_time
    ON worker_availability(worker_id, starts_at, ends_at);
CREATE INDEX IF NOT EXISTS idx_bookings_customer_created
    ON bookings(customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_bookings_worker_created
    ON bookings(worker_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_chat_booking_sent
    ON chat_messages(booking_id, sent_at);

