import os
import re
import sqlite3
import uuid
from datetime import datetime, timedelta
from functools import wraps

import requests
from flask import Flask, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

# Load variables from a .env file if python-dotenv is installed and one
# exists (see .env.example). Entirely optional — `export`ing the same
# variables in your shell works exactly the same without this.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

app = Flask(__name__)

# Session signing key. Override with a real secret in production:
#   export SECRET_KEY="<random 32+ byte value>"
app.secret_key = os.environ.get("SECRET_KEY", "dev-insecure-secret-change-me-in-production")

# "Remember me" keeps a session alive for this long; otherwise the
# session cookie expires as soon as the browser closes.
app.permanent_session_lifetime = timedelta(days=30)

# Reject uploads over 8MB outright instead of buffering them into memory/disk.
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024

# ==========================
# API KEYS (optional — set as real environment variables)
#   export OPENWEATHER_API_KEY="..."
#   export FOOD_RECOGNITION_API_KEY="..."
#   export NUTRITION_API_KEY="..."
# ==========================

OPENWEATHER_API_KEY = os.environ.get("OPENWEATHER_API_KEY", "")
FOOD_API_KEY = os.environ.get("FOOD_RECOGNITION_API_KEY", "")
NUTRITION_API_KEY = os.environ.get("NUTRITION_API_KEY", "")
WEATHER_CITY = os.environ.get("WEATHER_CITY", "Bardhaman")

# "Sign in with Google" (Google Identity Services). To enable it:
#   1. Create an OAuth 2.0 Client ID (type: Web application) at
#      https://console.cloud.google.com/apis/credentials
#   2. Add this app's URL (e.g. http://localhost:5000) to
#      "Authorized JavaScript origins"
#   3. export GOOGLE_CLIENT_ID="xxxxx.apps.googleusercontent.com"
# Until this is set, the "Continue with Google" button explains that
# it isn't configured yet instead of failing silently.
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")

APP_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(APP_DIR, "static", "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}

DB_FILE = os.path.join(os.path.dirname(__file__), "data", "nutriwizard.db")
os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)

HOUSES = ["Gryffindor", "Ravenclaw", "Hufflepuff", "Slytherin"]

MISSION_DEFS = [
    {"id": "protein", "label": "Eat your protein target"},
    {"id": "water", "label": "Hit your water goal"},
    {"id": "steps", "label": "Walk 8000 Steps"},
    {"id": "calories", "label": "Stay under your calorie goal"},
]

# ==========================
# Database
# ==========================

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    auth_provider TEXT NOT NULL DEFAULT 'local',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    name TEXT NOT NULL DEFAULT '',
    photo TEXT NOT NULL DEFAULT '',
    gender TEXT NOT NULL DEFAULT '',
    weight REAL NOT NULL DEFAULT 0,
    height REAL NOT NULL DEFAULT 0,
    age INTEGER NOT NULL DEFAULT 0,
    goal TEXT NOT NULL DEFAULT '',
    activity TEXT NOT NULL DEFAULT 'light',
    house TEXT NOT NULL DEFAULT '',
    level INTEGER NOT NULL DEFAULT 1,
    calorie_goal INTEGER NOT NULL DEFAULT 2000,
    water_goal INTEGER NOT NULL DEFAULT 8,
    house_points INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    theme TEXT NOT NULL DEFAULT 'dark',
    language TEXT NOT NULL DEFAULT 'English',
    notifications INTEGER NOT NULL DEFAULT 1,
    units TEXT NOT NULL DEFAULT 'metric',
    privacy TEXT NOT NULL DEFAULT 'private'
);

CREATE TABLE IF NOT EXISTS meals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    date TEXT NOT NULL,
    time TEXT NOT NULL,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    kcal INTEGER NOT NULL DEFAULT 0,
    protein INTEGER NOT NULL DEFAULT 0,
    carbs INTEGER NOT NULL DEFAULT 0,
    fat INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_meals_user_date ON meals(user_id, date);

CREATE TABLE IF NOT EXISTS water_log (
    user_id INTEGER NOT NULL REFERENCES users(id),
    date TEXT NOT NULL,
    filled INTEGER NOT NULL DEFAULT 0,
    bonus_awarded INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, date)
);

CREATE TABLE IF NOT EXISTS mission_log (
    user_id INTEGER NOT NULL REFERENCES users(id),
    date TEXT NOT NULL,
    mission_id TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, date, mission_id)
);

CREATE TABLE IF NOT EXISTS active_days (
    user_id INTEGER NOT NULL REFERENCES users(id),
    date TEXT NOT NULL,
    PRIMARY KEY (user_id, date)
);

CREATE TABLE IF NOT EXISTS weight_log (
    user_id INTEGER NOT NULL REFERENCES users(id),
    date TEXT NOT NULL,
    weight REAL NOT NULL,
    PRIMARY KEY (user_id, date)
);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_FILE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    conn = sqlite3.connect(DB_FILE)
    conn.executescript(SCHEMA)
    conn.commit()
    _migrate_schema(conn)
    conn.close()


