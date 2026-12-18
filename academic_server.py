import uuid
from io import BytesIO
from flask import Flask, request, jsonify, send_file, send_from_directory, g, redirect
from flask_cors import CORS
from functools import wraps
import html as html_lib
import re
import sqlite3
import secrets
from storage_service import ObjectStorageService, StorageValidationError, build_object_key, validate_upload_candidate

class MockRow:
    def __init__(self, team_id):
        self.team_id = team_id
    def __getitem__(self, key):
        if key == 0 or key == 'team_id': return self.team_id
        raise KeyError(key)
import os
from werkzeug.utils import secure_filename

DB_PATH = os.path.join(os.path.dirname(__file__), 'academic.db')


import smtplib
from email.mime.text import MIMEText
from dotenv import load_dotenv
load_dotenv()
import string
def send_otp_email(recipient_email, otp_code):
    try:
        load_dotenv()
        host = os.getenv("SMTP_SERVER", "smtp.ionos.de")
        port = int(os.getenv("SMTP_PORT", 465))
        user = os.getenv("SMTP_USER")
        passw = os.getenv("SMTP_PASS")
        
        if not user or not passw:
            print("Warning: SMTP credentials not set in .env. Email not sent.")
            return False
            
        msg = MIMEText(f"Hello,\n\nYour secure access code for the Sundeck Academic Hub is: {otp_code}\n\nThis code will expire in 10 minutes.\n\nBest regards,\nSundeck Consulting Team")
        msg['Subject'] = "Sundeck Academic Hub - Access Code"
        msg['From'] = f"Sundeck Consulting <{user}>"
        msg['To'] = recipient_email
        
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=10) as server:
                server.login(user, passw)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=10) as server:
                server.starttls()
                server.login(user, passw)
                server.send_message(msg)
        return True
    except Exception as e:
        app.logger.error("OTP email delivery failed (%s)", type(e).__name__)


import jwt
import os
import time
from datetime import datetime, timedelta, timezone

import queue
import threading
import json
from flask import Response

class RealtimeManager:
    def __init__(self):
        self.clients = []
        self.lock = threading.Lock()

    def add_client(self, q, org_id, project_id, team_id, student_id, client_id):
        app.logger.info("SSE client connected")
        with self.lock:
            self.clients.append({
                'q': q, 
                'org_id': org_id, 
                'project_id': project_id, 
                'team_id': team_id, 
                'student_id': student_id,
                'client_id': client_id
            })

    def remove_client(self, q):
        with self.lock:
            self.clients = [c for c in self.clients if c['q'] != q]

    def broadcast(self, org_id, project_id, event_type, payload, exclude_client_id=None):
        app.logger.info("SSE broadcast event=%s", event_type)
        message = json.dumps({"type": event_type, "payload": payload})
        with self.lock:
            for client in self.clients:
                if client['org_id'] == org_id and client['project_id'] == project_id:
                    if exclude_client_id and client.get('client_id') == exclude_client_id:
                        continue
                    try:
                        client['q'].put_nowait(message)
                    except queue.Full:
                        pass

realtime_manager = RealtimeManager()
STREAM_TICKET_TTL_SECONDS = 30
stream_tickets = {}
stream_ticket_lock = threading.Lock()

_rate_limit_lock = threading.Lock()
_rate_limit_records = {}


def _get_client_ip():
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "127.0.0.1"


def _check_rate_limit(key, max_attempts=5, window_seconds=600):
    now = time.time()
    with _rate_limit_lock:
        timestamps = _rate_limit_records.get(key, [])
        timestamps = [t for t in timestamps if now - t < window_seconds]
        if len(timestamps) >= max_attempts:
            _rate_limit_records[key] = timestamps
            return False
        timestamps.append(now)
        _rate_limit_records[key] = timestamps
        if len(_rate_limit_records) > 2000:
            for k in list(_rate_limit_records.keys()):
                _rate_limit_records[k] = [t for t in _rate_limit_records[k] if now - t < window_seconds]
                if not _rate_limit_records[k]:
                    _rate_limit_records.pop(k, None)
        return True

