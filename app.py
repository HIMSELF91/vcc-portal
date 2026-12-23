import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime
from functools import wraps
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode, urlparse

from flask import Flask, g, jsonify, request, send_from_directory, session

from db_compat import USE_POSTGRES, connect as db_connect

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
# Vercel serverless functions have a read-only filesystem except for /tmp,
# so writable data must live there (it is ephemeral and resets on cold starts).
IS_VERCEL = bool(os.environ.get("VERCEL"))
DATA_DIR = os.path.join("/tmp", "vcc-data") if IS_VERCEL else os.path.join(BASE_DIR, "data")
DB_PATH = os.environ.get("VCC_DB_PATH", os.path.join(DATA_DIR, "vcc_portal.db"))

# Persistent uploads directory: uses VCC_UPLOADS_DIR if set, otherwise puts uploads
# alongside DB_PATH (so mounting one disk at /var/data persists BOTH database & uploads!)
_db_parent = os.path.dirname(os.path.abspath(DB_PATH))
if os.environ.get("VCC_UPLOADS_DIR"):
    UPLOADS_DIR = os.environ["VCC_UPLOADS_DIR"]
elif os.environ.get("VCC_DB_PATH") or IS_VERCEL:
    UPLOADS_DIR = os.path.join(_db_parent, "uploads")
else:
    UPLOADS_DIR = os.path.join(STATIC_DIR, "uploads")

os.makedirs(UPLOADS_DIR, exist_ok=True)
os.makedirs(_db_parent, exist_ok=True)

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="")
app.config["SECRET_KEY"] = os.environ.get("VCC_SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("VCC_HTTPS", "1" if IS_VERCEL else "0") == "1"
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB upload limit

ADMIN_EMAIL = os.environ.get("VCC_ADMIN_EMAIL", "veersir@vcc.in").strip().lower()
ADMIN_PASSWORD = os.environ.get("VCC_ADMIN_PASSWORD", "VeerSir@2026")

ALLOWED_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_THEMES = {"light", "sky", "dark", "gradient"}

_FAILED_LOGINS = {}
MAX_ATTEMPTS = 8
LOCK_WINDOW_SEC = 300


def hash_password(password: str, salt: str | None = None) -> str:
    if not salt:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt, expected = stored.split("$", 2)
        if algo != "pbkdf2_sha256":
            return False
        candidate = hash_password(password, salt).split("$", 2)[2]
        return hmac.compare_digest(candidate, expected)
    except Exception:
        return False


def now_stamp() -> str:
    return datetime.now().strftime("%d %b %Y %I:%M %p")


def is_safe_url(url: str) -> bool:
    if not url:
        return True
    if url.startswith("/") or url.startswith("data:image/svg+xml;charset=utf-8,"):
        return True
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)



def default_course_thumbnail(course: str) -> str:
    c = (course or "").lower()
    if "design" in c or "graphic" in c or "photo" in c or "corel" in c:
        return "/assets/thumb-vid-2.png"
    if "media" in c or "video" in c or "reel" in c:
        return "/assets/thumb-vid-3.png"
    if "account" in c or "tally" in c or "gst" in c or "office" in c:
        return "/assets/thumb-vid-4.png"
    return "/assets/thumb-vid-1.png"


def make_art_svg(title: str, subtitle: str, c1: str, c2: str, tag: str = "VEER COMPUTER CLASSES") -> str:
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="450" viewBox="0 0 800 450">'
        f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0%" stop-color="{c1}"/><stop offset="100%" stop-color="{c2}"/>'
        f'</linearGradient></defs>'
        f'<rect width="800" height="450" fill="url(#g)"/>'
        f'<circle cx="670" cy="85" r="135" fill="rgba(255,255,255,0.14)"/>'
        f'<circle cx="110" cy="380" r="115" fill="rgba(255,255,255,0.10)"/>'
        f'<rect x="36" y="36" width="728" height="378" rx="24" fill="rgba(15,23,42,0.34)" stroke="rgba(255,255,255,0.28)"/>'
        f'<text x="68" y="165" fill="#FFFFFF" font-family="Poppins, Arial, sans-serif" font-size="38" font-weight="800">{title[:32]}</text>'
        f'<text x="68" y="220" fill="#F8FAFC" font-family="Poppins, Arial, sans-serif" font-size="22" font-weight="600">{subtitle[:46]}</text>'
        f'<rect x="68" y="334" width="275" height="42" rx="18" fill="rgba(255,255,255,0.20)"/>'
        f'<text x="86" y="361" fill="#FFFFFF" font-family="Poppins, Arial, sans-serif" font-size="15" font-weight="700">{tag[:28]}</text>'
        f'</svg>'
    )
    return "data:image/svg+xml;charset=utf-8," + quote(svg)


def get_db():
    if "db" not in g:
        g.db = db_connect(DB_PATH)
    return g.db