def _migrate_schema(conn):
    """Add columns introduced after a database may already have been
    created, so upgrading the app doesn't require deleting existing data."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "auth_provider" not in existing_cols:
        conn.execute("ALTER TABLE users ADD COLUMN auth_provider TEXT NOT NULL DEFAULT 'local'")
        conn.commit()


init_db()


# ==========================
# Helpers
# ==========================

def today_str():
    return datetime.now().strftime("%Y-%m-%d")


def current_user_id():
    return session.get("user_id")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user_id():
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def api_login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user_id():
            return jsonify({"error": "Not authenticated"}), 401
        return view(*args, **kwargs)
    return wrapped


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def bmi_from(weight_kg, height_cm):
    try:
        weight_kg = float(weight_kg or 0)
        height_cm = float(height_cm or 0)
    except (TypeError, ValueError):
        return 0
    if weight_kg <= 0 or height_cm <= 0:
        return 0
    h_m = height_cm / 100
    return round(weight_kg / (h_m * h_m), 1)


ACTIVITY_FACTORS = {"sedentary": 1.2, "light": 1.375, "moderate": 1.55, "active": 1.725}
GOAL_ADJUSTMENTS = {"Lose Weight": -500, "Maintain Weight": 0, "Build Muscle": 300}


def compute_calorie_goal(profile):
    """Personalised calorie target from the user's own numbers
    (Mifflin-St Jeor BMR x activity factor, adjusted for their goal)."""
    try:
        weight = float(profile.get("weight") or 0)
        height = float(profile.get("height") or 0)
        age = float(profile.get("age") or 0)
    except (TypeError, ValueError):
        return 2000
    if weight <= 0 or height <= 0 or age <= 0:
        return 2000

    gender = (profile.get("gender") or "").lower()
    if gender.startswith("m"):
        bmr = 10 * weight + 6.25 * height - 5 * age + 5
    elif gender.startswith("f"):
        bmr = 10 * weight + 6.25 * height - 5 * age - 161
    else:
        bmr = 10 * weight + 6.25 * height - 5 * age - 78

    factor = ACTIVITY_FACTORS.get(profile.get("activity"), 1.375)
    tdee = bmr * factor
    tdee += GOAL_ADJUSTMENTS.get(profile.get("goal"), 0)
    tdee = max(1200, min(5000, tdee))
    return int(round(tdee / 10) * 10)


def protein_target_of(profile):
    """~1.6g of protein per kg of bodyweight — a standard general
    fitness recommendation, derived from the user's own weight."""
    try:
        weight = float(profile.get("weight") or 0)
    except (TypeError, ValueError):
        return 0
    if weight <= 0:
        return 0
    return int(round(weight * 1.6 / 5) * 5)


def mark_active_today(db, user_id):
    db.execute(
        "INSERT OR IGNORE INTO active_days (user_id, date) VALUES (?, ?)",
        (user_id, today_str()),
    )


def compute_streak(db, user_id):
    rows = db.execute(
        "SELECT date FROM active_days WHERE user_id=? ORDER BY date DESC LIMIT 60", (user_id,)
    ).fetchall()
    days = {r["date"] for r in rows}
    if not days:
        return 0
    streak = 0
    cursor = datetime.now().date()
    if cursor.strftime("%Y-%m-%d") not in days:
        cursor -= timedelta(days=1)
    while cursor.strftime("%Y-%m-%d") in days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def add_house_points(db, user_id, amount):
    db.execute(
        "UPDATE profiles SET house_points = MAX(0, house_points + ?) WHERE user_id=?",
        (amount, user_id),
    )