app = Flask(__name__, static_folder="frontend", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = (2 * 1024 + 50) * 1024 * 1024


def _ensure_core_tables():
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()

        cur.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                type TEXT DEFAULT 'University',
                short_name TEXT,
                country TEXT,
                city TEXT,
                status TEXT DEFAULT 'active',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                logo_url TEXT
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT,
                created_by TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS professors (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                name TEXT,
                email TEXT,
                password_hash TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS students (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                team_id TEXT,
                email TEXT,
                name TEXT,
                password_hash TEXT,
                last_seen_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS student_teams (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                name TEXT NOT NULL,
                passcode TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS student_files (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                team_id TEXT NOT NULL,
                file_name TEXT NOT NULL,
                file_size INTEGER,
                file_type TEXT,
                file_path TEXT,
                uploaded_by TEXT,
                folder_id TEXT,
                uploaded_at TEXT DEFAULT CURRENT_TIMESTAMP,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS student_file_folders (
                id TEXT PRIMARY KEY,
                team_id TEXT NOT NULL,
                organization_id TEXT NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS project_professors (
                project_id TEXT NOT NULL,
                professor_id TEXT NOT NULL,
                PRIMARY KEY (project_id, professor_id)
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS public_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                author_name TEXT NOT NULL,
                role_or_project TEXT,
                rating INTEGER NOT NULL CHECK (rating >= 1 AND rating <= 5),
                comment TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        for table_name, columns in {
            "projects": {"created_by": "TEXT"},
            "professors": {"passcode_hash": "TEXT", "otp_code": "TEXT", "otp_expiry": "TEXT"},
            "students": {
                "team_id": "TEXT", "password_hash": "TEXT", "organization_id": "TEXT",
                "otp_code": "TEXT", "otp_expiry": "TEXT", "last_seen_at": "TEXT"
            },
            "student_teams": {"passcode": "TEXT"},
            "student_files": {"organization_id": "TEXT", "folder_id": "TEXT", "uploaded_at": "TEXT"},
            "project_professors": {"professor_id": "TEXT"},
            "public_reviews": {
                "role_or_project": "TEXT",
                "created_at": "TEXT",
            },
        }.items():
            existing = {row[1] for row in cur.execute(f"PRAGMA table_info({table_name})").fetchall()}
            for col, column_type in columns.items():
                if col not in existing:
                    cur.execute(f"ALTER TABLE {table_name} ADD COLUMN {col} {column_type}")

        file_columns = {row[1] for row in cur.execute("PRAGMA table_info(student_files)").fetchall()}
        if "created_at" in file_columns:
            cur.execute("UPDATE student_files SET uploaded_at = created_at WHERE uploaded_at IS NULL")

        db.commit()


_ensure_core_tables()

APP_ENV = os.environ.get("APP_ENV", "development").strip().lower()
storage_service = ObjectStorageService()
if APP_ENV == "production" and not storage_service.is_enabled:
    raise RuntimeError("Contabo Object Storage must be configured in production via environment variables")
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024
JWT_SECRET = os.environ.get("JWT_SECRET")
if not JWT_SECRET:
    if APP_ENV == "production":
        raise RuntimeError("JWT_SECRET must be configured in production")
    JWT_SECRET = secrets.token_urlsafe(48)
if len(JWT_SECRET.encode("utf-8")) < 32:
    raise RuntimeError("JWT_SECRET must contain at least 32 bytes")

ADMIN_PASSCODE = os.environ.get("ADMIN_PASSCODE", "")

CORS_ALLOWED_ORIGINS = [origin.strip() for origin in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",") if origin.strip()]
if CORS_ALLOWED_ORIGINS:
    CORS(app, resources={r"/api/*": {"origins": CORS_ALLOWED_ORIGINS, "allow_headers": ["Authorization", "Content-Type", "X-Client-ID"]}})

JWT_ALGORITHM = "HS256"
SESSION_MAX_AGE_SECONDS = 8 * 60 * 60
ADMIN_IDLE_SECONDS = 30 * 60
USER_IDLE_SECONDS = 15 * 60
STUDENT_ONLINE_WINDOW_SECONDS = 120
STUDENT_LAST_SEEN_THROTTLE_SECONDS = 20
STUDENT_PRIVACY_NOTICE_VERSION = "academic-hub-notice-2026-09-v1"
STUDENT_MARKETING_PERMISSION_VERSION = "academic-hub-marketing-2026-09-v3-work-only-anonymized"


def _utc_now_iso(now_dt=None):
    return (now_dt or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _is_student_online(last_seen_at, now_utc=None):
    if not last_seen_at:
        return False
    try:
        raw = str(last_seen_at).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    reference = now_utc or datetime.now(timezone.utc)
    delta = (reference - parsed).total_seconds()
    return -5 <= delta <= STUDENT_ONLINE_WINDOW_SECONDS


def _touch_student_last_seen_in_db(db, student_id, org_id, throttle_seconds=STUDENT_LAST_SEEN_THROTTLE_SECONDS):
    if not student_id or not org_id:
        return
    now_dt = datetime.now(timezone.utc)
    now_iso = _utc_now_iso(now_dt)
    if throttle_seconds and throttle_seconds > 0:
        cutoff_iso = _utc_now_iso(now_dt - timedelta(seconds=throttle_seconds))
        db.execute(
            """
            UPDATE students
            SET last_seen_at = ?
            WHERE id = ? AND organization_id = ?
              AND (last_seen_at IS NULL OR last_seen_at <= ?)
            """,
            (now_iso, str(student_id), org_id, cutoff_iso),
        )
    else:
        db.execute(
            "UPDATE students SET last_seen_at = ? WHERE id = ? AND organization_id = ?",
            (now_iso, str(student_id), org_id),
        )

def _ensure_student_consent_table(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_consent_events (
            id TEXT PRIMARY KEY,
            student_id TEXT NOT NULL,
            consent_type TEXT NOT NULL,
            granted INTEGER NOT NULL CHECK (granted IN (0, 1)),
            wording_version TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )
    """)

def _latest_student_consent(db, student_id, consent_type):
    _ensure_student_consent_table(db)
    return db.execute("""
        SELECT granted, wording_version, recorded_at
        FROM student_consent_events
        WHERE student_id = ? AND consent_type = ?
        ORDER BY recorded_at DESC, rowid DESC
        LIMIT 1
    """, (student_id, consent_type)).fetchone()

def _issue_session(payload, idle_seconds):
    now = int(time.time())
    session_id = str(uuid.uuid4())
    expires_at = now + SESSION_MAX_AGE_SECONDS
    payload.update({"sid": session_id, "iat": now, "exp": expires_at})
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS academic_sessions (
                id TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                organization_id TEXT,
                idle_timeout_seconds INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                last_activity_at INTEGER NOT NULL
            )
        """)
        db.execute("""
            INSERT INTO academic_sessions
                (id, role, organization_id, idle_timeout_seconds, expires_at, last_activity_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (session_id, payload.get("role"), payload.get("organization_id"), idle_seconds, expires_at, now))
        db.execute("DELETE FROM academic_sessions WHERE expires_at <= ?", (now,))
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

def _touch_session(payload):
    session_id = payload.get("sid")
    if not session_id:
        return False
    now = int(time.time())
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS academic_sessions (
                id TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                organization_id TEXT,
                idle_timeout_seconds INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                last_activity_at INTEGER NOT NULL
            )
        """)
        session = db.execute("""
            SELECT role, organization_id, idle_timeout_seconds, expires_at, last_activity_at
            FROM academic_sessions WHERE id = ?
        """, (session_id,)).fetchone()
        if not session:
            return False
        role, org_id, idle_seconds, expires_at, last_activity_at = session
        if (role != payload.get("role") or org_id != payload.get("organization_id")
                or now >= expires_at or now - last_activity_at >= idle_seconds):
            db.execute("DELETE FROM academic_sessions WHERE id = ?", (session_id,))
            return False
        db.execute("UPDATE academic_sessions SET last_activity_at = ? WHERE id = ?", (now, session_id))
        if role == "student" and payload.get("sub"):
            _touch_student_last_seen_in_db(db, payload.get("sub"), org_id)
        return True

def _issue_admin_session(payload):
    return _issue_session(payload, ADMIN_IDLE_SECONDS)

# Ensure upload directory exists for any local fallback during development; production persists to Contabo Object Storage.
STUDENT_UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), "storage", "students")
os.makedirs(STUDENT_UPLOAD_FOLDER, exist_ok=True)
PROJECT_RESOURCE_FOLDER = os.path.join(os.path.dirname(__file__), "storage", "project_resources")
os.makedirs(PROJECT_RESOURCE_FOLDER, exist_ok=True)


def _storage_reference_for(key):
    if not key:
        return key
    if isinstance(key, str) and key.startswith("s3://"):
        return key
    return storage_service.reference_for(key) if storage_service.is_enabled else key


def _delete_storage_reference(file_reference):
    if not file_reference:
        return
    try:
        if isinstance(file_reference, str) and file_reference.startswith("s3://"):
            storage_service.delete_key(file_reference)
            return
        if os.path.isfile(file_reference):
            os.remove(file_reference)
    except Exception:
        app.logger.exception("Unable to remove persisted file %s", file_reference)


def _download_reference(file_reference, file_name):
    if not file_reference:
        return jsonify({"error": "File not found"}), 404
    if isinstance(file_reference, str) and file_reference.startswith("s3://"):
        signed_url = storage_service.generate_signed_download_url(file_reference, file_name)
        if not signed_url:
            return jsonify({"error": "File download is unavailable"}), 404
        return redirect(signed_url, code=302)
    if not os.path.isfile(file_reference):
        return jsonify({"error": "File not found"}), 404
    return send_file(file_reference, as_attachment=True, download_name=file_name)


def _ensure_project_resources_table(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS project_resources (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            file_name TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            file_type TEXT NOT NULL,
            file_path TEXT NOT NULL,
            uploaded_by TEXT,
            folder_id TEXT,
            created_at TEXT NOT NULL
        )
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(project_resources)").fetchall()}
    if "folder_id" not in columns:
        db.execute("ALTER TABLE project_resources ADD COLUMN folder_id TEXT")
    db.execute("""
        CREATE TABLE IF NOT EXISTS project_resource_folders (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            name TEXT NOT NULL,
            created_by_student_id TEXT,
            created_at TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS project_resource_comments (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            author_student_id TEXT,
            author_role TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)


def _ensure_project_management_tables(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS project_tasks (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            team_id TEXT NOT NULL,
            activity_id TEXT,
            name TEXT NOT NULL,
            description TEXT,
            owner_student_id TEXT,
            start_date TEXT,
            end_date TEXT,
            status TEXT DEFAULT 'Not Started',
            priority TEXT DEFAULT 'Medium',
            created_at TEXT NOT NULL
        )
    ''')
    columns = {row[1] for row in db.execute("PRAGMA table_info(project_tasks)").fetchall()}
    if "activity_id" not in columns:
        db.execute("ALTER TABLE project_tasks ADD COLUMN activity_id TEXT")
        
    db.execute('''
        CREATE TABLE IF NOT EXISTS work_packages (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            team_id TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            created_at TEXT NOT NULL
        )
    ''')
    
    db.execute('''
        CREATE TABLE IF NOT EXISTS activities (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            work_package_id TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            created_at TEXT NOT NULL
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS project_deliverables (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            team_id TEXT NOT NULL,
            task_id TEXT,
            name TEXT NOT NULL,
            status TEXT DEFAULT 'Pending',
            deadline TEXT,
            owner_student_id TEXT,
            file_id TEXT,
            version INTEGER DEFAULT 1,
            submitted_at TEXT,
            review_status TEXT,
            feedback TEXT,
            created_at TEXT NOT NULL
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS project_dependencies (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            from_task_id TEXT NOT NULL,
            to_task_id TEXT NOT NULL,
            dependency_type TEXT DEFAULT 'Finish-to-Start',
            reason TEXT DEFAULT '',
            expected_date TEXT,
            created_at TEXT NOT NULL,
            status TEXT,
            request_from_team_id TEXT,
            request_from_wp_id TEXT,
            request_from_act_id TEXT,
            request_what_needed TEXT
        )
    ''')

    required_columns = {
        "project_tasks": {
            "activity_id": "TEXT", "description": "TEXT", "owner_student_id": "TEXT",
            "start_date": "TEXT", "end_date": "TEXT", "status": "TEXT",
            "priority": "TEXT", "created_at": "TEXT"
        },
        "work_packages": {
            "team_id": "TEXT", "name": "TEXT", "description": "TEXT", "created_at": "TEXT"
        },
        "activities": {
            "work_package_id": "TEXT", "name": "TEXT", "description": "TEXT", "created_at": "TEXT"
        },
        "project_deliverables": {
            "team_id": "TEXT", "task_id": "TEXT", "name": "TEXT", "status": "TEXT",
            "deadline": "TEXT", "owner_student_id": "TEXT", "file_id": "TEXT",
            "version": "INTEGER", "submitted_at": "TEXT", "review_status": "TEXT",
            "feedback": "TEXT", "created_at": "TEXT"
        },
        "project_dependencies": {
            "from_task_id": "TEXT", "to_task_id": "TEXT", "dependency_type": "TEXT",
            "reason": "TEXT", "expected_date": "TEXT", "created_at": "TEXT",
            "status": "TEXT", "request_from_team_id": "TEXT", "request_from_wp_id": "TEXT",
            "request_from_act_id": "TEXT", "request_what_needed": "TEXT"
        }
    }
    for table_name, columns in required_columns.items():
        existing = {row[1] for row in db.execute(f"PRAGMA table_info({table_name})").fetchall()}
        for column_name, column_type in columns.items():
            if column_name not in existing:
                db.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")


def _ensure_runtime_tables():
    with sqlite3.connect(DB_PATH) as db:
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)
        db.commit()


_ensure_runtime_tables()



def _get_accessible_team_id(db, requested_team_id=None):
    if g.role == "student":
        row = db.execute("""
            SELECT t.id
            FROM students s
            JOIN student_teams t ON t.id = s.team_id AND t.organization_id = s.organization_id
            WHERE s.id = ? AND s.organization_id = ?
        """, (g.student_id, g.org_id)).fetchone()
        if not row or (requested_team_id and str(requested_team_id) != str(row[0])):
            return None
        return row[0]

    if not requested_team_id:
        return None

    if g.role == "teacher":
        row = db.execute("""
            SELECT t.id
            FROM student_teams t
            JOIN projects p ON p.id = t.project_id AND p.organization_id = t.organization_id
            JOIN project_professors pp ON pp.project_id = p.id
            WHERE t.id = ? AND t.organization_id = ? AND pp.professor_id = ?
        """, (requested_team_id, g.org_id, g.student_id)).fetchone()
    elif g.role == "admin":
        row = db.execute("""
            SELECT id FROM student_teams
            WHERE id = ? AND organization_id = ?
        """, (requested_team_id, g.org_id)).fetchone()
    else:
        return None
    return row[0] if row else None


def _get_student_project_id(db, student_id, org_id):
    if g.role in ["teacher", "admin"]:
        data = request.get_json(silent=True)
        requested_project_id = request.args.get("project_id") or (data.get("project_id") if isinstance(data, dict) else None) or request.form.get("project_id")
        if not requested_project_id and request.view_args:
            requested_project_id = request.view_args.get("project_id")
        if requested_project_id:
            allowed, _ = _resolve_project_access(db, requested_project_id)
            if allowed:
                return requested_project_id
        requested_team_id = request.args.get("team_id") or (data.get("team_id") if isinstance(data, dict) else None) or request.form.get("team_id")
        if requested_team_id:
            team_id = _get_accessible_team_id(db, requested_team_id)
            if not team_id:
                return None
            row = db.execute("""
                SELECT t.project_id
                FROM student_teams t
                JOIN projects p ON p.id = t.project_id AND p.organization_id = t.organization_id
                WHERE t.id = ? AND t.organization_id = ?
            """, (team_id, org_id)).fetchone()
            return row[0] if row else None
        return None

    row = db.execute("""
        SELECT t.project_id
        FROM students s
        JOIN student_teams t ON t.id = s.team_id AND t.organization_id = s.organization_id
        JOIN projects p ON p.id = t.project_id AND p.organization_id = t.organization_id
        WHERE s.id = ? AND s.organization_id = ?
    """, (student_id, org_id)).fetchone()
    return row[0] if row else None



def _resolve_project_access(db, project_id, requested_team_id=None):
    team_id = None
    if g.role == "student":
        team_id = _get_accessible_team_id(db, requested_team_id)
        if not team_id:
            return False, None
        row = db.execute("""
            SELECT 1 FROM student_teams
            WHERE id = ? AND project_id = ? AND organization_id = ?
        """, (team_id, project_id, g.org_id)).fetchone()
        return bool(row), team_id

    if g.role == "teacher":
        row = db.execute("""
            SELECT 1 FROM projects p
            JOIN project_professors pp ON pp.project_id = p.id
            WHERE p.id = ? AND p.organization_id = ? AND pp.professor_id = ?
        """, (project_id, g.org_id, g.student_id)).fetchone()
    elif g.role == "admin":
        row = db.execute("SELECT 1 FROM projects WHERE id = ? AND organization_id = ?", (project_id, g.org_id)).fetchone()
    else:
        return False, None

    if not row:
        return False, None
    if requested_team_id:
        team_id = _get_accessible_team_id(db, requested_team_id)
        if not team_id:
            return False, None
        row = db.execute("""
            SELECT 1 FROM student_teams
            WHERE id = ? AND project_id = ? AND organization_id = ?
        """, (team_id, project_id, g.org_id)).fetchone()
        if not row:
            return False, None
    return True, team_id

# Portals


@app.route("/favicon.ico", methods=["GET"])
def serve_favicon():
    favicon_path = os.path.join(os.path.dirname(__file__), "assets", "favicon.ico")
    if not os.path.exists(favicon_path):
        favicon_path = os.path.join(os.path.dirname(__file__), "favicon.ico")
    return send_file(favicon_path, mimetype="image/x-icon", max_age=86400)

@app.route("/robots.txt", methods=["GET"])
def serve_robots():
    return send_file(os.path.join(os.path.dirname(__file__), "robots.txt"), mimetype="text/plain", max_age=86400)

@app.route("/sitemap.xml", methods=["GET"])
def serve_sitemap():
    return send_file(os.path.join(os.path.dirname(__file__), "sitemap.xml"), mimetype="application/xml", max_age=86400)

@app.route("/assets/<path:filename>")
def serve_assets(filename):
    asset_directory = os.path.join(os.path.dirname(__file__), "assets")
    return send_from_directory(asset_directory, filename, max_age=86400)

@app.route("/i18n.js", methods=["GET"])
def serve_i18n_js():
    return send_file(os.path.join(os.path.dirname(__file__), "i18n.js"), max_age=86400)

@app.route("/legal", methods=["GET"])
def serve_legal():
    return send_file(os.path.join(os.path.dirname(__file__), "legal.html"))

@app.route("/projektplan-generator", methods=["GET"])
def serve_projektplan_generator():
    return send_file(os.path.join(os.path.dirname(__file__), "projektplan-generator.html"))

@app.route("/trello-alternative-schule-dsgvo", methods=["GET"])
def serve_trello_alternative():
    return send_file(os.path.join(os.path.dirname(__file__), "trello-alternative-schule-dsgvo.html"))

@app.route("/projektarbeit-hochschule-schule", methods=["GET"])
def serve_projektarbeit_guide():
    return send_file(os.path.join(os.path.dirname(__file__), "projektarbeit-hochschule-schule.html"))

@app.route("/impressum", methods=["GET"])
def redirect_impressum():
    return redirect("/legal#impressum", code=301)

@app.route("/datenschutz", methods=["GET"])
def redirect_datenschutz():
    return redirect("/legal#privacy", code=301)

@app.route("/privacy", methods=["GET"])
def redirect_privacy():
    return redirect("/legal#privacy", code=301)

@app.route("/terms", methods=["GET"])
def redirect_terms():
    return redirect("/legal#terms", code=301)

@app.route("/gdpr", methods=["GET"])
def redirect_gdpr():
    return redirect("/legal#gdpr", code=301)

_JSON_LD_SCRIPT_RE = re.compile(
    r'(<script\s+type="application/ld\+json"\s*>)(.*?)(</script>)',
    re.IGNORECASE | re.DOTALL,
)
_DE_MONTH_ABBR = [
    "", "Jan.", "Feb.", "Mär.", "Apr.", "Mai", "Jun.",
    "Jul.", "Aug.", "Sep.", "Okt.", "Nov.", "Dez.",
]


def _format_ssr_review_date(iso_str):
    if not iso_str:
        return ""
    try:
        raw = str(iso_str).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        return f"{dt.day:02d}. {_DE_MONTH_ABBR[dt.month]} {dt.year}"
    except (TypeError, ValueError, IndexError):
        return str(iso_str)[:10]


def _load_public_reviews_data(limit=50):
    try:
        with sqlite3.connect(DB_PATH, timeout=5.0) as db:
            db.row_factory = sqlite3.Row
            cur = db.cursor()
            rows = cur.execute("""
                SELECT id, author_name, role_or_project, rating, comment, created_at
                FROM public_reviews
                ORDER BY created_at DESC, id DESC
                LIMIT ?
            """, (int(limit),)).fetchall()
            average_rating, total_count = _fetch_public_review_stats(cur)
        return [_public_review_dict(row) for row in rows], average_rating, total_count
    except sqlite3.OperationalError:
        return [], 0.0, 0


def _render_ssr_review_cards(reviews):
    if not reviews:
        return ""
    cards = []
    for r in reviews:
        rating = max(1, min(5, int(r["rating"])))
        stars_svg = []
        for star in range(1, 6):
            color_cls = "text-amber-400" if star <= rating else "text-slate-200"
            stars_svg.append(
                f'<svg class="w-4 h-4 shrink-0 {color_cls}" fill="currentColor" viewBox="0 0 20 20" aria-hidden="true">'
                '<path d="M9.049 2.927c.3-.921 1.603-.921 1.902 0l1.07 3.292a1 1 0 00.95.69h3.462c.969 0 1.371 1.24.588 1.81l-2.8 2.034a1 1 0 00-.364 1.118l1.07 3.292c.3.921-.755 1.688-1.54 1.118l-2.8-2.034a1 1 0 00-1.175 0l-2.8 2.034c-.784.57-1.838-.197-1.539-1.118l1.07-3.292a1 1 0 00-.364-1.118L2.98 8.72c-.783-.57-.38-1.81.588-1.81h3.461a1 1 0 00.951-.69l1.07-3.292z" />'
                "</svg>"
            )
        safe_author = html_lib.escape(r["author_name"])
        safe_role = html_lib.escape(r["role_or_project"] or "")
        safe_comment = html_lib.escape(r["comment"])
        safe_iso = html_lib.escape(r["created_at"] or "")
        safe_date = html_lib.escape(_format_ssr_review_date(r["created_at"]))
        role_html = f'<div class="text-xs text-slate-500 mt-0.5 truncate">{safe_role}</div>' if safe_role else ""
        cards.append(
            '<article class="bg-white border border-slate-200/80 rounded-2xl p-7 shadow-sm flex flex-col justify-between">'
            "<div>"
            f'<div class="flex items-center gap-1" aria-label="{rating} von 5 Sternen" data-i18n-ignore>{"".join(stars_svg)}</div>'
            f'<p class="mt-4 text-sm text-slate-700 leading-relaxed whitespace-pre-line break-words" data-i18n-ignore>„{safe_comment}“</p>'
            "</div>"
            '<div class="mt-6 pt-4 border-t border-slate-100 flex items-end justify-between gap-3" data-i18n-ignore>'
            '<div class="min-w-0">'
            f'<div class="font-bold text-slate-900 text-sm truncate">{safe_author}</div>'
            f"{role_html}"
            "</div>"
            f'<time class="text-[11px] text-slate-400 shrink-0 tabular-nums" datetime="{safe_iso}">{safe_date}</time>'
            "</div>"
            "</article>"
        )
    return (
        '<div x-show="!clientHydrated" class="mt-10 grid grid-cols-1 md:grid-cols-3 gap-7">'
        + "".join(cards)
        + "</div>"
    )


def _inject_reviews_into_json_ld(html_text, reviews, average_rating, total_count):
    if total_count < 1:
        return html_text

    def _replace(match):
        prefix, body, suffix = match.group(1), match.group(2), match.group(3)
        try:
            ld_data = json.loads(body)
        except Exception:
            return match.group(0)
        graph = ld_data.get("@graph")
        if not isinstance(graph, list):
            return match.group(0)
        updated = False
        for node in graph:
            if isinstance(node, dict) and node.get("@type") == "WebApplication":
                node["aggregateRating"] = {
                    "@type": "AggregateRating",
                    "ratingValue": round(float(average_rating), 1),
                    "bestRating": 5,
                    "worstRating": 1,
                    "ratingCount": int(total_count),
                    "reviewCount": int(total_count),
                }
                node["review"] = [
                    {
                        "@type": "Review",
                        "author": {
                            "@type": "Person",
                            "name": r["author_name"],
                        },
                        "datePublished": (r["created_at"] or "")[:10],
                        "reviewBody": r["comment"],
                        "reviewRating": {
                            "@type": "Rating",
                            "ratingValue": int(r["rating"]),
                            "bestRating": 5,
                            "worstRating": 1,
                        },
                    }
                    for r in reviews[:10]
                ]
                updated = True
                break
        if not updated:
            return match.group(0)
        serialized = json.dumps(ld_data, ensure_ascii=False, indent=2).replace("</", "<\\/")
        return f"{prefix}\n{serialized}\n{suffix}"

    return _JSON_LD_SCRIPT_RE.sub(_replace, html_text, count=1)


@app.route("/", methods=["GET"])
def serve_academic_index():
    index_path = os.path.join(os.path.dirname(__file__), "academic-index.html")
    with open(index_path, "r", encoding="utf-8") as fh:
        html_text = fh.read()

    reviews, average_rating, total_count = _load_public_reviews_data(limit=50)
    ssr_cards_html = _render_ssr_review_cards(reviews)
    initial_json = json.dumps(
        {
            "reviews": reviews,
            "average_rating": average_rating,
            "total_count": total_count,
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")

    html_text = html_text.replace("<!-- SSR_REVIEWS_CARDS -->", ssr_cards_html)
    html_text = html_text.replace("<!-- SSR_REVIEWS_JSON -->", initial_json)
    html_text = _inject_reviews_into_json_ld(html_text, reviews, average_rating, total_count)
    return Response(html_text, mimetype="text/html; charset=utf-8")


@app.route("/admin", methods=["GET"])
def serve_academic_admin():
    return send_file(os.path.join(os.path.dirname(__file__), "academic-admin.html"))

@app.route("/sundeck-admin", methods=["GET"])
def serve_sundeck_admin():
    return redirect("/admin", code=301)

@app.route("/student-portal", methods=["GET"])
def serve_student_portal():
    return send_file(os.path.join(os.path.dirname(__file__), "student-portal.html"))

@app.route("/teacher-portal", methods=["GET"])
def serve_teacher_portal():
    return send_file(os.path.join(os.path.dirname(__file__), "teacher-portal.html"))


_HTML_TAG_RE = re.compile(r"<[^>]*>")


def _sanitize_review_text(value, preserve_newlines=False):
    if value is None:
        return ""
    text = str(value)
    text = _HTML_TAG_RE.sub("", text)
    text = text.replace("<", "").replace(">", "")
    if preserve_newlines:
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        cleaned = "\n".join(lines).strip()
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned
    return re.sub(r"\s+", " ", text).strip()


def _public_review_dict(row):
    return {
        "id": row["id"],
        "author_name": row["author_name"],
        "role_or_project": row["role_or_project"] or "",
        "rating": int(row["rating"]),
        "comment": row["comment"],
        "created_at": row["created_at"],
    }


def _fetch_public_review_stats(cur):
    stats = cur.execute("SELECT COUNT(*) AS total_count, AVG(rating) AS avg_rating FROM public_reviews").fetchone()
    total_count = int(stats["total_count"] or 0) if stats else 0
    avg_rating = round(float(stats["avg_rating"]), 1) if (stats and stats["avg_rating"] is not None) else 0.0
    return avg_rating, total_count


@app.route("/api/public/reviews", methods=["GET", "POST"])
def public_reviews_endpoint():
    if request.method == "GET":
        with sqlite3.connect(DB_PATH, timeout=5.0) as db:
            db.row_factory = sqlite3.Row
            cur = db.cursor()
            rows = cur.execute("""
                SELECT id, author_name, role_or_project, rating, comment, created_at
                FROM public_reviews
                ORDER BY created_at DESC, id DESC
                LIMIT 50
            """).fetchall()
            average_rating, total_count = _fetch_public_review_stats(cur)
        return jsonify({
            "reviews": [_public_review_dict(row) for row in rows],
            "average_rating": average_rating,
            "total_count": total_count,
        })

    data = request.get_json(silent=True) or {}

    # Honeypot anti-spam check
    if str(data.get("website") or "").strip():
        return jsonify({"error": "Invalid submission"}), 400

    # Lightweight per-IP rate limit: max 3 submissions per IP per hour
    client_ip = _get_client_ip()
    if not _check_rate_limit(f"public_review:{client_ip}", max_attempts=3, window_seconds=3600):
        return jsonify({"error": "Zu viele Bewertungen in kurzer Zeit. Bitte versuche es später erneut."}), 429

    author_name = _sanitize_review_text(data.get("author_name"), preserve_newlines=False)
    if len(author_name) < 2 or len(author_name) > 80:
        return jsonify({"error": "Bitte gib deinen Namen ein (2–80 Zeichen)."}), 400

    role_or_project = _sanitize_review_text(data.get("role_or_project"), preserve_newlines=False)
    if len(role_or_project) > 100:
        return jsonify({"error": "Projekt / Hochschule darf maximal 100 Zeichen lang sein."}), 400

    raw_rating = data.get("rating")
    if isinstance(raw_rating, bool):
        return jsonify({"error": "Bitte wähle eine Bewertung zwischen 1 und 5 Sternen."}), 400
    try:
        rating = int(raw_rating)
    except (TypeError, ValueError):
        return jsonify({"error": "Bitte wähle eine Bewertung zwischen 1 und 5 Sternen."}), 400
    if rating < 1 or rating > 5:
        return jsonify({"error": "Bitte wähle eine Bewertung zwischen 1 und 5 Sternen."}), 400

    comment = _sanitize_review_text(data.get("comment"), preserve_newlines=True)
    if len(comment) < 10 or len(comment) > 600:
        return jsonify({"error": "Deine Bewertung muss zwischen 10 und 600 Zeichen lang sein."}), 400

    created_at = _utc_now_iso()

    with sqlite3.connect(DB_PATH, timeout=5.0) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("""
            INSERT INTO public_reviews
                (author_name, role_or_project, rating, comment, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (
            author_name,
            role_or_project or None,
            rating,
            comment,
            created_at,
        ))
        review_id = cur.lastrowid
        db.commit()
        row = cur.execute("""
            SELECT id, author_name, role_or_project, rating, comment, created_at
            FROM public_reviews
            WHERE id = ?
        """, (review_id,)).fetchone()
        average_rating, total_count = _fetch_public_review_stats(cur)

    return jsonify({
        "success": True,
        "review": _public_review_dict(row),
        "average_rating": average_rating,
        "total_count": total_count,
    }), 201

# Teacher Login
@app.route("/api/teacher/auth/request-otp", methods=["POST"])
def request_teacher_otp():
    data = request.get_json(silent=True) or {}
    email = data.get("email", "").strip().lower()
    
    if not email:
        return jsonify({"error": "Email is required"}), 400
        
    client_ip = _get_client_ip()
    if not _check_rate_limit(f"otp_req_teacher:{client_ip}:{email}", max_attempts=5, window_seconds=600):
        return jsonify({"error": "Too many access code requests. Please wait 10 minutes before requesting again."}), 429
        
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("SELECT * FROM professors WHERE email = ?", (email,))
        prof = cur.fetchone()
        
        if not prof:
            return jsonify({"success": True, "message": "If the account exists, an access code will be sent."})
            
        otp = str(secrets.randbelow(900000) + 100000)
        expiry = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        
        cur.execute("UPDATE professors SET otp_code = ?, otp_expiry = ? WHERE email = ?", (otp, expiry, email))
        db.commit()
        
    email_sent = send_otp_email(email, otp)
    
    if not email_sent:
        app.logger.warning("Unable to deliver teacher access code")
    return jsonify({"success": True, "message": "If the account exists, an access code will be sent."})

@app.route("/api/teacher/auth/verify-otp", methods=["POST"])
def verify_teacher_otp():
    data = request.get_json(silent=True) or {}
    email = data.get("email", "").strip().lower()
    otp = data.get("otp", "").strip()
    
    if not email or not otp:
        return jsonify({"error": "Email and OTP required"}), 400
        
    client_ip = _get_client_ip()
    if not _check_rate_limit(f"otp_verify_teacher:{client_ip}:{email}", max_attempts=10, window_seconds=600):
        return jsonify({"error": "Too many failed attempts. Please request a new code and try again."}), 429
        
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("BEGIN IMMEDIATE")
        cur.execute("SELECT * FROM professors WHERE email = ? AND otp_code = ?", (email, otp))
        prof = cur.fetchone()
        
        if not prof:
            db.rollback()
            return jsonify({"error": "Invalid OTP or email"}), 401

        try:
            otp_expiry = datetime.fromisoformat(prof["otp_expiry"])
            if otp_expiry.tzinfo is None:
                otp_expiry = otp_expiry.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            otp_expiry = datetime.min.replace(tzinfo=timezone.utc)

        if otp_expiry <= datetime.now(timezone.utc):
            cur.execute("UPDATE professors SET otp_code = NULL, otp_expiry = NULL WHERE id = ?", (prof["id"],))
            db.commit()
            return jsonify({"error": "Login code expired. Request a new code."}), 401
            
        cur.execute("UPDATE professors SET otp_code = NULL, otp_expiry = NULL WHERE email = ?", (email,))
        db.commit()
        
    payload = {
        "sub": str(prof['id']),
        "email": email,
        "role": "teacher",
        "organization_id": prof['organization_id']
    }
    
    token = _issue_session(payload, USER_IDLE_SECONDS)
    
    return jsonify({
        "success": True,
        "role": "teacher",
        "token": token
    })

def require_teacher_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if request.method == "OPTIONS":
            return jsonify({}), 200
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            return jsonify({"error": "Missing or invalid token"}), 401
        token = auth_header.split(" ")[1]
        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            if payload.get("role") != "teacher":
                return jsonify({"error": "Unauthorized"}), 401
            if not _touch_session(payload):
                return jsonify({"error": "Session expired"}), 401
            g.org_id = payload.get("organization_id")
            g.role = payload.get("role")
        except jwt.ExpiredSignatureError:
            return jsonify({"error": "Token expired"}), 401
        except jwt.InvalidTokenError:
            return jsonify({"error": "Invalid token"}), 401
        return f(*args, **kwargs)
    return decorated


# Admin Login
@app.route("/api/admin/auth/login", methods=["POST"])
def admin_login():
    client_ip = _get_client_ip()
    if not _check_rate_limit(f"admin_login:{client_ip}", max_attempts=5, window_seconds=600):
        return jsonify({"error": "Too many failed attempts. Please wait 10 minutes."}), 429

    data = request.get_json(silent=True) or {}
    passcode = data.get("passcode")
    
    if not ADMIN_PASSCODE or not isinstance(passcode, str) or not secrets.compare_digest(passcode, ADMIN_PASSCODE):
        return jsonify({"error": "Invalid admin passcode"}), 401
        
    payload = {
        "sub": "sundeck_admin",
        "role": "sundeck_admin",
        "organization_id": "*",
    }
    
    token = _issue_admin_session(payload)
    
    return jsonify({
        "role": "sundeck_admin",
        "token": token
    })



def require_admin_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if request.method == "OPTIONS":
            return jsonify({}), 200
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            return jsonify({"error": "Missing or invalid token"}), 401
        token = auth_header.split(" ")[1]
        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            role = payload.get("role")
            if role not in ["admin", "teacher", "student", "sundeck_admin"]:
                return jsonify({"error": "Unauthorized"}), 401
            if not _touch_session(payload):
                return jsonify({"error": "Session expired"}), 401
            g.org_id = payload.get("organization_id")
            g.role = role
            g.user_id = payload.get("sub")
            if role == "student" and not (
                (request.endpoint == "download_team_file" and request.method == "GET")
            ):
                return jsonify({"error": "Unauthorized"}), 403
            if role == "teacher" and not (
                (request.endpoint == "manage_teams" and request.method == "GET")
                or (request.endpoint == "download_team_file" and request.method == "GET")
                or (request.endpoint == "download_project_resource_admin" and request.method == "GET")
                or (request.endpoint == "admin_download_project_deliverable" and request.method == "GET")
            ):
                return jsonify({"error": "Unauthorized"}), 403
            if role == "sundeck_admin" and request.endpoint not in {
                "get_organizations", "create_organization", "delete_organization", "assume_organization"
            }:
                return jsonify({"error": "Unauthorized"}), 403
        except Exception:
            return jsonify({"error": "Invalid token"}), 401
        return f(*args, **kwargs)
    return decorated

# Admin Endpoints for Academic Management (moved from CRM backend)

@app.route("/api/admin/teachers", methods=["GET", "POST"])
@require_admin_auth
def manage_teachers():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        email = (data.get("email") or "").strip().lower()
        if not name or not email: return jsonify({"error": "Name and email required"}), 400
        try:
            prof_id = str(uuid.uuid4())
            passcode = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))
            with sqlite3.connect(DB_PATH) as db:
                cur = db.cursor()
                cur.execute("INSERT INTO professors (id, organization_id, name, email, passcode_hash) VALUES (?, ?, ?, ?, ?)", (prof_id, g.org_id, name, email, passcode))
                db.commit()
                return jsonify({"success": True, "id": prof_id, "passcode": passcode})
        except sqlite3.IntegrityError:
            return jsonify({"error": "Email already exists"}), 400
            
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("SELECT id, name, email FROM professors WHERE organization_id = ?", (g.org_id,))
        teachers = [dict(row) for row in cur.fetchall()]
        for t in teachers:
            cur.execute("""
                SELECT p.id, p.name 
                FROM projects p 
                JOIN project_professors pp ON p.id = pp.project_id 
                WHERE pp.professor_id = ? AND p.organization_id = ?
            """, (t['id'], g.org_id))
            t['projects'] = [dict(r) for r in cur.fetchall()]
            
            notice = _latest_student_consent(db, t['id'], "privacy_notice_ack")
            marketing = _latest_student_consent(db, t['id'], "marketing_use")
            
            t['privacy_status'] = "Accepted" if (notice and notice[0]) else "Pending"
            t['privacy_date'] = notice[2] if notice else None
            t['privacy_version'] = notice[1] if notice else None
            
            t['marketing_status'] = "Granted" if (marketing and marketing[0]) else "Declined" if marketing else "Pending"
            t['marketing_date'] = marketing[2] if marketing else None
            t['marketing_version'] = marketing[1] if marketing else None
        return jsonify(teachers)


@app.route("/api/admin/teachers/<teacher_id>/projects", methods=["PUT"])
@require_admin_auth
def update_teacher_projects(teacher_id):
    data = request.get_json(silent=True) or {}
    project_ids = data.get("project_ids", [])
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT id FROM professors WHERE id = ? AND organization_id = ?", (teacher_id, g.org_id))
        if not cur.fetchone():
            return jsonify({"error": "Teacher not found"}), 404
            
        # Verify all projects belong to org
        valid_projects = []
        for pid in project_ids:
            if db.execute("SELECT id FROM projects WHERE id = ? AND organization_id = ?", (pid, g.org_id)).fetchone():
                valid_projects.append(pid)
                
        # Delete existing
        cur.execute("DELETE FROM project_professors WHERE professor_id = ? AND project_id IN (SELECT id FROM projects WHERE organization_id = ?)", (teacher_id, g.org_id))
        
        # Insert new
        for pid in valid_projects:
            cur.execute("INSERT INTO project_professors (project_id, professor_id) VALUES (?, ?)", (pid, teacher_id))
            
        db.commit()
        return jsonify({"success": True})

@app.route("/api/admin/teachers/<teacher_id>", methods=["PUT", "DELETE"])
@require_admin_auth
def update_or_delete_teacher(teacher_id):
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT id FROM professors WHERE id = ? AND organization_id = ?", (teacher_id, g.org_id))
        if not cur.fetchone():
            return jsonify({"error": "Teacher not found"}), 404

        if request.method == "PUT":
            data = request.get_json(silent=True) or {}
            name = (data.get("name") or "").strip()
            email = (data.get("email") or "").strip().lower()
            if not name or not email:
                return jsonify({"error": "Name and email required"}), 400
            try:
                cur.execute(
                    "UPDATE professors SET name = ?, email = ? WHERE id = ? AND organization_id = ?",
                    (name, email, teacher_id, g.org_id),
                )
                db.commit()
                return jsonify({"success": True})
            except sqlite3.IntegrityError:
                return jsonify({"error": "Email already exists"}), 400

        cur.execute("DELETE FROM project_professors WHERE professor_id = ?", (teacher_id,))
        cur.execute("UPDATE projects SET created_by = NULL WHERE created_by = ? AND organization_id = ?", (teacher_id, g.org_id))
        cur.execute("DELETE FROM professors WHERE id = ? AND organization_id = ?", (teacher_id, g.org_id))
        db.commit()
        return jsonify({"success": True})


@app.route("/api/admin/projects", methods=["GET", "POST"])
@require_admin_auth
def manage_projects():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        description = (data.get("description") or "").strip()
        if not name: return jsonify({"error": "Project name required"}), 400
        try:
            project_id = str(uuid.uuid4())
            with sqlite3.connect(DB_PATH) as db:
                cur = db.cursor()
                _ensure_project_resources_table(db)
                cur.execute("INSERT INTO projects (id, organization_id, name, description) VALUES (?, ?, ?, ?)", (project_id, g.org_id, name, description))
                
                # Auto-create default folders for resources
                now_str = datetime.now(timezone.utc).isoformat()
                for folder_name in ["Briefs", "Templates", "Reference Files"]:
                    cur.execute("""
                        INSERT INTO project_resource_folders 
                        (id, organization_id, project_id, name, created_at)
                        VALUES (?, ?, ?, ?, ?)
                    """, (str(uuid.uuid4()), g.org_id, project_id, folder_name, now_str))
                
                db.commit()
                return jsonify({"success": True, "id": project_id})
        except Exception:
            app.logger.exception("Unable to create project")
            return jsonify({"error": "Unable to create project"}), 500
            
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("SELECT * FROM projects WHERE organization_id = ?", (g.org_id,))
        projects = [dict(row) for row in cur.fetchall()]
        
        for p in projects:
            cur.execute("""
                SELECT prof.id, prof.name, prof.email 
                FROM professors prof
                JOIN project_professors pp ON prof.id = pp.professor_id
                WHERE pp.project_id = ? AND prof.organization_id = ?
            """, (p['id'], g.org_id))
            p['teachers'] = [dict(r) for r in cur.fetchall()]
            
        return jsonify(projects)

@app.route("/api/admin/projects/<project_id>", methods=["PUT", "DELETE"])
@require_admin_auth
def update_or_delete_project(project_id):
    file_paths = []
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT id FROM projects WHERE id = ? AND organization_id = ?", (project_id, g.org_id))
        if not cur.fetchone():
            return jsonify({"error": "Project not found"}), 404

        if request.method == "PUT":
            data = request.get_json(silent=True) or {}
            name = (data.get("name") or "").strip()
            description = (data.get("description") or "").strip()
            if not name:
                return jsonify({"error": "Project name required"}), 400
            cur.execute(
                "UPDATE projects SET name = ?, description = ? WHERE id = ? AND organization_id = ?",
                (name, description, project_id, g.org_id),
            )
            db.commit()
            return jsonify({"success": True})

        cur.execute("SELECT id FROM student_teams WHERE project_id = ? AND organization_id = ?", (project_id, g.org_id))
        for (team_id,) in cur.fetchall():
            file_paths.extend(_delete_team_records(cur, team_id))
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)
        cur.execute("SELECT file_path FROM project_resources WHERE project_id = ? AND organization_id = ?", (project_id, g.org_id))
        file_paths.extend(row[0] for row in cur.fetchall() if row[0])
        cur.execute("DELETE FROM project_resource_comments WHERE project_id = ? AND organization_id = ?", (project_id, g.org_id))
        cur.execute("DELETE FROM project_resource_folders WHERE project_id = ? AND organization_id = ?", (project_id, g.org_id))
        cur.execute("DELETE FROM project_resources WHERE project_id = ? AND organization_id = ?", (project_id, g.org_id))
        cur.execute("DELETE FROM project_professors WHERE project_id = ?", (project_id,))
        cur.execute("DELETE FROM projects WHERE id = ? AND organization_id = ?", (project_id, g.org_id))
        db.commit()

    _remove_uploaded_files(file_paths)
    return jsonify({"success": True})

@app.route("/api/admin/projects/<project_id>/resources", methods=["GET", "POST"])
@require_admin_auth
def manage_project_resources(project_id):
    if g.role != "admin":
        return jsonify({"error": "Tenant administrator access required"}), 403

    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("SELECT id FROM projects WHERE id = ? AND organization_id = ?", (project_id, g.org_id))
        if not cur.fetchone():
            return jsonify({"error": "Project not found"}), 404
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)

        if request.method == "GET":
            cur.execute("""
                SELECT id, project_id, folder_id, file_name, file_size, file_type, created_at
                FROM project_resources
                WHERE project_id = ? AND organization_id = ?
                ORDER BY created_at DESC
            """, (project_id, g.org_id))
            return jsonify([dict(row) for row in cur.fetchall()])

        resource = request.files.get("file")
        if not resource or not resource.filename:
            return jsonify({"error": "Select a file to upload"}), 400
        try:
            resource.stream.seek(0, 2)
            stream_size = resource.stream.tell()
            resource.stream.seek(0)
            file_name, file_type = validate_upload_candidate(resource.filename, resource.mimetype, stream_size, max_size=MAX_UPLOAD_BYTES)
        except StorageValidationError as exc:
            return jsonify({"error": str(exc)}), 400
        folder_id = (request.form.get("folder_id") or "").strip() or None
        if folder_id:
            cur.execute("""
                SELECT id FROM project_resource_folders
                WHERE id = ? AND project_id = ? AND organization_id = ?
            """, (folder_id, project_id, g.org_id))
            if not cur.fetchone():
                return jsonify({"error": "Folder not found in this project"}), 404

    resource_id = str(uuid.uuid4())
    folder_segment = f"{folder_id}-{resource_id}" if folder_id else resource_id
    storage_key = build_object_key(g.org_id, project_id, file_name, folder_segment)
    storage_reference = None
    try:
        if stream_size > MAX_UPLOAD_BYTES:
            return jsonify({"error": "Files must be 2 GB or smaller"}), 413
        storage_reference = storage_service.upload_fileobj(
            storage_key,
            resource.stream,
            file_type,
            {"org_id": g.org_id, "project_id": project_id, "uploaded_by": "admin"},
        )
        file_size = stream_size
        created_at = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(DB_PATH, timeout=5.0) as db:
            cur = db.cursor()
            cur.execute("""
                INSERT INTO project_resources
                    (id, organization_id, project_id, folder_id, file_name, file_size, file_type, file_path, uploaded_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (resource_id, g.org_id, project_id, folder_id, file_name, file_size,
                  file_type, storage_reference, None, created_at))
            db.commit()
    except Exception:
        app.logger.exception("Unable to save project resource")
        _delete_storage_reference(storage_reference)
        return jsonify({"error": "Unable to save project resource"}), 500

    return jsonify({
        "success": True,
        "resource": {
            "id": resource_id,
            "project_id": project_id,
            "folder_id": folder_id,
            "file_name": file_name,
            "file_size": file_size,
            "file_type": file_type,
            "created_at": created_at,
        },
    }), 201


@app.route("/api/admin/projects/<project_id>/resources/presign", methods=["POST"])
@require_admin_auth
def presign_project_resource_upload(project_id):
    if g.role != "admin":
        return jsonify({"error": "Tenant administrator access required"}), 403
    if not storage_service.is_enabled:
        return jsonify({"error": "Direct storage upload is not enabled", "fallback": True}), 503

    data = request.get_json(silent=True) or {}
    raw_name = data.get("file_name") or data.get("filename") or ""
    raw_mime = data.get("file_type") or data.get("content_type") or ""
    raw_size = data.get("file_size")
    folder_id = (data.get("folder_id") or "").strip() or None

    try:
        declared_size = int(raw_size)
    except (TypeError, ValueError):
        return jsonify({"error": "Valid file_size is required"}), 400

    try:
        file_name, file_type = validate_upload_candidate(raw_name, raw_mime, declared_size, max_size=MAX_UPLOAD_BYTES)
    except StorageValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    with sqlite3.connect(DB_PATH, timeout=5.0) as db:
        cur = db.cursor()
        cur.execute("SELECT id FROM projects WHERE id = ? AND organization_id = ?", (project_id, g.org_id))
        if not cur.fetchone():
            return jsonify({"error": "Project not found"}), 404
        _ensure_project_resources_table(db)
        if folder_id:
            cur.execute("""
                SELECT id FROM project_resource_folders
                WHERE id = ? AND project_id = ? AND organization_id = ?
            """, (folder_id, project_id, g.org_id))
            if not cur.fetchone():
                return jsonify({"error": "Folder not found in this project"}), 404

    resource_id = str(uuid.uuid4())
    folder_segment = f"{folder_id}-{resource_id}" if folder_id else resource_id
    storage_key = build_object_key(g.org_id, project_id, file_name, folder_segment)
    expires_in = 3600
    upload_url = storage_service.generate_presigned_upload_url(storage_key, content_type=file_type, expires_seconds=expires_in)
    if not upload_url:
        return jsonify({"error": "Unable to generate upload URL", "fallback": True}), 503

    now = int(time.time())
    upload_token = jwt.encode({
        "purpose": "project_resource_upload",
        "resource_id": resource_id,
        "org_id": g.org_id,
        "project_id": project_id,
        "folder_id": folder_id,
        "file_name": file_name,
        "file_type": file_type,
        "storage_key": storage_key,
        "sub": g.user_id,
        "iat": now,
        "exp": now + expires_in,
    }, JWT_SECRET, algorithm=JWT_ALGORITHM)

    return jsonify({
        "upload_url": upload_url,
        "upload_token": upload_token,
        "resource_id": resource_id,
        "object_key": storage_key,
        "content_type": file_type,
        "expires_in": expires_in,
    })


@app.route("/api/admin/projects/<project_id>/resources/complete", methods=["POST"])
@require_admin_auth
def complete_project_resource_upload(project_id):
    if g.role != "admin":
        return jsonify({"error": "Tenant administrator access required"}), 403
    if not storage_service.is_enabled:
        return jsonify({"error": "Direct storage upload is not enabled"}), 503

    data = request.get_json(silent=True) or {}
    upload_token = data.get("upload_token")
    if not upload_token:
        return jsonify({"error": "upload_token is required"}), 400

    try:
        claims = jwt.decode(upload_token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        return jsonify({"error": "Upload session expired. Please retry."}), 400
    except jwt.InvalidTokenError:
        return jsonify({"error": "Invalid upload token"}), 400

    if (
        claims.get("purpose") != "project_resource_upload"
        or claims.get("org_id") != g.org_id
        or claims.get("project_id") != project_id
    ):
        return jsonify({"error": "Upload token does not match this project"}), 403

    storage_key = claims.get("storage_key") or ""
    head = storage_service.head_object(storage_key)
    if not head:
        return jsonify({"error": "Uploaded file was not found in storage"}), 400

    file_size = int(head.get("ContentLength") or 0)
    storage_reference = storage_service.reference_for(storage_key)
    if file_size <= 0 or file_size > MAX_UPLOAD_BYTES:
        _delete_storage_reference(storage_reference)
        return jsonify({"error": "Files must be 2 GB or smaller"}), 413 if file_size > MAX_UPLOAD_BYTES else 400

    resource_id = claims["resource_id"]
    folder_id = claims.get("folder_id")
    file_name = claims["file_name"]
    file_type = claims["file_type"]
    created_at = datetime.now(timezone.utc).isoformat()

    try:
        with sqlite3.connect(DB_PATH, timeout=5.0) as db:
            cur = db.cursor()
            if not cur.execute("SELECT id FROM projects WHERE id = ? AND organization_id = ?", (project_id, g.org_id)).fetchone():
                _delete_storage_reference(storage_reference)
                return jsonify({"error": "Project not found"}), 404
            _ensure_project_resources_table(db)
            if folder_id and not cur.execute(
                "SELECT id FROM project_resource_folders WHERE id = ? AND project_id = ? AND organization_id = ?",
                (folder_id, project_id, g.org_id),
            ).fetchone():
                folder_id = None
            cur.execute("""
                INSERT INTO project_resources
                    (id, organization_id, project_id, folder_id, file_name, file_size, file_type, file_path, uploaded_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (resource_id, g.org_id, project_id, folder_id, file_name, file_size,
                  file_type, storage_reference, None, created_at))
            db.commit()
    except Exception:
        app.logger.exception("Unable to finalize project resource upload")
        _delete_storage_reference(storage_reference)
        return jsonify({"error": "Unable to save project resource"}), 500

    return jsonify({
        "success": True,
        "resource": {
            "id": resource_id,
            "project_id": project_id,
            "folder_id": folder_id,
            "file_name": file_name,
            "file_size": file_size,
            "file_type": file_type,
            "created_at": created_at,
        },
    }), 201

@app.route("/api/admin/projects/<project_id>/resources/<resource_id>", methods=["DELETE"])
@require_admin_auth
def delete_project_resource(project_id, resource_id):
    if g.role != "admin":
        return jsonify({"error": "Tenant administrator access required"}), 403
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)
        cur.execute("""
            SELECT file_path FROM project_resources
            WHERE id = ? AND project_id = ? AND organization_id = ?
        """, (resource_id, project_id, g.org_id))
        resource = cur.fetchone()
        if not resource:
            return jsonify({"error": "Project resource not found"}), 404
        cur.execute("DELETE FROM project_resource_comments WHERE resource_id = ? AND organization_id = ?", (resource_id, g.org_id))
        cur.execute("DELETE FROM project_resources WHERE id = ? AND project_id = ? AND organization_id = ?", (resource_id, project_id, g.org_id))
        db.commit()
    _remove_uploaded_files([resource[0]])
    return jsonify({"success": True})

@app.route("/api/admin/projects/<project_id>/resources/<resource_id>/download", methods=["GET"])
@require_admin_auth
def download_project_resource_admin(project_id, resource_id):
    if g.role == "teacher":
        with sqlite3.connect(DB_PATH) as db:
            row = db.execute("""
                SELECT 1 FROM project_professors pp
                JOIN projects p ON p.id = pp.project_id AND p.organization_id = ?
                WHERE pp.project_id = ? AND pp.professor_id = ?
            """, (g.org_id, project_id, g.user_id)).fetchone()
            if not row:
                return jsonify({"error": "Unauthorized"}), 403
    elif g.role != "admin":
        return jsonify({"error": "Tenant administrator access required"}), 403
    return _send_project_resource(project_id, resource_id, g.org_id)

def _send_project_resource(project_id, resource_id, org_id):
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)
        cur = db.cursor()
        cur.execute("""
            SELECT r.file_path, r.file_name
            FROM project_resources r
            JOIN projects p ON p.id = r.project_id
            WHERE r.id = ? AND r.project_id = ? AND r.organization_id = ? AND p.organization_id = ?
        """, (resource_id, project_id, org_id, org_id))
        resource = cur.fetchone()
    if not resource:
        return jsonify({"error": "Project resource not found"}), 404
    return _download_reference(resource["file_path"], resource["file_name"])

@app.route("/api/admin/projects/<project_id>/resource-folders", methods=["GET", "POST"])
@require_admin_auth
def manage_project_resource_folders(project_id):
    if g.role != "admin":
        return jsonify({"error": "Tenant administrator access required"}), 403
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("SELECT id FROM projects WHERE id = ? AND organization_id = ?", (project_id, g.org_id))
        if not cur.fetchone():
            return jsonify({"error": "Project not found"}), 404
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)
        if request.method == "GET":
            cur.execute("""
                SELECT id, project_id, name, created_by_student_id, created_at
                FROM project_resource_folders
                WHERE project_id = ? AND organization_id = ?
                ORDER BY name COLLATE NOCASE, created_at
            """, (project_id, g.org_id))
            return jsonify([dict(row) for row in cur.fetchall()])
        return _create_project_resource_folder(db, project_id, g.org_id, None, request.get_json(silent=True) or {})

def _create_project_resource_folder(db, project_id, org_id, student_id, data):
    folder_name = (data.get("name") or "").strip()
    if not folder_name:
        return jsonify({"error": "Folder name is required"}), 400
    if len(folder_name) > 80:
        return jsonify({"error": "Folder names must be 80 characters or fewer"}), 400
    cur = db.cursor()
    cur.execute("""
        SELECT 1 FROM project_resource_folders
        WHERE project_id = ? AND organization_id = ? AND name = ? COLLATE NOCASE
    """, (project_id, org_id, folder_name))
    if cur.fetchone():
        return jsonify({"error": "A folder with this name already exists"}), 409
    folder_id = str(uuid.uuid4())
    created_at = datetime.now(timezone.utc).isoformat()
    cur.execute("""
        INSERT INTO project_resource_folders
            (id, organization_id, project_id, name, created_by_student_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (folder_id, org_id, project_id, folder_name, student_id, created_at))
    db.commit()
    return jsonify({"success": True, "folder": {"id": folder_id, "project_id": project_id, "name": folder_name, "created_at": created_at}}), 201

@app.route("/api/admin/projects/<project_id>/resource-folders/<folder_id>", methods=["PUT"])
@require_admin_auth
def rename_project_resource_folder(project_id, folder_id):
    if g.role != "admin":
        return jsonify({"error": "Tenant administrator access required"}), 403
    data = request.get_json(silent=True) or {}
    new_name = (data.get("name") or "").strip()
    if not new_name:
        return jsonify({"error": "Folder name is required"}), 400
    if len(new_name) > 80:
        return jsonify({"error": "Folder names must be 80 characters or fewer"}), 400
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        # Check if another folder exists with the same name
        cur.execute("SELECT 1 FROM project_resource_folders WHERE project_id = ? AND organization_id = ? AND name = ? COLLATE NOCASE AND id != ?", (project_id, g.org_id, new_name, folder_id))
        if cur.fetchone():
            return jsonify({"error": "A folder with this name already exists"}), 409
        cur.execute("UPDATE project_resource_folders SET name = ? WHERE id = ? AND project_id = ? AND organization_id = ?", (new_name, folder_id, project_id, g.org_id))
        if cur.rowcount == 0:
            return jsonify({"error": "Folder not found"}), 404
        db.commit()
    return jsonify({"success": True})

@app.route("/api/admin/projects/<project_id>/resource-folders/<folder_id>", methods=["DELETE"])
@require_admin_auth
def delete_project_resource_folder(project_id, folder_id):
    if g.role != "admin":
        return jsonify({"error": "Tenant administrator access required"}), 403
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT file_path FROM project_resources WHERE folder_id = ? AND project_id = ? AND organization_id = ?", (folder_id, project_id, g.org_id))
        files = cur.fetchall()
        for f in files:
            _delete_storage_reference(f[0])
        cur.execute("DELETE FROM project_resources WHERE folder_id = ? AND project_id = ? AND organization_id = ?", (folder_id, project_id, g.org_id))
        cur.execute("DELETE FROM project_resource_folders WHERE id = ? AND project_id = ? AND organization_id = ?", (folder_id, project_id, g.org_id))
        if cur.rowcount == 0:
            return jsonify({"error": "Folder not found"}), 404
        db.commit()
    return jsonify({"success": True})

def _resource_comments_response(db, project_id, resource_id, org_id):
    db.row_factory = sqlite3.Row
    cur = db.cursor()
    cur.execute("""
        SELECT id FROM project_resources
        WHERE id = ? AND project_id = ? AND organization_id = ?
    """, (resource_id, project_id, org_id))
    if not cur.fetchone():
        return None
    cur.execute("""
        SELECT c.id, c.body, c.author_role, c.created_at,
               CASE WHEN c.author_role = 'admin' THEN 'Tenant Admin'
                    ELSE COALESCE(s.name, 'Student') END AS author_name
        FROM project_resource_comments c
        LEFT JOIN students s ON s.id = c.author_student_id
        WHERE c.resource_id = ? AND c.project_id = ? AND c.organization_id = ?
        ORDER BY c.created_at, c.id
    """, (resource_id, project_id, org_id))
    return [dict(row) for row in cur.fetchall()]

@app.route("/api/admin/projects/<project_id>/resources/<resource_id>/comments", methods=["GET", "POST"])
@require_admin_auth
def admin_project_resource_comments(project_id, resource_id):
    if g.role != "admin":
        return jsonify({"error": "Tenant administrator access required"}), 403
    with sqlite3.connect(DB_PATH) as db:
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)
        if request.method == "GET":
            comments = _resource_comments_response(db, project_id, resource_id, g.org_id)
            if comments is None:
                return jsonify({"error": "Project resource not found"}), 404
            return jsonify(comments)
        data = request.get_json(silent=True) or {}
        body = (data.get("body") or "").strip()
        if not body or len(body) > 3000:
            return jsonify({"error": "Comments must contain 1 to 3000 characters"}), 400
        if _resource_comments_response(db, project_id, resource_id, g.org_id) is None:
            return jsonify({"error": "Project resource not found"}), 404
        comment_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        db.execute("""
            INSERT INTO project_resource_comments
                (id, organization_id, project_id, resource_id, author_student_id, author_role, body, created_at)
            VALUES (?, ?, ?, ?, NULL, 'admin', ?, ?)
        """, (comment_id, g.org_id, project_id, resource_id, body, created_at))
        db.commit()
        return jsonify({"success": True, "id": comment_id, "created_at": created_at}), 201

@app.route("/api/admin/students/teams", methods=["GET", "POST"])
@require_admin_auth
def manage_teams():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        project_id = data.get("project_id")
        if not name or not project_id: return jsonify({"error": "Team name and project required"}), 400
        try:
            team_id = str(uuid.uuid4())
            passcode = str(secrets.randbelow(900000) + 100000)
            with sqlite3.connect(DB_PATH) as db:
                cur = db.cursor()
                cur.execute("SELECT id FROM projects WHERE id = ? AND organization_id = ?", (project_id, g.org_id))
                if not cur.fetchone():
                    return jsonify({"error": "Project not found"}), 404
                cur.execute("INSERT INTO student_teams (id, organization_id, project_id, name, passcode) VALUES (?, ?, ?, ?, ?)", (team_id, g.org_id, project_id, name, passcode))
                db.commit()
                return jsonify({"success": True, "id": team_id, "passcode": passcode})
        except sqlite3.IntegrityError:
            return jsonify({"error": "Team already exists"}), 400
            
    project_id_filter = request.args.get('project_id')
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        if g.role == "teacher":
            query = """
                SELECT DISTINCT t.id, t.organization_id, t.project_id, t.name
                FROM student_teams t
                JOIN projects p ON p.id = t.project_id AND p.organization_id = t.organization_id
                JOIN project_professors pp ON pp.project_id = p.id
                WHERE t.organization_id = ? AND p.organization_id = ? AND pp.professor_id = ?
            """
            params = [g.org_id, g.org_id, g.user_id]
            if project_id_filter:
                query += " AND t.project_id = ?"
                params.append(project_id_filter)
            cur.execute(query, params)
        elif project_id_filter:
            cur.execute("SELECT id, organization_id, project_id, name FROM student_teams WHERE organization_id = ? AND project_id = ?", (g.org_id, project_id_filter))
        else:
            cur.execute("SELECT id, organization_id, project_id, name FROM student_teams WHERE organization_id = ?", (g.org_id,))
        teams = [dict(row) for row in cur.fetchall()]
        
        # Count members, online members, and files
        now_utc = datetime.now(timezone.utc)
        for team in teams:
            cur.execute("SELECT last_seen_at FROM students WHERE team_id = ? AND organization_id = ?", (team['id'], g.org_id))
            student_rows = cur.fetchall()
            team['members_count'] = len(student_rows)
            team['online_count'] = sum(1 for row in student_rows if _is_student_online(row['last_seen_at'], now_utc))
            
            cur.execute("SELECT COUNT(*) as count FROM student_files WHERE team_id = ? AND organization_id = ?", (team['id'], g.org_id))
            team['files_count'] = cur.fetchone()['count']
            
        return jsonify(teams)

@app.route("/api/admin/students", methods=["POST"])
@require_admin_auth
def admin_create_student():
    data = request.get_json(silent=True) or {}
    team_id = data.get("team_id")
    email = data.get("email")
    name = (data.get("name") or "").strip()
    if not team_id or not email or not name:
        return jsonify({"error": "Missing fields"}), 400
    try:
        student_id = str(uuid.uuid4())
        with sqlite3.connect(DB_PATH) as db:
            cur = db.cursor()
            cur.execute("SELECT id FROM student_teams WHERE id = ? AND organization_id = ?", (team_id, g.org_id))
            if not cur.fetchone():
                return jsonify({"error": "Team not found"}), 404
            cur.execute("INSERT INTO students (id, team_id, organization_id, email, name) VALUES (?, ?, ?, ?, ?)", (student_id, team_id, g.org_id, email.lower().strip(), name))
            db.commit()
            return jsonify({"success": True, "id": student_id})
    except sqlite3.IntegrityError:
        return jsonify({"error": "Student email already exists"}), 400


def _delete_team_records(cur, team_id):
    _ensure_project_management_tables(cur.connection)

    cur.execute("SELECT file_path FROM student_files WHERE team_id = ?", (team_id,))
    file_paths = [row[0] for row in cur.fetchall() if row[0]]

    cur.execute("SELECT id FROM work_packages WHERE team_id = ?", (team_id,))
    wp_ids = [row[0] for row in cur.fetchall()]

    act_ids = []
    if wp_ids:
        wp_placeholders = ",".join("?" for _ in wp_ids)
        cur.execute(f"SELECT id FROM activities WHERE work_package_id IN ({wp_placeholders})", wp_ids)
        act_ids = [row[0] for row in cur.fetchall()]

    task_id_set = {
        row[0] for row in cur.execute("SELECT id FROM project_tasks WHERE team_id = ?", (team_id,)).fetchall()
    }
    if act_ids:
        act_placeholders = ",".join("?" for _ in act_ids)
        task_id_set.update(
            row[0] for row in cur.execute(f"SELECT id FROM project_tasks WHERE activity_id IN ({act_placeholders})", act_ids).fetchall()
        )
    task_ids = list(task_id_set)

    # Cascade-delete project dependencies tied to this team, its work packages, activities, or tasks
    cur.execute(
        "DELETE FROM project_dependencies WHERE request_from_team_id = ? OR to_task_id = ?",
        (team_id, f"TEAM_{team_id}"),
    )
    if wp_ids:
        wp_placeholders = ",".join("?" for _ in wp_ids)
        cur.execute(f"DELETE FROM project_dependencies WHERE request_from_wp_id IN ({wp_placeholders})", wp_ids)
    if act_ids:
        act_placeholders = ",".join("?" for _ in act_ids)
        cur.execute(f"DELETE FROM project_dependencies WHERE request_from_act_id IN ({act_placeholders})", act_ids)
    if task_ids:
        task_placeholders = ",".join("?" for _ in task_ids)
        cur.execute(
            f"DELETE FROM project_dependencies WHERE from_task_id IN ({task_placeholders}) OR to_task_id IN ({task_placeholders})",
            task_ids + task_ids,
        )

    # Cascade-delete deliverables, tasks, activities, and work packages
    cur.execute("DELETE FROM project_deliverables WHERE team_id = ?", (team_id,))
    if task_ids:
        task_placeholders = ",".join("?" for _ in task_ids)
        cur.execute(f"DELETE FROM project_deliverables WHERE task_id IN ({task_placeholders})", task_ids)
        cur.execute(f"DELETE FROM project_tasks WHERE id IN ({task_placeholders})", task_ids)
    cur.execute("DELETE FROM project_tasks WHERE team_id = ?", (team_id,))
    if wp_ids:
        wp_placeholders = ",".join("?" for _ in wp_ids)
        cur.execute(f"DELETE FROM activities WHERE work_package_id IN ({wp_placeholders})", wp_ids)
    cur.execute("DELETE FROM work_packages WHERE team_id = ?", (team_id,))

    # Cascade-delete files, folders, students, and the team record itself
    cur.execute("DELETE FROM student_files WHERE team_id = ?", (team_id,))
    cur.execute("DELETE FROM student_file_folders WHERE team_id = ?", (team_id,))
    cur.execute("DELETE FROM students WHERE team_id = ?", (team_id,))
    cur.execute("DELETE FROM student_teams WHERE id = ?", (team_id,))
    return file_paths

def _remove_uploaded_files(file_paths):
    for file_path in file_paths or []:
        _delete_storage_reference(file_path)

@app.route("/api/admin/students/teams/<team_id>", methods=["PUT"])
@require_admin_auth
def update_team(team_id):
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    project_id = data.get("project_id")
    if not name: return jsonify({"error": "Name required"}), 400
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT project_id FROM student_teams WHERE id = ? AND organization_id = ?", (team_id, g.org_id))
        existing_team = cur.fetchone()
        if not existing_team:
            return jsonify({"error": "Team not found"}), 404
        old_project_id = existing_team[0]

        if project_id:
            cur.execute("SELECT id FROM projects WHERE id = ? AND organization_id = ?", (project_id, g.org_id))
            if not cur.fetchone():
                return jsonify({"error": "Project not found"}), 404
            cur.execute("UPDATE student_teams SET name = ?, project_id = ? WHERE id = ? AND organization_id = ?", (name, project_id, team_id, g.org_id))
            if str(project_id) != str(old_project_id):
                _ensure_project_management_tables(db)
                cur.execute("SELECT id FROM work_packages WHERE team_id = ? AND organization_id = ?", (team_id, g.org_id))
                wp_ids = [row[0] for row in cur.fetchall()]
                act_ids = []
                if wp_ids:
                    wp_placeholders = ",".join("?" for _ in wp_ids)
                    cur.execute(
                        f"SELECT id FROM activities WHERE work_package_id IN ({wp_placeholders}) AND organization_id = ?",
                        wp_ids + [g.org_id],
                    )
                    act_ids = [row[0] for row in cur.fetchall()]
                task_ids = [
                    row[0]
                    for row in cur.execute(
                        "SELECT id FROM project_tasks WHERE team_id = ? AND organization_id = ?",
                        (team_id, g.org_id),
                    ).fetchall()
                ]
                # Remove cross-team dependencies tied to the old project so they don't dangle across projects
                cur.execute(
                    "DELETE FROM project_dependencies WHERE organization_id = ? AND project_id = ? AND (request_from_team_id = ? OR to_task_id = ?)",
                    (g.org_id, old_project_id, team_id, f"TEAM_{team_id}"),
                )
                if wp_ids:
                    wp_placeholders = ",".join("?" for _ in wp_ids)
                    cur.execute(
                        f"DELETE FROM project_dependencies WHERE organization_id = ? AND project_id = ? AND request_from_wp_id IN ({wp_placeholders})",
                        [g.org_id, old_project_id] + wp_ids,
                    )
                if act_ids:
                    act_placeholders = ",".join("?" for _ in act_ids)
                    cur.execute(
                        f"DELETE FROM project_dependencies WHERE organization_id = ? AND project_id = ? AND request_from_act_id IN ({act_placeholders})",
                        [g.org_id, old_project_id] + act_ids,
                    )
                if task_ids:
                    task_placeholders = ",".join("?" for _ in task_ids)
                    cur.execute(
                        f"DELETE FROM project_dependencies WHERE organization_id = ? AND project_id = ? AND (from_task_id IN ({task_placeholders}) OR to_task_id IN ({task_placeholders}))",
                        [g.org_id, old_project_id] + task_ids + task_ids,
                    )

                cur.execute(
                    "UPDATE work_packages SET project_id = ? WHERE team_id = ? AND organization_id = ?",
                    (project_id, team_id, g.org_id),
                )
                if wp_ids:
                    wp_placeholders = ",".join("?" for _ in wp_ids)
                    cur.execute(
                        f"UPDATE activities SET project_id = ? WHERE organization_id = ? AND work_package_id IN ({wp_placeholders})",
                        [project_id, g.org_id] + wp_ids,
                    )
                cur.execute(
                    "UPDATE project_tasks SET project_id = ? WHERE team_id = ? AND organization_id = ?",
                    (project_id, team_id, g.org_id),
                )
                cur.execute(
                    "UPDATE project_deliverables SET project_id = ? WHERE team_id = ? AND organization_id = ?",
                    (project_id, team_id, g.org_id),
                )
        else:
            cur.execute("UPDATE student_teams SET name = ? WHERE id = ? AND organization_id = ?", (name, team_id, g.org_id))
        db.commit()
    return jsonify({"success": True})

@app.route("/api/admin/students/teams/<team_id>", methods=["DELETE"])
@require_admin_auth
def delete_team(team_id):
    file_paths = []
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT id FROM student_teams WHERE id = ? AND organization_id = ?", (team_id, g.org_id))
        if not cur.fetchone():
            return jsonify({"error": "Team not found"}), 404
        file_paths = _delete_team_records(cur, team_id)
        db.commit()
    _remove_uploaded_files(file_paths)
    return jsonify({"success": True})

@app.route("/api/admin/students", methods=["GET"])
@require_admin_auth
def get_students():
    team_id = request.args.get("team_id")
    now_utc = datetime.now(timezone.utc)
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        if team_id:
            cur.execute("SELECT id, team_id, email, name, last_seen_at FROM students WHERE team_id = ? AND organization_id = ?", (team_id, g.org_id))
        else:
            cur.execute("SELECT id, team_id, email, name, last_seen_at FROM students WHERE organization_id = ?", (g.org_id,))
        return jsonify([
            {
                "id": row["id"],
                "team_id": row["team_id"],
                "email": row["email"],
                "name": row["name"],
                "is_online": _is_student_online(row["last_seen_at"], now_utc),
            }
            for row in cur.fetchall()
        ])

@app.route("/api/admin/students/<student_id>", methods=["PUT", "DELETE"])
@require_admin_auth
def update_or_delete_student(student_id):
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT id FROM students WHERE id = ? AND organization_id = ?", (student_id, g.org_id))
        if not cur.fetchone():
            return jsonify({"error": "Student not found"}), 404
        if request.method == "PUT":
            data = request.get_json(silent=True) or {}
            name = (data.get("name") or "").strip()
            email = (data.get("email") or "").strip().lower()
            if not name or not email:
                return jsonify({"error": "Name and email required"}), 400
            try:
                cur.execute("UPDATE students SET name = ?, email = ? WHERE id = ? AND organization_id = ?", (name, email, student_id, g.org_id))
                db.commit()
                return jsonify({"success": True})
            except sqlite3.IntegrityError:
                return jsonify({"error": "Student email already exists"}), 400
        cur.execute("DELETE FROM students WHERE id = ? AND organization_id = ?", (student_id, g.org_id))
        db.commit()
    return jsonify({"success": True})

@app.route("/api/admin/students/files/<file_id>", methods=["DELETE"])
@require_admin_auth
def delete_team_file(file_id):
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("""
            SELECT f.file_path
            FROM student_files f
            JOIN student_teams t ON t.id = f.team_id
            WHERE f.id = ? AND t.organization_id = ?
        """, (file_id, g.org_id))
        file_record = cur.fetchone()
        if not file_record:
            return jsonify({"error": "File not found"}), 404
        _delete_storage_reference(file_record[0])
        cur.execute("DELETE FROM student_files WHERE id = ?", (file_id,))
        db.commit()
    return jsonify({"success": True})


@app.route("/api/admin/students/files", methods=["GET"])
@require_admin_auth
def get_team_files():
    team_id = request.args.get("team_id")
    project_id = request.args.get("project_id")
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        if team_id:
            cur.execute("""
                SELECT f.id, f.file_name, f.file_size, f.file_type, f.uploaded_at, f.uploaded_by as student_name, t.name as team_name, t.id as team_id
                FROM student_files f
                JOIN student_teams t ON t.id = f.team_id
                WHERE f.team_id = ? AND t.organization_id = ?
                ORDER BY f.uploaded_at DESC
            """, (team_id, g.org_id))
        elif project_id:
            cur.execute("""
                SELECT f.id, f.file_name, f.file_size, f.file_type, f.uploaded_at, f.uploaded_by as student_name, t.name as team_name, t.id as team_id
                FROM student_files f
                JOIN student_teams t ON t.id = f.team_id
                WHERE t.project_id = ? AND t.organization_id = ?
                ORDER BY f.uploaded_at DESC
            """, (project_id, g.org_id))
        else:
            cur.execute("""
                SELECT f.id, f.file_name, f.file_size, f.file_type, f.uploaded_at, f.uploaded_by as student_name, t.name as team_name, t.id as team_id, p.name as project_name
                FROM student_files f
                JOIN student_teams t ON t.id = f.team_id
                JOIN projects p ON p.id = t.project_id AND p.organization_id = t.organization_id
                WHERE t.organization_id = ?
                ORDER BY f.uploaded_at DESC
            """, (g.org_id,))
        files = [dict(row) for row in cur.fetchall()]
        return jsonify(files)

@app.route("/api/admin/students/files/<file_id>/download", methods=["GET"])
@app.route("/api/students/files/<file_id>/download", methods=["GET"])
@require_admin_auth
def download_team_file(file_id):
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        if g.role == "teacher":
            cur.execute("""
                SELECT f.file_path, f.file_name
                FROM student_files f
                JOIN student_teams t ON t.id = f.team_id
                JOIN projects p ON p.id = t.project_id AND p.organization_id = ?
                JOIN project_professors pp ON pp.project_id = p.id AND pp.professor_id = ?
                WHERE f.id = ? AND t.organization_id = ?
            """, (g.org_id, g.user_id, file_id, g.org_id))
        elif g.role == "student":
            cur.execute("""
                SELECT f.file_path, f.file_name
                FROM student_files f
                JOIN students s ON s.team_id = f.team_id
                WHERE f.id = ? AND s.id = ? AND s.organization_id = ?
            """, (file_id, g.user_id, g.org_id))
        else:
            cur.execute("""
                SELECT f.file_path, f.file_name
                FROM student_files f
                JOIN student_teams t ON t.id = f.team_id
                WHERE f.id = ? AND t.organization_id = ?
            """, (file_id, g.org_id))
        file_record = cur.fetchone()

    if not file_record:
        return jsonify({"error": "File not found"}), 404

    return _download_reference(file_record["file_path"], file_record["file_name"])

# Student Portal Endpoints
@app.route("/api/students/auth/request-otp", methods=["POST"])
def request_student_otp():
    data = request.get_json(silent=True) or {}
    email = data.get("email", "").strip().lower()
    
    if not email:
        return jsonify({"error": "Email is required"}), 400
        
    client_ip = _get_client_ip()
    if not _check_rate_limit(f"otp_req_student:{client_ip}:{email}", max_attempts=5, window_seconds=600):
        return jsonify({"error": "Too many access code requests. Please wait 10 minutes before requesting again."}), 429
        
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("SELECT * FROM students WHERE email = ?", (email,))
        student = cur.fetchone()
        
        if not student:
            return jsonify({"success": True, "message": "If the account exists, an access code will be sent."})
            
        # Generate a real random 6-digit OTP
        otp = str(secrets.randbelow(900000) + 100000)
        expiry = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        
        cur.execute("UPDATE students SET otp_code = ?, otp_expiry = ? WHERE email = ?", (otp, expiry, email))
        db.commit()
        
    # Attempt to send the email
    email_sent = send_otp_email(email, otp)
    
    if not email_sent:
        app.logger.warning("Unable to deliver student access code")
    return jsonify({"success": True, "message": "If the account exists, an access code will be sent."})

@app.route("/api/students/auth/verify-otp", methods=["POST"])
def verify_student_otp():
    data = request.get_json(silent=True) or {}
    email = data.get("email", "").strip().lower()
    otp = data.get("otp", "").strip()
    
    if not email or not otp:
        return jsonify({"error": "Email and OTP required"}), 400
        
    client_ip = _get_client_ip()
    if not _check_rate_limit(f"otp_verify_student:{client_ip}:{email}", max_attempts=10, window_seconds=600):
        return jsonify({"error": "Too many failed attempts. Please request a new code and try again."}), 429
        
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("BEGIN IMMEDIATE")
        cur.execute("SELECT * FROM students WHERE email = ? AND otp_code = ?", (email, otp))
        student = cur.fetchone()
        
        if not student:
            db.rollback()
            return jsonify({"error": "Invalid OTP or email"}), 401

        try:
            otp_expiry = datetime.fromisoformat(student["otp_expiry"])
            if otp_expiry.tzinfo is None:
                otp_expiry = otp_expiry.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            otp_expiry = datetime.min.replace(tzinfo=timezone.utc)

        if otp_expiry <= datetime.now(timezone.utc):
            cur.execute("UPDATE students SET otp_code = NULL, otp_expiry = NULL WHERE id = ?", (student["id"],))
            db.commit()
            return jsonify({"error": "Login code expired. Request a new code."}), 401
            
        cur.execute(
            "UPDATE students SET otp_code = NULL, otp_expiry = NULL, last_seen_at = ? WHERE email = ?",
            (_utc_now_iso(), email),
        )
        if cur.rowcount != 1:
            db.rollback()
            return jsonify({"error": "Login code already used. Request a new code."}), 401
        db.commit()
        
    payload = {
        "sub": str(student['id']),
        "email": email,
        "role": "student",
        "organization_id": student['organization_id'] if 'organization_id' in student.keys() else "95e69b14-e4f2-407b-8d60-1e6f43e6b0b1"
    }
    
    token = _issue_session(payload, USER_IDLE_SECONDS)
    
    return jsonify({
        "success": True,
        "token": token,
        "student": {
            "id": student['id'],
            "name": student['name'],
            "email": student['email'],
            "team_id": student['team_id']
        }
    })

def require_student_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if request.method == "OPTIONS":
            return jsonify({}), 200
        token = request.args.get("token")
        auth_header = request.headers.get("Authorization")
        if not token and auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ")[1]
        if not token:
            return jsonify({"error": "Missing or invalid token"}), 401
        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            if payload.get("role") not in ["student", "teacher", "admin"]:
                return jsonify({"error": "Unauthorized"}), 401
            if not _touch_session(payload):
                return jsonify({"error": "Session expired"}), 401
            g.org_id = payload.get("organization_id")
            g.role = payload.get("role")
            g.student_id = payload["sub"]
            g.session_id = payload.get("sid")
            if g.role == "student" and request.endpoint != "student_consent":
                with sqlite3.connect(DB_PATH) as db:
                    notice = _latest_student_consent(db, g.student_id, "privacy_notice_ack")
                if not notice or not notice[0] or notice[1] != STUDENT_PRIVACY_NOTICE_VERSION:
                    return jsonify({"error": "Privacy notice acknowledgement required", "consent_required": True}), 403
            project_id = (request.view_args or {}).get("project_id")
            if project_id and request.path.startswith("/api/projects/"):
                data = request.get_json(silent=True)
                requested_team_id = request.args.get("team_id") or (data.get("team_id") if isinstance(data, dict) else None) or request.form.get("team_id")
                with sqlite3.connect(DB_PATH) as db:
                    allowed, team_id = _resolve_project_access(db, project_id, requested_team_id)
                if not allowed:
                    return jsonify({"error": "Project not found or access denied"}), 403
                g.project_team_id = team_id
        except jwt.ExpiredSignatureError:
            return jsonify({"error": "Token expired"}), 401
        except jwt.InvalidTokenError:
            return jsonify({"error": "Invalid token"}), 401
        return f(*args, **kwargs)
    return decorated

@app.route("/api/students/consent", methods=["GET", "POST"])
@require_student_auth
def student_consent():
    with sqlite3.connect(DB_PATH) as db:
        _ensure_student_consent_table(db)
        if request.method == "GET":
            notice = _latest_student_consent(db, g.student_id, "privacy_notice_ack")
            marketing = _latest_student_consent(db, g.student_id, "marketing_use")
            notice_complete = bool(notice and notice[0] and notice[1] == STUDENT_PRIVACY_NOTICE_VERSION)
            marketing_current = bool(marketing and marketing[1] == STUDENT_MARKETING_PERMISSION_VERSION)
            return jsonify({
                "required": not notice_complete,
                "marketing_choice_required": not marketing_current,
                "privacy_notice_version": STUDENT_PRIVACY_NOTICE_VERSION,
                "marketing_permission_version": STUDENT_MARKETING_PERMISSION_VERSION,
                "marketing_use": bool(marketing[0]) if marketing_current else False,
                "marketing_choice_recorded": marketing_current,
            })

        data = request.get_json(silent=True) or {}
        if data.get("privacy_notice_acknowledged") is not True:
            return jsonify({"error": "Please acknowledge the course privacy notice to continue."}), 400
        marketing_use = data.get("marketing_use")
        if type(marketing_use) is not bool:
            return jsonify({"error": "Choose yes or no for the optional marketing permission."}), 400

        now = datetime.now(timezone.utc).isoformat()
        entries = (
            ("privacy_notice_ack", 1, STUDENT_PRIVACY_NOTICE_VERSION),
            ("marketing_use", int(marketing_use), STUDENT_MARKETING_PERMISSION_VERSION),
        )
        for consent_type, granted, wording_version in entries:
            db.execute("""
                INSERT INTO student_consent_events
                    (id, student_id, consent_type, granted, wording_version, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (str(uuid.uuid4()), g.student_id, consent_type, granted, wording_version, now))
        db.commit()
        return jsonify({"success": True, "marketing_use": marketing_use})

@app.route("/api/admin/students/consent", methods=["GET"])
@require_admin_auth
def tenant_student_consent_report():
    if g.role != "admin":
        return jsonify({"error": "Tenant administrator access required"}), 403

    team_id = request.args.get("team_id")
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        _ensure_student_consent_table(db)
        cur = db.cursor()
        if team_id:
            cur.execute("SELECT id FROM student_teams WHERE id = ? AND organization_id = ?", (team_id, g.org_id))
            if not cur.fetchone():
                return jsonify({"error": "Team not found"}), 404
            cur.execute("SELECT id, name, email, team_id FROM students WHERE organization_id = ? AND team_id = ? ORDER BY name", (g.org_id, team_id))
        else:
            cur.execute("SELECT id, name, email, team_id FROM students WHERE organization_id = ? ORDER BY name", (g.org_id,))

        report = []
        for student in cur.fetchall():
            events = {}
            for consent_type in ("privacy_notice_ack", "marketing_use"):
                events[consent_type] = _latest_student_consent(db, student["id"], consent_type)

            def serialize_event(event):
                if not event:
                    return {"granted": None, "recorded_at": None, "wording_version": None}
                return {"granted": bool(event[0]), "recorded_at": event[2], "wording_version": event[1]}

            report.append({
                "student_id": student["id"],
                "name": student["name"],
                "email": student["email"],
                "team_id": student["team_id"],
                "privacy_notice": serialize_event(events["privacy_notice_ack"]),
                "marketing_use": serialize_event(events["marketing_use"]),
            })

        return jsonify(report)

@app.route("/api/students/files", methods=["GET"])
@require_student_auth
def list_student_files():
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        data = request.get_json(silent=True)
        req_team = request.args.get('team_id') or (data.get('team_id') if isinstance(data, dict) else None) or request.form.get('team_id')
        team_id = _get_accessible_team_id(db, req_team)
        if not team_id:
            return jsonify({"error": "Student not found"}), 404
        cur.execute("""
            SELECT f.id, f.file_name, f.uploaded_at, f.folder_id
            FROM student_files f
            JOIN student_teams t ON t.id = f.team_id AND t.organization_id = f.organization_id
            WHERE f.team_id = ? AND f.organization_id = ? AND t.organization_id = ?
            ORDER BY f.uploaded_at DESC
        """, (team_id, g.org_id, g.org_id))
        files = [dict(row) for row in cur.fetchall()]
        return jsonify(files)


@app.route("/api/teacher/projects", methods=["GET"])
@require_student_auth
def get_teacher_projects():
    if g.role != 'teacher':
        return jsonify({"error": "Unauthorized"}), 403
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("""
            SELECT p.id, p.name, p.description
            FROM projects p 
            JOIN project_professors pp ON p.id = pp.project_id 
            WHERE pp.professor_id = ? AND p.organization_id = ?
        """, (g.student_id, g.org_id))
        projects = [dict(row) for row in cur.fetchall()]
        
        for p in projects:
            cur.execute("SELECT id, name, project_id FROM student_teams WHERE project_id = ? AND organization_id = ?", (p['id'], g.org_id))
            p['teams'] = [dict(row) for row in cur.fetchall()]
            for team in p['teams']:
                cur.execute("""
                    SELECT id, name, email, team_id
                    FROM students
                    WHERE team_id = ? AND organization_id = ?
                    ORDER BY name COLLATE NOCASE, id
                """, (team['id'], g.org_id))
                team['members'] = [dict(member) for member in cur.fetchall()]
            
        return jsonify(projects)

@app.route("/api/students/team", methods=["GET"])
@require_student_auth
def get_student_team():
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("""
            SELECT t.id, t.name, t.project_id
            FROM students s
            JOIN student_teams t ON t.id = s.team_id
            WHERE s.id = ? AND s.organization_id = ? AND t.organization_id = ?
        """, (g.student_id, g.org_id, g.org_id))
        team = cur.fetchone()
        if not team:
            return jsonify({"error": "Team not found"}), 404

        cur.execute("""
            SELECT id, name
            FROM students
            WHERE team_id = ? AND organization_id = ?
            ORDER BY name COLLATE NOCASE, id
        """, (team["id"], g.org_id))
        members = [
            {"id": member["id"], "name": member["name"], "is_current_student": member["id"] == g.student_id}
            for member in cur.fetchall()
        ]
        return jsonify({"id": team["id"], "name": team["name"], "project_id": team["project_id"], "members": members})

@app.route("/api/students/resources", methods=["GET"])
@require_student_auth
def list_student_project_resources():
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)
        cur = db.cursor()
        project_id = _get_student_project_id(db, g.student_id, g.org_id)
        if not project_id:
            return jsonify([])
        cur.execute("""
            SELECT r.id, r.project_id, r.folder_id, r.file_name, r.file_size, r.file_type, r.created_at
            FROM project_resources r
            WHERE r.project_id = ? AND r.organization_id = ?
            ORDER BY r.created_at DESC
        """, (project_id, g.org_id))
        return jsonify([dict(row) for row in cur.fetchall()])

@app.route("/api/students/resource-folders", methods=["GET", "POST"])
@require_student_auth
def student_project_resource_folders():
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)
        project_id = _get_student_project_id(db, g.student_id, g.org_id)
        if not project_id:
            return jsonify({"error": "Project not found for your team"}), 404
        if request.method == "GET":
            cur = db.execute("""
                SELECT id, project_id, name, created_at
                FROM project_resource_folders
                WHERE project_id = ? AND organization_id = ?
                ORDER BY name COLLATE NOCASE, created_at
            """, (project_id, g.org_id))
            return jsonify([dict(row) for row in cur.fetchall()])
        return _create_project_resource_folder(db, project_id, g.org_id, g.student_id, request.get_json(silent=True) or {})

