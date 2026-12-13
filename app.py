"""TalentDesk - recruitment database with Admin and Employee logins."""
import csv
import io
import os
import re
import secrets
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from resume import extract_text, parse_jd, parse_resume

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("TALENTDESK_DATA") or os.path.join(BASE, "data")
UPLOADS = os.path.join(DATA, "uploads")
STAGING = os.path.join(DATA, "staging")
PHOTOS = os.path.join(DATA, "photos")
DB_PATH = os.path.join(DATA, "talentdesk.db")
for folder in (UPLOADS, STAGING, PHOTOS):
    os.makedirs(folder, exist_ok=True)
HOSTED = bool(os.environ.get("PYTHONANYWHERE_DOMAIN") or os.environ.get("TALENTDESK_HOSTED"))

STATUSES = ["New", "Contacted", "Screening", "Shared with Client", "Interview",
            "Selected", "Offered", "Joined", "On Hold", "Rejected", "Not Interested"]
ALLOWED = {"pdf", "doc", "docx", "rtf", "txt", "jpg", "jpeg", "png", "xls", "xlsx"}
PROFILE_FIELDS = ("name", "designation", "phone", "email", "city", "address", "joined_on",
                  "emergency_contact", "about")
IST = timezone(timedelta(hours=5, minutes=30))


def private_value(filename, make):
    path = os.path.join(DATA, filename)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(make())
    except FileExistsError:
        pass
    with open(path) as f:
        return f.read().strip()


app = Flask(__name__)
app.config.update(
    SECRET_KEY=private_value("secret.key", lambda: secrets.token_hex(32)),
    MAX_CONTENT_LENGTH=10 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=HOSTED,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=10),
)
IDLE_SECONDS = 30 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','employee')),
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY, client TEXT NOT NULL, title TEXT NOT NULL, location TEXT,
  experience TEXT, budget TEXT, openings INTEGER DEFAULT 1, description TEXT,
  status TEXT NOT NULL DEFAULT 'Open', created TEXT);
CREATE TABLE IF NOT EXISTS candidates(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT NOT NULL, phone_key TEXT NOT NULL,
  email TEXT, linkedin TEXT, skills TEXT, experience REAL, location TEXT, company TEXT,
  current_ctc TEXT, expected_ctc TEXT, notice TEXT, status TEXT NOT NULL,
  job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  added_by INTEGER REFERENCES users(id), created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, candidate_id INTEGER REFERENCES candidates(id) ON DELETE CASCADE,
  job_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE, label TEXT NOT NULL,
  filename TEXT NOT NULL, stored TEXT NOT NULL, content TEXT,
  uploaded_by INTEGER REFERENCES users(id), created TEXT);
CREATE TABLE IF NOT EXISTS history(
  id INTEGER PRIMARY KEY, candidate_id INTEGER REFERENCES candidates(id) ON DELETE CASCADE,
  status TEXT, note TEXT, user_id INTEGER REFERENCES users(id), created TEXT);
CREATE TABLE IF NOT EXISTS earnings(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  candidate_id INTEGER REFERENCES candidates(id) ON DELETE SET NULL,
  description TEXT NOT NULL, amount INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'Earned',
  created TEXT, paid_on TEXT);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, user_id INTEGER, who TEXT, action TEXT, ip TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS failures(username TEXT, at REAL);