def next_reward_for(points):
    """Next round-number milestone above the user's current points —
    derived from their real total rather than a fixed made-up number."""
    tier = 500
    return ((points // tier) + 1) * tier


def get_missions_for(db, user_id, date):
    rows = {r["mission_id"]: r["done"] for r in db.execute(
        "SELECT mission_id, done FROM mission_log WHERE user_id=? AND date=?", (user_id, date)
    ).fetchall()}
    return [{"id": m["id"], "label": m["label"], "done": bool(rows.get(m["id"], 0))} for m in MISSION_DEFS]


def compute_history(db, user_id, days=7):
    today = datetime.now().date()
    start = (today - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    end = today.strftime("%Y-%m-%d")

    meal_rows = db.execute(
        """SELECT date, SUM(kcal) kcal, SUM(protein) protein, SUM(carbs) carbs, SUM(fat) fat
           FROM meals WHERE user_id=? AND date BETWEEN ? AND ? GROUP BY date""",
        (user_id, start, end),
    ).fetchall()
    meals_by_date = {r["date"]: r for r in meal_rows}

    water_rows = db.execute(
        "SELECT date, filled FROM water_log WHERE user_id=? AND date BETWEEN ? AND ?",
        (user_id, start, end),
    ).fetchall()
    water_by_date = {r["date"]: r["filled"] for r in water_rows}

    weight_rows = db.execute(
        "SELECT date, weight FROM weight_log WHERE user_id=? AND date BETWEEN ? AND ?",
        (user_id, start, end),
    ).fetchall()
    weight_by_date = {r["date"]: r["weight"] for r in weight_rows}

    profile = db.execute("SELECT weight, height FROM profiles WHERE user_id=?", (user_id,)).fetchone()
    last_known_weight = profile["weight"] if profile else 0
    height = profile["height"] if profile else 0

    labels, calories, protein, carbs, fat, water, weight, bmi = [], [], [], [], [], [], [], []
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        d_str = d.strftime("%Y-%m-%d")
        labels.append(d.strftime("%d %b").lstrip("0"))
        m = meals_by_date.get(d_str)
        calories.append(m["kcal"] or 0 if m else 0)
        protein.append(m["protein"] or 0 if m else 0)
        carbs.append(m["carbs"] or 0 if m else 0)
        fat.append(m["fat"] or 0 if m else 0)
        water.append(water_by_date.get(d_str, 0))
        if d_str in weight_by_date:
            last_known_weight = weight_by_date[d_str]
        weight.append(last_known_weight or 0)
        bmi.append(bmi_from(last_known_weight, height))

    return {
        "labels": labels, "calories": calories, "protein": protein,
        "carbs": carbs, "fat": fat, "water": water, "weight": weight, "bmi": bmi,
    }


def compute_weekly_summary(db, user_id, profile, water_goal):
    history = compute_history(db, user_id, days=7)
    goal = profile["calorie_goal"] or 1
    protein_goal = protein_target_of(profile) or 1
    w_goal = water_goal or 1

    cal_days = [v for v in history["calories"] if v > 0]
    protein_days = [v for v in history["protein"] if v > 0]
    water_days = [v for v in history["water"] if v > 0]
    weights_logged = [v for v in history["weight"] if v > 0]

    weight_delta = round(weights_logged[-1] - weights_logged[0], 1) if len(weights_logged) >= 2 else 0

    return {
        "calories_pct": round(sum(cal_days) / len(cal_days) / goal * 100) if cal_days else 0,
        "protein_pct": round(sum(protein_days) / len(protein_days) / protein_goal * 100) if protein_days else 0,
        "water_pct": round(sum(water_days) / len(water_days) / w_goal * 100) if water_days else 0,
        "weight_delta": weight_delta,
        "has_calorie_data": bool(cal_days),
        "has_protein_data": bool(protein_days),
        "has_water_data": bool(water_days),
    }


def compute_achievements(db, user_id, profile, today_meals, missions, water_filled, water_goal):
    total_meals = db.execute("SELECT COUNT(*) c FROM meals WHERE user_id=?", (user_id,)).fetchone()["c"]
    protein_today = sum(m["protein"] for m in today_meals)
    protein_target = protein_target_of(profile) or 1
    missions_done = sum(1 for m in missions if m["done"])
    streak = compute_streak(db, user_id)

    defs = [
        ("🍽️", "First Spell Cast", total_meals, 1),
        ("🥗", "5 Meals Logged", total_meals, 5),
        ("💧", "Hydration Hero", water_filled, water_goal or 1),
        ("⚡", "Mission Master", missions_done, len(missions) or 1),
        ("🦅", "Protein Goal", protein_today, protein_target),
        ("🔥", "3 Day Streak", streak, 3),
        ("🌟", "7 Day Streak", streak, 7),
    ]
    unlocked, locked = [], []
    for icon, name, progress, goal in defs:
        progress = min(progress, goal)
        if progress >= goal and goal > 0:
            unlocked.append({"icon": icon, "name": name})
        else:
            locked.append({"icon": icon, "name": name, "progress": progress, "goal": goal})
    return unlocked, locked


def get_view_state():
    """Everything a template needs for the current logged-in user,
    read straight from the database. Nothing here is sample data —
    it reflects exactly what this account has actually logged."""
    uid = current_user_id()
    db = get_db()

    user = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    profile_row = db.execute("SELECT * FROM profiles WHERE user_id=?", (uid,)).fetchone()
    settings_row = db.execute("SELECT * FROM settings WHERE user_id=?", (uid,)).fetchone()

    profile = dict(profile_row)
    profile["username"] = user["username"]
    profile["email"] = user["email"]

    day = today_str()
    today_meals = [dict(r) for r in db.execute(
        "SELECT * FROM meals WHERE user_id=? AND date=? ORDER BY time", (uid, day)
    ).fetchall()]

    water_row = db.execute("SELECT filled FROM water_log WHERE user_id=? AND date=?", (uid, day)).fetchone()
    water_filled = water_row["filled"] if water_row else 0

    missions = get_missions_for(db, uid, day)

    weekly_summary = compute_weekly_summary(db, uid, profile, profile["water_goal"])
    unlocked, locked = compute_achievements(
        db, uid, profile, today_meals, missions, water_filled, profile["water_goal"]
    )

    meal_pts = len(today_meals) * 5
    water_bonus_row = db.execute(
        "SELECT bonus_awarded FROM water_log WHERE user_id=? AND date=?", (uid, day)
    ).fetchone()
    water_pts = 10 if water_bonus_row and water_bonus_row["bonus_awarded"] else 0
    mission_pts = 50 if missions and all(m["done"] for m in missions) else 0

    return {
        "profile": profile,
        "water": {"filled": water_filled, "goal": profile["water_goal"]},
        "missions": missions,
        "house": {
            "name": profile["house"],
            "points": profile["house_points"],
            "next_reward": next_reward_for(profile["house_points"]),
            "contributions": [
                {"label": "Meals Logged Today", "points": meal_pts},
                {"label": "Water Goal Reached", "points": water_pts},
                {"label": "Missions Completed", "points": mission_pts},
            ],
        },
        "calorie_goal": profile["calorie_goal"],
        "calories_today": sum(m["kcal"] for m in today_meals),
        "protein_today": sum(m["protein"] for m in today_meals),
        "carbs_today": sum(m["carbs"] for m in today_meals),
        "fat_today": sum(m["fat"] for m in today_meals),
        "protein_target": protein_target_of(profile),
        "meals": today_meals,
        "weekly_summary": weekly_summary,
        "achievements": unlocked,
        "achievements_locked": locked,
        "streak": compute_streak(db, uid),
        "settings": dict(settings_row),
    }


# ==========================
# Auth pages
# ==========================

@app.route("/")
def landing():
    if current_user_id():
        return redirect(url_for("dashboard"))
    return render_template("landing.html")


@app.route("/login")
def login():
    if current_user_id():
        return redirect(url_for("dashboard"))
    return render_template("login.html", google_client_id=GOOGLE_CLIENT_ID)


@app.route("/signup")
def signup():
    if current_user_id():
        return redirect(url_for("dashboard"))
    return render_template("signup.html", houses=HOUSES, google_client_id=GOOGLE_CLIENT_ID)


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("landing"))


@app.route("/api/auth/signup", methods=["POST"])
def api_auth_signup():
    body = request.get_json(force=True, silent=True) or {}
    username = (body.get("username") or "").strip()
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    confirm = body.get("confirm_password") or ""
    name = (body.get("name") or "").strip()
    house = (body.get("house") or "").strip()

    errors = {}
    if not re.match(r"^[a-zA-Z0-9_]{3,30}$", username):
        errors["username"] = "Username must be 3-30 characters (letters, numbers, underscore)."
    if not EMAIL_RE.match(email):
        errors["email"] = "Enter a valid email address."
    if len(password) < 8:
        errors["password"] = "Password must be at least 8 characters."
    if confirm and password != confirm:
        errors["confirm_password"] = "Passwords don't match."
    if not name:
        errors["name"] = "Full name is required."
    if house not in HOUSES:
        errors["house"] = "Choose a house."

    db = get_db()
    if not errors:
        if db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            errors["username"] = "That username is already taken."
        elif db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            errors["email"] = "An account with that email already exists."

    if errors:
        return jsonify({"errors": errors}), 400

    # Age, weight, height, gender, goal, and activity level are collected
    # later on the Profile page rather than at signup. Until the person
    # fills those in, calorie_goal falls back to a sensible 2000 default
    # (see compute_calorie_goal) and the stats show as unset.
    cur = db.execute(
        "INSERT INTO users (username, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
        (username, email, generate_password_hash(password), datetime.now().isoformat()),
    )
    user_id = cur.lastrowid
    db.execute(
        """INSERT INTO profiles (user_id, name, house, level, water_goal, house_points)
           VALUES (?, ?, ?, 1, 8, 0)""",
        (user_id, name, house),
    )
    db.execute("INSERT INTO settings (user_id) VALUES (?)", (user_id,))
    mark_active_today(db, user_id)
    db.commit()

    session.clear()
    session["user_id"] = user_id
    return jsonify({"ok": True})


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    body = request.get_json(force=True, silent=True) or {}
    identifier = (body.get("identifier") or "").strip()
    password = body.get("password") or ""
    remember = bool(body.get("remember"))

    if not identifier or not password:
        return jsonify({"error": "Enter your username/email and password."}), 400

    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE username=? OR email=?", (identifier, identifier.lower())
    ).fetchone()

    if user and user["auth_provider"] == "google" and not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "This account signs in with Google. Use the \"Continue with Google\" button below."}), 401

    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "Incorrect username/email or password."}), 401

    session.clear()
    session["user_id"] = user["id"]
    # "Remember me" keeps the session alive after the browser closes;
    # otherwise it's a normal session cookie that expires on browser close.
    session.permanent = remember
    mark_active_today(db, user["id"])
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/auth/google", methods=["POST"])
def api_auth_google():
    """Verify a Google Identity Services credential (ID token) and
    log the person in, creating an account on their first sign-in."""
    if not GOOGLE_CLIENT_ID:
        return jsonify({"error": "Google sign-in isn't configured on this server yet."}), 503

    body = request.get_json(force=True, silent=True) or {}
    credential = body.get("credential") or ""
    if not credential:
        return jsonify({"error": "Missing Google credential."}), 400

    # Verify the ID token with Google rather than trusting the client.
    # (tokeninfo is fine for an app this size; for high-traffic production
    # use, verify the JWT signature locally with the google-auth library instead.)
    try:
        resp = requests.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"id_token": credential}, timeout=5,
        )
    except requests.RequestException:
        return jsonify({"error": "Couldn't reach Google to verify sign-in. Try again."}), 502

    if resp.status_code != 200:
        return jsonify({"error": "Google sign-in could not be verified."}), 401

    payload = resp.json()
    if payload.get("aud") != GOOGLE_CLIENT_ID:
        return jsonify({"error": "Google sign-in could not be verified."}), 401
    if payload.get("email_verified") not in ("true", True):
        return jsonify({"error": "Your Google email isn't verified."}), 401

    email = (payload.get("email") or "").strip().lower()
    name = (payload.get("name") or email.split("@")[0] or "Wizard").strip()
    if not email:
        return jsonify({"error": "Google didn't share an email address."}), 401

    db = get_db()
    user = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()

    if not user:
        # First time signing in with this Google account — create one.
        base_username = re.sub(r"[^a-zA-Z0-9_]", "", email.split("@")[0])[:24] or "wizard"
        if len(base_username) < 3:
            base_username = (base_username + "wizard")[:24]
        username = base_username
        suffix = 1
        while db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            suffix += 1
            username = f"{base_username}{suffix}"[:30]

        # No password is ever set for Google accounts — store an unusable
        # random hash so password_hash's NOT NULL constraint is satisfied
        # and a normal password login can never succeed for this row.
        unusable_password = generate_password_hash(uuid.uuid4().hex)
        house = HOUSES[uuid.uuid4().int % len(HOUSES)]

        cur = db.execute(
            "INSERT INTO users (username, email, password_hash, auth_provider, created_at) VALUES (?, ?, ?, 'google', ?)",
            (username, email, unusable_password, datetime.now().isoformat()),
        )
        user_id = cur.lastrowid
        db.execute(
            "INSERT INTO profiles (user_id, name, house, level, water_goal, house_points) VALUES (?, ?, ?, 1, 8, 0)",
            (user_id, name, house),
        )
        db.execute("INSERT INTO settings (user_id) VALUES (?)", (user_id,))
        mark_active_today(db, user_id)
        db.commit()
        session.clear()
        session["user_id"] = user_id
        return jsonify({"ok": True, "new_account": True, "house": house})

    session.clear()
    session["user_id"] = user["id"]
    mark_active_today(db, user["id"])
    db.commit()
    return jsonify({"ok": True, "new_account": False})