@app.route("/api/students/resources/<resource_id>/comments", methods=["GET", "POST"])
@require_student_auth
def student_project_resource_comments(resource_id):
    with sqlite3.connect(DB_PATH) as db:
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)
        project_id = _get_student_project_id(db, g.student_id, g.org_id)
        if not project_id:
            return jsonify({"error": "Project not found for your team"}), 404
        if request.method == "GET":
            comments = _resource_comments_response(db, project_id, resource_id, g.org_id)
            if comments is None:
                return jsonify({"error": "Project resource not found"}), 404
            return jsonify(comments)

        data = request.get_json(silent=True) or {}
        body = (data.get("body") or "").strip()
        if not body or len(body) > 3000:
            return jsonify({"error": "Comments must contain 1 to 3000 characters"}), 400
        if _resource_comments_response(db, project_id, resource_id, g.org_id) is None:
            return jsonify({"error": "Project resource not found"}), 404
        comment_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        db.execute("""
            INSERT INTO project_resource_comments
                (id, organization_id, project_id, resource_id, author_student_id, author_role, body, created_at)
            VALUES (?, ?, ?, ?, ?, 'student', ?, ?)
        """, (comment_id, g.org_id, project_id, resource_id, g.student_id, body, created_at))
        db.commit()
        return jsonify({"success": True, "id": comment_id, "created_at": created_at}), 201

