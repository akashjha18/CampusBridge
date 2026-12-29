import hmac
import os
import smtplib
from datetime import date, datetime
from email.message import EmailMessage
from zipfile import BadZipFile, ZipFile

import mysql.connector
from dotenv import load_dotenv
from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   session, url_for)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFError, CSRFProtect
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from PIL import Image
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from werkzeug.security import check_password_hash, generate_password_hash
from database import db, execute, init_app, notify, query
from campus import NOTICE_CATEGORIES, campus, catalog, member, notices, unread_notifications
from accounts import create_staff, replace_password, valid_email
from demo import seed_demo
from lost_found_claims import lock_report, return_report
from uploads import cleanup_uploads, discard_upload, save_upload, send_upload

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY")
if not app.secret_key:
    raise RuntimeError("SECRET_KEY is missing. Add it to your .env file.")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE") == "1",
                  SESSION_COOKIE_NAME=os.getenv("SESSION_COOKIE_NAME", "session"),
                  MAX_CONTENT_LENGTH=11 * 1024 * 1024)
init_app(app)
app.register_blueprint(campus)
app.cli.add_command(create_staff)
app.cli.add_command(cleanup_uploads)
app.cli.add_command(seed_demo)

csrf = CSRFProtect(app)
limiter = Limiter(get_remote_address, app=app, storage_uri="memory://")
serializer = URLSafeTimedSerializer(app.secret_key)


@app.errorhandler(CSRFError)
def csrf_error(e):
    flash("Your session expired. Please try again.", "error")
    return redirect(url_for("login"))


@app.errorhandler(429)
def too_many_requests(e):
    flash("Too many attempts. Please wait a minute and try again.", "error")
    destination = {"claim_item": "lostandfound", "change_password": "campus.profile"}.get(request.endpoint, "login")
    return redirect(url_for(destination))


@app.errorhandler(413)
def file_too_large(e):
    flash("That file is too large. The limit is 10 MB.", "error")
    return redirect(url_for("lostandfound" if request.endpoint == "report_item" else "resources"))


# ---------- Upload validation ----------
ALLOWED_EXTENSIONS = {"pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx",
                      "txt", "png", "jpg", "jpeg"}
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP = b"PK\x03\x04"
FILE_SIGNATURES = {
    "pdf": [b"%PDF-"],
    "docx": [ZIP], "pptx": [ZIP], "xlsx": [ZIP],
    "doc": [OLE], "ppt": [OLE], "xls": [OLE],
    "png": [b"\x89PNG\r\n\x1a\n"],
    "jpg": [b"\xff\xd8\xff"], "jpeg": [b"\xff\xd8\xff"],
}
OFFICE_DOCUMENTS = {"docx": "word/document.xml", "pptx": "ppt/presentation.xml",
                    "xlsx": "xl/workbook.xml"}
IMAGE_FORMATS = {"png": "PNG", "jpg": "JPEG", "jpeg": "JPEG"}