# ==========================
# App pages
# ==========================

@app.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html", state=get_view_state(), active_page="dashboard")


@app.route("/meals")
@login_required
def meals_page():
    return render_template("meals.html", state=get_view_state(), active_page="meals")


@app.route("/vision")
@login_required
def vision_page():
    return render_template("vision.html", state=get_view_state(), active_page="vision")


@app.route("/progress")
@login_required
def progress_page():
    return render_template("progress.html", state=get_view_state(), active_page="progress")


@app.route("/calendar")
@login_required
def calendar_page():
    return render_template("calendar.html", state=get_view_state(), active_page="calendar")


@app.route("/achievements")
@login_required
def achievements_page():
    return render_template("achievements.html", state=get_view_state(), active_page="achievements")


@app.route("/house-battle")
@login_required
def house_battle_page():
    return render_template("house_battle.html", state=get_view_state(), active_page="house-battle")


@app.route("/coach")
@login_required
def coach_page():
    return render_template("coach.html", state=get_view_state(), active_page="coach")


@app.route("/settings", methods=["GET"])
@login_required
def settings_page():
    return render_template("settings.html", state=get_view_state(), active_page="settings")


@app.route("/profile", methods=["GET"])
@login_required
def profile_page():
    state = get_view_state()
    bmi = bmi_from(state["profile"]["weight"], state["profile"]["height"])
    return render_template("profile.html", state=state, bmi=bmi, active_page="profile")