@app.route("/api/students/resources/<resource_id>/download", methods=["GET"])
@require_student_auth
def download_student_project_resource(resource_id):
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        _ensure_project_resources_table(db)
        _ensure_project_management_tables(db)
        cur = db.cursor()
        if g.role == "admin":
            cur.execute("""
                SELECT r.project_id
                FROM project_resources r
                WHERE r.id = ? AND r.organization_id = ?
            """, (resource_id, g.org_id))
        elif g.role == "teacher":
            cur.execute("""
                SELECT r.project_id
                FROM project_resources r
                JOIN projects p ON p.id = r.project_id AND p.organization_id = ?
                JOIN project_professors pp ON pp.project_id = p.id AND pp.professor_id = ?
                WHERE r.id = ? AND r.organization_id = ?
            """, (g.org_id, g.student_id, resource_id, g.org_id))
        else:
            cur.execute("""
                SELECT r.project_id
                FROM students s
                JOIN student_teams t ON t.id = s.team_id AND t.organization_id = s.organization_id
                JOIN projects p ON p.id = t.project_id AND p.organization_id = t.organization_id
                JOIN project_resources r ON r.project_id = p.id AND r.organization_id = p.organization_id
                WHERE s.id = ? AND s.organization_id = ? AND r.id = ?
            """, (g.student_id, g.org_id, resource_id))
        resource = cur.fetchone()
    if not resource:
        return jsonify({"error": "Project resource not found"}), 404
    return _send_project_resource(resource["project_id"], resource_id, g.org_id)

