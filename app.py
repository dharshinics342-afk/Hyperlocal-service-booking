from flask import Flask, request, jsonify, send_from_directory
from flask_socketio import SocketIO, join_room, emit
import sqlite3
import random
from werkzeug.security import generate_password_hash, check_password_hash
check_password_hash
app = Flask(__name__)
socketio = SocketIO(app, cors_allowed_origins="*")

DATABASE = "customers.db"

# Database Connection
def get_db():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn
# Database Creation
def create_database():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            phone TEXT NOT NULL,
            password TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            phone TEXT NOT NULL,
            skill TEXT NOT NULL,
            location TEXT NOT NULL,
            experience INTEGER NOT NULL,
            password TEXT NOT NULL,
            availability TEXT DEFAULT 'Available',
            rating REAL DEFAULT 0,
            latitude REAL,
            longitude REAL
        )
    """)

    # Update old workers table if necessary
    columns = [
        row["name"]
        for row in conn.execute("PRAGMA table_info(workers)").fetchall()
    ]

    if "availability" not in columns:
        conn.execute("""
            ALTER TABLE workers
            ADD COLUMN availability TEXT DEFAULT 'Available'
        """)

    if "rating" not in columns:
        conn.execute("""
            ALTER TABLE workers ADD COLUMN rating REAL DEFAULT 0
        """)

    if "latitude" not in columns:
        conn.execute("""
            ALTER TABLE workers ADD COLUMN latitude REAL
        """)

    if "longitude" not in columns:
        conn.execute("""
            ALTER TABLE workers ADD COLUMN longitude REAL
        """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room TEXT NOT NULL,
            sender TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS ratings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            worker_id INTEGER NOT NULL,
            customer_name TEXT NOT NULL,
            rating INTEGER NOT NULL,
            review TEXT
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS worker_availability (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            worker_id INTEGER NOT NULL,
            available_date TEXT NOT NULL,
            time_slot TEXT NOT NULL,
            status TEXT DEFAULT 'Available'
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_name TEXT NOT NULL,
            worker_id INTEGER NOT NULL,
            service TEXT NOT NULL,
            booking_date TEXT NOT NULL,
            time_slot TEXT NOT NULL,
            status TEXT DEFAULT 'Pending'
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS service_otps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            booking_id INTEGER NOT NULL,
            otp TEXT NOT NULL,
            status TEXT DEFAULT 'Pending'
        )
    """)

    conn.commit()
    conn.close()


# Home Page
@app.route("/")
def home():
    return send_from_directory(".", "index.html")


# Customer Registration
@app.route("/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}

    name = data.get("name")
    email = data.get("email")
    phone = data.get("phone")
    password = data.get("password")

    if not all([name, email, phone, password]):
        return jsonify({"message": "All fields are required"}), 400

    hashed_password = generate_password_hash(password)

    conn = get_db()

    try:
        conn.execute("""
            INSERT INTO customers (name, email, phone, password)
            VALUES (?, ?, ?, ?)
        """, (name, email, phone, hashed_password))

        conn.commit()
        return jsonify({"message": "Registration Successful!"}), 201

    except sqlite3.IntegrityError:
        return jsonify({"message": "Email already registered"}), 409

    finally:
        conn.close()


# Customer Login
@app.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}

    email = data.get("email")
    password = data.get("password")

    if not email or not password:
        return jsonify({"message": "Email and password are required"}), 400

    conn = get_db()

    user = conn.execute(
        "SELECT * FROM customers WHERE email = ?",
        (email,)
    ).fetchone()

    conn.close()

    if user and check_password_hash(user["password"], password):
        return jsonify({
            "message": "Login Successful!",
            "customer_name": user["name"]
        }), 200

    return jsonify({"message": "Invalid Email or Password"}), 401