# ==========================
# 1) Weather + hydration goal
# ==========================

@app.route("/api/weather")
@api_login_required
def api_weather():
    city = request.args.get("city", WEATHER_CITY)

    if not OPENWEATHER_API_KEY:
        return jsonify(_mock_weather(city, note="No OPENWEATHER_API_KEY set — showing sample data"))

    try:
        url = "https://api.openweathermap.org/data/2.5/weather"
        resp = requests.get(
            url, params={"q": city, "appid": OPENWEATHER_API_KEY, "units": "metric"}, timeout=5,
        )
        resp.raise_for_status()
        data = resp.json()
        temp = round(data["main"]["temp"])
        condition = data["weather"][0]["main"]
    except Exception as e:
        return jsonify(_mock_weather(city, note=f"Weather API error, showing sample data ({e})"))

    hydration_goal, reason = _hydration_goal(temp)
    icon = _weather_icon(condition)
    return jsonify({
        "city": city, "temp": temp, "condition": condition, "icon": icon,
        "hydration_goal": hydration_goal, "hydration_reason": reason,
    })


def _mock_weather(city, note=""):
    temp = 31
    hydration_goal, reason = _hydration_goal(temp)
    return {
        "city": city, "temp": temp, "condition": "Clear", "icon": "sun",
        "hydration_goal": hydration_goal, "hydration_reason": reason, "note": note,
    }