def validate_upload(file, extensions=ALLOWED_EXTENSIONS):
    """Return an error message, or None if the file is acceptable."""
    name = file.filename or ""
    if "." not in name:
        return "The file needs an extension, like .pdf or .docx."
    ext = name.rsplit(".", 1)[1].lower()
    if ext not in extensions:
        return "Choose a supported file type."
    file.stream.seek(0, os.SEEK_END)
    size = file.stream.tell()
    file.stream.seek(0)
    if not 0 < size <= 10 * 1024 * 1024:
        return "Choose a nonempty file no larger than 10 MB."
    head = file.stream.read(2048)
    file.stream.seek(0)
    if ext == "txt":
        if b"\x00" in head:
            return "This does not look like a real text file."
    elif not any(head.startswith(sig) for sig in FILE_SIGNATURES[ext]):
        return "The file content does not match its type."
    try:
        if ext in IMAGE_FORMATS:
            with Image.open(file.stream, formats=[IMAGE_FORMATS[ext]]) as image:
                if image.width * image.height > 25_000_000:
                    return "Choose a photo with at most 25 million pixels."
                image.verify()
        elif ext in OFFICE_DOCUMENTS:
            with ZipFile(file.stream) as document:
                if not {"[Content_Types].xml", OFFICE_DOCUMENTS[ext]} <= set(document.namelist()):
                    return "The file is missing the expected Office document contents."
    except (BadZipFile, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return "The file could not be read as the selected type."
    finally:
        file.stream.seek(0)
    return None


# ---------- Database ----------
@app.before_request
def load_account():
    g.account = None
    if uid := session.get("user_id"):
        rows = query("""SELECT user_id, full_name, email, role, department, semester, active,
                               session_version, department_verified, requested_department
                        FROM users WHERE user_id = %s""", (uid,))
        if rows and rows[0]["active"] and session.get("session_version") == rows[0]["session_version"]:
            g.account = rows[0]
            session["role"] = g.account["role"]
            session["name"] = g.account["full_name"]
        else:
            session.clear()


@app.after_request
def secure_response(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if g.get("account"):
        response.cache_control.no_store = True
    return response


@app.errorhandler(mysql.connector.Error)
def handle_database_error(error):
    app.logger.error("Database operation failed (MySQL error %s)", error.errno)
    return "The database operation could not be completed. Please try again.", 503


# ---------- Home, login, register ----------
FEATURE_DESTINATIONS = {"lostandfound", "campus.teachers", "announcements"}


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/login", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def login():
    destination = request.args.get("next")
    if destination not in FEATURE_DESTINATIONS:
        destination = None

    if request.method == "POST":
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT * FROM users WHERE email = %s", (email,))
        user = cursor.fetchone()
        cursor.close()

        if user and user["active"] and check_password_hash(user["password"], password):
            session.clear()
            session["user_id"] = user["user_id"]
            session["name"] = user["full_name"]
            session["role"] = user["role"]
            session["session_version"] = user["session_version"]
            session["show_welcome"] = True
            return redirect(url_for(destination or "dashboard"))

        flash("Incorrect email or password. Please try again.", "error")
        return redirect(url_for("login", next=destination))

    return render_template("login.html", destination=destination)


@app.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def register():
    departments, semesters, _ = catalog()
    if request.method == "POST":
        name = request.form["name"].strip()
        email = request.form["email"].strip().lower()
        password = request.form["password"]
        department = request.form["department"]
        semester = request.form.get("semester") or None
        role = request.form["role"]

        if (not 1 <= len(name) <= 120 or not 8 <= len(password) <= 128
                or not valid_email(email)
                or department not in departments or role not in ("student", "teacher", "admin")):
            flash("Check your name, email, password, department and role.", "error")
            return redirect(url_for("register"))

        if role in ("teacher", "admin"):
            semester = None
            expected = os.getenv("TEACHER_CODE" if role == "teacher" else "ADMIN_CODE")
            code = request.form.get("access_code", request.form.get("teacher_code", ""))
            if not expected or not hmac.compare_digest(code.encode(), expected.encode()):
                flash("Invalid access code. Please ask your administrator.", "error")
                return redirect(url_for("register"))
        elif semester not in {str(number) for number in semesters}:
            flash("Please select your semester.", "error")
            return redirect(url_for("register"))

        try:
            execute(
                """INSERT INTO users (full_name, email, password, role, department, semester,
                                      department_verified, requested_department)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (name, email, generate_password_hash(password), role, department, semester,
                 role == "admin", department if role != "admin" else None)
            )
        except mysql.connector.IntegrityError:
            flash("An account with this email already exists.", "error")
            return redirect(url_for("register"))

        flash("Account created. You can log in now.", "success")
        return redirect(url_for("login"))

    return render_template("register.html", departments=departments, semesters=semesters,
                           allow_admin=bool(os.getenv("ADMIN_CODE")))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- Dashboard ----------
@app.route("/dashboard")
def dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))

    cursor = db.cursor(dictionary=True)
    cursor.execute("SELECT COUNT(*) AS n FROM resources WHERE approved = TRUE")
    resource_count = cursor.fetchone()["n"]
    cursor.execute("SELECT COUNT(*) AS n FROM question_papers")
    paper_count = cursor.fetchone()["n"]
    cursor.execute("SELECT COUNT(*) AS n FROM users WHERE active = TRUE AND role IN ('student', 'teacher')")
    user_count = cursor.fetchone()["n"]
    cursor.execute("""
        SELECT resource_id AS item_id, title, subject, uploaded_at, 'resource' AS kind
        FROM resources WHERE approved = TRUE
        UNION ALL
        SELECT paper_id, title, subject, uploaded_at, 'paper'
        FROM question_papers
        ORDER BY uploaded_at DESC
        LIMIT 5
    """)
    recent = cursor.fetchall()
    cursor.close()

    return render_template(
        "dashboard.html",
        resource_count=resource_count,
        paper_count=paper_count,
        user_count=user_count,
        recent=recent,
        announcements=notices(limit=3),
        department_names=catalog()[0],
        unread=unread_notifications(),
    )


@app.route("/dismiss-welcome", methods=["POST"])
def dismiss_welcome():
    session.pop("show_welcome", None)
    return "", 204


# ---------- Study resources ----------
@app.route("/resources")
def resources():
    if "user_id" not in session:
        return redirect(url_for("login"))

    cursor = db.cursor(dictionary=True)
    cursor.execute("""
        SELECT r.resource_id, r.title, r.subject, r.semester, r.resource_type,
               r.department, u.full_name AS uploaded_by, r.uploaded_at
        FROM resources r
        LEFT JOIN users u ON r.uploaded_by = u.user_id
        WHERE r.approved = TRUE
        ORDER BY r.uploaded_at DESC
    """)
    resource_rows = cursor.fetchall()

    cursor.execute("""
        SELECT q.paper_id, q.title, q.department, q.subject, q.semester,
               q.exam_type, q.exam_year, q.file_name, q.file_path,
               u.full_name AS uploaded_by, q.uploaded_at
        FROM question_papers q
        LEFT JOIN users u ON q.uploaded_by = u.user_id
        ORDER BY q.exam_year DESC, q.uploaded_at DESC
    """)
    question_papers = cursor.fetchall()
    cursor.close()

    departments, semesters, subjects = catalog()
    department_names = catalog(active=False)[0]
    records = resource_rows + question_papers
    filters = {
        "departments": dict(sorted({row["department"]: department_names.get(row["department"], row["department"])
                                    for row in records if row["department"]}.items(), key=lambda pair: pair[1])),
        "subjects": sorted({row["subject"] for row in records}, key=str.casefold),
        "semesters": sorted({int(row["semester"]) for row in records if str(row["semester"]).isdigit()}),
        "years": sorted({row["exam_year"] for row in question_papers}, reverse=True),
    }
    return render_template("resources.html", resources=resource_rows, departments=departments,
                           semesters=semesters, subjects=subjects, question_papers=question_papers,
                           filters=filters, department_names=department_names,
                           pending=query("SELECT title FROM resources WHERE approved = FALSE AND uploaded_by = %s",
                                         (session["user_id"],)))


@app.route("/upload-resource", methods=["POST"])
@limiter.limit("20 per hour")
def upload_resource():
    if "user_id" not in session:
        return redirect(url_for("login"))
    if not request.form.get("agree"):
        flash("Please confirm the upload rules.", "error")
        return redirect(url_for("resources"))

    title = request.form["title"].strip()
    subject = request.form["subject"].strip()
    semester = request.form["semester"]
    resource_type = request.form["resource_type"]
    departments, semesters, subjects = catalog()
    department = request.form.get("department", g.account["department"])
    if subject not in subjects:
        flash("Select an active subject from the academic catalog.", "error")
        return redirect(url_for("resources"))
    if (not 1 <= len(title) <= 180
            or department not in departments or semester not in {str(n) for n in semesters}
            or resource_type not in ("Notes", "Study Material", "Question Paper", "Assignment", "E-Book")):
        flash("Check the title, subject, department, semester and resource type.", "error")
        return redirect(url_for("resources"))

    file = request.files.get("file")
    error = "Please select a file." if not file or file.filename == "" else validate_upload(file)
    if error:
        flash(error, "error")
        return redirect(url_for("resources"))

    original, path = save_upload(file)

    try:
        uploaded = execute(
        """
        INSERT INTO resources
        (title, department, subject, semester, resource_type, file_name, file_path, uploaded_by, approved)
        SELECT %s, %s, s.name, %s, %s, %s, %s, %s, FALSE
        FROM subjects s WHERE s.name = %s AND s.active
        """,
            (title, department, semester, resource_type, original, path, session["user_id"], subject)
        )
    except mysql.connector.Error:
        discard_upload(path)
        raise
    if not uploaded:
        discard_upload(path)
        flash("That subject has been archived. Select another subject.", "error")
        return redirect(url_for("resources"))

    flash("Resource submitted for administrator approval.", "success")
    return redirect(url_for("resources"))


@app.route("/download-resource/<int:resource_id>")
def download_resource(resource_id):
    if "user_id" not in session:
        return redirect(url_for("login"))

    cursor = db.cursor(dictionary=True)
    cursor.execute("SELECT file_path, file_name FROM resources WHERE resource_id = %s AND (approved OR %s)",
                   (resource_id, g.account["role"] == "admin"))
    row = cursor.fetchone()
    cursor.close()

    response = send_upload(row["file_path"], as_attachment=True, download_name=row["file_name"]) if row else None
    if response is None:
        flash("This file is not available.", "error")
        return redirect(url_for("resources"))

    return response


@app.route("/upload-question-paper", methods=["POST"])
@limiter.limit("20 per hour")
def upload_question_paper():
    if "user_id" not in session:
        return redirect(url_for("login"))
    if not request.form.get("agree"):
        flash("Please confirm the upload rules.", "error")
        return redirect(url_for("resources"))

    title = request.form["title"].strip()
    department = request.form["department"].strip()
    subject = request.form["subject"].strip()
    semester = request.form["semester"]
    exam_type = request.form["exam_type"]
    exam_year = request.form["exam_year"]
    departments, semesters, subjects = catalog()
    if subject not in subjects:
        flash("Select an active subject from the academic catalog.", "error")
        return redirect(url_for("resources"))
    if (not 1 <= len(title) <= 180
            or department not in departments or semester not in {str(n) for n in semesters}
            or exam_type not in ("Mid Semester", "End Semester")
            or not exam_year.isascii() or len(exam_year) != 4 or not exam_year.isdecimal()
            or not 2000 <= int(exam_year) <= 2100):
        flash("Check the paper details and enter a year from 2000 to 2100.", "error")
        return redirect(url_for("resources"))

    file = request.files.get("file")
    error = "Please select a file." if not file or file.filename == "" else validate_upload(file)
    if error:
        flash(error, "error")
        return redirect(url_for("resources"))

    original, path = save_upload(file)

    try:
        uploaded = execute(
        """
        INSERT INTO question_papers
        (title, department, subject, semester, exam_type, exam_year,
         file_name, file_path, uploaded_by)
        SELECT %s, %s, s.name, %s, %s, %s, %s, %s, %s
        FROM subjects s WHERE s.name = %s AND s.active
        """,
            (title, department, semester, exam_type, exam_year,
             original, path, session["user_id"], subject)
        )
    except mysql.connector.Error:
        discard_upload(path)
        raise
    if not uploaded:
        discard_upload(path)
        flash("That subject has been archived. Select another subject.", "error")
        return redirect(url_for("resources"))

    flash("Question paper uploaded. Thank you for sharing!", "success")
    return redirect(url_for("resources"))


@app.route("/download-question-paper/<int:paper_id>")
def download_question_paper(paper_id):
    if "user_id" not in session:
        return redirect(url_for("login"))

    cursor = db.cursor(dictionary=True)
    cursor.execute("SELECT file_path, file_name FROM question_papers WHERE paper_id = %s",
                   (paper_id,))
    row = cursor.fetchone()
    cursor.close()

    response = send_upload(row["file_path"], as_attachment=True, download_name=row["file_name"]) if row else None
    if response is None:
        flash("This file is not available.", "error")
        return redirect(url_for("resources"))

    return response


# ---------- Lost and Found with smart matching ----------
LF_CATEGORIES = ["Electronics", "Documents", "Books", "Clothing", "Accessories", "Other"]


def item_text(i):
    return f'{i["title"]} {i["title"]} {i["category"]} {i["location"]} {i["description"]}'


def find_matches(items, user_id, limit=3, threshold=0.25):
    mine = [i for i in items if i["reported_by"] == user_id]
    if not mine or len(items) < 2:
        return {}

    try:
        vectorizer = TfidfVectorizer(stop_words="english")
        matrix = vectorizer.fit_transform([item_text(i) for i in items])
    except ValueError:
        return {}

    position = {i["item_id"]: n for n, i in enumerate(items)}
    result = {}

    for m in mine:
        sims = cosine_similarity(matrix[position[m["item_id"]]], matrix)[0]
        scored = []
        for n, other in enumerate(items):
            if other["item_type"] == m["item_type"] or other["reported_by"] == user_id:
                continue
            score = sims[n] + (0.15 if other["category"] == m["category"] else 0)
            if score >= threshold:
                scored.append((round(min(score, 1) * 100), other))
        scored.sort(key=lambda s: s[0], reverse=True)
        if scored:
            result[m["item_id"]] = scored[:limit]

    return result


@app.route("/lostandfound")
def lostandfound():
    if "user_id" not in session:
        return redirect(url_for("login"))

    q = request.args.get("q", "").strip()[:120]
    item_type = request.args.get("type", "")
    category = request.args.get("category", "")

    sql = """
        SELECT i.item_id, i.item_type, i.title, i.category, i.description,
               i.location, i.event_date, i.status, i.reported_by, i.photo_name,
               i.verify_question,
               u.full_name AS reporter
        FROM lost_found_items i
        JOIN users u ON i.reported_by = u.user_id
        WHERE i.status IN ('open', 'claim_pending')
    """
    params = []
    if q:
        sql += " AND (i.title LIKE %s OR i.description LIKE %s)"
        params += [f"%{q}%", f"%{q}%"]
    if item_type in ("lost", "found"):
        sql += " AND i.item_type = %s"
        params.append(item_type)
    if category in LF_CATEGORIES:
        sql += " AND i.category = %s"
        params.append(category)
    sql += " ORDER BY i.created_at DESC"

    cursor = db.cursor(dictionary=True)
    cursor.execute(sql, params)
    items = cursor.fetchall()

    cursor.execute("""
        SELECT item_id, item_type, title, category, description, location,
               event_date, reported_by, verify_question, status
        FROM lost_found_items
        WHERE status IN ('open', 'claim_pending')
    """)
    open_items = cursor.fetchall()
    cursor.close()

    user_id = session["user_id"]
    matches = find_matches(open_items, user_id)
    my_items = query("""SELECT i.item_id, i.title, i.item_type, i.status,
                               EXISTS(SELECT 1 FROM lost_found_claims c
                                      WHERE c.item_id = i.item_id AND c.status = 'approved') AS has_approved_claim
                        FROM lost_found_items i WHERE i.reported_by = %s
                        ORDER BY i.created_at DESC LIMIT 50""", (user_id,))

    return render_template(
        "lostandfound.html",
        items=items, categories=LF_CATEGORIES, q=q,
        item_type=item_type, category=category,
        matches=matches, my_items=my_items
    )


@app.route("/lostandfound/report", methods=["POST"])
def report_item():
    if "user_id" not in session:
        return redirect(url_for("login"))

    item_type = request.form["item_type"]
    title = request.form["title"].strip()
    category = request.form["category"]
    description = request.form["description"].strip()
    location = request.form["location"].strip()
    try:
        event_date = date.fromisoformat(request.form["event_date"])
    except ValueError:
        event_date = None
    verify_question = request.form.get("verify_question", "").strip() or None
    verify_answer = request.form.get("verify_answer", "").strip().lower() or None

    if (item_type not in ("lost", "found") or category not in LF_CATEGORIES
            or not 1 <= len(title) <= 100 or not 1 <= len(description) <= 5000
            or not 1 <= len(location) <= 100 or not event_date
            or bool(verify_question) != bool(verify_answer)
            or len(verify_question or "") > 255 or len(verify_answer or "") > 255):
        flash("Please fill in all the required fields.", "error")
        return redirect(url_for("lostandfound"))

    photo_name = photo_path = None
    photo = request.files.get("photo")
    if photo and photo.filename:
        if error := validate_upload(photo, {"jpg", "jpeg", "png"}):
            flash(error, "error")
            return redirect(url_for("lostandfound"))
        photo_name, photo_path = save_upload(photo)
    try:
        execute(
        """
        INSERT INTO lost_found_items
        (item_type, title, category, description, location, event_date,
         verify_question, verify_answer, reported_by, photo_name, photo_path)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
            (item_type, title, category, description, location, event_date,
             verify_question, verify_answer, session["user_id"], photo_name, photo_path)
        )
    except mysql.connector.Error:
        discard_upload(photo_path)
        raise

    flash("Your report has been added.", "success")
    return redirect(url_for("lostandfound"))


@app.get("/lostandfound/<int:item_id>/photo")
@member()
def item_photo(item_id):
    rows = query("""SELECT photo_name, photo_path FROM lost_found_items
                    WHERE item_id = %s AND (status IN ('open', 'claim_pending') OR reported_by = %s OR %s)""",
                 (item_id, g.account["user_id"], g.account["role"] == "admin"))
    if not rows:
        abort(404)
    mimetype = "image/png" if (rows[0]["photo_name"] or "").lower().endswith(".png") else "image/jpeg"
    response = send_upload(rows[0]["photo_path"], mimetype=mimetype, max_age=0)
    if response is None:
        abort(404)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/lostandfound/<int:item_id>/resolve", methods=["POST"])
@member()
def resolve_item(item_id):
    claim_id = request.form.get("claim_id", type=int)
    error = return_report(item_id, g.account["user_id"], claim_id)
    flash(error or "Marked as returned. Thank you!", "error" if error else "success")
    return redirect(url_for("lost_found_claims" if claim_id is not None else "lostandfound"))


@app.route("/lostandfound/<int:item_id>/claim", methods=["POST"])
@limiter.limit("5 per minute", key_func=lambda: str(session.get("user_id") or get_remote_address()))
@member()
def claim_item(item_id):
    answer = request.form.get("answer", "").strip().lower()
    details = request.form.get("details", "").strip()
    with db.cursor(dictionary=True, buffered=True) as cursor:
        item = lock_report(cursor, item_id)
        if (not item or item["item_type"] != "found" or item["status"] != "open"
                or item["reported_by"] == g.account["user_id"]):
            flash("This item is not available to claim.", "error")
            return redirect(url_for("lostandfound"))
        if item["verify_answer"] and answer != item["verify_answer"]:
            flash("That answer does not match. Please try again.", "error")
            return redirect(url_for("lostandfound"))
        if len(details) > 1000 or (not item["verify_answer"] and not details):
            flash("Add identifying details in 1,000 characters or fewer.", "error")
            return redirect(url_for("lostandfound"))

        cursor.execute("""INSERT INTO lost_found_claims (item_id, claimed_by, identifying_details, verification_passed)
                          VALUES (%s, %s, %s, %s)""",
                       (item_id, g.account["user_id"], details or None, bool(item["verify_answer"])))
        cursor.execute("UPDATE lost_found_items SET status = 'claim_pending' WHERE item_id = %s", (item_id,))
        notify(cursor, item["reported_by"], f"A claim was requested for {item['title']}.", "lost_found_claims")
    db.commit()
    flash("Claim sent. The finder will review it.", "success")
    return redirect(url_for("lost_found_claims"))


@app.get("/lostandfound/claims")
@member()
def lost_found_claims():
    uid = g.account["user_id"]
    claims = query("""
        SELECT c.claim_id, c.item_id, c.claimed_by, c.status, c.identifying_details, c.verification_passed,
               c.submitted_at, c.decided_at, c.closed_at, i.title, i.location, i.reported_by,
               finder.full_name AS finder, finder.email AS finder_email,
               claimant.full_name AS claimant, claimant.email AS claimant_email
        FROM lost_found_claims c JOIN lost_found_items i ON i.item_id = c.item_id
        JOIN users finder ON finder.user_id = i.reported_by
        JOIN users claimant ON claimant.user_id = c.claimed_by
        WHERE i.reported_by = %s OR c.claimed_by = %s
        ORDER BY c.claim_id DESC
    """, (uid, uid))
    return render_template("lost_found_claims.html",
                           incoming=[claim for claim in claims if claim["reported_by"] == uid],
                           outgoing=[claim for claim in claims if claim["claimed_by"] == uid])


@app.post("/lostandfound/<int:item_id>/claims/<int:claim_id>/decide")
@member()
def decide_claim(item_id, claim_id):
    action = request.form.get("action")
    if action not in ("approve", "reject", "reopen"):
        abort(400)
    expected_claim, expected_item = ("approved", "claimed") if action == "reopen" else ("pending", "claim_pending")
    claim_status, item_status, message = {
        "approve": ("approved", "claimed", "approved"),
        "reject": ("rejected", "open", "rejected"),
        "reopen": ("reopened", "open", "closed and the report reopened"),
    }[action]
    with db.cursor(dictionary=True, buffered=True) as cursor:
        item = lock_report(cursor, item_id)
        if not item or item["item_type"] != "found" or item["reported_by"] != g.account["user_id"]:
            abort(404)
        cursor.execute("""SELECT claimed_by FROM lost_found_claims
                          WHERE claim_id = %s AND item_id = %s AND status = %s FOR UPDATE""",
                       (claim_id, item_id, expected_claim))
        claim = cursor.fetchone()
        if not claim or item["status"] != expected_item:
            flash("This claim has already changed. Review its current status.", "error")
            return redirect(url_for("lost_found_claims"))

        cursor.execute("""UPDATE lost_found_claims SET status = %s,
                          decided_at = COALESCE(decided_at, CURRENT_TIMESTAMP),
                          closed_at = CASE WHEN %s <> 'approved' THEN CURRENT_TIMESTAMP ELSE NULL END
                          WHERE claim_id = %s""", (claim_status, claim_status, claim_id))
        cursor.execute("UPDATE lost_found_items SET status = %s WHERE item_id = %s", (item_status, item_id))
        notify(cursor, claim["claimed_by"], f"Your claim for {item['title']} was {message}.", "lost_found_claims")
    db.commit()
    flash(f"Claim {message}.", "success")
    return redirect(url_for("lost_found_claims"))


@app.post("/lostandfound/<int:item_id>/reopen")
@member()
def reopen_legacy_report(item_id):
    with db.cursor(dictionary=True, buffered=True) as cursor:
        item = lock_report(cursor, item_id)
        if not item or item["item_type"] != "found" or item["reported_by"] != g.account["user_id"]:
            abort(404)
        cursor.execute("SELECT claim_id FROM lost_found_claims WHERE item_id = %s AND status = 'approved' FOR UPDATE",
                       (item_id,))
        if item["status"] != "claimed" or cursor.fetchone():
            flash("Review active claims on the claims page.", "error")
            return redirect(url_for("lost_found_claims"))
        cursor.execute("UPDATE lost_found_items SET status = 'open' WHERE item_id = %s", (item_id,))
    db.commit()
    flash("Report reopened.", "success")
    return redirect(url_for("lostandfound"))


# ---------- Forgot and reset password ----------
def send_reset_email(to_email, link):
    host = os.getenv("MAIL_HOST")
    user = os.getenv("MAIL_USER")
    password = os.getenv("MAIL_PASSWORD")

    if not (host and user and password):
        app.logger.warning("Password reset mail delivery is unavailable.")
        return

    msg = EmailMessage()
    msg["Subject"] = "Reset your CampusBridge password"
    msg["From"] = user
    msg["To"] = to_email
    msg.set_content(
        "Open this link to reset your password (valid for 30 minutes):\n\n"
        f"{link}\n\nIf you did not ask for this, ignore this email."
    )
    with smtplib.SMTP_SSL(host, 465, timeout=10) as server:
        server.login(user, password)
        server.send_message(msg)


@app.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form["email"].strip().lower()

        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT user_id, password FROM users WHERE email = %s AND active", (email,))
        user = cursor.fetchone()
        cursor.close()

        if user:
            token = serializer.dumps(
                {"uid": user["user_id"], "pw": user["password"][-10:]},
                salt="password-reset"
            )
            origin = os.getenv("PUBLIC_ORIGIN")
            if origin:
                try:
                    send_reset_email(email, origin.rstrip("/") + url_for("reset_password", token=token))
                except OSError:
                    app.logger.warning("Password reset mail delivery failed.")

        flash("If that email is registered, a reset link has been sent.", "success")
        return redirect(url_for("login"))

    return render_template("forgot_password.html")


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    try:
        data = serializer.loads(token, salt="password-reset", max_age=1800)
    except (SignatureExpired, BadSignature):
        flash("This reset link is invalid or has expired.", "error")
        return redirect(url_for("forgot_password"))

    cursor = db.cursor(dictionary=True)
    cursor.execute("SELECT user_id, password FROM users WHERE user_id = %s AND active", (data["uid"],))
    user = cursor.fetchone()
    cursor.close()

    if not user or user["password"][-10:] != data["pw"]:
        flash("This reset link was already used or is invalid.", "error")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        new_password = request.form["password"]
        if not 8 <= len(new_password) <= 128:
            flash("Password must be between 8 and 128 characters.", "error")
            return redirect(url_for("reset_password", token=token))

        changed = replace_password(user["user_id"], user["password"], new_password)
        if changed and session.get("user_id") == user["user_id"]:
            session.clear()

        flash("Password updated. You can log in now." if changed else "This reset link was already used.",
              "success" if changed else "error")
        return redirect(url_for("login"))

    return render_template("reset_password.html")


@app.post("/profile/password")
@limiter.limit("5 per minute", key_func=lambda: str(session.get("user_id") or get_remote_address()))
@member()
def change_password():
    uid = g.account["user_id"]
    old_password = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    confirmation = request.form.get("confirm_password", "")
    if not 8 <= len(new_password) <= 128 or new_password != confirmation:
        flash("Use a matching new password between 8 and 128 characters.", "error")
        return redirect(url_for("campus.profile"))
    rows = query("SELECT password FROM users WHERE user_id = %s AND active", (uid,))
    if not rows or not check_password_hash(rows[0]["password"], old_password):
        flash("The current password is incorrect.", "error")
        return redirect(url_for("campus.profile"))
    if not replace_password(uid, rows[0]["password"], new_password):
        flash("Your password changed during this request. Sign in again.", "error")
        return redirect(url_for("login"))
    session.clear()
    flash("Password changed. Sign in with your new password.", "success")
    return redirect(url_for("login"))


# ---------- SkillSwap ----------
SS_CATEGORIES = ["Programming", "Design", "Communication", "Academic", "Other"]
SS_LEVELS = ["Beginner", "Intermediate", "Advanced"]
SKILL_RETRY_HOURS = 24
SKILL_RETRY_READY = f"""(r.status = 'declined' AND
                        (r.declined_at IS NULL OR
                         r.declined_at <= CURRENT_TIMESTAMP - INTERVAL {SKILL_RETRY_HOURS} HOUR))"""


@app.route("/skillswap")
def skillswap():
    if "user_id" not in session:
        return redirect(url_for("login"))

    uid = session["user_id"]
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "")
    level = request.args.get("level", "")

    sql = """
        SELECT s.skill_id, s.skill_name, s.category, s.level, s.description,
               s.owner_id, u.full_name AS owner,
               (SELECT ROUND(AVG(r.rating), 1) FROM skill_requests r
                WHERE r.skill_id = s.skill_id AND r.rating IS NOT NULL) AS avg_rating,
               (SELECT COUNT(r.rating) FROM skill_requests r
                WHERE r.skill_id = s.skill_id AND r.rating IS NOT NULL) AS rating_count
        FROM skills s
        JOIN users u ON s.owner_id = u.user_id
        WHERE u.active = TRUE AND u.role = 'student'
    """
    params = []
    if q:
        sql += " AND (s.skill_name LIKE %s OR s.description LIKE %s)"
        params += [f"%{q}%", f"%{q}%"]
    if category in SS_CATEGORIES:
        sql += " AND s.category = %s"
        params.append(category)
    if level in SS_LEVELS:
        sql += " AND s.level = %s"
        params.append(level)
    sql += " ORDER BY s.created_at DESC"

    cursor = db.cursor(dictionary=True)
    cursor.execute(sql, params)
    skills = cursor.fetchall()

    cursor.execute(
        f"""
        SELECT r.request_id, r.skill_id, r.status, r.delivery, r.session_time, r.meet_link,
               r.resource_link, r.file_name, r.teacher_note, r.rating, r.feedback,
               {SKILL_RETRY_READY} AS retry_ready, (u.active AND u.role = 'student') AS owner_available,
               s.skill_name, u.full_name AS owner, u.email AS owner_email
        FROM skill_requests r
        JOIN skills s ON r.skill_id = s.skill_id
        JOIN users u ON s.owner_id = u.user_id
        WHERE r.requester_id = %s
        ORDER BY r.created_at DESC
        """,
        (uid,)
    )
    my_requests = cursor.fetchall()
    requested = {r["skill_id"]: r for r in my_requests}

    cursor.execute(
        """
        SELECT r.request_id, r.attempt, s.skill_name, u.full_name AS requester
        FROM skill_requests r
        JOIN skills s ON r.skill_id = s.skill_id
        JOIN users u ON r.requester_id = u.user_id
        WHERE s.owner_id = %s AND r.status = 'pending'
        ORDER BY r.created_at DESC
        """,
        (uid,)
    )
    incoming = cursor.fetchall()

    cursor.execute(
        """
        SELECT s.skill_name, r.rating, r.feedback, u.full_name AS learner
        FROM skill_requests r
        JOIN skills s ON r.skill_id = s.skill_id
        JOIN users u ON r.requester_id = u.user_id
        WHERE s.owner_id = %s AND r.rating IS NOT NULL
        ORDER BY r.created_at DESC
        LIMIT 10
        """,
        (uid,)
    )
    feedback_received = cursor.fetchall()
    cursor.close()
    interests = query("SELECT skill_name FROM skill_interests WHERE user_id = %s ORDER BY skill_name", (uid,))
    matches = query("""
        SELECT s.owner_id, s.skill_id, s.skill_name, u.full_name AS owner,
               (SELECT GROUP_CONCAT(DISTINCT mine.skill_name ORDER BY mine.skill_name SEPARATOR ', ')
                FROM skill_interests wanted JOIN skills mine ON mine.skill_name = wanted.skill_name
                WHERE wanted.user_id = s.owner_id AND mine.owner_id = %s) AS teach_back
        FROM skill_interests i JOIN skills s ON s.skill_name = i.skill_name
        JOIN users u ON u.user_id = s.owner_id AND u.active AND u.role = 'student'
        WHERE i.user_id = %s AND s.owner_id <> %s
        ORDER BY (teach_back IS NOT NULL) DESC, u.full_name, s.skill_name LIMIT 30
    """, (uid, uid, uid))

    return render_template(
        "skillswap.html",
        skills=skills, requested=requested, my_requests=my_requests,
        incoming=incoming, feedback_received=feedback_received,
        categories=SS_CATEGORIES, levels=SS_LEVELS, retry_hours=SKILL_RETRY_HOURS,
        q=q, category=category, level=level, interests=interests, recommendations=matches
    )


@app.route("/skillswap/add", methods=["POST"])
@member("student")
def add_skill():
    if "user_id" not in session:
        return redirect(url_for("login"))

    skill_name = " ".join(request.form["skill_name"].split())
    category = request.form["category"]
    level = request.form["level"]
    description = request.form["description"].strip()

    if (not 1 <= len(skill_name) <= 100 or not 1 <= len(description) <= 5000
            or category not in SS_CATEGORIES or level not in SS_LEVELS):
        flash("Please fill in all the fields.", "error")
        return redirect(url_for("skillswap"))

    cursor = db.cursor()
    cursor.execute(
        "INSERT INTO skills (owner_id, skill_name, category, level, description) "
        "VALUES (%s, %s, %s, %s, %s)",
        (session["user_id"], skill_name, category, level, description)
    )
    db.commit()
    cursor.close()

    flash("Your skill has been added.", "success")
    return redirect(url_for("skillswap"))


@app.post("/skillswap/interests")
@member("student")
def edit_interest():
    name = " ".join(request.form.get("skill_name", "").split())
    if not 1 <= len(name) <= 100:
        flash("Enter a skill name.", "error")
    elif request.form.get("action") == "remove":
        execute("DELETE FROM skill_interests WHERE user_id = %s AND skill_name = %s", (g.account["user_id"], name))
        flash("Learning interest removed.", "success")
    else:
        execute("INSERT IGNORE INTO skill_interests (user_id, skill_name) VALUES (%s, %s)", (g.account["user_id"], name))
        flash("Learning interest saved.", "success")
    return redirect(url_for("skillswap"))


@app.route("/skillswap/<int:skill_id>/request", methods=["POST"])
@member("student")
def request_skill(skill_id):
    uid = g.account["user_id"]
    with db.cursor(dictionary=True, buffered=True) as cursor:
        cursor.execute("""SELECT s.owner_id FROM skills s JOIN users u ON u.user_id = s.owner_id
                          WHERE s.skill_id = %s AND u.active AND u.role = 'student' FOR UPDATE""", (skill_id,))
        skill = cursor.fetchone()
        if not skill or skill["owner_id"] == uid:
            flash("You cannot request this skill.", "error")
            return redirect(url_for("skillswap"))

        cursor.execute(f"""SELECT r.request_id, r.status, {SKILL_RETRY_READY} AS retry_ready
                           FROM skill_requests r WHERE r.skill_id = %s AND r.requester_id = %s FOR UPDATE""",
                       (skill_id, uid))
        existing = cursor.fetchone()
        if existing and not existing["retry_ready"]:
            message = (f"Wait {SKILL_RETRY_HOURS} hours after the decline before requesting again."
                       if existing["status"] == "declined" else "You have already requested this skill.")
            flash(message, "error")
            return redirect(url_for("skillswap"))

        if existing:
            cursor.execute("""UPDATE skill_requests SET status = 'pending', created_at = CURRENT_TIMESTAMP,
                              declined_at = NULL, attempt = attempt + 1 WHERE request_id = %s""",
                           (existing["request_id"],))
            message = "A student requested a skill exchange again."
        else:
            cursor.execute("INSERT INTO skill_requests (skill_id, requester_id) VALUES (%s, %s)",
                           (skill_id, uid))
            message = "You received a new skill exchange request."
        notify(cursor, skill["owner_id"], message, "skillswap")
    db.commit()

    flash("Request sent again." if existing else "Request sent.", "success")
    return redirect(url_for("skillswap"))


@app.route("/skillswap/request/<int:request_id>/respond", methods=["POST"])
@member("student")
def respond_request(request_id):
    if "user_id" not in session:
        return redirect(url_for("login"))

    action = request.form.get("action")
    uid = session["user_id"]
    attempt = request.form.get("attempt", 1, type=int)

    if action == "decline":
        cursor = db.cursor()
        cursor.execute(
            """
            UPDATE skill_requests r JOIN skills s ON r.skill_id = s.skill_id
            SET r.status = 'declined', r.declined_at = CURRENT_TIMESTAMP
            WHERE r.request_id = %s AND s.owner_id = %s AND r.status = 'pending' AND r.attempt = %s
            """,
            (request_id, uid, attempt)
        )
        changed = cursor.rowcount
        if changed:
            cursor.execute("SELECT requester_id FROM skill_requests WHERE request_id = %s", (request_id,))
            notify(cursor, cursor.fetchone()[0], "Your skill exchange request was declined.", "skillswap")
        db.commit()
        cursor.close()
        flash("Request declined." if changed else "This request is not available.",
              "success" if changed else "error")
        return redirect(url_for("skillswap"))

    if action != "accept":
        flash("Invalid action.", "error")
        return redirect(url_for("skillswap"))

    delivery = request.form.get("delivery")
    note = request.form.get("teacher_note", "").strip()[:500] or None
    session_time = meet_link = resource_link = file_name = file_path = None

    if delivery == "live":
        meet_link = request.form.get("meet_link", "").strip()
        raw_time = request.form.get("session_time", "").strip()
        try:
            session_time = datetime.strptime(raw_time, "%Y-%m-%dT%H:%M")
        except ValueError:
            session_time = None
        if not meet_link.startswith("https://meet.google.com/") or len(meet_link) > 500 or not session_time:
            flash("Please add a date, a time and a Google Meet link.", "error")
            return redirect(url_for("skillswap"))
    elif delivery == "notes":
        resource_link = request.form.get("resource_link", "").strip() or None
        if resource_link and (not resource_link.startswith("https://") or len(resource_link) > 500):
            flash("The notes link must start with https://", "error")
            return redirect(url_for("skillswap"))
        file = request.files.get("file")
        if file and file.filename:
            error = validate_upload(file, {"pdf", "doc", "docx"})
            if error:
                flash(error, "error")
                return redirect(url_for("skillswap"))
            file_name, file_path = save_upload(file)
        if not (resource_link or file_path or note):
            flash("Add a link, a file or a message for the learner.", "error")
            return redirect(url_for("skillswap"))
    else:
        flash("Please choose how you will teach.", "error")
        return redirect(url_for("skillswap"))

    try:
        with db.cursor() as cursor:
            cursor.execute(
        """
        UPDATE skill_requests r JOIN skills s ON r.skill_id = s.skill_id
        SET r.status = 'accepted', r.delivery = %s, r.session_time = %s,
            r.meet_link = %s, r.resource_link = %s, r.file_name = %s,
            r.file_path = %s, r.teacher_note = %s
        WHERE r.request_id = %s AND s.owner_id = %s AND r.status = 'pending' AND r.attempt = %s
        """,
                (delivery, session_time, meet_link, resource_link, file_name,
                 file_path, note, request_id, uid, attempt)
            )
            changed = cursor.rowcount
            if changed:
                cursor.execute("SELECT requester_id FROM skill_requests WHERE request_id = %s", (request_id,))
                notify(cursor, cursor.fetchone()[0], "Your skill exchange request was accepted.", "skillswap")
        db.commit()
    except mysql.connector.Error:
        discard_upload(file_path)
        raise
    if not changed and file_path:
        discard_upload(file_path)

    flash("Request accepted." if changed else "This request is not available.",
          "success" if changed else "error")
    return redirect(url_for("skillswap"))


@app.route("/skillswap/request/<int:request_id>/resource")
def skill_resource(request_id):
    if "user_id" not in session:
        return redirect(url_for("login"))

    cursor = db.cursor(dictionary=True)
    cursor.execute(
        """
        SELECT r.file_path, r.file_name, r.requester_id, s.owner_id
        FROM skill_requests r JOIN skills s ON r.skill_id = s.skill_id
        WHERE r.request_id = %s AND r.status IN ('accepted', 'completed')
        """,
        (request_id,)
    )
    row = cursor.fetchone()
    cursor.close()

    uid = session["user_id"]
    response = None
    if row and uid in (row["requester_id"], row["owner_id"]):
        response = send_upload(row["file_path"], as_attachment=True, download_name=row["file_name"])
    if response is None:
        flash("This file is not available.", "error")
        return redirect(url_for("skillswap"))

    return response


@app.route("/skillswap/request/<int:request_id>/rate", methods=["POST"])
@member("student")
def rate_request(request_id):
    if "user_id" not in session:
        return redirect(url_for("login"))

    try:
        rating = int(request.form.get("rating", "0"))
    except ValueError:
        rating = 0
    feedback = request.form.get("feedback", "").strip()[:500] or None

    if rating < 1 or rating > 5:
        flash("Please choose a rating from 1 to 5.", "error")
        return redirect(url_for("skillswap"))

    cursor = db.cursor()
    cursor.execute(
        """
        UPDATE skill_requests
        SET status = 'completed', rating = %s, feedback = %s
        WHERE request_id = %s AND requester_id = %s AND status = 'accepted'
        """,
        (rating, feedback, request_id, session["user_id"])
    )
    db.commit()
    changed = cursor.rowcount
    cursor.close()

    flash("Thank you for your feedback!" if changed else "This request is not available.",
          "success" if changed else "error")
    return redirect(url_for("skillswap"))


# ---------- Announcements ----------
@app.route("/announcements")
@app.get("/announcements/<int:announcement_id>")
@member()
def announcements(announcement_id=None):
    single = announcement_id is not None
    category = "" if single else request.args.get("category", "")
    items = notices(category, announcement_id=announcement_id)
    if single and not items:
        abort(404)
    editing = request.args.get("edit", type=int) if not single and g.account["role"] == "admin" else None
    rows = query("SELECT * FROM announcements WHERE announcement_id = %s", (editing,)) if editing else []
    return render_template("announcements.html", items=items, departments=catalog(active=False)[0],
                           category=category, categories=NOTICE_CATEGORIES, editing=rows[0] if rows else None,
                           single=single)


@app.route("/announcements/post", methods=["POST"])
@app.route("/announcements/<int:announcement_id>/edit", methods=["POST"])
@member("admin")
def post_announcement(announcement_id=None):
    title = request.form["title"].strip()
    body = request.form["body"].strip()
    department = request.form.get("department", "")
    category = request.form.get("category", "Academic")
    urgent = 1 if request.form.get("urgent") else 0

    if (not 1 <= len(title) <= 180 or not 1 <= len(body) <= 10000
            or category not in NOTICE_CATEGORIES or (department and department not in catalog(active=False)[0])):
        flash("Check the title, message, category and department.", "error")
        return redirect(url_for("announcements"))
    fields = (title, body, department or None, category, urgent)
    if announcement_id is None:
        with db.cursor() as cursor:
            cursor.execute("""INSERT INTO announcements (title, body, department, category, urgent, posted_by)
                           VALUES (%s, %s, %s, %s, %s, %s)""", (*fields, g.account["user_id"]))
            announcement_id = cursor.lastrowid
            cursor.execute("""INSERT INTO notifications (user_id, message, destination, announcement_id)
                           SELECT user_id, 'Campus announcement', 'announcements', %s FROM users
                           WHERE active AND user_id <> %s
                             AND (%s IS NULL OR role = 'admin' OR (department_verified AND department = %s))""",
                           (announcement_id, g.account["user_id"], department or None, department or None))
        db.commit()
    else:
        execute("""UPDATE announcements SET title = %s, body = %s, department = %s,
                category = %s, urgent = %s WHERE announcement_id = %s""", (*fields, announcement_id))
    flash("Announcement saved.", "success")
    return redirect(url_for("announcements"))


@app.route("/announcements/<int:announcement_id>/delete", methods=["POST"])
@member("admin")
def delete_announcement(announcement_id):
    with db.cursor() as cursor:
        cursor.execute("DELETE FROM announcements WHERE announcement_id = %s", (announcement_id,))
        changed = cursor.rowcount
        cursor.execute("DELETE FROM notifications WHERE destination = 'announcements' AND announcement_id = %s",
                       (announcement_id,))
    db.commit()
    flash("Announcement deleted." if changed else "Announcement unavailable.",
          "success" if changed else "error")
    return redirect(url_for("announcements"))


if __name__ == "__main__":
    # Set FLASK_DEBUG=1 in .env while developing. Leave it out for the demo.
    app.run(debug=os.getenv("FLASK_DEBUG") == "1")
