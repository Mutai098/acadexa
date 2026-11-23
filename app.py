import os, base64, json, secrets, re, shutil, hashlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from email.message import EmailMessage
from urllib.parse import quote
from html import escape as html_escape
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, g, jsonify, send_from_directory
import requests
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except ImportError:
    pass
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from werkzeug.exceptions import BadRequest
from cryptography.fernet import Fernet, InvalidToken
from task_catalog import build_country_catalog

try:
    import psycopg
except ImportError:
    psycopg = None

try:
    import pymysql
except ImportError:
    pymysql = None


class HybridRow(dict):
    """Row compatible with the app's name and numeric index access."""
    def __init__(self, columns, values):
        super().__init__(zip(columns, values))
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class ResultAdapter:
    def __init__(self, cursor, returning_id=None):
        self._cursor = cursor
        self._returning_id = returning_id
        self._returning_pending = returning_id is not None
        self.rowcount = getattr(cursor, "rowcount", -1)
        self.lastrowid = getattr(cursor, "lastrowid", None)

    def _row(self, row):
        if row is None:
            return None
        if isinstance(row, dict):
            return HybridRow(list(row.keys()), list(row.values()))
        desc = self._cursor.description or []
        cols = [c[0] if isinstance(c, (tuple, list)) else c.name for c in desc]
        return HybridRow(cols, row)

    def fetchone(self):
        if self._returning_pending:
            self._returning_pending = False
            return HybridRow(["id"], [self._returning_id])
        return self._row(self._cursor.fetchone())

    def fetchall(self):
        if self._returning_pending:
            self._returning_pending = False
            return [HybridRow(["id"], [self._returning_id])]
        return [self._row(row) for row in self._cursor.fetchall()]


class PGConnectionAdapter:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        sql = sql.replace("?", "%s")
        cur = self._conn.execute(sql, params or ())
        return ResultAdapter(cur)

    def commit(self): return self._conn.commit()
    def rollback(self): return self._conn.rollback()
    def close(self): return self._conn.close()


class MySQLConnectionAdapter:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        sql = sql.replace("?", "%s")
        returning = bool(re.search(r"\s+RETURNING\s+id\s*$", sql, re.I))
        if returning:
            sql = re.sub(r"\s+RETURNING\s+id\s*$", "", sql, flags=re.I)
        sql = re.sub(
            r"ON CONFLICT\s*\([^)]*\)\s*DO UPDATE SET\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*EXCLUDED\.([a-zA-Z_][a-zA-Z0-9_]*)",
            lambda m: f"ON DUPLICATE KEY UPDATE {m.group(1)}=VALUES({m.group(2)})", sql, flags=re.I
        )
        cur = self._conn.cursor()
        cur.execute(sql, params or ())
        return ResultAdapter(cur, cur.lastrowid if returning else None)

    def commit(self): return self._conn.commit()
    def rollback(self): return self._conn.rollback()
    def close(self): return self._conn.close()


def pg_connect():
    if not psycopg:
        raise RuntimeError("psycopg is required when DB_BACKEND=postgresql.")
    return PGConnectionAdapter(psycopg.connect(os.environ["DATABASE_URL"]))


def mysql_connect():
    if not pymysql:
        raise RuntimeError("PyMySQL is required when DB_BACKEND=mysql. Run: pip install -r requirements.txt")
    conn = pymysql.connect(
        host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        user=os.environ.get("MYSQL_USER", "root"),
        password=os.environ.get("MYSQL_PASSWORD", ""),
        database=os.environ.get("MYSQL_DATABASE", "acadexa_local"),
        charset="utf8mb4", autocommit=False
    )
    return MySQLConnectionAdapter(conn)


def connect_database():
    backend = os.environ.get("DB_BACKEND", "postgresql").strip().lower()
    if backend in ("mysql", "mariadb"):
        return mysql_connect()
    if backend in ("postgres", "postgresql", ""):
        return pg_connect()
    raise RuntimeError("DB_BACKEND must be mysql or postgresql.")


APP_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(APP_DIR, "uploads")
LEGACY_UPLOAD_DIR = os.path.join(APP_DIR, "static", "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
# Migrate legacy public uploads into a private directory so assignment questions,
# worker submissions and profile images are served only through access-checked routes.
if os.path.isdir(LEGACY_UPLOAD_DIR):
    for legacy_name in os.listdir(LEGACY_UPLOAD_DIR):
        legacy_path=os.path.join(LEGACY_UPLOAD_DIR,legacy_name)
        private_path=os.path.join(UPLOAD_DIR,legacy_name)
        if os.path.isfile(legacy_path):
            if not os.path.exists(private_path):
                shutil.move(legacy_path,private_path)
            else:
                os.remove(legacy_path)
    try:
        os.rmdir(LEGACY_UPLOAD_DIR)
    except OSError:
        pass
ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
DEFAULT_TELEGRAM_CHANNEL_URL = "https://t.me/AcadexaKe"

# Default activation fee used when no administrator override is configured.
ACTIVATION_FEE_KES = 500
def canonical_client_country(value):
    """Normalize common country labels used by older repository records."""
    raw = " ".join(str(value or "").strip().casefold().split())
    aliases = {"usa": "united states", "u.s.a.": "united states", "us": "united states", "uk": "united kingdom", "great britain": "united kingdom"}
    return aliases.get(raw, raw)


def canonical_client_education_level(value):
    """Return one of the three education levels used by every Acadexa client and task."""
    raw = " ".join(str(value or "").strip().casefold().replace("–", "-").replace("’", "'").split())
    if raw in {"secondary / high school", "secondary/high school", "secondary", "secondary school", "high school", "highschool", "senior secondary", "gcse", "a-level", "ncea", "middle school", "intermediate school", "primary school", "elementary school"}:
        return "Secondary / High School"
    if raw in {"college / diploma", "college/diploma", "college", "diploma", "diploma / college", "further education", "vet / tafe", "vocational education", "technical college"}:
        return "College / Diploma"
    if raw in {"undergraduate", "bachelor", "bachelors", "bachelor's", "bachelor degree", "bachelor's degree", "undergraduate degree", "postgraduate", "graduate / master's", "doctoral", "doctorate", "masters", "master's", "master's degree", "phd"}:
        return "Undergraduate"
    return ""


# These are the only selectable levels across client, worker and repository forms.
WORKER_EDUCATION_LEVELS = ["Secondary / High School", "College / Diploma", "Undergraduate"]
ENGLISH_SPEAKING_COUNTRIES = [
    "Australia", "Austria", "Bangladesh", "Belgium", "Canada", "China", "Kenya",
    "Czechia", "Denmark", "Finland", "France", "Germany", "Greece",
    "Hong Kong", "Iceland", "India", "Indonesia", "Ireland", "Italy",
    "Japan", "Malaysia", "Malta", "Nepal", "Netherlands", "New Zealand",
    "Norway", "Pakistan", "Philippines", "Poland", "Portugal", "Romania",
    "Singapore", "South Korea", "Spain", "Sri Lanka", "Sweden", "Switzerland",
    "Taiwan", "Thailand", "United Arab Emirates", "United Kingdom", "United States",
    "Vietnam"
]

def get_activation_fee_kes():
    """Read the admin-configured activation fee, defaulting to KSh 500."""
    try:
        row = db().execute("SELECT setting_value FROM app_settings WHERE setting_key='activation_fee_kes'").fetchone()
        value = int(float(row["setting_value"])) if row else ACTIVATION_FEE_KES
        return value if 1 <= value <= 100000 else ACTIVATION_FEE_KES
    except Exception:
        return ACTIVATION_FEE_KES


def get_usd_kes_rate():
    """Admin-managed display conversion rate; assignment prices remain USD."""
    try:
        row = db().execute("SELECT setting_value FROM app_settings WHERE setting_key='usd_kes_rate'").fetchone()
        value = float(row["setting_value"]) if row else 130.0
        return value if 1 <= value <= 10000 else 130.0
    except Exception:
        return 130.0


def activation_fee_details(country="Kenya", discount=0):
    base_amount = get_activation_fee_kes()
    discount_amount = int(round(base_amount * 0.40)) if discount else 0
    amount = max(0, base_amount - discount_amount)
    return {"code": "KES", "symbol": "KSh", "rate_from_kes": 1.0,
            "amount": amount, "base_amount_kes": base_amount, "standard_amount_kes": base_amount,
            "discount_kes": discount_amount, "discount_percent": 40 if discount else 0}


app = Flask(__name__)

@app.route("/health")
def health():
    return jsonify({"status":"ok","service":"Acadexa"})

@app.route("/.well-known/assetlinks.json")
def assetlinks():
    return send_from_directory(
        os.path.join(app.root_path, "static", ".well-known"),
        "assetlinks.json",
        mimetype="application/json"
    )


app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-before-hosting")
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024  # 20 MB maximum upload size

def db():
    if "db" not in g:
        g.db = connect_database()
    return g.db

@app.teardown_appcontext
def close_db(error=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()

def send_email(to_email, subject, body):
    """Send a transactional email through Brevo's HTTPS API and report actionable failures."""
    api_key = os.environ.get("BREVO_API_KEY", "").strip()
    sender = os.environ.get("BREVO_SENDER_EMAIL", "").strip()
    sender_name = os.environ.get("BREVO_SENDER_NAME", "Acadexa").strip() or "Acadexa"
    reply_to = os.environ.get("BREVO_REPLY_TO_EMAIL", "").strip()
    recipient = (to_email or "").strip()
    subject = (subject or "Acadexa notification").strip()
    body = str(body or "")

    missing = [name for name, value in (("BREVO_API_KEY", api_key),
        ("BREVO_SENDER_EMAIL", sender), ("recipient email", recipient)) if not value]
    if missing:
        detail = "Missing email configuration: " + ", ".join(missing)
        app.logger.error("Brevo email not sent: %s", detail)
        return False, detail + ". Set these values in the project's .env file and restart Acadexa."
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", recipient):
        app.logger.error("Brevo email not sent: invalid recipient address %r", recipient)
        return False, "The recipient email address is invalid. Update the worker's email address and try again."

    # Send both HTML and plain-text alternatives. This improves compatibility
    # with common inboxes while retaining a readable message if HTML is disabled.
    safe_body = html_escape(body)
    html_body = ("<!doctype html><html><body style='margin:0;padding:28px;background:#f3f7f7;"
        "font-family:Arial,Helvetica,sans-serif;color:#183344'><div style='max-width:620px;margin:auto;"
        "background:#fff;border:1px solid #dce8e7;border-radius:14px;overflow:hidden'>"
        "<div style='padding:20px 26px;background:#123b50;color:#fff;font-size:20px;font-weight:700'>Acadexa</div>"
        "<div style='padding:26px;line-height:1.7;font-size:14px;white-space:pre-wrap'>" +
        safe_body.replace("\n", "<br>") +
        "</div><div style='padding:15px 26px;background:#f7faf9;color:#71868b;font-size:11px'>"
        "This is an automated message from Acadexa. Please do not share verification codes.</div>"
        "</div></body></html>")
    payload = {
        "sender": {"name": sender_name, "email": sender},
        "to": [{"email": recipient}],
        "subject": subject,
        "textContent": body,
        "htmlContent": html_body,
    }
    if reply_to:
        payload["replyTo"] = {"email": reply_to}
    try:
        response = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"accept": "application/json", "api-key": api_key, "content-type": "application/json"},
            json=payload, timeout=(10, 30)
        )
        if response.ok:
            try:
                response_data = response.json() if response.content else {}
            except (ValueError, AttributeError):
                response_data = {}
            message_id = response_data.get("messageId") if isinstance(response_data, dict) else None
            app.logger.info("Brevo accepted email for %s (HTTP %s, messageId=%s)",
                recipient, response.status_code, message_id or "not supplied")
            return True, "Brevo accepted the email for delivery." + (f" Message ID: {message_id}." if message_id else "")

        try:
            error_data = response.json()
            detail = json.dumps(error_data, ensure_ascii=False)[:1500]
        except (ValueError, AttributeError):
            detail = (getattr(response, "text", "") or "No response body was available.")[:1500]
        app.logger.error("Brevo API rejected email to %s (HTTP %s): %s",
            recipient, response.status_code, detail)
        return False, (f"Brevo rejected the email (HTTP {response.status_code}). "
            "Check the admin email test page and VS Code terminal for the exact reason.")
    except requests.RequestException as exc:
        app.logger.exception("Brevo API request failed while emailing %s (%s)", recipient, type(exc).__name__)
        return False, ("Acadexa could not connect to Brevo. Check your internet connection, "
            "Windows firewall and Brevo API availability, then retry.")
    except Exception as exc:
        app.logger.exception("Unexpected email error for %s (%s)", recipient, type(exc).__name__)
        return False, "An unexpected email error occurred. Check the VS Code terminal for details."

def is_verified_paying_client(client_email):
    """Only mark a client as paying when a saved paid account/payment record exists."""
    if not (client_email or "").strip():
        return False
    try:
        row=db().execute("""SELECT u.id FROM users u WHERE u.role='client' AND lower(u.email)=lower(?)
            AND (lower(COALESCE(u.payment_status,''))='paid' OR EXISTS
                (SELECT 1 FROM payments p WHERE p.user_id=u.id AND lower(COALESCE(p.status,''))='paid')) LIMIT 1""",
            (client_email,)).fetchone()
        return bool(row)
    except Exception:
        return False

def build_client_allocation_email(worker_name, client_name, country, institution, payment_deadlines,
                                  task_count, first_task, tasks_url, locked=False):
    """Build a concise client-voiced allocation message; Acadexa remains the delivery service."""
    location=", ".join(part.strip() for part in (institution or "",country or "") if part and part.strip())
    from_line=f"I’m {client_name}"+(f" from {location}" if location else "")+"."
    greeting=(f"Congratulations, {worker_name}! You’ve received your first task."
              if first_task else f"Hello {worker_name},\n\nI’ve sent you {task_count} new task(s).")
    payment_lines=[]
    for amount, deadline_value in payment_deadlines:
        try:
            if isinstance(deadline_value, datetime):
                readable=deadline_value.strftime("%d %b %Y, %I:%M %p")
            else:
                readable=datetime.fromisoformat(str(deadline_value)).strftime("%d %b %Y, %I:%M %p")
        except (TypeError,ValueError):
            readable=str(deadline_value or "To be confirmed")
        payment_lines.append(f"Payment: ${float(amount or 0):.2f} USD · Deadline: {readable}")
    locked_line=("\n\nYour Acadexa account is temporarily locked. You can begin once access is restored." if locked else "")
    body=(f"{greeting}\n\n{from_line} I’ve shared your task(s) with you through Acadexa.\n\n"
          +"\n".join(payment_lines)+locked_line
          +f"\n\nOpen My Tasks to view the questions and submit your work:\n{tasks_url}\n\nBest regards,\n{client_name}")
    subject=(f"A task from {client_name}" if int(task_count or 1)==1 else f"New tasks from {client_name}")
    return subject,body

def init_db():
    conn = connect_database()
    backend = os.environ.get("DB_BACKEND", "postgresql").strip().lower()
    if backend in ("mysql", "mariadb"):
        # Translate the existing schema to MySQL-compatible DDL. All application
        # tables use InnoDB so foreign keys and transactions behave normally.
        mysql_schema = r"""
        CREATE TABLE IF NOT EXISTS app_settings (setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users (
          id SERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL,
          full_name TEXT NOT NULL, phone TEXT DEFAULT '', country TEXT DEFAULT '', bio TEXT DEFAULT '', hourly_rate DOUBLE PRECISION DEFAULT 0,
          is_active INTEGER DEFAULT 0, is_approved INTEGER DEFAULT 0, payment_status TEXT DEFAULT 'unpaid', mpesa_reference TEXT DEFAULT '', created_at TEXT NOT NULL,
          timezone TEXT DEFAULT 'Africa/Nairobi', learning_level TEXT DEFAULT '', teaching_language TEXT DEFAULT 'English', lesson_format TEXT DEFAULT 'Online (Zoom/Google Meet)',
          hours_per_day DOUBLE PRECISION DEFAULT 1, days_per_week TEXT DEFAULT '', preferred_schedule TEXT DEFAULT '', start_date TEXT DEFAULT '', special_requirements TEXT DEFAULT '',
          profile_photo TEXT DEFAULT '', admin_notes TEXT DEFAULT '', profile_confirmed INTEGER DEFAULT 0, profile_draft INTEGER DEFAULT 1, referral_code TEXT DEFAULT '', referred_by INTEGER,
          promo_discount INTEGER NOT NULL DEFAULT 0, last_login_signature TEXT DEFAULT '', last_login_at TEXT DEFAULT '', admin_security_question TEXT DEFAULT '', admin_security_answer_hash TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS applications (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), client_id INTEGER NOT NULL REFERENCES users(id), message TEXT DEFAULT '', status TEXT DEFAULT 'pending',
          created_at TEXT NOT NULL, experience TEXT DEFAULT '', approach TEXT DEFAULT '', availability TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS sessions (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), client_id INTEGER NOT NULL REFERENCES users(id), application_id INTEGER REFERENCES applications(id),
          status TEXT DEFAULT 'proposed', start_date TEXT, end_date TEXT, agreed_hours DOUBLE PRECISION DEFAULT 0, amount_due DOUBLE PRECISION DEFAULT 0, tutor_paid INTEGER DEFAULT 0,
          refund_amount DOUBLE PRECISION DEFAULT 0, cancellation_reason TEXT DEFAULT '', created_at TEXT NOT NULL, room_name TEXT DEFAULT '', actual_start TEXT DEFAULT '', actual_end TEXT DEFAULT '',
          tracked_minutes INTEGER DEFAULT 0, session_code TEXT DEFAULT '', invitations_sent INTEGER DEFAULT 0, email_sent_at TEXT DEFAULT '', tutor_last_seen TEXT DEFAULT '', client_last_seen TEXT DEFAULT '', room_started_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS withdrawals (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), amount DOUBLE PRECISION NOT NULL, hours_claimed DOUBLE PRECISION NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending',
          payment_details TEXT DEFAULT '', admin_note TEXT DEFAULT '', created_at TEXT DEFAULT '', processed_at TEXT DEFAULT '', cashout_code_hash TEXT DEFAULT '', cashout_code_expires TEXT DEFAULT '', cashout_code_sent_at TEXT DEFAULT '', cashout_attempts INTEGER NOT NULL DEFAULT 0,
          verified_at TEXT DEFAULT '', kes_amount DOUBLE PRECISION DEFAULT 0, exchange_rate DOUBLE PRECISION DEFAULT 130, cooldown_until TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS tutor_balance_adjustments (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), amount DOUBLE PRECISION NOT NULL, note TEXT DEFAULT '', admin_username TEXT DEFAULT '', created_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS lesson_earning_records (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), client_id INTEGER NOT NULL REFERENCES users(id), lesson_date TEXT NOT NULL, duration_minutes INTEGER NOT NULL DEFAULT 0,
          hours_taught DOUBLE PRECISION NOT NULL DEFAULT 0, hourly_rate DOUBLE PRECISION NOT NULL DEFAULT 0, amount DOUBLE PRECISION NOT NULL DEFAULT 0, note TEXT DEFAULT '', created_by TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS password_resets (
          id SERIAL PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), token_hash TEXT NOT NULL, expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS messages (
          id SERIAL PRIMARY KEY, sender_id INTEGER NOT NULL REFERENCES users(id), recipient_id INTEGER NOT NULL REFERENCES users(id), session_id INTEGER REFERENCES sessions(id), body TEXT NOT NULL, created_at TEXT NOT NULL, read_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS payments (
          id SERIAL PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), amount DOUBLE PRECISION NOT NULL, payment_type TEXT NOT NULL, status TEXT DEFAULT 'pending', reference TEXT DEFAULT '', notes TEXT DEFAULT '',
          payment_method TEXT DEFAULT '', created_at TEXT NOT NULL, currency TEXT DEFAULT 'KES', base_amount_kes DOUBLE PRECISION DEFAULT 500, exchange_rate DOUBLE PRECISION DEFAULT 1, mpesa_transaction_code TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS assignments (
          id SERIAL PRIMARY KEY, title TEXT NOT NULL, description TEXT DEFAULT '', country TEXT NOT NULL, education_level TEXT NOT NULL,
          subject TEXT NOT NULL, client_name TEXT NOT NULL, client_email TEXT NOT NULL, client_reference TEXT DEFAULT '',
          client_price DOUBLE PRECISION NOT NULL DEFAULT 0, worker_price DOUBLE PRECISION NOT NULL DEFAULT 0,
          client_id INTEGER DEFAULT NULL, deadline TEXT DEFAULT '', attachment_path TEXT DEFAULT '', questions_json TEXT DEFAULT '[]', is_open INTEGER NOT NULL DEFAULT 0,
          created_by TEXT DEFAULT '', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS assignment_claims (
          id SERIAL PRIMARY KEY, assignment_id INTEGER NOT NULL REFERENCES assignments(id), worker_id INTEGER NOT NULL REFERENCES users(id),
          status TEXT NOT NULL DEFAULT 'claimed', claimed_at TEXT NOT NULL, submitted_at TEXT DEFAULT '', submission_path TEXT DEFAULT '', submission_note TEXT DEFAULT '', answers_json TEXT DEFAULT '{}',
          UNIQUE(assignment_id, worker_id)
        );
        CREATE TABLE IF NOT EXISTS assignment_earnings (
          id SERIAL PRIMARY KEY, assignment_id INTEGER NOT NULL REFERENCES assignments(id), worker_id INTEGER NOT NULL REFERENCES users(id),
          amount DOUBLE PRECISION NOT NULL, status TEXT NOT NULL DEFAULT 'pending', billed_at TEXT NOT NULL DEFAULT '', available_at TEXT DEFAULT '',
          UNIQUE(assignment_id, worker_id)
        );
        CREATE TABLE IF NOT EXISTS whatsapp_activation_codes (
          user_id INTEGER PRIMARY KEY REFERENCES users(id), email_code_hash TEXT DEFAULT '', email_code_expires TEXT DEFAULT '',
          email_verified_at TEXT DEFAULT '', admin_code_hash TEXT DEFAULT '', admin_code_fingerprint TEXT DEFAULT '', admin_code_expires TEXT DEFAULT '',
          admin_code_issued_at TEXT DEFAULT '', used_at TEXT DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS worker_education_levels (
          id SERIAL PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES users(id), education_level TEXT NOT NULL,
          UNIQUE(worker_id, education_level)
        );
        CREATE TABLE IF NOT EXISTS assignment_saves (
          id SERIAL PRIMARY KEY, assignment_id INTEGER NOT NULL REFERENCES assignments(id), worker_id INTEGER NOT NULL REFERENCES users(id),
          created_at TEXT NOT NULL, UNIQUE(assignment_id, worker_id)
        );
        CREATE TABLE IF NOT EXISTS worker_assignment_feed (
          id SERIAL PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES users(id), assignment_id INTEGER NOT NULL REFERENCES assignments(id),
          shown_at TEXT NOT NULL, UNIQUE(worker_id, assignment_id)
        );
        CREATE TABLE IF NOT EXISTS notifications (
          id SERIAL PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES users(id), event_key TEXT NOT NULL,
          title TEXT NOT NULL, body TEXT DEFAULT '', target_url TEXT DEFAULT '', is_read INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL, UNIQUE(worker_id, event_key)
        );
        CREATE TABLE IF NOT EXISTS clients (
          id SERIAL PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE, country TEXT DEFAULT '', phone TEXT DEFAULT '',
          arrangement_amount DOUBLE PRECISION DEFAULT 0, notes TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS assignment_email_events (
          id SERIAL PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
        );
        ALTER TABLE users ADD COLUMN IF NOT EXISTS whatsapp_verified INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS whatsapp_verified_at TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS whatsapp_admin_note TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS whatsapp_membership_confirmed INTEGER NOT NULL DEFAULT 0;
        CREATE INDEX IF NOT EXISTS idx_assignments_open ON assignments(is_open,created_at);
        CREATE INDEX IF NOT EXISTS idx_assignment_claims_worker ON assignment_claims(worker_id,status);
        CREATE INDEX IF NOT EXISTS idx_assignment_earnings_worker_status ON assignment_earnings(worker_id,status);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_referral_code ON users(referral_code) WHERE referral_code <> '';
        """
        mysql_schema = re.sub(r"\bid\s+SERIAL\s+PRIMARY\s+KEY", "id INT AUTO_INCREMENT PRIMARY KEY", mysql_schema, flags=re.I)
        mysql_schema = re.sub(r"\bDOUBLE PRECISION\b", "DOUBLE", mysql_schema, flags=re.I)
        mysql_schema = mysql_schema.replace("setting_key TEXT PRIMARY KEY", "setting_key VARCHAR(191) PRIMARY KEY")
        mysql_schema = mysql_schema.replace("username TEXT UNIQUE NOT NULL", "username VARCHAR(191) UNIQUE NOT NULL")
        mysql_schema = mysql_schema.replace("email TEXT UNIQUE NOT NULL", "email VARCHAR(191) UNIQUE NOT NULL")
        mysql_schema = mysql_schema.replace("name TEXT NOT NULL, email TEXT NOT NULL UNIQUE", "name TEXT NOT NULL, email VARCHAR(191) NOT NULL UNIQUE")
        mysql_schema = mysql_schema.replace("event_key TEXT NOT NULL", "event_key VARCHAR(191) NOT NULL")
        mysql_schema = mysql_schema.replace("education_level TEXT NOT NULL,\n          UNIQUE(worker_id, education_level)", "education_level VARCHAR(191) NOT NULL,\n          UNIQUE(worker_id, education_level)")
        mysql_schema = re.sub(r"\bcreated_at TEXT\b", "created_at VARCHAR(40)", mysql_schema, flags=re.I)
        mysql_schema = re.sub(r"\bstatus TEXT\b", "status VARCHAR(40)", mysql_schema, flags=re.I)
        # The referral-code index is partial in PostgreSQL. The application
        # already checks generated codes before insert; skip that partial index.
        mysql_schema = re.sub(r"CREATE UNIQUE INDEX IF NOT EXISTS idx_users_referral_code[^;]*;", "", mysql_schema, flags=re.I)
        # MySQL/MariaDB versions bundled with XAMPP differ on IF NOT EXISTS for
        # ALTER TABLE, so add these columns after checking INFORMATION_SCHEMA.
        mysql_schema = re.sub(r"ALTER TABLE users ADD COLUMN IF NOT EXISTS [^;]+;", "", mysql_schema, flags=re.I)
        mysql_schema = re.sub(r"CREATE INDEX IF NOT EXISTS ", "CREATE INDEX ", mysql_schema, flags=re.I)
        mysql_schema = mysql_schema.replace("CREATE TABLE IF NOT EXISTS", "CREATE TABLE IF NOT EXISTS")
        for statement in mysql_schema.split(";"):
            statement = statement.strip()
            if not statement:
                continue
            try:
                conn.execute(statement)
            except Exception as exc:
                # Indexes may already exist after the first application start.
                if statement.upper().startswith("CREATE INDEX") and ("Duplicate key name" in str(exc) or "already exists" in str(exc).lower()):
                    continue
                raise
        required_columns = {
            "whatsapp_verified": "INTEGER NOT NULL DEFAULT 0",
            "whatsapp_verified_at": "TEXT DEFAULT ''",
            "whatsapp_admin_note": "TEXT DEFAULT ''",
            "whatsapp_membership_confirmed": "INTEGER NOT NULL DEFAULT 0",
        }
        for column, definition in required_columns.items():
            exists = conn.execute(
                "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='users' AND COLUMN_NAME=?",
                (column,)
            ).fetchone()[0]
            if not exists:
                conn.execute(f"ALTER TABLE users ADD COLUMN {column} {definition}")
        withdrawal_column_exists = conn.execute(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='withdrawals' AND COLUMN_NAME='cashout_code_sent_at'"
        ).fetchone()[0]
        if not withdrawal_column_exists:
            conn.execute("ALTER TABLE withdrawals ADD COLUMN cashout_code_sent_at VARCHAR(40) DEFAULT ''")
        withdrawal_attempts_exists = conn.execute(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='withdrawals' AND COLUMN_NAME='cashout_attempts'"
        ).fetchone()[0]
        if not withdrawal_attempts_exists:
            conn.execute("ALTER TABLE withdrawals ADD COLUMN cashout_attempts INT NOT NULL DEFAULT 0")
        assignment_client_column_exists = conn.execute(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='assignments' AND COLUMN_NAME='client_id'"
        ).fetchone()[0]
        if not assignment_client_column_exists:
            conn.execute("ALTER TABLE assignments ADD COLUMN client_id INT NULL")
        for table, column, definition in (("assignments", "questions_json", "TEXT"), ("assignment_claims", "answers_json", "TEXT")):
            exists = conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND COLUMN_NAME=?", (table, column)).fetchone()[0]
            if not exists:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition} DEFAULT '{{}}'" if column == "answers_json" else f"ALTER TABLE {table} ADD COLUMN {column} {definition} DEFAULT '[]'")
    else:
        conn.execute(r"""
        CREATE TABLE IF NOT EXISTS app_settings (setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users (
          id SERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL,
          full_name TEXT NOT NULL, phone TEXT DEFAULT '', country TEXT DEFAULT '', bio TEXT DEFAULT '', hourly_rate DOUBLE PRECISION DEFAULT 0,
          is_active INTEGER DEFAULT 0, is_approved INTEGER DEFAULT 0, payment_status TEXT DEFAULT 'unpaid', mpesa_reference TEXT DEFAULT '', created_at TEXT NOT NULL,
          timezone TEXT DEFAULT 'Africa/Nairobi', learning_level TEXT DEFAULT '', teaching_language TEXT DEFAULT 'English', lesson_format TEXT DEFAULT 'Online (Zoom/Google Meet)',
          hours_per_day DOUBLE PRECISION DEFAULT 1, days_per_week TEXT DEFAULT '', preferred_schedule TEXT DEFAULT '', start_date TEXT DEFAULT '', special_requirements TEXT DEFAULT '',
          profile_photo TEXT DEFAULT '', admin_notes TEXT DEFAULT '', profile_confirmed INTEGER DEFAULT 0, profile_draft INTEGER DEFAULT 1, referral_code TEXT DEFAULT '', referred_by INTEGER,
          promo_discount INTEGER NOT NULL DEFAULT 0, last_login_signature TEXT DEFAULT '', last_login_at TEXT DEFAULT '', admin_security_question TEXT DEFAULT '', admin_security_answer_hash TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS applications (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), client_id INTEGER NOT NULL REFERENCES users(id), message TEXT DEFAULT '', status TEXT DEFAULT 'pending',
          created_at TEXT NOT NULL, experience TEXT DEFAULT '', approach TEXT DEFAULT '', availability TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS sessions (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), client_id INTEGER NOT NULL REFERENCES users(id), application_id INTEGER REFERENCES applications(id),
          status TEXT DEFAULT 'proposed', start_date TEXT, end_date TEXT, agreed_hours DOUBLE PRECISION DEFAULT 0, amount_due DOUBLE PRECISION DEFAULT 0, tutor_paid INTEGER DEFAULT 0,
          refund_amount DOUBLE PRECISION DEFAULT 0, cancellation_reason TEXT DEFAULT '', created_at TEXT NOT NULL, room_name TEXT DEFAULT '', actual_start TEXT DEFAULT '', actual_end TEXT DEFAULT '',
          tracked_minutes INTEGER DEFAULT 0, session_code TEXT DEFAULT '', invitations_sent INTEGER DEFAULT 0, email_sent_at TEXT DEFAULT '', tutor_last_seen TEXT DEFAULT '', client_last_seen TEXT DEFAULT '', room_started_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS withdrawals (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), amount DOUBLE PRECISION NOT NULL, hours_claimed DOUBLE PRECISION NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending',
          payment_details TEXT DEFAULT '', admin_note TEXT DEFAULT '', created_at TEXT DEFAULT '', processed_at TEXT DEFAULT '', cashout_code_hash TEXT DEFAULT '', cashout_code_expires TEXT DEFAULT '', cashout_code_sent_at TEXT DEFAULT '', cashout_attempts INTEGER NOT NULL DEFAULT 0,
          verified_at TEXT DEFAULT '', kes_amount DOUBLE PRECISION DEFAULT 0, exchange_rate DOUBLE PRECISION DEFAULT 130, cooldown_until TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS tutor_balance_adjustments (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), amount DOUBLE PRECISION NOT NULL, note TEXT DEFAULT '', admin_username TEXT DEFAULT '', created_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS lesson_earning_records (
          id SERIAL PRIMARY KEY, tutor_id INTEGER NOT NULL REFERENCES users(id), client_id INTEGER NOT NULL REFERENCES users(id), lesson_date TEXT NOT NULL, duration_minutes INTEGER NOT NULL DEFAULT 0,
          hours_taught DOUBLE PRECISION NOT NULL DEFAULT 0, hourly_rate DOUBLE PRECISION NOT NULL DEFAULT 0, amount DOUBLE PRECISION NOT NULL DEFAULT 0, note TEXT DEFAULT '', created_by TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS password_resets (
          id SERIAL PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), token_hash TEXT NOT NULL, expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS messages (
          id SERIAL PRIMARY KEY, sender_id INTEGER NOT NULL REFERENCES users(id), recipient_id INTEGER NOT NULL REFERENCES users(id), session_id INTEGER REFERENCES sessions(id), body TEXT NOT NULL, created_at TEXT NOT NULL, read_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS payments (
          id SERIAL PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), amount DOUBLE PRECISION NOT NULL, payment_type TEXT NOT NULL, status TEXT DEFAULT 'pending', reference TEXT DEFAULT '', notes TEXT DEFAULT '',
          payment_method TEXT DEFAULT '', created_at TEXT NOT NULL, currency TEXT DEFAULT 'KES', base_amount_kes DOUBLE PRECISION DEFAULT 500, exchange_rate DOUBLE PRECISION DEFAULT 1, mpesa_transaction_code TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS assignments (
          id SERIAL PRIMARY KEY, title TEXT NOT NULL, description TEXT DEFAULT '', country TEXT NOT NULL, education_level TEXT NOT NULL,
          subject TEXT NOT NULL, client_name TEXT NOT NULL, client_email TEXT NOT NULL, client_reference TEXT DEFAULT '',
          client_price DOUBLE PRECISION NOT NULL DEFAULT 0, worker_price DOUBLE PRECISION NOT NULL DEFAULT 0,
          client_id INTEGER DEFAULT NULL, deadline TEXT DEFAULT '', attachment_path TEXT DEFAULT '', questions_json TEXT DEFAULT '[]', is_open INTEGER NOT NULL DEFAULT 0,
          created_by TEXT DEFAULT '', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS assignment_claims (
          id SERIAL PRIMARY KEY, assignment_id INTEGER NOT NULL REFERENCES assignments(id), worker_id INTEGER NOT NULL REFERENCES users(id),
          status TEXT NOT NULL DEFAULT 'claimed', claimed_at TEXT NOT NULL, submitted_at TEXT DEFAULT '', submission_path TEXT DEFAULT '', submission_note TEXT DEFAULT '', answers_json TEXT DEFAULT '{}',
          UNIQUE(assignment_id, worker_id)
        );
        CREATE TABLE IF NOT EXISTS assignment_earnings (
          id SERIAL PRIMARY KEY, assignment_id INTEGER NOT NULL REFERENCES assignments(id), worker_id INTEGER NOT NULL REFERENCES users(id),
          amount DOUBLE PRECISION NOT NULL, status TEXT NOT NULL DEFAULT 'pending', billed_at TEXT NOT NULL DEFAULT '', available_at TEXT DEFAULT '',
          UNIQUE(assignment_id, worker_id)
        );
        CREATE TABLE IF NOT EXISTS whatsapp_activation_codes (
          user_id INTEGER PRIMARY KEY REFERENCES users(id), email_code_hash TEXT DEFAULT '', email_code_expires TEXT DEFAULT '',
          email_verified_at TEXT DEFAULT '', admin_code_hash TEXT DEFAULT '', admin_code_fingerprint TEXT DEFAULT '', admin_code_expires TEXT DEFAULT '',
          admin_code_issued_at TEXT DEFAULT '', used_at TEXT DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS worker_education_levels (
          id SERIAL PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES users(id), education_level TEXT NOT NULL,
          UNIQUE(worker_id, education_level)
        );
        CREATE TABLE IF NOT EXISTS assignment_saves (
          id SERIAL PRIMARY KEY, assignment_id INTEGER NOT NULL REFERENCES assignments(id), worker_id INTEGER NOT NULL REFERENCES users(id),
          created_at TEXT NOT NULL, UNIQUE(assignment_id, worker_id)
        );
        CREATE TABLE IF NOT EXISTS worker_assignment_feed (
          id SERIAL PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES users(id), assignment_id INTEGER NOT NULL REFERENCES assignments(id),
          shown_at TEXT NOT NULL, UNIQUE(worker_id, assignment_id)
        );
        CREATE TABLE IF NOT EXISTS notifications (
          id SERIAL PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES users(id), event_key TEXT NOT NULL,
          title TEXT NOT NULL, body TEXT DEFAULT '', target_url TEXT DEFAULT '', is_read INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL, UNIQUE(worker_id, event_key)
        );
        CREATE TABLE IF NOT EXISTS clients (
          id SERIAL PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE, country TEXT DEFAULT '', phone TEXT DEFAULT '',
          arrangement_amount DOUBLE PRECISION DEFAULT 0, notes TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS assignment_email_events (
          id SERIAL PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
        );
        ALTER TABLE users ADD COLUMN IF NOT EXISTS whatsapp_verified INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS whatsapp_verified_at TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS whatsapp_admin_note TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS whatsapp_membership_confirmed INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE withdrawals ADD COLUMN IF NOT EXISTS cashout_code_sent_at TEXT DEFAULT '';
        ALTER TABLE withdrawals ADD COLUMN IF NOT EXISTS cashout_attempts INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE assignments ADD COLUMN IF NOT EXISTS client_id INTEGER REFERENCES clients(id);
        CREATE INDEX IF NOT EXISTS idx_assignments_open ON assignments(is_open,created_at);
        CREATE INDEX IF NOT EXISTS idx_assignment_claims_worker ON assignment_claims(worker_id,status);
        CREATE INDEX IF NOT EXISTS idx_assignment_earnings_worker_status ON assignment_earnings(worker_id,status);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_referral_code ON users(referral_code) WHERE referral_code <> '';
        """)
    # Safe additive assignment geography fields are applied in the cross-backend migration below.
    # Safe additive indexes/migrations for assignment availability and notification feeds.
    # Backfill the separate client directory from existing assignment records.
    # This is additive and safe to run on every startup.
    conn.execute("""INSERT INTO clients(name,email,country,arrangement_amount,created_at,updated_at)
        SELECT MAX(a.client_name),MIN(a.client_email),MAX(a.country),MAX(a.client_price),MIN(a.created_at),MAX(a.created_at)
        FROM assignments a WHERE COALESCE(a.client_email,'')<>'' AND NOT EXISTS
        (SELECT 1 FROM clients c WHERE lower(c.email)=lower(a.client_email))
        GROUP BY lower(a.client_email)""")
    conn.execute("""UPDATE assignments SET client_id=(SELECT c.id FROM clients c
        WHERE lower(c.email)=lower(assignments.client_email) ORDER BY c.id LIMIT 1)
        WHERE client_id IS NULL AND EXISTS (SELECT 1 FROM clients c WHERE lower(c.email)=lower(assignments.client_email))""")
    indexes = [
        ("idx_assignment_saves_worker","assignment_saves","worker_id"),
        ("idx_worker_assignment_feed_worker","worker_assignment_feed","worker_id"),
        ("idx_notifications_worker","notifications","worker_id,is_read"),
        ("idx_worker_levels_worker","worker_education_levels","worker_id"),
    ]
    for index_name,table_name,index_columns in indexes:
        if backend in ("mysql","mariadb"):
            exists=conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND INDEX_NAME=?",
                (table_name,index_name)).fetchone()[0]
            if not exists:
                try:
                    conn.execute(f"CREATE INDEX {index_name} ON {table_name}({index_columns})")
                except Exception as index_error:
                    # TEXT columns can exceed InnoDB's key-size limit on some
                    # MySQL/MariaDB collations. Short prefixes preserve useful
                    # lookup behaviour while staying well below 3072 bytes.
                    compact_columns = index_columns.replace("created_at(40)", "created_at(16)").replace("shown_at(40)", "shown_at(16)")
                    if compact_columns == index_columns:
                        raise
                    conn.execute(f"CREATE INDEX {index_name} ON {table_name}({compact_columns})")
        else:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name}({index_columns})")
    if backend in ("mysql", "mariadb"):
        # Older MySQL installations may predate the worker draft-answer column.
        # CREATE TABLE IF NOT EXISTS does not add columns to an existing table,
        # so explicitly apply this additive migration before the save-progress route uses it.
        for table_name, column_name, column_ddl in (
            ("assignments", "questions_json", "LONGTEXT NULL"),
            ("assignment_claims", "answers_json", "LONGTEXT NULL"),
        ):
            column_exists = conn.execute(
                "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND COLUMN_NAME=?",
                (table_name, column_name),
            ).fetchone()[0]
            if not column_exists:
                conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_ddl}")
    else:
        conn.execute("ALTER TABLE assignments ADD COLUMN IF NOT EXISTS questions_json TEXT DEFAULT '[]'")
        conn.execute("ALTER TABLE assignment_claims ADD COLUMN IF NOT EXISTS answers_json TEXT DEFAULT '{}'")
    # Acadexa assignment lifecycle, archive, billing batch and audit extensions.
    # These are additive migrations: existing users, assignments and balances are retained.
    id_type = "INT AUTO_INCREMENT PRIMARY KEY" if backend in ("mysql", "mariadb") else "SERIAL PRIMARY KEY"
    text_type = "LONGTEXT" if backend in ("mysql", "mariadb") else "TEXT"
    text_nullable = "LONGTEXT NULL" if backend in ("mysql", "mariadb") else "TEXT DEFAULT ''"
    json_nullable = "LONGTEXT NULL" if backend in ("mysql", "mariadb") else "TEXT DEFAULT '{}'"
    extension_tables = [
        f"""CREATE TABLE IF NOT EXISTS assignment_archives (
            id {id_type}, claim_id INTEGER NOT NULL UNIQUE, assignment_id INTEGER NOT NULL,
            assignment_reference VARCHAR(80) NOT NULL, worker_id INTEGER NOT NULL DEFAULT 0, archived_at VARCHAR(40) NOT NULL,
            snapshot_json {text_type} NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS assignment_submission_versions (
            id {id_type}, claim_id INTEGER NOT NULL, version_no INTEGER NOT NULL, worker_id INTEGER NOT NULL,
            assignment_id INTEGER NOT NULL, pdf_path VARCHAR(500) DEFAULT '', docx_path VARCHAR(500) DEFAULT '',
            uploaded_path VARCHAR(500) DEFAULT '', answers_json {json_nullable}, created_at VARCHAR(40) NOT NULL,
            UNIQUE(claim_id, version_no))""",
        f"""CREATE TABLE IF NOT EXISTS billing_batches (
            id {id_type}, batch_ref VARCHAR(100) NOT NULL UNIQUE, admin_id INTEGER NOT NULL,
            created_at VARCHAR(40) NOT NULL, status VARCHAR(40) NOT NULL DEFAULT 'processed',
            assignment_count INTEGER NOT NULL DEFAULT 0, client_count INTEGER NOT NULL DEFAULT 0,
            total_client_amount DOUBLE PRECISION NOT NULL DEFAULT 0, notes {text_nullable})""",
        f"""CREATE TABLE IF NOT EXISTS billing_batch_items (
            id {id_type}, batch_ref VARCHAR(100) NOT NULL, claim_id INTEGER NOT NULL,
            assignment_id INTEGER NOT NULL, worker_id INTEGER NOT NULL, client_email VARCHAR(255) DEFAULT '',
            client_amount DOUBLE PRECISION NOT NULL DEFAULT 0, worker_amount DOUBLE PRECISION NOT NULL DEFAULT 0,
            status VARCHAR(40) NOT NULL, rejection_reason {text_nullable}, created_at VARCHAR(40) NOT NULL,
            UNIQUE(batch_ref, claim_id))""",
        f"""CREATE TABLE IF NOT EXISTS client_confirmation_tokens (
            id {id_type}, token_hash VARCHAR(64) NOT NULL UNIQUE, claim_id INTEGER NOT NULL,
            client_email VARCHAR(255) NOT NULL, expires_at VARCHAR(40) NOT NULL,
            used_at VARCHAR(40) DEFAULT '', created_at VARCHAR(40) NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS audit_logs (
            id {id_type}, admin_id INTEGER DEFAULT NULL, admin_username VARCHAR(191) DEFAULT '',
            action VARCHAR(100) NOT NULL, entity_type VARCHAR(80) NOT NULL, entity_id VARCHAR(100) DEFAULT '',
            details {text_nullable}, created_at VARCHAR(40) NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS withdrawal_earning_allocations (
            id {id_type}, withdrawal_id INTEGER NOT NULL, earning_id INTEGER NOT NULL,
            worker_id INTEGER NOT NULL, amount DOUBLE PRECISION NOT NULL, created_at VARCHAR(40) NOT NULL,
            UNIQUE(withdrawal_id, earning_id))""",
        f"""CREATE TABLE IF NOT EXISTS first_withdrawal_waivers (
            id {id_type}, worker_id INTEGER NOT NULL UNIQUE, admin_id INTEGER NOT NULL,
            admin_username VARCHAR(191) DEFAULT '', reason {text_nullable}, created_at VARCHAR(40) NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS worker_assignment_slot_grants (
            id {id_type}, worker_id INTEGER NOT NULL UNIQUE, extra_slots INTEGER NOT NULL DEFAULT 0,
            admin_id INTEGER NOT NULL, admin_username VARCHAR(191) DEFAULT '', updated_at VARCHAR(40) NOT NULL)"""
    ]
    for ddl in extension_tables:
        conn.execute(ddl)
    extension_indexes=[
        ("idx_assignment_archives_assignment","assignment_archives","assignment_id"),
        ("idx_assignment_versions_claim","assignment_submission_versions","claim_id"),
        ("idx_billing_items_claim","billing_batch_items","claim_id"),
        ("idx_billing_items_batch","billing_batch_items","batch_ref"),
        ("idx_earning_allocations_earning","withdrawal_earning_allocations","earning_id"),
        ("idx_audit_logs_created","audit_logs","created_at"),
    ]
    for index_name,table_name,index_column in extension_indexes:
        if backend in ("mysql","mariadb"):
            exists=conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND INDEX_NAME=?",(table_name,index_name)).fetchone()[0]
            if not exists: conn.execute(f"CREATE INDEX {index_name} ON {table_name}({index_column})")
        else:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name}({index_column})")
    # Cross-backend additive column migration.
    column_migrations = {
        "assignments": [("region", "TEXT DEFAULT ''"), ("locality", "TEXT DEFAULT ''"), ("institution", "TEXT DEFAULT ''")],
        "assignment_claims": [("completed_at", "VARCHAR(40) DEFAULT ''")],
        "withdrawals": [
            ("payout_reference", "VARCHAR(191) DEFAULT ''"),
            ("request_reference", "VARCHAR(7) DEFAULT ''"),
            ("payment_method", "VARCHAR(40) DEFAULT ''"),
            ("cashout_resend_count", "INTEGER NOT NULL DEFAULT 1"),
            ("cashout_resend_blocked_until", "VARCHAR(40) DEFAULT ''"),
        ],
        "users": [("payout_method", "VARCHAR(40) DEFAULT ''"), ("payout_details", "TEXT DEFAULT ''")],
        "notifications": [("notification_type", "VARCHAR(40) NOT NULL DEFAULT 'standard'")],
        "whatsapp_activation_codes": [("admin_code_encrypted", "TEXT DEFAULT ''")],
        "assignment_archives": [("worker_id", "INTEGER NOT NULL DEFAULT 0")],
        "assignment_earnings": [("approved_amount", "DOUBLE PRECISION NOT NULL DEFAULT 0")],
        "billing_batch_items": [("billing_reference", "VARCHAR(120) DEFAULT ''")],
    }
    for table_name, columns in column_migrations.items():
        for column_name, definition in columns:
            if backend in ("mysql", "mariadb"):
                exists = conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND COLUMN_NAME=?", (table_name, column_name)).fetchone()[0]
                if not exists:
                    conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")
            else:
                conn.execute(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {column_name} {definition}")
    # Give every withdrawal a stable, unique seven-character request reference.
    # Existing rows are backfilled without changing their history or payout receipt.
    for withdrawal in conn.execute("SELECT id FROM withdrawals WHERE COALESCE(request_reference,'')='' ORDER BY id").fetchall():
        for _ in range(100):
            ref = ''.join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(7))
            if not conn.execute("SELECT id FROM withdrawals WHERE request_reference=? LIMIT 1", (ref,)).fetchone():
                conn.execute("UPDATE withdrawals SET request_reference=? WHERE id=?", (ref, withdrawal["id"]))
                break
        else:
            raise RuntimeError("Could not allocate a unique withdrawal request reference")
    if backend in ("mysql", "mariadb"):
        exists = conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='withdrawals' AND INDEX_NAME='uq_withdrawal_request_reference'").fetchone()[0]
        if not exists:
            conn.execute("CREATE UNIQUE INDEX uq_withdrawal_request_reference ON withdrawals(request_reference)")
    else:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_withdrawal_request_reference ON withdrawals(request_reference)")
    # Acadexa client-to-worker task workflow, permanent identities, premium levels,
    # loyalty/star records and reminder tracking. All changes are additive.
    identity_columns = {
        "users": [
            ("worker_id", "VARCHAR(16) DEFAULT ''"),
            ("premium_level", "INTEGER NOT NULL DEFAULT 0"),
            ("loyalty_points", "INTEGER NOT NULL DEFAULT 12"),
            ("star_rating", "INTEGER NOT NULL DEFAULT 3"),
            ("selected_education_level", "VARCHAR(120) DEFAULT ''"),
            ("proxy_active", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "clients": [("public_id", "VARCHAR(32) DEFAULT ''"), ("state", "VARCHAR(120) DEFAULT ''"), ("institution", "VARCHAR(240) DEFAULT ''"), ("education_level", "VARCHAR(120) DEFAULT ''"), ("is_active", "INTEGER NOT NULL DEFAULT 1")],
        "assignments": [("question_file_path", "VARCHAR(500) DEFAULT ''"), ("assigned_level", "INTEGER NOT NULL DEFAULT 0")],
        "assignment_claims": [
            ("assigned_at", "VARCHAR(40) DEFAULT ''"),
            ("started_at", "VARCHAR(40) DEFAULT ''"),
            ("deadline_reminder_one_sent_at", "VARCHAR(40) DEFAULT ''"),
            ("deadline_reminder_two_sent_at", "VARCHAR(40) DEFAULT ''"),
            ("late_points_deducted", "INTEGER NOT NULL DEFAULT 0"),
        ],
    }
    for table_name, columns in identity_columns.items():
        for column_name, definition in columns:
            if backend in ("mysql", "mariadb"):
                exists = conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND COLUMN_NAME=?", (table_name, column_name)).fetchone()[0]
                if not exists:
                    conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")
            else:
                conn.execute(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {column_name} {definition}")
    extension_tables_v2 = [
        f"""CREATE TABLE IF NOT EXISTS worker_level_codes (
            id {id_type}, code_hash VARCHAR(255) NOT NULL, level INTEGER NOT NULL,
            worker_id INTEGER DEFAULT NULL, created_by INTEGER DEFAULT NULL,
            created_at VARCHAR(40) NOT NULL, expires_at VARCHAR(40) DEFAULT '',
            used_at VARCHAR(40) DEFAULT '', revoked_at VARCHAR(40) DEFAULT '')""",
        f"""CREATE TABLE IF NOT EXISTS worker_level_history (
            id {id_type}, worker_id INTEGER NOT NULL, from_level INTEGER NOT NULL,
            to_level INTEGER NOT NULL, points_awarded INTEGER NOT NULL DEFAULT 4,
            stars_awarded INTEGER NOT NULL DEFAULT 1, code_id INTEGER DEFAULT NULL,
            created_at VARCHAR(40) NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS worker_loyalty_events (
            id {id_type}, worker_id INTEGER NOT NULL, points_change INTEGER NOT NULL,
            balance_after INTEGER NOT NULL, reason VARCHAR(255) NOT NULL,
            task_claim_id INTEGER DEFAULT NULL, admin_id INTEGER DEFAULT NULL,
            created_at VARCHAR(40) NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS worker_star_reviews (
            id {id_type}, worker_id INTEGER NOT NULL, suggested_stars INTEGER NOT NULL,
            confirmed_stars INTEGER DEFAULT NULL, loyalty_component INTEGER DEFAULT 0,
            punctuality_component INTEGER DEFAULT 0, status VARCHAR(30) NOT NULL DEFAULT 'pending',
            admin_id INTEGER DEFAULT NULL, created_at VARCHAR(40) NOT NULL,
            confirmed_at VARCHAR(40) DEFAULT '')""",
        f"""CREATE TABLE IF NOT EXISTS task_reminder_events (
            id {id_type}, claim_id INTEGER NOT NULL, reminder_stage INTEGER NOT NULL,
            sent_at VARCHAR(40) NOT NULL, UNIQUE(claim_id, reminder_stage))""",
        f"""CREATE TABLE IF NOT EXISTS client_worker_action_log (
            id {id_type}, client_id INTEGER DEFAULT NULL, worker_id INTEGER DEFAULT NULL,
            assignment_id INTEGER DEFAULT NULL, admin_id INTEGER DEFAULT NULL,
            action VARCHAR(100) NOT NULL, details {text_nullable},
            created_at VARCHAR(40) NOT NULL)"""
    ]
    for ddl in extension_tables_v2:
        conn.execute(ddl)
    # Prepared repository and allocation batch workflow. These tables are additive;
    # existing assignment, claim, submission and billing records remain untouched.
    workflow_tables = [
        f"""CREATE TABLE IF NOT EXISTS task_repository (
            id {id_type}, country VARCHAR(120) NOT NULL, institution VARCHAR(240) DEFAULT '', region VARCHAR(160) DEFAULT '',
            education_level VARCHAR(120) NOT NULL, required_premium_level INTEGER NOT NULL DEFAULT 0, subject VARCHAR(160) NOT NULL,
            title VARCHAR(240) NOT NULL, description {text_type} NOT NULL, questions_json {json_nullable},
            attachment_path VARCHAR(500) DEFAULT '', is_active INTEGER NOT NULL DEFAULT 1,
            created_by INTEGER DEFAULT NULL, created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) DEFAULT ''
        )""",
        f"""CREATE TABLE IF NOT EXISTS prepared_assignment_batches (
            id {id_type}, batch_ref VARCHAR(100) NOT NULL UNIQUE, client_id INTEGER NOT NULL,
            admin_id INTEGER NOT NULL, status VARCHAR(30) NOT NULL DEFAULT 'prepared',
            created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) DEFAULT ''
        )""",
        f"""CREATE TABLE IF NOT EXISTS prepared_assignment_items (
            id {id_type}, batch_id INTEGER NOT NULL, repository_task_id INTEGER NOT NULL,
            created_at VARCHAR(40) NOT NULL, UNIQUE(batch_id,repository_task_id)
        )""",
        f"""CREATE TABLE IF NOT EXISTS allocation_batches (
            id {id_type}, batch_ref VARCHAR(100) NOT NULL UNIQUE, prepared_batch_id INTEGER DEFAULT NULL,
            client_id INTEGER NOT NULL, worker_id INTEGER NOT NULL, admin_id INTEGER NOT NULL,
            assignment_count INTEGER NOT NULL DEFAULT 0, total_worker_pay DOUBLE PRECISION NOT NULL DEFAULT 0,
            created_at VARCHAR(40) NOT NULL, notes {text_nullable}
        )""",
        f"""CREATE TABLE IF NOT EXISTS allocation_batch_items (
            id {id_type}, batch_id INTEGER NOT NULL, assignment_id INTEGER NOT NULL UNIQUE,
            worker_price DOUBLE PRECISION NOT NULL, deadline VARCHAR(40) NOT NULL, created_at VARCHAR(40) NOT NULL
        )""",
        f"""CREATE TABLE IF NOT EXISTS client_directory_seed (
            seed_key VARCHAR(80) PRIMARY KEY, seeded_at VARCHAR(40) NOT NULL, client_count INTEGER NOT NULL DEFAULT 0
        )""",
    ]
    for ddl in workflow_tables:
        conn.execute(ddl)
    if backend in ("mysql", "mariadb"):
        region_exists=conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='task_repository' AND COLUMN_NAME='region'").fetchone()[0]
        if not region_exists:
            conn.execute("ALTER TABLE task_repository ADD COLUMN region VARCHAR(160) DEFAULT ''")
        override_exists=conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='prepared_assignment_items' AND COLUMN_NAME='questions_override_json'").fetchone()[0]
        if not override_exists:
            conn.execute("ALTER TABLE prepared_assignment_items ADD COLUMN questions_override_json LONGTEXT NULL")
    else:
        conn.execute("ALTER TABLE task_repository ADD COLUMN IF NOT EXISTS region TEXT DEFAULT ''")
        conn.execute("ALTER TABLE prepared_assignment_items ADD COLUMN IF NOT EXISTS questions_override_json TEXT DEFAULT ''")
    if backend in ("mysql","mariadb"):
        repo_level_exists=conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='task_repository' AND COLUMN_NAME='required_premium_level'").fetchone()[0]
        if not repo_level_exists: conn.execute("ALTER TABLE task_repository ADD COLUMN required_premium_level INTEGER NOT NULL DEFAULT 0")
    else:
        conn.execute("ALTER TABLE task_repository ADD COLUMN IF NOT EXISTS required_premium_level INTEGER NOT NULL DEFAULT 0")
    # Seed the new repository from existing assignment records without deleting or
    # modifying legacy tasks, claims, answer files, submissions or billing history.
    conn.execute("""UPDATE clients SET institution=(SELECT a.institution FROM assignments a WHERE a.client_id=clients.id AND COALESCE(a.institution,'')<>'' ORDER BY a.id DESC LIMIT 1)
        WHERE COALESCE(institution,'')='' AND EXISTS (SELECT 1 FROM assignments a WHERE a.client_id=clients.id AND COALESCE(a.institution,'')<>'')""")
    conn.execute("""UPDATE task_repository SET region=(SELECT a.region FROM assignments a WHERE lower(a.country)=lower(task_repository.country)
        AND lower(COALESCE(a.institution,''))=lower(COALESCE(task_repository.institution,'')) AND COALESCE(a.region,'')<>'' ORDER BY a.id DESC LIMIT 1)
        WHERE COALESCE(region,'')='' AND EXISTS (SELECT 1 FROM assignments a WHERE lower(a.country)=lower(task_repository.country)
        AND lower(COALESCE(a.institution,''))=lower(COALESCE(task_repository.institution,'')) AND COALESCE(a.region,'')<>'')""")
    conn.execute("""INSERT INTO task_repository(country,institution,region,education_level,required_premium_level,subject,title,description,questions_json,attachment_path,is_active,created_by,created_at,updated_at)
        SELECT COALESCE(a.country,''),COALESCE(a.institution,''),COALESCE(a.region,''),COALESCE(a.education_level,''),COALESCE(a.assigned_level,0),COALESCE(a.subject,''),COALESCE(a.title,''),COALESCE(a.description,''),COALESCE(a.questions_json,'[]'),COALESCE(a.attachment_path,''),1,NULL,COALESCE(a.created_at,''),COALESCE(a.created_at,'')
        FROM assignments a WHERE COALESCE(a.country,'')<>'' AND COALESCE(a.education_level,'')<>'' AND COALESCE(a.subject,'')<>'' AND COALESCE(a.title,'')<>''
        AND NOT EXISTS (SELECT 1 FROM task_repository r WHERE lower(r.country)=lower(a.country)
        AND lower(COALESCE(r.institution,''))=lower(COALESCE(a.institution,'')) AND lower(r.education_level)=lower(a.education_level)
        AND lower(r.subject)=lower(a.subject) AND lower(r.title)=lower(a.title))""")
    v2_indexes = [
        ("idx_worker_level_codes_worker", "worker_level_codes", "worker_id,level"),
        ("idx_task_reminder_claim", "task_reminder_events", "claim_id"),
    ]
    for index_name, table_name, index_columns in v2_indexes:
        if backend in ("mysql", "mariadb"):
            exists = conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND INDEX_NAME=?", (table_name, index_name)).fetchone()[0]
            if not exists:
                conn.execute(f"CREATE INDEX {index_name} ON {table_name}({index_columns})")
        else:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name}({index_columns})")
    # Preserve legacy multi-choice history while establishing one current profile choice.
    legacy_choices = conn.execute("SELECT worker_id,MIN(education_level) AS education_level FROM worker_education_levels GROUP BY worker_id").fetchall()
    for choice in legacy_choices:
        conn.execute("UPDATE users SET selected_education_level=? WHERE id=? AND COALESCE(selected_education_level,'')=''",
            (choice["education_level"], choice["worker_id"]))
    # Backfill permanent IDs without altering existing account IDs or relationships.
    client_rows = conn.execute("SELECT id,public_id FROM clients ORDER BY id").fetchall()
    for client_row in client_rows:
        if not (client_row["public_id"] or "").strip():
            conn.execute("UPDATE clients SET public_id=? WHERE id=?", (f"CL-{int(client_row['id']):06d}", client_row["id"]))
    # Versioned client-directory migration: archive only the old generated demo rows,
    # preserve all genuine client records and every assignment/history relationship.
    seed_done=conn.execute("SELECT seed_key FROM client_directory_seed WHERE seed_key='international-client-directory-v2'").fetchone()
    if not seed_done:
        conn.execute("UPDATE clients SET is_active=0 WHERE lower(email) LIKE 'demo.client.%@clients.acadexa.invalid' OR public_id LIKE 'DEMO-CL-%'")
        first_names=["Avery","Jordan","Taylor","Morgan","Cameron","Riley","Parker","Casey","Drew","Quinn","Alex","Jamie","Rowan","Skyler","Reese","Emerson","Hayden","Finley","Sage","Blake","Elliot","Dakota","Harper","Logan","Milan"]
        last_names=["Bennett","Carter","Mitchell","Brooks","Perry","Foster","Reed","Hayes","Morgan","Bailey","Cooper","Ward","Price","Kelly","Ross","Murphy","Bell","Gray","Cook","Rivera","Turner","Collins","Evans","Parker","Hughes"]
        levels=["Secondary / High School","College / Diploma","Undergraduate"]
        geographies=[
            ("USA","US","Florida","FL",1001,["Suncoast State High School","Gulfview College","Florida Atlantic University"]),
            ("USA","US","Texas","TX",1031,["Lone Star High School","Hill Country College","Texas Coastal University"]),
            ("Canada","CA","Ontario","ON",2001,["Maple Ridge Secondary School","Ontario Lakes College","Great Lakes University"]),
            ("Canada","CA","Alberta","AB",2031,["Prairie View High School","Rocky Mountain College","Alberta Western University"]),
            ("United Kingdom","UK","Greater London","LON",3001,["Thameside High School","London Metropolitan College","Greater London University"]),
        ]
        seeded_count=0
        active_non_seeded=int(conn.execute("SELECT COUNT(*) FROM clients WHERE is_active=1").fetchone()[0] or 0)
        seed_target=(max(0,150-active_non_seeded)//30)*30
        for country,code,region,region_code,base_ref,schools in geographies:
            if seeded_count>=seed_target: break
            for local_index in range(30):
                if seeded_count>=seed_target: break
                # Each region has three institutions, with ten students at one
                # education level in each institution. All three levels occur in
                # every region; levels rotate between schools in each region.
                school_idx=local_index//10
                region_number=geographies.index((country,code,region,region_code,base_ref,schools))
                level_idx=(school_idx+region_number)%3
                number=seeded_count+1
                first=first_names[(number*7+local_index)%len(first_names)]
                last=last_names[(number*11+local_index*3)%len(last_names)]
                full_name=f"{first} {last}"
                email=f"student.{code.lower()}.{region_code.lower()}.{local_index+1:02d}@clients.acadexa.invalid"
                ref=f"{code}-{region_code}-{base_ref+local_index:04d}"
                suffix=1
                while conn.execute("SELECT id FROM clients WHERE public_id=?",(ref,)).fetchone():
                    ref=f"{code}-{region_code}-{base_ref+local_index:04d}-{suffix}"
                    suffix+=1
                email_base=email
                email_suffix=1
                while conn.execute("SELECT id FROM clients WHERE lower(email)=lower(?)",(email,)).fetchone():
                    email=email_base.replace("@",f".{email_suffix}@")
                    email_suffix+=1
                phone_prefix={"USA":"+1","Canada":"+1","United Kingdom":"+44"}[country]
                phone=f"{phone_prefix}700{base_ref+local_index:07d}"
                now_seed=datetime.now().isoformat(timespec="seconds")
                conn.execute("""INSERT INTO clients(name,email,country,state,institution,education_level,phone,arrangement_amount,notes,public_id,is_active,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?)""",
                    (full_name,email,country,region,schools[school_idx],levels[level_idx],phone,100.0,
                     "Synthetic Acadexa test profile; replace with verified client details before real billing or communication.",ref,now_seed,now_seed))
                seeded_count+=1
        conn.execute("INSERT INTO client_directory_seed(seed_key,seeded_at,client_count) VALUES(?,?,?)",
            ("international-client-directory-v2",datetime.now().isoformat(timespec="seconds"),seeded_count))
    worker_rows = conn.execute("SELECT id,worker_id FROM users WHERE role='tutor' ORDER BY id").fetchall()
    for worker_row in worker_rows:
        if not (worker_row["worker_id"] or "").strip():
            worker_code = "AC" + f"{int(worker_row['id']) % 100000:05d}"
            duplicate=conn.execute("SELECT id FROM users WHERE worker_id=? AND id<>?",(worker_code,worker_row["id"])).fetchone()
            while duplicate:
                worker_code="".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(2))+f"{secrets.randbelow(100000):05d}"
                duplicate=conn.execute("SELECT id FROM users WHERE worker_id=? AND id<>?",(worker_code,worker_row["id"])).fetchone()
            conn.execute("UPDATE users SET worker_id=? WHERE id=? AND (worker_id IS NULL OR worker_id='')", (worker_code, worker_row["id"]))
    # Repair any historical duplicate/blank references before enforcing uniqueness.
    used_client_refs=set()
    for ref_row in conn.execute("SELECT id,public_id,is_active FROM clients ORDER BY is_active DESC,id").fetchall():
        ref=(ref_row["public_id"] or "").strip()
        if not ref or ref in used_client_refs:
            prefix="CL" if not ref else "ARCH-CL"
            ref=f"{prefix}-{int(ref_row['id']):06d}"
            suffix=1
            while ref in used_client_refs:
                ref=f"{prefix}-{int(ref_row['id']):06d}-{suffix}"
                suffix+=1
            conn.execute("UPDATE clients SET public_id=? WHERE id=?",(ref,ref_row["id"]))
        used_client_refs.add(ref)
    try:
        if backend in ("mysql", "mariadb"):
            public_idx=conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='clients' AND INDEX_NAME='uq_clients_public_id'").fetchone()[0]
            if not public_idx:
                conn.execute("CREATE UNIQUE INDEX uq_clients_public_id ON clients(public_id)")
        else:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_clients_public_id ON clients(public_id)")
    except Exception:
        app.logger.exception("Could not create unique client reference index; client reference generation remains collision-checked")
    conn.execute("UPDATE assignment_earnings SET approved_amount=amount WHERE status='available' AND approved_amount=0")
    old_billing_refs=conn.execute("SELECT id,assignment_id,claim_id FROM billing_batch_items WHERE COALESCE(billing_reference,'')=''").fetchall()
    for old_ref in old_billing_refs:
        conn.execute("UPDATE billing_batch_items SET billing_reference=? WHERE id=?",
            (f"ACX-LEGACY-BILL-{int(old_ref['assignment_id']):06d}-{int(old_ref['claim_id']):06d}",old_ref["id"]))
    # Telegram account linking is independent of the worker contact / payout phone.
    if backend in ("mysql", "mariadb"):
        telegram_columns = {
            "telegram_user_id": "VARCHAR(64) DEFAULT NULL",
            "telegram_username": "VARCHAR(191) DEFAULT ''",
            "telegram_linked_at": "VARCHAR(40) DEFAULT ''",
        }
        for column, definition in telegram_columns.items():
            exists = conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='users' AND COLUMN_NAME=?", (column,)).fetchone()[0]
            if not exists:
                conn.execute(f"ALTER TABLE users ADD COLUMN {column} {definition}")
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_link_tokens (token_hash VARCHAR(64) PRIMARY KEY, user_id INT NOT NULL, expires_at VARCHAR(40) NOT NULL, used_at VARCHAR(40) DEFAULT '', created_at VARCHAR(40) NOT NULL, FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE)")
        idx = conn.execute("SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='users' AND INDEX_NAME='uq_users_telegram_user_id'").fetchone()[0]
        if not idx:
            conn.execute("CREATE UNIQUE INDEX uq_users_telegram_user_id ON users(telegram_user_id)")
    else:
        conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_user_id TEXT")
        conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_username TEXT DEFAULT ''")
        conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_linked_at TEXT DEFAULT ''")
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_link_tokens (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires_at TEXT NOT NULL, used_at TEXT DEFAULT '', created_at TEXT NOT NULL)")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_users_telegram_user_id ON users(telegram_user_id)")
    # Normalize all existing client, repository and task records to the same
    # three education levels. This is additive and preserves IDs and relationships.
    canonical_levels = WORKER_EDUCATION_LEVELS
    client_level_rows = conn.execute("SELECT id,education_level FROM clients ORDER BY id").fetchall()
    missing_client_index = 0
    for client_level_row in client_level_rows:
        normalized = canonical_client_education_level(client_level_row["education_level"])
        if not normalized:
            normalized = canonical_levels[missing_client_index % len(canonical_levels)]
            missing_client_index += 1
        if (client_level_row["education_level"] or "").strip() != normalized:
            conn.execute("UPDATE clients SET education_level=? WHERE id=?", (normalized, client_level_row["id"]))

    for table_name in ("task_repository", "assignments"):
        try:
            level_rows = conn.execute(f"SELECT id,education_level FROM {table_name}").fetchall()
        except Exception:
            level_rows = []
        for level_row in level_rows:
            normalized = canonical_client_education_level(level_row["education_level"]) or "Secondary / High School"
            if (level_row["education_level"] or "").strip() != normalized:
                conn.execute(f"UPDATE {table_name} SET education_level=? WHERE id=?", (normalized, level_row["id"]))

    # Collapse old worker level selections to the same three choices while
    # retaining each worker's valid mapped choices and removing duplicate aliases.
    worker_level_rows = conn.execute("SELECT worker_id,education_level FROM worker_education_levels ORDER BY id").fetchall()
    normalized_worker_levels = {}
    for level_row in worker_level_rows:
        normalized = canonical_client_education_level(level_row["education_level"])
        if normalized:
            normalized_worker_levels.setdefault(level_row["worker_id"], [])
            if normalized not in normalized_worker_levels[level_row["worker_id"]]:
                normalized_worker_levels[level_row["worker_id"]].append(normalized)
    conn.execute("DELETE FROM worker_education_levels")
    for worker_id, choices in normalized_worker_levels.items():
        for choice in choices:
            conn.execute("INSERT INTO worker_education_levels(worker_id,education_level) VALUES(?,?)", (worker_id, choice))
    selected_worker_rows = conn.execute("SELECT id,selected_education_level FROM users WHERE role='tutor'").fetchall()
    for worker_row in selected_worker_rows:
        normalized = canonical_client_education_level(worker_row["selected_education_level"])
        if normalized and (worker_row["selected_education_level"] or "").strip() != normalized:
            conn.execute("UPDATE users SET selected_education_level=? WHERE id=?", (normalized, worker_row["id"]))

    conn.commit()
    conn.close()

def generate_withdrawal_request_reference():
    """Allocate a collision-checked seven-character reference for a withdrawal."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(100):
        candidate = "".join(secrets.choice(alphabet) for _ in range(7))
        if not db().execute("SELECT id FROM withdrawals WHERE request_reference=? LIMIT 1", (candidate,)).fetchone():
            return candidate
    raise RuntimeError("Could not allocate a unique withdrawal request reference")


def generate_worker_id():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    for _ in range(100):
        candidate = "".join(secrets.choice(alphabet) for _ in range(2)) + f"{secrets.randbelow(100000):05d}"
        if not db().execute("SELECT id FROM users WHERE worker_id=?", (candidate,)).fetchone():
            return candidate
    raise RuntimeError("Could not allocate a unique Worker ID")

def ensure_client_public_id(client_id):
    row=db().execute("SELECT id,public_id FROM clients WHERE id=?",(client_id,)).fetchone()
    if not row:
        return ""
    if not (row["public_id"] or "").strip():
        candidate=f"CL-{int(client_id):06d}"
        db().execute("UPDATE clients SET public_id=? WHERE id=? AND (public_id IS NULL OR public_id='')",(candidate,client_id))
        return candidate
    return row["public_id"]

def ensure_worker_identity(user_id):
    row = db().execute("SELECT id,role,worker_id FROM users WHERE id=?", (user_id,)).fetchone()
    if row and row["role"] == "tutor" and not (row["worker_id"] or "").strip():
        candidate = generate_worker_id()
        db().execute("UPDATE users SET worker_id=? WHERE id=? AND (worker_id IS NULL OR worker_id='')", (candidate, user_id))
        db().commit()
        return candidate
    return row["worker_id"] if row else ""

def loyalty_adjustment(worker_id, change, reason, task_claim_id=None, admin_id=None):
    row = db().execute("SELECT loyalty_points FROM users WHERE id=? AND role='tutor'", (worker_id,)).fetchone()
    if not row:
        return 0
    before = max(0, int(row["loyalty_points"] or 0))
    after = max(0, min(100, before + int(change)))
    applied = after - before
    if applied:
        db().execute("UPDATE users SET loyalty_points=? WHERE id=?", (after, worker_id))
        db().execute("""INSERT INTO worker_loyalty_events(worker_id,points_change,balance_after,reason,task_claim_id,admin_id,created_at)
            VALUES(?,?,?,?,?,?,?)""", (worker_id, applied, after, reason, task_claim_id, admin_id, datetime.now().isoformat(timespec="seconds")))
    return after

def current_user():
    """Return a member account. Admin authentication uses its own session key."""
    uid = session.get("user_id")
    if not uid:
        return None
    user = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    # Never allow an admin account to masquerade as a normal member session.
    if not user or user["role"] == "admin":
        return None
    if user["role"] == "tutor" and not (user["worker_id"] or "").strip():
        ensure_worker_identity(user["id"])
        user = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return user

def current_admin():
    """Return the administrator only when the separate admin session is valid."""
    admin_id = session.get("admin_id")
    if not admin_id:
        return None
    admin = db().execute("SELECT * FROM users WHERE id=? AND role='admin'", (admin_id,)).fetchone()
    if not admin:
        session.pop("admin_id", None)
    return admin

def admin_audit(action, entity_type, entity_id="", details=""):
    """Persist a concise administrator audit event."""
    try:
        admin = current_admin()
        db().execute("INSERT INTO audit_logs(admin_id,admin_username,action,entity_type,entity_id,details,created_at) VALUES(?,?,?,?,?,?,?)",
            (admin["id"] if admin else None, admin["username"] if admin else "admin", action, entity_type, str(entity_id or ""), str(details or "")[:12000], datetime.now().isoformat(timespec="seconds")))
    except Exception:
        app.logger.exception("Could not write administrator audit event: %s", action)

def assignment_reference(assignment_id):
    return f"ACX-{int(assignment_id):06d}"

def generate_assignment_question_file(assignment_id, client, task, questions):
    """Create a numbered, portable DOCX question sheet for the worker's task."""
    from docx import Document
    from docx.shared import Inches, Pt
    ref=assignment_reference(assignment_id)
    folder=os.path.join(UPLOAD_DIR,"assignment_questions")
    os.makedirs(folder,exist_ok=True)
    filename=secure_filename(f"{ref}_{client['public_id']}_questions.docx")
    full_path=os.path.join(folder,filename)
    document=Document()
    document.add_heading("Acadexa – Assignment Question Sheet",0)
    document.add_paragraph(f"Assignment reference: {ref}")
    document.add_paragraph(f"Client reference: {client['public_id']}")
    document.add_paragraph(f"Client: {client['name']}")
    document.add_paragraph(f"Institution: {client['institution'] or task['institution'] or '—'}")
    document.add_paragraph(f"Country: {client['country']}")
    client_state=client["state"] if "state" in client.keys() else ""
    document.add_paragraph(f"State / region: {client_state or '—'}")
    document.add_paragraph(f"Subject: {task['subject']}")
    document.add_paragraph(f"Education level: {task['education_level']}")
    document.add_heading("Task instructions",level=1)
    document.add_paragraph(task['description'] or "Read each question carefully and provide a complete response.")
    document.add_heading("Questions",level=1)
    if not questions:
        document.add_paragraph("The original question file is attached separately. Open it and answer each numbered question in order.")
    for index,question in enumerate(questions,1):
        paragraph=document.add_paragraph()
        paragraph.paragraph_format.space_before=Pt(6)
        run=paragraph.add_run(f"{index}. {str(question.get('prompt') or '').strip()}")
        run.bold=True
        options=question.get("options") or []
        if isinstance(options,list) and options:
            for option_index,option in enumerate(options):
                document.add_paragraph(f"{chr(65+option_index)}. {option}",style="List Bullet")
        document.add_paragraph("Answer: ______________________________________________________________")
        document.add_paragraph("______________________________________________________________________")
    document.add_paragraph("\nSubmit your completed answers through your Acadexa My Tasks workspace before the deadline.")
    document.save(full_path)
    return os.path.join("assignment_questions",filename).replace(os.sep,"/")

def sync_assignment_to_question_repository(assignment_id):
    """Mirror a saved assignment into the reusable Assignment Database source."""
    row=db().execute("SELECT * FROM assignments WHERE id=?",(assignment_id,)).fetchone()
    if not row:
        return False
    existing=db().execute("""SELECT id FROM task_repository WHERE lower(country)=lower(?)
        AND lower(COALESCE(institution,''))=lower(COALESCE(?,'')) AND lower(education_level)=lower(?)
        AND lower(subject)=lower(?) AND lower(title)=lower(?) ORDER BY id LIMIT 1""",
        (row["country"],row["institution"],row["education_level"],row["subject"],row["title"])).fetchone()
    if existing:
        return True
    now=datetime.now().isoformat(timespec="seconds")
    db().execute("""INSERT INTO task_repository(country,institution,region,education_level,required_premium_level,subject,title,description,questions_json,attachment_path,is_active,created_by,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,1,NULL,?,?)""",
        (row["country"] or "",row["institution"] or "",row["region"] or "",row["education_level"] or "",int(row["assigned_level"] or 0),
         row["subject"] or "",row["title"] or "",row["description"] or "",row["questions_json"] or "[]",row["attachment_path"] or "",now,now))
    return True

def sync_assignment_database_to_question_repository():
    """Keep newly-created legacy assignment rows selectable from the Assignment Database source."""
    rows=db().execute("SELECT id FROM assignments WHERE COALESCE(country,'')<>'' AND COALESCE(education_level,'')<>'' AND COALESCE(subject,'')<>'' AND COALESCE(title,'')<>'' ORDER BY id").fetchall()
    for row in rows:
        sync_assignment_to_question_repository(row["id"])

def make_billing_reference(assignment_id, claim_id, prefix="ACX-BILL"):
    return f"{prefix}-{int(assignment_id):06d}-{int(claim_id):06d}-{secrets.token_hex(3).upper()}"

def archive_completed_claim(claim_id):
    """Create an immutable archive snapshot for a worker submission."""
    row = db().execute("""SELECT c.*,a.title,a.description,a.country,a.region,a.locality,a.institution,a.education_level,a.subject,
        a.client_name,a.client_email,a.client_reference,a.client_price,a.worker_price,a.client_id,a.assigned_level,a.attachment_path,a.question_file_path,a.questions_json,a.created_at AS assignment_created_at,
        u.full_name AS worker_name,u.username AS worker_username,u.email AS worker_email,u.phone AS worker_phone,u.id AS worker_id,
        u.worker_id AS permanent_worker_id,u.selected_education_level AS worker_education_level,u.premium_level AS worker_premium_level,
        u.loyalty_points AS worker_loyalty_points,u.star_rating AS worker_star_rating
        FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id JOIN users u ON u.id=c.worker_id WHERE c.id=?""", (claim_id,)).fetchone()
    if not row:
        return False
    existing = db().execute("SELECT id FROM assignment_archives WHERE claim_id=?", (claim_id,)).fetchone()
    if existing:
        return True
    client = db().execute("SELECT id,public_id,name,email,country,state,institution,phone FROM clients WHERE lower(email)=lower(?)", (row["client_email"],)).fetchone()
    snapshot = {k: row[k] for k in row.keys()}
    snapshot["client_record"] = dict(client) if client else {"name": row["client_name"], "email": row["client_email"], "country": row["country"]}
    snapshot["assignment_reference"] = assignment_reference(row["assignment_id"])
    snapshot["worker_id_code"] = row["permanent_worker_id"]
    snapshot["client_id_code"] = client["public_id"] if client else ""
    snapshot["completion_date"] = datetime.now().isoformat(timespec="seconds")
    db().execute("INSERT INTO assignment_archives(claim_id,assignment_id,assignment_reference,worker_id,archived_at,snapshot_json) VALUES(?,?,?,?,?,?)",
        (claim_id, row["assignment_id"], snapshot["assignment_reference"], row["worker_id"], snapshot["completion_date"], json.dumps(snapshot, ensure_ascii=False, default=str)))
    return True

def save_submission_documents(claim_id, worker_id, assignment_id, answers, uploaded_path=""):
    """Generate a versioned PDF and DOCX without overwriting prior submissions."""
    existing = db().execute("SELECT COALESCE(MAX(version_no),0) FROM assignment_submission_versions WHERE claim_id=?", (claim_id,)).fetchone()[0] or 0
    version = int(existing) + 1
    row = db().execute("SELECT title,questions_json FROM assignments WHERE id=?", (assignment_id,)).fetchone()
    title = row["title"] if row else "Assignment"
    try:
        question_rows=json.loads(row["questions_json"] or "[]") if row else []
        if not isinstance(question_rows,list): question_rows=[]
    except (TypeError,ValueError): question_rows=[]
    prefix = secure_filename(f"{assignment_reference(assignment_id)}_worker-{worker_id}_v{version}")
    pdf_name = prefix + ".pdf"
    docx_name = prefix + ".docx"
    relative_dir=os.path.join("completed_assignments","assignment_answers",assignment_reference(assignment_id))
    answer_dir=os.path.join(UPLOAD_DIR,relative_dir)
    os.makedirs(answer_dir,exist_ok=True)
    pdf_path = os.path.join(answer_dir, pdf_name)
    docx_path = os.path.join(answer_dir, docx_name)
    pdf_name=os.path.join(relative_dir,pdf_name).replace(os.sep,"/")
    docx_name=os.path.join(relative_dir,docx_name).replace(os.sep,"/")
    answer_data = answers if isinstance(answers, dict) else {}
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        styles = getSampleStyleSheet()
        story = [Paragraph("Acadexa – Submitted Assignment Answers", styles["Title"]), Spacer(1, 5*mm),
                 Paragraph(f"Reference: {assignment_reference(assignment_id)}", styles["Normal"]),
                 Paragraph(f"Worker ID: {worker_id}", styles["Normal"]), Paragraph(f"Assignment: {html_escape(title)}", styles["Normal"]),
                 Paragraph(f"Submitted: {datetime.now().isoformat(timespec='seconds')}", styles["Normal"]), Spacer(1, 6*mm)]
        for key, value in answer_data.items():
            try: q_index=int(key)
            except (TypeError,ValueError): q_index=-1
            prompt=question_rows[q_index].get("prompt") if 0<=q_index<len(question_rows) and isinstance(question_rows[q_index],dict) else str(key)
            story.append(Paragraph(html_escape(f"Question {q_index+1}: {prompt}" if q_index>=0 else str(key)), styles["Heading3"]))
            story.append(Paragraph(html_escape(str(value)).replace("\n", "<br/>"), styles["BodyText"]))
            story.append(Spacer(1, 3*mm))
        if not answer_data:
            story.append(Paragraph("The worker submitted an answer file. See the original uploaded file linked to this submission.", styles["BodyText"]))
        SimpleDocTemplate(pdf_path, pagesize=A4).build(story)
    except Exception:
        app.logger.exception("PDF answer generation failed for claim %s", claim_id)
        pdf_name = ""
    try:
        from docx import Document
        document = Document()
        document.add_heading("Acadexa – Submitted Assignment Answers", 0)
        document.add_paragraph(f"Reference: {assignment_reference(assignment_id)}")
        document.add_paragraph(f"Worker ID: {worker_id}")
        document.add_paragraph(f"Assignment: {title}")
        document.add_paragraph(f"Submitted: {datetime.now().isoformat(timespec='seconds')}")
        for key, value in answer_data.items():
            try: q_index=int(key)
            except (TypeError,ValueError): q_index=-1
            prompt=question_rows[q_index].get("prompt") if 0<=q_index<len(question_rows) and isinstance(question_rows[q_index],dict) else str(key)
            document.add_heading(f"Question {q_index+1}: {prompt}" if q_index>=0 else str(key), level=2)
            document.add_paragraph(str(value))
        if not answer_data:
            document.add_paragraph("The worker submitted an answer file. See the original uploaded file linked to this submission.")
        document.save(docx_path)
    except Exception:
        app.logger.exception("DOCX answer generation failed for claim %s", claim_id)
        docx_name = ""
    db().execute("INSERT INTO assignment_submission_versions(claim_id,version_no,worker_id,assignment_id,pdf_path,docx_path,uploaded_path,answers_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (claim_id, version, worker_id, assignment_id, pdf_name, docx_name, uploaded_path or "", json.dumps(answer_data, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")))
    return version

def allocate_paid_withdrawal(withdrawal_id, worker_id, amount):
    """Allocate an actually-paid withdrawal to available assignment earnings oldest-first.

    This is a traceability ledger only; balance calculations continue to subtract the
    paid withdrawal once, avoiding double deduction when an earning is allocated.
    """
    remaining=round(float(amount or 0),2)
    if remaining<=0: return
    earnings=db().execute("SELECT id,amount,approved_amount FROM assignment_earnings WHERE worker_id=? AND approved_amount>0 ORDER BY billed_at,id",(worker_id,)).fetchall()
    for earning in earnings:
        if remaining<=0: break
        already=float(db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawal_earning_allocations WHERE earning_id=?",(earning["id"],)).fetchone()[0] or 0)
        capacity=max(0.0,round(float(earning["approved_amount"] or 0)-already,2))
        allocated=min(capacity,remaining)
        if allocated>0:
            db().execute("INSERT INTO withdrawal_earning_allocations(withdrawal_id,earning_id,worker_id,amount,created_at) VALUES(?,?,?,?,?)",
                (withdrawal_id,earning["id"],worker_id,allocated,datetime.now().isoformat(timespec="seconds")))
            remaining=round(remaining-allocated,2)

def worker_first_withdrawal_state(user):
    """Ten full days apply until the first payout, unless an admin grants an audited waiver."""
    paid = db().execute("SELECT COUNT(*) FROM withdrawals WHERE tutor_id=? AND lower(status)='paid'", (user["id"],)).fetchone()[0]
    if paid:
        return {"eligible": True, "remaining_seconds": 0, "eligible_at": "", "waived": False}
    waiver = db().execute("SELECT id,created_at,reason FROM first_withdrawal_waivers WHERE worker_id=?", (user["id"],)).fetchone()
    if waiver:
        return {"eligible": True, "remaining_seconds": 0, "eligible_at": "", "waived": True, "waived_at": waiver["created_at"]}
    try:
        registered = datetime.fromisoformat(str(user["created_at"]).replace("Z", "+00:00"))
        if registered.tzinfo:
            registered = registered.astimezone().replace(tzinfo=None)
    except Exception:
        registered = datetime.now()
    eligible_at = registered + timedelta(days=10)
    seconds = max(0, int((eligible_at - datetime.now()).total_seconds()))
    return {"eligible": seconds == 0, "remaining_seconds": seconds, "eligible_at": eligible_at.isoformat(timespec="seconds"), "waived": False}

def worker_education_choices(worker_id):
    rows = db().execute("SELECT education_level FROM worker_education_levels WHERE worker_id=? ORDER BY id", (worker_id,)).fetchall()
    choices = [str(r["education_level"]).strip() for r in rows if str(r["education_level"] or "").strip()]
    if choices:
        return choices[:3]
    try:
        saved = db().execute("SELECT selected_education_level FROM users WHERE id=?", (worker_id,)).fetchone()
        if saved and (saved["selected_education_level"] or "").strip():
            return [saved["selected_education_level"]]
    except Exception:
        pass
    return []

def assignment_limit_state(worker_id):
    """Return workload information without imposing an active-task ceiling.

    The former three-active-task restriction and its extra-slot grants are retired.
    Submission-rate history is retained for reporting only and never blocks allocation.
    """
    now = datetime.now()
    cutoff = (now - timedelta(hours=24)).isoformat(timespec="seconds")
    version_rows = db().execute(
        "SELECT created_at FROM assignment_submission_versions WHERE worker_id=? AND created_at>=? ORDER BY created_at ASC",
        (worker_id, cutoff)).fetchall()
    legacy_rows = db().execute(
        "SELECT submitted_at FROM assignment_claims c WHERE worker_id=? AND status IN ('submitted','completed','billed') AND submitted_at>=? AND NOT EXISTS (SELECT 1 FROM assignment_submission_versions v WHERE v.claim_id=c.id)",
        (worker_id, cutoff)).fetchall()
    count = len(version_rows) + len(legacy_rows)
    active_count = int(db().execute(
        "SELECT COUNT(DISTINCT assignment_id) FROM assignment_claims WHERE worker_id=? AND status='claimed'",
        (worker_id,)).fetchone()[0] or 0)
    return {"count": count, "remaining": None, "locked": False, "unlock_at": "", "seconds": 0,
            "active_count": active_count, "active_limit": None, "extra_slots": 0,
            "active_remaining": None, "active_locked": False}

def create_worker_notification(worker_id, event_key, title, body="", target_url="", notification_type="standard"):
    """Create an idempotent worker notification with an optional payment-source marker."""
    try:
        exists=db().execute("SELECT id FROM notifications WHERE worker_id=? AND event_key=?",(worker_id,event_key)).fetchone()
        if not exists:
            db().execute("""INSERT INTO notifications(worker_id,event_key,title,body,target_url,is_read,created_at,notification_type)
                VALUES(?,?,?,?,?,0,?,?)""",(worker_id,event_key,title,body,target_url,datetime.now().isoformat(timespec="seconds"),notification_type))
            db().commit()
    except Exception:
        db().rollback()

def create_client_notification_for_email(client_email,event_key,title,body,target_url="/client/notifications"):
    if not client_email:
        return
    client_user=db().execute("SELECT id FROM users WHERE role='client' AND lower(email)=lower(?) LIMIT 1",(client_email,)).fetchone()
    if client_user:
        create_worker_notification(client_user["id"],event_key,title,body,target_url)

def send_email_once(event_key, to_email, subject, body):
    # Reserve the unique event key before sending so concurrent requests cannot
    # deliver duplicate messages. Release the reservation if Brevo rejects it.
    try:
        db().execute("INSERT INTO assignment_email_events(event_key,created_at) VALUES(?,?)",
            (event_key,datetime.now().isoformat(timespec="seconds")))
        db().commit()
    except Exception:
        db().rollback()
        return False, "Email already sent or reserved for this event."
    ok,info=send_email(to_email,subject,body)
    if not ok:
        try:
            db().execute("DELETE FROM assignment_email_events WHERE event_key=?",(event_key,))
            db().commit()
        except Exception:
            db().rollback()
    return ok,info


@app.context_processor
def inject_user():
    active_user = current_admin() or current_user()
    unread_count = 0
    if active_user and active_user["role"] == "tutor":
        try:
            unread_count = db().execute("SELECT COUNT(*) FROM notifications WHERE worker_id=? AND is_read=0", (active_user["id"],)).fetchone()[0]
        except Exception:
            unread_count = 0
    return {"me": active_user, "now_year": datetime.now().year, "inbox_unread_count": unread_count, "notification_unread_count": unread_count}

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user():
            flash("Please log in to continue.", "error")
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

def roles(*allowed):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                flash("Please log in to continue.", "error")
                return redirect(url_for("login"))
            if user["role"] not in allowed:
                flash("You do not have permission to view that page.", "error")
                return redirect(url_for("dashboard"))
            return fn(*args, **kwargs)
        return wrapper
    return decorator

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_admin():
            flash("Administrator sign-in is required.", "error")
            return redirect(url_for("admin_login"))
        return fn(*args, **kwargs)
    return wrapper

def member_or_admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user() and not current_admin():
            flash("Please sign in to continue.", "error")
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

def payment_gate(user):
    # Assignment access is controlled by administrator-confirmed Telegram membership.
    return bool(user and user["role"] == "tutor" and not user.get("whatsapp_verified", 0))

@app.before_request
def require_whatsapp_activation_before_assignments():
    """Only an administrator-confirmed group member can browse or claim assignments."""
    user_id = session.get("user_id")
    if not user_id:
        return None
    endpoint = request.endpoint or ""
    allowed = {"home", "dashboard", "tutor_dashboard", "activation_payment", "logout", "static", "profile", "messages", "withdrawals", "whatsapp_activation", "login", "register", "forgot_password", "reset_password"}
    if endpoint in allowed or endpoint.startswith("admin_"):
        return None
    try:
        user = db().execute("SELECT role,whatsapp_verified FROM users WHERE id=?", (user_id,)).fetchone()
    except Exception:
        app.logger.exception("Unable to check Telegram activation status")
        return None
    # Unverified workers may browse the marketplace and read assignment details.
    # Only the Handle Assignment action and subsequent work submission are gated.
    if user and user["role"] == "tutor" and not user["whatsapp_verified"] and endpoint in {"apply", "assignment_submit"}:
        return redirect(url_for("whatsapp_activation"))
    locked_work_endpoints={"assignment_work","assignment_save_progress","assignment_submit","assignment_discard","assignment_detail","assignment_file_download"}
    if user and user["role"]=="tutor" and endpoint in locked_work_endpoints:
        full_user=db().execute("SELECT * FROM users WHERE id=?",(user_id,)).fetchone()
        if full_user and (not full_user["is_active"] or not full_user["is_approved"]):
            return render_template("account_restricted.html",user=full_user),403
    return None


@app.before_request
def retire_legacy_tutoring_admin_actions():
    """Prevent old client allocation, lesson and activation-payment actions in Acadexa."""
    retired_admin = {"admin_create_client", "admin_assign_tutor", "admin_application", "admin_active_lessons",
                     "admin_retry_session_invitations", "admin_session", "admin_lesson_earnings", "admin_delete_lesson_earning",
                     "admin_email_tutor_success", "admin_update_activation_fee", "admin_application_active_ids"}
    retired_member = {"session_room", "session_heartbeat", "session_leave", "submit_payment_receipt"}
    if request.endpoint in retired_admin and current_admin():
        flash("The former tutoring/client-allocation workflow has been retired. Use Acadexa Assignment Management.", "info")
        return redirect(url_for("admin_assignments"))
    if request.endpoint in retired_member and current_user():
        flash("The former tuition and activation-payment workflow has been retired. Use Acadexa assignments and Telegram activation.", "info")
        return redirect(url_for("dashboard"))

def normalize_mpesa_phone(value):
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    if digits.startswith("0") and len(digits) == 10:
        digits = "254" + digits[1:]
    elif digits.startswith("7") and len(digits) == 9:
        digits = "254" + digits
    if len(digits) != 12 or not digits.startswith("254"):
        return None
    return digits

def initiate_mpesa_stk(phone, amount, account_reference):
    """Initiate Daraja STK Push. Credentials and public HTTPS callback URL must be configured."""
    consumer_key = os.environ.get("MPESA_CONSUMER_KEY", "").strip()
    consumer_secret = os.environ.get("MPESA_CONSUMER_SECRET", "").strip()
    shortcode = os.environ.get("MPESA_SHORTCODE", "").strip()
    passkey = os.environ.get("MPESA_PASSKEY", "").strip()
    callback_url = os.environ.get("MPESA_CALLBACK_URL", "").strip()
    if not callback_url:
        public_url = os.environ.get("RENDER_EXTERNAL_URL", "https://swahili-connect.onrender.com").strip().rstrip("/")
        callback_url = public_url + "/payments/mpesa/callback"
    if not all((consumer_key, consumer_secret, shortcode, passkey, callback_url)):
        missing = [name for name, value in (("MPESA_CONSUMER_KEY", consumer_key), ("MPESA_CONSUMER_SECRET", consumer_secret),
                   ("MPESA_SHORTCODE", shortcode), ("MPESA_PASSKEY", passkey), ("MPESA_CALLBACK_URL", callback_url)) if not value]
        app.logger.error("M-Pesa STK is not configured; missing: %s", ", ".join(missing))
        return False, "M-Pesa STK Push is not configured in Render. Check the Daraja environment variables and callback URL."
    if not callback_url.startswith("https://"):
        return False, "The M-Pesa callback URL must be a public HTTPS URL."
    env = os.environ.get("MPESA_ENV", "sandbox").lower()
    base_url = "https://api.safaricom.co.ke" if env == "production" else "https://sandbox.safaricom.co.ke"
    try:
        # Request a Daraja OAuth token using HTTP Basic Auth.
        # Strip accidental whitespace from credentials without logging their values.
        auth = requests.get(
            base_url + "/oauth/v1/generate",
            params={"grant_type": "client_credentials"},
            auth=(consumer_key.strip(), consumer_secret.strip()),
            timeout=20
        )
        # Safe diagnostics: response body only; never log credentials or access tokens.
        app.logger.warning("Daraja OAuth HTTP status: %s", auth.status_code)
        auth.raise_for_status()
        token = auth.json().get("access_token")
        if not token:
            return False, "Safaricom did not return an access token. Check Daraja credentials."
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        password = base64.b64encode((shortcode + passkey + timestamp).encode()).decode()
        payload = {
            "BusinessShortCode": shortcode, "Password": password, "Timestamp": timestamp,
            "TransactionType": "CustomerPayBillOnline", "Amount": int(amount),
            "PartyA": phone, "PartyB": shortcode, "PhoneNumber": phone,
            "CallBackURL": callback_url, "AccountReference": account_reference[:12],
            "TransactionDesc": "Acadexa activation"
        }
        response = requests.post(base_url + "/mpesa/stkpush/v1/processrequest",
                                 json=payload, headers={"Authorization": "Bearer " + token}, timeout=25)
        data = response.json()
        if response.ok and data.get("CheckoutRequestID"):
            return data, ""
        return False, data.get("errorMessage") or data.get("ResponseDescription") or "STK Push request was rejected. Check Daraja settings."
    except (requests.RequestException, ValueError) as exc:
        app.logger.exception("M-Pesa STK request failed")
        return False, "Could not contact Safaricom. Check internet connection and Daraja settings."

@app.route("/")
def home():
    tutorial_row=db().execute("SELECT setting_value FROM app_settings WHERE setting_key='youtube_tutorial_url'").fetchone()
    tutorial_url=(tutorial_row["setting_value"] or "").strip() if tutorial_row else ""
    return render_template("home.html",youtube_tutorial_url=tutorial_url)

@app.route("/register", methods=["GET","POST"])
def register():
    if request.method == "POST":
        # Public registration is Kenya-only and always creates a tutor/job-applicant account.
        # Learner/client profiles are created by the administrator, not through public signup.
        role = "tutor"
        country = "Kenya"
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        full_name = request.form.get("full_name", "").strip()
        if len(username) < 3 or len(password) < 8 or not email or not full_name:
            flash("Enter your name, email, username (3+ characters), and password (8+ characters).", "error")
            return render_template("register.html")
        try:
            own_code = ''.join(ch for ch in username.upper() if ch.isalnum())[:6] or "MEMBER"
            own_code = f"{own_code}-{secrets.token_hex(3).upper()}"
            while db().execute("SELECT 1 FROM users WHERE referral_code=?", (own_code,)).fetchone():
                own_code = f"{own_code.split('-')[0]}-{secrets.token_hex(3).upper()}"
            db().execute("""INSERT INTO users(username,email,password_hash,role,full_name,phone,country,bio,is_approved,is_active,payment_status,created_at,referral_code,referred_by,promo_discount)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (username,email,generate_password_hash(password),role,full_name,
               request.form.get("phone", "").strip(),country,request.form.get("bio", "").strip(),
               1, 1 if role == "tutor" else 0, "unpaid", datetime.now().isoformat(timespec="minutes"),
               own_code, None, 0))
            db().commit()
            created = db().execute("SELECT id,full_name,email FROM users WHERE username=?", (username,)).fetchone()
            ensure_worker_identity(created["id"])
            created = db().execute("SELECT id,full_name,email,worker_id FROM users WHERE id=?", (created["id"],)).fetchone()
            send_email(created["email"], "Welcome to Acadexa", f"Hello {created['full_name']},\n\nYour Acadexa account has been created successfully. Keep your password private. If you did not create this account, use the password reset page and contact Acadexa Help Desk.\n\nAcadexa")
            # Registration does not sign the member in. Require an explicit login
            # so the user can verify their credentials through the normal login flow.
            # The existing activation and assignment-access rules remain unchanged.
            flash("Your Acadexa account has been created successfully. Please log in with your email or username and password to continue.", "success")
            return redirect(url_for("login"))
        except Exception:
            flash("That username, email, or referral code is already registered. Please try again.", "error")
    return render_template("register.html")

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        identity = request.form.get("identity","").strip()
        user = db().execute("SELECT * FROM users WHERE username=? OR email=?", (identity,identity.lower())).fetchone()
        if user and check_password_hash(user["password_hash"], request.form.get("password","")):
            if user["role"] == "admin":
                flash("Use the separate administrator sign-in page.", "error")
                return redirect(url_for("admin_login"))
            signature = (request.headers.get("User-Agent", "unknown")[:180]) + "|" + (request.remote_addr or "unknown")
            # Hash the fingerprint so raw device/IP details are not stored.
            import hashlib
            signature = hashlib.sha256(signature.encode("utf-8")).hexdigest()
            previous = user["last_login_signature"] if "last_login_signature" in user.keys() else ""
            if previous and previous != signature:
                token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(token.encode()).hexdigest()
                expires = (datetime.now() + timedelta(hours=1)).isoformat(timespec="minutes")
                db().execute("INSERT INTO password_resets(user_id,token_hash,expires_at,used) VALUES(?,?,?,0)", (user["id"], token_hash, expires))
                reset_link = url_for("reset_password", token=token, _external=True)
                send_email(user["email"], "Acadexa security alert: new sign-in", f"Hello {user['full_name']},\n\nYour account was signed into from a browser/device or network we have not seen before. If this was you, no action is needed. If this was NOT you, reset your password immediately using this one-time link (valid for 1 hour):\n{reset_link}\n\nIf you cannot access your account, contact Acadexa Help Desk.")
            db().execute("UPDATE users SET last_login_signature=?,last_login_at=? WHERE id=?", (signature, datetime.now().isoformat(timespec="minutes"), user["id"]))
            db().commit()
            session.clear(); session["user_id"] = user["id"]
            flash("Welcome back!", "success")
            return redirect(url_for("dashboard"))
        flash("Incorrect username/email or password.", "error")
    return render_template("login.html")

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = db().execute("SELECT * FROM users WHERE email=? AND role!='admin'", (email,)).fetchone()
        # Always show the same response to avoid revealing registered emails.
        if user:
            import hashlib
            token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            expires = (datetime.now() + timedelta(hours=1)).isoformat(timespec="minutes")
            db().execute("INSERT INTO password_resets(user_id,token_hash,expires_at,used) VALUES(?,?,?,0)", (user["id"], token_hash, expires))
            db().commit()
            link = url_for("reset_password", token=token, _external=True)
            send_email(user["email"], "Reset your Acadexa password", f"Hello {user['full_name']},\n\nUse this one-time link to reset your password within 1 hour: {link}\n\nIf you did not request this, ignore this email.")
        flash("If that email belongs to an account, a password-reset link has been sent.", "success")
        return redirect(url_for("login"))
    return render_template("forgot_password.html")

@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    import hashlib
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    reset = db().execute("SELECT * FROM password_resets WHERE token_hash=? AND used=0", (token_hash,)).fetchone()
    if not reset or reset["expires_at"] < datetime.now().isoformat(timespec="minutes"):
        flash("That password-reset link is invalid or has expired. Request a new one.", "error")
        return redirect(url_for("forgot_password"))
    if request.method == "POST":
        password = request.form.get("password", "")
        if len(password) < 8:
            flash("Use a password with at least 8 characters.", "error")
        elif password != request.form.get("confirm_password", ""):
            flash("The passwords do not match.", "error")
        else:
            db().execute("UPDATE users SET password_hash=?,last_login_signature='',last_login_at='' WHERE id=?", (generate_password_hash(password), reset["user_id"]))
            db().execute("UPDATE password_resets SET used=1 WHERE user_id=?", (reset["user_id"],))
            db().commit()
            flash("Password reset successfully. Please sign in.", "success")
            return redirect(url_for("login"))
    return render_template("reset_password.html")

@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("home"))

@app.route("/dashboard")
@login_required
def dashboard():
    user = current_user()
    if user["role"] == "admin": return redirect(url_for("admin_login"))
    if user["role"] == "client":
        flash("The former client portal has been retired. Clients are now recorded by the administrator on each assignment.", "info")
        return redirect(url_for("home"))
    if not user["is_active"] or not user["is_approved"]: return render_template("account_restricted.html", user=user)
    return redirect(url_for("tutor_dashboard"))

@app.route("/activation-payment", methods=["GET","POST"])
@login_required
@roles("tutor", "client")
def activation_payment():
    """Legacy payment URL now forwards workers to the Telegram activation flow."""
    user=current_user()
    if user and user["role"] == "tutor":
        return redirect(url_for("whatsapp_activation"))
    flash("Account activation is managed by the Acadexa administrator.","info")
    return redirect(url_for("dashboard"))

@app.route("/payments/activation-status")
@login_required
@roles("tutor", "client")
def activation_payment_status():
    """Poll the latest activation payment. A timeout is not proof of failure:
    callbacks can be delayed, so leave it pending and allow late verified callbacks.
    """
    user = current_user()
    if user["payment_status"] == "paid":
        return jsonify({"status": "paid", "redirect_url": url_for("client_dashboard" if user["role"] == "client" else "tutor_dashboard")})
    payment = db().execute(
        """SELECT id,status,created_at FROM payments
           WHERE user_id=? AND payment_type IN ('activation','client_activation')
           ORDER BY id DESC LIMIT 1""", (user["id"],)
    ).fetchone()
    if not payment:
        return jsonify({"status": "none", "message": "No payment attempt found."})
    status = (payment["status"] or "pending").lower()
    if status == "paid":
        db().execute("UPDATE users SET payment_status='paid' WHERE id=?", (user["id"],))
        db().commit()
        return jsonify({"status": "paid", "redirect_url": url_for("client_dashboard" if user["role"] == "client" else "tutor_dashboard")})
    if status in ("failed", "rejected"):
        return jsonify({"status": "failed", "message": "M-Pesa reported that this request failed or was cancelled. If money was deducted, do not pay again; submit the receipt for review."})
    return jsonify({"status": "pending", "message": "Still waiting for Safaricom confirmation. A delayed callback can still unlock your account automatically."})


@app.route("/payments/mpesa/callback", methods=["POST"])
def mpesa_callback():
    """Public Daraja callback. Only successful provider callbacks mark an activation paid."""
    payload = request.get_json(silent=True) or {}
    callback = (payload.get("Body") or {}).get("stkCallback") or {}
    checkout_id = callback.get("CheckoutRequestID")
    result_code = callback.get("ResultCode")
    if not checkout_id:
        app.logger.warning("M-Pesa callback missing CheckoutRequestID")
        return jsonify({"ResultCode": 0, "ResultDesc": "Callback received"}), 200
    payment = db().execute("SELECT * FROM payments WHERE reference=? AND payment_type IN ('activation','client_activation') ORDER BY id DESC LIMIT 1", (checkout_id,)).fetchone()
    if not payment:
        app.logger.warning("No pending payment for CheckoutRequestID %s", checkout_id)
        return jsonify({"ResultCode": 0, "ResultDesc": "Callback received"}), 200
    if payment["status"] == "paid":
        return jsonify({"ResultCode": 0, "ResultDesc": "Payment already processed"}), 200
    if str(result_code) == "0":
        metadata = (callback.get("CallbackMetadata") or {}).get("Item") or []
        items = {item.get("Name"): item.get("Value") for item in metadata if item.get("Name")}
        receipt = str(items.get("MpesaReceiptNumber", ""))
        amount = items.get("Amount")
        callback_phone = str(items.get("PhoneNumber", ""))
        try:
            payment_notes = json.loads(payment["notes"] or "{}")
        except (TypeError, ValueError):
            payment_notes = {}
        expected_phone = normalize_mpesa_phone(payment_notes.get("phone", ""))
        received_phone = normalize_mpesa_phone(callback_phone)
        # Validate the provider callback against the exact expected amount and normalized payer number.
        if amount is None or float(amount) != float(payment["amount"]) or not expected_phone or received_phone != expected_phone:
            db().execute("UPDATE payments SET status='failed',notes=? WHERE id=?",
                         ("Callback did not match expected amount or phone; requires manual review.", payment["id"]))
            db().commit()
            app.logger.error("M-Pesa callback validation mismatch for payment %s", payment["id"])
            return jsonify({"ResultCode": 0, "ResultDesc": "Callback received for review"}), 200
        # A receipt code may confirm only one payment. Duplicate callbacks for this
        # same payment are harmless; reuse on a different payment is rejected for review.
        used_receipt = db().execute(
            "SELECT id,user_id FROM payments WHERE mpesa_transaction_code=? AND id<>? AND status='paid' LIMIT 1",
            (receipt, payment["id"])
        ).fetchone() if receipt else None
        if not receipt or used_receipt:
            payment_notes.update({"notice": "Successful callback could not be safely matched to a unique receipt; admin review required."})
            db().execute("UPDATE payments SET notes=? WHERE id=?", (json.dumps(payment_notes), payment["id"]))
            db().commit()
            app.logger.error("M-Pesa receipt missing or reused for payment %s", payment["id"])
            return jsonify({"ResultCode": 0, "ResultDesc": "Callback received for review"}), 200
        conn = db()
        payment_notes.update({"receipt": receipt, "result": callback.get("ResultDesc", "Success"), "notice": "Safaricom callback confirmed successful payment."})
        conn.execute("UPDATE payments SET status='paid',notes=?,mpesa_transaction_code=? WHERE id=?",
                      (json.dumps(payment_notes), receipt, payment["id"]))
        conn.execute("UPDATE users SET payment_status='paid',mpesa_reference=? WHERE id=?", (receipt, payment["user_id"]))
        conn.commit()
    else:
        try:
            failed_notes = json.loads(payment["notes"] or "{}")
        except (TypeError, ValueError):
            failed_notes = {}
        failed_notes.update({"provider_result": callback.get("ResultDesc", "Payment failed"), "notice": "Safaricom reported that payment failed or was cancelled."})
        db().execute("UPDATE payments SET status='failed',notes=? WHERE id=?", (json.dumps(failed_notes), payment["id"]))
        db().commit()
    return jsonify({"ResultCode": 0, "ResultDesc": "Callback processed"}), 200

@app.route("/whatsapp-activation", methods=["GET", "POST"])
@app.route("/telegram-activation", methods=["GET", "POST"])
@login_required
@roles("tutor")
def whatsapp_activation():
    user = current_user()
    if user["whatsapp_verified"]:
        if not user["is_active"] or not user["is_approved"]:
            return render_template("account_restricted.html", user=user)
        return redirect(url_for("profile" if not worker_education_choices(user["id"]) else "tutor_dashboard"))
    target_assignment_id = request.args.get("assignment_id", type=int) or request.form.get("assignment_id", type=int)
    # Email ownership is established by the account login/registration flow. Do not
    # send a separate email code for Telegram membership; Telegram's bot performs
    # the membership check and only an administrator sends the task-unlocking code.
    now_text = datetime.now().isoformat(timespec="minutes")
    existing_activation = db().execute("SELECT user_id,email_verified_at FROM whatsapp_activation_codes WHERE user_id=?", (user["id"],)).fetchone()
    if not existing_activation:
        db().execute("INSERT INTO whatsapp_activation_codes(user_id,email_verified_at) VALUES(?,?)", (user["id"], now_text))
    elif not (existing_activation["email_verified_at"] or "").strip():
        db().execute("UPDATE whatsapp_activation_codes SET email_verified_at=? WHERE user_id=?", (now_text, user["id"]))
    db().execute("UPDATE whatsapp_activation_codes SET email_code_hash='',email_code_expires='' WHERE user_id=?", (user["id"],))
    db().commit()
    code_row = db().execute("SELECT * FROM whatsapp_activation_codes WHERE user_id=?", (user["id"],)).fetchone()
    bot_username = os.environ.get("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
    bot_url = ""
    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "create_telegram_link":
            if not bot_username:
                flash("Telegram bot linking is not configured yet. Contact Acadexa Help Desk.", "error")
            else:
                raw_token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
                now = datetime.now()
                db().execute("UPDATE telegram_link_tokens SET used_at=? WHERE user_id=? AND COALESCE(used_at,'')=''",
                             (now.isoformat(timespec="seconds"), user["id"]))
                db().execute("INSERT INTO telegram_link_tokens(token_hash,user_id,expires_at,used_at,created_at) VALUES(?,?,?,?,?)",
                    (token_hash, user["id"], (now+timedelta(minutes=15)).isoformat(timespec="seconds"), "", now.isoformat(timespec="seconds")))
                db().commit()
                return redirect(url_for("whatsapp_activation", telegram_start=raw_token, assignment_id=target_assignment_id) if target_assignment_id else url_for("whatsapp_activation", telegram_start=raw_token))
        elif action == "activate_with_code":
            code = (request.form.get("activation_code") or "").strip()
            code_row = db().execute("SELECT * FROM whatsapp_activation_codes WHERE user_id=?", (user["id"],)).fetchone()
            latest_user = db().execute("SELECT telegram_user_id,whatsapp_membership_confirmed FROM users WHERE id=?", (user["id"],)).fetchone()
            if not latest_user or not latest_user["telegram_user_id"] or not latest_user["whatsapp_membership_confirmed"]:
                flash("Your Telegram channel membership is not currently confirmed. Rejoin the official channel and reconnect if needed.", "error")
            elif not code_row or not code_row["admin_code_hash"] or code_row["used_at"]:
                flash("Your administrator-issued task activation code has not been emailed yet. Contact the Help Desk if you need assistance.", "error")
            elif not code_row["admin_code_expires"] or code_row["admin_code_expires"] < datetime.now().isoformat(timespec="minutes"):
                flash("Your administrator-issued activation code has expired. Contact the Help Desk for administrator review.", "error")
            elif int(code_row["attempts"] or 0) >= 5:
                flash("Too many incorrect attempts. Contact Acadexa Help Desk.", "error")
            elif not check_password_hash(code_row["admin_code_hash"], code.upper()):
                db().execute("UPDATE whatsapp_activation_codes SET attempts=attempts+1 WHERE user_id=?", (user["id"],))
                db().commit(); flash("That activation code does not match the code assigned to your account.", "error")
            else:
                now = datetime.now().isoformat(timespec="minutes")
                db().execute("UPDATE users SET whatsapp_verified=1,whatsapp_verified_at=? WHERE id=? AND whatsapp_membership_confirmed=1", (now, user["id"]))
                bonus_marker="Signup activation bonus"
                already_credited=db().execute("SELECT id FROM tutor_balance_adjustments WHERE tutor_id=? AND note=?",(user["id"],bonus_marker)).fetchone()
                if not already_credited:
                    db().execute("INSERT INTO tutor_balance_adjustments(tutor_id,amount,note,admin_username,created_at) VALUES(?,4.00,?,?,?)", (user["id"],bonus_marker,"system",now))
                db().execute("UPDATE whatsapp_activation_codes SET used_at=?,admin_code_hash='' WHERE user_id=?", (now, user["id"]))
                db().commit()
                if not already_credited:
                    create_worker_notification(user["id"],"signup-activation-bonus","$4 signup bonus credited", "Your one-time $4.00 signup bonus has been added to your Acadexa balance.",url_for("tutor_dashboard"))
                flash("Your administrator-issued activation code was accepted. You can choose your education level now or update it later from your profile.", "success")
                return redirect(url_for("tutor_dashboard", education_prompt="1"))
        return redirect(url_for("whatsapp_activation", assignment_id=target_assignment_id) if target_assignment_id else url_for("whatsapp_activation"))
    code_row = db().execute("SELECT * FROM whatsapp_activation_codes WHERE user_id=?", (user["id"],)).fetchone()
    latest_link = db().execute("SELECT expires_at,used_at,created_at FROM telegram_link_tokens WHERE user_id=? ORDER BY created_at DESC LIMIT 1", (user["id"],)).fetchone()
    if request.args.get("telegram_start") and bot_username:
        bot_url = f"https://t.me/{bot_username}?start={request.args.get('telegram_start')}"
    now_dt = datetime.now()
    telegram_link_expired = bool(latest_link and not latest_link["used_at"] and latest_link["expires_at"] < now_dt.isoformat(timespec="seconds"))
    telegram_link_used = bool(latest_link and latest_link["used_at"])
    activation_code_issued = bool(code_row and code_row["admin_code_issued_at"] and code_row["admin_code_issued_at"] != "SENDING")
    activation_code_expired = False
    if activation_code_issued and code_row["admin_code_expires"] and not code_row["used_at"]:
        try: activation_code_expired = datetime.fromisoformat(code_row["admin_code_expires"]) <= now_dt
        except (TypeError, ValueError): activation_code_expired = True
    contact_row=db().execute("SELECT setting_value FROM app_settings WHERE setting_key='help_desk_contact'").fetchone()
    contact_number=contact_row["setting_value"] if contact_row else os.environ.get("ACADEXA_HELP_DESK_NUMBER","0753209886")
    contact_digits = re.sub(r"\D", "", str(contact_number or ""))
    if contact_digits.startswith("0"): contact_digits = "254" + contact_digits[1:]
    elif contact_digits.startswith("+"): contact_digits = contact_digits[1:]
    help_message = (f"Hello Acadexa Help Desk, I need assistance with my worker activation. My Worker ID is {user.get('worker_id') or user.get('id')}. "
                    "My Telegram channel membership is confirmed. Please help me obtain or reissue my administrator-issued task activation code.")
    whatsapp_url = f"https://wa.me/{contact_digits}?text={quote(help_message)}" if contact_digits else ""
    return render_template("whatsapp_activation.html", user=user, group_url="https://t.me/AcadexaKe", bot_url=bot_url,
        bot_username=bot_username, code_row=code_row, target_assignment_id=target_assignment_id,
        whatsapp_url=whatsapp_url, telegram_link_expired=telegram_link_expired,
        telegram_link_used=telegram_link_used, activation_code_expired=activation_code_expired,
        activation_code_issued=activation_code_issued)


@app.route("/activation/live-status")
@login_required
@roles("tutor")
def activation_live_status():
    user=current_user()
    row=db().execute("SELECT telegram_user_id,telegram_username,whatsapp_membership_confirmed,whatsapp_verified FROM users WHERE id=?",(user["id"],)).fetchone()
    code=db().execute("SELECT admin_code_issued_at,admin_code_expires,used_at FROM whatsapp_activation_codes WHERE user_id=?",(user["id"],)).fetchone()
    now=datetime.now()
    expired=False
    if code and code["admin_code_expires"] and not code["used_at"]:
        try: expired=datetime.fromisoformat(code["admin_code_expires"])<=now
        except (TypeError,ValueError): expired=True
    return jsonify({"telegram_linked":bool(row and row["telegram_user_id"]),
        "membership_confirmed":bool(row and row["whatsapp_membership_confirmed"]),
        "activated":bool(row and row["whatsapp_verified"]),
        "code_issued":bool(code and code["admin_code_issued_at"] and code["admin_code_issued_at"]!="SENDING"),
        "code_expired":expired,"code_used":bool(code and code["used_at"])})


def telegram_api(method, payload):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
    response = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=(8, 20))
    data = response.json()
    if not response.ok or not data.get("ok"):
        raise RuntimeError(str(data.get("description") or "Telegram API request failed")[:500])
    return data.get("result")

def telegram_send_message(chat_id, text):
    try:
        telegram_api("sendMessage", {"chat_id": chat_id, "text": text, "disable_web_page_preview": True})
    except Exception:
        app.logger.exception("Could not send Telegram bot reply")

def telegram_check_membership(telegram_user_id):
    channel = os.environ.get("TELEGRAM_CHANNEL_ID", "@AcadexaKe").strip() or "@AcadexaKe"
    result = telegram_api("getChatMember", {"chat_id": channel, "user_id": int(telegram_user_id)})
    status = result.get("status")
    return status in ("creator", "administrator", "member") or (status == "restricted" and bool(result.get("is_member")))

@app.route("/telegram/webhook", methods=["POST"])
def telegram_webhook():
    expected = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
    supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not expected or not secrets.compare_digest(expected, supplied):
        return jsonify({"ok": False}), 403
    update = request.get_json(silent=True) or {}

    # Telegram sends channel membership changes as chat_member updates.
    # Keep Acadexa's membership flag synchronized for already-linked workers.
    member_update = update.get("chat_member") or {}
    if member_update:
        channel_chat = member_update.get("chat") or {}
        channel_name = (channel_chat.get("username") or "").lstrip("@").lower()
        configured_channel = os.environ.get("TELEGRAM_CHANNEL_ID", "@AcadexaKe").strip()
        configured_name = configured_channel.lstrip("@").lower()
        channel_matches = (
            str(channel_chat.get("id", "")) == configured_channel
            or (channel_name and channel_name == configured_name)
        )
        changed_user = (member_update.get("new_chat_member") or {}).get("user") or {}
        changed_telegram_id = changed_user.get("id")
        if channel_matches and changed_telegram_id:
            new_member = member_update.get("new_chat_member") or {}
            new_status = new_member.get("status")
            is_member_now = (
                new_status in ("creator", "administrator", "member")
                or (new_status == "restricted" and bool(new_member.get("is_member")))
            )
            linked_worker = db().execute(
                "SELECT id FROM users WHERE role='tutor' AND telegram_user_id=?",
                (str(changed_telegram_id),)
            ).fetchone()
            if linked_worker:
                previous = db().execute("SELECT whatsapp_membership_confirmed,whatsapp_verified FROM users WHERE id=?", (linked_worker["id"],)).fetchone()
                was_member = bool(previous and previous["whatsapp_membership_confirmed"])
                if is_member_now:
                    db().execute("UPDATE users SET whatsapp_membership_confirmed=1,whatsapp_admin_note=? WHERE id=?",
                        ("Telegram chat_member update: membership confirmed", linked_worker["id"]))
                else:
                    db().execute("UPDATE users SET whatsapp_membership_confirmed=0,whatsapp_verified=0,whatsapp_verified_at='',whatsapp_admin_note=? WHERE id=?",
                        ("Telegram chat_member update: worker left the official channel; task access locked automatically", linked_worker["id"]))
                if was_member and not is_member_now:
                    # Require a fresh administrator-issued task code after the worker rejoins.
                    # Preserve the Telegram identity and account history; only reset activation state.
                    db().execute("UPDATE whatsapp_activation_codes SET admin_code_hash='',admin_code_fingerprint='',admin_code_encrypted='',admin_code_expires='',admin_code_issued_at='',used_at='',attempts=0 WHERE user_id=?", (linked_worker["id"],))
                    create_worker_notification(linked_worker["id"], "telegram-membership-left-" + datetime.now().strftime("%Y%m%d%H%M%S"), "Acadexa task access locked", "Telegram reports that you left the official Acadexa channel. Task access has been locked automatically. Rejoin the channel; after membership is reconfirmed, an administrator must issue a new task activation code.", url_for("whatsapp_activation"))
                elif not was_member and is_member_now:
                    create_worker_notification(linked_worker["id"], "telegram-membership-restored-" + datetime.now().strftime("%Y%m%d%H%M%S"), "Telegram membership confirmed", "Your official Acadexa channel membership is confirmed again. Your account is ready for administrator review; a new administrator-issued task activation code is required before tasks unlock.", url_for("whatsapp_activation"))
                db().commit()
        return jsonify({"ok": True})

    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    chat_id = chat.get("id")
    telegram_id = sender.get("id")
    text_value = (message.get("text") or "").strip()
    if not chat_id or not telegram_id or chat.get("type") != "private":
        return jsonify({"ok": True})
    parts = text_value.split()
    if not parts or parts[0].split("@",1)[0].lower() != "/start":
        telegram_send_message(chat_id, "To connect your Telegram account, return to Acadexa, generate a fresh connection link, and open it here.")
        return jsonify({"ok": True})
    if len(parts) < 2:
        telegram_send_message(chat_id, "Please open the Connect Telegram link from your logged-in Acadexa activation page. This securely links your Telegram account.")
        return jsonify({"ok": True})
    raw_token = parts[1].strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{30,64}", raw_token):
        telegram_send_message(chat_id, "That Acadexa connection link is invalid. Generate a new link from your Acadexa account.")
        return jsonify({"ok": True})
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    token_row = db().execute("SELECT user_id,expires_at,used_at FROM telegram_link_tokens WHERE token_hash=?", (token_hash,)).fetchone()
    now = datetime.now().isoformat(timespec="seconds")
    if not token_row or token_row["used_at"] or token_row["expires_at"] < now:
        telegram_send_message(chat_id, "This Acadexa connection link has expired or was already used. Sign in to Acadexa and generate a new Telegram connection link.")
        return jsonify({"ok": True})
    linked = db().execute("SELECT id,telegram_user_id FROM users WHERE id=? AND role='tutor'", (token_row["user_id"],)).fetchone()
    if not linked:
        telegram_send_message(chat_id, "The Acadexa account for this link could not be found. Generate a new link after signing in.")
        return jsonify({"ok": True})
    other = db().execute("SELECT id FROM users WHERE telegram_user_id=? AND id<>?", (str(telegram_id), token_row["user_id"])).fetchone()
    if other:
        telegram_send_message(chat_id, "This Telegram account is already linked to another Acadexa worker account. Contact Acadexa Help Desk if you believe this is an error.")
        return jsonify({"ok": True})
    if linked["telegram_user_id"] and str(linked["telegram_user_id"]) != str(telegram_id):
        telegram_send_message(chat_id, "Your Acadexa account is already linked to a different Telegram account. Contact Acadexa Help Desk to request a secure change.")
        return jsonify({"ok": True})
    try:
        is_member = telegram_check_membership(telegram_id)
    except Exception as exc:
        app.logger.exception("Telegram membership lookup failed")
        telegram_send_message(chat_id, "Acadexa could not verify channel membership right now. Make sure you have joined https://t.me/AcadexaKe, then press Start again in this bot. If it keeps failing, contact Help Desk.")
        return jsonify({"ok": True})
    if not is_member:
        telegram_send_message(chat_id, "Your Telegram account is identified, but it is not yet a member of the official Acadexa channel. Join https://t.me/AcadexaKe, then return here and press Start again using the same connection link.")
        return jsonify({"ok": True})
    # Claim the one-time link token atomically before linking or issuing a code.
    token_claim = db().execute("UPDATE telegram_link_tokens SET used_at=? WHERE token_hash=? AND COALESCE(used_at,'')='' AND expires_at>=?", (now, token_hash, now))
    db().commit()
    if getattr(token_claim, "rowcount", 0) != 1:
        telegram_send_message(chat_id, "This Acadexa connection link has already been used. Generate a fresh link from your Acadexa account if you still need to connect.")
        return jsonify({"ok": True})
    username = (sender.get("username") or "")[:190]
    try:
        db().execute("UPDATE users SET telegram_user_id=?,telegram_username=?,telegram_linked_at=?,whatsapp_membership_confirmed=1,whatsapp_admin_note=? WHERE id=?",
            (str(telegram_id), username, now, "Telegram bot verified linked account and official channel membership", token_row["user_id"]))
        db().commit()
    except Exception:
        db().rollback()
        app.logger.exception("Could not save linked Telegram account")
        telegram_send_message(chat_id, "Acadexa could not save this Telegram connection. Please generate a fresh link and try again, or contact Help Desk.")
        return jsonify({"ok": True})
    telegram_send_message(chat_id, "Your Telegram account is now linked to Acadexa and your official channel membership is confirmed. Return to Acadexa. The administrator will review your verified status and must manually issue your final activation code.")
    return jsonify({"ok": True})

@app.route("/tutor")
@login_required
@roles("tutor")
def tutor_dashboard():
    user = current_user()
    if not user["is_active"] or not user["is_approved"]:
        return render_template("account_restricted.html", user=user)
    claims = db().execute("""SELECT c.*,a.title,a.country,a.education_level,a.subject,a.client_name,a.deadline,a.worker_price,
        e.status AS earning_status,e.amount AS earned_amount
        FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id
        LEFT JOIN clients cl ON cl.id=a.client_id
        LEFT JOIN assignment_earnings e ON e.assignment_id=a.id AND e.worker_id=c.worker_id
        WHERE c.worker_id=? ORDER BY c.id DESC""", (user["id"],)).fetchall()
    summary = db().execute("SELECT COALESCE(SUM(amount-approved_amount),0) FROM assignment_earnings WHERE worker_id=? AND status='pending'", (user["id"],)).fetchone()[0] or 0
    available = db().execute("SELECT COALESCE(SUM(approved_amount),0) FROM assignment_earnings WHERE worker_id=? AND approved_amount>0", (user["id"],)).fetchone()[0] or 0
    credits = db().execute("SELECT COALESCE(SUM(amount),0) FROM tutor_balance_adjustments WHERE tutor_id=?", (user["id"],)).fetchone()[0] or 0
    paid = db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status='paid'", (user["id"],)).fetchone()[0] or 0
    pending_withdrawals = db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status IN ('processing','pending')", (user["id"],)).fetchone()[0] or 0
    unfinished = [c for c in claims if c["status"] == "claimed"]
    completed = [c for c in claims if c["status"] in ("submitted","completed","billed")]
    ledger = db().execute("""SELECT e.*,a.title,a.country,a.subject FROM assignment_earnings e
        JOIN assignments a ON a.id=e.assignment_id WHERE e.worker_id=? ORDER BY e.id DESC LIMIT 100""", (user["id"],)).fetchall()
    whatsapp_row = db().execute("SELECT * FROM whatsapp_activation_codes WHERE user_id=?", (user["id"],)).fetchone()
    rate = get_usd_kes_rate()
    available_total = max(0,float(available)+float(credits)-float(paid)-float(pending_withdrawals))
    total_balance = float(summary or 0) + available_total
    show_education_prompt = request.args.get("education_prompt") == "1" and not worker_education_choices(user["id"])
    # Only show the dashboard task shortcut when the worker has active allocated work.
    # Unopened claims are new tasks; claims with started_at set are work to finish.
    new_task_count = int(db().execute("""SELECT COUNT(*) FROM assignment_claims
        WHERE worker_id=? AND status='claimed' AND COALESCE(started_at,'')=''""", (user["id"],)).fetchone()[0] or 0)
    in_progress_task_count = int(db().execute("""SELECT COUNT(*) FROM assignment_claims
        WHERE worker_id=? AND status='claimed' AND COALESCE(started_at,'')<>''""", (user["id"],)).fetchone()[0] or 0)
    try:
        paid_client_popup=db().execute("""SELECT * FROM notifications WHERE worker_id=? AND is_read=0
            AND notification_type='paid_client' ORDER BY id DESC LIMIT 1""",(user["id"],)).fetchone()
    except Exception:
        paid_client_popup=None
    return render_template("tutor_dashboard.html", user=user, show_education_prompt=show_education_prompt, worker_education_selected=bool(worker_education_choices(user["id"])), paid_client_popup=paid_client_popup, new_task_count=new_task_count, in_progress_task_count=in_progress_task_count, applications=[], sessions=[], assignment_claims=completed,
        unfinished_claims=unfinished, limit_state=assignment_limit_state(user["id"]),
        assignment_pending=float(summary), assignment_available=available_total, assignment_paid=float(paid),
        assignment_ledger=ledger, whatsapp_activation_record=whatsapp_row, usd_kes_rate=rate,
        total_balance=total_balance, total_balance_kes=total_balance*rate)

def issue_client_confirmation_link(claim_id, client_email, title):
    """Create a random, single-use, time-limited client review link."""
    raw_token=secrets.token_urlsafe(36)
    token_hash=hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now=datetime.now().isoformat(timespec="seconds")
    expires=(datetime.now()+timedelta(days=14)).isoformat(timespec="seconds")
    db().execute("UPDATE client_confirmation_tokens SET used_at=? WHERE claim_id=? AND used_at=''",(now,claim_id))
    db().execute("INSERT INTO client_confirmation_tokens(token_hash,claim_id,client_email,expires_at,used_at,created_at) VALUES(?,?,?,?,?,?)",
        (token_hash,claim_id,(client_email or "").strip().lower(),expires,"",now))
    db().commit()
    review_url=request.host_url.rstrip("/")+url_for("client_review_submission",token=raw_token)
    body=(f"Hello,\n\nThe completed assignment '{title}' is ready for your review. "
          f"Open the secure link below to view the submitted work. If you are satisfied, choose 'Mark as Well Done'.\n\n"
          f"Review assignment: {review_url}\n\nThis private link expires in 14 days and can only confirm this assignment once. "
          "If changes are needed, contact Acadexa rather than marking it Well Done.\n\nAcadexa")
    latest=db().execute("SELECT COALESCE(MAX(version_no),1) FROM assignment_submission_versions WHERE claim_id=?",(claim_id,)).fetchone()[0] or 1
    return send_email_once(f"client-review-link-{claim_id}-v{latest}",client_email,"Acadexa: assignment ready for your review",body)


def get_client_review_record(raw_token):
    if not raw_token or len(raw_token)>200:
        return None
    token_hash=hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    token=db().execute("SELECT * FROM client_confirmation_tokens WHERE token_hash=?",(token_hash,)).fetchone()
    if not token or token["used_at"] or token["expires_at"]<datetime.now().isoformat(timespec="seconds"):
        return None
    row=db().execute("""SELECT c.id AS claim_id,c.assignment_id,c.worker_id,c.status,c.submitted_at,c.submission_path,c.submission_note,
        a.title,a.client_name,a.client_email,a.client_price,a.worker_price,a.client_reference,u.full_name AS worker_name
        FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id JOIN users u ON u.id=c.worker_id
        WHERE c.id=? AND lower(a.client_email)=lower(?)""",(token["claim_id"],token["client_email"])).fetchone()
    if not row:
        return None
    return token,row


@app.route("/client/review/<token>",methods=["GET","POST"])
def client_review_submission(token):
    record=get_client_review_record(token)
    if not record:
        return render_template("client_review_submission.html",invalid=True,claim=None,files=[]),410
    token_row,claim=record
    if request.method=="POST":
        if claim["status"]!="submitted":
            return render_template("client_review_submission.html",invalid=False,claim=claim,files=[],already_done=True),409
        now=datetime.now().isoformat(timespec="seconds")
        try:
            cur=db().execute("UPDATE assignment_claims SET status='completed',completed_at=? WHERE id=? AND status='submitted'",(now,claim["claim_id"]))
            if not cur.rowcount:
                db().rollback()
                return render_template("client_review_submission.html",invalid=False,claim=claim,files=[],already_done=True),409
            db().execute("UPDATE assignments SET is_open=0 WHERE id=?",(claim["assignment_id"],))
            archive_completed_claim(claim["claim_id"])
            existing_earning=db().execute("SELECT id FROM assignment_earnings WHERE assignment_id=? AND worker_id=?",
                (claim["assignment_id"],claim["worker_id"])).fetchone()
            if not existing_earning:
                db().execute("INSERT INTO assignment_earnings(assignment_id,worker_id,amount,status,billed_at) VALUES(?,?,?,'pending',?)",
                    (claim["assignment_id"],claim["worker_id"],claim["worker_price"],now))
            db().execute("UPDATE client_confirmation_tokens SET used_at=? WHERE id=? AND used_at=''",(now,token_row["id"]))
            db().execute("INSERT INTO audit_logs(admin_id,admin_username,action,entity_type,entity_id,details,created_at) VALUES(NULL,'client-confirmation','client_marked_well_done','assignment_claim',?,?,?)",
                (str(claim["claim_id"]),"Client confirmed the submitted assignment; worker earning created as pending admin approval",now))
            db().commit()
        except Exception:
            db().rollback()
            app.logger.exception("Client Well Done confirmation failed")
            return render_template("client_review_submission.html",invalid=False,claim=claim,files=[],error="We could not record your confirmation. Please contact Acadexa support."),500
        create_worker_notification(claim["worker_id"],f"client-well-done-{claim['claim_id']}","Client marked your work Well Done",
            f"The client confirmed '{claim['title']}'. Your worker earning has been added to pending payment and is awaiting administrator approval.",url_for("worker_task_history"))
        return render_template("client_review_submission.html",invalid=False,claim=claim,files=[],confirmed=True)
    versions=db().execute("SELECT pdf_path,docx_path,uploaded_path FROM assignment_submission_versions WHERE claim_id=? ORDER BY version_no DESC LIMIT 1",(claim["claim_id"],)).fetchone()
    files=[]
    if versions:
        for key,label in (("pdf_path","PDF submission"),("docx_path","Word submission"),("uploaded_path","Original uploaded file")):
            if versions[key]: files.append({"kind":key,"label":label})
    if not files and claim["submission_path"]: files.append({"kind":"submission_path","label":"Submitted file"})
    return render_template("client_review_submission.html",invalid=False,claim=claim,files=files)


@app.route("/client/review/<token>/file/<kind>")
def client_review_submission_file(token,kind):
    record=get_client_review_record(token)
    if not record: return "This review link is invalid or has expired.",410
    token_row,claim=record
    if kind not in ("pdf_path","docx_path","uploaded_path","submission_path"): return "File not found",404
    version=db().execute("SELECT pdf_path,docx_path,uploaded_path FROM assignment_submission_versions WHERE claim_id=? ORDER BY version_no DESC LIMIT 1",(claim["claim_id"],)).fetchone()
    filename=(version[kind] if version and kind!="submission_path" else "") or (claim["submission_path"] if kind in ("submission_path","pdf_path") else "")
    if not filename or not os.path.isfile(os.path.join(UPLOAD_DIR,filename)): return "File not found",404
    return send_from_directory(UPLOAD_DIR,filename,as_attachment=True)


@app.route("/client")
@login_required
@roles("client")
def client_dashboard():
    flash("The former client portal has been retired. Contact the administrator about your assignment.", "info")
    return redirect(url_for("home"))

@app.route("/browse")
@app.route("/assignments")
@login_required
@roles("tutor")
def browse_clients():
    # Worker catalogue is intentionally retired: work is allocated by Acadexa.
    flash("Tasks are assigned to you by Acadexa. Open My Tasks to see your allocated work.", "info")
    return redirect(url_for("my_assignments"))

@app.route("/files/assignment/<int:assignment_id>")
@member_or_admin_required
def assignment_file_download(assignment_id):
    user=current_admin() or current_user()
    item=db().execute("SELECT id,attachment_path,is_open FROM assignments WHERE id=?",(assignment_id,)).fetchone()
    if not item or not item["attachment_path"]:
        return "File not found",404
    if user["role"] != "admin":
        claimed=db().execute("SELECT id FROM assignment_claims WHERE assignment_id=? AND worker_id=?",(assignment_id,user["id"])).fetchone()
        if user["role"] != "tutor" or not user["is_active"] or not user["is_approved"] or (not item["is_open"] and not claimed):
            return "Access denied",403
    return send_from_directory(UPLOAD_DIR,item["attachment_path"],as_attachment=False)

@app.route("/files/submission/<int:claim_id>")
@member_or_admin_required
def submission_file_download(claim_id):
    user=current_admin() or current_user()
    item=db().execute("SELECT worker_id,submission_path FROM assignment_claims WHERE id=?",(claim_id,)).fetchone()
    if not item:
        archived=db().execute("SELECT snapshot_json FROM assignment_archives WHERE claim_id=?",(claim_id,)).fetchone()
        if not archived or user["role"]!="admin": return "File not found",404
        try: snapshot=json.loads(archived["snapshot_json"] or "{}")
        except Exception: snapshot={}
        filename=snapshot.get("submission_path","")
    else:
        if user["role"] != "admin" and user["id"] != item["worker_id"]:
            return "Access denied",403
        filename=item["submission_path"]
    if not filename:
        version=db().execute("SELECT pdf_path,uploaded_path,docx_path FROM assignment_submission_versions WHERE claim_id=? ORDER BY version_no DESC LIMIT 1",(claim_id,)).fetchone()
        filename=(version["uploaded_path"] or version["pdf_path"] or version["docx_path"]) if version else ""
    if not filename or not os.path.isfile(os.path.join(UPLOAD_DIR,filename)): return "File not found",404
    return send_from_directory(UPLOAD_DIR,filename,as_attachment=False)

@app.route("/assignment/<int:assignment_id>/question-file")
@member_or_admin_required
def assignment_question_file_download(assignment_id):
    admin=current_admin()
    user=admin or current_user()
    claim=db().execute("SELECT c.id,a.question_file_path FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id WHERE c.assignment_id=? AND c.worker_id=?",
        (assignment_id,user["id"])).fetchone() if not admin else db().execute("SELECT id,question_file_path FROM assignments WHERE id=?",(assignment_id,)).fetchone()
    if not claim or not claim["question_file_path"]:
        return "Question file not found",404
    if not admin and (user["role"]!="tutor" or not user["is_active"] or not user["is_approved"] or not user["whatsapp_verified"]):
        return "Access denied",403
    return send_from_directory(UPLOAD_DIR,claim["question_file_path"],as_attachment=True)

@app.route("/assignment/<int:assignment_id>/work")
@login_required
@roles("tutor")
def assignment_work(assignment_id):
    user=current_user()
    if not user["is_active"] or not user["is_approved"] or not user["whatsapp_verified"]:
        return render_template("account_restricted.html", user=user)
    claim=db().execute("""SELECT c.*,a.title,a.description,a.country,a.region,a.institution,a.client_reference,a.education_level,a.subject,a.client_name,
        a.deadline,a.worker_price,a.attachment_path,a.question_file_path,a.questions_json,a.assigned_level,a.client_id,
        cl.public_id AS client_public_id FROM assignment_claims c
        JOIN assignments a ON a.id=c.assignment_id LEFT JOIN clients cl ON cl.id=a.client_id
        WHERE c.assignment_id=? AND c.worker_id=? AND c.status='claimed'""",(assignment_id,user["id"])).fetchone()
    if claim:
        claim=dict(claim)
    if not claim:
        flash("This task is not in your My Tasks list.", "error")
        return redirect(url_for("my_assignments"))
    if not (claim["started_at"] or "").strip():
        db().execute("UPDATE assignment_claims SET started_at=? WHERE id=? AND COALESCE(started_at,'')=''",
            (datetime.now().isoformat(timespec="seconds"),claim["id"]))
        db().commit()
        claim=db().execute("""SELECT c.*,a.title,a.description,a.country,a.region,a.institution,a.client_reference,a.education_level,a.subject,a.client_name,
            a.deadline,a.worker_price,a.attachment_path,a.question_file_path,a.questions_json,a.assigned_level,a.client_id,
            cl.public_id AS client_public_id FROM assignment_claims c
            JOIN assignments a ON a.id=c.assignment_id LEFT JOIN clients cl ON cl.id=a.client_id
            WHERE c.assignment_id=? AND c.worker_id=? AND c.status='claimed'""",(assignment_id,user["id"])).fetchone()
        if claim:
            claim=dict(claim)
    started=datetime.fromisoformat(claim["started_at"] or claim["claimed_at"]) if (claim["started_at"] or claim["claimed_at"]) else datetime.now()
    elapsed=max(0,int((datetime.now()-started).total_seconds()))
    try:
        claim["questions"] = json.loads(claim["questions_json"] or "[]")
        if not isinstance(claim["questions"], list): claim["questions"] = []
    except (TypeError, ValueError): claim["questions"] = []
    try:
        claim["answers"] = json.loads(claim["answers_json"] or "{}")
        if not isinstance(claim["answers"], dict): claim["answers"] = {}
    except (TypeError, ValueError): claim["answers"] = {}
    try:
        deadline_remaining_seconds=max(0,int((datetime.fromisoformat(claim["deadline"])-datetime.now()).total_seconds())) if claim["deadline"] else None
    except (TypeError,ValueError):
        deadline_remaining_seconds=None
    return render_template("assignment_work.html", user=user, claim=claim, elapsed_seconds=elapsed,
        deadline_remaining_seconds=deadline_remaining_seconds)

@app.route("/assignment/<int:assignment_id>/save", methods=["POST"])
@login_required
@roles("tutor")
def assignment_save_progress(assignment_id):
    """Save an in-progress task draft only; never submit it or create earnings."""
    user = current_user()
    if not user["is_active"] or not user["is_approved"] or not user["whatsapp_verified"]:
        return render_template("account_restricted.html", user=user)

    # Parse multipart/form data explicitly so malformed browser uploads produce
    # an actionable message rather than an unexplained HTTP 400 page.
    try:
        upload = request.files.get("submission")
        note = (request.form.get("submission_note") or "").strip()[:2000]
        submitted_answers = {
            key[7:]: value.strip()[:5000]
            for key, value in request.form.items()
            if key.startswith("answer_")
        }
    except BadRequest:
        app.logger.exception("Malformed save-progress form for assignment %s, worker %s", assignment_id, user["id"])
        flash("Acadexa could not read this save request. Refresh the task page and try again. If you selected a file, choose it again before saving.", "error")
        return redirect(url_for("assignment_work", assignment_id=assignment_id))

    claim = db().execute(
        "SELECT id,status,submission_path,answers_json,submission_note FROM assignment_claims WHERE assignment_id=? AND worker_id=?",
        (assignment_id, user["id"]),
    ).fetchone()
    if not claim or claim["status"] != "claimed":
        flash("This task can no longer be saved because it is no longer in progress.", "error")
        return redirect(url_for("my_assignments"))

    path = claim["submission_path"] or ""
    new_path = ""
    if upload and upload.filename:
        filename = secure_filename(upload.filename)
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if ext not in {"pdf", "doc", "docx", "jpg", "jpeg", "png", "webp"}:
            flash("Use PDF, DOC, DOCX or an image file when saving progress.", "error")
            return redirect(url_for("assignment_work", assignment_id=assignment_id))
        new_path = f"draft_{user['id']}_{assignment_id}_{secrets.token_hex(6)}_{filename}"
        try:
            upload.save(os.path.join(UPLOAD_DIR, new_path))
        except Exception:
            app.logger.exception("Unable to store draft upload for assignment %s, worker %s", assignment_id, user["id"])
            flash("The answer file could not be saved. Check the file and try again.", "error")
            return redirect(url_for("assignment_work", assignment_id=assignment_id))
        path = new_path

    try:
        # Preserve earlier answers when a worker saves only one changed answer.
        try:
            existing_answers = json.loads(claim["answers_json"] or "{}")
        except (TypeError, ValueError):
            existing_answers = {}
        if not isinstance(existing_answers, dict):
            existing_answers = {}
        existing_answers.update(submitted_answers)
        saved_note = note if note else (claim["submission_note"] or "")

        db().execute(
            "UPDATE assignment_claims SET submission_path=?,submission_note=?,answers_json=? WHERE id=? AND status='claimed'",
            (path, saved_note, json.dumps(existing_answers, ensure_ascii=False), claim["id"]),
        )
        db().commit()
    except Exception:
        db().rollback()
        if new_path:
            try:
                os.remove(os.path.join(UPLOAD_DIR, new_path))
            except OSError:
                pass
        app.logger.exception("Save progress failed for assignment %s, worker %s", assignment_id, user["id"])
        flash("Acadexa could not save your progress because of a database or file error. Your task has not been submitted. Please retry; if it continues, contact the administrator.", "error")
        return redirect(url_for("assignment_work", assignment_id=assignment_id))

    flash("Your progress has been saved. The task remains in progress and has NOT been submitted to the client.", "success")
    return redirect(url_for("assignment_work", assignment_id=assignment_id))

@app.route("/assignment/<int:assignment_id>/discard", methods=["POST"])
@login_required
@roles("tutor")
def assignment_discard(assignment_id):
    user=current_user()
    claim=db().execute("SELECT id,submission_path,status FROM assignment_claims WHERE assignment_id=? AND worker_id=?",(assignment_id,user["id"])).fetchone()
    if not claim or claim["status"]!='claimed':
        flash("Only unfinished assignments can be discarded.", "error")
    else:
        db().execute("DELETE FROM assignment_claims WHERE id=?",(claim["id"],))
        db().commit()
        if claim["submission_path"]:
            try: os.remove(os.path.join(UPLOAD_DIR,claim["submission_path"]))
            except OSError: pass
        flash("Assignment discarded and released for another worker. It does not count toward your submission limit.", "success")
    return redirect(url_for("tutor_dashboard"))

@app.route("/my-assignments")
@app.route("/my-tasks")
@login_required
@roles("tutor")
def my_assignments():
    user=current_user()
    if not user.get("whatsapp_verified"):
        return redirect(url_for("whatsapp_activation"))
    if not user["is_active"] or not user["is_approved"]:
        return render_template("account_restricted.html", user=user)
    # Education selection is managed from the worker profile, not the My Tasks page.
    # Education selection can be completed later from the profile. Allocation
    # eligibility still requires at least one saved level before work is assigned.
    rows=db().execute("""SELECT c.*,a.title,a.description,a.country,a.education_level,a.subject,a.client_name,
        a.client_id,cl.public_id AS client_public_id,a.assigned_level,a.deadline,a.worker_price,a.attachment_path,
        e.status AS earning_status,e.amount AS earned_amount,e.approved_amount AS approved_amount,
        (SELECT COALESCE(SUM(wa.amount),0) FROM withdrawal_earning_allocations wa WHERE wa.earning_id=e.id) AS paid_amount,
        (SELECT bi.status FROM billing_batch_items bi WHERE bi.claim_id=c.id ORDER BY bi.id DESC LIMIT 1) AS billing_status,
        ab.batch_ref AS batch_ref
        FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id
        LEFT JOIN clients cl ON cl.id=a.client_id
        LEFT JOIN assignment_earnings e ON e.assignment_id=a.id AND e.worker_id=c.worker_id
        LEFT JOIN allocation_batch_items abi ON abi.assignment_id=a.id
        LEFT JOIN allocation_batches ab ON ab.id=abi.batch_id
        WHERE c.worker_id=? AND c.status='claimed' ORDER BY c.id DESC""",(user["id"],)).fetchall()
    now_dt=datetime.now()
    task_cards=[]
    for row in rows:
        card=dict(row)
        try:
            remaining=int((datetime.fromisoformat(card["deadline"])-now_dt).total_seconds()) if card["deadline"] else None
        except (ValueError,TypeError):
            remaining=None
        if remaining is None:
            card["remaining_label"]="Not set"
        elif remaining<0:
            overdue=abs(remaining); card["remaining_label"]=f"Overdue by {overdue//3600}h {(overdue%3600)//60}m"
        else:
            card["remaining_label"]=f"{remaining//3600}h {(remaining%3600)//60}m remaining"
        card["remaining_seconds"]=remaining
        task_cards.append(card)
    next_level=min(5,int(user["premium_level"] or 0)+1)
    contact_row=db().execute("SELECT setting_value FROM app_settings WHERE setting_key='help_desk_contact'").fetchone()
    contact_number=contact_row["setting_value"] if contact_row else os.environ.get("ACADEXA_HELP_DESK_NUMBER","0753209886")
    level_history=db().execute("SELECT from_level,to_level,points_awarded,stars_awarded,created_at FROM worker_level_history WHERE worker_id=? ORDER BY id DESC",(user["id"],)).fetchall()
    try:
        paid_client_popup=db().execute("""SELECT * FROM notifications WHERE worker_id=? AND is_read=0
            AND notification_type='paid_client' ORDER BY id DESC LIMIT 1""",(user["id"],)).fetchone()
    except Exception:
        paid_client_popup=None
    show_level0_upgrade=(request.args.get("level0_upgrade")=="1" and int(user["premium_level"] or 0)==0)
    return render_template("my_tasks.html",user=user,claims=task_cards,limit_state=assignment_limit_state(user["id"]),
        next_level=next_level,now=datetime.now(),contact_number=contact_number,level_history=level_history,
        paid_client_popup=paid_client_popup,show_level0_upgrade=show_level0_upgrade)

@app.route("/my-tasks/history")
@login_required
@roles("tutor")
def worker_task_history():
    """Worker-facing history from submission through review, billing, approval and payout."""
    worker=current_user()
    rows=db().execute("""SELECT c.id AS claim_id,c.assignment_id,c.status,c.submitted_at,c.completed_at,
        a.title,a.subject,a.client_name,a.client_reference,a.worker_price,a.deadline,
        cl.public_id AS client_public_id,e.id AS earning_id,e.amount AS earned_amount,
        e.approved_amount,e.status AS earning_status,e.billed_at,e.available_at,
        (SELECT bi.status FROM billing_batch_items bi WHERE bi.claim_id=c.id ORDER BY bi.id DESC LIMIT 1) AS billing_record_status,
        (SELECT bi.rejection_reason FROM billing_batch_items bi WHERE bi.claim_id=c.id AND bi.status='rejected' ORDER BY bi.id DESC LIMIT 1) AS billing_rejection_reason,
        (SELECT COALESCE(SUM(wa.amount),0) FROM withdrawal_earning_allocations wa WHERE wa.earning_id=e.id) AS paid_amount
        FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id
        LEFT JOIN clients cl ON cl.id=a.client_id
        LEFT JOIN assignment_earnings e ON e.assignment_id=c.assignment_id AND e.worker_id=c.worker_id
        WHERE c.worker_id=? AND c.status IN ('submitted','completed','billed')
        ORDER BY COALESCE(c.completed_at,c.submitted_at,c.claimed_at) DESC,c.id DESC""",(worker["id"],)).fetchall()
    history=[]
    for row in rows:
        item=dict(row)
        amount=float(item.get("earned_amount") or item.get("worker_price") or 0)
        approved=float(item.get("approved_amount") or 0)
        paid=float(item.get("paid_amount") or 0)
        if item.get("status")=="submitted":
            label="Submitted · awaiting administrator review"
        elif item.get("billing_record_status")=="rejected":
            label="Billing rejected · "+str(item.get("billing_rejection_reason") or "Contact Acadexa support")
        elif not item.get("earning_id"):
            label="Marked Well Done · billing pending"
        elif approved<=0:
            label="Billed · awaiting payment approval"
        elif paid>=amount and amount>0:
            label="Paid"
        elif paid>0:
            label="Partially paid"
        elif approved>=amount and amount>0:
            label="Available balance · withdrawal not yet paid"
        else:
            label="Partially approved · balance pending"
        item["progress_label"]=label
        history.append(item)
    return render_template("worker_task_history.html",history=history)

@app.route("/notifications")
@login_required
@roles("tutor")
def worker_notifications():
    rows=db().execute("SELECT * FROM notifications WHERE worker_id=? ORDER BY created_at DESC",(current_user()["id"],)).fetchall()
    return render_template("notifications.html", notifications=rows)

@app.route("/notifications/feed")
@login_required
@roles("tutor")
def notification_feed():
    rows=db().execute("SELECT id,event_key,title,body,target_url,is_read,created_at,notification_type FROM notifications WHERE worker_id=? ORDER BY created_at DESC LIMIT 50",(current_user()["id"],)).fetchall()
    return jsonify([dict(r) for r in rows])

@app.route("/notifications/unread-count")
@login_required
@roles("tutor")
def notification_unread_count():
    count=db().execute("SELECT COUNT(*) FROM notifications WHERE worker_id=? AND is_read=0",(current_user()["id"],)).fetchone()[0]
    return jsonify({"count":int(count)})

@app.route("/notifications/read-all",methods=["POST"])
@login_required
@roles("tutor")
def notifications_mark_all_read():
    db().execute("UPDATE notifications SET is_read=1 WHERE worker_id=? AND is_read=0",(current_user()["id"],))
    db().commit()
    flash("All notifications marked as read.","success")
    return redirect(url_for("worker_notifications"))

@app.route("/notifications/<int:notification_id>/read", methods=["POST"])
@login_required
@roles("tutor")
def notification_mark_read(notification_id):
    db().execute("UPDATE notifications SET is_read=1 WHERE id=? AND worker_id=?",(notification_id,current_user()["id"]))
    db().commit()
    return redirect(request.form.get("next") or url_for("worker_notifications"))

@app.route("/assignments/save/<int:assignment_id>", methods=["POST"])
@login_required
@roles("tutor")
def save_assignment(assignment_id):
    flash("Saved-task/catalogue functionality has been retired. Use My Tasks for work allocated to you.", "info")
    return redirect(url_for("my_assignments"))

@app.route("/assignments/save/<int:assignment_id>/remove", methods=["POST"])
@login_required
@roles("tutor")
def remove_saved_assignment(assignment_id):
    db().execute("DELETE FROM assignment_saves WHERE assignment_id=? AND worker_id=?",(assignment_id,current_user()["id"]))
    db().commit()
    remaining=int(db().execute("SELECT COUNT(*) FROM assignment_saves WHERE worker_id=?",(current_user()["id"],)).fetchone()[0] or 0)
    flash("Legacy saved-task bookmark removed.", "success")
    return redirect(url_for("my_assignments"))

@app.route("/assignment/<int:assignment_id>")
@login_required
@roles("tutor")
def assignment_detail(assignment_id):
    user=current_user()
    assignment=db().execute("""SELECT a.* FROM assignments a JOIN assignment_claims c ON c.assignment_id=a.id
        WHERE a.id=? AND c.worker_id=?""",(assignment_id,user["id"])).fetchone()
    if not assignment:
        flash("This task has not been allocated to your account.", "error")
        return redirect(url_for("my_assignments"))
    try:
        assignment["questions"] = json.loads(assignment["questions_json"] or "[]")
        if not isinstance(assignment["questions"], list): assignment["questions"] = []
    except (TypeError, ValueError): assignment["questions"] = []
    existing=db().execute("SELECT id,status FROM assignment_claims WHERE assignment_id=? AND worker_id=?",(assignment_id,user["id"])).fetchone()
    if existing and existing["status"]=="claimed":
        return redirect(url_for("assignment_work",assignment_id=assignment_id))
    if existing and existing["status"] in ("submitted","completed","billed"):
        return redirect(url_for("my_assignments"))
    claimed_by_other=db().execute("SELECT id FROM assignment_claims WHERE assignment_id=? AND status IN ('claimed','submitted','billed')",(assignment_id,)).fetchone()
    if claimed_by_other:
        flash("This assignment has already been claimed by another worker.","error")
        return redirect(url_for("browse_clients"))
    return render_template("assignment_detail.html",user=user,assignment=assignment,existing=existing,
        limit_state=assignment_limit_state(user["id"]))

@app.route("/assignment/<int:assignment_id>/claim", methods=["POST"])
@login_required
@roles("tutor")
def assignment_claim(assignment_id):
    flash("Workers cannot claim tasks from a public catalogue. Acadexa allocates tasks to your My Tasks page.", "info")
    return redirect(url_for("my_assignments"))

@app.route("/assignment/<int:assignment_id>/submit", methods=["POST"])
@login_required
@roles("tutor")
def assignment_submit(assignment_id):
    user=current_user()
    if not user["is_active"] or not user["is_approved"]:
        return render_template("account_restricted.html",user=user)
    if not user["whatsapp_verified"]:
        return redirect(url_for("whatsapp_activation"))
    db().execute("SELECT id FROM users WHERE id=? FOR UPDATE",(user["id"],)).fetchone()
    claim=db().execute("""SELECT c.id,c.submission_path,c.status,c.answers_json,c.late_points_deducted,a.title,a.worker_price,a.deadline,a.client_email FROM assignment_claims c
        JOIN assignments a ON a.id=c.assignment_id WHERE c.assignment_id=? AND c.worker_id=? AND c.status='claimed'""",(assignment_id,user["id"])).fetchone()
    upload=request.files.get("submission")
    if not claim:
        flash("This task is not currently in your unfinished work.", "error")
        return redirect(url_for("tutor_dashboard"))
    stored=claim["submission_path"] or ""
    latest_saved_version=db().execute("SELECT pdf_path FROM assignment_submission_versions WHERE claim_id=? ORDER BY version_no DESC LIMIT 1",(claim["id"],)).fetchone()
    if latest_saved_version and stored and stored==latest_saved_version["pdf_path"]:
        stored=""
    if upload and upload.filename:
        filename=secure_filename(upload.filename)
        ext=filename.rsplit(".",1)[-1].lower() if "." in filename else ""
        if ext not in {"pdf","doc","docx","ppt","pptx","xls","xlsx","txt","zip","jpg","jpeg","png","webp"}:
            flash("Unsupported file type. Upload PDF, DOCX, an image or a supported document.", "error")
            return redirect(url_for("assignment_work",assignment_id=assignment_id))
        stored=f"submission_{user['id']}_{assignment_id}_{secrets.token_hex(5)}_{filename}"
        upload.save(os.path.join(UPLOAD_DIR,stored))
    answers={k[7:]:v.strip()[:5000] for k,v in request.form.items() if k.startswith("answer_")}
    try:
        saved_answers=json.loads(claim["answers_json"] or "{}")
    except (TypeError,ValueError):
        saved_answers={}
    has_saved_answers=any(str(value).strip() for value in saved_answers.values()) if isinstance(saved_answers,dict) else False
    has_new_answers=any(str(value).strip() for value in answers.values())
    if not stored and not has_new_answers and not has_saved_answers:
        flash("Enter at least one answer or upload an answer file before submitting.", "error")
        return redirect(url_for("assignment_work",assignment_id=assignment_id))
    note=(request.form.get("submission_note") or "").strip()[:2000]
    now=datetime.now().isoformat(timespec="seconds")
    updated=db().execute("""UPDATE assignment_claims SET status='submitted',submitted_at=?,submission_path=?,answers_json=?,
        submission_note=CASE WHEN ?='' THEN submission_note ELSE ? END WHERE id=? AND status='claimed'""",
        (now,stored,json.dumps(answers,ensure_ascii=False) if answers else (claim["answers_json"] or "{}"),note,note,claim["id"]))
    if updated.rowcount != 1:
        db().rollback()
        flash("This task has already been submitted.", "error")
        return redirect(url_for("my_assignments"))
    late_deduction=False
    try:
        deadline_dt=datetime.fromisoformat(claim["deadline"]) if claim["deadline"] else None
        submitted_dt=datetime.fromisoformat(now)
        if deadline_dt and submitted_dt>deadline_dt and not int(claim["late_points_deducted"] or 0):
            db().execute("UPDATE assignment_claims SET late_points_deducted=1 WHERE id=? AND late_points_deducted=0",(claim["id"],))
            loyalty_adjustment(user["id"],-2,"Task submitted after deadline",claim["id"])
            late_deduction=True
    except Exception:
        db().rollback()
        app.logger.exception("Late submission loyalty adjustment failed")
        flash("Submission could not be finalized. Please retry; your task remains available.", "error")
        return redirect(url_for("assignment_work",assignment_id=assignment_id))
    try:
        answers_for_file = answers if answers else json.loads(claim["answers_json"] or "{}")
    except Exception:
        answers_for_file = answers
    version_no=save_submission_documents(claim["id"],user["id"],assignment_id,answers_for_file,stored)
    latest_version=db().execute("SELECT pdf_path FROM assignment_submission_versions WHERE claim_id=? AND version_no=?",(claim["id"],version_no)).fetchone()
    if not stored and latest_version and latest_version["pdf_path"]:
        db().execute("UPDATE assignment_claims SET submission_path=? WHERE id=?",(latest_version["pdf_path"],claim["id"]))
    db().commit()
    create_worker_notification(user["id"],f"task-submitted-{claim['id']}","Task submitted",
        f"Your task '{claim['title']}' was submitted successfully and is awaiting client review.",
        url_for("worker_task_history"))
    create_client_notification_for_email(claim["client_email"],f"client-task-submitted-{claim['id']}","A task has been submitted",
        f"Your task '{claim['title']}' has been submitted through Acadexa and is ready for review.")
    if claim["client_email"]:
        try:
            sent,info=issue_client_confirmation_link(claim["id"],claim["client_email"],claim["title"])
            if not sent: app.logger.warning("Client review link email was not sent for claim %s: %s",claim["id"],info)
        except Exception:
            app.logger.exception("Could not issue client review link for claim %s",claim["id"])
    if late_deduction:
        create_worker_notification(user["id"],f"late-task-deduction-{claim['id']}","Late submission: 2 loyalty points deducted",
            "Your task was submitted after its deadline. Two loyalty points have been deducted once for this task.",url_for("my_assignments"))
    flash("Your task has been submitted to Acadexa for client review." + (" Two loyalty points were deducted because it was submitted after the deadline." if late_deduction else ""), "success")
    return redirect(url_for("my_assignments",level0_upgrade=1) if int(user["premium_level"] or 0)==0 else url_for("my_assignments"))

@app.route("/apply/<int:client_id>", methods=["POST"])
@login_required
@roles("tutor")
def apply(client_id):
    flash("Client applications have been replaced by assignment selection.", "info")
    return redirect(url_for("browse_clients"))

@app.route("/application/<int:app_id>/cancel", methods=["POST"])
@login_required
@roles("tutor")
def cancel_application(app_id):
    flash("The old client application workflow is no longer used.", "info")
    return redirect(url_for("tutor_dashboard"))

@app.route("/admin/applications/active-ids")
@admin_required
def admin_application_active_ids():
    ids = [row["id"] for row in db().execute("SELECT id FROM applications ORDER BY id DESC").fetchall()]
    response = jsonify({"ids": ids})
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response

@app.route("/admin/activate", methods=["GET", "POST"])
def admin_activate():
    """One-time admin activation using the password configured in the local .env file."""
    if current_admin():
        admin = current_admin()
        if not (admin["admin_security_question"] or "").strip():
            return redirect(url_for("admin_security_question"))
        return redirect(url_for("admin_dashboard"))
    configured_password = os.environ.get("ADMIN_PASSWORD", "").strip()
    error = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        supplied_password = request.form.get("password", "")
        if username != "admin":
            error = "Use the setup username: admin."
        elif not configured_password or configured_password.startswith("replace-with-"):
            error = "Admin activation is not configured. Set a real ADMIN_PASSWORD in your .env file, then restart Acadexa."
        elif not secrets.compare_digest(supplied_password, configured_password):
            error = "The setup password does not match ADMIN_PASSWORD in your .env file."
        else:
            conn = db()
            existing = conn.execute("SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
            password_hash = generate_password_hash(configured_password)
            now = datetime.now().isoformat(timespec="minutes")
            if existing:
                admin_id = existing["id"]
                conn.execute("UPDATE users SET username='admin', email='admin@acadexa.local', password_hash=?, admin_security_question='', admin_security_answer_hash='' WHERE id=?", (password_hash, admin_id))
            else:
                conn.execute("INSERT INTO users(username,email,password_hash,role,full_name,is_approved,payment_status,created_at,admin_security_question,admin_security_answer_hash) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             ("admin", "admin@acadexa.local", password_hash, "admin", "Site Administrator", 1, "paid", now, "", ""))
                admin_id = conn.execute("SELECT id FROM users WHERE role='admin' AND username='admin'").fetchone()["id"]
            conn.commit()
            session.clear()
            session["admin_id"] = admin_id
            flash("Administrator activated. Set your security question to enter the control room.", "success")
            return redirect(url_for("admin_security_question"))
    return render_template("admin_activate.html", error=error)



@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    # If already signed in as admin, go straight to the control room.
    if current_admin():
        return redirect(url_for("admin_dashboard"))
    if request.method == "POST":
        identity = request.form.get("identity", "").strip()
        password = request.form.get("password", "")
        admin = db().execute(
            "SELECT * FROM users WHERE role='admin' AND (username=? OR email=?)",
            (identity, identity.lower())
        ).fetchone()
        if admin and check_password_hash(admin["password_hash"], password):
            session.clear()
            session["admin_id"] = admin["id"]
            flash("Administrator sign-in successful.", "success")
            return redirect(url_for("admin_dashboard"))
        flash("Invalid administrator username/email or password.", "error")
    return render_template("admin_login.html")

@app.route("/admin/forgot-password", methods=["GET", "POST"])
def admin_forgot_password():
    question = ""
    identity = ""
    if request.method == "POST":
        identity = request.form.get("identity", "").strip()
        # The first submit only loads the saved question; it must not try to validate an answer yet.
        if not request.form.get("lookup"):
            answer = request.form.get("answer", "").strip().casefold()
            new_password = request.form.get("new_password", "")
            confirm = request.form.get("confirm_password", "")
            admin = db().execute("SELECT * FROM users WHERE role='admin' AND (username=? OR email=?)", (identity, identity.lower())).fetchone()
            if not admin:
                flash("Administrator account was not found. Check the username or email.", "error")
            elif not (admin["admin_security_question"] or "").strip() or not (admin["admin_security_answer_hash"] or "").strip():
                flash("A security question has not been configured yet. Sign in using your administrator setup credentials, then set one in Admin Security Settings.", "error")
            elif not check_password_hash(admin["admin_security_answer_hash"], answer):
                flash("The security answer is incorrect.", "error")
            elif len(new_password) < 10:
                flash("Choose a new password with at least 10 characters.", "error")
            elif new_password != confirm:
                flash("The new passwords do not match.", "error")
            else:
                db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new_password), admin["id"]))
                db().commit()
                flash("Administrator password reset successfully. You can now sign in.", "success")
                return redirect(url_for("admin_login"))
    if request.method == "GET":
        identity = request.args.get("identity", "").strip()
    if identity:
        row = db().execute("SELECT admin_security_question FROM users WHERE role='admin' AND (username=? OR email=?)", (identity, identity.lower())).fetchone()
        if row: question = row["admin_security_question"] or ""
    return render_template("admin_forgot_password.html", question=question, identity=identity)

@app.route("/admin/security-question", methods=["GET", "POST"])
@admin_required
def admin_security_question():
    admin = current_admin()
    if request.method == "POST":
        current = request.form.get("current_password", "")
        question = request.form.get("question", "").strip()
        answer = request.form.get("answer", "").strip().casefold()
        if not check_password_hash(admin["password_hash"], current):
            flash("Enter your current administrator password to save recovery settings.", "error")
        elif len(question) < 8 or len(answer) < 2:
            flash("Enter a clear security question (at least 8 characters) and an answer.", "error")
        else:
            db().execute("UPDATE users SET admin_security_question=?, admin_security_answer_hash=? WHERE id=?",
                         (question, generate_password_hash(answer), admin["id"]))
            db().commit()
            flash("Admin security question saved. Keep the answer memorable and private.", "success")
            return redirect(url_for("admin_dashboard"))
    return render_template("admin_security_question.html", admin=admin)

@app.route("/admin/change-password", methods=["GET", "POST"])
@admin_required
def admin_change_password():
    admin = current_admin()
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        if not check_password_hash(admin["password_hash"], current):
            flash("Current password is incorrect.", "error")
        elif len(new) < 8:
            flash("New password must be at least 8 characters.", "error")
        elif new != confirm:
            flash("New passwords do not match.", "error")
        else:
            db().execute("UPDATE users SET password_hash=? WHERE id=?",
                         (generate_password_hash(new), admin["id"]))
            db().commit()
            flash("Administrator password changed successfully.", "success")
            return redirect(url_for("admin_dashboard"))
    return render_template("admin_change_password.html")

@app.route("/admin/logout")
def admin_logout():
    session.pop("admin_id", None)
    flash("Administrator signed out.", "success")
    return redirect(url_for("admin_login"))

def get_withdrawal_window_settings():
    """Read the admin-configurable withdrawal schedule, with safe defaults."""
    defaults = {"withdrawal_days": "1,4", "withdrawal_start": "14:00", "withdrawal_end": "22:00", "withdrawal_enabled": "1"}
    rows = db().execute("SELECT setting_key, setting_value FROM app_settings WHERE setting_key IN ('withdrawal_days','withdrawal_start','withdrawal_end','withdrawal_enabled')").fetchall()
    values = dict(defaults)
    values.update({row[0]: row[1] for row in rows})
    try:
        days = sorted({int(x) for x in values["withdrawal_days"].split(",") if x.strip() and 0 <= int(x) <= 6})
    except (ValueError, TypeError):
        days = [1, 4]
    def valid_time(value, fallback):
        try:
            datetime.strptime(value, "%H:%M")
            return value
        except (ValueError, TypeError):
            return fallback
    start = valid_time(values.get("withdrawal_start"), "14:00")
    end = valid_time(values.get("withdrawal_end"), "22:00")
    enabled = values.get("withdrawal_enabled", "1") == "1"
    return {"days": days, "start": start, "end": end, "enabled": enabled}

@app.route("/admin/withdrawal-window", methods=["POST"])
@admin_required
def admin_update_withdrawal_window():
    selected_days = request.form.getlist("days")
    try:
        days = sorted({int(day) for day in selected_days if 0 <= int(day) <= 6})
    except (TypeError, ValueError):
        days = []
    start = (request.form.get("start_time") or "").strip()
    end = (request.form.get("end_time") or "").strip()
    try:
        start_dt = datetime.strptime(start, "%H:%M")
        end_dt = datetime.strptime(end, "%H:%M")
        if start_dt >= end_dt:
            raise ValueError
    except ValueError:
        flash("Choose valid opening and closing times. The closing time must be later than the opening time on the same day.", "error")
        return redirect(url_for("admin_dashboard") + "#withdrawal-window")
    enabled = "1" if request.form.get("enabled") == "1" else "0"
    values = {"withdrawal_days": ",".join(map(str, days)), "withdrawal_start": start, "withdrawal_end": end, "withdrawal_enabled": enabled}
    for key, value in values.items():
        db().execute("INSERT INTO app_settings(setting_key,setting_value) VALUES(?,?) ON CONFLICT(setting_key) DO UPDATE SET setting_value=EXCLUDED.setting_value", (key, value))
    db().commit()
    flash("Withdrawal window settings saved. " + ("Withdrawals are enabled on the selected schedule." if enabled == "1" else "Withdrawals are currently paused."), "success")
    return redirect(url_for("admin_dashboard") + "#withdrawal-window")

@app.route("/admin/exchange-rate", methods=["POST"])
@admin_required
def admin_update_exchange_rate():
    """Save the administrator-controlled USD to KSh dashboard display rate."""
    raw_value = (request.form.get("usd_kes_rate") or "").strip()
    try:
        rate = float(raw_value)
        if not (1 <= rate <= 10000):
            raise ValueError()
    except (TypeError, ValueError):
        flash("Enter a valid USD to KSh exchange rate between 1 and 10,000.", "error")
        return redirect(url_for("admin_dashboard") + "#exchange-rate")

    db().execute(
        "INSERT INTO app_settings(setting_key,setting_value) VALUES('usd_kes_rate',?) "
        "ON CONFLICT(setting_key) DO UPDATE SET setting_value=EXCLUDED.setting_value",
        (f"{rate:.4f}",),
    )
    db().commit()
    flash(f"Dashboard exchange rate saved: 1 USD = KSh {rate:,.2f}. Assignment prices remain in USD.", "success")
    return redirect(url_for("admin_dashboard") + "#exchange-rate")


@app.route("/admin/activation-fee", methods=["POST"])
@admin_required
def admin_update_activation_fee():
    raw_value = (request.form.get("activation_fee_kes") or "").strip()
    try:
        amount = int(raw_value)
        if amount < 1 or amount > 100000:
            raise ValueError()
    except ValueError:
        flash("Enter a whole-number activation fee between KSh 1 and KSh 100,000.", "error")
        return redirect(url_for("admin_dashboard") + "#activation-fee")
    db().execute("INSERT INTO app_settings(setting_key,setting_value) VALUES('activation_fee_kes',?) ON CONFLICT(setting_key) DO UPDATE SET setting_value=EXCLUDED.setting_value", (str(amount),))
    db().commit()
    flash(f"Activation fee updated to KSh {amount:,}. Valid promo codes now receive a 40% discount.", "success")
    return redirect(url_for("admin_dashboard") + "#activation-fee")


@app.route("/payment-receipt", methods=["GET", "POST"])
@login_required
@roles("tutor", "client")
def submit_payment_receipt():
    """Capture a user-pasted M-Pesa confirmation SMS; admin must still verify it."""
    user = current_user()
    if request.method == "POST":
        receipt_text = (request.form.get("receipt_text") or "").strip()
        match = re.search(r"\b([A-Z0-9]{10})\s+Confirmed\b", receipt_text, re.IGNORECASE)
        if not receipt_text or not match:
            flash("We could not find a 10-character M-Pesa transaction code followed by 'Confirmed'. Paste the full confirmation SMS.", "error")
        else:
            extracted_code = match.group(1).upper()
            conn = db()
            # A receipt code must not be attached to multiple payment records.
            code_owner = conn.execute(
                "SELECT id,user_id,status FROM payments WHERE UPPER(COALESCE(mpesa_transaction_code,''))=? LIMIT 1",
                (extracted_code,)
            ).fetchone()
            if code_owner and (not (code_owner["user_id"] == user["id"] and code_owner["status"] == "paid")):
                flash("That M-Pesa transaction code is already recorded against another payment or is awaiting verification. Contact Acadexa Help Desk if you believe this is an error.", "error")
                return redirect(url_for("submit_payment_receipt"))
            existing = conn.execute(
                """SELECT id,notes FROM payments
                   WHERE user_id=? AND payment_type IN ('activation','client_activation','manual_activation_receipt')
                   ORDER BY id DESC LIMIT 1""", (user["id"],)
            ).fetchone()
            if existing:
                try:
                    notes_data = json.loads(existing["notes"] or "{}")
                    if not isinstance(notes_data, dict):
                        notes_data = {}
                except (ValueError, TypeError):
                    notes_data = {}
                notes_data["user_submitted_receipt_sms"] = receipt_text
                notes_data["receipt_code_submitted_at"] = datetime.now().isoformat(timespec="seconds")
                conn.execute("UPDATE payments SET mpesa_transaction_code=?, notes=? WHERE id=?",
                             (extracted_code, json.dumps(notes_data), existing["id"]))
            else:
                now = datetime.now().isoformat(timespec="seconds")
                fee = activation_fee_details("Kenya", False)
                conn.execute(
                    """INSERT INTO payments
                    (user_id,amount,payment_type,status,reference,notes,payment_method,created_at,currency,base_amount_kes,exchange_rate,mpesa_transaction_code)
                    VALUES(?,?,?,'pending',?,?,?,?,?,?,?,?)""",
                    (user["id"], fee["amount"], "manual_activation_receipt", extracted_code,
                     json.dumps({"user_submitted_receipt_sms": receipt_text,
                                 "notice": "Receipt supplied by user; awaiting admin verification."}),
                     "M-Pesa receipt SMS", now, "KES", fee["base_amount_kes"], 1.0, extracted_code)
                )
            conn.commit()
            if code_owner and code_owner["user_id"] == user["id"] and code_owner["status"] == "paid":
                conn.execute("UPDATE users SET payment_status='paid' WHERE id=?", (user["id"],))
                conn.commit()
                flash("This transaction code already belongs to your confirmed payment. Your account is unlocked.", "success")
                return redirect(url_for("dashboard"))
            flash(f"M-Pesa transaction code {extracted_code} saved for admin review. A pasted SMS cannot independently prove payment; your account unlocks automatically when Safaricom's callback confirms payment.", "success")
            return redirect(url_for("submit_payment_receipt"))
    latest = db().execute(
        """SELECT mpesa_transaction_code,status,created_at FROM payments
           WHERE user_id=? AND payment_type IN ('activation','client_activation','manual_activation_receipt')
           ORDER BY id DESC LIMIT 1""", (user["id"],)
    ).fetchone()
    return render_template("payment_receipt.html", user=user, latest_payment=latest)


@app.route("/admin/assignments/seed-catalog", methods=["POST"])
@admin_required
def admin_seed_assignment_catalog():
    """Install/update a 1,000-item country-localized assignment catalogue."""
    import random
    marker="ACADEXA_CATALOG_V2"
    installed_v2=int(db().execute("SELECT COUNT(*) FROM assignments WHERE client_reference=?",(marker,)).fetchone()[0] or 0)
    countries=["United Kingdom","Ireland","Malta","Cyprus","India","Pakistan","Philippines","Singapore","Malaysia","Bangladesh","Sri Lanka","Brunei","Hong Kong","United States","Canada","Australia","New Zealand"]
    levels=["Secondary / High School","College / Diploma","Undergraduate"]
    subjects=["Mathematics","English Language","Biology","Chemistry","Physics","Computer Science","Information Technology","Business Studies","Accounting","Economics","Geography","History","Civic Education","Agriculture","Environmental Science","Psychology","Sociology","Education","Public Health","Statistics","Research Methods","Marketing","Project Management","Literature","Supply Chain Management"]
    local_names={
      "Kenya":("Akinyi, Wanjiku, Njeri, Nyambura, Atieno, Chebet, Amina, Wambui, Muthoni, Zawadi, Kamau, Mwangi, Otieno, Kiptoo, Mutua, Barasa, Ochieng, Kariuki, Maina, Kibet".split(", "),"Njoroge, Mwangi, Otieno, Kamau, Kipchoge, Wekesa, Mutua, Kibet, Barasa, Maina".split(", ")),
      "Uganda":("Nabirye, Nakato, Namusoke, Achen, Akello, Atim, Babirye, Nakitto, Kato, Mugisha, Ssemanda, Okello, Ouma, Kintu, Tumusiime, Byaruhanga, Ssekandi, Mwesigwa, Baluku, Lwanga".split(", "),"Mugisha, Okello, Kato, Ssemanda, Kintu, Tumusiime, Byaruhanga, Mwesigwa, Baluku, Lwanga".split(", ")),
      "Tanzania":("Neema, Asha, Rehema, Zawadi, Upendo, Fatuma, Zuhura, Halima, Nuru, Mwanaidi, Juma, Mwakalinga, Mushi, Msuya, Mtemi, Mhando, Mwita, Mrema, Massawe, Nyerere".split(", "),"Juma, Mwakalinga, Mushi, Msuya, Mtemi, Mhando, Mwita, Mrema, Massawe, Nyerere".split(", ")),
      "Rwanda":("Aline, Claudine, Diane, Immaculee, Sandrine, Uwase, Keza, Diane, Jean, Emmanuel, Eric, Patrick, Ndayisenga, Habimana, Uwimana, Nkurunziza, Mukamana, Kayitesi, Bizimana, Murenzi".split(", "),"Ndayisenga, Habimana, Uwimana, Nkurunziza, Mukamana, Kayitesi, Bizimana, Murenzi, Niyonzima, Mugabo".split(", ")),
      "Ghana":("Ama, Abena, Akosua, Adwoa, Efua, Esi, Yaa, Nana, Akua, Afia, Kwame, Kofi, Kojo, Kwabena, Yaw, Kwaku, Mensah, Boateng, Asare, Osei".split(", "),"Mensah, Boateng, Asare, Osei, Owusu, Appiah, Agyeman, Antwi, Acheampong, Addo".split(", ")),
      "Nigeria":("Adaeze, Chiamaka, Ngozi, Ifeoma, Oluwaseun, Yetunde, Folake, Aisha, Zainab, Blessing, Chinedu, Emeka, Oluwasegun, Tunde, Babatunde, Adewale, Ibrahim, Musa, Okafor, Balogun".split(", "),"Okafor, Balogun, Adeyemi, Eze, Obi, Ibrahim, Musa, Bello, Nwosu, Adebayo".split(", ")),
      "South Africa":("Thandiwe, Nomsa, Lerato, Naledi, Zanele, Ayanda, Nandi, Palesa, Sipho, Themba, Kabelo, Sibusiso, Mokoena, Nkosi, Dlamini, Khumalo, Ndlovu, Mthembu, Botha, van der Merwe".split(", "),"Mokoena, Nkosi, Dlamini, Khumalo, Ndlovu, Mthembu, Botha, van der Merwe, Naidoo, Pillay".split(", ")),
      "Botswana":("Kagiso, Boitumelo, Lesego, Naledi, Neo, Kgomotso, Thato, Masego, Otsile, Keitumetse, Kabelo, Tshepo, Gofaone, Tumelo, Mmoloki, Motswana, Molefe, Moagi, Sechele, Kgosi".split(", "),"Molefe, Moagi, Sechele, Kgosi, Kgosidintsi, Kebonang, Motsumi, Makgekgenene, Tlhagale, Marumo".split(", ")),
      "Zambia":("Chipo, Thandiwe, Mutinta, Bupe, Leya, Mwila, Natasha, Chileshe, Bwalya, Mwaka, Mwansa, Banda, Phiri, Zulu, Tembo, Chanda, Mumba, Sakala, Lungu, Musonda".split(", "),"Mwansa, Banda, Phiri, Zulu, Tembo, Chanda, Mumba, Sakala, Lungu, Musonda".split(", ")),
      "Zimbabwe":("Tariro, Rudo, Nyasha, Ruvarashe, Tinashe, Chipo, Tendai, Kudzai, Farai, Rutendo, Moyo, Ndlovu, Dube, Sibanda, Mlambo, Chikore, Mutasa, Chirwa, Zhou, Gumbo".split(", "),"Moyo, Ndlovu, Dube, Sibanda, Mlambo, Chikore, Mutasa, Chirwa, Zhou, Gumbo".split(", ")),
      "Malawi":("Chikondi, Tadala, Thoko, Memory, Kondwani, Chimwemwe, Mercy, Grace, Zione, Pempho, Banda, Phiri, Mbewe, Chirwa, Gondwe, Kamanga, Jere, Mvula, Nkhoma, Chitsonga".split(", "),"Banda, Phiri, Mbewe, Chirwa, Gondwe, Kamanga, Jere, Mvula, Nkhoma, Chitsonga".split(", ")),
      "Namibia":("Ndeshi, Selma, Hileni, Ndapewa, Tuhafeni, Maria, Petrina, Paulus, Nangolo, Shilongo, Amutenya, Uutoni, Hamutenya, Nghidinwa, Iiyambo, Shipanga, Kambonde, Ndeitunga, Haidula, Amunyela".split(", "),"Amutenya, Uutoni, Hamutenya, Nghidinwa, Iiyambo, Shipanga, Kambonde, Ndeitunga, Haidula, Amunyela".split(", ")),
      "United Kingdom":("Oliver, George, Harry, Jack, Arthur, Noah, Charlie, Thomas, Amelia, Olivia, Isla, Ava, Emily, Grace, Sophie, Lily, Charlotte, Freya, Jessica, Alice".split(", "),"Smith, Jones, Taylor, Brown, Williams, Wilson, Johnson, Davies, Patel, Robinson".split(", ")),
      "United States":("Liam, Noah, James, Elijah, Mason, Logan, Ethan, Lucas, Benjamin, Jacob, Olivia, Emma, Ava, Sophia, Isabella, Mia, Charlotte, Amelia, Harper, Evelyn".split(", "),"Smith, Johnson, Williams, Brown, Jones, Garcia, Miller, Davis, Wilson, Anderson".split(", ")),
      "Canada":("Liam, Noah, Benjamin, William, Lucas, Thomas, Ethan, Jacob, Olivia, Emma, Charlotte, Chloe, Amelia, Sophie, Alice, Ava, Mia, Harper, Grace, Zoe".split(", "),"Smith, Brown, Tremblay, Martin, Roy, Wilson, MacDonald, Gagnon, Johnson, Lee".split(", ")),
      "Australia":("Oliver, William, Jack, Noah, Thomas, Henry, Leo, Charlie, Charlotte, Olivia, Amelia, Isla, Mia, Ava, Grace, Matilda, Ruby, Sophie, Emily, Harper".split(", "),"Smith, Jones, Williams, Brown, Wilson, Taylor, Nguyen, Johnson, White, Martin".split(", ")),
      "New Zealand":("Oliver, Noah, Leo, Jack, George, Luca, William, Theo, Isla, Charlotte, Amelia, Harper, Ava, Mia, Ella, Lily, Sophie, Ruby, Aria, Grace".split(", "),"Smith, Wilson, Brown, Taylor, Williams, Jones, Patel, Thompson, Walker, Anderson".split(", ")),
      "India":("Aarav, Arjun, Vivaan, Aditya, Rohan, Ishaan, Rahul, Ananya, Aadhya, Diya, Priya, Saanvi, Isha, Meera, Kavya, Neha, Aditi, Riya, Dev, Kiran".split(", "),"Sharma, Patel, Singh, Kumar, Gupta, Mehta, Reddy, Nair, Iyer, Das".split(", ")),
      "Pakistan":("Ayaan, Hamza, Zain, Ahmed, Bilal, Usman, Ali, Fatima, Ayesha, Zoya, Hira, Maryam, Sana, Mahnoor, Amna, Zara, Iman, Noor, Hassan, Farhan".split(", "),"Khan, Ahmed, Malik, Hussain, Sheikh, Qureshi, Chaudhry, Butt, Shah, Siddiqui".split(", ")),
      "Philippines":("Jose, Juan, Miguel, Gabriel, Angelo, Carlo, Marco, Rafael, Maria, Angela, Sofia, Andrea, Gabriella, Isabella, Mia, Samantha, Nicole, Bea, Mika, Liza".split(", "),"Santos, Reyes, Cruz, Garcia, Mendoza, Bautista, Ramos, Flores, Gonzales, Aquino".split(", ")),
      "Ireland":("Jack, James, Conor, Sean, Cian, Oisin, Finn, Liam, Saoirse, Aoife, Grace, Emily, Fiadh, Ella, Chloe, Hannah, Niamh, Orla, Maeve, Erin".split(", "),"Murphy, Kelly, O'Sullivan, Walsh, Smith, O'Brien, Byrne, Ryan, O'Connor, Doyle".split(", ")),
      "Jamaica":("Aaliyah, Shanice, Jada, Tiana, Danielle, Kayla, Nia, Simone, Andre, Dwayne, Malik, Joshua, Kemar, Tyrese, Omar, Ricardo, Blake, Campbell, Brown, Clarke".split(", "),"Brown, Clarke, Campbell, Williams, Johnson, Smith, Thompson, Gordon, Reid, Grant".split(", ")),
      "Gambia":("Fatou, Mariama, Isatou, Awa, Binta, Haddy, Amie, Kaddy, Lamin, Musa, Ebrima, Modou, Ousman, Abdoulie, Sanyang, Jallow, Bah, Ceesay, Touray, Njie".split(", "),"Sanyang, Jallow, Bah, Ceesay, Touray, Njie, Jammeh, Sanneh, Bojang, Manneh".split(", ")),
      "Sierra Leone":("Isatu, Hawa, Mariatu, Aminata, Kadiatu, Adama, Fatmata, Zainab, Mohamed, Ibrahim, Abdul, Alhaji, Sorie, Lansana, Kamara, Sesay, Koroma, Conteh, Bangura, Kallon".split(", "),"Kamara, Sesay, Koroma, Conteh, Bangura, Kallon, Turay, Jalloh, Mansaray, Fornah".split(", ")),
      "Liberia":("Miatta, Fatu, Comfort, Victoria, Blessing, Ruth, Sarah, Josephine, Emmanuel, James, Samuel, George, Peter, Kpoto, Doe, Johnson, Kollie, Cooper, Morris, Barclay".split(", "),"Doe, Johnson, Kollie, Cooper, Morris, Barclay, Kpoto, Toe, Wesseh, Nyenpan".split(", ")),
      "Cameroon":("Aissatou, Mireille, Nadine, Sandrine, Chantal, Esther, Alain, Jean, Patrick, Emmanuel, Ngono, Mballa, Tchoumi, Nguema, Fonkou, Mbarga, Kamdem, Talla, Fotso, Njoya".split(", "),"Ngono, Mballa, Tchoumi, Nguema, Fonkou, Mbarga, Kamdem, Talla, Fotso, Njoya".split(", ")),
      "Fiji":("Adi, Mere, Litia, Salote, Ana, Sera, Jone, Semi, Viliame, Epeli, Ratu, Tawake, Vakalalabure, Naivalu, Rokotuibau, Cakacaka, Koro, Naisoro, Bale, Nasilasila".split(", "),"Tawake, Naivalu, Rokotuibau, Cakacaka, Koro, Naisoro, Bale, Nasilasila, Vunibola, Raloga".split(", ")),
      "Singapore":("Wei Ming, Jun Jie, Kai Xin, Jia Hui, Daniel, Ethan, Ryan, Marcus, Nur Aisyah, Siti, Nurul, Amina, Chloe, Megan, Rachel, Grace, Arjun, Priya, Kavitha, Hari".split(", "),"Tan, Lim, Lee, Ng, Wong, Goh, Chua, Koh, Abdullah, Raj".split(", ")),
      "Mauritius":("Aarav, Rohan, Priya, Anjali, Kavish, Neha, Jean, Michel, Sophie, Marie, Kevin, Julien, Aisha, Farah, Imran, Noor, Devi, Nisha, Raj, Kumar".split(", "),"Ramdass, Boodhoo, Seetohul, Jeetun, Appadoo, Ah-Chuen, Duval, Morel, Mohamed, Peerun".split(", ")),
      "Lesotho":("Mpho, Lerato, Thabo, Kabelo, Palesa, Nthabiseng, Teboho, Lineo, Neo, Boitumelo, Mokete, Rethabile, Tsepo, Khotso, Makhetha, Mokoena, Phafoli, Thamae, Ntoi, Ramokoena".split(", "),"Mokoena, Phafoli, Thamae, Ntoi, Ramokoena, Mokhehle, Thabane, Lejaha, Molapo, Matete".split(", ")),
    }
    default_names=("Alex, Jordan, Taylor, Morgan, Casey, Jamie, Riley, Avery, Cameron, Robin".split(", "),"Smith, Brown, Taylor, Wilson, Martin, Lee, Clark, Walker, Hall, Young".split(", "))
    local_names.update({
      "Malta":("Emma, Chloe, Nicole, Martina, Leah, Matthew, Luke, Daniel, Luca, Joseph".split(", "),"Borg, Camilleri, Vella, Farrugia, Zammit, Galea, Micallef, Attard, Spiteri, Azzopardi".split(", ")),
      "Cyprus":("Andreas, Elena, Maria, Christos, Sofia, Giorgos, Anna, Nikos, Michael, Alexia".split(", "),"Georgiou, Christoforou, Ioannou, Nicolaou, Demetriou, Michael, Antoniou, Savva, Kyriakou, Constantinou".split(", ")),
      "Malaysia":("Aisyah, Nur, Siti, Mei Ling, Wei Jian, Amir, Daniel, Arjun, Kavitha, Farah".split(", "),"Tan, Lim, Lee, Wong, Ahmad, Abdullah, Rahman, Kumar, Ng, Chan".split(", ")),
      "Bangladesh":("Ayesha, Nusrat, Farhana, Tania, Sadia, Arif, Hasan, Rahim, Imran, Tanvir".split(", "),"Rahman, Ahmed, Islam, Hossain, Chowdhury, Khan, Karim, Sarker, Uddin, Das".split(", ")),
      "Sri Lanka":("Amaya, Dinithi, Kavindi, Tharushi, Nethmi, Kasun, Nuwan, Dilan, Isuru, Kavishka".split(", "),"Perera, Fernando, Silva, Jayasinghe, Bandara, Gunasekara, de Silva, Wijesinghe, Senanayake, Dias".split(", ")),
      "Brunei":("Nurul, Aisyah, Haziq, Danish, Amirul, Siti, Aqil, Farah, Nadia, Hakim".split(", "),"Haji, bin Abdullah, Ahmad, Ismail, Lim, Tan, Hamid, Ali, Salleh, Yusof".split(", ")),
      "Hong Kong":("Chloe, Matthew, Ryan, Ethan, Natalie, Jasmine, Lucas, Oscar, Sophie, Isaac".split(", "),"Chan, Wong, Lee, Lam, Cheung, Ho, Lau, Ng, Leung, Cheng".split(", "))
    })
    us_places=[("Nebraska","Lancaster County","University of Nebraska–Lincoln"),("Texas","Harris County","University of Houston"),("California","Los Angeles County","University of California, Los Angeles"),("New York","Kings County","Brooklyn College"),("Florida","Miami-Dade County","Florida International University"),("Illinois","Cook County","University of Illinois Chicago"),("Ohio","Franklin County","The Ohio State University"),("Colorado","Denver County","University of Colorado Denver"),("Georgia","Fulton County","Georgia State University"),("Washington","King County","University of Washington")]
    canada_places=[("Ontario","Toronto","University of Toronto"),("British Columbia","Vancouver","University of British Columbia"),("Quebec","Montreal","McGill University"),("Alberta","Edmonton","University of Alberta"),("Manitoba","Winnipeg","University of Manitoba"),("Nova Scotia","Halifax","Dalhousie University"),("Saskatchewan","Saskatoon","University of Saskatchewan")]
    def appropriate_institution(level_name, country_name, region_name, locality_name, university_name):
        level_key=level_name.lower()
        place=locality_name or region_name or country_name
        if "primary" in level_key: return f"{place} Primary School"
        if "elementary" in level_key: return f"{place} Elementary School"
        if "middle" in level_key: return f"{place} Middle School"
        if "secondary" in level_key: return f"{place} Secondary School"
        if "high school" in level_key: return f"{place} High School"
        if "gcse" in level_key or "a-level" in level_key or "ncea" in level_key or "senior secondary" in level_key:
            return f"{place} Senior Secondary College"
        if "vet" in level_key or "tafe" in level_key or "diploma" in level_key:
            return f"{place} Technical College"
        if level_key == "college": return f"{place} Community College"
        return university_name
    regional_places={
      "United Kingdom":[("England","Greater London","University College London"),("Scotland","Edinburgh","University of Edinburgh"),("Wales","Cardiff","Cardiff University"),("Northern Ireland","Belfast","Queen's University Belfast")],
      "Ireland":[("Leinster","Dublin","Trinity College Dublin"),("Munster","Cork","University College Cork"),("Connacht","Galway","University of Galway")],
      "Malta":[("Central Region","Msida","University of Malta")],"Cyprus":[("Nicosia District","Nicosia","University of Cyprus")],
      "India":[("Karnataka","Bengaluru","Indian Institute of Science"),("Delhi","New Delhi","University of Delhi"),("Maharashtra","Mumbai","University of Mumbai"),("Tamil Nadu","Chennai","Anna University")],
      "Pakistan":[("Punjab","Lahore","University of the Punjab"),("Sindh","Karachi","University of Karachi"),("Islamabad Capital Territory","Islamabad","Quaid-i-Azam University")],
      "Philippines":[("Metro Manila","Quezon City","University of the Philippines Diliman"),("Central Visayas","Cebu City","University of San Carlos")],
      "Singapore":[("Central Region","Singapore","National University of Singapore")],
      "Malaysia":[("Selangor","Shah Alam","Universiti Teknologi MARA"),("Kuala Lumpur","Kuala Lumpur","University of Malaya")],
      "Bangladesh":[("Dhaka Division","Dhaka","University of Dhaka")],"Sri Lanka":[("Western Province","Colombo","University of Colombo")],
      "Brunei":[("Brunei-Muara District","Bandar Seri Begawan","Universiti Brunei Darussalam")],
      "Hong Kong":[("Hong Kong Island","Pokfulam","The University of Hong Kong")],
      "Australia":[("New South Wales","Sydney","The University of Sydney"),("Victoria","Melbourne","The University of Melbourne")],
      "New Zealand":[("Auckland Region","Auckland","University of Auckland")]
    }
    levels_by_country={country:levels for country in countries}
    subjects=["Mathematics","English Language","Biology","Chemistry","Physics","Computer Science","Information Technology","Business Studies","Accounting","Economics","Geography","History","Civic Education","Agriculture","Environmental Science","Psychology","Sociology","Education","Public Health","Statistics","Research Methods","Marketing","Project Management","Literature","Supply Chain Management"]
    stems={"Mathematics":["Number operations and problem solving","Fractions, ratios and percentages","Algebraic expressions and equations","Geometry and measurement","Data handling and probability"],"English Language":["Reading comprehension and inference","Grammar and sentence structure","Formal writing and audience awareness","Vocabulary and contextual meaning","Summary writing and editing"],"Biology":["Cell structure and function","Human body systems","Ecology and environmental relationships","Genetics and inheritance","Plant processes and adaptation"],"Chemistry":["Atomic structure and periodic trends","Chemical bonding and reactions","Acids, bases and salts","Quantitative chemistry","Laboratory observations"],"Physics":["Motion, forces and energy","Electricity and circuits","Waves, sound and light","Heat transfer","Experimental design"],"Computer Science":["Algorithms and problem decomposition","Programming logic","Data structures","Database design and SQL","Cybersecurity"]}
    q_templates=[("short","Define the central concept and explain two important characteristics."),("long","Apply the topic to a realistic case from the selected country. Show your reasoning and give a justified conclusion."),("fill","Complete the statement: The most important principle in this topic is ______ because ______."),("multiple_choice","Which approach best addresses the central problem described in the assignment?"),("short","Identify two common errors or misconceptions and explain how to avoid them."),("long","Compare two relevant approaches and recommend the more suitable option, supporting your answer with evidence."),("fill","State one measurable indicator that could be used to evaluate success: ______.")]
    now=datetime.now().isoformat(timespec="seconds")
    rng=random.Random(20261119)
    existing_rows=db().execute("SELECT id,country FROM assignments WHERE client_reference IN ('ACADEXA_CATALOG_V1','ACADEXA_DEMO',?) ORDER BY id",(marker,)).fetchall()
    # Rebuild the existing seeded catalogue in place so old mixed-country names are corrected.
    # Rebuild the seeded catalogue in place across the selected non-African regions.
    existing_rows=[{"id": row["id"], "country": countries[i % len(countries)]} for i,row in enumerate(existing_rows)]
    rows_by_country={c:[] for c in countries}
    for row in existing_rows:
        if row["country"] in rows_by_country: rows_by_country[row["country"]].append(row)
    used=0
    globally_used_client_names=set()
    for country_index,country in enumerate(countries):
        local_first,local_last=local_names.get(country,default_names)
        country_rows=rows_by_country[country]
        pair_client_name=None
        for idx,row in enumerate(country_rows):
            if idx % 2 == 0:
                pair_index=idx//2
                for attempt in range(len(local_first)*len(local_last)):
                    candidate=f"{local_first[(pair_index+country_index*3+attempt)%len(local_first)]} {local_last[(pair_index+country_index*7+attempt//len(local_first))%len(local_last)]}"
                    if candidate not in globally_used_client_names:
                        pair_client_name=candidate
                        globally_used_client_names.add(candidate)
                        break
                if pair_client_name is None:
                    pair_client_name=f"{local_first[pair_index%len(local_first)]} {local_last[(pair_index+country_index)%len(local_last)]} {country_index+1}"
            client=pair_client_name
            n=used+1; used+=1
            level_list=levels_by_country.get(country,levels)
            level=level_list[(n*5)%len(level_list)]
            subject=subjects[(n*11)%len(subjects)]
            stem=(stems.get(subject) or ["Key concepts and terminology","Practical application and analysis","Evidence and interpretation","Comparative approaches","Recommendations and evaluation"])[n%len(stems.get(subject) or ["Key concepts and terminology","Practical application and analysis","Evidence and interpretation","Comparative approaches","Recommendations and evaluation"])]
            count=4+(n%4)
            questions=[]
            for qidx in range(count):
                typ,prompt=q_templates[(n+qidx*3)%len(q_templates)]
                q={"type":typ,"prompt":prompt,"required":True}
                if typ=="multiple_choice": q["options"]=["Option A","Option B","Option C","Option D"]
                questions.append(q)
            title=f"{subject}: {stem} — Assignment {n:04d}"
            description=f"Complete this {subject} assignment at {level} level using relevant examples from {country}. Answer each question clearly and support your reasoning."
            worker_price=round(rng.uniform(1.30,4.00),2); client_price=round(worker_price+rng.uniform(.75,2.25),2)
            db().execute("""UPDATE assignments SET title=?,description=?,country=?,region=?,locality=?,institution=?,education_level=?,subject=?,client_name=?,client_email=?,client_reference=?,client_price=?,worker_price=?,questions_json=?,is_open=1,created_by='catalogue-seed' WHERE id=?""",
                (title,description,country,
                 region_name,locality_name,institution_name,
                 level,subject,client,f"catalogue-{row['id']}@clients.example.invalid",marker,client_price,worker_price,json.dumps(questions,ensure_ascii=False),row["id"]))
    # If an earlier catalogue had fewer than 1,000 rows, complete it with country-balanced entries.
    made=0
    total=len(existing_rows)
    country_name_counts={c:len(rows_by_country[c]) for c in countries}
    used_names={str(r[0]) for r in db().execute("SELECT client_name FROM assignments WHERE client_reference=?",(marker,)).fetchall()}
    pending_pair_names={}
    for n in range(total+1,1001):
        country=countries[(n*7)%len(countries)]
        local_first,local_last=local_names.get(country,default_names)
        country_count=country_name_counts[country]
        if country_count % 2 == 1 and country in pending_pair_names:
            client=pending_pair_names[country]
        else:
            pair_index=country_count//2
            client=None
            for attempt in range(len(local_first)*len(local_last)):
                candidate=f"{local_first[(pair_index+attempt)%len(local_first)]} {local_last[(pair_index+attempt//len(local_first))%len(local_last)]}"
                if candidate not in used_names:
                    client=candidate
                    used_names.add(candidate)
                    pending_pair_names[country]=candidate
                    break
            if client is None:
                client=f"{local_first[pair_index%len(local_first)]} {local_last[(pair_index//len(local_first))%len(local_last)]} {countries.index(country)+1}"
                used_names.add(client)
        country_name_counts[country]+=1
        level_list=levels_by_country.get(country,levels); level=level_list[(n*5)%len(level_list)]
        place=(us_places[n % len(us_places)] if country=="United States" else canada_places[n % len(canada_places)] if country=="Canada" else (regional_places.get(country) or [(country,"","")])[n % len(regional_places.get(country) or [(country,"","")])])
        region_name,locality_name,base_institution=place
        institution_name=appropriate_institution(level,country,region_name,locality_name,base_institution)
        subject=subjects[(n*11)%len(subjects)]
        stem=(stems.get(subject) or ["Key concepts and terminology","Practical application and analysis","Evidence and interpretation","Comparative approaches","Recommendations and evaluation"])[n%len(stems.get(subject) or ["Key concepts and terminology","Practical application and analysis","Evidence and interpretation","Comparative approaches","Recommendations and evaluation"])]
        questions=[]
        for qidx in range(4+(n%4)):
            typ,prompt=q_templates[(n+qidx*3)%len(q_templates)]; q={"type":typ,"prompt":prompt,"required":True}
            if typ=="multiple_choice": q["options"]=["Option A","Option B","Option C","Option D"]
            questions.append(q)
        worker_price=round(rng.uniform(1.30,4.00),2); client_price=round(worker_price+rng.uniform(.75,2.25),2)
        db().execute("""INSERT INTO assignments(title,description,country,region,locality,institution,education_level,subject,client_name,client_email,client_reference,client_price,worker_price,deadline,attachment_path,questions_json,is_open,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)""",
            (f"{subject}: {stem} — Assignment {n:04d}",f"Complete this {subject} assignment at {level} level using relevant examples from {country}. Answer each question clearly and support your reasoning.",country,
             region_name,locality_name,institution_name,
             level,subject,client,f"catalogue-new-{n}@clients.example.invalid",marker,client_price,worker_price,(datetime.now()+timedelta(days=7+n%24)).date().isoformat(),"",json.dumps(questions,ensure_ascii=False),"catalogue-seed",now))
        made+=1
    # Remove the old demo marker from any leftover legacy rows, without deleting real assignments.
    db().execute("UPDATE assignments SET client_reference=? WHERE client_reference='ACADEXA_DEMO'",(marker,))
    sync_assignment_database_to_question_repository()
    db().commit()
    flash(f"Country-localized assignment catalogue ready: {total+made} assignments. Existing catalogue records were updated in place.","success")
    return redirect(url_for("admin_assignments"))



@app.route("/admin/activation-codes", methods=["GET"])
@admin_required
def admin_activation_codes():
    worker_code=(request.args.get("worker_id") or "").strip().upper()[:16]
    worker=None; activation=None
    if worker_code:
        worker=db().execute("SELECT id,worker_id,full_name,username,email,phone,telegram_user_id,telegram_username,whatsapp_membership_confirmed,whatsapp_verified FROM users WHERE role='tutor' AND worker_id=?",(worker_code,)).fetchone()
        if worker:
            activation=db().execute("SELECT email_verified_at,admin_code_issued_at,admin_code_expires,admin_code_encrypted,used_at FROM whatsapp_activation_codes WHERE user_id=?",(worker["id"],)).fetchone()
    return render_template("admin_activation_codes.html",worker_id=worker_code,worker=worker,activation=activation)

@app.route("/admin/activation-codes/saved")
@admin_required
def admin_saved_activation_codes():
    # This queue is the post-delivery queue: only codes successfully emailed and
    # still awaiting the worker's one-time use belong here.
    rows=db().execute("""SELECT u.id,u.worker_id,u.full_name,u.email,u.phone,u.telegram_user_id,u.telegram_username,u.whatsapp_membership_confirmed,
        ac.admin_code_issued_at,ac.admin_code_expires,ac.admin_code_encrypted,ac.used_at
        FROM users u JOIN whatsapp_activation_codes ac ON ac.user_id=u.id
        WHERE u.role='tutor' AND COALESCE(ac.admin_code_encrypted,'')<>''
          AND COALESCE(ac.admin_code_issued_at,'')<>'' AND ac.admin_code_issued_at<>'SENDING'
          AND COALESCE(ac.used_at,'')=''
        ORDER BY ac.admin_code_issued_at DESC,u.full_name""").fetchall()
    return render_template("admin_saved_activation_codes.html",codes=rows,now=datetime.now())

def worker_allocation_eligibility(worker_id, require_no_assignments=False):
    """Return (worker, eligible, reasons). Prior assignments never disqualify a worker."""
    worker=db().execute("SELECT * FROM users WHERE id=? AND role='tutor'",(worker_id,)).fetchone()
    if not worker:
        return None,False,["Worker account not found"]
    reasons=[]
    activation=db().execute("SELECT email_verified_at,used_at FROM whatsapp_activation_codes WHERE user_id=?",(worker_id,)).fetchone()
    if not worker["whatsapp_verified"] or not activation or not (activation["used_at"] or "").strip():
        reasons.append("One-time administrator activation is not completed")
    if not activation or not (activation["email_verified_at"] or "").strip():
        reasons.append("Email address is not verified")
    if not worker_education_choices(worker_id):
        reasons.append("Education level has not been selected and saved")
    return worker,not reasons,reasons

def worker_assignment_count(worker_id):
    """Count distinct assignments ever allocated to a worker, including archived work."""
    row=db().execute("""SELECT COUNT(*) FROM (
        SELECT assignment_id FROM assignment_claims WHERE worker_id=? AND assignment_id IS NOT NULL
        UNION SELECT assignment_id FROM assignment_archives WHERE worker_id=? AND assignment_id IS NOT NULL
        UNION SELECT assignment_id FROM client_worker_action_log
          WHERE worker_id=? AND assignment_id IS NOT NULL
            AND action IN ('task_allocated','existing_task_allocated','repository_task_allocated')
    ) AS worker_assignments""",(worker_id,worker_id,worker_id)).fetchone()
    return int(row[0] or 0) if row else 0

def get_initial_allocation_workers():
    candidates=db().execute("SELECT id,worker_id,full_name,email,premium_level,selected_education_level,is_active,is_approved FROM users WHERE role='tutor' ORDER BY full_name").fetchall()
    eligible=[]
    for candidate in candidates:
        if not candidate["is_active"] or not candidate["is_approved"]:
            continue
        worker,ok,reasons=worker_allocation_eligibility(candidate["id"],False)
        if ok:
            worker_data=dict(worker)
            worker_data["assignment_count"]=worker_assignment_count(worker_data["id"])
            eligible.append(worker_data)
    return eligible

def client_has_sent_assignments(client_id):
    """Whether the client has ever had work allocated, including archived/legacy work."""
    claims=db().execute("SELECT COUNT(*) FROM assignments a JOIN assignment_claims c ON c.assignment_id=a.id WHERE a.client_id=?",(client_id,)).fetchone()[0]
    archives=db().execute("SELECT COUNT(*) FROM assignment_archives ar JOIN assignments a ON a.id=ar.assignment_id WHERE a.client_id=?",(client_id,)).fetchone()[0]
    logs=db().execute("SELECT COUNT(*) FROM client_worker_action_log WHERE client_id=? AND action IN ('task_allocated','existing_task_allocated','repository_task_allocated')",(client_id,)).fetchone()[0]
    return int(claims or 0)+int(archives or 0)+int(logs or 0)>0

@app.route("/admin/task-repository", methods=["GET","POST"])
@admin_required
def admin_task_repository():
    flash("The separate task repository and file-upload source have been retired. Prepare tasks using the existing Acadexa database.","info")
    return redirect(url_for("admin_prepare_assignments"))


def is_answerable_task_question_set(questions):
    """Accept only three distinct, real questions; reject generic assignment wrappers."""
    if not isinstance(questions,list) or len(questions)!=3:
        return False
    prompts=[]
    generic_phrases=(
        "answer each question clearly and support your reasoning",
        "use the attached original question file",
        "open the original question file",
        "answer each numbered question in order",
        "answer the selected question",
        "read each question carefully and provide a complete response",
    )
    for question in questions:
        if not isinstance(question,dict):
            return False
        prompt=" ".join(str(question.get("prompt") or "").split())
        lowered=prompt.casefold()
        if len(prompt)<12 or any(phrase in lowered for phrase in generic_phrases):
            return False
        if lowered.startswith("complete this ") and " assignment at " in lowered:
            return False
        prompts.append(lowered)
    return len(set(prompts))==3


def ensure_country_task_catalog(country):
    """Seed seven country-specific titles per subject and level into the existing task database."""
    country=(country or "").strip()
    if not country:
        return 0
    now=datetime.now().isoformat(timespec="seconds")
    # Retire only the old synthetic catalogue rows. Real client tasks and their history remain intact.
    retired=db().execute("""UPDATE task_repository SET is_active=0
        WHERE lower(country)=lower(?) AND created_by IS NULL AND is_active=1 AND EXISTS (
          SELECT 1 FROM assignments a
          WHERE a.client_reference IN ('ACADEXA_CATALOG_V1','ACADEXA_CATALOG_V2','ACADEXA_DEMO')
            AND a.created_by='catalogue-seed'
            AND lower(a.country)=lower(task_repository.country)
            AND lower(a.title)=lower(task_repository.title)
            AND lower(a.subject)=lower(task_repository.subject)
            AND lower(a.education_level)=lower(task_repository.education_level)
        )""",(country,))
    existing_rows=db().execute("SELECT education_level,subject,title FROM task_repository WHERE lower(country)=lower(?) AND created_by IS NULL",(country,)).fetchall()
    existing={(str(r["education_level"] or "").casefold(),str(r["subject"] or "").casefold(),str(r["title"] or "").casefold()) for r in existing_rows}
    inserted=0
    for item in build_country_catalog(country):
        key=(item["education_level"].casefold(),item["subject"].casefold(),item["title"].casefold())
        if key in existing:
            continue
        db().execute("""INSERT INTO task_repository(country,institution,region,education_level,required_premium_level,subject,title,description,questions_json,attachment_path,is_active,created_by,created_at,updated_at)
            VALUES(?,'','',?,0,?,?,?,?,'',1,NULL,?,?)""",
            (country,item["education_level"],item["subject"],item["title"],item["description"],json.dumps(item["questions_json"],ensure_ascii=False),now,now))
        existing.add(key)
        inserted+=1
    if inserted or getattr(retired,"rowcount",0)>0:
        db().commit()
    return inserted


@app.route("/api/admin/clients/<int:client_id>/profile")
def api_admin_client_profile(client_id):
    # API requests must receive JSON errors, not an HTML login redirect: fetch()
    # otherwise follows the redirect and fails while trying to parse HTML as JSON.
    if not current_admin():
        return jsonify({"ok":False,"error":"Your administrator session has expired. Sign in again, then retrieve the client profile."}),401
    try:
        row=db().execute("SELECT id,public_id,name,email,country,state,institution,education_level,phone,arrangement_amount,is_active FROM clients WHERE id=?",(client_id,)).fetchone()
    except Exception:
        app.logger.exception("Client profile lookup failed for client id %s",client_id)
        return jsonify({"ok":False,"error":"The database could not retrieve this client profile. Please try again or check the client record."}),500
    if not row or not row["is_active"]:
        return jsonify({"ok":False,"error":"The selected client profile was not found or is not active."}),404
    return jsonify({"ok":True,"client":{key:row[key] for key in ("id","public_id","name","email","country","state","institution","education_level","phone","arrangement_amount")}})

@app.route("/admin/allocation/prepare",methods=["GET","POST"])
@admin_required
def admin_prepare_assignments():
    if request.method == "POST":
        try:
            client_id=int(request.form.get("client_id") or 0)
            source=(request.form.get("question_source") or "assignment_database").strip().lower()
            client=db().execute("SELECT * FROM clients WHERE id=? AND is_active=1",(client_id,)).fetchone()
            if not client:
                raise ValueError("Select an active client before preparing the assignment.")
            if source != "assignment_database":
                raise ValueError("Tasks can only be selected from the existing Acadexa database.")
            subject=(request.form.get("subject") or "").strip()
            selected_tokens=request.form.getlist("selected_questions")
            if not subject or not selected_tokens or len(selected_tokens)%3:
                raise ValueError("Choose a subject title. Every selected task must contain exactly three questions.")
            grouped={}
            for token in selected_tokens:
                try:
                    repo_id_raw,index_raw=token.split(":",1)
                    repo_id,index=int(repo_id_raw),int(index_raw)
                except (ValueError,TypeError):
                    raise ValueError("A selected question could not be read. Refresh and select the task title again.")
                repo_task=db().execute("SELECT * FROM task_repository WHERE id=? AND is_active=1 AND created_by IS NULL",(repo_id,)).fetchone()
                if not repo_task:
                    raise ValueError("A selected task is no longer available in the existing database.")
                if canonical_client_country(repo_task["country"]) != canonical_client_country(client["country"]):
                    raise ValueError(f"Country mismatch for {repo_task['title']}. Select tasks matching {client['country']}.")
                if canonical_client_education_level(repo_task["education_level"]) != canonical_client_education_level(client["education_level"]):
                    raise ValueError(f"Education-level mismatch for {repo_task['title']}. Select tasks matching {client['education_level']}.")
                if (repo_task["subject"] or "").strip().casefold()!=subject.casefold():
                    raise ValueError("Selected questions must all belong to the chosen subject.")
                try: source_questions=json.loads(repo_task["questions_json"] or "[]")
                except (TypeError,ValueError): source_questions=[]
                if not is_answerable_task_question_set(source_questions):
                    raise ValueError("Each saved task must contain exactly three distinct, subject-specific questions. Correct this database entry before it can be allocated.")
                if index<0 or index>=3:
                    raise ValueError("A selected question is missing from the source. Refresh and select the title again.")
                question=source_questions[index]
                if not isinstance(question,dict) or not str(question.get("prompt") or "").strip():
                    raise ValueError("Question content is incomplete. Correct the source record first.")
                group=grouped.setdefault(repo_id,{"task":repo_task,"questions":[]})
                if not any(int(x.get("_source_index",-1))==index for x in group["questions"]):
                    clean=dict(question); clean["_source_index"]=index; group["questions"].append(clean)
            for group in grouped.values():
                indexes=sorted(int(x.get("_source_index",-1)) for x in group["questions"])
                if indexes != [0,1,2]:
                    raise ValueError("Select the task title to include all three questions. Partial question sets are not allowed.")
            if not grouped:
                raise ValueError("No valid questions or files were selected.")
            education_levels={str(g["task"]["education_level"]).strip() for g in grouped.values()}
            if len(education_levels)>1:
                raise ValueError("Selected tasks span different education levels. Prepare separate batches for each education level.")
            now=datetime.now().isoformat(timespec="seconds")
            batch_ref="PREP-"+secrets.token_hex(5).upper()
            created=db().execute("INSERT INTO prepared_assignment_batches(batch_ref,client_id,admin_id,status,created_at,updated_at) VALUES(?,?,?,'prepared',?,?) RETURNING id",
                (batch_ref,client_id,current_admin()["id"],now,now)).fetchone()
            batch_id=created["id"]
            for repo_id,group in grouped.items():
                selected_questions=[{k:v for k,v in q.items() if k!="_source_index"} for q in group["questions"]]
                db().execute("INSERT INTO prepared_assignment_items(batch_id,repository_task_id,questions_override_json,created_at) VALUES(?,?,?,?)",
                    (batch_id,repo_id,json.dumps(selected_questions,ensure_ascii=False),now))
            db().commit()
            flash(f"Prepared {len(grouped)} database task(s), each with exactly three questions, for {client['name']}. Continue to worker allocation.","success")
            worker_arg=request.args.get("worker_id",type=int)
            return redirect(url_for("admin_allocate_prepared_batch",batch_ref=batch_ref,worker_id=worker_arg) if worker_arg else url_for("admin_allocate_prepared_batch",batch_ref=batch_ref))
        except (ValueError,TypeError) as exc:
            db().rollback()
            flash(str(exc),"error")
        except Exception:
            db().rollback()
            app.logger.exception("Assignment question preparation failed")
            flash("The questions could not be prepared. No allocation was created.","error")
    preselected_worker_id=request.args.get("worker_id",type=int)
    preselected_client_id=request.args.get("client_id",type=int)
    clients=db().execute("SELECT * FROM clients WHERE is_active=1 ORDER BY public_id,name").fetchall()
    # Seed missing titles for every country currently represented by an active client.
    # This keeps the catalogue lazy, country-specific and safe for future client countries.
    for country in sorted({str(c["country"] or "").strip() for c in clients if str(c["country"] or "").strip()}):
        ensure_country_task_catalog(country)
    repository=db().execute("SELECT * FROM task_repository WHERE is_active=1 AND created_by IS NULL ORDER BY country,education_level,subject,title").fetchall()
    question_catalog=[]
    for repo_task in repository:
        try: qs=json.loads(repo_task["questions_json"] or "[]")
        except (TypeError,ValueError): qs=[]
        if not is_answerable_task_question_set(qs): continue
        for q_index,q in enumerate(qs):
            if isinstance(q,dict) and str(q.get("prompt") or "").strip():
                question_catalog.append({"repo_id":repo_task["id"],"index":q_index,"source":"assignment_database","country":repo_task["country"],
                    "institution":repo_task["institution"] or "","region":repo_task["region"] or "","subject":repo_task["subject"],"title":repo_task["title"],
                    "description":repo_task["description"] or "","education_level":repo_task["education_level"],
                    "prompt":q.get("prompt"),"type":q.get("type","long"),"options":q.get("options",[])})
    preselected_worker=db().execute("SELECT id,worker_id,full_name FROM users WHERE id=? AND role='tutor'",(preselected_worker_id,)).fetchone() if preselected_worker_id else None
    return render_template("admin_prepare_assignments.html",clients=clients,repository=repository,question_catalog=question_catalog,
        preselected_worker=preselected_worker,preselected_client_id=preselected_client_id,education_levels=WORKER_EDUCATION_LEVELS)

@app.route("/admin/allocation/prepared/<batch_ref>",methods=["GET","POST"])
@admin_required
def admin_allocate_prepared_batch(batch_ref):
    batch=db().execute("SELECT * FROM prepared_assignment_batches WHERE batch_ref=?",(batch_ref,)).fetchone()
    if not batch: return "Prepared assignment batch not found",404
    if batch["status"]!="prepared":
        flash("This preparation batch has already been allocated or is being processed.","info")
        return redirect(url_for("admin_allocation_batches"))
    client=db().execute("SELECT * FROM clients WHERE id=? AND is_active=1",(batch["client_id"],)).fetchone()
    if not client:
        flash("This client profile is archived. Start a new preparation using an active client profile.","error")
        return redirect(url_for("admin_prepare_assignments"))
    item_rows=db().execute("SELECT i.id AS item_id,i.questions_override_json,r.* FROM prepared_assignment_items i JOIN task_repository r ON r.id=i.repository_task_id WHERE i.batch_id=? ORDER BY i.id",(batch["id"],)).fetchall()
    items=[]
    for item_row in item_rows:
        item_data=dict(item_row)
        try: item_questions=json.loads(item_data.get("questions_override_json") or item_data.get("questions_json") or "[]")
        except (TypeError,ValueError): item_questions=[]
        item_data["selected_question_count"]=len(item_questions) if isinstance(item_questions,list) else 0
        items.append(item_data)
    if request.method=="POST":
        allocation_committed=False
        pending_notifications=[]
        try:
            worker_id=int(request.form.get("worker_id") or 0)
            preselected_worker_id=request.args.get("worker_id",type=int)
            if preselected_worker_id and worker_id!=preselected_worker_id:
                raise ValueError("This worker-management allocation must remain assigned to the selected worker.")
            claimed=db().execute("UPDATE prepared_assignment_batches SET status='allocating',updated_at=? WHERE id=? AND status='prepared'",(datetime.now().isoformat(timespec="seconds"),batch["id"]))
            if getattr(claimed,"rowcount",1)==0:
                raise ValueError("This preparation batch has already been allocated or is being processed.")
            worker,eligible,reasons=worker_allocation_eligibility(worker_id,not bool(preselected_worker_id))
            prior_task_count=int(db().execute("SELECT COUNT(*) FROM assignment_claims WHERE worker_id=?",(worker_id,)).fetchone()[0] or 0)
            paid_client=is_verified_paying_client(client["email"])
            if not eligible:
                raise ValueError("Worker is not eligible for initial allocation: "+"; ".join(reasons))
            if not preselected_worker_id and (not worker["is_active"] or not worker["is_approved"]):
                raise ValueError("Locked accounts cannot be selected for new initial allocations. Use the worker's management page if the administrator intentionally wants to send a task to a locked account.")
            now=datetime.now().isoformat(timespec="seconds")
            alloc_ref="ALLOC-"+secrets.token_hex(5).upper()
            batch_result=db().execute("INSERT INTO allocation_batches(batch_ref,prepared_batch_id,client_id,worker_id,admin_id,created_at) VALUES(?,?,?,?,?,?) RETURNING id",(alloc_ref,batch["id"],client["id"],worker_id,current_admin()["id"],now)).fetchone()
            allocation_id=batch_result["id"]; total=0.0; count=0
            for item in items:
                price=float(request.form.get(f"worker_price_{item['item_id']}") or 0)
                deadline_raw=(request.form.get(f"deadline_{item['item_id']}") or "").strip()
                deadline_dt=datetime.fromisoformat(deadline_raw)
                if price<=0 or deadline_dt<=datetime.now():
                    raise ValueError(f"Enter a positive worker price and future deadline for {item['title']}.")
                if price>float(client["arrangement_amount"] or 0):
                    raise ValueError(f"Worker payable cannot exceed the client's saved billing arrangement amount for {item['title']}.")
                level=int(item["required_premium_level"] or 0)
                education_choices=worker_education_choices(worker_id)
                if item["education_level"] not in education_choices:
                    raise ValueError(f"{item['title']} requires {item['education_level']}, which is not among this worker's saved education levels.")
                if level>int(worker["premium_level"] or 0):
                    raise ValueError(f"{item['title']} requires Premium Level {level}, but this worker has only unlocked Level {int(worker['premium_level'] or 0)}.")
                client_price=float(client["arrangement_amount"] or 0)
                if client_price<=0:
                    raise ValueError("This client has no saved billing arrangement amount. Update it in Client Database before allocating; client price is not entered on this form.")
                description=item["description"] or ""
                try:
                    selected_questions=json.loads(item["questions_override_json"] or item["questions_json"] or "[]")
                except (TypeError,ValueError): selected_questions=[]
                if not isinstance(selected_questions,list) or not selected_questions:
                    raise ValueError(f"{item['title']} has no selected questions. Return to preparation and select at least one question or attach a question file.")
                assignment=db().execute("""INSERT INTO assignments(title,description,country,region,locality,institution,education_level,subject,client_name,client_email,client_reference,client_price,worker_price,client_id,deadline,attachment_path,questions_json,is_open,created_by,created_at,assigned_level)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?) RETURNING id""",
                    (item["title"],description,item["country"],client["state"] or "","",item["institution"],item["education_level"],item["subject"],client["name"],client["email"],client["public_id"],client_price,price,client["id"],deadline_dt.isoformat(timespec="minutes"),item["attachment_path"],json.dumps(selected_questions,ensure_ascii=False),str(session.get("admin_username") or "admin"),now,level)).fetchone()
                assignment_id=assignment["id"]
                question_file_path=generate_assignment_question_file(assignment_id,client,item,selected_questions)
                db().execute("UPDATE assignments SET question_file_path=? WHERE id=?",(question_file_path,assignment_id))
                sync_assignment_to_question_repository(assignment_id)
                claim=db().execute("INSERT INTO assignment_claims(assignment_id,worker_id,status,claimed_at,assigned_at) VALUES(?,?,'claimed',?,?) RETURNING id",(assignment_id,worker_id,now,now)).fetchone()
                db().execute("INSERT INTO allocation_batch_items(batch_id,assignment_id,worker_price,deadline,created_at) VALUES(?,?,?,?,?)",(allocation_id,assignment_id,price,deadline_dt.isoformat(timespec="minutes"),now))
                details=f"{item['title']}; client={client['public_id']}; worker={worker['worker_id']}; level={level}; worker_price={price}; deadline={deadline_dt.isoformat(timespec='minutes')}; batch={alloc_ref}"
                db().execute("INSERT INTO client_worker_action_log(client_id,worker_id,assignment_id,admin_id,action,details,created_at) VALUES(?,?,?,?,?,?,?)",(client["id"],worker_id,assignment_id,current_admin()["id"],"task_allocated",details,now))
                admin_audit("repository_task_allocated","assignment",assignment_id,details)
                total+=price; count+=1
                locked=not bool(worker["is_active"] and worker["is_approved"])
                access_note=" Your account is currently locked; this assignment is saved and will be ready when an administrator restores access." if locked else " Open My Tasks to begin."
                notification_title=(f"Paid client task: {client['name']}" if paid_client else f"{client['name']} has sent you a new task")
                notification_body=(f"A verified paying client, {client['name']}, has sent you a task. Payment: ${price:.2f} USD. Deadline: {deadline_dt.strftime('%d %b %Y, %I:%M %p')}.{access_note}")
                pending_notifications.append((worker_id,f"task-allocated-{claim['id']}",notification_title,notification_body,url_for("my_assignments"),"paid_client" if paid_client else "standard"))
            db().execute("UPDATE allocation_batches SET assignment_count=?,total_worker_pay=? WHERE id=?",(count,total,allocation_id))
            db().execute("UPDATE prepared_assignment_batches SET status='allocated',updated_at=? WHERE id=?",(now,batch["id"]))
            db().commit()
            allocation_committed=True
            for notification in pending_notifications:
                try:
                    create_worker_notification(*notification)
                except Exception:
                    app.logger.exception("Worker notification failed after prepared allocation commit")
            public_base=(os.environ.get("PUBLIC_BASE_URL") or request.host_url.rstrip("/")).rstrip("/")
            payment_deadlines=[]
            for item in items:
                item_price=float(request.form.get("worker_price_"+str(item["item_id"])) or 0)
                item_deadline=request.form.get("deadline_"+str(item["item_id"])) or ""
                payment_deadlines.append((item_price,item_deadline))
            mail_subject,mail_body=build_client_allocation_email(worker["full_name"],client["name"],client["country"],client["institution"],
                payment_deadlines,count,prior_task_count==0,public_base+url_for("my_assignments"),not (worker["is_active"] and worker["is_approved"]))
            try:
                email_ok,email_info=send_email(worker["email"],mail_subject,mail_body)
            except Exception as mail_error:
                email_ok,email_info=False,str(mail_error)
                app.logger.exception("Task allocation email failed after allocation commit")
            flash(f"Allocated {count} task(s) to {worker['full_name']}. Batch {alloc_ref} created. Email {'sent' if email_ok else 'not sent: '+str(email_info)}.","success" if email_ok else "warning")
            return redirect(url_for("admin_allocation_batches"))
        except (ValueError,TypeError) as exc:
            if allocation_committed:
                app.logger.exception("Prepared batch post-commit processing failed")
                flash("The assignment batch was saved and allocated. A notification may need to be resent.","warning")
                return redirect(url_for("admin_allocation_batches"))
            db().rollback(); flash(str(exc),"error")
        except Exception:
            if allocation_committed:
                app.logger.exception("Prepared batch post-commit processing failed")
                flash("The assignment batch was saved and allocated, but a follow-up notification failed. Check the server log.","warning")
                return redirect(url_for("admin_allocation_batches"))
            db().rollback(); app.logger.exception("Prepared batch allocation failed before commit"); flash("Allocation failed before saving. No tasks were committed. Check the server log for the exact cause.","error")
    required_education={str(item["education_level"]).strip() for item in items}
    required_premium=max([int(item["required_premium_level"] or 0) for item in items] or [0])
    preselected_worker_id=request.args.get("worker_id",type=int)
    preselected_worker=None
    if preselected_worker_id:
        candidate,ok,reasons=worker_allocation_eligibility(preselected_worker_id,False)
        if ok and set(worker_education_choices(candidate["id"])).intersection(required_education) and int(candidate["premium_level"] or 0)>=required_premium:
            preselected_worker=candidate
            workers=[candidate]
        else:
            workers=[]
            if ok:
                reasons=["Saved education level or unlocked premium level does not match these prepared assignments"]
            flash("Selected worker cannot receive these tasks: "+"; ".join(reasons),"warning")
    else:
        workers=[w for w in get_initial_allocation_workers() if set(worker_education_choices(w["id"])).intersection(required_education) and int(w["premium_level"] or 0)>=required_premium]
    return render_template("admin_allocate_prepared_batch.html",batch=batch,client=client,items=items,workers=workers,preselected_worker=preselected_worker)

@app.route("/admin/allocation/batches")
@admin_required
def admin_allocation_batches():
    batches=db().execute("""SELECT b.*,cl.name AS client_name,cl.public_id AS client_public_id,u.full_name AS worker_name,u.worker_id
        FROM allocation_batches b JOIN clients cl ON cl.id=b.client_id JOIN users u ON u.id=b.worker_id ORDER BY b.id DESC LIMIT 200""").fetchall()
    return render_template("admin_allocation_batches.html",batches=batches)

@app.route("/admin/allocation/batches/<batch_ref>/add",methods=["GET","POST"])
@admin_required
def admin_allocation_batch_add(batch_ref):
    batch=db().execute("SELECT * FROM allocation_batches WHERE batch_ref=?",(batch_ref,)).fetchone()
    if not batch: return "Allocation batch not found",404
    client=db().execute("SELECT * FROM clients WHERE id=? AND is_active=1",(batch["client_id"],)).fetchone()
    if not client:
        flash("This client profile is archived. You cannot add new tasks to it.","error")
        return redirect(url_for("admin_allocation_batches"))
    worker,worker_ok,worker_reasons=worker_allocation_eligibility(batch["worker_id"],False)
    if not worker_ok:
        flash("This worker cannot receive additional tasks: "+"; ".join(worker_reasons),"error")
        return redirect(url_for("admin_allocation_batch_detail",batch_ref=batch_ref))
    ensure_country_task_catalog(client["country"])
    worker_levels=worker_education_choices(worker["id"])
    if not worker_levels:
        flash("This worker must save at least one education level in their profile before allocation.","warning")
        return redirect(url_for("admin_client_worker_actions"))
    level_marks=",".join(["?"]*len(worker_levels))
    repository_rows=db().execute(f"SELECT * FROM task_repository WHERE is_active=1 AND created_by IS NULL AND lower(country)=lower(?) AND (COALESCE(institution,'')='' OR lower(institution)=lower(?)) AND (COALESCE(region,'')='' OR lower(region)=lower(?)) AND education_level IN ({level_marks}) AND required_premium_level<=? ORDER BY subject,title",(client["country"],client["institution"] or "",client["state"] or "",*worker_levels,int(worker["premium_level"] or 0))).fetchall()
    repository=[]
    for saved_task in repository_rows:
        try: saved_questions=json.loads(saved_task["questions_json"] or "[]")
        except (TypeError,ValueError): saved_questions=[]
        if is_answerable_task_question_set(saved_questions):
            repository.append(saved_task)
    if request.method=="POST":
        try:
            selected_ids=[int(x) for x in request.form.getlist("repository_task_ids") if str(x).isdigit()]
            if not selected_ids: raise ValueError("Select at least one ready-made assignment to add to this batch.")
            if float(client["arrangement_amount"] or 0)<=0: raise ValueError("Set the client's billing arrangement amount before adding tasks.")
            prior_task_count=int(db().execute("SELECT COUNT(*) FROM assignment_claims WHERE worker_id=?",(worker["id"],)).fetchone()[0] or 0)
            paid_client=is_verified_paying_client(client["email"])
            now=datetime.now().isoformat(timespec="seconds"); total=0.0; added=0; email_lines=[]
            for repo_id in selected_ids:
                item=db().execute("SELECT * FROM task_repository WHERE id=? AND is_active=1 AND created_by IS NULL",(repo_id,)).fetchone()
                if not item: raise ValueError("A selected task is no longer available in the existing database.")
                if (item["country"] or "").strip().casefold()!=(client["country"] or "").strip().casefold(): raise ValueError("Country mismatch. The repository task does not match this client.")
                if item["institution"] and item["institution"].strip().casefold()!=(client["institution"] or "").strip().casefold(): raise ValueError("Institution mismatch. The repository task does not match this client.")
                if item["region"] and item["region"].strip().casefold()!=(client["state"] or "").strip().casefold(): raise ValueError("State/region mismatch. The repository task does not match this client.")
                if (item["education_level"] or "").strip() not in worker_education_choices(worker["id"]): raise ValueError("The repository task education level does not match any of the worker's saved education levels.")
                if int(item["required_premium_level"] or 0)>int(worker["premium_level"] or 0): raise ValueError("The worker has not unlocked the premium level required by this repository task.")
                price=float(request.form.get(f"worker_price_{repo_id}") or 0)
                deadline_raw=(request.form.get(f"deadline_{repo_id}") or "").strip(); deadline_dt=datetime.fromisoformat(deadline_raw)
                if price<=0 or deadline_dt<=datetime.now(): raise ValueError(f"Enter a positive worker price and future deadline for {item['title']}.")
                if price>float(client["arrangement_amount"] or 0): raise ValueError(f"Worker payable cannot exceed the client's saved billing arrangement amount for {item['title']}.")
                try: selected_questions=json.loads(item["questions_json"] or "[]")
                except (TypeError,ValueError): selected_questions=[]
                if not is_answerable_task_question_set(selected_questions):
                    raise ValueError(f"{item['title']} must contain exactly three distinct, subject-specific questions before it can be added.")
                assignment=db().execute("""INSERT INTO assignments(title,description,country,region,locality,institution,education_level,subject,client_name,client_email,client_reference,client_price,worker_price,client_id,deadline,attachment_path,questions_json,is_open,created_by,created_at,assigned_level)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?) RETURNING id""",
                    (item["title"],item["description"],item["country"],client["state"] or "","",item["institution"],item["education_level"],item["subject"],client["name"],client["email"],client["public_id"],float(client["arrangement_amount"]),price,client["id"],deadline_dt.isoformat(timespec="minutes"),item["attachment_path"],json.dumps(selected_questions,ensure_ascii=False),str(session.get("admin_username") or "admin"),now,int(item["required_premium_level"] or 0))).fetchone()
                assignment_id=assignment["id"]
                question_file_path=generate_assignment_question_file(assignment_id,client,item,selected_questions)
                db().execute("UPDATE assignments SET question_file_path=? WHERE id=?",(question_file_path,assignment_id))
                claim=db().execute("INSERT INTO assignment_claims(assignment_id,worker_id,status,claimed_at,assigned_at) VALUES(?,?,'claimed',?,?) RETURNING id",(assignment_id,worker["id"],now,now)).fetchone()
                db().execute("INSERT INTO allocation_batch_items(batch_id,assignment_id,worker_price,deadline,created_at) VALUES(?,?,?,?,?)",(batch["id"],assignment_id,price,deadline_dt.isoformat(timespec="minutes"),now))
                details=f"Added {item['title']} to batch {batch_ref}; worker={worker['worker_id']}; worker_price={price}; deadline={deadline_dt.isoformat(timespec='minutes')}"
                db().execute("INSERT INTO client_worker_action_log(client_id,worker_id,assignment_id,admin_id,action,details,created_at) VALUES(?,?,?,?,?,?,?)",(client["id"],worker["id"],assignment_id,current_admin()["id"],"repository_task_allocated",details,now))
                admin_audit("task_added_to_allocation_batch","assignment",assignment_id,details)
                notification_title=(f"Paid client task: {client['name']}" if paid_client else f"{client['name']} has sent you an additional task")
                notification_body=f"A task has been sent by {client['name']}. Payment: ${price:.2f} USD. Deadline: {deadline_dt.strftime('%d %b %Y, %I:%M %p')}."
                create_worker_notification(worker["id"],f"task-allocated-{claim['id']}",notification_title,notification_body,url_for("assignment_work",assignment_id=assignment_id),"paid_client" if paid_client else "standard")
                total+=price; added+=1; email_lines.append((price,deadline_dt))
            db().execute("UPDATE allocation_batches SET assignment_count=assignment_count+?,total_worker_pay=total_worker_pay+? WHERE id=?",(added,total,batch["id"]))
            db().commit()
            public_base=(os.environ.get("PUBLIC_BASE_URL") or request.host_url.rstrip("/")).rstrip("/")
            mail_subject,mail_body=build_client_allocation_email(worker["full_name"],client["name"],client["country"],client["institution"],
                email_lines,added,prior_task_count==0,public_base+url_for("my_assignments"),not (worker["is_active"] and worker["is_approved"]))
            try:
                email_ok,email_info=send_email(worker["email"],mail_subject,mail_body)
            except Exception as mail_error:
                email_ok,email_info=False,str(mail_error); app.logger.exception("Additional task email failed after allocation commit")
            flash(f"Added {added} task(s) to batch {batch_ref}. Email {'sent' if email_ok else 'not sent: '+str(email_info)}.","success" if email_ok else "warning")
            return redirect(url_for("admin_allocation_batch_detail",batch_ref=batch_ref))
        except (ValueError,TypeError) as exc:
            db().rollback(); flash(str(exc),"error")
        except Exception:
            db().rollback(); app.logger.exception("Could not add tasks to allocation batch"); flash("Tasks were not added. Check the server log.","error")
    return render_template("admin_allocation_batch_add.html",batch=batch,client=client,worker=worker,repository=repository)

@app.route("/admin/allocation/batches/<batch_ref>")
@admin_required
def admin_allocation_batch_detail(batch_ref):
    batch=db().execute("""SELECT b.*,cl.name AS client_name,cl.public_id AS client_public_id,u.full_name AS worker_name,u.worker_id
        FROM allocation_batches b JOIN clients cl ON cl.id=b.client_id JOIN users u ON u.id=b.worker_id WHERE b.batch_ref=?""",(batch_ref,)).fetchone()
    if not batch: return "Allocation batch not found",404
    items=db().execute("""SELECT bi.*,a.title,a.subject,a.education_level,c.status AS task_status,c.id AS claim_id
        FROM allocation_batch_items bi JOIN assignments a ON a.id=bi.assignment_id
        LEFT JOIN assignment_claims c ON c.assignment_id=a.id AND c.worker_id=? WHERE bi.batch_id=? ORDER BY bi.id""",(batch["worker_id"],batch["id"])).fetchall()
    return render_template("admin_allocation_batch_detail.html",batch=batch,items=items)

@app.route("/admin/client-worker-actions", methods=["GET"])
@admin_required
def admin_client_worker_actions():
    worker_id=request.args.get("worker_id",type=int)
    preselected_worker=db().execute("SELECT id,worker_id,full_name FROM users WHERE id=? AND role='tutor'",(worker_id,)).fetchone() if worker_id else None
    where=" WHERE c.worker_id=?" if worker_id else ""
    params=(worker_id,) if worker_id else ()
    tasks=db().execute("""SELECT c.id AS claim_id,c.assignment_id,c.status,c.submitted_at,a.title,a.description,a.country,a.education_level,a.subject,
        a.client_name,a.deadline,a.worker_price,cl.public_id AS client_public_id,u.full_name AS worker_name,u.worker_id,
        ab.batch_ref FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id
        LEFT JOIN clients cl ON cl.id=a.client_id JOIN users u ON u.id=c.worker_id
        LEFT JOIN allocation_batch_items abi ON abi.assignment_id=a.id LEFT JOIN allocation_batches ab ON ab.id=abi.batch_id
        """+where+" ORDER BY c.id DESC LIMIT 200",params).fetchall()
    return render_template("admin_client_worker_actions.html",tasks=tasks,preselected_worker=preselected_worker)

@app.route("/admin/client-worker-actions/allocate", methods=["POST"])
@admin_required
def admin_allocate_client_task():
    allocation_committed=False
    try:
        client_id=int(request.form.get("client_id") or 0)
        worker_id=int(request.form.get("worker_id") or 0)
        assigned_level=int(request.form.get("assigned_level") or 0)
        title=(request.form.get("title") or "").strip()[:180]
        description=(request.form.get("description") or "").strip()[:12000]
        country=(request.form.get("country") or "Kenya").strip()[:100]
        education_level=(request.form.get("education_level") or "").strip()
        subject=(request.form.get("subject") or "").strip()[:120]
        institution=(request.form.get("institution") or "").strip()[:200]
        region=(request.form.get("region") or "").strip()[:160]
        locality=(request.form.get("locality") or "").strip()[:160]
        client_price=float(request.form.get("client_price") or 0)
        worker_price=float(request.form.get("worker_price") or 0)
        deadline_raw=(request.form.get("deadline") or "").strip()
        deadline_dt=datetime.fromisoformat(deadline_raw)
        deadline=deadline_dt.isoformat(timespec="minutes")
        client_ref=(request.form.get("client_reference") or "").strip()[:160]
        client=db().execute("SELECT * FROM clients WHERE id=? AND is_active=1",(client_id,)).fetchone()
        worker,worker_ok,worker_reasons=worker_allocation_eligibility(worker_id,True)
        prior_task_count=int(db().execute("SELECT COUNT(*) FROM assignment_claims WHERE worker_id=?",(worker_id,)).fetchone()[0] or 0)
        paid_client=is_verified_paying_client(client["email"]) if client else False
        if not worker_ok:
            raise ValueError("Worker is not eligible for initial allocation: "+"; ".join(worker_reasons))
        assigned_level=int(worker["premium_level"] or 0) if worker else 0
        if client and (client["country"] or "").strip().casefold()!=(country or "").strip().casefold():
            raise ValueError("The selected task country must match the selected client's country.")
        if not all([client,worker,title,description,education_level,subject]) or client_price<=0 or worker_price<=0 or worker_price>client_price:
            raise ValueError("Check the required task, client, worker and price fields.")
        if deadline_dt<=datetime.now():
            raise ValueError("The deadline must be in the future.")
        if assigned_level not in range(0,6) or assigned_level>int(worker["premium_level"] or 0):
            raise ValueError("The selected worker has not unlocked the assigned premium level.")
        saved_education=worker_education_choices(worker_id)
        if education_level not in saved_education:
            raise ValueError("The worker must have a saved education level matching this task before allocation.")
        attachment=request.files.get("attachment")
        attachment_path=""
        if attachment and attachment.filename:
            filename=secure_filename(attachment.filename)
            ext=filename.rsplit(".",1)[-1].lower() if "." in filename else ""
            if ext not in {"pdf","doc","docx","ppt","pptx","xls","xlsx","txt","zip","jpg","jpeg","png","webp"}:
                raise ValueError("Unsupported attachment type.")
            attachment_path=f"task_{secrets.token_hex(6)}_{filename}"
            attachment.save(os.path.join(UPLOAD_DIR,attachment_path))
        now=datetime.now().isoformat(timespec="seconds")
        manual_questions=[{"prompt":description,"type":"long"}]
        created=db().execute("""INSERT INTO assignments(title,description,country,region,locality,institution,education_level,subject,
            client_name,client_email,client_reference,client_price,worker_price,client_id,deadline,attachment_path,questions_json,is_open,created_by,created_at,assigned_level)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?) RETURNING id""",
            (title,description,country,region,locality,institution,education_level,subject,client["name"],client["email"],client_ref,
             client_price,worker_price,client_id,deadline,attachment_path,json.dumps(manual_questions,ensure_ascii=False),str(session.get("admin_username") or "admin"),now,assigned_level))
        assignment_id=created.fetchone()[0]
        question_file_path=generate_assignment_question_file(assignment_id,client,{"subject":subject,"institution":institution,"education_level":education_level,"description":description},manual_questions)
        db().execute("UPDATE assignments SET question_file_path=? WHERE id=?",(question_file_path,assignment_id))
        sync_assignment_to_question_repository(assignment_id)
        claim=db().execute("""INSERT INTO assignment_claims(assignment_id,worker_id,status,claimed_at,assigned_at)
            VALUES(?,?,'claimed',?,?) RETURNING id""",(assignment_id,worker_id,now,now))
        claim_id=claim.fetchone()[0]
        admin_id=current_admin()["id"]
        details=f"{title}; client={client['public_id']}; worker={worker['worker_id']}; level={assigned_level}; client_price={client_price}; worker_price={worker_price}; deadline={deadline}"
        admin_audit("client_task_allocated","assignment",assignment_id,details)
        db().execute("""INSERT INTO client_worker_action_log(client_id,worker_id,assignment_id,admin_id,action,details,created_at)
            VALUES(?,?,?,?,?,?,?)""",(client_id,worker_id,assignment_id,admin_id,"task_allocated",details,now))
        db().commit()
        allocation_committed=True
        task_url=(os.environ.get("PUBLIC_BASE_URL") or request.host_url.rstrip("/")).rstrip("/") + url_for("assignment_work",assignment_id=assignment_id)
        locked=not bool(worker["is_active"] and worker["is_approved"])
        access_note=" Your account is currently locked by Acadexa; this task is saved for you and will be available to handle after an administrator restores access." if locked else " Open My Tasks to begin."
        notification_title=(f"Paid client task: {client['name']}" if paid_client else f"{client['name']} has sent you a new task")
        notification_body=f"A task has been sent by {client['name']}. Payment: ${worker_price:.2f} USD. Deadline: {deadline_dt.strftime('%d %b %Y, %I:%M %p')}."
        create_worker_notification(worker_id,f"task-allocated-{claim_id}",notification_title,notification_body,url_for("my_assignments"),"paid_client" if paid_client else "standard")
        mail_subject,mail_body=build_client_allocation_email(worker["full_name"],client["name"],client["country"],institution,
            [(worker_price,deadline)],1,prior_task_count==0,task_url,locked)
        email_ok,email_info=send_email(worker["email"],mail_subject,mail_body)
        flash(f"Task allocated successfully to {worker['full_name']}. In-app notification created; email {'sent' if email_ok else 'could not be sent: '+str(email_info)}.", "success" if email_ok else "warning")
    except (ValueError,TypeError) as exc:
        db().rollback()
        flash(str(exc) or "Please check the task details.", "error")
    except Exception:
        if allocation_committed:
            app.logger.exception("Client-worker allocation follow-up failed after commit")
            flash("The assignment was saved and allocated. A notification may need to be resent.", "warning")
        else:
            db().rollback()
            app.logger.exception("Client-worker task allocation failed before commit")
            flash("Task allocation failed before saving. No assignment was committed; check the server log.", "error")
    return redirect(url_for("admin_client_worker_actions"))


@app.route("/admin/assignment/<int:assignment_id>/allocate", methods=["POST"])
@admin_required
def admin_allocate_existing_task(assignment_id):
    allocation_committed=False
    try:
        worker_id=int(request.form.get("worker_id") or 0)
        deadline_raw=(request.form.get("deadline") or "").strip()
        task=db().execute("SELECT * FROM assignments WHERE id=? FOR UPDATE",(assignment_id,)).fetchone()
        worker,worker_ok,worker_reasons=worker_allocation_eligibility(worker_id,False)
        existing=db().execute("SELECT id FROM assignment_claims WHERE assignment_id=? LIMIT 1",(assignment_id,)).fetchone()
        archived=db().execute("SELECT id FROM assignment_archives WHERE assignment_id=? LIMIT 1",(assignment_id,)).fetchone()
        if not task:
            raise ValueError("The saved assignment could not be found.")
        if not worker or not worker_ok:
            raise ValueError("Worker is not eligible for allocation: "+"; ".join(worker_reasons or ["Select an eligible worker."]))
        if existing or archived:
            raise ValueError("This assignment has already been allocated or archived. Create a new assignment if more work is required.")
        if not deadline_raw:
            deadline_raw=task["deadline"] or ""
        try:
            deadline_dt=datetime.fromisoformat(deadline_raw)
        except (TypeError,ValueError):
            raise ValueError("Choose a valid assignment deadline.")
        if deadline_dt<=datetime.now():
            raise ValueError("Choose a future task deadline.")
        if task["education_level"] not in worker_education_choices(worker_id):
            raise ValueError("The task education level does not match any of the worker's saved profile levels.")

        prior_task_count=int(db().execute("SELECT COUNT(*) FROM assignment_claims WHERE worker_id=?",(worker_id,)).fetchone()[0] or 0)
        paid_client=is_verified_paying_client(task["client_email"])
        now=datetime.now().isoformat(timespec="seconds")
        deadline=deadline_dt.isoformat(timespec="minutes")
        assigned_level=int(worker["premium_level"] or 0)
        db().execute("UPDATE assignments SET assigned_level=?,deadline=?,is_open=0 WHERE id=?",(assigned_level,deadline,assignment_id))
        created=db().execute("INSERT INTO assignment_claims(assignment_id,worker_id,status,claimed_at,assigned_at) VALUES(?,?,'claimed',?,?) RETURNING id",
            (assignment_id,worker_id,now,now))
        claim_id=created.fetchone()[0]
        client_row=db().execute("SELECT * FROM clients WHERE id=? AND is_active=1",(task["client_id"],)).fetchone() if task["client_id"] else None
        if task["client_id"] and not client_row:
            raise ValueError("This task belongs to an archived client. Reactivate the client or prepare a new assignment under an active client profile.")
        client_code=client_row["public_id"] if client_row else (task["client_reference"] or "Client")
        if not (task["question_file_path"] or "").strip():
            try:
                task_questions=json.loads(task["questions_json"] or "[]")
            except (TypeError,ValueError):
                task_questions=[]
            if not task_questions:
                task_questions=[{"prompt":task["description"] or "Complete the task according to the original instructions and submit your answer file.","type":"long"}]
            client_for_file=client_row or {"public_id":client_code,"name":task["client_name"],"institution":task["institution"],"country":task["country"],"state":task["region"]}
            question_file_path=generate_assignment_question_file(assignment_id,client_for_file,task,task_questions)
            db().execute("UPDATE assignments SET questions_json=?,question_file_path=? WHERE id=?",(json.dumps(task_questions,ensure_ascii=False),question_file_path,assignment_id))
        details=f"{task['title']}; client={client_code}; worker={worker['worker_id']}; level={assigned_level}; deadline={deadline}"
        admin_audit("existing_task_allocated","assignment",assignment_id,details)
        db().execute("INSERT INTO client_worker_action_log(client_id,worker_id,assignment_id,admin_id,action,details,created_at) VALUES(?,?,?,?,?,?,?)",
            (task["client_id"],worker_id,assignment_id,current_admin()["id"],"existing_task_allocated",details,now))
        db().commit()
        allocation_committed=True
    except (ValueError,TypeError) as exc:
        if allocation_committed:
            app.logger.exception("Saved assignment post-commit processing failed")
            flash("The saved assignment was successfully allocated. A follow-up notification may need to be resent.","warning")
        else:
            db().rollback()
            flash(str(exc) or "Check the assignment allocation details.","error")
        return redirect(url_for("admin_assignments"))
    except Exception:
        if allocation_committed:
            app.logger.exception("Saved assignment follow-up failed after commit")
            flash("The saved assignment was successfully allocated, but a follow-up notification failed. Check the server log.","warning")
        else:
            db().rollback()
            app.logger.exception("Saved assignment allocation failed before commit")
            flash("Allocation failed before saving. No changes were committed. Check the server log for the exact cause.","error")
        return redirect(url_for("admin_assignments"))

    # Notifications are deliberately outside the allocation transaction. A mail or
    # notification failure must never undo or misreport a successfully committed task.
    public_base=(os.environ.get("PUBLIC_BASE_URL") or request.host_url.rstrip("/")).rstrip("/")
    task_url=public_base+url_for("assignment_work",assignment_id=assignment_id)
    locked=not bool(worker["is_active"] and worker["is_approved"])
    access_note=" Your account is currently locked; this task is saved and will be ready when an administrator restores access." if locked else " Open My Tasks to begin."
    try:
        notification_title=(f"Paid client task: {task['client_name']}" if paid_client else f"{task['client_name']} has sent you a new task")
        notification_body=f"A task has been sent by {task['client_name']}. Payment: ${float(task['worker_price'] or 0):.2f} USD. Deadline: {deadline_dt.strftime('%d %b %Y, %I:%M %p')}."
        create_worker_notification(worker_id,f"task-allocated-{claim_id}",notification_title,notification_body,url_for("my_assignments"),"paid_client" if paid_client else "standard")
    except Exception:
        app.logger.exception("Saved assignment in-app notification failed after commit")
    mail_subject,email_body=build_client_allocation_email(worker["full_name"],task["client_name"],
        (client_row["country"] if client_row else task["country"]),
        (client_row["institution"] if client_row else task["institution"]),
        [(float(task["worker_price"] or 0),deadline)],1,prior_task_count==0,task_url,locked)
    try:
        email_ok,email_info=send_email(worker["email"],f"Acadexa: new task from {task['client_name']}",email_body)
    except Exception as mail_error:
        email_ok,email_info=False,str(mail_error)
        app.logger.exception("Saved assignment email failed after allocation commit")
    flash(f"Saved assignment ACX-{assignment_id:06d} was allocated successfully to {worker['full_name']}. Email {'sent' if email_ok else 'not sent: '+str(email_info)}.","success" if email_ok else "warning")
    return redirect(url_for("admin_assignments"))

@app.route("/admin/premium-workers")
@admin_required
def admin_premium_workers():
    workers=db().execute("""SELECT u.*, (SELECT MAX(created_at) FROM worker_level_history h WHERE h.worker_id=u.id AND h.to_level=u.premium_level) AS level_unlocked_at
        FROM users u WHERE u.role='tutor' AND u.premium_level>0 ORDER BY u.premium_level,u.full_name""").fetchall()
    all_workers=db().execute("SELECT id,worker_id,full_name,email,phone,premium_level,loyalty_points,star_rating FROM users WHERE role='tutor' ORDER BY full_name").fetchall()
    return render_template("admin_premium_levels.html",workers=workers,all_workers=all_workers)

@app.route("/admin/premium-level-code", methods=["POST"])
@admin_required
def admin_issue_level_code():
    try:
        worker_id=int(request.form.get("worker_id") or 0)
        level=int(request.form.get("level") or 0)
        worker=db().execute("SELECT * FROM users WHERE id=? AND role='tutor'",(worker_id,)).fetchone()
        if not worker or level!=int(worker["premium_level"] or 0)+1 or level not in range(1,6):
            raise ValueError("Only the next sequential premium level can be issued.")
        code=secrets.token_urlsafe(9).replace("-","").replace("_","")[:12].upper()
        now=datetime.now().isoformat(timespec="seconds")
        expires=(datetime.now()+timedelta(days=30)).isoformat(timespec="seconds")
        db().execute("UPDATE worker_level_codes SET revoked_at=? WHERE worker_id=? AND level=? AND used_at=''",(now,worker_id,level))
        db().execute("""INSERT INTO worker_level_codes(code_hash,level,worker_id,created_by,created_at,expires_at)
            VALUES(?,?,?,?,?,?)""",(generate_password_hash(code),level,worker_id,current_admin()["id"],now,expires))
        admin_audit("premium_level_code_issued","worker",worker_id,f"Level {level}; expires {expires}")
        db().commit()
        flash(f"Single-use code for {worker['worker_id']} · Level {level}: {code} (copy it now; it will not be shown again).", "success")
    except (ValueError,TypeError) as exc:
        db().rollback()
        flash(str(exc) or "Could not issue code.", "error")
    return redirect(url_for("admin_premium_workers"))

@app.route("/upgrade",methods=["GET"])
@login_required
@roles("tutor")
def worker_upgrade():
    user=current_user()
    current=int(user["premium_level"] or 0)
    next_level=min(5,current+1)
    history=db().execute("SELECT from_level,to_level,points_awarded,stars_awarded,created_at FROM worker_level_history WHERE worker_id=? ORDER BY id DESC",(user["id"],)).fetchall()
    contact=db().execute("SELECT setting_value FROM app_settings WHERE setting_key='help_desk_contact'").fetchone()
    contact_number=contact["setting_value"] if contact else os.environ.get("ACADEXA_HELP_DESK_NUMBER","0753209886")
    # WhatsApp wa.me links require a country-code number without a leading plus or zero.
    contact_digits="".join(ch for ch in str(contact_number or "") if ch.isdigit())
    if contact_digits.startswith("0"):
        contact_whatsapp_number="254"+contact_digits[1:]
    elif contact_digits.startswith("254"):
        contact_whatsapp_number=contact_digits
    elif len(contact_digits)==9 and contact_digits.startswith("7"):
        contact_whatsapp_number="254"+contact_digits
    else:
        contact_whatsapp_number=contact_digits
    # Open a direct WhatsApp chat with a ready-to-send premium-level upgrade enquiry.
    worker_reference = str(user.get("worker_id") or user.get("id") or "").strip()
    support_message = (
        "Hello Acadexa Support,\n\n"
        "I would like to request an upgrade of my task level. "
        f"My Acadexa Worker ID is {worker_reference or 'not provided'}, and my current level is Level {current}.\n\n"
        "Please guide me on the qualification requirements and the steps I should complete "
        "to unlock the next level and access higher-paying assignments.\n\n"
        "Thank you."
    )
    contact_whatsapp_url=(
        f"https://wa.me/{contact_whatsapp_number}?text={quote(support_message)}"
        if contact_whatsapp_number else "https://wa.me/"
    )
    return render_template("worker_upgrade.html",user=user,current_level=current,next_level=next_level,history=history,contact_number=contact_number,contact_whatsapp_url=contact_whatsapp_url)

@app.route("/premium-levels/unlock", methods=["POST"])
@login_required
@roles("tutor")
def worker_unlock_premium_level():
    user=current_user()
    code=(request.form.get("code") or "").strip().upper()
    now=datetime.now().isoformat(timespec="seconds")
    current=int(user["premium_level"] or 0)
    target=current+1
    candidates=db().execute("""SELECT * FROM worker_level_codes WHERE worker_id=? AND level=? AND used_at='' AND revoked_at=''
        AND (expires_at='' OR expires_at>?) ORDER BY id DESC""",(user["id"],target,now)).fetchall()
    match=next((item for item in candidates if check_password_hash(item["code_hash"],code)),None)
    if not match:
        flash("That code is invalid, expired, already used, or not assigned to your next level.", "error")
        return redirect(url_for("worker_upgrade"))
    code_update=db().execute("UPDATE worker_level_codes SET used_at=? WHERE id=? AND used_at=''",(now,match["id"]))
    level_update=db().execute("UPDATE users SET premium_level=?,star_rating=CASE WHEN COALESCE(star_rating,3)<10 THEN COALESCE(star_rating,3)+1 ELSE 10 END WHERE id=? AND premium_level=?",(target,user["id"],current))
    if getattr(level_update,"rowcount",1)==0:
        db().rollback()
        flash("Your premium level changed in another session. Refresh the Upgrade page and use the next level code.","warning")
        return redirect(url_for("worker_upgrade"))
    loyalty_adjustment(user["id"],4,f"Successful Level {target} upgrade")
    db().execute("""INSERT INTO worker_level_history(worker_id,from_level,to_level,points_awarded,stars_awarded,code_id,created_at)
        VALUES(?,?,?,?,?,?,?)""",(user["id"],current,target,4,1,match["id"],now))
    db().execute("""INSERT INTO client_worker_action_log(client_id,worker_id,assignment_id,admin_id,action,details,created_at)
        VALUES(NULL,?,NULL,NULL,'premium_level_unlocked',?,?)""",(user["id"],f"Worker unlocked Level {target}; +4 loyalty; +1 star",now))
    db().commit()
    create_worker_notification(user["id"],f"premium-level-{target}-unlocked","Premium level unlocked",
        f"Congratulations! You unlocked Level {target}, earned 4 loyalty points and 1 star. Higher levels can improve your access to better-paying client tasks.",url_for("my_assignments"))
    send_email(user["email"],f"Acadexa: Premium Level {target} unlocked",
        f"Hello {user['full_name']},\n\nYou successfully unlocked Premium Level {target}. You earned 4 loyalty points and 1 star. This can improve your opportunities for better-paying client tasks.\n\nAcadexa Team")
    flash(f"Level {target} unlocked. 4 loyalty points and 1 star have been added.", "success")
    return redirect(url_for("worker_upgrade"))

def calculate_worker_star_suggestion(worker_id, loyalty_points):
    recent=db().execute("""SELECT c.submitted_at,a.deadline FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id
        WHERE c.worker_id=? AND c.submitted_at<>'' ORDER BY c.submitted_at DESC LIMIT 10""",(worker_id,)).fetchall()
    if recent:
        on_time=sum(1 for r in recent if r["deadline"] and r["submitted_at"] and r["submitted_at"]<=r["deadline"])
        punctuality=on_time/len(recent)
        punctuality_text=f"{on_time}/{len(recent)}"
    else:
        punctuality=0.5
        punctuality_text="No completed tasks yet"
    points=max(0,min(100,int(loyalty_points or 0)))
    loyalty_component=int(round((points-12)/88*4))
    punctuality_component=int(round((punctuality-0.5)*4))
    suggested=max(1,min(10,3+loyalty_component+punctuality_component))
    return suggested,punctuality_text,loyalty_component,punctuality_component

@app.route("/admin/worker-star-reviews")
@admin_required
def admin_worker_star_reviews():
    rows=db().execute("SELECT id,worker_id,full_name,loyalty_points,star_rating FROM users WHERE role='tutor' ORDER BY full_name").fetchall()
    workers=[]
    for row in rows:
        suggested,punctuality,loyalty_component,punctuality_component=calculate_worker_star_suggestion(row["id"],row["loyalty_points"])
        workers.append({**dict(row),"suggested":suggested,"punctuality":punctuality,
            "loyalty_component":loyalty_component,"punctuality_component":punctuality_component})
    return render_template("admin_star_reviews.html",workers=workers)

@app.route("/admin/worker/<int:worker_id>/confirm-stars", methods=["POST"])
@admin_required
def admin_confirm_worker_stars(worker_id):
    stars=max(1,min(10,request.form.get("stars",3,type=int)))
    worker=db().execute("SELECT id,loyalty_points,star_rating,email,full_name FROM users WHERE id=? AND role='tutor'",(worker_id,)).fetchone()
    if not worker:
        flash("Worker not found.", "error")
        return redirect(url_for("admin_worker_star_reviews"))
    suggested,_,loyalty_component,punctuality_component=calculate_worker_star_suggestion(worker_id,worker["loyalty_points"])
    old_stars=int(worker["star_rating"] or 3)
    db().execute("UPDATE users SET star_rating=? WHERE id=?",(stars,worker_id))
    db().execute("""INSERT INTO worker_star_reviews(worker_id,suggested_stars,confirmed_stars,loyalty_component,punctuality_component,status,admin_id,created_at,confirmed_at)
        VALUES(?,?,?,?,?,'confirmed',?,?,?)""",(worker_id,suggested,stars,loyalty_component,punctuality_component,current_admin()["id"],datetime.now().isoformat(timespec="seconds"),datetime.now().isoformat(timespec="seconds")))
    admin_audit("worker_stars_confirmed","worker",worker_id,f"Suggested {suggested}; confirmed {stars}")
    db().commit()
    if stars>old_stars:
        create_worker_notification(worker_id,f"star-rating-increased-{stars}-{datetime.now().strftime('%Y%m%d%H%M%S')}","Your Acadexa star rating increased",
            f"Your confirmed rating has increased to {stars} out of 10 stars. Keep delivering quality work and meeting deadlines to improve your opportunities.",url_for("profile"))
    flash("Worker star rating confirmed.", "success")
    return redirect(url_for("admin_worker_star_reviews"))

@app.route("/admin/contact-settings", methods=["GET","POST"])
@admin_required
def admin_contact_settings():
    if request.method=="POST":
        number=re.sub(r"[^0-9+]", "", (request.form.get("contact_number") or "").strip())[:25]
        tutorial_url=(request.form.get("youtube_tutorial_url") or "").strip()[:500]
        valid_tutorial=(not tutorial_url or (tutorial_url.startswith("https://") and ("youtube.com/" in tutorial_url.lower() or "youtu.be/" in tutorial_url.lower())))
        if len(re.sub(r"\D","",number))<9:
            flash("Enter a valid Help Desk contact number.", "error")
        elif not valid_tutorial:
            flash("Enter a valid YouTube URL beginning with https://youtube.com/ or https://youtu.be/.", "error")
        else:
            db().execute("INSERT INTO app_settings(setting_key,setting_value) VALUES('help_desk_contact',?) ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",(number,))
            db().execute("INSERT INTO app_settings(setting_key,setting_value) VALUES('youtube_tutorial_url',?) ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",(tutorial_url,))
            admin_audit("help_desk_contact_updated","setting","help_desk_contact","Help Desk contact number updated")
            admin_audit("youtube_tutorial_updated","setting","youtube_tutorial_url","Home page YouTube getting-started link updated")
            db().commit()
            flash("Contact and YouTube tutorial settings saved.", "success")
        return redirect(url_for("admin_contact_settings"))
    row=db().execute("SELECT setting_value FROM app_settings WHERE setting_key='help_desk_contact'").fetchone()
    tutorial_row=db().execute("SELECT setting_value FROM app_settings WHERE setting_key='youtube_tutorial_url'").fetchone()
    number=row["setting_value"] if row else os.environ.get("ACADEXA_HELP_DESK_NUMBER","0753209886")
    tutorial_url=tutorial_row["setting_value"] if tutorial_row else ""
    return render_template("admin_contact_settings.html",contact_number=number,youtube_tutorial_url=tutorial_url)

@app.route("/admin/assignments", methods=["GET"])
@admin_required
def admin_assignments():
    q=(request.args.get("q") or "").strip()[:120]
    status_filter=(request.args.get("status") or "all").strip().lower()
    country_filter=(request.args.get("country") or "").strip()[:100]
    level_filter=(request.args.get("level") or "").strip()[:100]
    date_from=(request.args.get("date_from") or "").strip()[:10]
    date_to=(request.args.get("date_to") or "").strip()[:10]
    premium_level=request.args.get("premium_level",type=int)
    sort=(request.args.get("sort") or "newest").strip().lower()
    sort_sql={"oldest":"id ASC","title":"title ASC","client":"client_name ASC","price_high":"client_price DESC","price_low":"client_price ASC"}.get(sort,"id DESC")
    page=max(1,request.args.get("page",1,type=int))
    where=[]; params=[]
    if q:
        where.append("(title LIKE ? OR client_name LIKE ? OR client_email LIKE ? OR subject LIKE ? OR country LIKE ? OR institution LIKE ? OR region LIKE ? OR locality LIKE ? OR EXISTS (SELECT 1 FROM clients cl WHERE cl.id=a.client_id AND cl.public_id LIKE ?))")
        params.extend([f"%{q}%"]*9)
    if status_filter=="open": where.append("NOT EXISTS (SELECT 1 FROM assignment_claims c WHERE c.assignment_id=a.id) AND NOT EXISTS (SELECT 1 FROM assignment_archives ar WHERE ar.assignment_id=a.id)")
    elif status_filter=="closed": where.append("(EXISTS (SELECT 1 FROM assignment_claims c WHERE c.assignment_id=a.id) OR EXISTS (SELECT 1 FROM assignment_archives ar WHERE ar.assignment_id=a.id))")
    if country_filter: where.append("country=?"); params.append(country_filter)
    if level_filter: where.append("education_level=?"); params.append(level_filter)
    if date_from: where.append("substr(created_at,1,10)>=?"); params.append(date_from)
    if date_to: where.append("substr(created_at,1,10)<=?"); params.append(date_to)
    if premium_level is not None and premium_level in range(0,6): where.append("assigned_level=?"); params.append(premium_level)
    where_sql=(" WHERE "+" AND ".join(where)) if where else ""
    total_assignments=int(db().execute("SELECT COUNT(*) FROM assignments a"+where_sql.replace("title","a.title").replace("client_name","a.client_name").replace("client_email","a.client_email").replace("subject","a.subject").replace("country","a.country").replace("institution","a.institution").replace("region","a.region").replace("locality","a.locality").replace("education_level","a.education_level"),tuple(params)).fetchone()[0] or 0)
    assignments=db().execute("SELECT a.*,CASE WHEN EXISTS (SELECT 1 FROM assignment_claims c WHERE c.assignment_id=a.id) OR EXISTS (SELECT 1 FROM assignment_archives ar WHERE ar.assignment_id=a.id) THEN 1 ELSE 0 END AS allocation_count,(SELECT public_id FROM clients cl WHERE cl.id=a.client_id) AS client_public_id FROM assignments a"+where_sql.replace("is_open","a.is_open").replace("title","a.title").replace("client_name","a.client_name").replace("client_email","a.client_email").replace("subject","a.subject").replace("country","a.country").replace("institution","a.institution").replace("region","a.region").replace("locality","a.locality").replace("education_level","a.education_level")+f" ORDER BY {sort_sql} LIMIT 25 OFFSET ?",tuple(params+[ (page-1)*25 ])).fetchall()
    submissions = db().execute("""SELECT c.*,a.title,a.country,a.education_level,a.subject,a.client_name,a.client_email,a.client_price,a.worker_price,
        u.full_name AS worker_name,u.username AS worker_username,e.status AS earning_status
        FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id JOIN users u ON u.id=c.worker_id
        LEFT JOIN assignment_earnings e ON e.assignment_id=a.id AND e.worker_id=c.worker_id
        WHERE c.status='submitted' ORDER BY c.submitted_at DESC""").fetchall()
    workers = get_initial_allocation_workers()
    earnings = db().execute("SELECT e.*,a.title,u.full_name AS worker_name,u.username AS worker_username FROM assignment_earnings e JOIN assignments a ON a.id=e.assignment_id JOIN users u ON u.id=e.worker_id ORDER BY e.id DESC").fetchall()
    group_url = "https://t.me/AcadexaKe"
    clients=db().execute("SELECT * FROM clients WHERE is_active=1 ORDER BY public_id,name").fetchall()
    client_history_by_email={}
    for client_row in clients:
        client_history_by_email[client_row["email"]]=db().execute("""SELECT a.title,a.created_at,a.client_price,a.worker_price,
            c.status AS work_status,e.status AS billing_status FROM assignments a
            LEFT JOIN assignment_claims c ON c.assignment_id=a.id
            LEFT JOIN assignment_earnings e ON e.assignment_id=a.id AND e.worker_id=c.worker_id
            WHERE lower(a.client_email)=lower(?) ORDER BY a.id DESC""",(client_row["email"],)).fetchall()
    return render_template("admin_assignments.html", assignments=assignments, submissions=submissions, workers=workers, earnings=earnings,
        clients=clients, client_history_by_email=client_history_by_email, countries=ENGLISH_SPEAKING_COUNTRIES, group_url=group_url,
        search_query=q,status_filter=status_filter,country_filter=country_filter,level_filter=level_filter,date_from=date_from,date_to=date_to,premium_level=premium_level,sort=sort,page=page,total_pages=max(1,(total_assignments+24)//25),total_assignments=total_assignments)

@app.route("/admin/assignment/create", methods=["POST"])
@admin_required
def admin_create_assignment():
    try:
        title=(request.form.get("title") or "").strip()[:180]
        country=(request.form.get("country") or "").strip()
        level=(request.form.get("education_level") or "").strip()
        subject=(request.form.get("subject") or "").strip()
        region=(request.form.get("region") or "").strip()[:160]
        locality=(request.form.get("locality") or "").strip()[:160]
        institution=(request.form.get("institution") or "").strip()[:200]
        client=(request.form.get("client_name") or "").strip()
        email=(request.form.get("client_email") or "").strip()
        client_price=float(request.form.get("client_price") or 0)
        worker_price=float(request.form.get("worker_price") or 0)
        region=(request.form.get("region") or "").strip()[:160]
        locality=(request.form.get("locality") or "").strip()[:160]
        institution=(request.form.get("institution") or "").strip()[:200]
        if not all([title,country,level,subject,client,email]) or "@" not in email or client_price <= 0 or worker_price < 1.30 or worker_price > 4.00 or worker_price > client_price:
            raise ValueError()
        attachment=request.files.get("attachment")
        attachment_path=""
        if attachment and attachment.filename:
            filename=secure_filename(attachment.filename)
            ext=filename.rsplit(".",1)[-1].lower() if "." in filename else ""
            if ext not in {"pdf","doc","docx","ppt","pptx","xls","xlsx","txt","zip","jpg","jpeg","png","webp"}:
                raise ValueError()
            attachment_path=f"assignment_{secrets.token_hex(5)}_{filename}"
            attachment.save(os.path.join(UPLOAD_DIR,attachment_path))
        now=datetime.now().isoformat(timespec="seconds")
        client_row=db().execute("SELECT id,is_active FROM clients WHERE lower(email)=lower(?)",(email,)).fetchone()
        if client_row and not client_row["is_active"]:
            raise ValueError("This email belongs to an archived client profile. Select or reactivate the client from the Client Database before creating a task.")
        if client_row:
            client_id=client_row["id"]
            db().execute("UPDATE clients SET name=?,country=?,arrangement_amount=?,updated_at=? WHERE id=?",
                (client,country,client_price,now,client_id))
        else:
            created_client=db().execute("INSERT INTO clients(name,email,country,arrangement_amount,is_active,created_at,updated_at) VALUES(?,?,?,?,1,?,?) RETURNING id",
                (client,email,country,client_price,now,now))
            client_id=created_client.fetchone()[0]
            ensure_client_public_id(client_id)
        created=db().execute("""INSERT INTO assignments(title,description,country,region,locality,institution,education_level,subject,client_name,client_email,client_reference,client_price,worker_price,client_id,deadline,attachment_path,is_open,created_by,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?) RETURNING id""",(title,(request.form.get("description") or "").strip(),country,region,locality,institution,level,subject,client,email,(request.form.get("client_reference") or "").strip(),client_price,worker_price,client_id,(request.form.get("deadline") or "").strip(),attachment_path,str(session.get("admin_username") or "admin"),now))
        assignment_id=created.fetchone()[0]
        sync_assignment_to_question_repository(assignment_id)
        admin_audit("assignment_created","assignment",assignment_id,f"{title} · {client} · {country}")
        db().commit()
        flash("Task created. Allocate it to a specific worker through Client–Worker Actions.","success")
    except (ValueError, TypeError):
        db().rollback()
        flash("Check all required assignment details, email and prices. Worker payment must not exceed client billing price.","error")
    return redirect(url_for("admin_assignments"))

@app.route("/admin/clients/create-record", methods=["POST"])
@admin_required
def admin_create_client_record():
    name=(request.form.get("name") or "").strip()
    email=(request.form.get("email") or "").strip().lower()
    country=(request.form.get("country") or "").strip()
    state=(request.form.get("state") or "").strip()[:120]
    institution=(request.form.get("institution") or "").strip()[:240]
    education_level=(request.form.get("education_level") or "").strip()[:120]
    phone=(request.form.get("phone") or "").strip()
    try: amount=float(request.form.get("arrangement_amount") or 0)
    except ValueError: amount=0
    if len(name)<2 or "@" not in email or amount<0:
        flash("Enter a valid client name, email and arrangement amount.","error")
    else:
        existing=db().execute("SELECT id,is_active FROM clients WHERE lower(email)=lower(?)",(email,)).fetchone()
        now=datetime.now().isoformat(timespec="seconds")
        if existing and existing["is_active"]:
            flash("A client with this email already exists. Edit the saved record instead.","info")
        elif existing:
            active_count=int(db().execute("SELECT COUNT(*) FROM clients WHERE is_active=1").fetchone()[0] or 0)
            if active_count>=150:
                flash("The active client directory is limited to 150 profiles. Archive an unused profile before reactivating another.","error")
                return redirect(url_for("admin_clients"))
            new_client_id=existing["id"]
            db().execute("UPDATE clients SET name=?,country=?,state=?,institution=?,education_level=?,phone=?,arrangement_amount=?,notes=?,is_active=1,updated_at=? WHERE id=?",
                (name,country,state,institution,education_level,phone,amount,(request.form.get("notes") or "").strip()[:1000],now,new_client_id))
            admin_audit("client_reactivated","client",new_client_id,f"{name} · {email}; archived profile restored to active directory")
            db().commit()
            flash("Archived client profile reactivated with its original unique reference. Historical records remain linked.","success")
        else:
            active_count=int(db().execute("SELECT COUNT(*) FROM clients WHERE is_active=1").fetchone()[0] or 0)
            if active_count>=150:
                flash("The active client directory is limited to 150 profiles. Archive an unused profile before adding another.","error")
                return redirect(url_for("admin_clients"))
            created=db().execute("INSERT INTO clients(name,email,country,state,institution,education_level,phone,arrangement_amount,notes,is_active,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,1,?,?) RETURNING id",
                (name,email,country,state,institution,education_level,phone,amount,(request.form.get("notes") or "").strip()[:1000],now,now))
            new_client_id=created.fetchone()[0]
            ensure_client_public_id(new_client_id)
            admin_audit("client_created","client",new_client_id,f"{name} · {email}")
            db().commit()
            flash("Client saved to the Client Database.","success")
    return redirect(url_for("admin_clients"))

@app.route("/admin/client/<int:client_id>/update", methods=["POST"])
@admin_required
def admin_update_client(client_id):
    name=(request.form.get("name") or "").strip()
    email=(request.form.get("email") or "").strip().lower()
    country=(request.form.get("country") or "").strip()
    state=(request.form.get("state") or "").strip()[:120]
    institution=(request.form.get("institution") or "").strip()[:240]
    education_level=(request.form.get("education_level") or "").strip()[:120]
    phone=(request.form.get("phone") or "").strip()
    try: amount=float(request.form.get("arrangement_amount") or 0)
    except ValueError: amount=0
    if len(name)<2 or "@" not in email or amount<0:
        flash("Enter valid client details.", "error")
    else:
        duplicate=db().execute("SELECT id FROM clients WHERE lower(email)=lower(?) AND id<>?",(email,client_id)).fetchone()
        if duplicate:
            flash("Another saved client already uses that email address.","error")
        else:
            db().execute("UPDATE clients SET name=?,email=?,country=?,state=?,institution=?,education_level=?,phone=?,arrangement_amount=?,notes=?,updated_at=? WHERE id=?",
                (name,email,country,state,institution,education_level,phone,amount,(request.form.get("notes") or "").strip()[:1000],datetime.now().isoformat(timespec="seconds"),client_id))
            db().execute("UPDATE assignments SET client_name=?,client_email=? WHERE client_id=?",(name,email,client_id))
            admin_audit("client_edited","client",client_id,"Client details updated")
            db().commit()
            flash("Client record updated.", "success")
    return redirect(url_for("admin_clients"))

@app.route("/admin/assignment/<int:assignment_id>/edit", methods=["GET","POST"])
@admin_required
def admin_edit_assignment(assignment_id):
    item=db().execute("SELECT * FROM assignments WHERE id=?",(assignment_id,)).fetchone()
    if not item: return "Assignment not found",404
    if request.method=="POST":
        title=(request.form.get("title") or "").strip()[:180]
        description=(request.form.get("description") or "").strip()
        country=(request.form.get("country") or "").strip()
        level=(request.form.get("education_level") or "").strip()
        subject=(request.form.get("subject") or "").strip()
        region=(request.form.get("region") or "").strip()[:160]
        locality=(request.form.get("locality") or "").strip()[:160]
        institution=(request.form.get("institution") or "").strip()[:200]
        client=(request.form.get("client_name") or "").strip()
        email=(request.form.get("client_email") or "").strip().lower()
        try:
            client_price=float(request.form.get("client_price") or 0)
            worker_price=float(request.form.get("worker_price") or 0)
            if not all([title,country,level,subject,client,email]) or "@" not in email or client_price<=0 or worker_price<1.30 or worker_price>4.00 or worker_price>client_price:
                raise ValueError()
            attachment_path=item["attachment_path"] or ""
            upload=request.files.get("attachment")
            if upload and upload.filename:
                filename=secure_filename(upload.filename); ext=filename.rsplit(".",1)[-1].lower() if "." in filename else ""
                if ext not in {"pdf","doc","docx","ppt","pptx","xls","xlsx","txt","zip","jpg","jpeg","png","webp"}: raise ValueError()
                attachment_path=f"assignment_{secrets.token_hex(5)}_{filename}"
                upload.save(os.path.join(UPLOAD_DIR,attachment_path))
            client_row=db().execute("SELECT id,is_active FROM clients WHERE lower(email)=lower(?)",(email,)).fetchone()
            now=datetime.now().isoformat(timespec="seconds")
            if client_row and not client_row["is_active"]:
                raise ValueError("This email belongs to an archived client. Select or reactivate the client in Client Database before editing this assignment.")
            if client_row:
                client_id=client_row["id"]
                db().execute("UPDATE clients SET name=?,country=?,arrangement_amount=?,updated_at=? WHERE id=?",(client,country,client_price,now,client_id))
            else:
                new_client=db().execute("INSERT INTO clients(name,email,country,arrangement_amount,created_at,updated_at) VALUES(?,?,?,?,?,?) RETURNING id",(client,email,country,client_price,now,now))
                client_id=new_client.fetchone()[0]
                ensure_client_public_id(client_id)
            db().execute("""UPDATE assignments SET title=?,description=?,country=?,region=?,locality=?,institution=?,education_level=?,subject=?,client_name=?,client_email=?,
                client_reference=?,client_price=?,worker_price=?,client_id=?,deadline=?,attachment_path=? WHERE id=?""",
                (title,description,country,region,locality,institution,level,subject,client,email,(request.form.get("client_reference") or "").strip(),
                 client_price,worker_price,client_id,(request.form.get("deadline") or "").strip(),attachment_path,assignment_id))
            admin_audit("assignment_edited","assignment",assignment_id,"Task details updated")
            db().commit()
            flash("Task updated. Existing worker submissions and history remain linked to this task.", "success")
            return redirect(url_for("admin_assignments"))
        except (ValueError,TypeError):
            db().rollback()
            flash("Check the assignment details and prices. Worker pay cannot exceed client billing.", "error")
    allocation_claim=db().execute("SELECT c.id,c.worker_id,c.status,u.full_name,u.worker_id AS worker_code FROM assignment_claims c JOIN users u ON u.id=c.worker_id WHERE c.assignment_id=? ORDER BY c.id DESC LIMIT 1",(assignment_id,)).fetchone()
    allocation_archive=db().execute("SELECT id FROM assignment_archives WHERE assignment_id=? LIMIT 1",(assignment_id,)).fetchone()
    allocation_workers=get_initial_allocation_workers() if not allocation_claim and not allocation_archive else []
    return render_template("admin_edit_assignment.html",assignment=item,countries=ENGLISH_SPEAKING_COUNTRIES,
        allocation_claim=allocation_claim,allocation_archive=allocation_archive,allocation_workers=allocation_workers)

@app.route("/admin/assignment/<int:assignment_id>/open", methods=["POST"])
@admin_required
def admin_open_assignment(assignment_id):
    flash("Public catalogue publishing is disabled. Allocate tasks to a specific worker through Client–Worker Actions.", "info")
    return redirect(url_for("admin_client_worker_actions"))

@app.route("/admin/whatsapp-link", methods=["POST"])
@admin_required
def admin_whatsapp_link():
    flash("Acadexa's official Telegram channel is https://t.me/AcadexaKe.", "info")
    return redirect(url_for("admin_dashboard") + "#worker-activation")

def _activation_fernet():
    """Derive an authenticated encryption key from the configured Flask secret."""
    import base64
    key = hashlib.sha256((str(app.secret_key) + "|acadexa-activation-code-storage-v1").encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _encrypt_activation_code(code):
    return _activation_fernet().encrypt(code.encode("utf-8")).decode("ascii")


def _decrypt_activation_code(token):
    if not token:
        return ""
    try:
        return _activation_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError):
        return ""


def _activation_code_email(worker, code):
    return (f"Hello {worker['full_name']},\n\nYour personal Acadexa account activation code is: {code}\n\n"
            "Enter this code on your Acadexa activation page to confirm your account and unlock access to view and handle tasks allocated to you. "
            "The code is personal to your account and expires 24 hours after it was issued.\n\n"
            "If you did not request this code, contact Acadexa support. Do not share it with anyone.\n\nAcadexa Team")


@app.route("/admin/worker/<int:worker_id>/whatsapp", methods=["POST"])
@app.route("/admin/worker/<int:worker_id>/telegram", methods=["POST"])
@admin_required
def admin_verify_whatsapp(worker_id):
    worker = db().execute("SELECT id,worker_id,phone,email,full_name,telegram_user_id,whatsapp_membership_confirmed FROM users WHERE id=? AND role='tutor'", (worker_id,)).fetchone()
    if not worker:
        flash("Worker account not found.", "error")
        return redirect(url_for("admin_dashboard") + "#worker-activation")
    action = request.form.get("action", "save_code")
    note = (request.form.get("note") or "").strip()[:300]
    activated_state=db().execute("SELECT whatsapp_verified FROM users WHERE id=?",(worker_id,)).fetchone()
    if activated_state and activated_state["whatsapp_verified"] and action in ("confirm_membership","save_code","issue_code","send_saved_code"):
        flash("This worker has already activated their account. Do not generate or send another activation code; use Member Management to approve or restore account access.","warning")
        return redirect(url_for("admin_dashboard")+"#members")
    if action == "confirm_membership":
        flash("Manual Telegram membership confirmation is disabled. The worker must join the official channel and link their Telegram account through the Acadexa bot; the bot verifies membership automatically.", "warning")
    elif action == "send_saved_code":
        saved = db().execute("SELECT admin_code_encrypted,admin_code_expires,admin_code_issued_at,used_at FROM whatsapp_activation_codes WHERE user_id=?", (worker_id,)).fetchone()
        code = _decrypt_activation_code(saved["admin_code_encrypted"] if saved else "")
        expired = False
        if saved and saved["admin_code_expires"]:
            try: expired = datetime.fromisoformat(saved["admin_code_expires"]) <= datetime.now()
            except (ValueError, TypeError): expired = True
        if not worker["telegram_user_id"] or not worker["whatsapp_membership_confirmed"] or not code or not saved or saved["used_at"] or saved["admin_code_issued_at"] or expired:
            flash("This worker has no eligible unsent code. Already-sent codes cannot be sent again; used or expired codes require administrator review.", "error")
        else:
            # Claim the unsent code before sending. A second click/request cannot
            # send the same code while the first email attempt is in progress.
            claim = db().execute("UPDATE whatsapp_activation_codes SET admin_code_issued_at='SENDING' WHERE user_id=? AND COALESCE(admin_code_issued_at,'')='' AND COALESCE(used_at,'')=''", (worker_id,))
            db().commit()
            if getattr(claim, "rowcount", 0) != 1:
                flash("This activation code has already been sent or another send is in progress. Duplicate sending was prevented.", "warning")
            else:
                ok, info = send_email(worker["email"],
                                      "Acadexa: your personal account activation code", _activation_code_email(worker, code))
                if ok:
                    sent_at=datetime.now().isoformat(timespec="minutes")
                    expires=(datetime.now()+timedelta(hours=24)).isoformat(timespec="minutes")
                    db().execute("UPDATE whatsapp_activation_codes SET admin_code_issued_at=?,admin_code_expires=? WHERE user_id=? AND admin_code_issued_at='SENDING'",(sent_at,expires,worker_id))
                    admin_audit("telegram_activation_code_emailed", "worker", worker_id, "Saved personal activation code emailed; 24-hour validity started at delivery")
                    db().commit()
                    flash("Activation code emailed successfully. The worker has moved to Send saved activation codes and cannot be sent a duplicate. " + info, "success")
                else:
                    db().execute("UPDATE whatsapp_activation_codes SET admin_code_issued_at='' WHERE user_id=? AND admin_code_issued_at='SENDING'",(worker_id,))
                    db().commit()
                    flash("Email delivery failed. The code remains in the membership table and can be retried. " + info, "error")
    elif action == "revoke":
        db().execute("UPDATE users SET whatsapp_verified=0,whatsapp_verified_at='',whatsapp_admin_note=? WHERE id=?", (note, worker_id))
        admin_audit("telegram_activation_revoked","worker",worker_id,note or "Activation revoked by administrator")
        db().execute("UPDATE whatsapp_activation_codes SET admin_code_hash='',admin_code_fingerprint='',admin_code_encrypted='',admin_code_expires='',admin_code_issued_at='',used_at='' WHERE user_id=?", (worker_id,))
        db().commit()
        flash("Telegram activation was revoked for this worker.", "success")
    elif action in ("issue_code", "save_code"):
        prior = db().execute("SELECT admin_code_issued_at FROM whatsapp_activation_codes WHERE user_id=?", (worker_id,)).fetchone()
        if prior and (prior["admin_code_issued_at"] or "").strip() not in ("", "SENDING"):
            flash("This worker's activation code has already been emailed. It cannot be replaced or resent; the worker is tracked in Send saved activation codes.", "error")
        elif not worker["telegram_user_id"] or not worker["whatsapp_membership_confirmed"]:
            flash("The Acadexa bot must link this worker's Telegram account and verify channel membership before a code can be issued.", "error")
        else:
            code = (request.form.get("activation_code") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9-]{6,12}", code):
                flash("Set a unique 6–12 character activation code for this worker.", "error")
            else:
                import hashlib, hmac
                fingerprint = hmac.new(app.secret_key.encode("utf-8"), code.upper().encode("utf-8"), hashlib.sha256).hexdigest()
                existing_codes = db().execute("SELECT admin_code_fingerprint,admin_code_hash,user_id FROM whatsapp_activation_codes").fetchall()
                duplicate_code = any((row["admin_code_fingerprint"] and row["admin_code_fingerprint"] == fingerprint) or
                                     (row["user_id"] != worker_id and row["admin_code_hash"] and check_password_hash(row["admin_code_hash"], code))
                                     for row in existing_codes)
                state = db().execute("SELECT email_verified_at FROM whatsapp_activation_codes WHERE user_id=?", (worker_id,)).fetchone()
                if duplicate_code:
                    flash("That code is already assigned to another worker. Choose a different code.", "error")
                    return redirect(url_for("admin_dashboard") + "#worker-activation")

                if not state or not state["email_verified_at"]:
                    flash("The worker must verify their email before an activation code can be issued.", "error")
                else:
                    db().execute("UPDATE whatsapp_activation_codes SET admin_code_hash=?,admin_code_fingerprint=?,admin_code_encrypted=?,admin_code_expires='',admin_code_issued_at='',used_at='',attempts=0 WHERE user_id=?",
                                 (generate_password_hash(code.upper()), fingerprint, _encrypt_activation_code(code.upper()), worker_id))
                    admin_audit("telegram_activation_code_saved","worker",worker_id,"Administrator saved a unique task activation code after bot-confirmed channel membership")
                    db().commit()
                    if action == "issue_code":
                        claim=db().execute("UPDATE whatsapp_activation_codes SET admin_code_issued_at='SENDING' WHERE user_id=? AND COALESCE(admin_code_issued_at,'')='' AND COALESCE(used_at,'')=''",(worker_id,))
                        db().commit()
                        if getattr(claim,"rowcount",0)==1:
                            ok,info=send_email(worker["email"],"Acadexa: your personal account activation code",_activation_code_email(worker,code.upper()))
                            if ok:
                                sent_at=datetime.now().isoformat(timespec="minutes")
                                expires_at=(datetime.now()+timedelta(hours=24)).isoformat(timespec="minutes")
                                db().execute("UPDATE whatsapp_activation_codes SET admin_code_issued_at=?,admin_code_expires=? WHERE user_id=? AND admin_code_issued_at='SENDING'",(sent_at,expires_at,worker_id))
                                admin_audit("telegram_activation_code_emailed","worker",worker_id,"Administrator-issued task activation code emailed after Telegram membership confirmation")
                                db().commit()
                                flash("Your administrator-issued task activation code was emailed to the confirmed member. It is valid for 24 hours.","success")
                            else:
                                db().execute("UPDATE whatsapp_activation_codes SET admin_code_issued_at='' WHERE user_id=? AND admin_code_issued_at='SENDING'",(worker_id,))
                                db().commit()
                                flash("The code was saved, but the email could not be delivered. You can retry sending the saved code. "+info,"error")
                        else:
                            flash("The code was saved, but another send is already in progress. Duplicate delivery was prevented.","warning")
                    else:
                        flash("Personal activation code saved securely. Use the send action to email it to the confirmed member.", "success")
    if action in ("issue_code", "save_code", "send_saved_code", "revoke"):
        return redirect(url_for("admin_activation_codes", worker_id=worker["worker_id"]))
    return redirect(url_for("admin_dashboard") + "#worker-activation")

@app.route("/admin/activation-codes/send-bulk", methods=["POST"])
@admin_required
def admin_send_saved_activation_codes_bulk():
    worker_ids=sorted({int(x) for x in request.form.getlist("worker_ids") if str(x).isdigit()})
    if not worker_ids:
        flash("Select workers with saved activation codes first.", "warning")
        return redirect(url_for("admin_saved_activation_codes"))
    sent=failed=skipped=0
    for worker_id in worker_ids:
        row=db().execute("SELECT u.id,u.full_name,u.email,u.telegram_user_id,u.whatsapp_membership_confirmed,u.whatsapp_verified,ac.admin_code_encrypted,ac.admin_code_expires,ac.admin_code_issued_at,ac.used_at FROM users u JOIN whatsapp_activation_codes ac ON ac.user_id=u.id WHERE u.id=? AND u.role='tutor'",(worker_id,)).fetchone()
        code=_decrypt_activation_code(row["admin_code_encrypted"] if row else "")
        expired=False
        if row and row["admin_code_expires"]:
            try: expired=datetime.fromisoformat(row["admin_code_expires"]) <= datetime.now()
            except (ValueError,TypeError): expired=True
        if not row or row["whatsapp_verified"] or not row["telegram_user_id"] or not code or not row["whatsapp_membership_confirmed"] or row["used_at"] or row["admin_code_issued_at"] or expired:
            skipped+=1; continue
        claim=db().execute("UPDATE whatsapp_activation_codes SET admin_code_issued_at='SENDING' WHERE user_id=? AND COALESCE(admin_code_issued_at,'')='' AND COALESCE(used_at,'')=''",(worker_id,))
        db().commit()
        if getattr(claim,"rowcount",0)!=1:
            skipped+=1; continue
        ok,info=send_email(row["email"],"Acadexa: your personal account activation code",_activation_code_email(row,code))
        if ok:
            sent+=1
            sent_at=datetime.now().isoformat(timespec="minutes"); expires_at=(datetime.now()+timedelta(hours=24)).isoformat(timespec="minutes")
            db().execute("UPDATE whatsapp_activation_codes SET admin_code_issued_at=?,admin_code_expires=? WHERE user_id=? AND admin_code_issued_at='SENDING'",(sent_at,expires_at,worker_id))
            admin_audit("telegram_activation_code_emailed","worker",worker_id,"Saved personal activation code sent through bulk email action; 24-hour validity started")
        else:
            failed+=1
            db().execute("UPDATE whatsapp_activation_codes SET admin_code_issued_at='' WHERE user_id=? AND admin_code_issued_at='SENDING'",(worker_id,))
            app.logger.error("Activation code email failed for worker %s: %s",worker_id,info)
    db().commit()
    flash(f"Activation code emails: {sent} sent and moved to the sent-code table, {failed} failed (remain in the membership table for retry), {skipped} skipped (already sent, used, expired or in progress). Duplicate sending is blocked.","success" if not failed else "warning")
    return redirect(url_for("admin_saved_activation_codes"))


@app.route("/admin/activation-codes/save-bulk", methods=["POST"])
@admin_required
def admin_save_activation_codes_bulk():
    worker_ids=sorted({int(x) for x in request.form.getlist("worker_ids") if str(x).isdigit()})
    if not worker_ids:
        flash("Select workers and enter their activation codes before saving.","warning")
        return redirect(url_for("admin_saved_activation_codes"))
    prepared=[]; seen=set()
    import hmac
    for worker_id in worker_ids:
        code=(request.form.get(f"activation_code_{worker_id}") or "").strip().upper()
        worker=db().execute("SELECT id,phone,telegram_user_id,whatsapp_membership_confirmed,whatsapp_verified FROM users u WHERE u.id=? AND u.role='tutor'",(worker_id,)).fetchone()
        state=db().execute("SELECT email_verified_at,admin_code_issued_at FROM whatsapp_activation_codes WHERE user_id=?",(worker_id,)).fetchone()
        if worker and worker["whatsapp_verified"]:
            flash(f"Worker ID {worker_id} has already activated. Do not generate another code; use Member Management to restore access if needed.","error")
            return redirect(url_for("admin_dashboard") + "#members")
        if state and (state["admin_code_issued_at"] or "").strip() not in ("", "SENDING"):
            flash(f"Worker ID {worker_id} has already been emailed an activation code and cannot receive a duplicate. Nothing was changed.","error")
            return redirect(url_for("admin_dashboard") + "#worker-activation")
        if worker and (not worker["telegram_user_id"] or not worker["whatsapp_membership_confirmed"]):
            flash(f"Worker ID {worker_id} must be linked and membership-verified by the Acadexa Telegram bot. Nothing was saved.","error")
            return redirect(url_for("admin_saved_activation_codes"))
        if not worker or not worker["telegram_user_id"] or not state or not state["email_verified_at"] or not re.fullmatch(r"[A-Z0-9-]{6,12}",code):
            flash(f"Worker ID {worker_id} is missing a verified email/linked Telegram account or has an invalid code. Nothing was saved.","error")
            return redirect(url_for("admin_saved_activation_codes"))
        fp=hmac.new(app.secret_key.encode("utf-8"),code.encode("utf-8"),hashlib.sha256).hexdigest()
        if fp in seen:
            flash("Each worker must have a unique activation code. Nothing was saved.","error")
            return redirect(url_for("admin_saved_activation_codes"))
        seen.add(fp)
        prepared.append((worker_id,code,fp))
    existing=db().execute("SELECT admin_code_fingerprint,admin_code_hash,user_id FROM whatsapp_activation_codes").fetchall()
    duplicate=False
    for wid,code,fp in prepared:
        for old in existing:
            if old["user_id"] != wid and ((old["admin_code_fingerprint"] and old["admin_code_fingerprint"]==fp) or (old["admin_code_hash"] and check_password_hash(old["admin_code_hash"],code))):
                duplicate=True; break
        if duplicate: break
    if duplicate:
        flash("One of the activation codes is already assigned to another worker. Nothing was saved.","error")
        return redirect(url_for("admin_saved_activation_codes"))
    now=datetime.now().isoformat(timespec="minutes")
    try:
        for wid,code,fp in prepared:
            db().execute("UPDATE whatsapp_activation_codes SET admin_code_hash=?,admin_code_fingerprint=?,admin_code_encrypted=?,admin_code_expires=?,admin_code_issued_at=?,used_at='',attempts=0 WHERE user_id=?",
                (generate_password_hash(code),fp,_encrypt_activation_code(code),"",now,wid))
            admin_audit("telegram_activation_code_saved","worker",wid,"Personal activation code saved in bulk for later email delivery")
        db().commit()
    except Exception:
        db().rollback(); app.logger.exception("Bulk activation-code save failed")
        flash("Bulk save failed. No activation codes were saved.","error")
        return redirect(url_for("admin_saved_activation_codes"))
    flash(f"Saved {len(prepared)} activation code(s). Select them in the saved-code email section to send individually or in bulk.","success")
    return redirect(url_for("admin_saved_activation_codes"))


@app.route("/admin/submission/<int:claim_id>/bill", methods=["POST"])
@admin_required
def admin_bill_submission(claim_id):
    row=db().execute("SELECT status FROM assignment_claims WHERE id=?",(claim_id,)).fetchone()
    if not row or row["status"]!="completed":
        flash("Review the submission and mark it Completed before billing. Submitted work is not automatically completed.","warning")
        return redirect(url_for("admin_assignments"))
    # The same idempotent billing pipeline handles both one-item and multi-item batches.
    request.environ["acadexa_single_claim_id"]=str(claim_id)
    return redirect(url_for("admin_completed_assignments"))

@app.route("/admin/assignment-earning/<int:earning_id>/approve", methods=["POST"])
@admin_required
def admin_approve_assignment_earning(earning_id):
    row=db().execute("""SELECT e.*,a.title,u.id AS worker_id,u.email,u.full_name FROM assignment_earnings e
        JOIN assignments a ON a.id=e.assignment_id JOIN users u ON u.id=e.worker_id WHERE e.id=? AND e.status='pending'""",(earning_id,)).fetchone()
    if not row:
        flash("Pending earning not found or already approved.","error")
        return redirect(url_for("admin_dashboard")+"#admin-submissions")
    now=datetime.now().isoformat(timespec="minutes")
    remaining_amount=max(0.0,float(row["amount"])-float(row["approved_amount"] or 0))
    cur=db().execute("UPDATE assignment_earnings SET approved_amount=amount,status='available',available_at=? WHERE id=? AND status='pending'",(now,earning_id))
    if cur.rowcount: admin_audit("worker_payment_approved","assignment_earning",earning_id,f"Amount {remaining_amount:.2f}")
    db().commit()
    if cur.rowcount:
        create_worker_notification(row["worker_id"],f"earning-available-{earning_id}","Assignment earnings available",
            f"${remaining_amount:.2f} USD from '{row['title']}' is now available for withdrawal.",url_for("withdrawals"))
        send_email_once(f"earning-available-{earning_id}",row["email"],
            "Acadexa: your assignment earnings are available",
            f"Hello {row['full_name']},\n\nYour earnings of ${remaining_amount:.2f} USD for '{row['title']}' have been cleared and are now available for withdrawal according to the published schedule.\n\nOpen My Earnings: {request.host_url.rstrip('/')}{url_for('withdrawals')}\n\nThank you for your work.\nAcadexa")
    flash("Worker earnings are now available for withdrawal." if cur.rowcount else "Pending earning not found.","success" if cur.rowcount else "error")
    return redirect(url_for("admin_dashboard")+"#admin-earnings")

@app.route("/admin/new-members")
@admin_required
def admin_new_members():
    """List only tutors still inside the first-ten-days withdrawal waiting period."""
    workers = db().execute("SELECT id,full_name,username,email,phone,country,created_at FROM users WHERE role='tutor' ORDER BY created_at DESC").fetchall()
    pending = []
    for worker in workers:
        state = worker_first_withdrawal_state(worker)
        if not state["eligible"] and not state.get("waived"):
            pending.append({**dict(worker), **state})
    return render_template("admin_new_members.html", workers=pending)

@app.route("/admin/new-members/<int:worker_id>/waive", methods=["POST"])
@admin_required
def admin_waive_first_withdrawal(worker_id):
    worker = db().execute("SELECT id,full_name,created_at FROM users WHERE id=? AND role='tutor'", (worker_id,)).fetchone()
    if not worker:
        flash("Worker account not found.", "error")
        return redirect(url_for("admin_new_members"))
    state = worker_first_withdrawal_state(worker)
    if state["eligible"]:
        flash("This worker is already eligible for the first withdrawal; no override was needed.", "info")
        return redirect(url_for("admin_new_members"))
    reason = (request.form.get("reason") or "").strip()[:500]
    if len(reason) < 4:
        flash("Enter a reason (at least 4 characters) for removing this worker's first-withdrawal waiting restriction.", "error")
        return redirect(url_for("admin_new_members"))
    admin = current_admin()
    now = datetime.now().isoformat(timespec="seconds")
    existing_waiver = db().execute("SELECT id FROM first_withdrawal_waivers WHERE worker_id=?", (worker_id,)).fetchone()
    if not existing_waiver:
        db().execute("INSERT INTO first_withdrawal_waivers(worker_id,admin_id,admin_username,reason,created_at) VALUES(?,?,?,?,?)",
            (worker_id,admin["id"],admin["username"],reason,now))
    admin_audit("first_withdrawal_wait_waived","worker",worker_id,f"First-withdrawal 10-day restriction removed by admin. Reason: {reason}")
    db().commit()
    flash(f"The first-withdrawal waiting restriction was removed for {worker['full_name']}. Normal balance, verification and withdrawal-window rules still apply.", "success")
    return redirect(url_for("admin_new_members"))

@app.route("/admin/assignment-capacity")
@admin_required
def admin_assignment_capacity():
    # Legacy URL retained for bookmarked links; task capacity is unlimited.
    flash("Workers can now receive unlimited assignments. Add tasks from a worker's management page or Client–Worker Actions.", "info")
    return redirect(url_for("admin_client_worker_actions"))

@app.route("/admin/assignment-capacity/<int:worker_id>/add", methods=["POST"])
@admin_required
def admin_add_assignment_slots(worker_id):
    flash("Active-assignment slot limits have been retired. Use Add Assignment in the worker's management area.", "info")
    return redirect(url_for("admin_worker_history", worker_id=worker_id))

@app.route("/admin")
@admin_required
def admin_dashboard():
    users = db().execute("""SELECT u.*,
      (SELECT COUNT(*) FROM applications a WHERE a.client_id=u.id) AS applications_received
      FROM users u WHERE u.role!='admin' ORDER BY u.created_at DESC""").fetchall()
    applications = db().execute("""SELECT a.*,t.full_name AS tutor_name,t.username AS tutor_username,
      c.full_name AS client_name,c.username AS client_username FROM applications a
      JOIN users t ON t.id=a.tutor_id JOIN users c ON c.id=a.client_id ORDER BY a.id DESC""").fetchall()
    payments = db().execute("""SELECT p.*,u.username,u.full_name FROM payments p JOIN users u ON u.id=p.user_id ORDER BY p.id DESC""").fetchall()
    sessions = db().execute("""SELECT s.*,t.full_name AS tutor_name,c.full_name AS client_name FROM sessions s
      JOIN users t ON t.id=s.tutor_id JOIN users c ON c.id=s.client_id ORDER BY s.id DESC""").fetchall()
    tutors = db().execute("SELECT id,full_name,username FROM users WHERE role='tutor' ORDER BY full_name").fetchall()
    client_count = db().execute("SELECT COUNT(*) FROM users WHERE role='tutor'").fetchone()[0]
    tutor_count = db().execute("SELECT COUNT(*) FROM users WHERE role='tutor' AND whatsapp_verified=1").fetchone()[0]
    active_client_count = db().execute("""SELECT COUNT(*) FROM assignments a WHERE NOT EXISTS
        (SELECT 1 FROM assignment_claims c WHERE c.assignment_id=a.id)""").fetchone()[0]
    # Surface the latest task-preparation batches directly on the dashboard
    # so administrators do not need to open Prepare Tasks to find them.
    recent_preparation_batches = db().execute(
        "SELECT batch_ref,client_id,status,created_at FROM prepared_assignment_batches ORDER BY id DESC LIMIT 30"
    ).fetchall()
    now_text=datetime.now().isoformat(timespec="seconds")
    assignment_counts={
        "open": int(db().execute("""SELECT COUNT(*) FROM assignments a WHERE NOT EXISTS
            (SELECT 1 FROM assignment_claims c WHERE c.assignment_id=a.id)""").fetchone()[0] or 0),
        "remaining": int(db().execute("""SELECT COUNT(*) FROM assignments a WHERE NOT EXISTS
            (SELECT 1 FROM assignment_claims c WHERE c.assignment_id=a.id)""").fetchone()[0] or 0),
        "claimed": int(db().execute("SELECT COUNT(*) FROM assignment_claims WHERE status='claimed'").fetchone()[0] or 0),
        "overdue": int(db().execute("""SELECT COUNT(*) FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id
            WHERE c.status='claimed' AND COALESCE(a.deadline,'')<>'' AND a.deadline<?""",(now_text,)).fetchone()[0] or 0),
        "submitted": int(db().execute("SELECT COUNT(*) FROM assignment_claims WHERE status='submitted'").fetchone()[0] or 0),
        "completed": int(db().execute("SELECT COUNT(*) FROM assignment_claims WHERE status IN ('completed','billed')").fetchone()[0] or 0),
        "billing_pending": int(db().execute("SELECT COUNT(*) FROM assignment_claims c WHERE c.status='completed' AND NOT EXISTS (SELECT 1 FROM assignment_earnings e WHERE e.assignment_id=c.assignment_id AND e.worker_id=c.worker_id)").fetchone()[0] or 0),
        "worker_pending": int(db().execute("SELECT COUNT(*) FROM assignment_earnings WHERE status='pending' AND amount>approved_amount").fetchone()[0] or 0),
        "billed": int(db().execute("SELECT COUNT(*) FROM assignment_earnings").fetchone()[0] or 0),
        "available": int(db().execute("SELECT COUNT(*) FROM assignment_earnings WHERE status='available' AND approved_amount>0").fetchone()[0] or 0),
        "approved": int(db().execute("SELECT COUNT(*) FROM assignment_earnings WHERE approved_amount>0").fetchone()[0] or 0),
        "paid": int(db().execute("""SELECT COUNT(*) FROM assignment_earnings e WHERE e.approved_amount>0 AND
            (SELECT COALESCE(SUM(wa.amount),0) FROM withdrawal_earning_allocations wa WHERE wa.earning_id=e.id)>=e.amount""").fetchone()[0] or 0),
        "billing_rejected": int(db().execute("SELECT COUNT(*) FROM billing_batch_items WHERE status='rejected'").fetchone()[0] or 0),
    }
    activation_workers = db().execute("""SELECT u.id,u.worker_id,u.full_name,u.username,u.email,u.phone,u.telegram_user_id,u.telegram_username,u.whatsapp_verified,u.whatsapp_verified_at,u.whatsapp_membership_confirmed,u.whatsapp_admin_note,ac.email_verified_at,ac.admin_code_issued_at,ac.admin_code_expires,ac.admin_code_encrypted,ac.used_at FROM users u LEFT JOIN whatsapp_activation_codes ac ON ac.user_id=u.id WHERE u.role='tutor' ORDER BY u.full_name""").fetchall()
    # First table is the pre-delivery queue. Successfully emailed, unused codes
    # move to the second table and cannot be sent or generated again.
    activation_pending_workers = [w for w in activation_workers
        if not (w["admin_code_issued_at"] or "").strip() and not (w["used_at"] or "").strip()]
    activation_sending_workers = [w for w in activation_workers
        if (w["admin_code_issued_at"] or "").strip() == "SENDING"]
    activation_sent_workers = [w for w in activation_workers
        if (w["admin_code_issued_at"] or "").strip() not in ("", "SENDING")
        and not (w["used_at"] or "").strip()]
    # Normalize status matching and make verified pending requests a first-class admin queue.
    withdrawals=db().execute("""SELECT w.*,u.full_name AS tutor_name,u.username AS tutor_username
        FROM withdrawals w JOIN users u ON u.id=w.tutor_id
        WHERE COALESCE(w.verified_at,'')!=''
        ORDER BY CASE WHEN LOWER(TRIM(COALESCE(w.status,'')))='pending' THEN 0 ELSE 1 END, w.id DESC""").fetchall()
    pending_withdrawals=db().execute("""SELECT w.*,LOWER(TRIM(COALESCE(w.status,''))) AS status_lower,
        u.full_name AS tutor_name,u.username AS tutor_username
        FROM withdrawals w JOIN users u ON u.id=w.tutor_id
        WHERE LOWER(TRIM(COALESCE(w.status,'')))='pending'
        ORDER BY CASE WHEN COALESCE(w.verified_at,'')!='' THEN 0 ELSE 1 END,w.id ASC""").fetchall()
    withdrawal_summary=db().execute("SELECT COUNT(*) AS requests,COUNT(DISTINCT tutor_id) AS workers,COALESCE(SUM(amount),0) AS amount FROM withdrawals WHERE LOWER(TRIM(COALESCE(status,'')))='pending' AND COALESCE(verified_at,'')!=''").fetchone()
    return render_template("admin_dashboard.html", users=users, applications=applications, payments=payments, sessions=sessions, tutors=tutors, withdrawals=withdrawals, pending_withdrawals=pending_withdrawals, withdrawal_summary=withdrawal_summary, withdrawal_window_settings=get_withdrawal_window_settings(), activation_fee_kes=get_activation_fee_kes(), usd_kes_rate=get_usd_kes_rate(), english_speaking_countries=ENGLISH_SPEAKING_COUNTRIES, client_count=client_count, tutor_count=tutor_count, active_client_count=active_client_count, activation_workers=activation_workers, activation_pending_workers=activation_pending_workers, activation_sending_workers=activation_sending_workers, activation_sent_workers=activation_sent_workers, assignment_counts=assignment_counts, recent_preparation_batches=recent_preparation_batches)

@app.route("/admin/clients")
@admin_required
def admin_clients():
    q=(request.args.get("q") or "").strip()[:120]
    page=max(1,request.args.get("page",1,type=int))
    sort=(request.args.get("sort") or "name").strip().lower()
    sort_sql={"recent":"created_at DESC","country":"country ASC","name":"name ASC"}.get(sort,"name ASC")
    where=" WHERE is_active=1 AND (public_id LIKE ? OR name LIKE ? OR email LIKE ? OR country LIKE ?)" if q else " WHERE is_active=1"
    params=[f"%{q}%"]*4 if q else []
    total=int(db().execute("SELECT COUNT(*) FROM clients"+where,tuple(params)).fetchone()[0] or 0)
    clients=db().execute("SELECT c.*, (SELECT COUNT(*) FROM assignments a WHERE lower(a.client_email)=lower(c.email)) AS assignment_count FROM clients c"+where+f" ORDER BY {sort_sql} LIMIT 25 OFFSET ?",tuple(params+[(page-1)*25])).fetchall()
    client_records=[]
    for client in clients:
        history=db().execute("SELECT id,title,country,education_level,subject,client_price,worker_price,is_open,created_at FROM assignments WHERE lower(client_email)=lower(?) ORDER BY id DESC LIMIT 20",(client["email"],)).fetchall()
        archived_count=int(db().execute("SELECT COUNT(*) FROM assignment_archives WHERE snapshot_json LIKE ? OR snapshot_json LIKE ?",(f"%{client['email']}%",f"%\"client_id\": {client['id']}%")).fetchone()[0] or 0)
        client_records.append({"client":client,"history":history,"archived_count":archived_count})
    return render_template("admin_clients.html",clients=client_records,q=q,sort=sort,page=page,total_pages=max(1,(total+24)//25),total=total)

@app.route("/admin/completed-assignments")
@admin_required
def admin_completed_assignments():
    q=(request.args.get("q") or "").strip()[:120]
    status=(request.args.get("status") or "all").strip().lower()
    country=(request.args.get("country") or "").strip()[:100]
    level=(request.args.get("level") or "").strip()[:100]
    premium_level=request.args.get("premium_level",type=int)
    date_from=(request.args.get("date_from") or "").strip()[:10]
    date_to=(request.args.get("date_to") or "").strip()[:10]
    sort=(request.args.get("sort") or "newest").strip().lower()
    sort_sql={"oldest":"ar.archived_at ASC","reference":"ar.assignment_reference ASC"}.get(sort,"ar.archived_at DESC")
    page=max(1,request.args.get("page",1,type=int))
    where=[]; params=[]
    if q:
        where.append("(ar.assignment_reference LIKE ? OR ar.snapshot_json LIKE ?)")
        params.extend([f"%{q}%",f"%{q}%"])
    if country: where.append("ar.snapshot_json LIKE ?"); params.append(f"%\"country\": \"{country}\"%")
    if level: where.append("ar.snapshot_json LIKE ?"); params.append(f"%\"education_level\": \"{level}\"%")
    if premium_level is not None and premium_level in range(0,6): where.append("ar.snapshot_json LIKE ?"); params.append(f"%\"assigned_level\": {premium_level}%")
    if date_from: where.append("ar.archived_at>=?"); params.append(date_from)
    if date_to: where.append("ar.archived_at<=?"); params.append(date_to+"T23:59:59")
    if status == "pending": where.append("NOT EXISTS (SELECT 1 FROM billing_batch_items bi WHERE bi.claim_id=ar.claim_id AND bi.status IN ('billed','rejected'))")
    elif status == "billed": where.append("EXISTS (SELECT 1 FROM billing_batch_items bi WHERE bi.claim_id=ar.claim_id AND bi.status='billed')")
    elif status == "rejected": where.append("EXISTS (SELECT 1 FROM billing_batch_items bi WHERE bi.claim_id=ar.claim_id AND bi.status='rejected')")
    elif status == "worker_pending":
        where.append("EXISTS (SELECT 1 FROM assignment_earnings e WHERE e.assignment_id=ar.assignment_id AND e.worker_id=ar.worker_id AND e.status='pending' AND e.amount>e.approved_amount)")
    elif status == "available":
        where.append("EXISTS (SELECT 1 FROM assignment_earnings e WHERE e.assignment_id=ar.assignment_id AND e.worker_id=ar.worker_id AND e.approved_amount>0 AND (SELECT COALESCE(SUM(wa.amount),0) FROM withdrawal_earning_allocations wa WHERE wa.earning_id=e.id)<e.amount)")
    elif status == "paid":
        where.append("EXISTS (SELECT 1 FROM assignment_earnings e WHERE e.assignment_id=ar.assignment_id AND e.worker_id=ar.worker_id AND (SELECT COALESCE(SUM(wa.amount),0) FROM withdrawal_earning_allocations wa WHERE wa.earning_id=e.id)>=e.amount AND e.approved_amount>0)")
    where_sql=(" WHERE "+" AND ".join(where)) if where else ""
    total=int(db().execute("SELECT COUNT(*) FROM assignment_archives ar"+where_sql,tuple(params)).fetchone()[0] or 0)
    rows=db().execute("SELECT ar.* FROM assignment_archives ar"+where_sql+f" ORDER BY {sort_sql} LIMIT 25 OFFSET ?",tuple(params+[(page-1)*25])).fetchall()
    records=[]
    for row in rows:
        try: snap=json.loads(row["snapshot_json"] or "{}")
        except Exception: snap={}
        earnings=db().execute("SELECT id,status,amount,approved_amount,billed_at,available_at FROM assignment_earnings WHERE assignment_id=? AND worker_id=?",(row["assignment_id"],row["worker_id"])).fetchone()
        paid_allocation=0.0
        if earnings:
            paid_allocation=float(db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawal_earning_allocations WHERE earning_id=?",(earnings["id"],)).fetchone()[0] or 0)
        versions=db().execute("SELECT id,version_no,pdf_path,docx_path,uploaded_path,created_at FROM assignment_submission_versions WHERE claim_id=? ORDER BY version_no DESC",(row["claim_id"],)).fetchall()
        rejected=db().execute("SELECT rejection_reason,created_at,batch_ref FROM billing_batch_items WHERE claim_id=? AND status='rejected' ORDER BY id DESC LIMIT 1",(row["claim_id"],)).fetchone()
        billing_item=db().execute("SELECT batch_ref,billing_reference,client_amount,worker_amount,status,created_at,rejection_reason FROM billing_batch_items WHERE claim_id=? ORDER BY id DESC LIMIT 1",(row["claim_id"],)).fetchone()
        records.append({"archive":row,"snapshot":snap,"earning":earnings,"paid_allocation":paid_allocation,"versions":versions,"billing_rejected":rejected,"billing_item":billing_item})
    worker_payment_summary=db().execute("""SELECT COUNT(DISTINCT e.id) AS records,COUNT(DISTINCT e.worker_id) AS workers,
        COALESCE(SUM(e.amount-e.approved_amount),0) AS amount
        FROM assignment_earnings e JOIN assignment_archives ar ON ar.assignment_id=e.assignment_id AND ar.worker_id=e.worker_id
        WHERE e.status='pending' AND e.amount>e.approved_amount""").fetchone()
    all_summary=db().execute("""SELECT COUNT(*) AS assignment_count,COUNT(DISTINCT lower(a.client_email)) AS client_count,COALESCE(SUM(a.client_price),0) AS total_amount
        FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id
        WHERE c.status='completed' AND NOT EXISTS (SELECT 1 FROM assignment_earnings e WHERE e.assignment_id=c.assignment_id AND e.worker_id=c.worker_id)
        AND NOT EXISTS (SELECT 1 FROM billing_batch_items bi WHERE bi.claim_id=c.id AND bi.status='rejected')""").fetchone()
    return render_template("admin_completed_assignments.html",records=records,q=q,status=status,country=country,level=level,premium_level=premium_level,date_from=date_from,date_to=date_to,sort=sort,page=page,total_pages=max(1,(total+24)//25),total=total,all_summary=all_summary,worker_payment_summary=worker_payment_summary)

@app.route("/admin/submission/<int:claim_id>/request-revision",methods=["POST"])
@admin_required
def admin_request_submission_revision(claim_id):
    reason=(request.form.get("reason") or "").strip()[:2000]
    if not reason: flash("Provide instructions for the required revision.","error"); return redirect(url_for("admin_assignments"))
    row=db().execute("SELECT c.worker_id,c.assignment_id,a.title,u.full_name FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id JOIN users u ON u.id=c.worker_id WHERE c.id=? AND c.status='submitted'",(claim_id,)).fetchone()
    if not row: flash("Only a submission awaiting review can be returned for revision.","error"); return redirect(url_for("admin_assignments"))
    db().execute("UPDATE assignment_claims SET status='claimed' WHERE id=? AND status='submitted'",(claim_id,))
    admin_audit("submission_revision_requested","assignment_claim",claim_id,reason)
    db().commit()
    create_worker_notification(row["worker_id"],f"revision-requested-{claim_id}-{datetime.now().strftime('%Y%m%d%H%M%S')}","Task revision requested",f"Acadexa requested changes to '{row['title']}': {reason}",url_for("my_assignments"))
    flash("Revision requested. The worker can reopen the assignment and submit a new version; previous generated versions remain stored.","success")
    return redirect(url_for("admin_assignments"))

@app.route("/admin/submissions/mark-well-done-bulk", methods=["POST"])
@admin_required
def admin_bulk_mark_well_done():
    claim_ids=sorted({int(x) for x in request.form.getlist("claim_ids") if str(x).isdigit()})
    if not claim_ids:
        flash("Select at least one submitted task.", "warning")
        return redirect(url_for("admin_client_worker_actions"))
    now=datetime.now().isoformat(timespec="seconds")
    batch_ref="ACX-WD-BULK-"+datetime.now().strftime("%Y%m%d%H%M%S")+"-"+secrets.token_hex(3).upper()
    processed=[]; skipped=[]; worker_notices=[]; client_notices=[]
    try:
        for cid in claim_ids:
            row=db().execute("""SELECT c.id,c.assignment_id,c.worker_id,a.title,a.client_name,a.client_email,a.client_price,a.worker_price,u.full_name AS worker_name
                FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id JOIN users u ON u.id=c.worker_id
                WHERE c.id=? AND c.status='submitted' FOR UPDATE""",(cid,)).fetchone()
            if not row:
                skipped.append(cid); continue
            exists=db().execute("SELECT id FROM assignment_earnings WHERE assignment_id=? AND worker_id=?",(row["assignment_id"],row["worker_id"])).fetchone()
            db().execute("UPDATE assignment_claims SET status='completed',completed_at=? WHERE id=? AND status='submitted'",(now,cid))
            db().execute("UPDATE assignments SET is_open=0 WHERE id=?",(row["assignment_id"],))
            archive_completed_claim(cid)
            db().execute("""INSERT INTO client_worker_action_log(client_id,worker_id,assignment_id,admin_id,action,details,created_at)
                VALUES((SELECT client_id FROM assignments WHERE id=?),?,?,?,'task_marked_well_done',?,?)""",
                (row["assignment_id"],row["worker_id"],row["assignment_id"],current_admin()["id"],"Client satisfaction confirmed; automatic billing initiated",now))
            if not exists:
                db().execute("INSERT INTO assignment_earnings(assignment_id,worker_id,amount,status,billed_at) VALUES(?,?,?,'pending',?)",
                    (row["assignment_id"],row["worker_id"],row["worker_price"],now))
                billing_ref=make_billing_reference(row["assignment_id"],cid)
                db().execute("""INSERT INTO billing_batch_items(batch_ref,billing_reference,claim_id,assignment_id,worker_id,client_email,client_amount,worker_amount,status,created_at)
                    VALUES(?,?,?,?,?,?,?,?,'billed',?)""",(batch_ref,billing_ref,cid,row["assignment_id"],row["worker_id"],row["client_email"],row["client_price"],row["worker_price"],now))
                worker_notices.append((row["worker_id"],cid,row["client_name"],row["worker_price"]))
            client_notices.append((row["client_email"],cid,row["title"]))
            processed.append(row)
        if processed:
            client_emails={str(r["client_email"] or "").lower() for r in processed}
            total=sum(float(r["client_price"] or 0) for r in processed)
            db().execute("""INSERT INTO billing_batches(batch_ref,admin_id,created_at,status,assignment_count,client_count,total_client_amount,notes)
                VALUES(?,?,?,'processed',?,?,?,?)""",(batch_ref,current_admin()["id"],now,len(processed),len(client_emails),total,"Bulk Mark Well Done; automatic billing"))
        admin_audit("bulk_mark_well_done","assignment_claim",batch_ref,json.dumps({"processed":[r["id"] for r in processed],"skipped":skipped}))
        db().commit()
    except Exception:
        db().rollback()
        app.logger.exception("Bulk Mark Well Done failed")
        flash("Bulk review and billing failed and was rolled back.", "error")
        return redirect(url_for("admin_client_worker_actions"))
    for worker_id,cid,client_name,worker_amount in worker_notices:
        create_worker_notification(worker_id,f"task-well-done-{cid}","Client is satisfied — task approved",
            f"{client_name} is satisfied with your work! Your submitted task has been reviewed and approved. Your payment will be processed through Acadexa. Thank you for your hard work! Worker pay of ${float(worker_amount):.2f} is pending Acadexa payment approval.",
            url_for("worker_task_history"))
    for client_email,cid,title in client_notices:
        create_client_notification_for_email(client_email,f"client-task-well-done-{cid}","Your task has been approved",
            f"Acadexa has reviewed and approved '{title}'. Your billing record has been created.")
    admin_email=os.environ.get("ADMIN_NOTIFICATION_EMAIL","").strip()
    if admin_email and processed:
        report=[f"Bulk Well Done batch: {batch_ref}",f"Tasks approved and billed: {len(processed)}",f"Skipped: {len(skipped)}"]
        report += [f"{r['title']} | {r['client_name']} | Worker {r['worker_name']} | Client ${float(r['client_price']):.2f} | Worker ${float(r['worker_price']):.2f}" for r in processed]
        send_email(admin_email,"Acadexa administrator – bulk billing reconciliation","\n".join(report))
    flash(f"Bulk review complete: {len(processed)} tasks marked Well Done and automatically billed; {len(skipped)} skipped.", "success" if not skipped else "warning")
    return redirect(url_for("admin_client_worker_actions"))

@app.route("/admin/submission/<int:claim_id>/complete",methods=["POST"])
@admin_required
def admin_complete_submission(claim_id):
    row=db().execute("""SELECT c.*,a.title,a.client_name,a.client_email,a.client_price,a.worker_price,a.client_id,
        u.email AS worker_email,u.full_name AS worker_name FROM assignment_claims c
        JOIN assignments a ON a.id=c.assignment_id JOIN users u ON u.id=c.worker_id
        WHERE c.id=? AND c.status='submitted' FOR UPDATE""",(claim_id,)).fetchone()
    if not row:
        flash("Only submitted tasks awaiting review can be marked Well Done.","error")
        return redirect(url_for("admin_client_worker_actions"))
    now=datetime.now().isoformat(timespec="seconds")
    db().execute("UPDATE assignment_claims SET status='completed',completed_at=? WHERE id=? AND status='submitted'",(now,claim_id))
    db().execute("UPDATE assignments SET is_open=0 WHERE id=?",(row["assignment_id"],))
    archive_completed_claim(claim_id)
    db().execute("""INSERT INTO client_worker_action_log(client_id,worker_id,assignment_id,admin_id,action,details,created_at)
        VALUES(?,?,?,?,?,?,?)""",(row["client_id"],row["worker_id"],row["assignment_id"],current_admin()["id"],
        "task_marked_well_done","Client satisfaction confirmed; automatic billing initiated",now))
    already=db().execute("SELECT id FROM assignment_earnings WHERE assignment_id=? AND worker_id=?",(row["assignment_id"],row["worker_id"])).fetchone()
    if not already:
        batch_ref="ACX-WD-"+datetime.now().strftime("%Y%m%d%H%M%S")+"-"+secrets.token_hex(3).upper()
        db().execute("""INSERT INTO assignment_earnings(assignment_id,worker_id,amount,status,billed_at)
            VALUES(?,?,?,'pending',?)""",(row["assignment_id"],row["worker_id"],row["worker_price"],now))
        db().execute("""INSERT INTO billing_batches(batch_ref,admin_id,created_at,status,assignment_count,client_count,total_client_amount,notes)
            VALUES(?,?,?,'processed',1,1,?,?)""",(batch_ref,current_admin()["id"],now,row["client_price"],"Automatic client billing triggered by Mark Well Done"))
        billing_ref=make_billing_reference(row["assignment_id"],claim_id)
        db().execute("""INSERT INTO billing_batch_items(batch_ref,billing_reference,claim_id,assignment_id,worker_id,client_email,client_amount,worker_amount,status,created_at)
            VALUES(?,?,?,?,?,?,?,?,'billed',?)""",(batch_ref,billing_ref,claim_id,row["assignment_id"],row["worker_id"],row["client_email"],row["client_price"],row["worker_price"],now))
        create_worker_notification(row["worker_id"],f"task-well-done-{claim_id}","Client is satisfied — task approved",
            f"{row['client_name']} is satisfied with your work! Your submitted task has been reviewed and approved. Your payment will be processed through Acadexa. Thank you for your hard work! Worker pay of ${float(row['worker_price']):.2f} is now pending Acadexa payment approval.",
            url_for("worker_task_history"))
    create_client_notification_for_email(row["client_email"],f"client-task-well-done-{claim_id}","Your task has been approved",
        f"Acadexa has reviewed and approved '{row['title']}'. Your billing record has been created.")
    admin_audit("task_marked_well_done_and_billed","assignment_claim",claim_id,"Client satisfaction confirmed; automatic billing created")
    db().commit()
    admin_email=os.environ.get("ADMIN_NOTIFICATION_EMAIL","").strip()
    if admin_email:
        send_email(admin_email,"Acadexa administrator – task billing reconciliation",
            f"Task automatically billed after Mark Well Done.\nBatch: {batch_ref if not already else 'Existing billing'}\nTask: {row['title']}\nClient: {row['client_name']}\nClient amount: ${float(row['client_price']):.2f}\nWorker payable: ${float(row['worker_price']):.2f}\nWorker payment remains pending approval.")
    flash("Marked Well Done. The task was archived and client billing was automatically recorded; worker pay is pending Acadexa payment approval.","success")
    return redirect(url_for("admin_client_worker_actions"))

@app.route("/files/answer-version/<int:version_id>/preview")
@admin_required
def admin_answer_version_preview(version_id):
    row=db().execute("SELECT pdf_path,docx_path FROM assignment_submission_versions WHERE id=?",(version_id,)).fetchone()
    if not row: return "File not found",404
    filename=row["pdf_path"] or row["docx_path"]
    if not filename or not os.path.isfile(os.path.join(UPLOAD_DIR,filename)): return "File not found",404
    return send_from_directory(UPLOAD_DIR,filename,as_attachment=False)

@app.route("/files/answer-version/<int:version_id>/<kind>")
@admin_required
def admin_answer_version_download(version_id,kind):
    if kind not in ("pdf","docx","uploaded"): return "Not found",404
    row=db().execute("SELECT * FROM assignment_submission_versions WHERE id=?",(version_id,)).fetchone()
    if not row: return "File not found",404
    key={"pdf":"pdf_path","docx":"docx_path","uploaded":"uploaded_path"}[kind]
    filename=row[key]
    if not filename or not os.path.isfile(os.path.join(UPLOAD_DIR,filename)): return "File not found",404
    return send_from_directory(UPLOAD_DIR,filename,as_attachment=(kind!="uploaded"))

@app.route("/admin/billing/bulk",methods=["POST"])
@admin_required
def admin_bulk_billing():
    if request.form.get("bill_all")=="1":
        all_rows=db().execute("""SELECT c.id FROM assignment_claims c WHERE c.status='completed'
            AND NOT EXISTS (SELECT 1 FROM assignment_earnings e WHERE e.assignment_id=c.assignment_id AND e.worker_id=c.worker_id)
            AND NOT EXISTS (SELECT 1 FROM billing_batch_items bi WHERE bi.claim_id=c.id AND bi.status='rejected') ORDER BY c.id""").fetchall()
        claim_ids=sorted({int(r["id"]) for r in all_rows})
    else:
        claim_ids=sorted({int(x) for x in request.form.getlist("claim_ids") if str(x).isdigit()})
    if not claim_ids:
        one=request.form.get("claim_id",type=int)
        if one: claim_ids=[one]
    if not claim_ids:
        flash("Select at least one completed assignment to bill.","warning"); return redirect(url_for("admin_completed_assignments"))
    batch_ref="ACX-BATCH-"+datetime.now().strftime("%Y%m%d%H%M%S")+"-"+secrets.token_hex(3).upper()
    now=datetime.now().isoformat(timespec="seconds")
    admin=current_admin(); eligible=[]; skipped_reasons={}
    try:
        for cid in claim_ids:
            row=db().execute("""SELECT c.id AS claim_id,c.assignment_id,c.worker_id,c.submitted_at,c.completed_at,a.title,a.client_name,a.client_email,a.client_price,a.worker_price,a.country,a.region,a.institution,a.education_level,a.subject,u.full_name AS worker_name,u.username AS worker_username,u.email AS worker_email
                FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id JOIN users u ON u.id=c.worker_id WHERE c.id=? AND c.status='completed' FOR UPDATE""",(cid,)).fetchone()
            if not row:
                skipped_reasons[cid]="Claim not found or assignment is not Completed"
                continue
            already=db().execute("SELECT id FROM assignment_earnings WHERE assignment_id=? AND worker_id=?",(row["assignment_id"],row["worker_id"])).fetchone()
            rejected_before=db().execute("SELECT rejection_reason FROM billing_batch_items WHERE claim_id=? AND status='rejected' ORDER BY id DESC LIMIT 1",(cid,)).fetchone()
            if already:
                skipped_reasons[cid]="Already billed; duplicate billing prevented"
                continue
            if rejected_before:
                skipped_reasons[cid]="Previously rejected: "+(rejected_before["rejection_reason"] or "No reason recorded")
                continue
            eligible.append(row)
        if not eligible:
            db().rollback(); flash("No selected records were eligible. Only completed, not-yet-billed assignments can be billed.","warning"); return redirect(url_for("admin_completed_assignments"))
        clients={}
        total_amount=0.0
        for row in eligible:
            db().execute("INSERT INTO assignment_earnings(assignment_id,worker_id,amount,status,billed_at) VALUES(?,?,?,'pending',?)",(row["assignment_id"],row["worker_id"],row["worker_price"],now))
            billing_ref=make_billing_reference(row["assignment_id"],row["claim_id"])
            db().execute("INSERT INTO billing_batch_items(batch_ref,billing_reference,claim_id,assignment_id,worker_id,client_email,client_amount,worker_amount,status,created_at) VALUES(?,?,?,?,?,?,?,?,'billed',?)",
                (batch_ref,billing_ref,row["claim_id"],row["assignment_id"],row["worker_id"],row["client_email"],row["client_price"],row["worker_price"],now))
            key=(row["client_email"] or "").lower()
            clients.setdefault(key,{"name":row["client_name"],"email":row["client_email"],"items":[]})["items"].append(row)
            total_amount+=float(row["client_price"] or 0)
        db().execute("INSERT INTO billing_batches(batch_ref,admin_id,created_at,status,assignment_count,client_count,total_client_amount) VALUES(?,?,?,'processed',?,?,?)",
            (batch_ref,admin["id"],now,len(eligible),len(clients),total_amount))
        admin_audit("bulk_billing_processed","billing_batch",batch_ref,json.dumps({"assignments":len(eligible),"clients":len(clients),"total":total_amount}))
        db().commit()
    except Exception as exc:
        db().rollback(); app.logger.exception("Bulk billing failed")
        flash("Bulk billing was rolled back; no worker pending credits were created. Check the server log for details.","error")
        return redirect(url_for("admin_completed_assignments"))
    email_errors=[]; worker_totals={}
    # Billing is an in-app event only. Do not email clients or workers at this stage;
    # worker email is sent once per worker after Acadexa payment approval, with a consolidated summary.
    for client in clients.values():
        for r in client["items"]:
            worker_totals.setdefault(r["worker_id"],{"name":r["worker_name"],"count":0,"amount":0.0,"email":r["worker_email"]})
            worker_totals[r["worker_id"]]["count"]+=1; worker_totals[r["worker_id"]]["amount"]+=float(r["worker_price"] or 0)
            create_worker_notification(r["worker_id"],f"task-billed-{r['claim_id']}","Task billed · earnings pending",f"{assignment_reference(r['assignment_id'])} was billed. ${float(r['worker_price']):.2f} USD has been added to your pending task pay, awaiting Acadexa payment approval.",url_for("withdrawals"))
            create_client_notification_for_email(r["client_email"],f"client-task-billed-{r['claim_id']}","Your task has been billed",
                f"Acadexa has recorded billing for '{r['title']}'. Your billing reference is available in your client history.")
    admin_email=os.environ.get("ADMIN_NOTIFICATION_EMAIL","").strip()
    if not admin_email:
        admin_row=db().execute("SELECT email FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone(); admin_email=admin_row["email"] if admin_row else ""
    report=[f"Billing batch: {batch_ref}",f"Successfully billed assignments: {len(eligible)}",f"Clients billed: {len(clients)}",f"Total client billing: ${total_amount:.2f} USD","","Assignments:"]
    report += [f"{assignment_reference(r['assignment_id'])} | {r['client_name']} | {r['worker_name']} | Client ${float(r['client_price']):.2f} | Worker ${float(r['worker_price']):.2f}" for r in eligible]
    report += ["","Worker pending pay allocated by this batch:"]+[f"{v['name']}: {v['count']} assignment(s), ${v['amount']:.2f}" for v in worker_totals.values()]
    pending_total=float(db().execute("SELECT COALESCE(SUM(amount-approved_amount),0) FROM assignment_earnings WHERE status='pending'").fetchone()[0] or 0)
    pending_workers=db().execute("SELECT u.full_name,COUNT(e.id) AS assignment_count,COALESCE(SUM(e.amount-e.approved_amount),0) AS pending_amount FROM assignment_earnings e JOIN users u ON u.id=e.worker_id WHERE e.status='pending' GROUP BY u.id,u.full_name ORDER BY u.full_name").fetchall()
    report += [f"Total outstanding pending worker payable: ${pending_total:.2f}","Worker pending balances:"]+[f"{w['full_name']}: {w['assignment_count']} assignment(s), ${float(w['pending_amount']):.2f}" for w in pending_workers]
    rejected_rows=db().execute("SELECT claim_id,assignment_id,rejection_reason FROM billing_batch_items WHERE status='rejected' ORDER BY id DESC LIMIT 200").fetchall()
    if rejected_rows: report += ["","Rejected assignments:"]+[f"{assignment_reference(x['assignment_id'])} (claim {x['claim_id']}): {x['rejection_reason']}" for x in rejected_rows]
    if skipped_reasons:
        report += ["","Failed or skipped selected records (not billed):"]
        for cid,reason in skipped_reasons.items():
            ref_row=db().execute("SELECT assignment_id FROM assignment_claims WHERE id=?",(cid,)).fetchone()
            ref=assignment_reference(ref_row["assignment_id"]) if ref_row else f"Claim {cid}"
            report.append(f"{ref}: {reason}")
    if email_errors: report += ["","Client email delivery issues:"]+email_errors
    if admin_email:
        ok,info=send_email(admin_email,"Acadexa administrator – consolidated billing report", "\n".join(report))
        if not ok: admin_audit("admin_billing_report_email_failed","billing_batch",batch_ref,info)
    db().commit()
    flash(f"Billing batch {batch_ref} processed: {len(eligible)} assignments across {len(clients)} clients. Worker pending pay was credited using each assignment's payable amount."+(" Some notification issues occurred; see the server log." if email_errors else " Workers were notified in-app; approval emails are sent only after Acadexa payment approval."),"success" if not email_errors else "warning")
    return redirect(url_for("admin_completed_assignments"))

@app.route("/admin/billing/reject",methods=["POST"])
@admin_required
def admin_reject_billing():
    claim_ids=sorted({int(x) for x in request.form.getlist("claim_ids") if str(x).isdigit()})
    one=request.form.get("claim_id",type=int)
    if one and one not in claim_ids: claim_ids.append(one)
    reason=(request.form.get("reason") or "").strip()[:2000]
    if not reason: flash("A rejection reason is required.","error"); return redirect(url_for("admin_completed_assignments"))
    if not claim_ids: flash("Select at least one assignment to reject billing.","warning"); return redirect(url_for("admin_completed_assignments"))
    ref="ACX-REJ-"+datetime.now().strftime("%Y%m%d%H%M%S")+"-"+secrets.token_hex(3).upper(); now=datetime.now().isoformat(timespec="seconds"); rejected=0
    try:
        for cid in claim_ids:
            row=db().execute("SELECT c.id,c.assignment_id,c.worker_id,a.client_email,a.client_price,a.worker_price FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id WHERE c.id=? AND c.status='completed'",(cid,)).fetchone()
            if not row: continue
            billed=db().execute("SELECT id FROM assignment_earnings WHERE assignment_id=? AND worker_id=?",(row["assignment_id"],row["worker_id"])).fetchone()
            rejected_before=db().execute("SELECT id FROM billing_batch_items WHERE claim_id=? AND status='rejected'",(cid,)).fetchone()
            if billed or rejected_before: continue
            billing_ref=make_billing_reference(row["assignment_id"],cid,"ACX-REJ")
            db().execute("INSERT INTO billing_batch_items(batch_ref,billing_reference,claim_id,assignment_id,worker_id,client_email,client_amount,worker_amount,status,rejection_reason,created_at) VALUES(?,?,?,?,?,?,?,?,'rejected',?,?)",
                (ref,billing_ref,cid,row["assignment_id"],row["worker_id"],row["client_email"],row["client_price"],row["worker_price"],reason,now))
            admin_audit("billing_rejected","assignment_claim",cid,reason); rejected+=1
        db().execute("INSERT INTO billing_batches(batch_ref,admin_id,created_at,status,assignment_count,client_count,total_client_amount,notes) VALUES(?,?,?,'rejected',?,0,0,?)",(ref,current_admin()["id"],now,rejected,reason))
        db().commit()
    except Exception:
        db().rollback(); app.logger.exception("Bulk billing rejection failed"); flash("Rejection operation failed and was rolled back.","error"); return redirect(url_for("admin_completed_assignments"))
    flash(f"{rejected} billing record(s) rejected. Assignments and answers remain archived; no client charge or worker credit was created.","success")
    return redirect(url_for("admin_completed_assignments"))

@app.route("/admin/earnings/approve-bulk",methods=["POST"])
@admin_required
def admin_bulk_approve_earnings():
    if request.form.get("approve_all_archived")=="1":
        ids=[int(r["id"]) for r in db().execute("""SELECT DISTINCT e.id FROM assignment_earnings e
            JOIN assignment_archives ar ON ar.assignment_id=e.assignment_id AND ar.worker_id=e.worker_id
            WHERE e.status='pending' AND e.amount>e.approved_amount ORDER BY e.id""").fetchall()]
    elif request.form.get("approve_all")=="1":
        ids=[int(r["id"]) for r in db().execute("SELECT id FROM assignment_earnings WHERE status='pending' AND amount>approved_amount ORDER BY id").fetchall()]
    else:
        ids=sorted({int(x) for x in request.form.getlist("earning_ids") if str(x).isdigit()})
    if not ids: flash("There are no pending worker payment records to approve.","warning"); return redirect(url_for("admin_worker_payments"))
    now=datetime.now().isoformat(timespec="seconds"); approved=0; skipped=0; total_approved=0.0; notices=[]
    try:
        for eid in ids:
            row=db().execute("SELECT e.*,u.email AS worker_email,u.full_name AS worker_name FROM assignment_earnings e JOIN users u ON u.id=e.worker_id WHERE e.id=? AND e.status IN ('pending','available') FOR UPDATE",(eid,)).fetchone()
            if not row: continue
            remaining=max(0.0,round(float(row["amount"])-float(row["approved_amount"] or 0),2))
            try: requested=float(request.form.get(f"approval_amount_{eid}") or remaining)
            except (ValueError,TypeError): requested=0
            if requested<=0 or requested>remaining:
                skipped+=1
                continue
            new_approved=round(float(row["approved_amount"] or 0)+requested,2)
            new_status="available" if new_approved>=float(row["amount"])-0.005 else "pending"
            cur=db().execute("UPDATE assignment_earnings SET approved_amount=?,status=?,available_at=? WHERE id=? AND status IN ('pending','available')",(new_approved,new_status,now,eid))
            if cur.rowcount==1:
                approved+=1; total_approved+=requested
                admin_audit("worker_payment_partially_approved" if new_status=="pending" else "worker_payment_approved","assignment_earning",eid,f"Approved {requested:.2f}; total approved {new_approved:.2f} of {row['amount']}")
                notices.append((row["worker_id"],row["worker_email"],row["worker_name"],row["assignment_id"],requested,new_approved))
        db().commit()
    except Exception:
        db().rollback(); app.logger.exception("Bulk worker approval failed"); flash("Payment approval failed and was rolled back.","error"); return redirect(url_for("admin_worker_payments"))
    # Keep in-app notifications per assignment, but send one consolidated approval email per worker.
    approved_by_worker={}
    for worker_id,email,name,assignment_id,amount,approved_total in notices:
        create_worker_notification(worker_id,f"earning-approved-{assignment_id}-{approved_total:.2f}","Task pay approved",f"${amount:.2f} USD has moved from pending to your available balance for task {assignment_reference(assignment_id)}.",url_for("withdrawals"))
        group=approved_by_worker.setdefault(worker_id,{"email":email,"name":name,"items":[]})
        group["items"].append((assignment_id,amount))
    for worker_id,group in approved_by_worker.items():
        moved_total=sum(float(amount) for _,amount in group["items"])
        approved_earnings=float(db().execute("SELECT COALESCE(SUM(approved_amount),0) FROM assignment_earnings WHERE worker_id=? AND approved_amount>0",(worker_id,)).fetchone()[0] or 0)
        balance_adjustments=float(db().execute("SELECT COALESCE(SUM(amount),0) FROM tutor_balance_adjustments WHERE tutor_id=?",(worker_id,)).fetchone()[0] or 0)
        withdrawals_used=float(db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status IN ('paid','processing','pending')",(worker_id,)).fetchone()[0] or 0)
        available_now=max(0.0,approved_earnings+balance_adjustments-withdrawals_used)
        all_approved_rows=db().execute("""SELECT e.assignment_id,e.amount,e.approved_amount,e.billed_at,a.title,a.client_name
            FROM assignment_earnings e JOIN assignments a ON a.id=e.assignment_id
            WHERE e.worker_id=? AND e.approved_amount>0 ORDER BY e.billed_at,e.id""",(worker_id,)).fetchall()
        lines=[f"{assignment_reference(r['assignment_id'])} – {r['title']} ({r['client_name']}): billed worker pay ${float(r['amount']):.2f} USD; approved/awarded ${float(r['approved_amount']):.2f} USD" for r in all_approved_rows]
        body=(f"Hello {group['name']},\n\nHere is your consolidated Acadexa task-payment statement, including all tasks with payment approved to date.\n\nPreviously and newly approved work ({len(all_approved_rows)} tasks):\n"+"\n".join(lines)+f"\n\nAmount added in this approval: ${moved_total:.2f} USD\nTotal task pay approved to date: ${approved_earnings:.2f} USD\nTotal withdrawn, processing or pending withdrawal: ${withdrawals_used:.2f} USD\nYour final available balance: ${available_now:.2f} USD\n\nAny unapproved portion remains in pending task pay. Withdrawal requests are handled separately and are not marked paid until the transfer is completed and recorded by Acadexa.\n\nAcadexa Team")
        send_email_once(f"worker-approval-summary-{worker_id}-"+hashlib.sha256((body+now).encode()).hexdigest()[:16],group["email"],"Acadexa: consolidated task-payment statement",body)
    flash(f"Approved {approved} payment record(s), moving ${total_approved:.2f} to worker available balances; {skipped} invalid, duplicate or ineligible record(s) skipped. Any unapproved remainder stays pending.","success" if not skipped else "warning")
    return redirect(url_for("admin_worker_payments"))

@app.route("/admin/worker-payments")
@admin_required
def admin_worker_payments():
    page=max(1,request.args.get("page",1,type=int))
    total=int(db().execute("SELECT COUNT(*) FROM assignment_earnings").fetchone()[0] or 0)
    pending_summary=db().execute("SELECT COUNT(*) AS records,COUNT(DISTINCT worker_id) AS workers,COALESCE(SUM(amount-approved_amount),0) AS amount FROM assignment_earnings WHERE status='pending' AND amount>approved_amount").fetchone()
    rows=db().execute("""SELECT e.*,a.title,a.client_name,u.id AS worker_pk,u.full_name AS worker_name,u.username,u.worker_id,u.email,
        (SELECT billing_reference FROM billing_batch_items bi WHERE bi.assignment_id=e.assignment_id AND bi.worker_id=e.worker_id ORDER BY bi.id DESC LIMIT 1) AS billing_reference
        FROM assignment_earnings e JOIN assignments a ON a.id=e.assignment_id JOIN users u ON u.id=e.worker_id ORDER BY CASE WHEN e.status='pending' THEN 0 ELSE 1 END,e.id DESC LIMIT 25 OFFSET ?""",((page-1)*25,)).fetchall()
    return render_template("admin_worker_payments.html",rows=rows,page=page,total_pages=max(1,(total+24)//25),total=total,pending_summary=pending_summary)

@app.route("/admin/withdrawals/approve-bulk",methods=["POST"])
@admin_required
def admin_bulk_withdrawals():
    if request.form.get("approve_all")=="1":
        ids=[int(r["id"]) for r in db().execute("SELECT id FROM withdrawals WHERE LOWER(TRIM(status))='pending' AND COALESCE(verified_at,'')!='' ORDER BY id").fetchall()]
    else:
        ids=sorted({int(x) for x in request.form.getlist("withdrawal_ids") if str(x).isdigit()})
    batch_ref=(request.form.get("payout_reference") or "").strip()[:191]
    if not ids: flash("Select verified withdrawal requests.","warning"); return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
    if not batch_ref: flash("Enter a payout batch reference to track this approval group.","error"); return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
    now=datetime.now().isoformat(timespec="seconds"); approved=failed=skipped=0; notices=[]
    try:
        for wid in ids:
            item=db().execute("SELECT id,tutor_id,status,verified_at FROM withdrawals WHERE id=? FOR UPDATE",(wid,)).fetchone()
            if not item or str(item["status"] or "").strip().lower()!="pending" or not item["verified_at"]:
                skipped+=1; continue
            note=f"Approved for payout batch {batch_ref}; awaiting individual payout confirmation."
            cur=db().execute("UPDATE withdrawals SET status='processing',admin_note=?,processed_at=? WHERE id=? AND LOWER(TRIM(status))='pending' AND COALESCE(verified_at,'')!=''",(note,now,wid))
            if cur.rowcount==1:
                approved+=1; admin_audit("withdrawal_approved_for_payout","withdrawal",wid,note)
                notices.append((item["tutor_id"],wid))
            else: failed+=1
        db().commit()
    except Exception:
        db().rollback(); app.logger.exception("Bulk withdrawal approval failed"); flash("Bulk approval failed and was rolled back.","error"); return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
    for worker_id,wid in notices:
        create_worker_notification(worker_id,f"withdrawal-approved-{wid}","Withdrawal approved for processing",f"Your withdrawal WD-{wid} has been approved for payout processing. It will only be marked Paid after Acadexa confirms the transfer and records its individual payout reference.",url_for("withdrawals"))
    flash(f"Approved {approved} withdrawal request(s) for payout; {failed} failed and {skipped} skipped. None were marked Paid. Complete each actual transfer and enter its individual payout reference in the withdrawal table.","success" if not failed else "warning")
    return redirect(url_for("admin_dashboard")+"#withdrawals")

@app.route("/admin/assignment/<int:assignment_id>/history")
@admin_required
def admin_assignment_history(assignment_id):
    assignment=db().execute("SELECT a.*,(SELECT public_id FROM clients cl WHERE cl.id=a.client_id) AS client_public_id FROM assignments a WHERE a.id=?",(assignment_id,)).fetchone()
    archive=db().execute("SELECT * FROM assignment_archives WHERE assignment_id=? ORDER BY archived_at DESC",(assignment_id,)).fetchall()
    if not assignment and archive:
        try: snapshot=json.loads(archive[0]["snapshot_json"] or "{}")
        except Exception: snapshot={}
        snapshot["id"]=assignment_id
        assignment=snapshot
    if not assignment: return "Assignment not found",404
    assignment_data=dict(assignment)
    try:
        assignment_questions=json.loads(assignment_data.get("questions_json") or "[]")
        if not isinstance(assignment_questions,list): assignment_questions=[]
    except (TypeError,ValueError): assignment_questions=[]
    assignment_data["questions"]=assignment_questions
    assignment=assignment_data
    claims=db().execute("""SELECT c.*,u.full_name AS worker_name,u.worker_id,u.username AS worker_username,u.email AS worker_email,u.phone AS worker_phone,
        e.id AS earning_id,e.amount AS worker_amount,e.approved_amount,e.status AS earning_status,e.billed_at,e.available_at
        FROM assignment_claims c JOIN users u ON u.id=c.worker_id LEFT JOIN assignment_earnings e ON e.assignment_id=c.assignment_id AND e.worker_id=c.worker_id
        WHERE c.assignment_id=? ORDER BY c.id DESC""",(assignment_id,)).fetchall()
    events=[]
    for claim in claims:
        versions=db().execute("SELECT * FROM assignment_submission_versions WHERE claim_id=? ORDER BY version_no DESC",(claim["id"],)).fetchall()
        billing=db().execute("SELECT * FROM billing_batch_items WHERE claim_id=? ORDER BY id DESC",(claim["id"],)).fetchall()
        allocations=db().execute("SELECT wa.*,w.payout_reference,w.processed_at FROM withdrawal_earning_allocations wa JOIN withdrawals w ON w.id=wa.withdrawal_id WHERE wa.earning_id=? ORDER BY wa.id DESC",(claim["earning_id"],)).fetchall() if claim["earning_id"] else []
        events.append({"claim":claim,"versions":versions,"billing":billing,"allocations":allocations})
    if not events and archive:
        archived_claim_id=archive[0]["claim_id"]
        try: snap=json.loads(archive[0]["snapshot_json"] or "{}")
        except Exception: snap={}
        snap["id"]=archived_claim_id
        versions=db().execute("SELECT * FROM assignment_submission_versions WHERE claim_id=? ORDER BY version_no DESC",(archived_claim_id,)).fetchall()
        billing=db().execute("SELECT * FROM billing_batch_items WHERE claim_id=? ORDER BY id DESC",(archived_claim_id,)).fetchall()
        events.append({"claim":snap,"versions":versions,"billing":billing,"allocations":[]})
    return render_template("admin_assignment_history.html",assignment=assignment,archive=archive,events=events)

@app.route("/admin/worker/<int:worker_id>/history")
@admin_required
def admin_worker_history(worker_id):
    worker=db().execute("SELECT * FROM users WHERE id=? AND role='tutor'",(worker_id,)).fetchone()
    if not worker: return "Worker not found",404
    claims=list(db().execute("""SELECT c.*,a.title,a.country,a.institution,a.education_level,a.subject,a.client_name,a.client_email,
        a.client_price,e.id AS earning_id,e.amount AS worker_amount,e.approved_amount,e.status AS earning_status,e.billed_at,e.available_at
        FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id LEFT JOIN assignment_earnings e ON e.assignment_id=a.id AND e.worker_id=c.worker_id
        WHERE c.worker_id=? ORDER BY c.id DESC LIMIT 500""",(worker_id,)).fetchall())
    active_assignment_ids={int(c["assignment_id"]) for c in claims}
    archived_rows=db().execute("SELECT * FROM assignment_archives WHERE worker_id=? ORDER BY archived_at DESC LIMIT 500",(worker_id,)).fetchall()
    for archived in archived_rows:
        if int(archived["assignment_id"]) in active_assignment_ids: continue
        try: snap=json.loads(archived["snapshot_json"] or "{}")
        except Exception: snap={}
        snap["id"]=archived["claim_id"]; snap["assignment_id"]=archived["assignment_id"]
        earning=db().execute("SELECT id,amount,approved_amount,status,billed_at,available_at FROM assignment_earnings WHERE assignment_id=? AND worker_id=?",(archived["assignment_id"],worker_id)).fetchone()
        snap["earning_id"]=earning["id"] if earning else None; snap["worker_amount"]=earning["amount"] if earning else snap.get("worker_price",0)
        snap["approved_amount"]=earning["approved_amount"] if earning else 0; snap["earning_status"]=earning["status"] if earning else None
        snap["billed_at"]=earning["billed_at"] if earning else None; snap["available_at"]=earning["available_at"] if earning else None
        snap["archived_record"]=True; claims.append(snap)
    withdrawals=db().execute("SELECT * FROM withdrawals WHERE tutor_id=? ORDER BY id DESC LIMIT 300",(worker_id,)).fetchall()
    allocations=db().execute("""SELECT wa.*,e.assignment_id,a.title,w.payout_reference,w.status AS withdrawal_status
        FROM withdrawal_earning_allocations wa JOIN assignment_earnings e ON e.id=wa.earning_id
        JOIN assignments a ON a.id=e.assignment_id JOIN withdrawals w ON w.id=wa.withdrawal_id
        WHERE wa.worker_id=? ORDER BY wa.id DESC LIMIT 500""",(worker_id,)).fetchall()
    _,worker_eligible,eligibility_reasons=worker_allocation_eligibility(worker_id,True)
    return render_template("admin_worker_history.html",worker=worker,claims=claims,withdrawals=withdrawals,allocations=allocations,worker_eligible=worker_eligible,eligibility_reasons=eligibility_reasons)

@app.route("/admin/client/<int:client_id>/history")
@admin_required
def admin_client_history(client_id):
    client=db().execute("SELECT * FROM clients WHERE id=?",(client_id,)).fetchone()
    if not client: return "Client not found",404
    assignments=db().execute("SELECT * FROM assignments WHERE client_id=? OR lower(client_email)=lower(?) ORDER BY id DESC LIMIT 500",(client_id,client["email"])).fetchall()
    records=[]; active_ids=set()
    for assignment in assignments:
        active_ids.add(int(assignment["id"]))
        claims=db().execute("""SELECT c.*,u.full_name AS worker_name,u.username AS worker_username,e.amount AS worker_amount,e.approved_amount,e.status AS earning_status,e.billed_at,e.available_at
            FROM assignment_claims c LEFT JOIN users u ON u.id=c.worker_id LEFT JOIN assignment_earnings e ON e.assignment_id=c.assignment_id AND e.worker_id=c.worker_id
            WHERE c.assignment_id=? ORDER BY c.id DESC""",(assignment["id"],)).fetchall()
        records.append({"assignment":assignment,"claims":claims,"archived":False})
    archived_rows=db().execute("SELECT * FROM assignment_archives WHERE snapshot_json LIKE ? OR snapshot_json LIKE ? ORDER BY archived_at DESC LIMIT 500",(f"%{client['email']}%",f"%\"client_id\": {client_id}%")).fetchall()
    for archived in archived_rows:
        if int(archived["assignment_id"]) in active_ids: continue
        try: snap=json.loads(archived["snapshot_json"] or "{}")
        except Exception: snap={}
        snap["id"]=archived["assignment_id"]
        earning=db().execute("SELECT amount,approved_amount,status,billed_at,available_at FROM assignment_earnings WHERE assignment_id=? AND worker_id=?",(archived["assignment_id"],archived["worker_id"])).fetchone()
        claim={"worker_name":snap.get("worker_name"),"worker_username":snap.get("worker_username"),"status":snap.get("status","completed"),"worker_amount":earning["amount"] if earning else snap.get("worker_price",0),"approved_amount":earning["approved_amount"] if earning else 0,"earning_status":earning["status"] if earning else None,"billed_at":earning["billed_at"] if earning else None,"available_at":earning["available_at"] if earning else None}
        records.append({"assignment":snap,"claims":[claim],"archived":True})
    return render_template("admin_client_history.html",client=client,records=records)

@app.route("/admin/search")
@admin_required
def admin_global_search():
    q=(request.args.get("q") or "").strip()[:120]
    assignments=[]; clients=[]; workers=[]
    if q:
        like=f"%{q}%"
        ref_match=re.fullmatch(r"ACX-?(\d+)",q,re.I)
        assignment_id=int(q) if q.isdigit() else (int(ref_match.group(1)) if ref_match else None)
        id_clause="id=? OR " if assignment_id is not None else ""
        assignment_params=([assignment_id] if id_clause else [])+[like,like,like,like,like,like]
        assignments=db().execute("SELECT id,title,client_name,client_email,country,subject FROM assignments WHERE "+id_clause+"title LIKE ? OR client_name LIKE ? OR client_email LIKE ? OR subject LIKE ? OR institution LIKE ? OR country LIKE ? ORDER BY id DESC LIMIT 30",tuple(assignment_params)).fetchall()
        clients=db().execute("SELECT id,public_id,name,email,country FROM clients WHERE is_active=1 AND (public_id LIKE ? OR name LIKE ? OR email LIKE ?) ORDER BY name LIMIT 20",(like,like,like)).fetchall()
        if q.isdigit():
            workers=db().execute("SELECT id,worker_id,full_name,username,email FROM users WHERE role='tutor' AND (worker_id LIKE ? OR full_name LIKE ? OR username LIKE ? OR email LIKE ? OR id=?) ORDER BY full_name LIMIT 20",(like,like,like,like,int(q))).fetchall()
        else:
            workers=db().execute("SELECT id,worker_id,full_name,username,email FROM users WHERE role='tutor' AND (worker_id LIKE ? OR full_name LIKE ? OR username LIKE ? OR email LIKE ?) ORDER BY full_name LIMIT 20",(like,like,like,like)).fetchall()
    return render_template("admin_search.html",q=q,assignments=assignments,clients=clients,workers=workers)

@app.route("/admin/audit-log")
@admin_required
def admin_audit_log():
    q=(request.args.get("q") or "").strip()[:120]
    if q:
        like=f"%{q}%"
        rows=db().execute("SELECT * FROM audit_logs WHERE action LIKE ? OR entity_type LIKE ? OR entity_id LIKE ? OR details LIKE ? OR admin_username LIKE ? ORDER BY id DESC LIMIT 300",(like,like,like,like,like)).fetchall()
    else:
        rows=db().execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 300").fetchall()
    return render_template("admin_audit_log.html",rows=rows,q=q)

@app.route("/admin/export/<entity>.<fmt>")
@admin_required
def admin_export(entity,fmt):
    import csv, io
    if fmt not in ("csv","xlsx"): return "Unsupported format",404
    allowed={
      "assignments":("SELECT id,title,country,region,locality,institution,education_level,subject,client_name,client_email,client_price,worker_price,assigned_level,deadline,is_open,created_at FROM assignments ORDER BY id DESC",["id","title","country","region","locality","institution","education_level","subject","client_name","client_email","client_price","worker_price","assigned_level","deadline","is_open","created_at"]),
      "clients":("SELECT id,public_id,name,email,country,state,institution,education_level,phone,arrangement_amount,notes,created_at,updated_at FROM clients WHERE is_active=1 ORDER BY name",["id","public_id","name","email","country","state","institution","education_level","phone","arrangement_amount","notes","created_at","updated_at"]),
      "earnings":("SELECT e.id,e.assignment_id,e.worker_id,u.worker_id AS worker_code,e.amount,e.approved_amount,e.status,e.billed_at,e.available_at,a.title,a.client_name FROM assignment_earnings e JOIN assignments a ON a.id=e.assignment_id JOIN users u ON u.id=e.worker_id ORDER BY e.id DESC",["id","assignment_id","worker_id","worker_code","amount","approved_amount","status","billed_at","available_at","title","client_name"]),
      "withdrawals":("SELECT id,tutor_id,amount,status,payment_details,created_at,processed_at,payout_reference,admin_note FROM withdrawals ORDER BY id DESC",["id","tutor_id","amount","status","payment_details","created_at","processed_at","payout_reference","admin_note"]),
      "billing":("SELECT batch_ref,billing_reference,claim_id,assignment_id,worker_id,client_email,client_amount,worker_amount,status,rejection_reason,created_at FROM billing_batch_items ORDER BY id DESC",["batch_ref","billing_reference","claim_id","assignment_id","worker_id","client_email","client_amount","worker_amount","status","rejection_reason","created_at"]),
      "completed":("SELECT assignment_reference,assignment_id,worker_id,claim_id,archived_at,snapshot_json FROM assignment_archives ORDER BY archived_at DESC",["assignment_reference","assignment_id","worker_id","claim_id","archived_at","snapshot_json"]),
    }
    if entity not in allowed: return "Unknown export",404
    sql,headers=allowed[entity]; rows=db().execute(sql).fetchall()
    if fmt=="csv":
        output=io.StringIO(); writer=csv.writer(output); writer.writerow(headers)
        for row in rows: writer.writerow([row.get(h,"") for h in headers])
        from flask import Response
        return Response(output.getvalue(),mimetype="text/csv",headers={"Content-Disposition":f"attachment; filename=acadexa_{entity}.csv"})
    try:
        from openpyxl import Workbook
        from openpyxl.utils import get_column_letter
    except ImportError:
        flash("Excel export requires openpyxl. Install the updated requirements.txt.","error"); return redirect(url_for("admin_dashboard"))
    wb=Workbook(); ws=wb.active; ws.title=entity.title(); ws.append(headers)
    for row in rows: ws.append([row.get(h,"") for h in headers])
    for col in ws.columns:
        width=min(48,max(12,max(len(str(cell.value or "")) for cell in col)+2))
        ws.column_dimensions[get_column_letter(col[0].column)].width=width
    output=io.BytesIO(); wb.save(output); output.seek(0)
    from flask import send_file
    return send_file(output,mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",as_attachment=True,download_name=f"acadexa_{entity}.xlsx")

@app.route("/admin/test-email", methods=["GET", "POST"])
@admin_required
def admin_test_email():
    result = None
    email_config = {
        "api_key_configured": bool(os.environ.get("BREVO_API_KEY", "").strip()),
        "sender_configured": bool(os.environ.get("BREVO_SENDER_EMAIL", "").strip()),
        "sender_email": os.environ.get("BREVO_SENDER_EMAIL", "").strip(),
        "reply_to_configured": bool(os.environ.get("BREVO_REPLY_TO_EMAIL", "").strip()),
    }
    if request.method == "POST":
        recipient = (request.form.get("email") or "").strip()
        if not recipient or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", recipient):
            result = (False, "Enter a valid email address to test.")
        else:
            ok, info = send_email(recipient, "Acadexa Brevo delivery test",
                "Hello,\n\nThis is a test email from your Acadexa application. If you receive it, the Brevo API has accepted the message for delivery. If it does not arrive, check your spam folder and the Brevo transactional email logs.\n\nAcadexa")
            result = (ok, info)
    return render_template("admin_test_email.html", result=result, email_config=email_config)


@app.route("/admin/email-tutors", methods=["POST"])
@admin_required
def admin_email_tutors():
    subject = request.form.get("subject", "").strip()
    body = request.form.get("body", "").strip()
    selected = request.form.getlist("tutor_ids")
    if not subject or not body or not selected:
        flash("Choose at least one tutor and enter an email subject and message.", "error")
        return redirect(url_for("admin_dashboard") + "#email-tutors")
    sent = failed = 0
    for tutor in db().execute("SELECT id,email,full_name FROM users WHERE role='tutor'").fetchall():
        if str(tutor["id"]) not in selected: continue
        ok, _ = send_email(tutor["email"], subject, f"Hello {tutor['full_name']},\n\n{body}\n\nAcadexa Admin")
        sent += int(ok); failed += int(not ok)
    flash(f"Bulk email result: {sent} sent, {failed} failed. Check Brevo configuration/logs for failures.", "success" if failed == 0 else "error")
    return redirect(url_for("admin_dashboard") + "#email-tutors")

@app.route("/admin/client/create", methods=["POST"])
@admin_required
def admin_create_client():
    full_name=request.form.get("full_name","").strip()
    username=request.form.get("username","").strip()
    email=request.form.get("email","").strip().lower()
    password=request.form.get("password","")
    phone=request.form.get("phone","").strip()
    bio=request.form.get("bio","").strip()
    try:
        rate=float(request.form.get("hourly_rate","0") or 0)
        hours=float(request.form.get("hours_per_day","1") or 1)
        if rate < 0 or hours < 0: raise ValueError()
    except ValueError:
        flash("Hourly rate and hours per day must be valid non-negative numbers.","error")
        return redirect(url_for("admin_dashboard")+"#create-client")
    photo_name=""
    photo=request.files.get("profile_photo")
    if photo and photo.filename:
        ext=photo.filename.rsplit(".",1)[-1].lower() if "." in photo.filename else ""
        if ext not in ALLOWED_IMAGE_EXTENSIONS:
            flash("Profile photo must be PNG, JPG, JPEG, WEBP or GIF.","error")
            return redirect(url_for("admin_dashboard")+"#create-client")
        photo_name=secure_filename(f"client_{username}_{int(datetime.now().timestamp())}.{ext}")
        photo.save(os.path.join(UPLOAD_DIR,photo_name))
    if not full_name or len(username)<3 or not email or len(password)<8:
        flash("Enter a full name, valid email, username (3+ characters), and password (8+ characters).","error")
        return redirect(url_for("admin_dashboard")+"#create-client")
    try:
        db().execute("""INSERT INTO users
        (username,email,password_hash,role,full_name,phone,country,bio,hourly_rate,is_approved,is_active,payment_status,created_at,
        timezone,learning_level,teaching_language,lesson_format,hours_per_day,days_per_week,preferred_schedule,start_date,
        special_requirements,profile_photo,admin_notes,profile_confirmed,profile_draft)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (username,email,generate_password_hash(password),"client",full_name,phone,request.form.get("country","Kenya").strip(),bio,rate,1,0,"paid",
        datetime.now().isoformat(timespec="minutes"),request.form.get("timezone","Africa/Nairobi").strip(),
        request.form.get("learning_level","").strip(),request.form.get("teaching_language","English").strip(),
        request.form.get("lesson_format","Online (Zoom/Google Meet)").strip(),hours,
        request.form.get("days_per_week","").strip(),request.form.get("preferred_schedule","").strip(),
        request.form.get("start_date","").strip(),request.form.get("special_requirements","").strip(),
        photo_name,request.form.get("admin_notes","").strip(),0,1))
        db().commit()
        flash("Client profile saved as a hidden draft. Confirm the details, untick Keep as draft, save, then use Make active when ready.","success")
    except Exception:
        flash("That username or email is already registered.","error")
    return redirect(url_for("admin_dashboard")+"#clients")

@app.route("/admin/client/<int:client_id>/assign", methods=["POST"])
@admin_required
def admin_assign_tutor(client_id):
    client = db().execute("SELECT * FROM users WHERE id=? AND role='client'", (client_id,)).fetchone()
    tutor_id = request.form.get("tutor_id", type=int)
    tutor = db().execute("SELECT * FROM users WHERE id=? AND role='tutor'", (tutor_id,)).fetchone()
    if not client or not tutor:
        flash("Choose a valid client and tutor.", "error")
    else:
        existing = db().execute("SELECT id FROM sessions WHERE client_id=? AND status IN ('proposed','active')", (client_id,)).fetchone()
        if existing:
            flash("This client already has a proposed or active tutor allocation.", "error")
        else:
            db().execute("INSERT INTO sessions(tutor_id,client_id,status,created_at) VALUES(?,?,?,?)",
                         (tutor_id, client_id, "proposed", datetime.now().isoformat(timespec="minutes")))
            db().commit()
            flash(f"Tutor {tutor['full_name']} allocated to {client['full_name']}. Set the tuition hours and amount in the Sessions section.", "success")
    return redirect(url_for("admin_dashboard") + "#clients")

@app.route("/admin/user/<int:user_id>", methods=["POST"])
@admin_required
def admin_user(user_id):
    action=request.form.get("action")
    user=db().execute("SELECT * FROM users WHERE id=? AND role!='admin'",(user_id,)).fetchone()
    if not user:
        flash("Member not found.", "error")
        return redirect(url_for("admin_dashboard")+"#members")
    if action == "proxy_toggle":
        enabled=1 if request.form.get("proxy_active")=="1" else 0
        db().execute("UPDATE users SET proxy_active=? WHERE id=?",(enabled,user_id))
        admin_audit("proxy_status_enabled" if enabled else "proxy_status_disabled","worker",user_id,
                    "Proxy Active enabled by administrator" if enabled else "Proxy Active disabled by administrator")
        db().commit()
        flash(f"Proxy Active {'enabled' if enabled else 'disabled'} for {user['full_name']}.","success")
        return redirect(url_for("admin_dashboard")+"#members")
    if action == "delete_account":
        email=(user["email"] or "").strip().lower()
        uid=user_id
        conn=db()
        files_to_delete=[]
        if user["profile_photo"]:
            files_to_delete.append(user["profile_photo"])
        for r in conn.execute("SELECT submission_path FROM assignment_claims WHERE worker_id=? AND COALESCE(submission_path,'')<>''",(uid,)).fetchall():
            files_to_delete.append(r["submission_path"])
        for r in conn.execute("SELECT pdf_path,docx_path,uploaded_path FROM assignment_submission_versions WHERE worker_id=?",(uid,)).fetchall():
            files_to_delete.extend([r[k] for k in ("pdf_path","docx_path","uploaded_path") if r[k]])
        # For client accounts, remove their client profile and the tasks owned by that client.
        client_row=conn.execute("SELECT id FROM clients WHERE lower(email)=lower(?)",(email,)).fetchone()
        owned_assignment_ids=[]
        if client_row:
            owned_assignment_ids=[r["id"] for r in conn.execute("SELECT id FROM assignments WHERE client_id=? OR lower(client_email)=lower(?)",(client_row["id"],email)).fetchall()]
            if owned_assignment_ids:
                am=",".join(["?"]*len(owned_assignment_ids))
                for r in conn.execute(f"SELECT attachment_path FROM assignments WHERE id IN ({am}) AND COALESCE(attachment_path,'')<>''",tuple(owned_assignment_ids)).fetchall():
                    files_to_delete.append(r["attachment_path"])
        # Also remove worker-owned assignment history and dependent records.
        worker_claim_ids=[r["id"] for r in conn.execute("SELECT id FROM assignment_claims WHERE worker_id=?",(uid,)).fetchall()]
        try: conn.execute("DELETE FROM withdrawal_earning_allocations WHERE worker_id=?",(uid,))
        except Exception: pass
        assignment_ids=sorted(set(owned_assignment_ids))
        if assignment_ids:
            marks=",".join(["?"]*len(assignment_ids))
            claim_ids=[r["id"] for r in conn.execute(f"SELECT id FROM assignment_claims WHERE assignment_id IN ({marks})",tuple(assignment_ids)).fetchall()]
            all_claim_ids=sorted(set(worker_claim_ids+claim_ids))
            if all_claim_ids:
                cm=",".join(["?"]*len(all_claim_ids))
                for table,col in [("billing_batch_items","claim_id"),("assignment_submission_versions","claim_id"),("task_reminder_events","claim_id")]:
                    try: conn.execute(f"DELETE FROM {table} WHERE {col} IN ({cm})",tuple(all_claim_ids))
                    except Exception: pass
                conn.execute(f"DELETE FROM assignment_claims WHERE id IN ({cm})",tuple(all_claim_ids))
            if assignment_ids:
                am=",".join(["?"]*len(assignment_ids))
                try:
                    earning_ids=[r["id"] for r in conn.execute(f"SELECT id FROM assignment_earnings WHERE assignment_id IN ({am})",tuple(assignment_ids)).fetchall()]
                    if earning_ids:
                        em=",".join(["?"]*len(earning_ids))
                        conn.execute(f"DELETE FROM withdrawal_earning_allocations WHERE earning_id IN ({em})",tuple(earning_ids))
                except Exception: pass
            conn.execute(f"DELETE FROM assignment_saves WHERE assignment_id IN ({marks})",tuple(assignment_ids))
            try: conn.execute(f"DELETE FROM worker_assignment_feed WHERE assignment_id IN ({marks})",tuple(assignment_ids))
            except Exception: pass
            conn.execute(f"DELETE FROM assignment_earnings WHERE assignment_id IN ({marks})",tuple(assignment_ids))
            conn.execute(f"DELETE FROM allocation_batch_items WHERE assignment_id IN ({marks})",tuple(assignment_ids))
            conn.execute(f"DELETE FROM assignment_archives WHERE assignment_id IN ({marks})",tuple(assignment_ids))
            conn.execute(f"DELETE FROM assignments WHERE id IN ({marks})",tuple(assignment_ids))
        else:
            if worker_claim_ids:
                cm=",".join(["?"]*len(worker_claim_ids))
                for table,col in [("billing_batch_items","claim_id"),("assignment_submission_versions","claim_id"),("task_reminder_events","claim_id")]:
                    try: conn.execute(f"DELETE FROM {table} WHERE {col} IN ({cm})",tuple(worker_claim_ids))
                    except Exception: pass
                conn.execute(f"DELETE FROM assignment_claims WHERE id IN ({cm})",tuple(worker_claim_ids))
            try: conn.execute("DELETE FROM withdrawal_earning_allocations WHERE worker_id=?",(uid,))
            except Exception: pass
            conn.execute("DELETE FROM assignment_earnings WHERE worker_id=?",(uid,))
            conn.execute("DELETE FROM assignment_saves WHERE worker_id=?",(uid,))
            conn.execute("DELETE FROM worker_assignment_feed WHERE worker_id=?",(uid,))
        # Remove all remaining account-scoped records and financial/work history.
        for table,col in [
            ("messages","sender_id"),("messages","recipient_id"),("sessions","tutor_id"),("sessions","client_id"),
            ("applications","tutor_id"),("applications","client_id"),("payments","user_id"),
            ("withdrawals","tutor_id"),("tutor_balance_adjustments","tutor_id"),("lesson_earning_records","tutor_id"),
            ("lesson_earning_records","client_id"),("password_resets","user_id"),("whatsapp_activation_codes","user_id"),
            ("worker_education_levels","worker_id"),("worker_level_codes","worker_id"),("worker_level_history","worker_id"),
            ("worker_loyalty_events","worker_id"),("worker_star_reviews","worker_id"),("task_reminder_events","worker_id"),
            ("worker_assignment_slot_grants","worker_id"),("notifications","worker_id"),("first_withdrawal_waivers","worker_id"),
            ("withdrawal_earning_allocations","worker_id"),("client_worker_action_log","worker_id"),
            ("assignment_archives","worker_id"),("assignment_submission_versions","worker_id"),
            ("billing_batch_items","worker_id"),("allocation_batches","worker_id"),
        ]:
            try: conn.execute(f"DELETE FROM {table} WHERE {col}=?",(uid,))
            except Exception: pass
        if client_row:
            try:
                prepared_ids=[r["id"] for r in conn.execute("SELECT id FROM prepared_assignment_batches WHERE client_id=?",(client_row["id"],)).fetchall()]
                if prepared_ids:
                    pm=",".join(["?"]*len(prepared_ids))
                    conn.execute(f"DELETE FROM prepared_assignment_items WHERE batch_id IN ({pm})",tuple(prepared_ids))
                    conn.execute(f"DELETE FROM prepared_assignment_batches WHERE id IN ({pm})",tuple(prepared_ids))
                conn.execute("DELETE FROM allocation_batches WHERE client_id=?",(client_row["id"],))
                conn.execute("DELETE FROM client_worker_action_log WHERE client_id=?",(client_row["id"],))
            except Exception: pass
            conn.execute("DELETE FROM clients WHERE id=?",(client_row["id"],))
        try:
            conn.execute("DELETE FROM audit_logs WHERE lower(COALESCE(details,'')) LIKE ? OR (entity_type IN ('worker','user','client') AND entity_id=?)",(f"%{email}%",str(uid)))
        except Exception: pass
        try: conn.execute("DELETE FROM assignment_email_events WHERE lower(event_key) LIKE ?",(f"%{email}%",))
        except Exception: pass
        conn.execute("DELETE FROM users WHERE id=?",(uid,))
        conn.commit()
        for stored_name in set(files_to_delete):
            try:
                safe_path=os.path.join(UPLOAD_DIR,os.path.basename(stored_name))
                if os.path.isfile(safe_path): os.remove(safe_path)
            except OSError: pass
        session.pop("user_id",None) if session.get("user_id")==uid else None
        flash(f"Account {email} and its associated database records and history have been permanently deleted.","success")
        return redirect(url_for("admin_dashboard")+"#members")
    if action in ("delete_tutor","deactivate"):
        reason=(request.form.get("reason") or "Deactivated by administrator").strip()[:300]
        db().execute("UPDATE users SET is_active=0,is_approved=0,admin_notes=? WHERE id=?",(reason,user_id))
        if user["role"]=="tutor":
            admin_audit("worker_access_locked","worker",user_id,reason)
            create_worker_notification(user_id,f"account-access-locked-{datetime.now().strftime('%Y%m%d%H%M%S%f')}", "Acadexa account access locked",
                "Your account has been deactivated by an administrator. Your Telegram membership remains confirmed and your work history is preserved. New assignments may be allocated but cannot be handled until an administrator restores your access.",url_for("my_assignments"))
        db().commit()
        flash("Account access deactivated. Telegram membership and activation status were preserved; existing work and history remain intact.","success")
        return redirect(url_for("admin_dashboard")+"#members")
    if action in ("restore_access","active") and user["role"]=="tutor":
        if user["is_active"] and user["is_approved"]:
            db().execute("UPDATE users SET is_active=0,is_approved=0 WHERE id=?",(user_id,))
            admin_audit("worker_access_locked","worker",user_id,"Access deactivated from member management; Telegram membership retained")
            flash("Worker access locked. Telegram membership remains confirmed and no new activation code is required.","success")
        else:
            if not user["whatsapp_verified"]:
                flash("This worker has not completed the original activation process. Restore is unavailable until the existing activation is complete.","warning")
                return redirect(url_for("admin_dashboard")+"#members")
            db().execute("UPDATE users SET is_active=1,is_approved=1 WHERE id=?",(user_id,))
            admin_audit("worker_access_restored","worker",user_id,"Administrator approved account access; existing Telegram activation retained")
            create_worker_notification(user_id,f"account-access-restored-{datetime.now().strftime('%Y%m%d%H%M%S%f')}", "Acadexa account access restored",
                "An administrator has approved your account again. Your confirmed Telegram membership and existing assignments are unchanged. You can continue handling your tasks in My Tasks.",url_for("my_assignments"))
            flash("Worker access restored. Existing Telegram membership and activation were retained; no new code was generated.","success")
        db().commit()
        return redirect(url_for("admin_dashboard")+"#members")
    if action == "approve":
        db().execute("UPDATE users SET is_approved=1 WHERE id=?",(user_id,))
        admin_audit("worker_approved","worker",user_id,"Account approved")
        flash("Account approved.", "success")
    elif action == "active":
        db().execute("UPDATE users SET is_active=? WHERE id=?",(0 if user["is_active"] else 1,user_id))
        flash("Account status updated.","success")
    elif action == "rate":
        try:
            rate=float(request.form.get("hourly_rate","0"))
            if rate < 0: raise ValueError()
            db().execute("UPDATE users SET hourly_rate=? WHERE id=?",(rate,user_id))
            flash("Hourly rate saved.", "success")
        except ValueError: flash("Enter a valid non-negative hourly rate.", "error")
    elif action == "verify_payment":
        db().execute("UPDATE users SET payment_status='paid',is_approved=1 WHERE id=?",(user_id,))
        db().execute("UPDATE payments SET status='paid' WHERE user_id=? AND payment_type IN ('activation','client_activation','manual_activation_receipt') AND status='pending'",(user_id,))
        flash("Activation payment marked as verified.", "success")
    elif action == "reject_payment":
        db().execute("UPDATE payments SET status='rejected' WHERE user_id=? AND payment_type IN ('activation','client_activation','manual_activation_receipt') AND status='pending'",(user_id,))
        flash("Payment submission marked rejected.", "success")
    db().commit()
    return redirect(url_for("admin_dashboard")+"#members")

@app.route("/admin/application/<int:app_id>", methods=["POST"])
@admin_required
def admin_application(app_id):
    application=db().execute("SELECT * FROM applications WHERE id=?",(app_id,)).fetchone()
    if not application: flash("Application not found.", "error"); return redirect(url_for("admin_dashboard"))
    action=request.form.get("action")
    if action=="forward":
        db().execute("UPDATE applications SET status='forwarded' WHERE id=?",(app_id,))
        flash("Application marked as forwarded to the client.", "success")
    elif action=="decline":
        db().execute("UPDATE applications SET status='declined' WHERE id=?",(app_id,))
        flash("Application declined.", "success")
    elif action=="accept":
        existing=db().execute("SELECT id FROM sessions WHERE application_id=?",(app_id,)).fetchone()
        if existing:
            flash("A tuition session already exists for this application.","error")
            return redirect(url_for("admin_dashboard")+"#applications")
        tutor=db().execute("SELECT id,email,full_name FROM users WHERE id=? AND role='tutor'",(application["tutor_id"],)).fetchone()
        client=db().execute("SELECT id,email,full_name,country FROM users WHERE id=? AND role='client'",(application["client_id"],)).fetchone()
        if not tutor or not client or not tutor["email"] or not client["email"]:
            flash("Both tutor and client must have email addresses before allocating the tutor.","error")
            return redirect(url_for("admin_dashboard")+"#applications")
        room="jamboclass-"+secrets.token_urlsafe(18).replace("-", "").replace("_", "")
        code=''.join(secrets.choice('0123456789') for _ in range(10))
        cur=db().execute("INSERT INTO sessions(tutor_id,client_id,application_id,status,created_at,room_name,session_code) VALUES(?,?,?,?,?,?,?) RETURNING id",
          (application["tutor_id"],application["client_id"],app_id,"proposed",datetime.now().isoformat(timespec="minutes"),room,code))
        sid=cur.fetchone()[0]
        country=client["country"] or "Not specified"
        subject="Acadexa: tutor allocation and lesson access code"
        body=("Your Acadexa tutor allocation has been reviewed and created.\n\n"
              f"Client name: {client['full_name']}\nClient country: {country}\nTutor name: {tutor['full_name']}\n"
              f"Lesson access code: {code}\n\n"
              "Both the tutor and client use this same 10-digit code in their own Acadexa Tuition Sessions area. "
              "The video room link is deliberately shown only inside the tuition session after the invitation emails have been sent. "
              "When entering, check the displayed tutor/client details before confirming. If the details do not match your arrangement, cancel and contact Acadexa Help Desk.\n\n"
              "If you leave the video room, return to Tuition Sessions and enter the same code again to rejoin.\n\nAcadexa")
        tutor_ok,tutor_info=send_email(tutor["email"],subject,"Hello "+tutor["full_name"]+",\n\n"+body)
        client_ok,client_info=send_email(client["email"],subject,"Hello "+client["full_name"]+",\n\n"+body)
        if tutor_ok and client_ok:
            db().execute("UPDATE applications SET status='accepted' WHERE id=?",(app_id,))
            db().execute("UPDATE sessions SET invitations_sent=1,email_sent_at=? WHERE id=?",(datetime.now().isoformat(timespec="seconds"),sid))
            db().commit()
            flash("Tutor allocated. Both invitation emails were sent; the code and room entry are now available in Tuition Sessions.","success")
        else:
            db().execute("UPDATE sessions SET invitations_sent=0 WHERE id=?",(sid,))
            db().commit()
            flash("Session record created, but one or both emails failed. The video link remains hidden. Check Brevo configuration, then use Retry invitation emails on this session.","error")
    db().commit()
    return redirect(url_for("admin_dashboard"))

@app.route("/admin/email/tutor-success/<int:tutor_id>", methods=["POST"])
@admin_required
def admin_email_tutor_success(tutor_id):
    tutor=db().execute("SELECT * FROM users WHERE id=? AND role='tutor'",(tutor_id,)).fetchone()
    if not tutor: flash("Tutor not found.","error")
    else:
        message=request.form.get("message", "Congratulations on your teaching success with Acadexa. Thank you for your dedication to your learner.").strip()
        ok,info=send_email(tutor["email"],"Acadexa: teaching success",f"Hello {tutor['full_name']},\n\n{message}\n\nThank you,\nAcadexa Admin")
        flash(info if ok else info,"success" if ok else "error")
    return redirect(url_for("admin_dashboard")+"#members")

def tutor_earned_summary(tutor_id, hourly_rate=0):
    """Return assignment earnings already billed to clients and available minutes (unused)."""
    total = db().execute("SELECT COALESCE(SUM(amount),0) FROM assignment_earnings WHERE worker_id=? AND status IN ('pending','available')", (tutor_id,)).fetchone()[0] or 0
    return round(float(total), 2), 0


@app.route("/admin/tutor-balances", methods=["GET", "POST"])
@admin_required
def admin_tutor_balances():
    if request.method == "POST":
        try:
            tutor_id = int(request.form.get("tutor_id", "0"))
            amount = float(request.form.get("amount", "0"))
            note = request.form.get("note", "").strip()
            tutor = db().execute("SELECT id,full_name,username FROM users WHERE id=? AND role='tutor'", (tutor_id,)).fetchone()
            if not tutor or not (amount > 0) or amount > 10000000:
                raise ValueError()
            admin_name = (session.get("admin_username") or session.get("admin_user") or "admin")
            db().execute("INSERT INTO tutor_balance_adjustments(tutor_id,amount,note,admin_username,created_at) VALUES(?,?,?,?,?)",
                         (tutor_id, round(amount, 2), note, str(admin_name), datetime.now().isoformat(timespec="minutes")))
            admin_audit("worker_balance_adjustment_added","worker",tutor_id,f"${amount:.2f}; {note}")
            db().commit()
            flash(f"Balance updated for {tutor['full_name']}. The amount is included in their earnings balance.", "success")
        except (ValueError, TypeError):
            flash("Choose a registered tutor and enter a valid positive amount.", "error")
        return redirect(url_for("admin_tutor_balances"))
    tutors = db().execute("SELECT id,full_name,username,email,phone,hourly_rate FROM users WHERE role='tutor' ORDER BY full_name").fetchall()
    rows=[]
    for tutor in tutors:
        earned, _earned_minutes = tutor_earned_summary(tutor['id'], tutor['hourly_rate'])
        cleared=db().execute("SELECT COALESCE(SUM(approved_amount),0) FROM assignment_earnings WHERE worker_id=? AND approved_amount>0",(tutor['id'],)).fetchone()[0] or 0
        pending_earnings=db().execute("SELECT COALESCE(SUM(amount-approved_amount),0) FROM assignment_earnings WHERE worker_id=? AND status='pending'",(tutor['id'],)).fetchone()[0] or 0
        credits=db().execute("SELECT COALESCE(SUM(amount),0) FROM tutor_balance_adjustments WHERE tutor_id=?",(tutor['id'],)).fetchone()[0] or 0
        paid=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status='paid'",(tutor['id'],)).fetchone()[0] or 0
        pending=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status IN ('processing','pending')",(tutor['id'],)).fetchone()[0] or 0
        rows.append({"tutor":tutor,"earned":float(earned)+float(credits),"pending_earnings":float(pending_earnings),"credits":float(credits),"paid":float(paid),"pending":float(pending),"available":max(0,float(cleared)+float(credits)-float(paid)-float(pending))})
    adjustments=db().execute("SELECT a.*,u.full_name AS tutor_name,u.username AS tutor_username FROM tutor_balance_adjustments a JOIN users u ON u.id=a.tutor_id ORDER BY a.id DESC LIMIT 200").fetchall()
    return render_template("admin_tutor_balances.html", balance_rows=rows, adjustments=adjustments)

@app.route("/admin/tutor-balance-adjustment/<int:adjustment_id>/delete", methods=["POST"])
@admin_required
def admin_delete_tutor_balance_adjustment(adjustment_id):
    adjustment = db().execute("SELECT id, tutor_id, amount FROM tutor_balance_adjustments WHERE id=?", (adjustment_id,)).fetchone()
    if not adjustment:
        flash("Balance addition was not found; no balance was changed.", "error")
    else:
        admin_audit("worker_balance_adjustment_deleted","worker",adjustment["tutor_id"],f"Adjustment #{adjustment_id}; ${float(adjustment['amount']):.2f}")
        db().execute("DELETE FROM tutor_balance_adjustments WHERE id=?", (adjustment_id,))
        db().commit()
        flash(f"Removed the ${float(adjustment['amount']):.2f} balance addition. The tutor's available balance has been recalculated.", "success")
    return redirect(url_for("admin_tutor_balances"))

@app.route("/admin/lesson-earnings/<int:record_id>/delete", methods=["POST"])
@admin_required
def admin_delete_lesson_earning(record_id):
    record = db().execute("SELECT id FROM lesson_earning_records WHERE id=?", (record_id,)).fetchone()
    if not record:
        flash("Lesson history record was not found.", "error")
    else:
        admin_audit("lesson_earning_record_deleted","lesson_earning",record_id,"Administrator deleted a lesson earnings record")
        db().execute("DELETE FROM lesson_earning_records WHERE id=?", (record_id,))
        db().commit()
        flash("Lesson history deleted. It is no longer shown in the tutor's lesson history or earnings calculation.", "success")
    return redirect(url_for("admin_lesson_earnings"))

@app.route("/admin/lesson-earnings", methods=["GET", "POST"])
@admin_required
def admin_lesson_earnings():
    if request.method == "POST":
        try:
            record_id = int(request.form.get("record_id", "0") or 0)
            tutor_id = int(request.form.get("tutor_id", "0"))
            client_id = int(request.form.get("client_id", "0"))
            lesson_date = request.form.get("lesson_date", "").strip()
            minutes = int(request.form.get("duration_minutes", "0"))
            rate = float(request.form.get("hourly_rate", "0"))
            note = request.form.get("note", "").strip()[:250]
            tutor = db().execute("SELECT id FROM users WHERE id=? AND role='tutor'", (tutor_id,)).fetchone()
            client = db().execute("SELECT id FROM users WHERE id=? AND role IN ('client','learner')", (client_id,)).fetchone()
            if not tutor or not client or not lesson_date or minutes <= 0 or rate < 0 or minutes > 1440:
                raise ValueError()
            # Round to the nearest whole hour: 30+ remaining minutes round up.
            hours = int((minutes + 30) // 60)
            amount = round(hours * rate, 2)
            now = datetime.now().isoformat(timespec="minutes")
            admin_name = str(session.get("admin_username") or session.get("admin_user") or "admin")
            if record_id:
                existing = db().execute("SELECT id FROM lesson_earning_records WHERE id=?", (record_id,)).fetchone()
                if not existing:
                    raise ValueError()
                db().execute("UPDATE lesson_earning_records SET tutor_id=?,client_id=?,lesson_date=?,duration_minutes=?,hours_taught=?,hourly_rate=?,amount=?,note=?,created_by=?,updated_at=? WHERE id=?",
                             (tutor_id, client_id, lesson_date, minutes, hours, rate, amount, note, admin_name, now, record_id))
                flash("Lesson record updated. The revised amount is reflected in the tutor's lesson earnings.", "success")
            else:
                db().execute("INSERT INTO lesson_earning_records(tutor_id,client_id,lesson_date,duration_minutes,hours_taught,hourly_rate,amount,note,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                             (tutor_id, client_id, lesson_date, minutes, hours, rate, amount, note, admin_name, now, now))
                flash("Lesson hours recorded and the calculated amount added to lesson earnings.", "success")
            db().commit()
        except (ValueError, TypeError):
            db().rollback()
            flash("Check the tutor, learner, lesson date, duration in minutes, and hourly rate.", "error")
        return redirect(url_for("admin_lesson_earnings"))
    tutors = db().execute("SELECT id,full_name,username,hourly_rate FROM users WHERE role='tutor' ORDER BY full_name").fetchall()
    clients = db().execute("SELECT id,full_name,username FROM users WHERE role IN ('client','learner') ORDER BY full_name").fetchall()
    records = db().execute("SELECT r.*,t.full_name AS tutor_name,t.username AS tutor_username,c.full_name AS client_name,c.username AS client_username FROM lesson_earning_records r JOIN users t ON t.id=r.tutor_id JOIN users c ON c.id=r.client_id ORDER BY r.lesson_date DESC,r.id DESC").fetchall()
    edit_id = request.args.get("edit", type=int)
    edit_record = db().execute("SELECT * FROM lesson_earning_records WHERE id=?", (edit_id,)).fetchone() if edit_id else None
    return render_template("admin_lesson_earnings.html", tutors=tutors, clients=clients, records=records, edit_record=edit_record)

@app.route("/earnings")
@login_required
@roles("tutor")
def earnings_page():
    return redirect(url_for("withdrawals"))


def get_bank_countries():
    """Return the ISO country-name list for bank destination selection."""
    try:
        import pycountry
        return sorted([country.name for country in pycountry.countries])
    except ImportError:
        return sorted(set(ENGLISH_SPEAKING_COUNTRIES + ["Kenya", "United States", "United Kingdom", "Canada", "Australia", "India", "Nigeria", "South Africa", "Germany", "France", "Japan", "China", "United Arab Emirates"]))


@app.route("/withdrawals", methods=["GET","POST"])
@login_required
@roles("tutor")
def withdrawals():
    user=current_user()
    # Kenya time, with fallback for Windows machines without zoneinfo data.
    try:
        nairobi_now = datetime.now(ZoneInfo("Africa/Nairobi"))
    except Exception:
        nairobi_now = datetime.utcnow() + timedelta(hours=3)
    window_settings = get_withdrawal_window_settings()
    try:
        current_minutes = nairobi_now.hour * 60 + nairobi_now.minute
        start_hour, start_minute = map(int, window_settings["start"].split(":"))
        end_hour, end_minute = map(int, window_settings["end"].split(":"))
        start_minutes = start_hour * 60 + start_minute
        end_minutes = end_hour * 60 + end_minute
        withdrawal_window_open = (window_settings["enabled"] and nairobi_now.weekday() in window_settings["days"] and start_minutes <= current_minutes < end_minutes)
    except Exception:
        withdrawal_window_open = nairobi_now.weekday() in (1, 4) and 14 <= nairobi_now.hour < 22
    day_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    schedule_days = ", ".join(day_names[d] for d in window_settings["days"]) or "no days selected"
    def display_time(value):
        return datetime.strptime(value, "%H:%M").strftime("%I:%M %p").lstrip("0")
    withdrawal_schedule_text = f"{schedule_days}, {display_time(window_settings['start'])}–{display_time(window_settings['end'])} East Africa Time" if window_settings["enabled"] else "Withdrawals are temporarily paused by Acadexa"
    if withdrawal_window_open:
        event_day=nairobi_now.strftime("%Y-%m-%d")
        create_worker_notification(user["id"],f"withdrawal-window-{event_day}","Withdrawal window is open",
            "Your cleared earnings are ready for withdrawal during the current withdrawal window.",url_for("withdrawals"))
        available_row=db().execute("""SELECT COALESCE(SUM(approved_amount),0) FROM assignment_earnings WHERE worker_id=? AND approved_amount>0""",(user["id"],)).fetchone()
        email_balance=float(available_row[0] or 0)
        send_email_once(f"withdrawal-window-{user['id']}-{event_day}",user["email"],
            "Acadexa: your withdrawal window is open",
            f"Hello {user['full_name']},\n\nYour withdrawal window is now open. Your cleared assignment earnings currently total ${email_balance:.2f} USD.\n\nVisit your Acadexa earnings page to initiate a withdrawal: {request.host_url.rstrip('/')}{url_for('withdrawals')}\n\nAcadexa")
    usd_kes_rate = float(os.environ.get("USD_KES_RATE", "130") or 130)
    if usd_kes_rate <= 0:
        usd_kes_rate = 130.0

    first_withdrawal_state=worker_first_withdrawal_state(user)
    if request.method == "POST" and not first_withdrawal_state["eligible"]:
        flash("Your first withdrawal becomes available after 10 complete days from registration. You can continue handling assignments and earning meanwhile.","warning")
        return redirect(url_for("withdrawals"))
    if request.method == "POST":
        action = request.form.get("action", "request_withdrawal")
        if action == "cancel_verification":
            withdrawal_id = request.form.get("withdrawal_id", type=int)
            cur = db().execute("DELETE FROM withdrawals WHERE id=? AND tutor_id=? AND status='awaiting_verification' AND verified_at IS NULL", (withdrawal_id, user["id"]))
            db().commit()
            if cur.rowcount == 1:
                flash("Withdrawal cancelled. No money was deducted and the request was removed.", "success")
            else:
                flash("This withdrawal can no longer be cancelled here. Contact support if it has already been verified.", "error")
            return redirect(url_for("withdrawals"))
        if action == "resend_code":
            withdrawal_id=request.form.get("withdrawal_id",type=int)
            item=db().execute("SELECT * FROM withdrawals WHERE id=? AND tutor_id=? AND status='awaiting_verification' FOR UPDATE",(withdrawal_id,user["id"])).fetchone()
            if not item:
                flash("Pending withdrawal verification was not found.","error")
            else:
                now_dt=datetime.now()
                blocked_raw=item["cashout_resend_blocked_until"] if "cashout_resend_blocked_until" in item.keys() else ""
                try:
                    blocked_until=datetime.fromisoformat(blocked_raw) if blocked_raw else None
                except (ValueError,TypeError):
                    blocked_until=None
                if blocked_until and now_dt < blocked_until:
                    remaining=max(1,int((blocked_until-now_dt).total_seconds()+0.999))
                    flash(f"Too many code requests. You can request another code in {remaining} seconds.","warning")
                else:
                    sent_at=datetime.fromisoformat(item["cashout_code_sent_at"]) if item["cashout_code_sent_at"] else datetime.min
                    wait=max(0,15-int((now_dt-sent_at).total_seconds()))
                    if wait:
                        flash(f"Please wait {wait} seconds before requesting another code.","error")
                    else:
                        resend_count=int(item["cashout_resend_count"] or 1) if "cashout_resend_count" in item.keys() else 1
                        if blocked_until and now_dt >= blocked_until:
                            resend_count=0
                        if resend_count >= 2:
                            lock_until=(now_dt+timedelta(minutes=10)).isoformat(timespec="seconds")
                            db().execute("UPDATE withdrawals SET cashout_code_hash='',cashout_code_expires='',cashout_resend_blocked_until=? WHERE id=? AND tutor_id=?",(lock_until,withdrawal_id,user["id"]))
                            db().commit()
                            flash("You have used the two allowed code requests. Please wait 10 minutes before requesting another code.","warning")
                        else:
                            code=f"{secrets.randbelow(10000):04d}"
                            now=now_dt.isoformat(timespec="seconds")
                            expires=(now_dt+timedelta(minutes=15)).isoformat(timespec="seconds")
                            ok,info=send_email(user["email"],"Acadexa: new withdrawal verification code",
                                f"Your new verification code for WD-{withdrawal_id} is {code}. It expires in 15 minutes. Your previous code is now invalid.")
                            if ok:
                                db().execute("UPDATE withdrawals SET cashout_code_hash=?,cashout_code_expires=?,cashout_code_sent_at=?,cashout_attempts=0,cashout_resend_count=?,cashout_resend_blocked_until='' WHERE id=?",
                                    (generate_password_hash(code),expires,now,resend_count+1,withdrawal_id))
                                db().commit()
                                flash("A new verification code has been sent. Your previous code is now invalid.","success")
                            else:
                                db().rollback()
                                flash("Brevo could not send the new code, so your previous code remains unchanged. " + info,"error")
            return redirect(url_for("withdrawals",verify=withdrawal_id))
        if action == "verify_code":
            withdrawal_id = request.form.get("withdrawal_id", type=int)
            code = (request.form.get("verification_code") or "").strip()
            item = db().execute("SELECT * FROM withdrawals WHERE id=? AND tutor_id=? AND status='awaiting_verification' FOR UPDATE", (withdrawal_id, user["id"])).fetchone()
            if not item:
                flash("Pending withdrawal request not found.", "error")
            elif item["verified_at"]:
                flash("This withdrawal request has already been verified.", "success")
            elif not item["cashout_code_expires"] or datetime.fromisoformat(item["cashout_code_expires"]) <= datetime.now():
                flash("That verification code has expired. Request a new code.", "error")
            elif int(item["cashout_attempts"] or 0) >= 5:
                flash("Too many incorrect attempts. Request a new verification code.", "error")
            elif not item["cashout_code_hash"] or not check_password_hash(item["cashout_code_hash"], code):
                db().execute("UPDATE withdrawals SET cashout_attempts=cashout_attempts+1 WHERE id=?",(withdrawal_id,))
                db().commit()
                flash("Incorrect verification code. Check the 4-digit code in your email.", "error")
            else:
                verified_at = datetime.now().isoformat(timespec="minutes")
                cooldown_until = (datetime.now() + timedelta(minutes=10)).isoformat(timespec="minutes")
                db().execute("UPDATE withdrawals SET status='processing',verified_at=?,cooldown_until=?,cashout_code_hash='',cashout_attempts=0 WHERE id=?", (verified_at, cooldown_until, withdrawal_id))
                db().commit()
                create_worker_notification(user["id"],f"withdrawal-verified-{withdrawal_id}","Withdrawal verified and processing",
                    f"Your ${float(item['amount']):.2f} withdrawal request is verified and being processed.",url_for("withdrawals"))
                flash("Withdrawal request verified and submitted to Acadexa. You can request another withdrawal in 10 minutes.", "success")
                return redirect(url_for("withdrawals", verified=withdrawal_id))
            return redirect(url_for("withdrawals", verify=withdrawal_id))

        payment_method=(request.form.get("payment_method") or "Safaricom").strip()
        if payment_method not in ("Safaricom", "Airtel", "Bank"):
            flash("Choose Safaricom, Airtel or Bank as your payout method.","error")
            return redirect(url_for("withdrawals"))
        if payment_method in ("Safaricom","Airtel"):
            mobile=(request.form.get("payment_phone") or "").strip().replace(" ","").replace("-","")
            if not re.fullmatch(r"\d{10}",mobile):
                flash(f"Enter exactly 10 digits for your {payment_method} number.","error")
                return redirect(url_for("withdrawals"))
            details=f"{payment_method} · {mobile}"
            saved_details=mobile
        else:
            bank_name=(request.form.get("bank_name") or "").strip()
            bank_country=(request.form.get("bank_country") or "").strip()
            bank_bic=(request.form.get("bank_bic") or "").strip().upper()[:11]
            account_name=(request.form.get("account_name") or "").strip()
            account_number=(request.form.get("account_number") or "").strip().replace(" ","")
            if not bank_name or not bank_country or not account_name or not re.fullmatch(r"[A-Za-z0-9-]{5,34}",account_number) or (bank_bic and not re.fullmatch(r"[A-Z0-9]{8}([A-Z0-9]{3})?",bank_bic)):
                flash("Enter the bank name, account holder and a valid 5–34 character account number.","error")
                return redirect(url_for("withdrawals"))
            details=f"Bank · {bank_name} · {bank_country} · {account_name} · Account {account_number}" + (f" · SWIFT/BIC {bank_bic}" if bank_bic else "")
            saved_details=json.dumps({"bank_name":bank_name,"bank_country":bank_country,"bank_bic":bank_bic,"account_name":account_name,"account_number":account_number})
        if action == "save_payout_details":
            db().execute("UPDATE users SET payout_method=?,payout_details=?,phone=CASE WHEN ? IN ('Safaricom','Airtel') THEN ? ELSE phone END WHERE id=?",
                (payment_method,saved_details,payment_method,saved_details if payment_method in ("Safaricom", "Airtel") else (user["phone"] or ""),user["id"]))
            db().commit()
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return jsonify({"ok": True, "message": "Payout details saved. You can continue your withdrawal.",
                                "payment_method": payment_method,
                                "payment_phone": mobile if payment_method in ("Safaricom", "Airtel") else "", "bank_name": bank_name if payment_method=="Bank" else "", "bank_country": bank_country if payment_method=="Bank" else ""})
            flash("Your payout details have been saved to your account.","success")
            return redirect(url_for("withdrawals"))
        if action != "request_withdrawal":
            flash("Invalid withdrawal action.","error")
            return redirect(url_for("withdrawals"))
        if not withdrawal_window_open:
            flash("The withdrawal window is currently closed. You can prepare your payout details, but submit a withdrawal during the published schedule.", "error")
            return redirect(url_for("withdrawals"))
        db().execute("UPDATE users SET payout_method=?,payout_details=?,phone=CASE WHEN ? IN ('Safaricom','Airtel') THEN ? ELSE phone END WHERE id=?",
            (payment_method,saved_details,payment_method,saved_details,user["id"]))
        db().commit()
        db().execute("SELECT id FROM users WHERE id=? FOR UPDATE",(user["id"],)).fetchone()
        latest_verified = db().execute("SELECT cooldown_until FROM withdrawals WHERE tutor_id=? AND verified_at IS NOT NULL ORDER BY id DESC LIMIT 1", (user["id"],)).fetchone()
        if latest_verified and latest_verified["cooldown_until"]:
            try:
                cooldown_dt = datetime.fromisoformat(latest_verified["cooldown_until"])
                if datetime.now() < cooldown_dt:
                    remaining = max(1, int((cooldown_dt-datetime.now()).total_seconds()+59)//60)
                    flash(f"Please wait about {remaining} more minute(s) before requesting another withdrawal.", "error")
                    return redirect(url_for("withdrawals"))
            except (ValueError, TypeError):
                pass
        # Allow requests to be submitted at any time; the admin can process them
        # according to the configured payout schedule. Email verification is still required.
        withdrawal_id = None
        try:
            amount=float(request.form.get("amount", "0"))
            earned = db().execute("SELECT COALESCE(SUM(approved_amount),0) FROM assignment_earnings WHERE worker_id=? AND approved_amount>0",(user["id"],)).fetchone()[0] or 0
            credits=db().execute("SELECT COALESCE(SUM(amount),0) FROM tutor_balance_adjustments WHERE tutor_id=?",(user["id"],)).fetchone()[0] or 0
            earned = float(earned) + float(credits)
            paid=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status='paid'",(user["id"],)).fetchone()[0] or 0
            pending=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status IN ('processing','pending')",(user["id"],)).fetchone()[0] or 0
            available=max(0,float(earned)-float(paid)-float(pending))
            if amount < 5:
                flash("The minimum withdrawal amount is $5.00 USD.", "error")
                return redirect(url_for("withdrawals"))
            if amount>available:
                raise ValueError()
            code = f"{secrets.randbelow(10000):04d}"
            expires = (datetime.now() + timedelta(minutes=15)).isoformat(timespec="minutes")
            now = datetime.now().isoformat(timespec="seconds")
            withdrawal_id = None
            ok = False
            try:
                request_reference = generate_withdrawal_request_reference()
                cur = db().execute("INSERT INTO withdrawals(tutor_id,amount,hours_claimed,payment_details,created_at,status,cashout_code_hash,cashout_code_expires,cashout_code_sent_at,kes_amount,exchange_rate,payment_method,cashout_resend_count,cashout_resend_blocked_until,request_reference) VALUES(?,?,?,?,?,'awaiting_verification',?,?,?,?,?,?,1,'',?) RETURNING id",
                    (user["id"],amount,0,details,now,generate_password_hash(code),expires,now,round(amount*usd_kes_rate,2),usd_kes_rate,payment_method,request_reference))
                withdrawal_id = cur.fetchone()[0]
                subject = "Acadexa: withdrawal request received — verification code"
                body = (f"Hello {user['full_name']},\n\nWe have received your withdrawal request. Your verification code is below. Enter it on Acadexa to complete the request.\n\nAmount requested: ${amount:.2f} USD\nEstimated equivalent: KSh {amount*usd_kes_rate:,.2f} (using USD/KES rate {usd_kes_rate:,.2f})\nPayment method: {payment_method}\nPayout details: {details}\nRequest reference: {request_reference}\n\nYour 4-digit code to verify this cash-out request is: {code}\nThis code expires in 15 minutes. Enter it on your Acadexa My Earnings & Withdrawals page. Never share this code with anyone. Verification does not mean payment has already been sent; the Acadexa will review and process the request.\n\nThank you for using Acadexa.")
                ok, info = send_email(user["email"], subject, body)
                if ok:
                    # The unverified row is committed only after Brevo accepts
                    # the verification message. It is excluded from balance
                    # reservations and the admin queue until verified.
                    db().commit()
                    flash("Verification email sent. Enter the 4-digit code to submit your withdrawal for Acadexa processing.", "success")
                else:
                    db().rollback()
                    withdrawal_id = None
                    flash("Withdrawal was not created because the verification email failed. Your balance is unchanged and the admin cannot see this request. " + info,"error")
            except Exception:
                db().rollback()
                withdrawal_id = None
                app.logger.exception("Could not create withdrawal request for worker id=%s", user["id"])
                flash("The withdrawal request could not be created. Your balance has not been reserved. Please try again.","error")
        except ValueError:
            flash("Enter a valid amount within your available earnings balance.", "error")
        return redirect(url_for("withdrawals", verify=withdrawal_id) if withdrawal_id else url_for("withdrawals"))

    earned = db().execute("SELECT COALESCE(SUM(approved_amount),0) FROM assignment_earnings WHERE worker_id=? AND approved_amount>0",(user["id"],)).fetchone()[0] or 0
    credits=db().execute("SELECT COALESCE(SUM(amount),0) FROM tutor_balance_adjustments WHERE tutor_id=?",(user["id"],)).fetchone()[0] or 0
    earned = float(earned) + float(credits)
    paid=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status='paid'",(user["id"],)).fetchone()[0] or 0
    pending=db().execute("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE tutor_id=? AND status IN ('processing','pending')",(user["id"],)).fetchone()[0] or 0
    pending_earnings=db().execute("SELECT COALESCE(SUM(amount-approved_amount),0) FROM assignment_earnings WHERE worker_id=? AND status='pending'",(user["id"],)).fetchone()[0] or 0
    requests=db().execute("SELECT * FROM withdrawals WHERE tutor_id=? ORDER BY id DESC",(user["id"],)).fetchall()
    verify_id = request.args.get("verify", type=int)
    verify_request = db().execute("SELECT * FROM withdrawals WHERE id=? AND tutor_id=? AND status='awaiting_verification'", (verify_id, user["id"])).fetchone() if verify_id else None
    lesson_records = db().execute("""SELECT c.id,c.submitted_at AS lesson_date,c.status,a.client_name,a.title,a.country,a.education_level,a.subject,a.worker_price AS amount,
        e.status AS earning_status,e.id AS earning_id,e.approved_amount AS approved_amount,
        (SELECT COALESCE(SUM(wa.amount),0) FROM withdrawal_earning_allocations wa WHERE wa.earning_id=e.id) AS paid_amount FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id
        LEFT JOIN assignment_earnings e ON e.assignment_id=a.id AND e.worker_id=c.worker_id
        WHERE c.worker_id=? AND c.status IN ('submitted','completed','billed') ORDER BY c.id DESC""", (user['id'],)).fetchall()
    payout_profile={"bank_name":"","bank_country":"Kenya","bank_bic":"","account_name":"","account_number":""}
    try:
        if user["payout_method"] == "Bank" and user["payout_details"]:
            payout_profile.update(json.loads(user["payout_details"]))
    except Exception:
        pass
    # Display saved Kenyan mobile numbers consistently as 07xxxxxxxx (10 digits),
    # even if an older record was stored as 2547xxxxxxxx or with a method label.
    raw_saved_mobile = user["payout_details"] if user["payout_method"] in ("Safaricom", "Airtel") and user["payout_details"] else (user["phone"] or "")
    saved_digits = re.sub(r"\D", "", str(raw_saved_mobile))
    if saved_digits.startswith("254") and len(saved_digits) == 12:
        saved_digits = "0" + saved_digits[3:]
    elif len(saved_digits) == 9 and saved_digits.startswith("7"):
        saved_digits = "0" + saved_digits
    payout_mobile_number = saved_digits if len(saved_digits) == 10 else ""
    return render_template("withdrawals.html",user=user,earned=earned,paid=paid,pending=pending,pending_earnings=pending_earnings,available=max(0,earned-paid-pending),credits=0,hours=0,lesson_records=lesson_records,requests=requests,verify_request=verify_request,withdrawal_window_open=withdrawal_window_open,nairobi_now=nairobi_now,usd_kes_rate=usd_kes_rate,withdrawal_schedule_text=withdrawal_schedule_text,first_withdrawal_state=first_withdrawal_state,payout_profile=payout_profile,payout_mobile_number=payout_mobile_number,bank_countries=get_bank_countries())

@app.route("/admin/withdrawals/mark-paid-bulk", methods=["POST"])
@admin_required
def admin_bulk_mark_withdrawals_paid():
    ids=sorted({int(x) for x in request.form.getlist("withdrawal_ids") if str(x).isdigit()})
    if not ids:
        flash("Select at least one verified withdrawal to mark paid.","warning")
        return redirect(url_for("admin_dashboard")+"#withdrawals")
    prepared=[]; seen_refs=set()
    for wid in ids:
        ref=(request.form.get(f"payout_reference_{wid}") or "").strip()[:191]
        if not ref:
            flash(f"Enter the actual transfer reference for WD-{wid}. No selected requests were changed.","error")
            return redirect(url_for("admin_dashboard")+"#withdrawals")
        if ref.lower() in seen_refs or db().execute("SELECT id FROM withdrawals WHERE lower(payout_reference)=lower(?) AND status='paid' LIMIT 1",(ref,)).fetchone():
            flash(f"Transfer reference {ref} is duplicated or already used. No selected requests were changed.","error")
            return redirect(url_for("admin_dashboard")+"#withdrawals")
        seen_refs.add(ref.lower()); prepared.append((wid,ref))
    now=datetime.now().isoformat(timespec="minutes"); paid_items=[]; skipped=0
    try:
        for wid,ref in prepared:
            item=db().execute("SELECT w.*,u.email,u.full_name,u.phone FROM withdrawals w JOIN users u ON u.id=w.tutor_id WHERE w.id=? FOR UPDATE",(wid,)).fetchone()
            if not item or str(item["status"] or "").strip().lower() not in ("pending","processing") or not item["verified_at"]:
                skipped+=1; continue
            cur=db().execute("UPDATE withdrawals SET status='paid',processed_at=?,payout_reference=?,admin_note=? WHERE id=? AND LOWER(TRIM(status)) IN ('pending','processing') AND COALESCE(verified_at,'')!=''",
                (now,ref,(request.form.get(f"admin_note_{wid}") or "Bulk marked paid after transfer confirmation.").strip()[:500],wid))
            if cur.rowcount==1:
                allocate_paid_withdrawal(wid,item["tutor_id"],item["amount"])
                admin_audit("withdrawal_paid","withdrawal",wid,f"Bulk payout confirmed; reference {ref}")
                paid_items.append((item,ref))
            else: skipped+=1
        db().commit()
    except Exception:
        db().rollback(); app.logger.exception("Bulk withdrawal paid action failed")
        flash("Bulk mark-paid failed and was rolled back. No selected withdrawal was changed.","error")
        return redirect(url_for("admin_dashboard")+"#withdrawals")
    sent=mail_failed=0
    for item,ref in paid_items:
        rate=float(item["exchange_rate"] or os.environ.get("USD_KES_RATE","130")); kes=float(item["kes_amount"] or (float(item["amount"])*rate))
        body=(f"Hello {item['full_name']},\n\nYour withdrawal request WD-{item['id']} has been marked as PAID by Acadexa after the transfer was confirmed.\n\n"
              f"Amount: ${float(item['amount']):.2f} USD\nEstimated equivalent: KSh {kes:,.2f}\nPayout destination: {item['payment_details'] or item['phone'] or 'Not provided'}\n"
              f"Processed on: {now}\nPayout reference: {ref}\n\nIf the funds have not arrived, contact Acadexa support and quote WD-{item['id']}.\n\nAcadexa Team")
        ok,info=send_email(item["email"],"Acadexa: withdrawal paid — transfer confirmed",body)
        if ok: sent+=1
        else: mail_failed+=1
        create_worker_notification(item["tutor_id"],f"withdrawal-paid-{item['id']}","Withdrawal completed",f"Your withdrawal of ${float(item['amount']):.2f} has been marked paid. Reference: {ref}.",url_for("withdrawals"))
    flash(f"Bulk payout result: {len(paid_items)} marked paid, {skipped} skipped; {sent} worker emails sent and {mail_failed} email failures. Only requests with individual transfer references were marked paid.","success" if not mail_failed and not skipped else "warning")
    return redirect(url_for("admin_dashboard")+"#withdrawals")


@app.route("/admin/withdrawal/<int:withdrawal_id>", methods=["POST"])
@admin_required
def admin_withdrawal(withdrawal_id):
    item=db().execute("SELECT w.*,u.email,u.full_name,u.phone FROM withdrawals w JOIN users u ON u.id=w.tutor_id WHERE w.id=?",(withdrawal_id,)).fetchone()
    if not item: flash("Withdrawal request not found.","error"); return redirect(url_for("admin_dashboard"))
    action=request.form.get("action")
    if action=="paid":
        if (item["status"] or "").strip().lower() not in ("pending","processing") or not item["verified_at"]:
            flash("Only a code-verified pending withdrawal can be marked paid. This request may already have been processed.", "error")
            return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
        payout_reference=(request.form.get("payout_reference") or "").strip()[:191]
        if not payout_reference:
            flash("Enter the individual M-Pesa / bank payout reference after confirming the transfer was sent.","error")
            return redirect(url_for("admin_dashboard")+"#withdrawals")
        duplicate_ref=db().execute("SELECT id FROM withdrawals WHERE lower(payout_reference)=lower(?) AND status='paid' AND id<>? LIMIT 1",(payout_reference,withdrawal_id)).fetchone()
        if duplicate_ref:
            flash("That transfer reference is already recorded against another paid withdrawal. Use the correct unique reference.","error")
            return redirect(url_for("admin_dashboard")+"#withdrawals")
        processed_at = datetime.now().isoformat(timespec="minutes")
        cur = db().execute("UPDATE withdrawals SET status='paid',processed_at=?,admin_note=?,payout_reference=? WHERE id=? AND LOWER(TRIM(status)) IN ('pending','processing') AND COALESCE(verified_at,'')!=''",(processed_at,request.form.get("admin_note", "").strip(),payout_reference,withdrawal_id))
        if cur.rowcount == 1:
            allocate_paid_withdrawal(withdrawal_id,item["tutor_id"],item["amount"])
            admin_audit("withdrawal_paid","withdrawal",withdrawal_id,f"Payout reference {payout_reference}; {request.form.get('admin_note','')}")
        db().commit()
        if cur.rowcount != 1:
            flash("This withdrawal was already processed or is no longer pending.", "error")
            return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
        rate = float(item["exchange_rate"] or os.environ.get("USD_KES_RATE", "130"))
        kes_amount = float(item["kes_amount"] or (float(item["amount"])*rate))
        body=(f"Hello {item['full_name']},\n\nYour withdrawal request WD-{withdrawal_id} has been marked as PAID by Acadexa after the transfer was confirmed.\n\nAmount: ${item['amount']:.2f} USD\nEstimated equivalent: KSh {kes_amount:,.2f}\nPayout destination: {item['payment_details'] or item['phone'] or 'not provided'}\nProcessed on: {processed_at}\nTransfer reference: {payout_reference}\n\nIf the funds have not arrived in your selected account, contact Acadexa support and quote WD-{withdrawal_id}.\n\nThank you for your work with Acadexa.")
        ok,info=send_email(item["email"],"Acadexa: withdrawal paid — transfer confirmed",body)
        create_worker_notification(item["tutor_id"],f"withdrawal-paid-{withdrawal_id}","Withdrawal completed",
            f"Your withdrawal of ${float(item['amount']):.2f} has been marked as paid.",url_for("withdrawals"))
        flash("Withdrawal marked paid. "+info,"success" if ok else "error")
    elif action=="failed":
        if (item["status"] or "").strip().lower() not in ("pending","processing") or not item["verified_at"]:
            flash("Only a code-verified pending or processing payout can be marked failed.","error")
            return redirect(url_for("admin_dashboard")+"#withdrawals")
        reason=(request.form.get("admin_note") or "").strip()[:500]
        if not reason:
            flash("Enter the payout failure reason before marking it failed.","error")
            return redirect(url_for("admin_dashboard")+"#withdrawals")
        payout_reference=(request.form.get("payout_reference") or "").strip()[:191]
        failed_at=datetime.now().isoformat(timespec="minutes")
        cur=db().execute("UPDATE withdrawals SET status='failed',admin_note=?,processed_at=?,payout_reference=? WHERE id=? AND LOWER(TRIM(status)) IN ('pending','processing') AND COALESCE(verified_at,'')!=''",(reason,failed_at,payout_reference,withdrawal_id))
        if cur.rowcount==1:
            admin_audit("withdrawal_payout_failed","withdrawal",withdrawal_id,f"{reason}; payout reference={payout_reference}")
        db().commit()
        if cur.rowcount!=1:
            flash("This withdrawal was already processed or is no longer pending.","error")
            return redirect(url_for("admin_dashboard")+"#withdrawals")
        body=(f"Hello {item['full_name']},\n\nYour withdrawal request WD-{withdrawal_id} for ${float(item['amount']):.2f} USD could not be paid. The amount has been released back to your available balance.\n\nReason: {reason}\nPayout reference: {payout_reference or 'Not supplied'}\n\nYou may request another payout during the next eligible withdrawal window.\n\nAcadexa")
        ok,info=send_email(item["email"],"Acadexa: withdrawal payout failed",body)
        create_worker_notification(item["tutor_id"],f"withdrawal-failed-{withdrawal_id}","Withdrawal payout failed",f"Your withdrawal WD-{withdrawal_id} could not be paid. The amount has been returned to your available balance. Reason: {reason}",url_for("withdrawals"))
        flash("Payout marked failed; worker balance was released. "+info,"warning" if ok else "error")
    elif action=="reject":
        if (item["status"] or "").strip().lower() not in ("pending","processing") or not item["verified_at"]:
            flash("Only a code-verified pending withdrawal can be declined. This request may already have been processed.", "error")
            return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
        note = request.form.get("admin_note", "").strip()
        processed_at = datetime.now().isoformat(timespec="minutes")
        cur = db().execute("UPDATE withdrawals SET status='rejected',admin_note=?,processed_at=? WHERE id=? AND LOWER(TRIM(status)) IN ('pending','processing') AND COALESCE(verified_at,'')!=''",(note,processed_at,withdrawal_id))
        if cur.rowcount == 1: admin_audit("withdrawal_rejected","withdrawal",withdrawal_id,note)
        db().commit()
        if cur.rowcount != 1:
            flash("This withdrawal was already processed or is no longer pending.", "error")
            return redirect(url_for("admin_dashboard")+"#pending-withdrawals")
        body = (f"Hello {item['full_name']},\n\nYour withdrawal request WD-{withdrawal_id} for ${float(item['amount']):.2f} USD has been declined by Acadexa.\n\nAcadexa note: {note or 'No additional reason was provided.'}\n\nThe amount has not been paid. If you need clarification, please contact Acadexa support.\n\nThank you.")
        ok, info = send_email(item["email"], "Acadexa: withdrawal request declined", body)
        flash("Withdrawal declined. Tutor notification: " + info, "success" if ok else "error")
    return redirect(url_for("admin_dashboard")+"#pending-withdrawals")

@app.route("/session/<int:session_id>/room", methods=["GET", "POST"])
@login_required
def session_room(session_id):
    user=current_user()
    item=db().execute("SELECT s.*,t.full_name AS tutor_name,t.country AS tutor_country,t.username AS tutor_username,c.full_name AS client_name,c.country AS client_country,c.username AS client_username FROM sessions s JOIN users t ON t.id=s.tutor_id JOIN users c ON c.id=s.client_id WHERE s.id=? AND (s.tutor_id=? OR s.client_id=?)",(session_id,user["id"],user["id"])).fetchone()
    if not item:
        flash("Lesson room not found or you are not assigned to it.","error")
        return redirect(url_for("messages"))
    if item["status"] in ("cancelled", "completed"):
        flash("This tuition session is not currently open for video lessons.","error")
        return redirect(url_for("tutor_dashboard" if user["role"]=="tutor" else "client_dashboard"))
    if not item["invitations_sent"]:
        flash("The lesson room is locked until the tutor and client invitation emails have both been sent successfully.","error")
        return redirect(url_for("tutor_dashboard" if user["role"]=="tutor" else "client_dashboard"))
    room_key=f"room_verified_{session_id}"
    verified=session.get(room_key,False)
    joined=session.get(f"room_joined_{session_id}",False)
    if request.method=="POST":
        action=request.form.get("action")
        if action=="cancel":
            session.pop(room_key,None); session.pop(f"room_joined_{session_id}",None)
            flash("Room entry cancelled. No video was started.","info")
            return redirect(url_for("tutor_dashboard" if user["role"]=="tutor" else "client_dashboard"))
        if action=="verify":
            code=''.join(ch for ch in request.form.get("code","") if ch.isdigit())
            if not secrets.compare_digest(code, str(item["session_code"] or "")) or len(code)!=10:
                flash("That 10-digit code is incorrect. Check the code from your allocation email.","error")
            else:
                session[room_key]=True
                verified=True
        elif action=="accept_room" and verified:
            session[f"room_joined_{session_id}"]=True
            joined=True
            now=datetime.now().isoformat(timespec="seconds")
            if user["id"]==item["tutor_id"]:
                db().execute("UPDATE sessions SET tutor_last_seen=?,actual_start=CASE WHEN actual_start='' THEN ? ELSE actual_start END WHERE id=?",(now,now,session_id))
            else:
                db().execute("UPDATE sessions SET client_last_seen=?,actual_start=CASE WHEN actual_start='' THEN ? ELSE actual_start END WHERE id=?",(now,now,session_id))
            db().commit()
        elif action=="leave":
            session.pop(f"room_joined_{session_id}",None)
            joined=False
    item=db().execute("SELECT s.*,t.full_name AS tutor_name,t.country AS tutor_country,t.username AS tutor_username,c.full_name AS client_name,c.country AS client_country,c.username AS client_username FROM sessions s JOIN users t ON t.id=s.tutor_id JOIN users c ON c.id=s.client_id WHERE s.id=?",(session_id,)).fetchone()
    now=datetime.now()
    def is_recent(value):
        try: return bool(value) and (now-datetime.fromisoformat(value)).total_seconds() < 45
        except (ValueError,TypeError): return False
    tutor_present=is_recent(item["tutor_last_seen"])
    client_present=is_recent(item["client_last_seen"])
    room="https://meet.jit.si/"+(item["room_name"] or f"jamboclass-session-{session_id}")
    return render_template("session_room.html",lesson=item,room_url=room,verified=verified,joined=joined,tutor_present=tutor_present,client_present=client_present,current_role=user["role"])

@app.route("/session/<int:session_id>/heartbeat", methods=["POST"])
@login_required
def session_heartbeat(session_id):
    user=current_user()
    if not session.get(f"room_joined_{session_id}"):
        return jsonify({"ok":False,"error":"Not in room"}),403
    item=db().execute("SELECT id,tutor_id,client_id FROM sessions WHERE id=? AND (tutor_id=? OR client_id=?) AND invitations_sent=1",(session_id,user["id"],user["id"])).fetchone()
    if not item: return jsonify({"ok":False}),404
    now_dt=datetime.now(); now=now_dt.isoformat(timespec="seconds")
    col="tutor_last_seen" if user["id"]==item["tutor_id"] else "client_last_seen"
    db().execute(f"UPDATE sessions SET {col}=? WHERE id=?",(now,session_id))
    fresh=db().execute("SELECT tutor_last_seen,client_last_seen,room_started_at,tracked_minutes FROM sessions WHERE id=?",(session_id,)).fetchone()
    def recent_presence(v):
        try: return bool(v) and (now_dt-datetime.fromisoformat(v)).total_seconds()<45
        except (ValueError,TypeError): return False
    both=recent_presence(fresh["tutor_last_seen"]) and recent_presence(fresh["client_last_seen"])
    segment=fresh["room_started_at"] or ""
    if both and not segment:
        db().execute("UPDATE sessions SET room_started_at=? WHERE id=?",(now,session_id))
    elif not both and segment:
        try: minutes=max(0,int((now_dt-datetime.fromisoformat(segment)).total_seconds()/60))
        except ValueError: minutes=0
        db().execute("UPDATE sessions SET tracked_minutes=tracked_minutes+?,room_started_at='' WHERE id=?",(minutes,session_id))
    db().commit()
    latest=db().execute("SELECT tutor_last_seen,client_last_seen,tracked_minutes,room_started_at FROM sessions WHERE id=?",(session_id,)).fetchone()
    return jsonify({"ok":True,"at":now,"tutor_present":recent_presence(latest["tutor_last_seen"]),"client_present":recent_presence(latest["client_last_seen"]),"tracked_minutes":latest["tracked_minutes"],"both_present":both})

@app.route("/session/<int:session_id>/leave", methods=["POST"])
@login_required
def session_leave(session_id):
    user=current_user()
    item=db().execute("SELECT * FROM sessions WHERE id=? AND (tutor_id=? OR client_id=?)",(session_id,user["id"],user["id"])).fetchone()
    if not item: return jsonify({"ok":False}),404
    session.pop(f"room_joined_{session_id}",None)
    # Do not end the lesson timer when a participant temporarily disconnects.
    return jsonify({"ok":True,"message":"You can re-enter Tuition Sessions and use the same code to rejoin."})

@app.route("/admin/active-lessons")
@admin_required
def admin_active_lessons():
    rows=db().execute("""SELECT s.*,t.full_name AS tutor_name,t.email AS tutor_email,t.phone AS tutor_phone,
      c.full_name AS client_name,c.email AS client_email,c.phone AS client_phone,c.country AS client_country
      FROM sessions s JOIN users t ON t.id=s.tutor_id JOIN users c ON c.id=s.client_id
      WHERE s.invitations_sent=1 AND s.status IN ('proposed','active') ORDER BY s.id DESC""").fetchall()
    now=datetime.now()
    lessons=[]
    for row in rows:
        d=dict(row)
        def recent(v):
            try: return bool(v) and (now-datetime.fromisoformat(v)).total_seconds()<45
            except (ValueError,TypeError): return False
        d['tutor_present']=recent(row['tutor_last_seen'])
        d['client_present']=recent(row['client_last_seen'])
        d['any_present']=d['tutor_present'] or d['client_present']
        d['waiting_for']='Client' if d['tutor_present'] and not d['client_present'] else ('Tutor' if d['client_present'] and not d['tutor_present'] else ('Both participants' if not d['any_present'] else 'Nobody — both present'))
        lessons.append(d)
    return render_template('admin_active_lessons.html',lessons=lessons)

@app.route("/admin/session/<int:session_id>/retry-invitations", methods=["POST"])
@admin_required
def admin_retry_session_invitations(session_id):
    row=db().execute("SELECT s.*,t.email AS tutor_email,t.full_name AS tutor_name,c.email AS client_email,c.full_name AS client_name,c.country AS client_country FROM sessions s JOIN users t ON t.id=s.tutor_id JOIN users c ON c.id=s.client_id WHERE s.id=?",(session_id,)).fetchone()
    if not row: flash("Session not found.","error"); return redirect(url_for("admin_dashboard")+"#sessions")
    code=row["session_code"] or ''.join(secrets.choice('0123456789') for _ in range(10))
    if not row["session_code"]:
        db().execute("UPDATE sessions SET session_code=? WHERE id=?",(code,session_id)); db().commit()
    body=(f"Tutor allocation details\nClient name: {row['client_name']}\nClient country: {row['client_country'] or 'Not specified'}\nTutor name: {row['tutor_name']}\nLesson access code: {code}\n\nUse this same 10-digit code in your Tuition Sessions area. Verify the displayed participant details before accepting room entry. The video link appears only inside Tuition Sessions after both emails have been sent.\n\nAcadexa")
    a,ai=send_email(row['tutor_email'],"Acadexa: tutor allocation and lesson access code","Hello "+row['tutor_name']+",\n\n"+body)
    b,bi=send_email(row['client_email'],"Acadexa: tutor allocation and lesson access code","Hello "+row['client_name']+",\n\n"+body)
    if a and b:
        db().execute("UPDATE sessions SET invitations_sent=1,email_sent_at=? WHERE id=?",(datetime.now().isoformat(timespec="seconds"),session_id))
        if row["application_id"]: db().execute("UPDATE applications SET status='accepted' WHERE id=?",(row["application_id"],))
        db().commit()
        flash("Both invitation emails sent. Tuition session room entry is unlocked.","success")
    else: flash("Invitation email retry failed: tutor: "+ai+"; client: "+bi,"error")
    return redirect(url_for("admin_dashboard")+"#sessions")

@app.route("/admin/session/<int:session_id>", methods=["POST"])
@admin_required
def admin_session(session_id):
    s=db().execute("SELECT * FROM sessions WHERE id=?",(session_id,)).fetchone()
    if not s: flash("Session not found.", "error"); return redirect(url_for("admin_dashboard"))
    action=request.form.get("action")
    if action=="start":
        start=datetime.now().date(); end=start+timedelta(days=30)
        hours=float(request.form.get("hours","0") or 0)
        amount=float(request.form.get("amount","0") or 0)
        if hours < 0 or amount < 0:
            flash("Hours and amount cannot be negative.", "error")
        else:
            db().execute("UPDATE sessions SET status='active',start_date=?,end_date=?,agreed_hours=?,amount_due=? WHERE id=?",
                         (start.isoformat(),end.isoformat(),hours,amount,session_id))
            flash("Tuition period started. Tutor is locked to this client until the period ends or it is cancelled.", "success")
    elif action=="complete":
        db().execute("UPDATE sessions SET status='completed' WHERE id=?",(session_id,))
        flash("Tuition period marked completed.", "success")
    elif action=="cancel":
        reason=request.form.get("reason","").strip()
        refund=float(request.form.get("refund","0") or 0)
        if not reason:
            flash("A cancellation reason is required.", "error")
        elif refund < 0:
            flash("Refund cannot be negative.", "error")
        else:
            db().execute("UPDATE sessions SET status='cancelled',cancellation_reason=?,refund_amount=? WHERE id=?",(reason,refund,session_id))
            flash("Session cancelled and refund balance recorded. Ensure the tutor is paid before issuing any refund.", "success")
    elif action=="pay_tutor":
        db().execute("UPDATE sessions SET tutor_paid=1 WHERE id=?",(session_id,))
        flash("Tutor payment marked as paid.", "success")
    db().commit()
    return redirect(url_for("admin_dashboard"))

@app.route("/client/notifications")
@login_required
@roles("client")
def client_notifications():
    rows=db().execute("SELECT * FROM notifications WHERE worker_id=? ORDER BY created_at DESC",(current_user()["id"],)).fetchall()
    return render_template("client_notifications.html",notifications=rows)

@app.route("/messages", methods=["GET","POST"])
@member_or_admin_required
def messages():
    user = current_admin() or current_user()
    if user and user["role"] == "tutor":
        return redirect(url_for("worker_notifications"))
    if not user:
        flash("Please sign in to continue.", "error")
        return redirect(url_for("login"))
    if user["role"] == "tutor" and payment_gate(user):
        return redirect(url_for("whatsapp_activation"))

    is_admin = user["role"] == "admin"
    # Admin may contact any member. Tutors and clients may chat only with
    # each other after a lesson assignment; members cannot contact the admin through Inbox.
    if is_admin:
        contacts = db().execute(
            "SELECT id,username,full_name,role FROM users WHERE role!='admin' ORDER BY full_name"
        ).fetchall()
    else:
        if user["role"] == "tutor":
            assigned = db().execute("""SELECT DISTINCT u.id,u.username,u.full_name,u.role
                FROM users u JOIN sessions s ON s.client_id=u.id
                WHERE s.tutor_id=? AND s.status IN ('proposed','active','completed')
                ORDER BY u.full_name""", (user["id"],)).fetchall()
        elif user["role"] == "client":
            assigned = db().execute("""SELECT DISTINCT u.id,u.username,u.full_name,u.role
                FROM users u JOIN sessions s ON s.tutor_id=u.id
                WHERE s.client_id=? AND s.status IN ('proposed','active','completed')
                ORDER BY u.full_name""", (user["id"],)).fetchall()
        else:
            assigned = []
        contacts = list({c["id"]: c for c in assigned}.values())

    selected_id = request.args.get("with", type=int)
    if request.method == "POST":
        recipient_id = request.form.get("recipient_id", type=int)
        body = request.form.get("body", "").strip()
        can_contact = False
        if recipient_id and body:
            if is_admin:
                can_contact = bool(db().execute(
                    "SELECT id FROM users WHERE id=? AND role!='admin'", (recipient_id,)
                ).fetchone())
            else:
                recipient = db().execute("SELECT id,role FROM users WHERE id=?", (recipient_id,)).fetchone()
                if recipient and user["role"] == "tutor" and recipient["role"] == "client":
                    can_contact = bool(db().execute("""SELECT 1 FROM sessions
                        WHERE tutor_id=? AND client_id=? AND status IN ('proposed','active','completed') LIMIT 1""",
                        (user["id"], recipient_id)).fetchone())
                elif recipient and user["role"] == "client" and recipient["role"] == "tutor":
                    can_contact = bool(db().execute("""SELECT 1 FROM sessions
                        WHERE tutor_id=? AND client_id=? AND status IN ('proposed','active','completed') LIMIT 1""",
                        (recipient_id, user["id"])).fetchone())
        if can_contact:
            db().execute("INSERT INTO messages(sender_id,recipient_id,body,created_at,read_at) VALUES(?,?,?,?,?)",
                (user["id"], recipient_id, body, datetime.now().isoformat(timespec="minutes"), ""))
            db().commit()
        else:
            flash("Inbox conversations are available only with your assigned tutor or learner. Acadexa support is not available as a direct Inbox contact.", "error")
        return redirect(url_for("messages", **({"with": recipient_id} if recipient_id else {})))

    if not selected_id and contacts:
        selected_id = contacts[0]["id"]
    # Only show a selected conversation if the current user is permitted to access it.
    selected_contact = next((c for c in contacts if c["id"] == selected_id), None)
    if not selected_contact:
        selected_id = None

    conversation = []
    if selected_id:
        # Mark incoming messages in this conversation as read.
        db().execute("UPDATE messages SET read_at=? WHERE sender_id=? AND recipient_id=? AND COALESCE(read_at,'')=''",
                     (datetime.now().isoformat(timespec="minutes"), selected_id, user["id"]))
        db().commit()
        conversation = db().execute("""SELECT m.*,s.full_name AS sender_name FROM messages m
            JOIN users s ON s.id=m.sender_id
            WHERE (m.sender_id=? AND m.recipient_id=?) OR (m.sender_id=? AND m.recipient_id=?)
            ORDER BY m.id""", (user["id"], selected_id, selected_id, user["id"])).fetchall()

    unread_by_contact = {}
    for c in contacts:
        unread_by_contact[c["id"]] = db().execute("""SELECT COUNT(*) FROM messages
            WHERE sender_id=? AND recipient_id=? AND COALESCE(read_at,'')=''""",
            (c["id"], user["id"])).fetchone()[0]
    unread_total = sum(unread_by_contact.values())
    lessons = []
    if user["role"] in ("tutor", "client"):
        lessons = db().execute("SELECT * FROM sessions WHERE (tutor_id=? OR client_id=?) AND status IN ('proposed','active','completed') ORDER BY id DESC",
                               (user["id"], user["id"])).fetchall()
    return render_template("messages.html", contacts=contacts, selected_id=selected_id,
        conversation=conversation, lessons=lessons, me=user,
        unread_by_contact=unread_by_contact, unread_total=unread_total)

@app.route("/files/profile/<path:filename>")
@login_required
def profile_photo_download(filename):
    row=db().execute("SELECT id FROM users WHERE profile_photo=?",(filename,)).fetchone()
    if not row:
        return "File not found",404
    return send_from_directory(UPLOAD_DIR,filename,as_attachment=False)

@app.route("/profile/education", methods=["POST"])
@login_required
@roles("tutor")
def save_worker_education():
    selected=list(dict.fromkeys([x.strip() for x in request.form.getlist("education_levels") if x.strip()]))
    if not selected or len(selected)>3 or any(x not in WORKER_EDUCATION_LEVELS for x in selected):
        flash("Choose at least one and no more than three valid education levels.", "error")
        return redirect(url_for("profile"))
    user=current_user()
    db().execute("UPDATE users SET selected_education_level=? WHERE id=?",(selected[0],user["id"]))
    db().execute("DELETE FROM worker_education_levels WHERE worker_id=?",(user["id"],))
    for level_name in selected:
        db().execute("INSERT INTO worker_education_levels(worker_id,education_level) VALUES(?,?)",(user["id"],level_name))
    db().commit()
    flash("Your education levels have been saved. Acadexa can now match you with eligible tasks.","success")
    return redirect(url_for("tutor_dashboard"))

@app.route("/profile", methods=["GET","POST"])
@login_required
def profile():
    user=current_user()
    if request.method=="POST":
        full_name = request.form.get("full_name","").strip()
        phone = request.form.get("phone","").strip()
        bio = request.form.get("bio","").strip()[:1000]
        selected_levels = list(dict.fromkeys([x.strip() for x in request.form.getlist("education_levels") if x.strip()]))[:4] if user["role"] == "tutor" else []
        if len(full_name) < 2 or len(phone) > 25 or (user["role"] == "tutor" and (len(selected_levels) > 3 or any(x not in WORKER_EDUCATION_LEVELS for x in selected_levels))):
            flash("Enter a valid name and phone number, and choose no more than three valid education levels.", "error")
            return redirect(url_for("profile"))
        photo = request.files.get("profile_photo")
        photo_path = user["profile_photo"] or ""
        if photo and photo.filename:
            filename = secure_filename(photo.filename)
            ext = filename.rsplit(".",1)[-1].lower() if "." in filename else ""
            if ext not in ALLOWED_IMAGE_EXTENSIONS:
                flash("Profile picture must be PNG, JPG, JPEG, WEBP or GIF.", "error")
                return redirect(url_for("profile"))
            stored = f"profile_{user['id']}_{secrets.token_hex(5)}.{ext}"
            photo.save(os.path.join(UPLOAD_DIR, stored))
            photo_path = stored
        db().execute("UPDATE users SET full_name=?,phone=?,bio=?,profile_photo=? WHERE id=?",
          (full_name,phone,bio,photo_path,user["id"]))
        if user["role"] == "tutor":
            selected_levels = selected_levels[:3]
            db().execute("UPDATE users SET selected_education_level=? WHERE id=?", (selected_levels[0], user["id"]))
            db().execute("DELETE FROM worker_education_levels WHERE worker_id=?", (user["id"],))
            for level_name in selected_levels:
                db().execute("INSERT INTO worker_education_levels(worker_id,education_level) VALUES(?,?)", (user["id"], level_name))
        db().commit()
        flash("Your profile details have been saved. Changing your contact / payout phone number does not affect your linked Telegram account or activation.", "success")
        next_page = request.form.get("next", "my_assignments") if user["role"] == "tutor" else "profile"
        if user["role"] == "tutor" and next_page not in ("my_assignments", "tutor_dashboard"):
            next_page = "my_assignments"
        return redirect(url_for(next_page))
    next_page = request.args.get("next", "my_assignments")
    if next_page not in ("my_assignments", "tutor_dashboard"):
        next_page = "my_assignments"
    return render_template("profile.html",user=user, selected_levels=worker_education_choices(user["id"]),
        education_levels=WORKER_EDUCATION_LEVELS, next_page=next_page)

@app.route("/profile/delete", methods=["POST"])
@login_required
def delete_account():
    user = current_user()
    if request.form.get("confirm_delete") != "DELETE":
        flash("Type DELETE in the confirmation field to permanently delete your account.", "error")
        return redirect(url_for("profile"))
    conn = db()
    uid = user["id"]
    # Remove all personal records that depend on this account, without deleting other members' records.
    conn.execute("DELETE FROM messages WHERE sender_id=? OR recipient_id=?", (uid, uid))
    conn.execute("DELETE FROM sessions WHERE tutor_id=? OR client_id=?", (uid, uid))
    conn.execute("DELETE FROM applications WHERE tutor_id=? OR client_id=?", (uid, uid))
    conn.execute("DELETE FROM payments WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM assignment_claims WHERE worker_id=?", (uid,))
    conn.execute("DELETE FROM assignment_earnings WHERE worker_id=?", (uid,))
    conn.execute("DELETE FROM withdrawals WHERE tutor_id=?", (uid,))
    conn.execute("DELETE FROM tutor_balance_adjustments WHERE tutor_id=?", (uid,))
    conn.execute("DELETE FROM lesson_earning_records WHERE tutor_id=? OR client_id=?", (uid, uid))
    conn.execute("DELETE FROM password_resets WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM whatsapp_activation_codes WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM users WHERE id=?", (uid,))
    conn.commit()
    session.clear()
    flash("Your account and associated records have been permanently deleted. To use Acadexa again, register a new account; Telegram membership verification will be required.", "success")
    return redirect(url_for("home"))


def run_notification_jobs():
    """Send task deadline and withdrawal-window reminders; run from notification_worker.py."""
    try:
        local_now=datetime.now(ZoneInfo("Africa/Nairobi"))
    except Exception:
        local_now=datetime.utcnow()+timedelta(hours=3)
    settings=get_withdrawal_window_settings()
    current_minutes=local_now.hour*60+local_now.minute
    start_hour,start_minute=map(int,settings["start"].split(":"))
    end_hour,end_minute=map(int,settings["end"].split(":"))
    window_open=(settings["enabled"] and local_now.weekday() in settings["days"]
        and start_hour*60+start_minute <= current_minutes < end_hour*60+end_minute)
    workers=db().execute("SELECT id,email,full_name FROM users WHERE role='tutor' AND is_active=1 AND is_approved=1 AND whatsapp_verified=1").fetchall()
    task_now=datetime.now()  # Uses the same server-local clock as assigned_at and deadline fields.
    public_base=(os.environ.get("PUBLIC_BASE_URL") or "http://127.0.0.1:5000").rstrip("/")
    for worker in workers:
        claims=db().execute("""SELECT c.id,c.assignment_id,c.claimed_at,c.assigned_at,a.title,a.deadline
            FROM assignment_claims c JOIN assignments a ON a.id=c.assignment_id
            WHERE c.worker_id=? AND c.status='claimed' AND COALESCE(a.deadline,'')<>''""",
            (worker["id"],)).fetchall()
        for claim in claims:
            try:
                deadline=datetime.fromisoformat(claim["deadline"])
                start_text=claim["assigned_at"] or claim["claimed_at"]
                started=datetime.fromisoformat(start_text)
                total_seconds=max(0,(deadline-started).total_seconds())
                elapsed=max(0,(task_now-started).total_seconds())
                if total_seconds<=0 or task_now>=deadline:
                    continue
                for stage,threshold,label in ((1,0.50,"halfway"),(2,0.75,"three-quarters")):
                    if elapsed < total_seconds*threshold:
                        continue
                    existing=db().execute("SELECT id FROM task_reminder_events WHERE claim_id=? AND reminder_stage=?",(claim["id"],stage)).fetchone()
                    if existing:
                        continue
                    sent_at=task_now.isoformat(timespec="seconds")
                    db().execute("INSERT INTO task_reminder_events(claim_id,reminder_stage,sent_at) VALUES(?,?,?)",(claim["id"],stage,sent_at))
                    remaining=max(0,int((deadline-task_now).total_seconds()))
                    remaining_text=(f"{remaining//3600}h {((remaining%3600)//60)}m")
                    create_worker_notification(worker["id"],f"task-deadline-{claim['id']}-stage-{stage}",
                        "Task deadline reminder",
                        f"'{claim['title']}' is due in approximately {remaining_text}. Please continue working and submit before the deadline.",
                        f"/assignment/{claim['assignment_id']}/work")
                    db().commit()
            except Exception:
                db().rollback()
                app.logger.exception("Task deadline reminder failed for claim %s",claim["id"])
        if window_open:
            event_day=local_now.strftime("%Y-%m-%d")
            create_worker_notification(worker["id"],f"withdrawal-window-{event_day}","Withdrawal window is open",
                "Your cleared earnings are ready for withdrawal during the current withdrawal window.","/withdrawals")
            balance=db().execute("""SELECT
                COALESCE((SELECT SUM(approved_amount) FROM assignment_earnings WHERE worker_id=? AND approved_amount>0),0)
                + COALESCE((SELECT SUM(amount) FROM tutor_balance_adjustments WHERE tutor_id=?),0)
                - COALESCE((SELECT SUM(amount) FROM withdrawals WHERE tutor_id=? AND status IN ('paid','processing','pending')),0) AS amount""",
                (worker["id"],worker["id"],worker["id"])).fetchone()
            amount=max(0,float(balance["amount"] or 0))
            if amount>0:
                send_email_once(f"withdrawal-window-{worker['id']}-{event_day}",worker["email"],
                    "Acadexa: your withdrawal window is open",
                    f"Hello {worker['full_name']},\n\nYour withdrawal window is now open. Your currently available amount is ${amount:.2f} USD.\n\nInitiate your withdrawal here: {public_base}/withdrawals\n\nAcadexa")

def migrate_legacy_completed_assignments():
    """Add permanent snapshots and billing history for pre-archive completed work."""
    try:
        rows=db().execute("SELECT id,assignment_id,worker_id,status FROM assignment_claims WHERE status IN ('completed','billed') ORDER BY id").fetchall()
        for claim in rows:
            archive_completed_claim(claim["id"])
            db().execute("UPDATE assignments SET is_open=0 WHERE id=?",(claim["assignment_id"],))
            earning=db().execute("SELECT amount,billed_at FROM assignment_earnings WHERE assignment_id=? AND worker_id=?",(claim["assignment_id"],claim["worker_id"])).fetchone()
            existing=db().execute("SELECT id FROM billing_batch_items WHERE claim_id=?",(claim["id"],)).fetchone()
            if earning and not existing:
                assignment=db().execute("SELECT client_email,client_price FROM assignments WHERE id=?",(claim["assignment_id"],)).fetchone()
                if assignment:
                    legacy_ref=f"ACX-LEGACY-{int(claim['assignment_id']):06d}-{int(claim['id']):06d}"
                    billed_at=earning["billed_at"] or datetime.now().isoformat(timespec="seconds")
                    db().execute("INSERT INTO billing_batches(batch_ref,created_at,status,assignment_count,client_count,total_client_amount,notes) VALUES(?,?,'legacy',1,1,?,?)",
                        (legacy_ref,billed_at,assignment["client_price"],"Migrated from existing assignment earnings; no new charge created."))
                    billing_ref=make_billing_reference(claim["assignment_id"],claim["id"],"ACX-LEGACY-BILL")
                    db().execute("INSERT INTO billing_batch_items(batch_ref,billing_reference,claim_id,assignment_id,worker_id,client_email,client_amount,worker_amount,status,created_at) VALUES(?,?,?,?,?,?,?,?,'billed',?)",
                        (legacy_ref,billing_ref,claim["id"],claim["assignment_id"],claim["worker_id"],assignment["client_email"],assignment["client_price"],earning["amount"],billed_at))
        db().commit()
    except Exception:
        db().rollback()
        app.logger.exception("Legacy completed assignment archive migration failed")

if os.environ.get("ACADEXA_SKIP_DB_INIT") != "1":
    init_db()
    with app.app_context():
        migrate_legacy_completed_assignments()
if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")