def _resolve_file_upload_context(db, requested_team_id=None, folder_id=None):
    cur = db.cursor()
    if g.role == "student":
        cur.execute(
            """
            SELECT s.team_id, s.email, s.organization_id, t.project_id
            FROM students s
            JOIN student_teams t ON t.id = s.team_id AND t.organization_id = s.organization_id
            WHERE s.id = ? AND s.organization_id = ?
            """,
            (g.student_id, g.org_id),
        )
        row = cur.fetchone()
        if not row or (requested_team_id and str(requested_team_id) != str(row[0])):
            return None, ("Student not found", 404)
        team_id, uploader_email, org_id, project_id = row[0], row[1], row[2], row[3]
    else:
        team_id = _get_accessible_team_id(db, requested_team_id)
        if not team_id:
            return None, ("Team not found", 404)
        team_row = cur.execute(
            "SELECT project_id FROM student_teams WHERE id = ? AND organization_id = ?",
            (team_id, g.org_id),
        ).fetchone()
        if not team_row:
            return None, ("Team not found", 404)
        project_id = team_row[0]
        org_id = g.org_id
        if g.role == "teacher":
            prof_row = cur.execute(
                "SELECT email FROM professors WHERE id = ? AND organization_id = ?",
                (g.student_id, g.org_id),
            ).fetchone()
            uploader_email = prof_row[0] if prof_row and prof_row[0] else f"teacher:{g.student_id}"
        else:
            uploader_email = "admin"

    if folder_id:
        if not cur.execute(
            "SELECT 1 FROM student_file_folders WHERE id = ? AND team_id = ? AND organization_id = ?",
            (folder_id, team_id, org_id),
        ).fetchone():
            return None, ("Folder not found", 404)

    return {
        "team_id": team_id,
        "uploader_email": uploader_email,
        "org_id": org_id,
        "project_id": project_id,
    }, None