"""
# Columns added after version 1. Existing data is kept.
NEW_COLUMNS = {
    "users": {"designation": "TEXT", "phone": "TEXT", "email": "TEXT", "city": "TEXT", "address": "TEXT",
              "joined_on": "TEXT", "emergency_contact": "TEXT", "about": "TEXT", "photo": "TEXT",
              "must_change": "INTEGER NOT NULL DEFAULT 0"},
    "jobs": {"skills": "TEXT", "incentive": "INTEGER NOT NULL DEFAULT 0"},
}


def connect():
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def migrate():
    con = connect()
    con.executescript(SCHEMA)
    for table, columns in NEW_COLUMNS.items():
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    con.commit()
    con.close()


migrate()


def db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(_):
    if "db" in g:
        g.pop("db").close()


def q(sql, args=(), one=False):
    rows = db().execute(sql, args).fetchall()
    return (rows[0] if rows else None) if one else rows


def run(sql, args=()):
    cur = db().execute(sql, args)
    db().commit()
    return cur.lastrowid


def insert(table, data):
    return run(f"INSERT INTO {table}({','.join(data)}) VALUES({','.join('?' * len(data))})", list(data.values()))


def update(table, row_id, data):
    run(f"UPDATE {table} SET {','.join(k + '=?' for k in data)} WHERE id=?", [*data.values(), row_id])


def now():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M")


def field(name, limit=500):
    return request.form.get(name, "").strip()[:limit]


def amount(name):
    text = field(name, 12).replace(",", "").replace("₹", "")
    return int(text) if text.isdigit() and int(text) <= 10_000_000 else None


def log(action):
    user = g.get("user")
    insert("audit", {"user_id": user["id"] if user else None, "who": user["name"] if user else "-",
                     "action": action[:300], "ip": request.remote_addr, "created": now()})


# ---------- security ----------
def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def password_problem(pw):
    if len(pw) < 8 or not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        return "Password needs at least 8 characters with letters and numbers."
    return ""


@app.before_request
def guard():
    g.user = None
    if request.endpoint == "static":
        return
    if request.method == "POST":
        sent = request.form.get("csrf", "")
        if not sent or not secrets.compare_digest(sent.encode(), session.get("csrf", "").encode()):
            abort(400, "Your session expired. Go back, refresh the page and try again.")
    if session.get("uid"):
        user = q("SELECT * FROM users WHERE id=? AND active=1", (session["uid"],), one=True)
        idle = time.time() - session.get("seen", 0)
        # A password change signs out every older session; so does 30 minutes of no use.
        if user and session.get("pw") == user["password"][-16:] and idle < IDLE_SECONDS:
            g.user = user
            session["seen"] = time.time()
        else:
            session.clear()
            if idle >= IDLE_SECONDS:
                flash("You were signed out after 30 minutes of no activity.", "error")
    if request.endpoint != "setup" and not q("SELECT 1 FROM users LIMIT 1", one=True):
        return redirect(url_for("setup"))
    if g.user and g.user["must_change"] and request.endpoint not in ("password", "logout", "photo"):
        flash("Please choose your own password before you continue.", "error")
        return redirect(url_for("password"))


@app.after_request
def headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.endpoint != "document":
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    if HOSTED:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.endpoint != "static":
        resp.headers["Cache-Control"] = "no-store"
    return resp


def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not g.user:
            return redirect(url_for("login"))
        return fn(*a, **kw)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapper(*a, **kw):
        if g.user["role"] != "admin":
            abort(403, "Only the Admin can do this.")
        return fn(*a, **kw)
    return wrapper


def is_admin():
    return g.user["role"] == "admin"


def rupees(n):
    s = str(abs(int(n or 0)))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        s = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head) + "," + tail
    return "₹" + s


app.jinja_env.filters["rupees"] = rupees
app.jinja_env.filters["slug"] = lambda t: re.sub(r"\W+", "-", str(t).lower())
app.jinja_env.filters["initials"] = lambda n: "".join(w[0] for w in str(n).split()[:2]).upper()
app.jinja_env.globals.update(csrf_token=csrf_token, STATUSES=STATUSES)


def sign_in(user):
    session.clear()
    session.permanent = True
    session["uid"] = user["id"]
    session["pw"] = user["password"][-16:]
    session["seen"] = time.time()


@app.route("/setup", methods=["GET", "POST"])
def setup():
    if q("SELECT 1 FROM users LIMIT 1", one=True):
        return redirect(url_for("login"))
    # Online, a code from a private file stops a stranger from claiming the Admin account.
    code = private_value("setup_code.txt", lambda: secrets.token_hex(4)) if HOSTED else None
    if request.method == "POST":
        name, username, pw = field("name"), field("username", 50), request.form.get("password", "")
        if code and not secrets.compare_digest(field("code").encode(), code.encode()):
            flash("Setup code is wrong. Open data/setup_code.txt on your server.", "error")
        elif not name or not username or password_problem(pw):
            flash(password_problem(pw) or "Fill every box.", "error")
        else:
            db().execute("BEGIN IMMEDIATE")
            if not q("SELECT 1 FROM users LIMIT 1", one=True):
                db().execute("INSERT INTO users(name,username,password,role) VALUES(?,?,?,'admin')",
                             (name, username, generate_password_hash(pw)))
            db().commit()
            flash("Admin account created. Please sign in.", "ok")
            return redirect(url_for("login", role="admin"))
    return render_template("setup.html", need_code=bool(code))


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("dashboard"))
    role = request.values.get("role", "employee")
    role = role if role in ("admin", "employee") else "employee"
    if request.method == "POST":
        username = field("username", 50)
        key = username.lower()
        run("DELETE FROM failures WHERE at<?", (time.time() - 900,))
        fails = q("SELECT COUNT(*) n FROM failures WHERE username=?", (key,), one=True)["n"]
        user = q("SELECT * FROM users WHERE username=? AND active=1", (username,), one=True)
        if fails >= 5:
            flash("Too many wrong attempts. Wait 15 minutes.", "error")
        elif user and user["role"] == role and check_password_hash(user["password"], request.form.get("password", "")):
            run("DELETE FROM failures WHERE username=?", (key,))
            sign_in(user)
            g.user = user
            log("Signed in")
            return redirect(url_for("dashboard"))
        else:
            insert("failures", {"username": key, "at": time.time()})
            log(f"Failed sign-in for '{username}'")
            flash(f"Wrong username or password for {role.title()} sign in.", "error")
    return render_template("login.html", role=role)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- files ----------
def clean_name(file):
    name = os.path.basename(file.filename.replace("\\", "/"))[-150:]
    return name, name.rsplit(".", 1)[-1].lower() if "." in name else ""


def looks_like(path, ext):
    """Check the first bytes so a renamed file cannot pose as another type."""
    with open(path, "rb") as f:
        head = f.read(8)
    magic = {"pdf": b"%PDF", "png": b"\x89PNG", "jpg": b"\xff\xd8\xff", "jpeg": b"\xff\xd8\xff",
             "docx": b"PK", "xlsx": b"PK", "doc": b"\xd0\xcf\x11\xe0", "xls": b"\xd0\xcf\x11\xe0",
             "rtf": b"{\\rtf"}
    return head.startswith(magic.get(ext, b""))


def keep_file(file, folder):
    """Save an upload under a random name. Returns (original, stored, ext) or None."""
    if not file or not file.filename:
        return None
    name, ext = clean_name(file)
    if ext not in ALLOWED:
        flash(f"'{name}' was not uploaded. Allowed types: {', '.join(sorted(ALLOWED))}.", "error")
        return None
    stored = f"{secrets.token_hex(16)}.{ext}"
    path = os.path.join(folder, stored)
    file.save(path)
    if not looks_like(path, ext):
        os.remove(path)
        flash(f"'{name}' is not a real {ext.upper()} file, so it was not uploaded.", "error")
        return None
    return name, stored, ext


def add_document(name, stored, ext, label, candidate_id=None, job_id=None):
    insert("documents", {"candidate_id": candidate_id, "job_id": job_id, "label": label, "filename": name,
                         "stored": stored, "content": extract_text(os.path.join(UPLOADS, stored), ext),
                         "uploaded_by": g.user["id"], "created": now()})
    log(f"Uploaded '{name}'")


def save_upload(file, label, candidate_id=None, job_id=None):
    kept = keep_file(file, UPLOADS)
    if kept:
        add_document(*kept, label, candidate_id, job_id)


def stage(file):
    """Hold a file while the user checks the auto-filled form."""
    for old in os.scandir(STAGING):
        if time.time() - old.stat().st_mtime > 86400:
            os.remove(old.path)
    kept = keep_file(file, STAGING)
    if not kept:
        return None, ""
    name, stored, ext = kept
    token = secrets.token_hex(8)
    session["staged"] = {**dict(list(session.get("staged", {}).items())[-4:]), token: [name, stored, ext]}
    return token, extract_text(os.path.join(STAGING, stored), ext)


def attach_staged(label, candidate_id=None, job_id=None):
    token = field("staged", 40)
    item = session.get("staged", {}).get(token)
    if not item:
        return False
    name, stored, ext = item
    source = os.path.join(STAGING, stored)
    if not os.path.exists(source):
        return False
    os.replace(source, os.path.join(UPLOADS, stored))
    add_document(name, stored, ext, label, candidate_id, job_id)
    session["staged"] = {k: v for k, v in session["staged"].items() if k != token}
    return True


def remove_files(where, args):
    for d in q(f"SELECT stored FROM documents WHERE {where}", args):
        try:
            os.remove(os.path.join(UPLOADS, d["stored"]))
        except FileNotFoundError:
            pass


@app.route("/documents/<int:did>")
@login_required
def document(did):
    d = q("SELECT * FROM documents WHERE id=?", (did,), one=True) or abort(404)
    inline = d["stored"].endswith((".pdf", ".jpg", ".jpeg", ".png")) and "download" not in request.args
    log(f"Opened document '{d['filename']}'")
    return send_file(os.path.join(UPLOADS, d["stored"]), as_attachment=not inline, download_name=d["filename"])


@app.route("/documents/<int:did>/edit", methods=["POST"])
@admin_required
def document_edit(did):
    d = q("SELECT * FROM documents WHERE id=?", (did,), one=True) or abort(404)
    if request.form.get("action") == "delete":
        remove_files("id=?", (did,))
        run("DELETE FROM documents WHERE id=?", (did,))
        log(f"Deleted document '{d['filename']}'")
        flash("Document deleted.", "ok")
    elif field("label", 80):
        update("documents", did, {"label": field("label", 80)})
        flash("Document renamed.", "ok")
    if d["candidate_id"]:
        return redirect(url_for("candidate", cid=d["candidate_id"]))
    return redirect(url_for("job", jid=d["job_id"]))


# ---------- earnings ----------
def sync_earning(cid):
    """One earning per joined candidate, for the employee who added them."""
    c = q("SELECT c.*, j.client, j.title, j.incentive, u.role FROM candidates c"
          " LEFT JOIN jobs j ON j.id=c.job_id JOIN users u ON u.id=c.added_by WHERE c.id=?", (cid,), one=True)
    if not c:
        return
    have = q("SELECT * FROM earnings WHERE candidate_id=?", (cid,), one=True)
    if c["status"] != "Joined":
        run("DELETE FROM earnings WHERE candidate_id=? AND status='Earned'", (cid,))
    elif not have and c["role"] == "employee" and c["incentive"]:
        insert("earnings", {"user_id": c["added_by"], "candidate_id": cid, "amount": c["incentive"],
                            "description": f"{c['name']} joined {c['client']} ({c['title']})", "created": now()})
        log(f"Earning {rupees(c['incentive'])} added for candidate #{cid}")


def money(user_id=None):
    where, args = ("WHERE user_id=?", (user_id,)) if user_id else ("", ())
    r = q("SELECT COALESCE(SUM(amount),0) total, COALESCE(SUM(CASE WHEN status='Paid' THEN amount END),0) paid"
          f" FROM earnings {where}", args, one=True)
    return {"total": r["total"], "paid": r["paid"], "due": r["total"] - r["paid"]}


def earning_rows(user_id=None):
    where, args = ("WHERE e.user_id=?", (user_id,)) if user_id else ("", ())
    return q(f"SELECT e.*, u.name FROM earnings e JOIN users u ON u.id=e.user_id {where}"
             " ORDER BY e.status='Paid', e.id DESC", args)


@app.route("/earnings", methods=["GET", "POST"])
@login_required
def earnings():
    if request.method == "POST":
        if not is_admin():
            abort(403, "Only the Admin can do this.")
        uid, value, text = field("user_id", 10), amount("amount"), field("description", 200)
        if uid.isdigit() and value and text and q("SELECT 1 FROM users WHERE id=? AND role='employee'", (uid,), one=True):
            insert("earnings", {"user_id": int(uid), "amount": value, "description": text, "created": now()})
            log(f"Added earning {rupees(value)} for user #{uid}")
            flash("Amount added.", "ok")
        else:
            flash("Choose an employee, an amount and a reason.", "error")
        return redirect(url_for("earnings"))
    mine = None if is_admin() else g.user["id"]
    return render_template("earnings.html", rows=earning_rows(mine), m=money(mine),
                           people=q("SELECT id,name FROM users WHERE role='employee' ORDER BY name") if is_admin() else [])


@app.route("/earnings/<int:eid>", methods=["POST"])
@admin_required
def earning_update(eid):
    e = q("SELECT * FROM earnings WHERE id=?", (eid,), one=True) or abort(404)
    action = request.form.get("action")
    if action == "delete":
        run("DELETE FROM earnings WHERE id=?", (eid,))
    elif action in ("paid", "unpaid"):
        update("earnings", eid, {"status": "Paid" if action == "paid" else "Earned",
                                 "paid_on": now() if action == "paid" else None})
    elif amount("amount") is not None:
        update("earnings", eid, {"amount": amount("amount")})
    else:
        flash("Enter a whole number amount.", "error")
        return redirect(url_for("earnings"))
    log(f"Earning #{eid} ({rupees(e['amount'])}): {action}")
    flash("Earnings updated.", "ok")
    return redirect(url_for("earnings"))


# ---------- dashboard ----------
CANDIDATE_SQL = ("SELECT c.*, j.title job_title, j.client, u.name adder FROM candidates c"
                 " LEFT JOIN jobs j ON j.id=c.job_id LEFT JOIN users u ON u.id=c.added_by")


@app.route("/")
@login_required
def dashboard():
    if not is_admin():
        return render_template("home_employee.html", m=money(g.user["id"]), rows=earning_rows(g.user["id"]),
                               jobs=q("SELECT id,title,client FROM jobs WHERE status='Open' ORDER BY id DESC"))
    counts = {r["status"]: r["n"] for r in q("SELECT status, COUNT(*) n FROM candidates GROUP BY status")}
    top = max(counts.values(), default=1)
    today = datetime.now(IST)
    months = []
    for back in range(5, -1, -1):
        y, m = divmod(today.year * 12 + today.month - 1 - back, 12)
        n = q("SELECT COUNT(*) n FROM candidates WHERE substr(created,1,7)=?", (f"{y}-{m + 1:02d}",), one=True)["n"]
        months.append({"label": datetime(y, m + 1, 1).strftime("%b"), "n": n})
    peak = max([x["n"] for x in months] + [1])
    for x in months:
        x["h"] = round(100 * x["n"] / peak)
    team = q("SELECT u.id, u.name, u.photo, u.designation,"
             " (SELECT COUNT(*) FROM candidates c WHERE c.added_by=u.id) added,"
             " (SELECT COUNT(*) FROM candidates c WHERE c.added_by=u.id AND c.status='Joined') joined,"
             " (SELECT COALESCE(SUM(amount),0) FROM earnings e WHERE e.user_id=u.id) earned"
             " FROM users u WHERE u.role='employee' AND u.active=1 ORDER BY joined DESC, added DESC")
    return render_template(
        "home_admin.html", counts=counts, total=sum(counts.values()), months=months, team=team, m=money(),
        pipeline=[{"s": s, "n": counts.get(s, 0), "w": round(100 * counts.get(s, 0) / top)} for s in STATUSES],
        open_jobs=q("SELECT COUNT(*) n, COALESCE(SUM(openings),0) o FROM jobs WHERE status='Open'", one=True),
        recent=q(CANDIDATE_SQL + " ORDER BY c.updated DESC, c.id DESC LIMIT 6"),
        activity=q("SELECT * FROM audit ORDER BY id DESC LIMIT 8"))


# ---------- candidates ----------
def search():
    sql = CANDIDATE_SQL + " WHERE 1=1"
    args = []
    cols = ["c.name", "c.phone", "c.email", "c.linkedin", "c.skills", "c.location", "c.company"]
    for word in request.args.get("q", "").split()[:8]:
        like = "%" + word.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
        parts = [f"{c} LIKE ? ESCAPE '\\'" for c in cols]
        parts.append("EXISTS(SELECT 1 FROM documents d WHERE d.candidate_id=c.id AND d.content LIKE ? ESCAPE '\\')")
        sql += " AND (" + " OR ".join(parts) + ")"
        args += [like] * len(parts)
    for key, clause in (("status", "c.status=?"), ("job", "c.job_id=?"),
                        ("minexp", "c.experience>=?"), ("maxexp", "c.experience<=?")):
        if request.args.get(key):
            sql += " AND " + clause
            args.append(request.args[key])
    if request.args.get("mine"):
        sql += " AND c.added_by=?"
        args.append(g.user["id"])
    return q(sql + " ORDER BY c.updated DESC, c.id DESC", args)


@app.route("/candidates")
@login_required
def candidates():
    rows = search()
    page = max(request.args.get("page", 1, type=int), 1)
    pages = max((len(rows) + 49) // 50, 1)
    keep = {k: v for k, v in request.args.items() if k != "page"}
    return render_template("candidates.html", rows=rows[(page - 1) * 50:page * 50], total=len(rows),
                           page=page, pages=pages, keep=keep,
                           jobs=q("SELECT id,title,client FROM jobs ORDER BY id DESC"))


def can_edit(c):
    # Joined profiles decide pay, so only the Admin may change them.
    return is_admin() or (c["added_by"] == g.user["id"] and c["status"] != "Joined")


def clean_linkedin(link):
    link = re.sub(r"^(https?://)?([a-z]+\.)?linkedin\.com/(in/)?", "", link, flags=re.I).strip("/ @")
    return link.split("?")[0].split("/")[0]


def read_candidate(current):
    data = {k: field(k) for k in ("name", "phone", "email", "linkedin", "skills", "location",
                                  "company", "current_ctc", "expected_ctc", "notice")}
    digits = re.sub(r"\D", "", data["phone"])
    errors = []
    if not data["name"]:
        errors.append("Name is required.")
    if not 8 <= len(digits) <= 15:
        errors.append("Enter a valid phone number (8 to 15 digits).")
    data["phone_key"] = digits[-10:]
    if data["linkedin"]:
        link = clean_linkedin(data["linkedin"])
        if not re.fullmatch(r"[\w\-%.]+", link):
            errors.append("Enter a LinkedIn ID or profile link.")
        else:
            data["linkedin"] = "https://www.linkedin.com/in/" + link
    exp = field("experience", 10)
    try:
        data["experience"] = float(exp) if exp else None
        if exp and not 0 <= data["experience"] <= 60:
            raise ValueError
    except ValueError:
        errors.append("Experience must be a number of years, like 3.5.")
    job = field("job_id", 10)
    data["job_id"] = int(job) if job.isdigit() and q("SELECT 1 FROM jobs WHERE id=?", (job,), one=True) else None
    data["status"] = field("status") if field("status") in STATUSES else "New"
    if data["status"] == "Joined" and not is_admin():
        errors.append("Only the Admin can mark a candidate as Joined.")
    if current and is_admin() is False and data["job_id"] != current["job_id"] and current["status"] == "Joined":
        errors.append("Only the Admin can move a joined candidate.")
    return data, errors


def duplicate(phone_key, cid=None):
    if len(phone_key) < 8:
        return None
    return q("SELECT id,name FROM candidates WHERE phone_key=? AND id IS NOT ?", (phone_key, cid), one=True)


def form_jobs():
    return q("SELECT id,title,client FROM jobs ORDER BY status='Open' DESC, id DESC")


@app.route("/candidates/autofill", methods=["POST"])
@login_required
def candidate_autofill():
    job_id = field("job_id", 10)
    token, text = stage(request.files.get("resume"))
    if not token:
        flash("Choose a resume file first.", "error")
        return redirect(url_for("candidate_form"))
    jd_skills = [s.strip() for r in q("SELECT skills FROM jobs WHERE skills<>''") for s in r["skills"].split(",") if s.strip()]
    values = parse_resume(text, jd_skills)
    filled = len(values)
    values.update(job_id=int(job_id) if job_id.isdigit() else None, status="New")
    dup = duplicate(re.sub(r"\D", "", values.get("phone", ""))[-10:])
    if filled:
        flash(f"{filled} details were filled from the resume. Please check them, then press Save.", "ok")
    else:
        flash("Could not read this file (scanned or old .doc resumes can't be read). Type the details; the resume is attached.", "error")
    return render_template("candidate_form.html", c=None, v=values, jobs=form_jobs(), staged=token,
                           staged_name=session["staged"][token][0], dup=dup)


@app.route("/candidates/new", methods=["GET", "POST"])
@app.route("/candidates/<int:cid>/edit", methods=["GET", "POST"])
@login_required
def candidate_form(cid=None):
    c = None
    if cid:
        c = q("SELECT * FROM candidates WHERE id=?", (cid,), one=True) or abort(404)
        if not can_edit(c):
            abort(403, "You can't edit this profile. Ask the Admin.")
    values = dict(c) if c else {"job_id": request.args.get("job", type=int)}
    token = field("staged", 40) if request.method == "POST" else ""
    if request.method == "POST":
        data, errors = read_candidate(c)
        dup = duplicate(data["phone_key"], cid)
        if dup:
            errors.append(f"This phone number is already saved under {dup['name']}. Search for it instead.")
        if errors:
            for e in errors:
                flash(e, "error")
            values = request.form
        else:
            data["updated"] = now()
            if c:
                update("candidates", cid, data)
            else:
                data.update(added_by=g.user["id"], created=data["updated"])
                cid = insert("candidates", data)
            if not c or c["status"] != data["status"]:
                insert("history", {"candidate_id": cid, "status": data["status"],
                                   "note": "" if c else "Profile added", "user_id": g.user["id"], "created": now()})
            attach_staged("Resume", candidate_id=cid)
            save_upload(request.files.get("resume"), "Resume", candidate_id=cid)
            sync_earning(cid)
            log(f"{'Edited' if c else 'Added'} candidate #{cid}")
            flash("Profile saved.", "ok")
            return redirect(url_for("candidate", cid=cid))
    staged = session.get("staged", {}).get(token)
    return render_template("candidate_form.html", c=c, v=values, jobs=form_jobs(),
                           staged=token if staged else "", staged_name=staged[0] if staged else "")


@app.route("/candidates/<int:cid>")
@login_required
def candidate(cid):
    c = q(CANDIDATE_SQL + " WHERE c.id=?", (cid,), one=True) or abort(404)
    return render_template(
        "candidate.html", c=c, editable=can_edit(c),
        docs=q("SELECT * FROM documents WHERE candidate_id=? ORDER BY id DESC", (cid,)),
        history=q("SELECT h.*, u.name FROM history h LEFT JOIN users u ON u.id=h.user_id"
                  " WHERE candidate_id=? ORDER BY h.id DESC", (cid,)))


@app.route("/candidates/<int:cid>/status", methods=["POST"])
@login_required
def candidate_status(cid):
    c = q("SELECT * FROM candidates WHERE id=?", (cid,), one=True) or abort(404)
    status, note = field("status"), field("note", 1000)
    if status in STATUSES:
        if not is_admin() and "Joined" in (status, c["status"]):
            abort(403, "Only the Admin can set or change the Joined status.")
        update("candidates", cid, {"status": status, "updated": now()})
        insert("history", {"candidate_id": cid, "status": status, "note": note,
                           "user_id": g.user["id"], "created": now()})
        sync_earning(cid)
        log(f"Candidate #{cid} status: {status}")
        flash("Status updated.", "ok")
    return redirect(url_for("candidate", cid=cid))


@app.route("/candidates/<int:cid>/upload", methods=["POST"])
@login_required
def candidate_upload(cid):
    q("SELECT 1 FROM candidates WHERE id=?", (cid,), one=True) or abort(404)
    save_upload(request.files.get("file"), field("label", 80) or "Document", candidate_id=cid)
    update("candidates", cid, {"updated": now()})
    return redirect(url_for("candidate", cid=cid))


@app.route("/candidates/<int:cid>/delete", methods=["POST"])
@admin_required
def candidate_delete(cid):
    remove_files("candidate_id=?", (cid,))
    run("DELETE FROM earnings WHERE candidate_id=? AND status='Earned'", (cid,))
    run("DELETE FROM candidates WHERE id=?", (cid,))
    log(f"Deleted candidate #{cid}")
    flash("Profile deleted.", "ok")
    return redirect(url_for("candidates"))


# ---------- client JDs ----------
@app.route("/jobs")
@login_required
def jobs():
    rows = q("SELECT j.*, (SELECT COUNT(*) FROM candidates c WHERE c.job_id=j.id) n,"
             " (SELECT COUNT(*) FROM candidates c WHERE c.job_id=j.id AND c.status='Joined') joined FROM jobs j"
             " ORDER BY j.status='Open' DESC, j.id DESC")
    return render_template("jobs.html", rows=rows)


@app.route("/jobs/autofill", methods=["POST"])
@admin_required
def job_autofill():
    token, text = stage(request.files.get("file"))
    if not token:
        flash("Choose a JD file first.", "error")
        return redirect(url_for("job_form"))
    values = parse_jd(text)
    flash("Filled from the JD file. Check the details, set the employee amount, then Save." if values
          else "Could not read this file. Type the details; the file is attached.", "ok" if values else "error")
    return render_template("job_form.html", j=None, v=values, staged=token, staged_name=session["staged"][token][0])


@app.route("/jobs/new", methods=["GET", "POST"])
@app.route("/jobs/<int:jid>/edit", methods=["GET", "POST"])
@admin_required
def job_form(jid=None):
    j = (q("SELECT * FROM jobs WHERE id=?", (jid,), one=True) or abort(404)) if jid else None
    values = dict(j) if j else {}
    if request.method == "POST":
        data = {k: field(k) for k in ("client", "title", "location", "experience", "budget", "skills")}
        data["description"] = field("description", 20000)
        openings = field("openings", 5)
        data["openings"] = int(openings) if openings.isdigit() else 1
        data["status"] = field("status") if field("status") in ("Open", "On Hold", "Closed") else "Open"
        data["incentive"] = amount("incentive") or 0
        if not data["client"] or not data["title"]:
            flash("Client name and job title are required.", "error")
            values = request.form
        else:
            if j:
                update("jobs", jid, data)
            else:
                data["created"] = now()
                jid = insert("jobs", data)
            attach_staged("JD document", job_id=jid)
            save_upload(request.files.get("file"), "JD document", job_id=jid)
            if not (j and j["incentive"]):  # amount set for the first time: credit earlier joinings
                for c in q("SELECT id FROM candidates WHERE job_id=? AND status='Joined'", (jid,)):
                    sync_earning(c["id"])
            log(f"Saved JD #{jid}, employee amount {rupees(data['incentive'])}")
            flash("JD saved.", "ok")
            return redirect(url_for("job", jid=jid))
    return render_template("job_form.html", j=j, v=values, staged="", staged_name="")


@app.route("/jobs/<int:jid>")
@login_required
def job(jid):
    j = q("SELECT * FROM jobs WHERE id=?", (jid,), one=True) or abort(404)
    return render_template(
        "job.html", j=j,
        docs=q("SELECT * FROM documents WHERE job_id=? ORDER BY id DESC", (jid,)),
        rows=q("SELECT * FROM candidates WHERE job_id=? ORDER BY updated DESC", (jid,)))


@app.route("/jobs/<int:jid>/delete", methods=["POST"])
@admin_required
def job_delete(jid):
    remove_files("job_id=?", (jid,))
    run("DELETE FROM jobs WHERE id=?", (jid,))
    log(f"Deleted JD #{jid}")
    flash("JD deleted. Candidate profiles were kept.", "ok")
    return redirect(url_for("jobs"))


# ---------- team and profiles ----------
def read_profile():
    return {k: field(k, 1000 if k in ("address", "about") else 120) for k in PROFILE_FIELDS}


def save_photo(user):
    file = request.files.get("photo")
    if not file or not file.filename:
        return
    _, ext = clean_name(file)
    blob = file.read(2 * 1024 * 1024 + 1)
    good = ext in ("jpg", "jpeg") and blob.startswith(b"\xff\xd8\xff") or ext == "png" and blob.startswith(b"\x89PNG")
    if not good or len(blob) > 2 * 1024 * 1024:
        flash("Photo must be a JPG or PNG under 2 MB.", "error")
        return
    stored = f"{secrets.token_hex(16)}.{ext}"
    with open(os.path.join(PHOTOS, stored), "wb") as f:
        f.write(blob)
    if user["photo"]:
        try:
            os.remove(os.path.join(PHOTOS, user["photo"]))
        except FileNotFoundError:
            pass
    update("users", user["id"], {"photo": stored})


@app.route("/photo/<int:uid>")
@login_required
def photo(uid):
    if uid != g.user["id"] and not is_admin():
        abort(403)
    u = q("SELECT photo FROM users WHERE id=?", (uid,), one=True)
    if not u or not u["photo"]:
        abort(404)
    return send_file(os.path.join(PHOTOS, u["photo"]))


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        data = read_profile()
        data.pop("joined_on")
        if not is_admin():
            data.pop("designation")  # set by the Admin
        if not data["name"]:
            flash("Name is required.", "error")
        else:
            update("users", g.user["id"], data)
            save_photo(g.user)
            log("Updated own profile")
            flash("Profile saved.", "ok")
        return redirect(url_for("profile"))
    return render_template("profile.html", u=g.user)


@app.route("/users", methods=["GET", "POST"])
@admin_required
def users():
    if request.method == "POST":
        data = read_profile()
        username, pw = field("username", 50), request.form.get("password", "")
        role = field("role") if field("role") in ("admin", "employee") else "employee"
        if not data["name"] or not username or password_problem(pw):
            flash(password_problem(pw) or "Name and username are required.", "error")
        elif q("SELECT 1 FROM users WHERE username=?", (username,), one=True):
            flash("That username is already taken.", "error")
        else:
            data.update(username=username, password=generate_password_hash(pw), role=role, must_change=1)
            uid = insert("users", data)
            save_photo(q("SELECT * FROM users WHERE id=?", (uid,), one=True))
            log(f"Created {role} login '{username}'")
            flash(f"Login created for {data['name']}. They will set their own password at first sign in.", "ok")
            return redirect(url_for("user_page", uid=uid))
        return redirect(url_for("users"))
    rows = q("SELECT u.*, (SELECT COUNT(*) FROM candidates c WHERE c.added_by=u.id) added,"
             " (SELECT COALESCE(SUM(amount),0) FROM earnings e WHERE e.user_id=u.id) earned"
             " FROM users u ORDER BY u.active DESC, u.role, u.name")
    return render_template("users.html", rows=rows)


@app.route("/users/<int:uid>", methods=["GET", "POST"])
@admin_required
def user_page(uid):
    u = q("SELECT * FROM users WHERE id=?", (uid,), one=True) or abort(404)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "toggle":
            if uid == g.user["id"]:
                flash("You cannot disable your own login.", "error")
            else:
                update("users", uid, {"active": 0 if u["active"] else 1})
                log(f"{'Disabled' if u['active'] else 'Enabled'} login '{u['username']}'")
                flash("Login updated.", "ok")
        elif action == "reset":
            pw = request.form.get("password", "")
            if password_problem(pw):
                flash(password_problem(pw), "error")
            else:
                update("users", uid, {"password": generate_password_hash(pw), "must_change": int(uid != g.user["id"])})
                if uid == g.user["id"]:
                    sign_in(q("SELECT * FROM users WHERE id=?", (uid,), one=True))
                log(f"Reset password for '{u['username']}'")
                flash("Password changed.", "ok")
        else:
            data = read_profile()
            role = field("role")
            if uid != g.user["id"] and role in ("admin", "employee"):
                data["role"] = role
            if not data["name"]:
                flash("Name is required.", "error")
            else:
                update("users", uid, data)
                save_photo(u)
                log(f"Edited profile of '{u['username']}'")
                flash("Profile saved.", "ok")
        return redirect(url_for("user_page", uid=uid))
    return render_template("user.html", u=u, m=money(uid), rows=earning_rows(uid),
                           added=q("SELECT * FROM candidates WHERE added_by=? ORDER BY updated DESC LIMIT 20", (uid,)))


@app.route("/password", methods=["GET", "POST"])
@login_required
def password():
    if request.method == "POST":
        old, new = request.form.get("old", ""), request.form.get("new", "")
        if not check_password_hash(g.user["password"], old):
            flash("Current password is wrong.", "error")
        elif password_problem(new) or new == old:
            flash(password_problem(new) or "Choose a different password.", "error")
        else:
            update("users", g.user["id"], {"password": generate_password_hash(new), "must_change": 0})
            sign_in(q("SELECT * FROM users WHERE id=?", (g.user["id"],), one=True))
            log("Changed own password")
            flash("Password changed.", "ok")
            return redirect(url_for("dashboard"))
    return render_template("password.html")


# ---------- admin: activity, export, backup ----------
@app.route("/activity")
@admin_required
def activity():
    return render_template("activity.html", rows=q("SELECT * FROM audit ORDER BY id DESC LIMIT 300"))


@app.route("/export.csv")
@admin_required
def export():
    cols = ["name", "phone", "email", "linkedin", "skills", "experience", "location", "company",
            "current_ctc", "expected_ctc", "notice", "status", "client", "job_title", "adder",
            "created", "updated"]

    def safe(v):
        v = "" if v is None else str(v)
        return "'" + v if v.startswith(("=", "+", "-", "@", "\t", "\r")) else v

    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(cols)
    for r in search():
        w.writerow([safe(r[c]) for c in cols])
    log("Exported candidates to CSV")
    return send_file(io.BytesIO(out.getvalue().encode("utf-8-sig")), mimetype="text/csv",
                     as_attachment=True, download_name="candidates.csv")


@app.route("/backup", methods=["POST"])
@admin_required
def backup():
    log("Downloaded full backup")
    tmp = tempfile.TemporaryFile()
    with tempfile.TemporaryDirectory() as d:
        copy = os.path.join(d, "talentdesk.db")
        target = sqlite3.connect(copy)
        db().backup(target)
        target.close()
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(copy, "talentdesk.db")
            for folder in (UPLOADS, PHOTOS):
                for name in os.listdir(folder):
                    z.write(os.path.join(folder, name), f"{os.path.basename(folder)}/{name}")
    tmp.seek(0)
    return send_file(tmp, mimetype="application/zip", as_attachment=True,
                     download_name=f"talentdesk-backup-{datetime.now(IST):%Y-%m-%d}.zip")


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
def error(e):
    msg = "File is too big. Maximum size is 10 MB." if e.code == 413 else e.description
    return render_template("error.html", code=e.code, msg=msg), e.code


if __name__ == "__main__":
    print("\n  TalentDesk is running. Open http://127.0.0.1:5000 in your browser.\n  Keep this window open.\n")
    app.run(host="127.0.0.1", port=5000)