@app.teardown_appcontext
def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    conn = db_connect(DB_PATH)
    conn.lock_for_init()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS subjects (
            id TEXT PRIMARY KEY,
            name TEXT UNIQUE NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS classes (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            category TEXT NOT NULL,
            batch TEXT NOT NULL,
            duration TEXT NOT NULL,
            description TEXT NOT NULL,
            image TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS labs (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            details TEXT NOT NULL,
            image TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS notices (
            id TEXT PRIMARY KEY,
            date_label TEXT NOT NULL,
            tag TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS videos (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            course TEXT NOT NULL,
            duration TEXT NOT NULL,
            note TEXT NOT NULL,
            video_url TEXT NOT NULL DEFAULT '',
            thumbnail TEXT NOT NULL DEFAULT '',
            is_general INTEGER NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS students (
            username TEXT PRIMARY KEY,
            password_hash TEXT NOT NULL,
            name TEXT NOT NULL,
            enrolled_json TEXT NOT NULL DEFAULT '[]',
            registered_at TEXT NOT NULL,
            login_count INTEGER NOT NULL DEFAULT 0,
            last_login TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS watch_progress (
            username TEXT NOT NULL,
            video_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('Started', 'Completed')),
            count INTEGER NOT NULL DEFAULT 1,
            last_at TEXT NOT NULL,
            PRIMARY KEY (username, video_id),
            FOREIGN KEY (username) REFERENCES students(username) ON DELETE CASCADE,
            FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE
        );

        
        CREATE TABLE IF NOT EXISTS inquiries (
            id TEXT PRIMARY KEY,
            ticket_no TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            course TEXT NOT NULL,
            preferred_time TEXT NOT NULL,
            message TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'New' CHECK(status IN ('New', 'Called', 'Demo Done', 'Enrolled')),
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS certificates (
            cert_id TEXT PRIMARY KEY,
            student_name TEXT NOT NULL,
            course TEXT NOT NULL,
            completed_on TEXT NOT NULL,
            grade TEXT NOT NULL DEFAULT 'A+',
            issued_by TEXT NOT NULL DEFAULT 'Veer Sir'
        );

        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            student_name TEXT NOT NULL,
            course TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            image TEXT NOT NULL DEFAULT '/assets/cls-design.png',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS reviews (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            student_name TEXT NOT NULL,
            rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
            comment TEXT NOT NULL,
            approved INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (username) REFERENCES students(username) ON DELETE CASCADE
        );
        """
    )

    cols = conn.table_columns("videos")
    if "thumbnail" not in cols:
        conn.execute("ALTER TABLE videos ADD COLUMN thumbnail TEXT NOT NULL DEFAULT ''")
    if "is_general" not in cols:
        conn.execute("ALTER TABLE videos ADD COLUMN is_general INTEGER NOT NULL DEFAULT 0")
    rcols = conn.table_columns("reviews")
    if "approved" not in rcols:
        conn.execute("ALTER TABLE reviews ADD COLUMN approved INTEGER NOT NULL DEFAULT 1")

    defaults = {
        "theme": "light",
        "layout": json.dumps({
            "cardMin": 280,
            "imgHeight": 180,
            "fontScale": 1,
            "sectionGap": 34,
            "showLabs": True,
            "showClasses": True,
            "showStats": True,
            "showNotices": True,
            "showInquiry": True,
            "showHomeVideos": False,
            "homeLabIds": [],
            "homeClassIds": [],
            "homeNoticeIds": [],
            "homeVideoIds": [],
            "stuShowProfile": True,
            "stuShowProgress": True,
            "stuShowVideos": True,
            "stuShowNotices": True,
            "stuShowReviews": True,
        }),
        "site": json.dumps({
            "announcement": "Admissions Open 2026-27 • Practical Computer Labs, Coding, Graphic Design, Video Editing & Tally",
            "notifEnabled": True,
            "splashEnabled": True,
            "splashTitle": "VEER COMPUTER CLASSES",
            "splashTagline": "STEP UP WITH STYLE • AHMEDABAD",
            "splashSubtitle": "Practical Computer Labs • Coding • Graphic Design • Video Editing • Tally GST",
            "brandTitle": "VEER COMPUTER CLASSES",
            "brandTag": "LEARN • BUILD • EXCEL",
            "logoUrl": "/assets/vcc-logo.png",
            "heroImage": "/assets/lab-1.png",
            "heroBadge": "PRACTICAL COMPUTER INSTITUTE",
            "heroTitle": "Build Practical Skills, Career Ready at VCC",
            "heroSubtitle": "Hands-on lab training guided by Veer Sir with structured batches, project practice, and course-wise lecture access.",
            "footerAbout": "Practical computer education for coding, graphic design, video editing, and accounting in Ahmedabad.",
            "address": "Ahmedabad, Gujarat",
            "mapUrl": "https://maps.google.com/?q=Ahmedabad,+Gujarat",
            "mapLabel": "Open Location on Google Maps",
            "hours": "Mon - Sat • 8:00 AM - 8:00 PM",
            "phone": "+91 98765 43210",
            "whatsapp": "919876543210",
            "whatsappMsg": "Hi Veer Sir, I want details about courses at VCC.",
            "email": "info@vcc.in",
            "studentWelcomeTitle": "Welcome to Your VCC Student Dashboard",
            "studentWelcomeSubtitle": "Track your enrolled courses, watch assigned lecture videos, and check your learning progress.",
            "studentNotice": "Complete each lecture video carefully. Your watch status updates automatically.",
        }),
        "admin_email": ADMIN_EMAIL,
        "admin_password_hash": hash_password(ADMIN_PASSWORD),
        "flask_secret_key": secrets.token_hex(32),
    }
    for k, v in defaults.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (k, v))

    if conn.execute("SELECT COUNT(*) FROM subjects").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO subjects(id, name, description, sort_order) VALUES(?,?,?,?)",
            [
                ("sub-prog", "Programming", "Python, C/C++, logic building & databases", 1),
                ("sub-design", "Design", "CorelDRAW, Photoshop, branding & print layouts", 2),
                ("sub-media", "Media", "Video editing, Reels production & motion titles", 3),
                ("sub-acct", "Accounting", "Tally Prime, GST billing & office spreadsheets", 4),
            ],
        )

    if conn.execute("SELECT COUNT(*) FROM classes").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO classes(id, title, category, batch, duration, description, image, sort_order) VALUES(?,?,?,?,?,?,?,?)",
            [
                ("cls-py", "Python & Logic Building", "Programming", "Morning 8:00 AM • Evening 5:30 PM", "3 Months", "Core Python, functions, file handling, SQLite basics, and desktop mini-projects.", "/assets/cls-python.png", 1),
                ("cls-gd", "Graphic Design (CorelDRAW & Photoshop)", "Design", "Morning 10:00 AM • Afternoon 3:00 PM", "3 Months", "Posters, visiting cards, logos, print layouts, photo retouching, and social creatives.", "/assets/cls-design.png", 2),
                ("cls-ve", "Video Editing & Reels Studio", "Media", "Afternoon 4:00 PM • Evening 7:00 PM", "2 Months", "Timeline cuts, transitions, captions, motion titles, and promotional short-form Reels.", "/assets/cls-video.png", 3),
                ("cls-tally", "Tally Prime, GST & Office Tools", "Accounting", "Morning 9:00 AM • Evening 6:30 PM", "3 Months", "Voucher entries, GST billing, inventory reports, Excel formulas, and office workflows.", "/assets/cls-tally.png", 4),
            ],
        )

    if conn.execute("SELECT COUNT(*) FROM labs").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO labs(id, title, details, image, sort_order) VALUES(?,?,?,?,?)",
            [
                ("lab-1", "Lab 1 - Coding & Web Workstation", "Dedicated systems for Python, HTML/CSS/JS, database practice, and project testing.", "/assets/lab-1.png", 1),
                ("lab-2", "Lab 2 - Design & Video Editing Desk", "Calibrated displays configured for CorelDRAW, Photoshop, and short-form video exports.", "/assets/lab-2.png", 2),
            ],
        )

    if conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO notices(id, date_label, tag, title, description, sort_order) VALUES(?,?,?,?,?,?)",
            [
                ("not-1", "18 Dec", "Admissions", "New Python & SQLite Evening Batch", "Practical lab batch starts at 5:30 PM with live desktop mini-projects.", 1),
                ("not-2", "22 Dec", "Workshop", "CorelDRAW & Photoshop Poster Workshop", "Hands-on print design and visiting card layout session in Lab 2.", 2),
                ("not-3", "28 Dec", "Assessment", "Tally Prime GST Billing Practice Test", "Weekend practical assessment covering ledgers, vouchers, and Excel exports.", 3),
            ],
        )

    if conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO videos(id, title, course, duration, note, video_url, thumbnail, sort_order) VALUES(?,?,?,?,?,?,?,?)",
            [
                ("vid-1", "Python Setup, Variables & Input/Output", "Programming", "18 min", "Install Python & run your first script in VS Code.", "", "/assets/thumb-vid-1.png", 1),
                ("vid-2", "CorelDRAW Page Setup & Visiting Card Grid", "Design", "22 min", "Bleed margins, alignment guides, and print export.", "", "/assets/thumb-vid-2.png", 2),
                ("vid-3", "Photoshop Background Cutout & Typography", "Design", "20 min", "Clean selection edges and crisp poster hierarchy.", "", "/assets/thumb-vid-3.png", 3),
                ("vid-4", "Tally Prime Company Creation & GST Ledgers", "Accounting", "24 min", "Configure tax ledgers and verify invoice totals.", "", "/assets/thumb-vid-4.png", 4),
                ("vid-gen-1", "VCC Orientation & Study Roadmap (All Students)", "General", "10 min", "Mandatory welcome guide for every registered VCC student.", "", "/assets/thumb-vid-1.png", 5),
            ],
        )

    conn.execute("UPDATE videos SET is_general = 1 WHERE id = 'vid-gen-1' OR LOWER(course) = 'general'")

    if conn.execute("SELECT COUNT(*) FROM students").fetchone()[0] == 0:
        conn.execute(
            "INSERT INTO students(username, password_hash, name, enrolled_json, registered_at, login_count, last_login) VALUES(?,?,?,?,?,?,?)",
            ("rohan101", hash_password("Student@101"), "Rohan Patel", json.dumps(["Programming", "Design"]), "12 Nov 2026 10:00 AM", 6, "11 Dec 2026 06:15 PM"),
        )
        conn.execute(
            "INSERT INTO students(username, password_hash, name, enrolled_json, registered_at, login_count, last_login) VALUES(?,?,?,?,?,?,?)",
            ("priya102", hash_password("Student@102"), "Priya Shah", json.dumps(["Design", "Accounting"]), "19 Nov 2026 11:30 AM", 3, "09 Dec 2026 04:40 PM"),
        )
        conn.execute(
            "INSERT INTO watch_progress(username, video_id, status, count, last_at) VALUES(?,?,?,?,?)",
            ("rohan101", "vid-1", "Completed", 2, "10 Dec 2026 07:00 PM"),
        )
        conn.execute(
            "INSERT INTO watch_progress(username, video_id, status, count, last_at) VALUES(?,?,?,?,?)",
            ("rohan101", "vid-2", "Started", 1, "11 Dec 2026 06:22 PM"),
        )
        conn.execute(
            "INSERT INTO watch_progress(username, video_id, status, count, last_at) VALUES(?,?,?,?,?)",
            ("priya102", "vid-3", "Completed", 1, "09 Dec 2026 05:05 PM"),
        )

    if conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 0:
        conn.execute(
            "INSERT INTO reviews(id, username, student_name, rating, comment, approved, created_at) VALUES(?,?,?,?,?,?,?)",
            ("rev-1", "rohan101", "Rohan Patel", 5, "Practical lab guidance and clear course projects helped me build real confidence with Python, CorelDRAW, and office tools.", 1, "12 Dec 2026 05:30 PM"),
        )

    
    if conn.execute("SELECT COUNT(*) FROM certificates").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO certificates(cert_id, student_name, course, completed_on, grade, issued_by) VALUES(?,?,?,?,?,?)",
            [
                ("VCC-2026-0001", "Rohan Patel", "Python & Logic Building", "10 Dec 2026", "A+", "Veer Sir"),
                ("VCC-2026-0002", "Priya Shah", "Graphic Design (CorelDRAW & Photoshop)", "05 Dec 2026", "A", "Veer Sir"),
            ],
        )

    if conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO projects(id, student_name, course, title, description, image, created_at) VALUES(?,?,?,?,?,?,?)",
            [
                ("prj-1", "Rohan Patel", "Programming", "VEER Sales Billing App", "Offline Python + SQLite desktop billing software with Excel backup.", "/assets/cls-python.png", "10 Dec 2026"),
                ("prj-2", "Priya Shah", "Design", "Brand Poster & Visiting Card Kit", "Print-ready CorelDRAW layout and Photoshop poster typography.", "/assets/cls-design.png", "08 Dec 2026"),
                ("prj-3", "Meet Desai", "Media", "Promotional Reels Pack", "Short-form video editing with animated titles and transitions.", "/assets/cls-video.png", "04 Dec 2026"),
            ],
        )

    conn.commit()
    conn.close()


def check_rate_limit(ip: str) -> bool:
    now = time.time()
    attempts = [t for t in _FAILED_LOGINS.get(ip, []) if now - t < LOCK_WINDOW_SEC]
    _FAILED_LOGINS[ip] = attempts
    return len(attempts) < MAX_ATTEMPTS


def record_failed_login(ip: str):
    _FAILED_LOGINS.setdefault(ip, []).append(time.time())


def clear_failed_logins(ip: str):
    _FAILED_LOGINS.pop(ip, None)


def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if session.get("role") != "admin":
            return jsonify({"error": "Admin login required"}), 401
        return fn(*args, **kwargs)
    return wrapper


def require_student(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if session.get("role") != "student" or not session.get("username"):
            return jsonify({"error": "Student login required"}), 401
        return fn(*args, **kwargs)
    return wrapper


@app.after_request
def add_security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return resp


@app.errorhandler(404)
def handle_404(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Endpoint not found"}), 404
    return send_from_directory(STATIC_DIR, "index.html")


@app.errorhandler(500)
def handle_500(err):
    return jsonify({"error": "Internal server error"}), 500


def build_public_payload(db) -> dict:
    rows = {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM settings WHERE key IN ('theme','layout','site')")}
    subjects = [dict(r) for r in db.execute("SELECT id, name, description FROM subjects ORDER BY sort_order, rowid")]
    classes = [dict(r) for r in db.execute("SELECT id, title, category, batch, duration, description, image FROM classes ORDER BY sort_order, rowid")]
    labs = [dict(r) for r in db.execute("SELECT id, title, details, image FROM labs ORDER BY sort_order, rowid")]
    notices = [dict(r) for r in db.execute("SELECT id, date_label, tag, title, description FROM notices ORDER BY sort_order, rowid")]
    all_videos = [dict(r) for r in db.execute("SELECT id, title, course, duration, note, video_url, thumbnail, is_general FROM videos ORDER BY sort_order, rowid")]
    for v in all_videos:
        if not v.get("thumbnail"):
            v["thumbnail"] = default_course_thumbnail(v["course"])
        v["is_general"] = bool(v.get("is_general"))
    all_reviews = [dict(r) for r in db.execute("SELECT id, username, student_name, rating, comment, approved, created_at FROM reviews ORDER BY rowid DESC")]
    for rv in all_reviews:
        rv["approved"] = bool(rv.get("approved", 1))
    reviews = all_reviews if session.get("role") == "admin" else [rv for rv in all_reviews if rv["approved"]]

    watch_records = db.execute("SELECT COUNT(*) FROM watch_progress").fetchone()[0]

    role = session.get("role")
    current_user = None
    watched = {}
    if role == "admin":
        current_user = {"role": "admin", "name": "Veer Sir"}
    elif role == "student":
        uname = session.get("username")
        st = db.execute("SELECT username, name, enrolled_json, registered_at, login_count, last_login FROM students WHERE username = ?", (uname,)).fetchone()
        if st:
            current_user = {
                "role": "student",
                "username": st["username"],
                "name": st["name"],
                "status": "Active",
                "registeredAt": st["registered_at"],
                "enrolled": json.loads(st["enrolled_json"] or "[]"),
                "loginCount": st["login_count"],
                "lastLogin": st["last_login"],
            }
            for w in db.execute("SELECT video_id, status, count, last_at FROM watch_progress WHERE username = ?", (uname,)):
                watched[w["video_id"]] = {"status": w["status"], "count": w["count"], "lastAt": w["last_at"]}
        else:
            session.clear()

    # Restrict video visibility: unofficial/public users see NO videos.
    # Registered students see General videos (is_general=True) + their enrolled course videos.
    # Admin sees all videos.
    if role == "admin":
        visible_videos = all_videos
    elif role == "student" and current_user:
        enrolled_lower = {str(c).strip().lower() for c in (current_user.get("enrolled") or [])}
        visible_videos = [
            v for v in all_videos
            if v["is_general"] or str(v.get("course", "")).strip().lower() in enrolled_lower
        ]
    else:
        visible_videos = []

    return {
        "theme": rows.get("theme", "light"),
        "layout": json.loads(rows.get("layout", "{}")),
        "site": json.loads(rows.get("site", "{}")),
        "subjects": subjects,
        "classes": classes,
        "labs": labs,
        "notices": notices,
        "videos": visible_videos,
        "totalVideoCount": len(all_videos),
        "reviews": reviews,
        "watchRecordCount": watch_records,
        "session": current_user,
        "watched": watched,
    }


def save_uploaded_image(prefix: str, file_obj) -> str:
    if not file_obj or not file_obj.filename:
        raise ValueError("No image file provided")
    ext = os.path.splitext(file_obj.filename)[1].lower()
    if ext not in ALLOWED_IMAGE_EXT:
        raise ValueError("Allowed formats: PNG, JPG, JPEG, WEBP, GIF")
    fname = f"{prefix}-{secrets.token_hex(6)}{ext}"
    if BLOB_TOKEN:
        return upload_to_blob(f"vcc-uploads/{fname}", file_obj.read(), IMAGE_CONTENT_TYPES[ext])
    file_obj.save(os.path.join(UPLOADS_DIR, fname))
    return f"/uploads/{fname}"


BLOB_TOKEN = os.environ.get("BLOB_READ_WRITE_TOKEN", "").strip()
BLOB_API_URL = "https://vercel.com/api/blob/"
IMAGE_CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def upload_to_blob(pathname: str, data: bytes, content_type: str) -> str:
    # Mirrors the request made by @vercel/blob's put(); the store is public so the
    # returned URL can be used directly in <img src>.
    store_id = BLOB_TOKEN.split("_")[3] if BLOB_TOKEN.count("_") >= 3 else ""
    req = urllib.request.Request(
        f"{BLOB_API_URL}?{urlencode({'pathname': pathname})}",
        data=data,
        method="PUT",
        headers={
            "authorization": f"Bearer {BLOB_TOKEN}",
            "x-api-version": "13",
            "x-vercel-blob-store-id": store_id,
            "x-vercel-blob-access": "public",
            "x-add-random-suffix": "1",
            "x-content-type": content_type,
            "x-content-length": str(len(data)),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())["url"]
    except (urllib.error.URLError, KeyError, ValueError) as e:
        app.logger.error("Blob upload failed: %s", e)
        raise ValueError("Image upload failed, please try again") from e


@app.route("/api/bootstrap", methods=["GET"])
def api_bootstrap():
    return jsonify(build_public_payload(get_db()))


@app.route("/api/theme", methods=["POST"])
def api_theme():
    data = request.get_json(silent=True) or {}
    theme = data.get("theme", "light")
    if theme not in ALLOWED_THEMES:
        return jsonify({"error": "Invalid theme"}), 400
    if session.get("role") == "admin":
        db = get_db()
        db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('theme', ?)", (theme,))
        db.commit()
    return jsonify({"ok": True, "theme": theme})


@app.route("/api/auth/register", methods=["POST"])
def api_register():
    return jsonify({"error": "Self-registration is disabled. Only Veer Sir (Admin) can add students."}), 403

@app.route("/api/auth/register_disabled", methods=["POST"])
def api_register_disabled():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()[:80]
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""
    course = (data.get("course") or "Programming").strip()[:50]

    if not name or not re.fullmatch(r"[a-z0-9_.-]{3,32}", username):
        return jsonify({"error": "Use a valid name and username (3-32 letters, numbers, _, ., -)."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters."}), 400

    db = get_db()
    if db.execute("SELECT 1 FROM students WHERE username = ?", (username,)).fetchone():
        return jsonify({"error": "Username already exists."}), 409

    stamp = now_stamp()
    db.execute(
        "INSERT INTO students(username, password_hash, name, enrolled_json, registered_at, login_count, last_login) VALUES(?,?,?,?,?,?,?)",
        (username, hash_password(password), name, json.dumps([course]), stamp, 1, stamp),
    )
    db.commit()
    session.clear()
    session["role"] = "student"
    session["username"] = username
    return jsonify(build_public_payload(db))


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "local").split(",")[0].strip()
    if not check_rate_limit(ip):
        return jsonify({"error": "Too many failed attempts. Try again in 5 minutes."}), 429

    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""

    db = get_db()
    st = db.execute("SELECT username, password_hash, login_count FROM students WHERE username = ?", (username,)).fetchone()
    if not st or not verify_password(password, st["password_hash"]):
        record_failed_login(ip)
        return jsonify({"error": "Invalid student username or password."}), 401

    clear_failed_logins(ip)
    db.execute("UPDATE students SET login_count = ?, last_login = ? WHERE username = ?", (st["login_count"] + 1, now_stamp(), username))
    db.commit()
    session.clear()
    session["role"] = "student"
    session["username"] = username
    return jsonify(build_public_payload(db))


@app.route("/api/auth/admin", methods=["POST"])
def api_admin_login():
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "local").split(",")[0].strip()
    if not check_rate_limit(ip):
        return jsonify({"error": "Too many failed attempts. Try again in 5 minutes."}), 429

    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    db = get_db()
    row = db.execute("SELECT value FROM settings WHERE key = 'admin_password_hash'").fetchone()
    erow = db.execute("SELECT value FROM settings WHERE key = 'admin_email'").fetchone()
    stored_email = (erow["value"] if erow else ADMIN_EMAIL).strip().lower()
    stored_hash = row["value"] if row else hash_password(ADMIN_PASSWORD)
    if email != stored_email or not verify_password(password, stored_hash):
        record_failed_login(ip)
        return jsonify({"error": "Invalid admin credentials."}), 401

    clear_failed_logins(ip)
    session.clear()
    session["role"] = "admin"
    return jsonify(build_public_payload(db))


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify(build_public_payload(get_db()))


@app.route("/api/reviews", methods=["POST"])
@require_student
def api_add_review():
    data = request.get_json(silent=True) or {}
    rating = int(data.get("rating") or 5)
    rating = max(1, min(5, rating))
    comment = (data.get("comment") or "").strip()[:400]
    if len(comment) < 5:
        return jsonify({"error": "Please write a short review (at least 5 characters)."}), 400

    db = get_db()
    st = db.execute("SELECT name FROM students WHERE username = ?", (session["username"],)).fetchone()
    if not st:
        return jsonify({"error": "Student not found"}), 404
    db.execute(
        "INSERT INTO reviews(id, username, student_name, rating, comment, approved, created_at) VALUES(?,?,?,?,?,?,?)",
        ("rev-" + secrets.token_hex(4), session["username"], st["name"], rating, comment, 0, now_stamp()),
    )
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/videos/<vid_id>/progress", methods=["POST"])
@require_student
def api_video_progress(vid_id: str):
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in {"Started", "Completed"}:
        return jsonify({"error": "Status must be Started or Completed"}), 400

    db = get_db()
    vrow = db.execute("SELECT id, course, is_general FROM videos WHERE id = ?", (vid_id,)).fetchone()
    if not vrow:
        return jsonify({"error": "Video not found"}), 404
    if not vrow["is_general"]:
        st_en = db.execute("SELECT enrolled_json FROM students WHERE username = ?", (session["username"],)).fetchone()
        enrolled_low = {str(c).strip().lower() for c in json.loads((st_en["enrolled_json"] if st_en else "[]") or "[]")}
        if str(vrow["course"] or "").strip().lower() not in enrolled_low:
            return jsonify({"error": "This video is not in your enrolled courses."}), 403

    uname = session["username"]
    prev = db.execute("SELECT count, status FROM watch_progress WHERE username = ? AND video_id = ?", (uname, vid_id)).fetchone()
    if status == "Completed" and not prev:
        return jsonify({"error": "Please watch the video first before completing it."}), 403
    new_count = (prev["count"] + 1) if prev else 1
    db.execute(
        """
        INSERT INTO watch_progress(username, video_id, status, count, last_at)
        VALUES(?, ?, ?, ?, ?)
        ON CONFLICT(username, video_id)
        DO UPDATE SET status = excluded.status, count = excluded.count, last_at = excluded.last_at
        """,
        (uname, vid_id, status, new_count, now_stamp()),
    )
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/overview", methods=["GET"])
@require_admin
def api_admin_overview():
    db = get_db()
    students = []
    for s in db.execute("SELECT username, name, enrolled_json, registered_at, login_count, last_login FROM students ORDER BY name"):
        watched = {}
        for w in db.execute("SELECT video_id, status, count, last_at FROM watch_progress WHERE username = ?", (s["username"],)):
            watched[w["video_id"]] = {"status": w["status"], "count": w["count"], "lastAt": w["last_at"]}
        students.append({
            "username": s["username"],
            "name": s["name"],
            "enrolled": json.loads(s["enrolled_json"] or "[]"),
            "registeredAt": s["registered_at"],
            "loginCount": s["login_count"],
            "lastLogin": s["last_login"],
            "watched": watched,
        })
    return jsonify({"students": students})


@app.route("/api/admin/settings", methods=["PUT"])
@require_admin
def api_admin_settings():
    data = request.get_json(silent=True) or {}
    db = get_db()
    cur_site = json.loads(db.execute("SELECT value FROM settings WHERE key = 'site'").fetchone()["value"])
    cur_layout = json.loads(db.execute("SELECT value FROM settings WHERE key = 'layout'").fetchone()["value"])

    if isinstance(data.get("site"), dict):
        for k in ("announcement", "brandTitle", "brandTag", "logoUrl", "heroImage", "heroBadge", "heroTitle", "heroSubtitle", "footerAbout", "address", "mapUrl", "mapLabel", "hours", "phone", "whatsapp", "whatsappMsg", "email", "splashTitle", "splashTagline", "splashSubtitle", "studentWelcomeTitle", "studentWelcomeSubtitle", "studentNotice"):
            if k in data["site"]:
                val = str(data["site"][k]).strip()[:400]
                if k in ("logoUrl", "heroImage", "mapUrl") and val and not is_safe_url(val):
                    return jsonify({"error": f"Invalid URL for {k}"}), 400
                if val or k == "announcement":
                    cur_site[k] = val
        if "notifEnabled" in data["site"]:
            cur_site["notifEnabled"] = bool(data["site"]["notifEnabled"])
        if "splashEnabled" in data["site"]:
            cur_site["splashEnabled"] = bool(data["site"]["splashEnabled"])

    if isinstance(data.get("layout"), dict):
        l_in = data["layout"]
        if "cardMin" in l_in:
            cur_layout["cardMin"] = max(230, min(420, int(l_in["cardMin"])))
        if "imgHeight" in l_in:
            cur_layout["imgHeight"] = max(120, min(290, int(l_in["imgHeight"])))
        if "fontScale" in l_in:
            cur_layout["fontScale"] = max(0.88, min(1.18, float(l_in["fontScale"])))
        if "sectionGap" in l_in:
            cur_layout["sectionGap"] = max(16, min(56, int(l_in["sectionGap"])))
        for bk in ("showLabs", "showClasses", "showStats", "showNotices", "showInquiry", "showHomeVideos", "stuShowProfile", "stuShowProgress", "stuShowVideos", "stuShowNotices", "stuShowReviews"):
            if bk in l_in:
                cur_layout[bk] = bool(l_in[bk])
        for lk in ("homeLabIds", "homeClassIds", "homeNoticeIds", "homeVideoIds"):
            if lk in l_in and isinstance(l_in[lk], list):
                cur_layout[lk] = [str(x).strip()[:80] for x in l_in[lk][:50] if str(x).strip()]

    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('site', ?)", (json.dumps(cur_site),))
    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('layout', ?)", (json.dumps(cur_layout),))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/upload-site-image/<slot>", methods=["POST"])
@require_admin
def api_upload_site_image(slot: str):
    if slot not in {"logoUrl", "heroImage"}:
        return jsonify({"error": "Invalid image slot"}), 400
    try:
        rel_url = save_uploaded_image(slot.lower(), request.files.get("file"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    db = get_db()
    cur_site = json.loads(db.execute("SELECT value FROM settings WHERE key = 'site'").fetchone()["value"])
    cur_site[slot] = rel_url
    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('site', ?)", (json.dumps(cur_site),))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/subjects", methods=["POST"])
@require_admin
def api_admin_add_subject():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()[:50]
    description = (data.get("description") or "Practical subject track").strip()[:160]
    if not name:
        return jsonify({"error": "Subject name is required"}), 400
    db = get_db()
    if db.execute("SELECT 1 FROM subjects WHERE LOWER(name) = LOWER(?)", (name,)).fetchone():
        return jsonify({"error": "Subject already exists"}), 409
    next_ord = db.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM subjects").fetchone()[0]
    db.execute("INSERT INTO subjects(id, name, description, sort_order) VALUES(?,?,?,?)", ("sub-" + secrets.token_hex(4), name, description, next_ord))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/subjects/<sub_id>", methods=["DELETE"])
@require_admin
def api_admin_delete_subject(sub_id: str):
    db = get_db()
    db.execute("DELETE FROM subjects WHERE id = ?", (sub_id,))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/notices", methods=["POST"])
@require_admin
def api_admin_add_notice():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()[:120]
    date_label = (data.get("date_label") or datetime.now().strftime("%d %b")).strip()[:30]
    tag = (data.get("tag") or "Update").strip()[:30]
    description = (data.get("description") or "").strip()[:300]
    if not title:
        return jsonify({"error": "Notice title is required"}), 400
    db = get_db()
    next_ord = db.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM notices").fetchone()[0]
    db.execute("INSERT INTO notices(id, date_label, tag, title, description, sort_order) VALUES(?,?,?,?,?,?)", ("not-" + secrets.token_hex(4), date_label, tag, title, description, next_ord))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/notices/<not_id>", methods=["DELETE"])
@require_admin
def api_admin_delete_notice(not_id: str):
    db = get_db()
    db.execute("DELETE FROM notices WHERE id = ?", (not_id,))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/reviews/<rev_id>", methods=["DELETE"])
@require_admin
def api_admin_delete_review(rev_id: str):
    db = get_db()
    db.execute("DELETE FROM reviews WHERE id = ?", (rev_id,))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/students", methods=["POST"])
@require_admin
def api_admin_add_student():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()[:80]
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""
    course = (data.get("course") or "Programming").strip()[:50]
    if not name or not re.fullmatch(r"[a-z0-9_.-]{3,32}", username):
        return jsonify({"error": "Enter a valid name and username (3-32 chars)."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters."}), 400
    db = get_db()
    if db.execute("SELECT 1 FROM students WHERE username = ?", (username,)).fetchone():
        return jsonify({"error": "Student username already exists."}), 409
    db.execute("INSERT INTO students(username, password_hash, name, enrolled_json, registered_at, login_count, last_login) VALUES(?,?,?,?,?,?,?)", (username, hash_password(password), name, json.dumps([course]), now_stamp(), 0, "Never logged in"))
    db.commit()
    ov = api_admin_overview().get_json()
    ov["bootstrap"] = build_public_payload(db)
    return jsonify(ov)


@app.route("/api/admin/students/<username>", methods=["DELETE"])
@require_admin
def api_admin_delete_student(username: str):
    db = get_db()
    db.execute("DELETE FROM students WHERE username = ?", (username,))
    db.commit()
    ov = api_admin_overview().get_json()
    ov["bootstrap"] = build_public_payload(db)
    return jsonify(ov)


@app.route("/api/admin/classes", methods=["POST"])
@require_admin
def api_add_class():
    db = get_db()
    cid = "cls-" + secrets.token_hex(4)
    first_sub = db.execute("SELECT name FROM subjects ORDER BY sort_order, rowid LIMIT 1").fetchone()
    default_sub = first_sub["name"] if first_sub else "Programming"
    next_ord = db.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM classes").fetchone()[0]
    db.execute("INSERT INTO classes(id, title, category, batch, duration, description, image, sort_order) VALUES(?,?,?,?,?,?,?,?)", (cid, "New VCC Practical Batch", default_sub, "Evening 5:00 PM", "2 Months", "Edit this class description, timing, and image directly from Admin Studio.", make_art_svg("New VCC Class", "Practical batch & lab guidance", "#0F3D73", "#1D4ED8", default_sub), next_ord))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/classes/<cls_id>", methods=["PUT"])
@require_admin
def api_update_class(cls_id: str):
    data = request.get_json(silent=True) or {}
    db = get_db()
    row = db.execute("SELECT image FROM classes WHERE id = ?", (cls_id,)).fetchone()
    if not row:
        return jsonify({"error": "Class not found"}), 404
    image_url = (data.get("image") or "").strip() or row["image"]
    if not is_safe_url(image_url):
        return jsonify({"error": "Invalid image URL"}), 400
    cat = (data.get("category") or "Programming").strip()[:50]
    db.execute("UPDATE classes SET title=?, category=?, batch=?, duration=?, description=?, image=? WHERE id=?", ((data.get("title") or "").strip()[:120], cat, (data.get("batch") or "").strip()[:120], (data.get("duration") or "").strip()[:50], (data.get("description") or "").strip()[:400], image_url, cls_id))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/classes/<cls_id>", methods=["DELETE"])
@require_admin
def api_delete_class(cls_id: str):
    db = get_db()
    db.execute("DELETE FROM classes WHERE id = ?", (cls_id,))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/classes/<cls_id>/image", methods=["POST"])
@require_admin
def api_upload_class_image(cls_id: str):
    try:
        rel_url = save_uploaded_image(cls_id, request.files.get("file"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    db = get_db()
    db.execute("UPDATE classes SET image = ? WHERE id = ?", (rel_url, cls_id))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/labs/<lab_id>", methods=["PUT"])
@require_admin
def api_update_lab(lab_id: str):
    data = request.get_json(silent=True) or {}
    db = get_db()
    row = db.execute("SELECT image FROM labs WHERE id = ?", (lab_id,)).fetchone()
    if not row:
        return jsonify({"error": "Lab not found"}), 404
    image_url = (data.get("image") or "").strip() or row["image"]
    if not is_safe_url(image_url):
        return jsonify({"error": "Invalid image URL"}), 400
    db.execute("UPDATE labs SET title=?, details=?, image=? WHERE id=?", ((data.get("title") or "").strip()[:120], (data.get("details") or "").strip()[:300], image_url, lab_id))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/labs/<lab_id>/image", methods=["POST"])
@require_admin
def api_upload_lab_image(lab_id: str):
    try:
        rel_url = save_uploaded_image(lab_id, request.files.get("file"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    db = get_db()
    db.execute("UPDATE labs SET image = ? WHERE id = ?", (rel_url, lab_id))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/videos", methods=["POST"])
@require_admin
def api_add_video():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()[:140]
    course = (data.get("course") or "Programming").strip()[:50]
    duration = (data.get("duration") or "15 min").strip()[:30]
    note = (data.get("note") or "Practical lecture session").strip()[:300]
    video_url = (data.get("video_url") or "").strip()[:300]
    thumbnail = (data.get("thumbnail") or "").strip()
    is_general = 1 if data.get("is_general") else 0
    if is_general and not course:
        course = "General"
    if not title:
        return jsonify({"error": "Video title is required"}), 400
    if not thumbnail:
        thumbnail = default_course_thumbnail(course)
    db = get_db()
    next_ord = db.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM videos").fetchone()[0]
    db.execute("INSERT INTO videos(id, title, course, duration, note, video_url, thumbnail, is_general, sort_order) VALUES(?,?,?,?,?,?,?,?,?)", ("vid-" + secrets.token_hex(4), title, course, duration, note, video_url, thumbnail, is_general, next_ord))
    db.commit()
    return jsonify(build_public_payload(db))



@app.route("/api/admin/videos/<vid_id>", methods=["PUT"])
@require_admin
def api_update_video(vid_id: str):
    data = request.get_json(silent=True) or {}
    db = get_db()
    row = db.execute("SELECT thumbnail, video_url FROM videos WHERE id = ?", (vid_id,)).fetchone()
    if not row:
        return jsonify({"error": "Video not found"}), 404
    thumb = (data.get("thumbnail") or "").strip() or row["thumbnail"]
    vurl = (data.get("video_url") or "").strip()
    if thumb and not is_safe_url(thumb):
        return jsonify({"error": "Invalid thumbnail URL"}), 400
    if vurl and not is_safe_url(vurl):
        return jsonify({"error": "Invalid video URL"}), 400
    course = (data.get("course") or "Programming").strip()[:50]
    is_general = 1 if data.get("is_general") else 0
    db.execute(
        "UPDATE videos SET title=?, course=?, duration=?, note=?, video_url=?, thumbnail=?, is_general=? WHERE id=?",
        (
            (data.get("title") or "").strip()[:140],
            course,
            (data.get("duration") or "15 min").strip()[:30],
            (data.get("note") or "").strip()[:300],
            vurl,
            thumb,
            is_general,
            vid_id,
        ),
    )
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/videos/<vid_id>", methods=["DELETE"])
@require_admin
def api_delete_video(vid_id: str):
    db = get_db()
    db.execute("DELETE FROM videos WHERE id = ?", (vid_id,))
    db.commit()
    return jsonify(build_public_payload(db))

@app.route("/api/admin/videos/<vid_id>/thumbnail", methods=["POST"])
@require_admin
def api_upload_video_thumb(vid_id: str):
    try:
        rel_url = save_uploaded_image(f"thumb-{vid_id}", request.files.get("file"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    db = get_db()
    db.execute("UPDATE videos SET thumbnail = ? WHERE id = ?", (rel_url, vid_id))
    db.commit()
    return jsonify(build_public_payload(db))


@app.route("/api/admin/students/<username>/reset", methods=["POST"])
@require_admin
def api_reset_student(username: str):
    db = get_db()
    db.execute("DELETE FROM watch_progress WHERE username = ?", (username,))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/admin/backup", methods=["GET"])
@require_admin
def api_backup():
    db = get_db()
    payload = build_public_payload(db)
    payload["students"] = api_admin_overview().get_json()["students"]
    return jsonify(payload)


@app.route("/api/health", methods=["GET"])
def api_health():
    return jsonify({"ok": True, "db": "postgres" if USE_POSTGRES else os.path.exists(DB_PATH)})



@app.route("/uploads/<path:filename>")
def serve_upload(filename: str):
    return send_from_directory(UPLOADS_DIR, filename)

@app.route("/")
def serve_index():
    return send_from_directory(STATIC_DIR, "index.html")


init_db()


def _load_secret_key():
    # Every serverless instance must sign sessions with the same key, otherwise
    # admin logins are rejected by other instances and saves silently fail.
    if os.environ.get("VCC_SECRET_KEY"):
        return
    conn = db_connect(DB_PATH)
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = 'flask_secret_key'").fetchone()
        if row:
            app.config["SECRET_KEY"] = row["value"]
    finally:
        conn.close()


_load_secret_key()



@app.route("/api/inquiries", methods=["POST"])
def api_create_inquiry():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()[:80]
    phone = (data.get("phone") or "").strip()[:24]
    course = (data.get("course") or "Programming").strip()[:80]
    preferred_time = (data.get("preferred_time") or "Evening 5:00 PM").strip()[:60]
    message = (data.get("message") or "").strip()[:300]
    if not name or len(phone) < 8:
        return jsonify({"error": "Please enter your name and valid phone/WhatsApp number."}), 400
    db = get_db()
    cnt = db.execute("SELECT COUNT(*) FROM inquiries").fetchone()[0] + 1001
    ticket_no = f"VCC-{cnt}"
    db.execute(
        "INSERT INTO inquiries(id, ticket_no, name, phone, course, preferred_time, message, status, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        ("inq-" + secrets.token_hex(4), ticket_no, name, phone, course, preferred_time, message, "New", now_stamp()),
    )
    db.commit()
    return jsonify({"ok": True, "ticket_no": ticket_no, "name": name, "course": course})


@app.route("/api/admin/inquiries", methods=["GET"])
@require_admin
def api_admin_inquiries():
    db = get_db()
    rows = [dict(r) for r in db.execute("SELECT * FROM inquiries ORDER BY rowid DESC")]
    return jsonify({"inquiries": rows})


@app.route("/api/admin/inquiries/<inq_id>", methods=["PUT"])
@require_admin
def api_admin_update_inquiry(inq_id: str):
    data = request.get_json(silent=True) or {}
    status = data.get("status", "New")
    if status not in {"New", "Called", "Demo Done", "Enrolled"}:
        return jsonify({"error": "Invalid inquiry status"}), 400
    db = get_db()
    db.execute("UPDATE inquiries SET status = ? WHERE id = ?", (status, inq_id))
    db.commit()
    rows = [dict(r) for r in db.execute("SELECT * FROM inquiries ORDER BY rowid DESC")]
    return jsonify({"inquiries": rows})


@app.route("/api/admin/inquiries/<inq_id>", methods=["DELETE"])
@require_admin
def api_admin_delete_inquiry(inq_id: str):
    db = get_db()
    db.execute("DELETE FROM inquiries WHERE id = ?", (inq_id,))
    db.commit()
    rows = [dict(r) for r in db.execute("SELECT * FROM inquiries ORDER BY rowid DESC")]
    return jsonify({"inquiries": rows})


@app.route("/api/certificates/verify/<cert_id>", methods=["GET"])
def api_verify_certificate(cert_id: str):
    db = get_db()
    row = db.execute("SELECT * FROM certificates WHERE UPPER(cert_id) = UPPER(?)", (cert_id.strip(),)).fetchone()
    if not row:
        return jsonify({"found": False, "error": "Certificate ID not found."}), 404
    return jsonify({"found": True, "certificate": dict(row)})


@app.route("/api/admin/certificates", methods=["GET", "POST"])
@require_admin
def api_admin_certificates():
    db = get_db()
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        cert_id = (data.get("cert_id") or "").strip().upper()
        student_name = (data.get("student_name") or "").strip()[:80]
        course = (data.get("course") or "Programming").strip()[:80]
        completed_on = (data.get("completed_on") or datetime.now().strftime("%d %b %Y")).strip()[:40]
        grade = (data.get("grade") or "A+").strip()[:10]
        if not cert_id or not student_name:
            return jsonify({"error": "Certificate ID and student name are required."}), 400
        db.execute(
            "INSERT OR REPLACE INTO certificates(cert_id, student_name, course, completed_on, grade, issued_by) VALUES(?,?,?,?,?,?)",
            (cert_id, student_name, course, completed_on, grade, "Veer Sir"),
        )
        db.commit()
    rows = [dict(r) for r in db.execute("SELECT * FROM certificates ORDER BY rowid DESC")]
    return jsonify({"certificates": rows})


@app.route("/api/projects", methods=["GET"])
def api_public_projects():
    db = get_db()
    rows = [dict(r) for r in db.execute("SELECT * FROM projects ORDER BY rowid DESC")]
    return jsonify({"projects": rows})


@app.route("/api/admin/projects", methods=["POST"])
@require_admin
def api_admin_add_project():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()[:100]
    student_name = (data.get("student_name") or "").strip()[:80]
    course = (data.get("course") or "Design").strip()[:60]
    description = (data.get("description") or "").strip()[:260]
    image = (data.get("image") or "/assets/cls-design.png").strip()
    if not title or not student_name:
        return jsonify({"error": "Project title and student name are required."}), 400
    db = get_db()
    db.execute(
        "INSERT INTO projects(id, student_name, course, title, description, image, created_at) VALUES(?,?,?,?,?,?,?)",
        ("prj-" + secrets.token_hex(4), student_name, course, title, description, image, datetime.now().strftime("%d %b %Y")),
    )
    db.commit()
    rows = [dict(r) for r in db.execute("SELECT * FROM projects ORDER BY rowid DESC")]
    return jsonify({"projects": rows})


@app.route("/api/admin/change-password", methods=["POST"])
@require_admin
def api_admin_change_password():
    data = request.get_json(silent=True) or {}
    new_pw = data.get("new_password") or ""
    if len(new_pw) < 6:
        return jsonify({"error": "New password must be at least 6 characters."}), 400
    db = get_db()
    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('admin_password_hash', ?)", (hash_password(new_pw),))
    db.commit()
    return jsonify({"ok": True})




@app.route("/api/admin/projects/<prj_id>", methods=["PUT"])
@require_admin
def api_admin_update_project(prj_id: str):
    data = request.get_json(silent=True) or {}
    db = get_db()
    row = db.execute("SELECT image FROM projects WHERE id = ?", (prj_id,)).fetchone()
    if not row:
        return jsonify({"error": "Project not found"}), 404
    image_url = (data.get("image") or "").strip() or row["image"]
    if not is_safe_url(image_url):
        return jsonify({"error": "Invalid image URL"}), 400
    db.execute(
        "UPDATE projects SET student_name=?, course=?, title=?, description=?, image=? WHERE id=?",
        (
            (data.get("student_name") or "").strip()[:80],
            (data.get("course") or "Design").strip()[:60],
            (data.get("title") or "").strip()[:100],
            (data.get("description") or "").strip()[:260],
            image_url,
            prj_id,
        ),
    )
    db.commit()
    rows = [dict(r) for r in db.execute("SELECT * FROM projects ORDER BY rowid DESC")]
    return jsonify({"projects": rows})


@app.route("/api/admin/projects/<prj_id>", methods=["DELETE"])
@require_admin
def api_admin_delete_project(prj_id: str):
    db = get_db()
    db.execute("DELETE FROM projects WHERE id = ?", (prj_id,))
    db.commit()
    rows = [dict(r) for r in db.execute("SELECT * FROM projects ORDER BY rowid DESC")]
    return jsonify({"projects": rows})


@app.route("/api/admin/projects/<prj_id>/image", methods=["POST"])
@require_admin
def api_upload_project_image(prj_id: str):
    try:
        rel_url = save_uploaded_image(f"prj-{prj_id}", request.files.get("file"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    db = get_db()
    db.execute("UPDATE projects SET image = ? WHERE id = ?", (rel_url, prj_id))
    db.commit()
    rows = [dict(r) for r in db.execute("SELECT * FROM projects ORDER BY rowid DESC")]
    return jsonify({"projects": rows})


@app.route("/api/admin/students/<username>/password", methods=["POST"])
@require_admin
def api_admin_reset_student_password(username: str):
    data = request.get_json(silent=True) or {}
    new_pw = data.get("new_password") or ""
    if len(new_pw) < 6:
        return jsonify({"error": "Password must be at least 6 characters."}), 400
    db = get_db()
    if not db.execute("SELECT 1 FROM students WHERE username = ?", (username,)).fetchone():
        return jsonify({"error": "Student not found"}), 404
    db.execute("UPDATE students SET password_hash = ? WHERE username = ?", (hash_password(new_pw), username))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/admin/credentials", methods=["POST"])
@require_admin
def api_admin_update_credentials():
    data = request.get_json(silent=True) or {}
    new_email = (data.get("new_email") or "").strip().lower()
    new_pw = data.get("new_password") or ""
    db = get_db()
    if new_email:
        if "@" not in new_email or len(new_email) < 5:
            return jsonify({"error": "Enter a valid admin email ID."}), 400
        db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('admin_email', ?)", (new_email,))
    if new_pw:
        if len(new_pw) < 6:
            return jsonify({"error": "New password must be at least 6 characters."}), 400
        db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('admin_password_hash', ?)", (hash_password(new_pw),))
    db.commit()
    cur_email = db.execute("SELECT value FROM settings WHERE key = 'admin_email'").fetchone()
    return jsonify({"ok": True, "admin_email": cur_email["value"] if cur_email else ADMIN_EMAIL})




@app.route("/api/admin/reviews/<rev_id>/approve", methods=["PUT"])
@require_admin
def api_admin_approve_review(rev_id: str):
    data = request.get_json(silent=True) or {}
    approved = 1 if data.get("approved", True) else 0
    db = get_db()
    db.execute("UPDATE reviews SET approved = ? WHERE id = ?", (approved, rev_id))
    db.commit()
    return jsonify(build_public_payload(db))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