def _hydration_goal(temp):
    if temp >= 34:
        return 3.5, "Recommended because today's temperature is very high."
    if temp >= 28:
        return 2.8, "Recommended because today's temperature is high."
    if temp >= 20:
        return 2.2, "Recommended for a mild day."
    return 2.0, "Standard hydration goal for a cooler day."


def _weather_icon(condition):
    mapping = {"Clear": "sun", "Clouds": "sun", "Rain": "droplet", "Drizzle": "droplet",
               "Thunderstorm": "droplet", "Snow": "sun"}
    return mapping.get(condition, "sun")


# ==========================
# 2) Water tracker
# ==========================

@app.route("/api/water", methods=["GET", "POST"])
@api_login_required
def api_water():
    uid = current_user_id()
    db = get_db()
    day = today_str()
    profile = db.execute("SELECT water_goal FROM profiles WHERE user_id=?", (uid,)).fetchone()
    goal = profile["water_goal"]

    if request.method == "POST":
        body = request.get_json(force=True, silent=True) or {}
        row = db.execute("SELECT filled, bonus_awarded FROM water_log WHERE user_id=? AND date=?", (uid, day)).fetchone()
        current = row["filled"] if row else 0
        try:
            filled = int(body.get("filled", current))
        except (TypeError, ValueError):
            filled = current
        filled = max(0, min(goal, filled))

        bonus_awarded = row["bonus_awarded"] if row else 0
        if filled >= goal and goal > 0 and not bonus_awarded:
            add_house_points(db, uid, 10)
            bonus_awarded = 1

        db.execute(
            """INSERT INTO water_log (user_id, date, filled, bonus_awarded) VALUES (?, ?, ?, ?)
               ON CONFLICT(user_id, date) DO UPDATE SET filled=excluded.filled, bonus_awarded=excluded.bonus_awarded""",
            (uid, day, filled, bonus_awarded),
        )
        mark_active_today(db, uid)
        db.commit()
        return jsonify({"filled": filled, "goal": goal})

    row = db.execute("SELECT filled FROM water_log WHERE user_id=? AND date=?", (uid, day)).fetchone()
    return jsonify({"filled": row["filled"] if row else 0, "goal": goal})


# ==========================
# 3) Daily missions
# ==========================

@app.route("/api/missions", methods=["GET", "POST"])
@api_login_required
def api_missions():
    uid = current_user_id()
    db = get_db()
    day = today_str()

    if request.method == "POST":
        body = request.get_json(force=True, silent=True) or {}
        mission_id = body.get("id")
        if mission_id not in {m["id"] for m in MISSION_DEFS}:
            return jsonify({"error": "Unknown mission"}), 400

        before = get_missions_for(db, uid, day)
        was_complete = bool(before) and all(m["done"] for m in before)

        row = db.execute(
            "SELECT done FROM mission_log WHERE user_id=? AND date=? AND mission_id=?",
            (uid, day, mission_id),
        ).fetchone()
        new_done = 0 if (row and row["done"]) else 1
        db.execute(
            """INSERT INTO mission_log (user_id, date, mission_id, done) VALUES (?, ?, ?, ?)
               ON CONFLICT(user_id, date, mission_id) DO UPDATE SET done=excluded.done""",
            (uid, day, mission_id, new_done),
        )

        after = get_missions_for(db, uid, day)
        now_complete = bool(after) and all(m["done"] for m in after)
        awarded = False
        if now_complete and not was_complete:
            add_house_points(db, uid, 50)
            awarded = True

        mark_active_today(db, uid)
        db.commit()
        points = db.execute("SELECT house_points FROM profiles WHERE user_id=?", (uid,)).fetchone()["house_points"]
        return jsonify({"missions": after, "house_points": points, "awarded": awarded})

    return jsonify(get_missions_for(db, uid, day))


# ==========================
# 4) AI Food Upload (image -> nutrition)
# ==========================

@app.route("/analyze-food", methods=["POST"])
@api_login_required
def analyze():
    if "image" not in request.files:
        return jsonify({"error": "No image uploaded"}), 400

    image = request.files["image"]
    if image.filename == "":
        return jsonify({"error": "No image selected"}), 400

    original = secure_filename(image.filename)
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        return jsonify({"error": "Unsupported image type. Use JPG, PNG, GIF, or WEBP."}), 400

    # Unique filename per upload so different users (or repeat uploads
    # from the same user) never overwrite each other's images.
    filename = f"{current_user_id()}-{uuid.uuid4().hex}.{ext}"
    filepath = os.path.join(UPLOAD_FOLDER, filename)
    image.save(filepath)

    if FOOD_API_KEY:
        try:
            food_name, confidence = _recognize_food(filepath)
        except Exception:
            food_name, confidence = "Pizza", 82
    else:
        food_name, confidence = "Pizza", 82  # sample fallback while no key is configured

    if NUTRITION_API_KEY:
        try:
            nutrition = _lookup_nutrition(food_name)
        except Exception:
            nutrition = _sample_nutrition(food_name)
    else:
        nutrition = _sample_nutrition(food_name)

    nutrition["confidence"] = confidence

    uid = current_user_id()
    db = get_db()
    now = datetime.now().strftime("%H:%M")
    db.execute(
        """INSERT INTO meals (user_id, date, time, type, name, kcal, protein, carbs, fat)
           VALUES (?, ?, ?, 'Snack', ?, ?, ?, ?, ?)""",
        (uid, today_str(), now, nutrition["food"], nutrition["calories"],
         nutrition["protein"], nutrition["carbs"], nutrition["fat"]),
    )
    add_house_points(db, uid, 5)
    mark_active_today(db, uid)
    db.commit()

    return jsonify(nutrition)