@app.route("/api/students/files/presign", methods=["POST"])
@require_student_auth
def presign_student_file_upload():
    if not storage_service.is_enabled:
        return jsonify({"error": "Direct storage upload is not enabled", "fallback": True}), 503

    data = request.get_json(silent=True) or {}
    raw_name = data.get("file_name") or data.get("filename") or ""
    raw_mime = data.get("file_type") or data.get("content_type") or ""
    raw_size = data.get("file_size")
    folder_id = (data.get("folder_id") or "").strip() or None
    req_team = request.args.get("team_id") or data.get("team_id")

    try:
        declared_size = int(raw_size)
    except (TypeError, ValueError):
        return jsonify({"error": "Valid file_size is required"}), 400

    try:
        safe_filename, file_type = validate_upload_candidate(raw_name, raw_mime, declared_size, max_size=MAX_UPLOAD_BYTES)
    except StorageValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    with sqlite3.connect(DB_PATH, timeout=5.0) as db:
        ctx, err = _resolve_file_upload_context(db, requested_team_id=req_team, folder_id=folder_id)
    if err:
        return jsonify({"error": err[0]}), err[1]

    file_id = str(uuid.uuid4())
    folder_segment = f"{folder_id}-{file_id}" if folder_id else file_id
    storage_key = build_object_key(ctx["org_id"], ctx["team_id"], safe_filename, folder_segment)
    expires_in = 3600
    upload_url = storage_service.generate_presigned_upload_url(storage_key, content_type=file_type, expires_seconds=expires_in)
    if not upload_url:
        return jsonify({"error": "Unable to generate upload URL", "fallback": True}), 503

    now = int(time.time())
    upload_token = jwt.encode({
        "purpose": "student_file_upload",
        "file_id": file_id,
        "org_id": ctx["org_id"],
        "team_id": ctx["team_id"],
        "project_id": ctx["project_id"],
        "folder_id": folder_id,
        "file_name": safe_filename,
        "file_type": file_type,
        "storage_key": storage_key,
        "uploaded_by": ctx["uploader_email"],
        "sub": g.student_id,
        "iat": now,
        "exp": now + expires_in,
    }, JWT_SECRET, algorithm=JWT_ALGORITHM)

    return jsonify({
        "upload_url": upload_url,
        "upload_token": upload_token,
        "file_id": file_id,
        "object_key": storage_key,
        "content_type": file_type,
        "expires_in": expires_in,
    })