# Worker Registration
@app.route("/worker-register", methods=["POST"])
def worker_register():
    data = request.get_json(silent=True) or {}

    name = data.get("name")
    email = data.get("email")
    phone = data.get("phone")
    skill = data.get("skill")
    location = data.get("location")
    experience = data.get("experience")
    password = data.get("password")

    if any(value is None or value == "" for value in [
        name, email, phone, skill, location, experience, password
    ]):
        return jsonify({"message": "All fields are required"}), 400

    try:
        experience = int(experience)
        if experience < 0:
            return jsonify({"message": "Invalid experience"}), 400
    except (ValueError, TypeError):
        return jsonify({"message": "Experience must be a number"}), 400

    hashed_password = generate_password_hash(password)
    conn = get_db()

    try:
        conn.execute("""
            INSERT INTO workers
            (name, email, phone, skill, location, experience, password)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            name, email, phone, skill,
            location, experience, hashed_password
        ))

        conn.commit()
        return jsonify({
            "message": "Worker Registration Successful!"
        }), 201

    except sqlite3.IntegrityError:
        return jsonify({"message": "Email already registered"}), 409

    finally:
        conn.close()


# Worker Login
@app.route("/worker-login", methods=["POST"])
def worker_login():
    data = request.get_json(silent=True) or {}

    email = data.get("email")
    password = data.get("password")

    if not email or not password:
        return jsonify({"message": "Email and password are required"}), 400

    conn = get_db()

    worker = conn.execute(
        "SELECT * FROM workers WHERE email = ?",
        (email,)
    ).fetchone()

    conn.close()

    if worker and check_password_hash(worker["password"], password):
        return jsonify({
            "message": "Worker Login Successful!",
            "worker_id": worker["id"],
            "worker_name": worker["name"]
        }), 200

    return jsonify({"message": "Invalid Email or Password"}), 401


# Smart Worker Recommendation
@app.route("/recommend-workers", methods=["GET"])
def recommend_workers():
    skill = request.args.get("skill")
    location = request.args.get("location")

    if not skill or not location:
        return jsonify({
            "message": "Please enter service and location"
        }), 400

    conn = get_db()

    workers = conn.execute("""
        SELECT id, name, phone, skill, location,
               experience, availability, rating
        FROM workers
        WHERE skill LIKE ?
        AND location LIKE ?
        AND availability = 'Available'
        ORDER BY rating DESC, experience DESC
    """, (f"%{skill}%", f"%{location}%")).fetchall()

    conn.close()

    return jsonify([dict(worker) for worker in workers]), 200


# Real-Time Chat
@socketio.on("join")
def handle_join(data):
    room = data.get("room")
    if room:
        join_room(room)


@socketio.on("send_message")
def handle_message(data):
    room = data.get("room")
    sender = data.get("sender")
    message = data.get("message")

    if not all([room, sender, message]):
        return

    conn = get_db()

    conn.execute("""
        INSERT INTO messages (room, sender, message)
        VALUES (?, ?, ?)
    """, (room, sender, message))

    conn.commit()
    conn.close()

    emit("receive_message", {
        "sender": sender,
        "message": message
    }, to=room)


# Alternative Worker Suggestion
@app.route("/alternative-workers", methods=["GET"])
def alternative_workers():
    skill = request.args.get("skill")
    location = request.args.get("location")
    unavailable_id = request.args.get("worker_id")

    if not skill or not location:
        return jsonify({"message": "Enter skill and location"}), 400

    conn = get_db()

    workers = conn.execute("""
        SELECT id, name, phone, skill, location,
               experience, availability, rating
        FROM workers
        WHERE skill LIKE ?
        AND location LIKE ?
        AND availability = 'Available'
        AND id != ?
        ORDER BY rating DESC, experience DESC
    """, (
        f"%{skill}%",
        f"%{location}%",
        unavailable_id or 0
    )).fetchall()

    conn.close()

    return jsonify([dict(worker) for worker in workers]), 200


# Service Cost Estimation
@app.route("/estimate-cost", methods=["GET"])
def estimate_cost():
    service = request.args.get("service")

    prices = {
        "electrician": 300,
        "plumber": 250,
        "cleaning": 500,
        "carpenter": 400
    }

    if not service:
        return jsonify({"message": "Please select a service"}), 400

    cost = prices.get(service.lower())

    if cost is None:
        return jsonify({"message": "Service not found"}), 404

    return jsonify({
        "service": service,
        "estimated_cost": cost,
        "message": "Approximate service cost"
    }), 200


# Add Worker Availability
@app.route("/add-availability", methods=["POST"])
def add_availability():
    data = request.get_json(silent=True) or {}

    worker_id = data.get("worker_id")
    available_date = data.get("available_date")
    time_slot = data.get("time_slot")

    if not all([worker_id, available_date, time_slot]):
        return jsonify({"message": "All fields are required"}), 400

    conn = get_db()

    conn.execute("""
        INSERT INTO worker_availability
        (worker_id, available_date, time_slot)
        VALUES (?, ?, ?)
    """, (worker_id, available_date, time_slot))

    conn.commit()
    conn.close()

    return jsonify({"message": "Availability added successfully!"}), 201


# View Worker Availability
@app.route("/worker-availability", methods=["GET"])
def get_worker_availability():
    worker_id = request.args.get("worker_id")

    if not worker_id:
        return jsonify({"message": "Worker ID is required"}), 400

    conn = get_db()

    slots = conn.execute("""
        SELECT available_date, time_slot, status
        FROM worker_availability
        WHERE worker_id = ?
        AND status = 'Available'
        ORDER BY available_date
    """, (worker_id,)).fetchall()

    conn.close()

    return jsonify([dict(slot) for slot in slots]), 200


# Submit Worker Rating
@app.route("/submit-rating", methods=["POST"])
def submit_rating():
    data = request.get_json(silent=True) or {}

    worker_id = data.get("worker_id")
    customer_name = data.get("customer_name")
    rating = data.get("rating")
    review = data.get("review", "")

    if not worker_id or not customer_name or not rating:
        return jsonify({"message": "All required fields are needed"}), 400

    try:
        rating = int(rating)
        worker_id = int(worker_id)

        if rating < 1 or rating > 5:
            return jsonify({"message": "Rating must be between 1 and 5"}), 400

        conn = get_db()

        conn.execute("""
            INSERT INTO ratings
            (worker_id, customer_name, rating, review)
            VALUES (?, ?, ?, ?)
        """, (worker_id, customer_name, rating, review))

        average = conn.execute(
            "SELECT AVG(rating) FROM ratings WHERE worker_id = ?",
            (worker_id,)
        ).fetchone()[0]

        conn.execute(
            "UPDATE workers SET rating = ? WHERE id = ?",
            (average, worker_id)
        )

        conn.commit()
        conn.close()

        return jsonify({"message": "Rating submitted successfully!"}), 201

    except (ValueError, TypeError):
        return jsonify({"message": "Invalid rating details"}), 400


# Create Booking
@app.route("/create-booking", methods=["POST"])
def create_booking():
    data = request.get_json(silent=True) or {}

    customer_name = data.get("customer_name")
    worker_id = data.get("worker_id")
    service = data.get("service")
    booking_date = data.get("booking_date")
    time_slot = data.get("time_slot")

    if not all([
        customer_name, worker_id, service,
        booking_date, time_slot
    ]):
        return jsonify({"message": "Please fill all fields!"}), 400

    conn = get_db()

    conn.execute("""
        INSERT INTO bookings
        (customer_name, worker_id, service, booking_date, time_slot)
        VALUES (?, ?, ?, ?, ?)
    """, (
        customer_name, worker_id, service,
        booking_date, time_slot
    ))

    conn.commit()
    conn.close()

    return jsonify({"message": "Booking Created Successfully!"}), 201


# View Customer Bookings
@app.route("/my-bookings", methods=["GET"])
def my_bookings():
    customer_name = request.args.get("customer_name")

    if not customer_name:
        return jsonify({"message": "Customer name is required"}), 400

    conn = get_db()

    bookings = conn.execute("""
        SELECT * FROM bookings
        WHERE customer_name = ?
        ORDER BY id DESC
    """, (customer_name,)).fetchall()

    conn.close()

    return jsonify([dict(row) for row in bookings]), 200


# Generate Service Completion OTP
@app.route("/generate-otp", methods=["POST"])
def generate_otp():
    data = request.get_json(silent=True) or {}

    booking_id = data.get("booking_id")

    if not booking_id:
        return jsonify({"message": "Booking ID is required"}), 400

    otp = str(random.randint(100000, 999999))

    conn = get_db()

    conn.execute("""
        INSERT INTO service_otps (booking_id, otp)
        VALUES (?, ?)
    """, (booking_id, otp))

    conn.commit()
    conn.close()

    return jsonify({
        "message": "OTP generated successfully!",
        "otp": otp
    }), 201


# Verify Service Completion OTP
@app.route("/verify-otp", methods=["POST"])
def verify_otp():
    data = request.get_json(silent=True) or {}

    booking_id = data.get("booking_id")
    entered_otp = data.get("otp")

    if not booking_id or not entered_otp:
        return jsonify({
            "message": "Booking ID and OTP are required"
        }), 400

    conn = get_db()

    record = conn.execute("""
        SELECT id FROM service_otps
        WHERE booking_id = ?
        AND otp = ?
        AND status = 'Pending'
        ORDER BY id DESC
        LIMIT 1
    """, (booking_id, entered_otp)).fetchone()

    if record:
        conn.execute("""
            UPDATE service_otps
            SET status = 'Completed'
            WHERE id = ?
        """, (record["id"],))

        conn.commit()
        conn.close()

        return jsonify({
            "message": "Service Completed Successfully!"
        }), 200

    conn.close()

    return jsonify({"message": "Invalid OTP!"}), 400


# Update Worker Location
@app.route("/update-worker-location", methods=["POST"])
def update_worker_location():
    data = request.get_json(silent=True) or {}

    worker_id = data.get("worker_id")
    latitude = data.get("latitude")
    longitude = data.get("longitude")

    if worker_id is None or latitude is None or longitude is None:
        return jsonify({"message": "All fields are required"}), 400

    conn = get_db()

    conn.execute("""
        UPDATE workers
        SET latitude = ?, longitude = ?
        WHERE id = ?
    """, (latitude, longitude, worker_id))

    conn.commit()
    conn.close()

    return jsonify({
        "message": "Worker location updated successfully!"
    }), 200


# Map Workers
@app.route("/map-workers", methods=["GET"])
def map_workers():
    conn = get_db()

    workers = conn.execute("""
        SELECT id, name, skill, location,
               availability, latitude, longitude
        FROM workers
    """).fetchall()

    conn.close()

    return jsonify([dict(worker) for worker in workers]), 200
# Run Application
if __name__ == "__main__":
    create_database()
    socketio.run(app, host="0.0.0.0", port=5000, debug=True)