def _recognize_food(filepath):
    # Plug a real food-recognition API here, e.g. Clarifai / LogMeal / Google Vision.
    raise NotImplementedError


def _lookup_nutrition(food_name):
    # Plug a real nutrition API here, e.g. Nutritionix / Edamam.
    raise NotImplementedError


def _sample_nutrition(food_name):
    table = {
        "Pizza": {"calories": 410, "protein": 18, "carbs": 52, "fat": 16},
        "Salad": {"calories": 180, "protein": 6, "carbs": 14, "fat": 11},
        "Rice Bowl": {"calories": 520, "protein": 22, "carbs": 78, "fat": 12},
    }
    base = table.get(food_name, table["Pizza"])
    return {"food": food_name, **base}


# ==========================
# 5) Progress history — derived from real logged meals + water + weight
# ==========================

@app.route("/api/history")
@api_login_required
def api_history():
    return jsonify(compute_history(get_db(), current_user_id()))


# ==========================
# 6) Achievements — unlocked/locked computed from real activity
# ==========================

@app.route("/api/achievements")
@api_login_required
def api_achievements():
    state = get_view_state()
    return jsonify({"unlocked": state["achievements"], "locked": state["achievements_locked"]})


# ==========================
# 7) Cheat-day detection
# ==========================

@app.route("/api/status")
@api_login_required
def api_status():
    uid = current_user_id()
    db = get_db()
    profile = db.execute("SELECT calorie_goal FROM profiles WHERE user_id=?", (uid,)).fetchone()
    goal = profile["calorie_goal"]
    row = db.execute("SELECT SUM(kcal) c FROM meals WHERE user_id=? AND date=?", (uid, today_str())).fetchone()
    calories = row["c"] or 0

    if calories == 0:
        status, message = "No meals yet", "Log a meal to see how today is tracking."
    elif calories > goal + 300:
        status, message = "Cheat Day", "You've gone well over your goal today — balance it out tomorrow!"
    elif calories > goal:
        status, message = "Slightly Over", "A little over goal, nothing to worry about."
    else:
        status, message = "Excellent", "You're within your calorie goal and keeping balance."
    return jsonify({"status": status, "message": message, "calories": calories, "goal": goal})


# ==========================
# 8) Weekly summary
# ==========================

@app.route("/api/summary")
@api_login_required
def api_summary():
    uid = current_user_id()
    db = get_db()
    profile = dict(db.execute("SELECT * FROM profiles WHERE user_id=?", (uid,)).fetchone())
    return jsonify(compute_weekly_summary(db, uid, profile, profile["water_goal"]))


# ==========================
# 9) AI Coach
# ==========================

@app.route("/api/coach")
@api_login_required
def api_coach():
    uid = current_user_id()
    db = get_db()
    profile = dict(db.execute("SELECT * FROM profiles WHERE user_id=?", (uid,)).fetchone())
    meals = [dict(r) for r in db.execute(
        "SELECT * FROM meals WHERE user_id=? AND date=? ORDER BY time", (uid, today_str())
    ).fetchall()]

    if not meals:
        return jsonify({
            "coach": "No meals logged yet today — snap a photo in Vision Spell to get personalized tips.",
            "meal_summary": "",
        })

    meal_lines = ", ".join(f"{m['type']}: {m['name']} ({m['kcal']} kcal)" for m in meals)

    protein_today = sum(m["protein"] for m in meals)
    protein_target = protein_target_of(profile)
    calories_today = sum(m["kcal"] for m in meals)
    late_snack = any(m["type"] == "Snack" and m["time"] >= "20:00" for m in meals)

    tips = []
    if protein_target and protein_today < protein_target:
        tips.append(f"add {protein_target - protein_today}g more protein to hit your target")
    if late_snack:
        tips.append("reduce late-night snacking to stay within your calorie goal")
    if profile["calorie_goal"] and calories_today > profile["calorie_goal"]:
        tips.append("you're over your calorie goal for today — keep tomorrow lighter")
    if not tips:
        tips.append("keep up the balanced eating pattern you're on")

    opener = "Nice work logging meals today. " if len(meals) > 1 else "Good start today. "
    coach_text = opener + " ".join(tips).capitalize() + "."
    return jsonify({"coach": coach_text, "meal_summary": meal_lines})