@app.route("/api/students/files/complete", methods=["POST"])
@require_student_auth
def complete_student_file_upload():
    if not storage_service.is_enabled:
        return jsonify({"error": "Direct storage upload is not enabled"}), 503

    data = request.get_json(silent=True) or {}
    upload_token = data.get("upload_token")
    if not upload_token:
        return jsonify({"error": "upload_token is required"}), 400

    try:
        claims = jwt.decode(upload_token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        return jsonify({"error": "Upload session expired. Please retry."}), 400
    except jwt.InvalidTokenError:
        return jsonify({"error": "Invalid upload token"}), 400

    if (
        claims.get("purpose") != "student_file_upload"
        or claims.get("org_id") != g.org_id
        or str(claims.get("sub")) != str(g.student_id)
    ):
        return jsonify({"error": "Upload token does not match current user"}), 403

    storage_key = claims.get("storage_key") or ""
    head = storage_service.head_object(storage_key)
    if not head:
        return jsonify({"error": "Uploaded file was not found in storage"}), 400

    file_size = int(head.get("ContentLength") or 0)
    storage_reference = storage_service.reference_for(storage_key)
    if file_size <= 0 or file_size > MAX_UPLOAD_BYTES:
        _delete_storage_reference(storage_reference)
        return jsonify({"error": "Files must be 2 GB or smaller"}), 413 if file_size > MAX_UPLOAD_BYTES else 400

    file_id = claims["file_id"]
    team_id = claims["team_id"]
    folder_id = claims.get("folder_id")
    safe_filename = claims["file_name"]
    file_type = claims["file_type"]
    uploader_email = claims["uploaded_by"]
    org_id = claims["org_id"]
    uploaded_at = datetime.now(timezone.utc).isoformat()

    try:
        with sqlite3.connect(DB_PATH, timeout=5.0) as db:
            ctx, err = _resolve_file_upload_context(db, requested_team_id=team_id, folder_id=folder_id)
            if err:
                _delete_storage_reference(storage_reference)
                return jsonify({"error": err[0]}), err[1]
            cur = db.cursor()
            cur.execute("""
                INSERT INTO student_files
                    (id, team_id, file_name, file_size, file_type, file_path, uploaded_by, organization_id, folder_id, uploaded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (file_id, ctx["team_id"], safe_filename, file_size, file_type, storage_reference, uploader_email, org_id, folder_id, uploaded_at))
            db.commit()
            g.broadcast_project_id = ctx["project_id"]
    except Exception:
        app.logger.exception("Unable to finalize student file upload")
        _delete_storage_reference(storage_reference)
        return jsonify({"error": "Unable to save file metadata"}), 500

    return jsonify({
        "success": True,
        "file": {
            "id": file_id,
            "file_name": safe_filename,
            "file_size": file_size,
            "file_type": file_type,
            "folder_id": folder_id,
            "uploaded_at": uploaded_at,
        },
    })


@app.route("/api/students/files", methods=["POST"])
@require_student_auth
def upload_student_file():
    if 'file' not in request.files:
        return jsonify({"error": "No file part"}), 400

    file = request.files['file']
    folder_id = (request.form.get('folder_id') or "").strip() or None
    req_team = request.args.get('team_id') or request.form.get('team_id')
    uploaded_filename = file.filename
    if not uploaded_filename:
        return jsonify({"error": "No selected file"}), 400

    try:
        file.stream.seek(0, 2)
        stream_size = file.stream.tell()
        file.stream.seek(0)
        safe_filename, file_type = validate_upload_candidate(uploaded_filename, file.mimetype, stream_size, max_size=MAX_UPLOAD_BYTES)
    except StorageValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    with sqlite3.connect(DB_PATH, timeout=5.0) as db:
        ctx, err = _resolve_file_upload_context(db, requested_team_id=req_team, folder_id=folder_id)
    if err:
        return jsonify({"error": err[0]}), err[1]

    if stream_size > MAX_UPLOAD_BYTES:
        return jsonify({"error": "Files must be 2 GB or smaller"}), 413

    file_id = str(uuid.uuid4())
    folder_segment = f"{folder_id}-{file_id}" if folder_id else file_id
    storage_key = build_object_key(ctx["org_id"], ctx["team_id"], safe_filename, folder_segment)
    storage_reference = None
    try:
        storage_reference = storage_service.upload_fileobj(
            storage_key,
            file.stream,
            file_type,
            {"org_id": ctx["org_id"], "team_id": ctx["team_id"], "uploaded_by": ctx["uploader_email"]},
        )
        uploaded_at = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(DB_PATH, timeout=5.0) as db:
            cur = db.cursor()
            cur.execute("""
                INSERT INTO student_files
                    (id, team_id, file_name, file_size, file_type, file_path, uploaded_by, organization_id, folder_id, uploaded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (file_id, ctx["team_id"], safe_filename, stream_size, file_type, storage_reference, ctx["uploader_email"], ctx["org_id"], folder_id, uploaded_at))
            db.commit()
        g.broadcast_project_id = ctx["project_id"]
    except Exception:
        app.logger.exception("Unable to save student file")
        _delete_storage_reference(storage_reference)
        return jsonify({"error": "Unable to save file"}), 500

    return jsonify({"success": True})

@app.route("/api/students/file-folders", methods=["GET", "POST"])
@require_student_auth
def student_file_folders():
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        data = request.get_json(silent=True)
        req_team = request.args.get('team_id') or (data.get('team_id') if isinstance(data, dict) else None) or request.form.get('team_id')
        team_id = _get_accessible_team_id(db, req_team)
        if not team_id:
            return jsonify({"error": "Student not found"}), 404
            
        if request.method == "GET":
            cur.execute("""
                SELECT id, team_id, name, created_at
                FROM student_file_folders
                WHERE team_id = ? AND organization_id = ?
                ORDER BY name COLLATE NOCASE, created_at
            """, (team_id, g.org_id))
            return jsonify([dict(row) for row in cur.fetchall()])
            
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        if not name or len(name) > 80:
            return jsonify({"error": "Folder name is required"}), 400
            
        folder_id = str(uuid.uuid4())
        db.execute("""
            INSERT INTO student_file_folders (id, team_id, organization_id, name)
            VALUES (?, ?, ?, ?)
        """, (folder_id, team_id, g.org_id, name))
        db.commit()
        
        return jsonify({
            "id": folder_id,
            "name": name,
            "team_id": team_id
        })

@app.route("/api/students/profile", methods=["GET"])
@require_student_auth
def get_student_profile():
    student_id = g.student_id
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("""
            SELECT s.id, s.name, s.email, s.team_id, o.name as org_name, o.logo_url as org_logo
            FROM students s
            LEFT JOIN organizations o ON s.organization_id = o.id
            WHERE s.id = ?
        """, (student_id,))
        student = cur.fetchone()
        
    if not student:
        return jsonify({"error": "Student not found"}), 404
        
    return jsonify({
        "id": student["id"],
        "name": student["name"],
        "email": student["email"],
        "team_id": student["team_id"]
    })




# ── SUNDECK SUPERADMIN ENDPOINTS ─────────────────────────────────────────────

@app.route("/api/admin/projects/<project_id>/teachers", methods=["GET", "POST"])
@require_admin_auth
def project_teachers(project_id):
    if request.method == "POST":
        data = request.get_json(silent=True)
        teacher_id = data.get("teacher_id")
        if not teacher_id: return jsonify({"error": "teacher_id required"}), 400
        with sqlite3.connect(DB_PATH) as db:
            cur = db.cursor()
            cur.execute("SELECT id FROM projects WHERE id = ? AND organization_id = ?", (project_id, g.org_id))
            if not cur.fetchone():
                return jsonify({"error": "Project not found"}), 404
            cur.execute("SELECT id FROM professors WHERE id = ? AND organization_id = ?", (teacher_id, g.org_id))
            if not cur.fetchone():
                return jsonify({"error": "Teacher not found"}), 404
            try:
                cur.execute("INSERT INTO project_professors (project_id, professor_id) VALUES (?, ?)", (project_id, teacher_id))
                db.commit()
                return jsonify({"success": True})
            except sqlite3.IntegrityError:
                return jsonify({"error": "Teacher already assigned or invalid IDs"}), 400
                
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("""
            SELECT p.id, p.name, p.email 
            FROM professors p
            JOIN project_professors pp ON p.id = pp.professor_id
            WHERE pp.project_id = ? AND p.organization_id = ?
        """, (project_id, g.org_id))
        teachers = [dict(row) for row in cur.fetchall()]
        return jsonify(teachers)

@app.route("/api/admin/projects/<project_id>/teachers/<teacher_id>", methods=["DELETE"])
@require_admin_auth
def remove_project_teacher(project_id, teacher_id):
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("""
            DELETE FROM project_professors
            WHERE project_id = ? AND professor_id = ?
                AND project_id IN (SELECT id FROM projects WHERE organization_id = ?)
                AND professor_id IN (SELECT id FROM professors WHERE organization_id = ?)
        """, (project_id, teacher_id, g.org_id, g.org_id))
        db.commit()
        return jsonify({"success": True})

@app.route("/api/sundeck/organizations", methods=["GET", "OPTIONS"])
@require_admin_auth
def get_organizations():
    if g.role != "sundeck_admin":
        return jsonify({"error": "Forbidden. Requires Superadmin."}), 403
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cols = [row[1] for row in cur.execute("PRAGMA table_info(organizations)").fetchall()]
        sort_col = "created_at" if "created_at" in cols else "rowid"
        cur.execute(f"SELECT * FROM organizations ORDER BY {sort_col} DESC")
        orgs = [dict(row) for row in cur.fetchall()]

        for org in orgs:
            cur.execute("SELECT COUNT(*) as count FROM students WHERE organization_id = ?", (org['id'],))
            org['students_count'] = cur.fetchone()['count']
            cur.execute("SELECT COUNT(*) as count FROM professors WHERE organization_id = ?", (org['id'],))
            org['teachers_count'] = cur.fetchone()['count']
            cur.execute("SELECT COUNT(*) as count FROM projects WHERE organization_id = ?", (org['id'],))
            org['projects_count'] = cur.fetchone()['count']

        return jsonify(orgs)

@app.route("/api/sundeck/organizations", methods=["POST", "OPTIONS"])
@require_admin_auth
def create_organization():
    if g.role != "sundeck_admin":
        return jsonify({"error": "Forbidden. Requires Superadmin."}), 403

    data = request.get_json(silent=True) or {}
    name = data.get("name")
    org_type = data.get("type", "University")
    if not name:
        return jsonify({"error": "Organization name required"}), 400

    org_id = str(uuid.uuid4())
    short_name = data.get("short_name", "")
    country = data.get("country", "")
    city = data.get("city", "")
    logo_url = data.get("logo_url") or ""

    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cols = [row[1] for row in cur.execute("PRAGMA table_info(organizations)").fetchall()]
        field_values = [("id", org_id), ("name", name)]
        if "type" in cols:
            field_values.append(("type", org_type))
        if "short_name" in cols:
            field_values.append(("short_name", short_name))
        if "country" in cols:
            field_values.append(("country", country))
        if "city" in cols:
            field_values.append(("city", city))
        if "status" in cols:
            field_values.append(("status", "active"))
        if "logo_url" in cols:
            field_values.append(("logo_url", logo_url))

        columns = [field for field, _ in field_values]
        placeholders = ", ".join(["?"] * len(field_values))
        values = [value for _, value in field_values]
        cur.execute(f"INSERT INTO organizations ({', '.join(columns)}) VALUES ({placeholders})", values)
        db.commit()
        return jsonify({"success": True, "id": org_id})

@app.route("/api/sundeck/organizations/<org_id>", methods=["DELETE", "OPTIONS"])
@require_admin_auth
def delete_organization(org_id):
    if g.role != "sundeck_admin":
        return jsonify({"error": "Forbidden. Requires Superadmin."}), 403
        
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("DELETE FROM organizations WHERE id = ?", (org_id,))
        db.commit()
        return jsonify({"success": True})

@app.route("/api/admin/auth/assume", methods=["POST", "OPTIONS"])
@require_admin_auth
def assume_organization():
    if g.role != "sundeck_admin":
        return jsonify({"error": "Forbidden"}), 403
    data = request.get_json(silent=True) or {}
    org_id = data.get("organization_id")
    if not org_id: return jsonify({"error": "organization_id required"}), 400
    
    payload = {
        "sub": "admin",
        "role": "admin",
        "organization_id": org_id,
    }
    token = _issue_admin_session(payload)
    return jsonify({"token": token, "role": "admin"})

@app.route("/api/auth/session/activity", methods=["POST"])
def session_activity():
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return jsonify({"error": "Missing or invalid token"}), 401
    try:
        payload = jwt.decode(auth_header.split(" ", 1)[1], JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        return jsonify({"error": "Session expired"}), 401
    except jwt.InvalidTokenError:
        return jsonify({"error": "Invalid token"}), 401
    if payload.get("role") not in ["admin", "teacher", "student", "sundeck_admin"] or not _touch_session(payload):
        return jsonify({"error": "Session expired"}), 401
    return jsonify({"success": True})

@app.route("/api/auth/session/logout", methods=["POST"])
def revoke_session():
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return jsonify({"success": True})
    try:
        payload = jwt.decode(auth_header.split(" ", 1)[1], JWT_SECRET, algorithms=[JWT_ALGORITHM], options={"verify_exp": False})
    except jwt.InvalidTokenError:
        return jsonify({"success": True})
    session_id = payload.get("sid")
    role = payload.get("role")
    student_sub = payload.get("sub")
    org_id = payload.get("organization_id")
    if session_id or (role == "student" and student_sub):
        with sqlite3.connect(DB_PATH) as db:
            if session_id:
                db.execute("DELETE FROM academic_sessions WHERE id = ?", (session_id,))
            if role == "student" and student_sub:
                if org_id:
                    db.execute("UPDATE students SET last_seen_at = NULL WHERE id = ? AND organization_id = ?", (str(student_sub), org_id))
                else:
                    db.execute("UPDATE students SET last_seen_at = NULL WHERE id = ?", (str(student_sub),))
    return jsonify({"success": True})


@app.route("/api/students/files/<file_id>", methods=["PUT", "DELETE"])
@require_student_auth
def manage_student_file(file_id):
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        data = request.get_json(silent=True)
        req_team = request.args.get('team_id') or (data.get('team_id') if isinstance(data, dict) else None) or request.form.get('team_id')
        team_id = _get_accessible_team_id(db, req_team)
        if not team_id:
            return jsonify({"error": "Student not found"}), 404
            
        cur.execute("SELECT * FROM student_files WHERE id = ? AND team_id = ? AND organization_id = ?", (file_id, team_id, g.org_id))
        file_record = cur.fetchone()
        if not file_record:
            return jsonify({"error": "File not found"}), 404

        if request.method == "DELETE":
            _delete_storage_reference(file_record["file_path"])
            cur.execute("DELETE FROM student_files WHERE id = ? AND team_id = ? AND organization_id = ?", (file_id, team_id, g.org_id))
            db.commit()
            return jsonify({"success": True})
            
        if request.method == "PUT":
            name = (data.get("name") or "").strip()
            folder_id = data.get("folder_id")
            
            if name:
                safe_name = secure_filename(name)
                if not safe_name or len(safe_name) > 255:
                    return jsonify({"error": "File name is invalid"}), 400
                cur.execute("UPDATE student_files SET file_name = ? WHERE id = ? AND team_id = ? AND organization_id = ?", (safe_name, file_id, team_id, g.org_id))
            if "folder_id" in data:
                if folder_id and not db.execute("SELECT 1 FROM student_file_folders WHERE id = ? AND team_id = ? AND organization_id = ?", (folder_id, team_id, g.org_id)).fetchone():
                    return jsonify({"error": "Folder not found"}), 404
                cur.execute("UPDATE student_files SET folder_id = ? WHERE id = ? AND team_id = ? AND organization_id = ?", (folder_id, file_id, team_id, g.org_id))
                
            db.commit()
            return jsonify({"success": True})

@app.route("/api/students/file-folders/<folder_id>", methods=["PUT", "DELETE"])
@require_student_auth
def manage_student_file_folder(folder_id):
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        data = request.get_json(silent=True)
        req_team = request.args.get('team_id') or (data.get('team_id') if isinstance(data, dict) else None) or request.form.get('team_id')
        team_id = _get_accessible_team_id(db, req_team)
        if not team_id:
            return jsonify({"error": "Student not found"}), 404
            
        cur.execute("SELECT id FROM student_file_folders WHERE id = ? AND team_id = ? AND organization_id = ?", (folder_id, team_id, g.org_id))
        if not cur.fetchone():
            return jsonify({"error": "Folder not found"}), 404

        if request.method == "DELETE":
            cur.execute("UPDATE student_files SET folder_id = NULL WHERE folder_id = ? AND team_id = ? AND organization_id = ?", (folder_id, team_id, g.org_id))
            cur.execute("DELETE FROM student_file_folders WHERE id = ? AND team_id = ? AND organization_id = ?", (folder_id, team_id, g.org_id))
            db.commit()
            return jsonify({"success": True})
            
        if request.method == "PUT":
            name = (data.get("name") or "").strip()
            if not name or len(name) > 80:
                return jsonify({"error": "Folder name is required"}), 400
                
            cur.execute("UPDATE student_file_folders SET name = ? WHERE id = ? AND team_id = ? AND organization_id = ?", (name, folder_id, team_id, g.org_id))
            db.commit()
            return jsonify({"success": True})



# --- PROJECT MANAGEMENT API ---

@app.route("/api/projects/<project_id>/work_packages", methods=["GET"])
@require_student_auth
def get_project_work_packages(project_id):
    team_id = request.args.get("team_id")
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        query = """
            SELECT wp.*
            FROM work_packages wp
            INNER JOIN student_teams t
                ON t.id = wp.team_id
               AND t.project_id = wp.project_id
               AND t.organization_id = wp.organization_id
            WHERE wp.project_id = ? AND wp.organization_id = ?
        """
        params = [project_id, g.org_id]
        if team_id:
            query += " AND wp.team_id = ?"
            params.append(team_id)
        wps = [dict(row) for row in db.execute(query, params).fetchall()]
        return jsonify({"work_packages": wps})

@app.route("/api/projects/<project_id>/work_packages", methods=["POST"])
@require_student_auth
def create_project_work_package(project_id):
    data = request.get_json(silent=True) or {}
    wp_id = str(uuid.uuid4())
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        req_team = request.args.get('team_id') or data.get('team_id') or request.form.get('team_id')
        if getattr(g, 'role', '') in ['teacher', 'admin']:
            student_team_id = req_team
            if not student_team_id:
                return jsonify({"error": "team_id required"}), 400
        else:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
            if not student or not student[0]:
                return jsonify({"error": "Student not assigned to a team"}), 403
            student_team_id = student[0]
            
        db.execute("""
            INSERT INTO work_packages (id, organization_id, project_id, team_id, name, description, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            wp_id, g.org_id, project_id, student_team_id, data.get("name"), data.get("description", ""), datetime.now(timezone.utc).isoformat()
        ))
        db.commit()
    return jsonify({"success": True, "work_package_id": wp_id})

@app.route("/api/projects/<project_id>/activities", methods=["GET"])
@require_student_auth
def get_project_activities(project_id):
    team_id = request.args.get("team_id")
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        query = """
            SELECT a.* FROM activities a
            INNER JOIN work_packages wp
                ON wp.id = a.work_package_id
               AND wp.project_id = a.project_id
               AND wp.organization_id = a.organization_id
            INNER JOIN student_teams t
                ON t.id = wp.team_id
               AND t.project_id = wp.project_id
               AND t.organization_id = wp.organization_id
            WHERE a.project_id = ? AND a.organization_id = ?
        """
        params = [project_id, g.org_id]
        if team_id:
            query += " AND wp.team_id = ?"
            params.append(team_id)
        acts = [dict(row) for row in db.execute(query, params).fetchall()]
        return jsonify({"activities": acts})

@app.route("/api/projects/<project_id>/activities", methods=["POST"])
@require_student_auth
def create_project_activity(project_id):
    data = request.get_json(silent=True) or {}
    act_id = str(uuid.uuid4())
    wp_id = data.get("work_package_id")
    
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        # Verify WP ownership
        cur.execute("SELECT team_id FROM work_packages WHERE id = ? AND project_id = ? AND organization_id = ?", (wp_id, project_id, g.org_id))
        wp = cur.fetchone()
        if not wp:
            return jsonify({"error": "Work package not found"}), 404
            
        if getattr(g, 'role', '') not in ['teacher', 'admin']:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
            if not student:
                return jsonify({"error": "Student not found"}), 404
            if wp[0] != student[0]:
                return jsonify({"error": "Unauthorized to add activity to another team's work package"}), 403
            
        db.execute("""
            INSERT INTO activities (id, organization_id, project_id, work_package_id, name, description, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            act_id, g.org_id, project_id, wp_id, data.get("name"), data.get("description", ""), datetime.now(timezone.utc).isoformat()
        ))
        db.commit()
    return jsonify({"success": True, "activity_id": act_id})




@app.route("/api/projects/<project_id>/work_packages/<wp_id>", methods=["PUT"])
@require_student_auth
def update_project_work_package(project_id, wp_id):
    data = request.get_json(silent=True) or {}
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT team_id FROM work_packages WHERE id = ? AND project_id = ? AND organization_id = ?", (wp_id, project_id, g.org_id))
        wp = cur.fetchone()
        if not wp:
            return jsonify({"error": "Work package not found"}), 404
            
        if getattr(g, 'role', '') not in ['teacher', 'admin']:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
            if not student:
                return jsonify({"error": "Student not found"}), 404
            if wp[0] != student[0]:
                return jsonify({"error": "Unauthorized to edit work package belonging to another team"}), 403
            
        db.execute(
            "UPDATE work_packages SET name = ?, description = ? WHERE id = ? AND project_id = ? AND organization_id = ?",
            (data.get("name"), data.get("description", ""), wp_id, project_id, g.org_id)
        )
        db.commit()
    return jsonify({"success": True})

@app.route("/api/projects/<project_id>/activities/<act_id>", methods=["PUT"])
@require_student_auth
def update_project_activity(project_id, act_id):
    data = request.get_json(silent=True) or {}
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("""
            SELECT wp.team_id 
            FROM activities a 
            JOIN work_packages wp ON a.work_package_id = wp.id 
            WHERE a.id = ? AND a.project_id = ? AND a.organization_id = ? AND wp.organization_id = ?
        """, (act_id, project_id, g.org_id, g.org_id))
        act = cur.fetchone()
        if not act:
            return jsonify({"error": "Activity not found"}), 404
            
        if getattr(g, 'role', '') not in ['teacher', 'admin']:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
            if not student:
                return jsonify({"error": "Student not found"}), 404
            if act[0] != student[0]:
                return jsonify({"error": "Unauthorized to edit activity belonging to another team"}), 403
            
        db.execute(
            "UPDATE activities SET name = ?, description = ? WHERE id = ? AND project_id = ? AND organization_id = ?",
            (data.get("name"), data.get("description", ""), act_id, project_id, g.org_id)
        )
        db.commit()
    return jsonify({"success": True})

@app.route("/api/projects/<project_id>/work_packages/<wp_id>", methods=["DELETE"])
@require_student_auth
def delete_project_work_package(project_id, wp_id):
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT team_id FROM work_packages WHERE id = ? AND project_id = ? AND organization_id = ?", (wp_id, project_id, g.org_id))
        wp = cur.fetchone()
        if not wp:
            return jsonify({"error": "Work package not found"}), 404
            
        if getattr(g, 'role', '') not in ['teacher', 'admin']:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
            if not student:
                return jsonify({"error": "Student not found"}), 404
            if wp[0] != student[0]:
                return jsonify({"error": "Unauthorized to delete work package belonging to another team"}), 403

        # 1. Get all activities for this wp
        cur.execute("SELECT id FROM activities WHERE work_package_id = ? AND organization_id = ?", (wp_id, g.org_id))
        acts = cur.fetchall()
        act_ids = [act[0] for act in acts]

        # 2. Get all tasks under these activities
        task_ids = []
        if act_ids:
            a_placeholders = ','.join(['?'] * len(act_ids))
            cur.execute(f"SELECT id FROM project_tasks WHERE activity_id IN ({a_placeholders}) AND organization_id = ?", (*act_ids, g.org_id))
            task_ids = [row[0] for row in cur.fetchall()]

        # 3. Clean up task dependencies, deliverables, and tasks
        if task_ids:
            t_placeholders = ','.join(['?'] * len(task_ids))
            db.execute(f"DELETE FROM project_dependencies WHERE (from_task_id IN ({t_placeholders}) OR to_task_id IN ({t_placeholders})) AND organization_id = ?", (*task_ids, *task_ids, g.org_id))
            db.execute(f"UPDATE project_deliverables SET task_id = NULL WHERE task_id IN ({t_placeholders}) AND organization_id = ?", (*task_ids, g.org_id))
            db.execute(f"DELETE FROM project_tasks WHERE id IN ({t_placeholders}) AND organization_id = ?", (*task_ids, g.org_id))

        # 4. Clean up any cross-team dependency requests referencing this wp or its activities
        db.execute("DELETE FROM project_dependencies WHERE request_from_wp_id = ? AND organization_id = ?", (wp_id, g.org_id))
        if act_ids:
            a_placeholders = ','.join(['?'] * len(act_ids))
            db.execute(f"DELETE FROM project_dependencies WHERE request_from_act_id IN ({a_placeholders}) AND organization_id = ?", (*act_ids, g.org_id))

        # 5. Delete activities and work package
        db.execute("DELETE FROM activities WHERE work_package_id = ? AND organization_id = ?", (wp_id, g.org_id))
        db.execute("DELETE FROM work_packages WHERE id = ? AND project_id = ? AND organization_id = ?", (wp_id, project_id, g.org_id))
        db.commit()
    return jsonify({"success": True})

@app.route("/api/projects/<project_id>/activities/<act_id>", methods=["DELETE"])
@require_student_auth
def delete_project_activity(project_id, act_id):
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("""
            SELECT wp.team_id 
            FROM activities a 
            JOIN work_packages wp ON a.work_package_id = wp.id 
            WHERE a.id = ? AND a.project_id = ? AND a.organization_id = ? AND wp.organization_id = ?
        """, (act_id, project_id, g.org_id, g.org_id))
        act = cur.fetchone()
        if not act:
            return jsonify({"error": "Activity not found"}), 404
            
        if getattr(g, 'role', '') not in ['teacher', 'admin']:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
            if not student:
                return jsonify({"error": "Student not found"}), 404
            if act[0] != student[0]:
                return jsonify({"error": "Unauthorized to delete activity belonging to another team"}), 403

        # 1. Get all tasks under this activity
        cur.execute("SELECT id FROM project_tasks WHERE activity_id = ? AND organization_id = ?", (act_id, g.org_id))
        tasks = cur.fetchall()
        task_ids = [t[0] for t in tasks]

        # 2. Clean up task dependencies, deliverables, and tasks
        if task_ids:
            t_placeholders = ','.join(['?'] * len(task_ids))
            db.execute(f"DELETE FROM project_dependencies WHERE (from_task_id IN ({t_placeholders}) OR to_task_id IN ({t_placeholders})) AND organization_id = ?", (*task_ids, *task_ids, g.org_id))
            db.execute(f"UPDATE project_deliverables SET task_id = NULL WHERE task_id IN ({t_placeholders}) AND organization_id = ?", (*task_ids, g.org_id))
            db.execute(f"DELETE FROM project_tasks WHERE id IN ({t_placeholders}) AND organization_id = ?", (*task_ids, g.org_id))

        # 3. Clean up any cross-team dependency requests referencing this activity
        db.execute("DELETE FROM project_dependencies WHERE request_from_act_id = ? AND organization_id = ?", (act_id, g.org_id))

        # 4. Delete activity
        db.execute("DELETE FROM activities WHERE id = ? AND project_id = ? AND organization_id = ?", (act_id, project_id, g.org_id))
        db.commit()
    return jsonify({"success": True})

@app.route("/api/projects/<project_id>/tasks", methods=["GET"])
@require_student_auth
def get_project_tasks(project_id):
    team_id = request.args.get("team_id")
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        
        query = "SELECT * FROM project_tasks WHERE project_id = ? AND organization_id = ?"
        params = [project_id, g.org_id]
        team_id = g.project_team_id or team_id
        if team_id:
            query += " AND team_id = ?"
            params.append(team_id)
            
        tasks = [dict(row) for row in db.execute(query, params).fetchall()]
        return jsonify({"tasks": tasks})

@app.route("/api/projects/<project_id>/teams", methods=["GET"])
@require_student_auth
def get_project_teams_student(project_id):
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        query = "SELECT id, name, project_id FROM student_teams WHERE project_id = ? AND organization_id = ?"
        params = [project_id, g.org_id]
        teams = [dict(row) for row in db.execute(query, params).fetchall()]
        return jsonify({"teams": teams})


@app.route("/api/projects/<project_id>/tasks", methods=["POST"])
@require_student_auth
def create_project_task(project_id):
    data = request.get_json(silent=True) or {}
    task_id = str(uuid.uuid4())
    act_id = data.get("activity_id")
    
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT work_packages.team_id FROM activities JOIN work_packages ON activities.work_package_id = work_packages.id AND work_packages.organization_id = activities.organization_id WHERE activities.id = ? AND activities.project_id = ? AND activities.organization_id = ?", (act_id, project_id, g.org_id))
        act = cur.fetchone()
        if not act:
            return jsonify({"error": "Activity not found"}), 404
            
        req_team = request.args.get('team_id') or data.get('team_id') or request.form.get('team_id')
        if getattr(g, 'role', '') in ['teacher', 'admin']:
            student_team_id = req_team or act[0]
        else:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
            if not student or not student[0]:
                return jsonify({"error": "Student not assigned to a team"}), 403
            if act[0] != student[0]:
                return jsonify({"error": "Unauthorized to add task to another team's activity"}), 403
            student_team_id = student[0]
        
        db.execute('''
            INSERT INTO project_tasks (id, organization_id, project_id, team_id, activity_id, name, description, owner_student_id, start_date, end_date, status, priority, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            task_id,
            g.org_id,
            project_id,
            student_team_id,
            act_id,
            data.get("name"),
            data.get("description", ""),
            data.get("owner_student_id"),
            data.get("start_date"),
            data.get("end_date"),
            data.get("status", "Not Started"),
            data.get("priority", "Medium"),
            datetime.now(timezone.utc).isoformat()
        ))
        db.commit()
        
    return jsonify({"success": True, "task_id": task_id})

@app.route("/api/projects/<project_id>/tasks/<task_id>", methods=["PUT"])
@require_student_auth
def update_project_task(project_id, task_id):
    data = request.get_json(silent=True) or {}
    
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT team_id FROM project_tasks WHERE id = ? AND project_id = ? AND organization_id = ?", (task_id, project_id, g.org_id))
        task = cur.fetchone()
        if not task:
            return jsonify({"error": "Task not found"}), 404
            
        if getattr(g, 'role', '') not in ['teacher', 'admin']:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
            if not student:
                return jsonify({"error": "Student not found"}), 404
            if task[0] != student[0]:
                return jsonify({"error": "Unauthorized to edit task belonging to another team"}), 403

        # Handle simple updates
        fields = []
        params = []
        for key in ["name", "description", "owner_student_id", "start_date", "end_date", "status", "priority"]:
            if key in data:
                fields.append(f"{key} = ?")
                params.append(data[key])
                
        if fields:
            params.append(task_id)
            params.append(project_id)
            params.append(g.org_id)
            db.execute(f"UPDATE project_tasks SET {', '.join(fields)} WHERE id = ? AND project_id = ? AND organization_id = ?", params)
            db.commit()
            
    return jsonify({"success": True})

@app.route("/api/projects/<project_id>/tasks/<task_id>", methods=["DELETE"])
@require_student_auth
def delete_project_task(project_id, task_id):
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT team_id FROM project_tasks WHERE id = ? AND project_id = ? AND organization_id = ?", (task_id, project_id, g.org_id))
        task = cur.fetchone()
        if not task:
            return jsonify({"error": "Task not found"}), 404
            
        if getattr(g, 'role', '') not in ['teacher', 'admin']:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
            if not student:
                return jsonify({"error": "Student not found"}), 404
            if task[0] != student[0]:
                return jsonify({"error": "Unauthorized to delete task belonging to another team"}), 403
            
        # Delete dependencies
        db.execute("DELETE FROM project_dependencies WHERE (from_task_id = ? OR to_task_id = ?) AND organization_id = ?", (task_id, task_id, g.org_id))
        
        # Decouple deliverables (don't delete the files themselves)
        db.execute("UPDATE project_deliverables SET task_id = NULL WHERE task_id = ? AND organization_id = ?", (task_id, g.org_id))
        
        # Delete the task
        db.execute("DELETE FROM project_tasks WHERE id = ? AND project_id = ? AND organization_id = ?", (task_id, project_id, g.org_id))
        db.commit()
        
    return jsonify({"success": True})

@app.route("/api/projects/<project_id>/dependencies", methods=["GET"])
@require_student_auth
def get_project_dependencies(project_id):
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        query = """
            SELECT 
                d.*,
                t_from.name AS from_task_name,
                t_from.status AS from_task_status,
                t_from.start_date AS from_task_start_date,
                t_from.end_date AS from_task_end_date,
                t_from.priority AS from_task_priority,
                t_from.team_id AS from_task_team_id,
                team_from.name AS from_team_name,
                t_to.name AS to_task_name,
                t_to.status AS to_task_status,
                t_to.team_id AS to_task_team_id,
                team_to.name AS to_team_name
            FROM project_dependencies d
            LEFT JOIN project_tasks t_from 
                ON t_from.id = d.from_task_id 
                AND t_from.project_id = d.project_id 
                AND t_from.organization_id = d.organization_id
            LEFT JOIN student_teams team_from
                ON team_from.id = COALESCE(t_from.team_id, d.request_from_team_id)
                AND team_from.organization_id = d.organization_id
            LEFT JOIN project_tasks t_to 
                ON t_to.id = d.to_task_id 
                AND t_to.project_id = d.project_id 
                AND t_to.organization_id = d.organization_id
            LEFT JOIN student_teams team_to
                ON team_to.id = COALESCE(
                    t_to.team_id, 
                    CASE WHEN d.to_task_id LIKE 'TEAM_%' THEN SUBSTR(d.to_task_id, 6) ELSE NULL END
                )
                AND team_to.organization_id = d.organization_id
            WHERE d.project_id = ? AND d.organization_id = ?
        """
        deps = [dict(row) for row in db.execute(query, (project_id, g.org_id)).fetchall()]
        return jsonify({"dependencies": deps})

@app.route("/api/projects/<project_id>/dependencies", methods=["POST"])
@require_student_auth
def create_project_dependency(project_id):
    data = request.get_json(silent=True) or {}
    dep_id = str(uuid.uuid4())
    reason = data.get("reason", "")
    what_needed = data.get("request_what_needed", "")
    if not isinstance(reason, str) or len(reason) > 3000 or not isinstance(what_needed, str) or len(what_needed) > 3000:
        return jsonify({"error": "Dependency details are invalid"}), 400
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        req_team = request.args.get('team_id') or (request.get_json(silent=True) or {}).get('team_id') or request.form.get('team_id')
        if getattr(g, 'role', '') in ['teacher', 'admin'] and req_team:
            student = MockRow(req_team)
        else:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
        if not student:
            return jsonify({"error": "Student not found"}), 404
        student_team_id = student[0]

        from_task_id = data.get("from_task_id")
        to_task_id = data.get("to_task_id")
        requested_from_team_id = data.get("request_from_team_id")
        if requested_from_team_id:
            if not cur.execute("SELECT 1 FROM student_teams WHERE id = ? AND project_id = ? AND organization_id = ?", (requested_from_team_id, project_id, g.org_id)).fetchone():
                return jsonify({"error": "Requested team is outside the authorized project"}), 400
        if from_task_id:
            source_task = cur.execute("""
                SELECT team_id FROM project_tasks
                WHERE id = ? AND project_id = ? AND organization_id = ?
            """, (from_task_id, project_id, g.org_id)).fetchone()
            if not source_task or (source_task[0] != student_team_id and source_task[0] != requested_from_team_id):
                return jsonify({"error": "Source task is outside the authorized team"}), 403
        if not to_task_id:
            to_task_id = f"TEAM_{student_team_id}"
        elif str(to_task_id).startswith("TEAM_"):
            target_team_id = str(to_task_id)[5:]
            if not cur.execute("SELECT 1 FROM student_teams WHERE id = ? AND project_id = ? AND organization_id = ?", (target_team_id, project_id, g.org_id)).fetchone():
                return jsonify({"error": "Target team is outside the authorized project"}), 400
        else:
            if not cur.execute("SELECT 1 FROM project_tasks WHERE id = ? AND project_id = ? AND organization_id = ?", (to_task_id, project_id, g.org_id)).fetchone():
                return jsonify({"error": "Target task is outside the authorized project"}), 400

        request_from_wp_id = data.get("request_from_wp_id")
        if request_from_wp_id and not cur.execute("SELECT 1 FROM work_packages WHERE id = ? AND project_id = ? AND organization_id = ?", (request_from_wp_id, project_id, g.org_id)).fetchone():
            return jsonify({"error": "Work package is outside the authorized project"}), 403
        request_from_act_id = data.get("request_from_act_id")
        if request_from_act_id and not cur.execute("""
            SELECT 1 FROM activities a
            JOIN work_packages wp ON wp.id = a.work_package_id AND wp.organization_id = a.organization_id
            WHERE a.id = ? AND a.project_id = ? AND a.organization_id = ?
        """, (request_from_act_id, project_id, g.org_id)).fetchone():
            return jsonify({"error": "Activity is outside the authorized project"}), 403

        status = "Mapped"
        if not from_task_id:
            from_task_id = f"PENDING_{dep_id}"
            status = "Pending"
            
        db.execute('''
            INSERT INTO project_dependencies (
                id, organization_id, project_id, from_task_id, to_task_id, dependency_type, 
                reason, expected_date, created_at, status, request_from_team_id, 
                request_from_wp_id, request_from_act_id, request_what_needed
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            dep_id, g.org_id, project_id, from_task_id, to_task_id,
            data.get("dependency_type", "Finish-to-Start"), data.get("reason", ""),
            data.get("expected_date", ""), datetime.now(timezone.utc).isoformat(),
            status, requested_from_team_id or student_team_id, request_from_wp_id,
            request_from_act_id, what_needed
        ))
        db.commit()
    return jsonify({"success": True, "dependency_id": dep_id})

@app.route("/api/projects/<project_id>/dependencies/<dep_id>/map", methods=["PUT"])
@require_student_auth
def map_project_dependency(project_id, dep_id):
    data = request.get_json(silent=True) or {}
    new_from_task_id = data.get("from_task_id")
    if not new_from_task_id:
        return jsonify({"error": "from_task_id is required"}), 400
        
    with sqlite3.connect(DB_PATH) as db:
        cur = db.cursor()
        cur.execute("SELECT request_from_team_id, status FROM project_dependencies WHERE id = ? AND project_id = ? AND organization_id = ?", (dep_id, project_id, g.org_id))
        dep = cur.fetchone()
        if not dep:
            return jsonify({"error": "Dependency request not found"}), 404
            
        if getattr(g, 'role', '') not in ['teacher', 'admin']:
            cur.execute("SELECT team_id FROM students WHERE id = ? AND organization_id = ?", (g.student_id, g.org_id))
            student = cur.fetchone()
            if not student:
                return jsonify({"error": "Student not found"}), 404
            if dep[0] != student[0]:
                return jsonify({"error": "Unauthorized to map this request"}), 403

        if not cur.execute("SELECT 1 FROM project_tasks WHERE id = ? AND project_id = ? AND organization_id = ? AND team_id = ?", (new_from_task_id, project_id, g.org_id, dep[0])).fetchone():
            return jsonify({"error": "Task is outside the requesting team"}), 403
            
        cur.execute("UPDATE project_dependencies SET from_task_id = ?, status = 'Mapped' WHERE id = ? AND project_id = ? AND organization_id = ?", (new_from_task_id, dep_id, project_id, g.org_id))
        db.commit()
    return jsonify({"success": True, "status": "Mapped"})


@app.route("/api/projects/<project_id>/deliverables", methods=["GET"])
@require_student_auth
def get_project_deliverables(project_id):
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        query = "SELECT * FROM project_deliverables WHERE project_id = ? AND organization_id = ?"
        params = [project_id, g.org_id]
        if g.project_team_id:
            query += " AND team_id = ?"
            params.append(g.project_team_id)
        dels = [dict(row) for row in db.execute(query, params).fetchall()]
        return jsonify({"deliverables": dels})


# --- ADMIN PROJECT MANAGEMENT API ---

@app.route("/api/admin/projects/<project_id>/tasks", methods=["GET"])
@require_admin_auth
def admin_get_project_tasks(project_id):
    team_id = request.args.get("team_id")
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        
        query = "SELECT * FROM project_tasks WHERE project_id = ? AND organization_id = ?"
        params = [project_id, g.org_id]
        if team_id:
            query += " AND team_id = ?"
            params.append(team_id)
            
        tasks = [dict(row) for row in db.execute(query, params).fetchall()]
        return jsonify({"tasks": tasks})

@app.route("/api/admin/projects/<project_id>/dependencies", methods=["GET"])
@require_admin_auth
def admin_get_project_dependencies(project_id):
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        query = """
            SELECT 
                d.*,
                t_from.name AS from_task_name,
                t_from.status AS from_task_status,
                t_from.start_date AS from_task_start_date,
                t_from.end_date AS from_task_end_date,
                t_from.priority AS from_task_priority,
                t_from.team_id AS from_task_team_id,
                team_from.name AS from_team_name,
                t_to.name AS to_task_name,
                t_to.status AS to_task_status,
                t_to.team_id AS to_task_team_id,
                team_to.name AS to_team_name
            FROM project_dependencies d
            LEFT JOIN project_tasks t_from 
                ON t_from.id = d.from_task_id 
                AND t_from.project_id = d.project_id 
                AND t_from.organization_id = d.organization_id
            LEFT JOIN student_teams team_from
                ON team_from.id = COALESCE(t_from.team_id, d.request_from_team_id)
                AND team_from.organization_id = d.organization_id
            LEFT JOIN project_tasks t_to 
                ON t_to.id = d.to_task_id 
                AND t_to.project_id = d.project_id 
                AND t_to.organization_id = d.organization_id
            LEFT JOIN student_teams team_to
                ON team_to.id = COALESCE(
                    t_to.team_id, 
                    CASE WHEN d.to_task_id LIKE 'TEAM_%' THEN SUBSTR(d.to_task_id, 6) ELSE NULL END
                )
                AND team_to.organization_id = d.organization_id
            WHERE d.project_id = ? AND d.organization_id = ?
        """
        deps = [dict(row) for row in db.execute(query, (project_id, g.org_id)).fetchall()]
        return jsonify({"dependencies": deps})

@app.route("/api/admin/projects/<project_id>/deliverables", methods=["GET"])
@require_admin_auth
def admin_get_project_deliverables(project_id):
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        query = "SELECT * FROM project_deliverables WHERE project_id = ? AND organization_id = ?"
        params = [project_id, g.org_id]
        team_id = request.args.get("team_id")
        if team_id:
            query += " AND team_id = ?"
            params.append(team_id)
        dels = [dict(row) for row in db.execute(query, params).fetchall()]
        return jsonify({"deliverables": dels})

@app.route("/api/projects/<project_id>/deliverables/<deliverable_id>/download", methods=["GET"])
@require_student_auth
def download_project_deliverable(project_id, deliverable_id):
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.cursor()
        cur.execute("SELECT * FROM project_deliverables WHERE id = ? AND project_id = ? AND organization_id = ?", (deliverable_id, project_id, g.org_id))
        deliv = cur.fetchone()
        if not deliv:
            return jsonify({"error": "Deliverable not found"}), 404
        file_id = deliv["file_id"]
        if not file_id:
            return jsonify({"error": "No file attached to this deliverable"}), 404
        cur.execute("SELECT file_path, file_name FROM student_files WHERE id = ? AND organization_id = ?", (file_id, g.org_id))
        f_rec = cur.fetchone()
        if not f_rec:
            cur.execute("SELECT file_path, file_name FROM project_resources WHERE id = ? AND organization_id = ?", (file_id, g.org_id))
            f_rec = cur.fetchone()
        if not f_rec:
            return jsonify({"error": "File not found"}), 404
        return _download_reference(f_rec["file_path"], f_rec["file_name"])

@app.route("/api/admin/projects/<project_id>/deliverables/<deliverable_id>/download", methods=["GET"])
@require_admin_auth
def admin_download_project_deliverable(project_id, deliverable_id):
    return download_project_deliverable(project_id, deliverable_id)

@app.route("/api/stream-ticket", methods=["POST"])
@require_student_auth
def create_stream_ticket():
    data = request.get_json(silent=True) or {}
    requested_team_id = data.get("team_id")
    with sqlite3.connect(DB_PATH) as db:
        team_id = _get_accessible_team_id(db, requested_team_id)
        if not team_id:
            return jsonify({"error": "Team not found or access denied"}), 403
        team = db.execute(
            "SELECT project_id FROM student_teams WHERE id = ? AND organization_id = ?",
            (team_id, g.org_id),
        ).fetchone()
        if not team:
            return jsonify({"error": "Team not found"}), 404

    now = time.time()
    ticket = secrets.token_urlsafe(32)
    with stream_ticket_lock:
        expired_tickets = [key for key, value in stream_tickets.items() if value["expires_at"] <= now]
        for key in expired_tickets:
            del stream_tickets[key]
        stream_tickets[ticket] = {
            "session_id": g.session_id,
            "role": g.role,
            "student_id": g.student_id,
            "organization_id": g.org_id,
            "team_id": team_id,
            "project_id": team[0],
            "expires_at": now + STREAM_TICKET_TTL_SECONDS,
        }
    return jsonify({"ticket": ticket}), 201


@app.route("/api/stream", methods=["GET"])

def stream_events():
    ticket = request.args.get("ticket", "")
    with stream_ticket_lock:
        ticket_data = stream_tickets.pop(ticket, None) if ticket else None
    if not ticket_data or ticket_data["expires_at"] <= time.time():
        return jsonify({"error": "Stream ticket is invalid or expired"}), 401

    session_payload = {
        "sid": ticket_data["session_id"],
        "role": ticket_data["role"],
        "organization_id": ticket_data["organization_id"],
        "sub": ticket_data["student_id"],
    }
    if not _touch_session(session_payload):
        return jsonify({"error": "Session expired"}), 401

    student_id = ticket_data["student_id"]
    org_id = ticket_data["organization_id"]
    client_id = request.args.get('client_id')
    g.org_id = org_id
    g.role = ticket_data["role"]
    g.student_id = student_id
    with sqlite3.connect(DB_PATH) as db:
        team_id = _get_accessible_team_id(db, ticket_data["team_id"])
        if not team_id:
            return jsonify({"error": "Team not found or access denied"}), 403
        team = db.execute(
            "SELECT project_id FROM student_teams WHERE id = ? AND organization_id = ?",
            (team_id, org_id),
        ).fetchone()
        if not team or team[0] != ticket_data["project_id"]:
            return jsonify({"error": "Project access changed"}), 403
        project_id = team[0]


    def event_stream():
        q = queue.Queue(maxsize=100)
        realtime_manager.add_client(q, org_id, project_id, team_id, student_id, client_id)
        try:
            # Send initial ping to establish connection
            yield "data: {\"type\": \"CONNECTED\"}\n\n"
            while True:
                try:
                    message = q.get(timeout=15)
                except queue.Empty:
                    yield ": keep-alive\n\n"
                    continue
                yield f"data: {message}\n\n"
        finally:
            realtime_manager.remove_client(q)
            
    return Response(
        event_stream(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

@app.after_request
def after_request_broadcast(response):
    try:
        if request.method in ["POST", "PUT", "DELETE"] and response.status_code == 200:
            if "/api/projects/" in request.path or "/api/students/" in request.path:
                parts = request.path.split("/")
                if "presign" not in parts:
                    project_id = getattr(g, "broadcast_project_id", None)
                    if not project_id and "projects" in parts:
                        idx = parts.index("projects")
                        if len(parts) > idx + 1:
                            project_id = parts[idx+1]
                    
                    if not project_id and hasattr(g, 'student_id') and hasattr(g, 'org_id'):
                        with sqlite3.connect(DB_PATH) as db:
                            cur = db.cursor()
                            cur.execute("SELECT t.project_id FROM students s JOIN student_teams t ON s.team_id = t.id WHERE s.id = ? AND s.organization_id = ?", (g.student_id, g.org_id))
                            row = cur.fetchone()
                            if row:
                                project_id = row[0]
                    
                    if project_id and hasattr(g, 'org_id'):
                        collection = None
                        for col in ["tasks", "dependencies", "work_packages", "activities", "files", "file-folders"]:
                            if col in parts:
                                collection = col
                                break
                        if collection:
                            client_id = request.headers.get('X-Client-ID')
                            realtime_manager.broadcast(g.org_id, project_id, "COLLECTION_MUTATED", {"collection": collection}, exclude_client_id=client_id)
                            
                            # Generate some intelligent notifications based on the request
                            if collection == "dependencies" and request.method == "POST":
                                realtime_manager.broadcast(g.org_id, project_id, "NOTIFICATION", {"title": "New Dependency Request", "message": "A team has requested a new dependency."}, exclude_client_id=client_id)
                            elif collection == "dependencies" and request.method == "PUT":
                                realtime_manager.broadcast(g.org_id, project_id, "NOTIFICATION", {"title": "Dependency Updated", "message": "A dependency status has been updated."}, exclude_client_id=client_id)
                            elif collection == "files" and request.method == "POST":
                                realtime_manager.broadcast(g.org_id, project_id, "NOTIFICATION", {"title": "Deliverable Uploaded", "message": "A new deliverable was uploaded."}, exclude_client_id=client_id)
    except Exception:
        app.logger.exception("Unable to process realtime broadcast")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), camera=(), microphone=(), payment=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if request.path in ["/admin", "/sundeck-admin"] or request.path.startswith("/api/"):
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    if request.path.startswith("/assets/") or request.path in ["/favicon.ico", "/robots.txt", "/sitemap.xml", "/i18n.js"]:
        response.headers["Cache-Control"] = "public, max-age=86400"
    elif request.path in [
        "/",
        "/legal",
        "/projektplan-generator",
        "/trello-alternative-schule-dsgvo",
        "/projektarbeit-hochschule-schule",
    ]:
        response.headers["Cache-Control"] = "public, max-age=0, must-revalidate"
    elif request.path.startswith("/api/") or response.mimetype == "text/html" or request.path in ["/student-portal", "/teacher-portal", "/admin", "/sundeck-admin"]:
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    if request.is_secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https" or APP_ENV == "production":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.errorhandler(400)
def handle_bad_request(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": getattr(e, "description", "Bad Request")}), 400
    return e


@app.errorhandler(401)
def handle_unauthorized(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": getattr(e, "description", "Unauthorized")}), 401
    return e


@app.errorhandler(403)
def handle_forbidden(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": getattr(e, "description", "Forbidden")}), 403
    return e


@app.errorhandler(404)
def handle_not_found(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Resource not found"}), 404
    return e


@app.errorhandler(413)
def handle_payload_too_large(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Uploaded file exceeds maximum allowed size (2 GB)"}), 413
    return "File too large (maximum 2 GB allowed)", 413


@app.errorhandler(429)
def handle_too_many_requests(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": getattr(e, "description", "Too many requests. Please wait a moment.")}), 429
    return e


@app.errorhandler(500)
def handle_server_error(e):
    app.logger.exception("Internal server error on %s", request.path)
    if request.path.startswith("/api/"):
        return jsonify({"error": "Internal server error"}), 500
    return "Internal Server Error", 500


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5001, debug=False)