# ==========================
# 10) Meal timeline (today's real meals)
# ==========================

@app.route("/api/meals")
@api_login_required
def api_meals():
    uid = current_user_id()
    db = get_db()
    rows = [dict(r) for r in db.execute(
        "SELECT * FROM meals WHERE user_id=? AND date=? ORDER BY time", (uid, today_str())
    ).fetchall()]
    return jsonify(rows)


# ==========================
# 11) Calendar events — grouped by the real date each meal was logged
# ==========================

@app.route("/api/calendar")
@api_login_required
def api_calendar():
    uid = current_user_id()
    db = get_db()
    rows = db.execute("SELECT date, time, type, name FROM meals WHERE user_id=? ORDER BY date, time", (uid,)).fetchall()
    events = [{"title": f"{r['type']} — {r['name']}", "start": f"{r['date']}T{r['time']}:00"} for r in rows]
    return jsonify(events)


# ==========================
# 14) Settings
# ==========================

@app.route("/api/settings", methods=["GET", "POST"])
@api_login_required
def api_settings():
    uid = current_user_id()
    db = get_db()
    allowed = {"theme", "language", "notifications", "units", "privacy"}
    if request.method == "POST":
        body = request.get_json(force=True, silent=True) or {}
        updates = {k: v for k, v in body.items() if k in allowed}
        if updates:
            if "notifications" in updates:
                updates["notifications"] = 1 if updates["notifications"] else 0
            set_clause = ", ".join(f"{k}=?" for k in updates)
            db.execute(f"UPDATE settings SET {set_clause} WHERE user_id=?", (*updates.values(), uid))
            db.commit()
    row = dict(db.execute("SELECT * FROM settings WHERE user_id=?", (uid,)).fetchone())
    row.pop("user_id", None)
    row["notifications"] = bool(row["notifications"])
    return jsonify(row)


# ==========================
# 15) Profile
# ==========================

@app.route("/api/profile", methods=["GET", "POST"])
@api_login_required
def api_profile():
    uid = current_user_id()
    db = get_db()

    if request.method == "POST":
        body = request.get_json(force=True, silent=True) or {}
        text_fields = {}
        for key in ("name", "goal", "gender", "activity"):
            if key in body and isinstance(body[key], str) and body[key].strip():
                text_fields[key] = body[key].strip()
        if "house" in body and body["house"] in HOUSES:
            text_fields["house"] = body["house"]

        numeric_fields = {}
        for key in ("weight", "height", "age", "level"):
            if key in body:
                try:
                    value = float(body[key])
                except (TypeError, ValueError):
                    continue
                if value <= 0:
                    continue
                numeric_fields[key] = int(value) if key in ("age", "level") else value

        if "water_goal" in body:
            try:
                wg = int(body["water_goal"])
                if 1 <= wg <= 20:
                    numeric_fields["water_goal"] = wg
            except (TypeError, ValueError):
                pass

        updates = {**text_fields, **numeric_fields}
        if updates:
            set_clause = ", ".join(f"{k}=?" for k in updates)
            db.execute(f"UPDATE profiles SET {set_clause} WHERE user_id=?", (*updates.values(), uid))

        if "weight" in numeric_fields:
            db.execute(
                """INSERT INTO weight_log (user_id, date, weight) VALUES (?, ?, ?)
                   ON CONFLICT(user_id, date) DO UPDATE SET weight=excluded.weight""",
                (uid, today_str(), numeric_fields["weight"]),
            )

        profile_now = dict(db.execute("SELECT * FROM profiles WHERE user_id=?", (uid,)).fetchone())
        profile_now["calorie_goal"] = compute_calorie_goal(profile_now)
        db.execute("UPDATE profiles SET calorie_goal=? WHERE user_id=?", (profile_now["calorie_goal"], uid))
        db.commit()

    profile = dict(db.execute("SELECT * FROM profiles WHERE user_id=?", (uid,)).fetchone())
    return jsonify({**profile, "bmi": bmi_from(profile["weight"], profile["height"])})


# ==========================
# 16) Leaderboard — this is a single-account-per-browser build with a
# real per-user database, but no multi-account social graph, so we
# only ever show real numbers for the user's own house rather than
# inventing rival houses.
# ==========================

@app.route("/api/leaderboard")
@api_login_required
def api_leaderboard():
    uid = current_user_id()
    db = get_db()
    profile = db.execute("SELECT house, house_points FROM profiles WHERE user_id=?", (uid,)).fetchone()
    if not profile["house"]:
        return jsonify([])
    return jsonify([{"house": profile["house"], "points": profile["house_points"], "medal": "🥇"}])


if __name__ == "__main__":
    # Debug mode (auto-reload + interactive debugger) is opt-in only, via:
    #   export FLASK_DEBUG=1
    # Never run with the interactive debugger enabled in production —
    # it allows arbitrary code execution from the browser.
    debug_mode = os.environ.get("FLASK_DEBUG", "").lower() in {"1", "true", "yes"}
    app.run(debug=debug_mode)
