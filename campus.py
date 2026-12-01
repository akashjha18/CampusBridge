import re
from datetime import time
from functools import wraps

import mysql.connector
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from database import db, execute, notify, query
from lost_found_claims import return_report
from uploads import clean_queued_uploads, queue_upload_cleanup

campus = Blueprint("campus", __name__)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
NOTICE_CATEGORIES = ("Academic", "Examination", "Workshop & Seminar", "College Event", "Placement")
NOTICE_AUDIENCE = "(%s OR a.department IS NULL OR a.department = %s)"
NOTIFICATION_AUDIENCE = f"(n.destination <> 'announcements' OR (a.announcement_id IS NOT NULL AND {NOTICE_AUDIENCE}))"


def member(*roles):
    def decorate(view):
        @wraps(view)
        def protected(*args, **kwargs):
            if not g.account:
                return redirect(url_for("login"))
            if roles and g.account["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)
        return protected
    return decorate


def catalog(active=True):
    condition = " WHERE active = TRUE" if active else ""
    departments = query("SELECT code, name FROM departments" + condition + " ORDER BY name")
    semesters = query("SELECT number FROM semesters" + condition + " ORDER BY number")
    subjects = query("SELECT name FROM subjects" + condition + " ORDER BY name")
    return ({row["code"]: row["name"] for row in departments},
            [row["number"] for row in semesters], [row["name"] for row in subjects])


def notice_audience():
    return (g.account["role"] == "admin",
            g.account["department"] if g.account["department_verified"] else None)


def notices(category="", limit=100, announcement_id=None):
    return query(f"""
        SELECT a.announcement_id, a.title, a.body, a.department, a.category,
               a.urgent, a.created_at, u.full_name AS author
        FROM announcements a JOIN users u ON a.posted_by = u.user_id
        WHERE {NOTICE_AUDIENCE}
          AND (%s = '' OR a.category = %s)
          AND (%s IS NULL OR a.announcement_id = %s)
        ORDER BY a.urgent DESC, a.created_at DESC, a.announcement_id DESC LIMIT %s
    """, (*notice_audience(), category, category, announcement_id, announcement_id, limit))


def unread_notifications():
    return query(f"""
        SELECT COUNT(*) AS n FROM notifications n
        LEFT JOIN announcements a ON a.announcement_id = n.announcement_id
        WHERE n.user_id = %s AND n.read_at IS NULL AND {NOTIFICATION_AUDIENCE}
    """, (g.account["user_id"], *notice_audience()))[0]["n"]


@campus.route("/profile", methods=["GET", "POST"])
@member()
def profile():
    departments, semesters, _ = catalog()
    account = g.account
    if account["semester"] and str(account["semester"]) not in {str(number) for number in semesters}:
        semesters.append(account["semester"])
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        semester = request.form.get("semester") if account["role"] == "student" else None
        if not 1 <= len(name) <= 120 or (
                account["role"] == "student" and semester not in {str(n) for n in semesters}):
            flash("Check your name and semester.", "error")
        else:
            execute("UPDATE users SET full_name = %s, semester = %s WHERE user_id = %s",
                    (name, semester, account["user_id"]))
            flash("Profile saved.", "success")
        return redirect(url_for(".profile"))
    return render_template("profile.html", account=account, departments=departments,
                           department_names=catalog(active=False)[0], semesters=semesters)


@campus.post("/profile/department")
@member("student", "teacher")
def request_department():
    department = request.form.get("department", "")
    if department not in catalog()[0]:
        flash("Choose an active department.", "error")
    else:
        changed = execute("""UPDATE users SET requested_department = %s
                          WHERE user_id = %s AND active
                            AND (NOT department_verified OR NOT (department <=> %s))
                            AND NOT (requested_department <=> %s)""",
                          (department, g.account["user_id"], department, department))
        flash("Department request sent for approval." if changed else "That department is already approved or awaiting review.",
              "success" if changed else "error")
    return redirect(url_for(".profile"))


@campus.get("/teachers")
@member()
def teachers():
    department = request.args.get("department", "")
    departments = catalog(active=False)[0]
    rows = query("""
        SELECT u.user_id, u.full_name, u.department, s.slot_id, s.weekday,
               TIME_FORMAT(s.start_time, '%H:%i') AS starts,
               TIME_FORMAT(s.end_time, '%H:%i') AS ends, s.room
        FROM users u LEFT JOIN teacher_slots s ON s.teacher_id = u.user_id
        WHERE u.role = 'teacher' AND u.active = TRUE AND (%s = '' OR u.department = %s)
        ORDER BY u.full_name, u.user_id, s.weekday, s.start_time
    """, (department, department))
    return render_template("teachers.html", teachers=rows, departments=departments,
                           department=department, weekdays=WEEKDAYS)


@campus.post("/teachers/slots")
@member("teacher", "admin")
def add_slot():
    teacher_id = g.account["user_id"]
    if g.account["role"] == "admin":
        teacher_id = request.form.get("teacher_id", type=int)
    room = request.form.get("room", "").strip()
    weekday = request.form.get("weekday", type=int, default=-1)
    try:
        start = time.fromisoformat(request.form.get("start", ""))
        end = time.fromisoformat(request.form.get("end", ""))
        valid_time = start.tzinfo is None and end.tzinfo is None and start < end
    except ValueError:
        valid_time = False
    if not (valid_time and 0 <= weekday < len(WEEKDAYS) and 1 <= len(room) <= 120):
        flash("Enter a day, a room and an end time after the start time.", "error")
        return redirect(url_for(".teachers"))
    start, end = start.isoformat(), end.isoformat()
    with db.cursor(buffered=True) as cursor:
        cursor.execute("SELECT user_id FROM users WHERE user_id = %s AND role = 'teacher' AND active FOR UPDATE",
                       (teacher_id,))
        if not cursor.fetchone():
            abort(404)
        cursor.execute("""SELECT slot_id FROM teacher_slots WHERE teacher_id = %s
                       AND weekday = %s AND start_time < %s AND end_time > %s FOR UPDATE""",
                       (teacher_id, weekday, end, start))
        if cursor.fetchone():
            flash("The teacher already has an overlapping time slot.", "error")
            return redirect(url_for(".teachers"))
        cursor.execute("INSERT INTO teacher_slots (teacher_id, weekday, start_time, end_time, room) VALUES (%s, %s, %s, %s, %s)",
                       (teacher_id, weekday, start, end, room))
    db.commit()
    flash("Availability saved.", "success")
    return redirect(url_for(".teachers"))


@campus.post("/teachers/slots/<int:slot_id>/delete")
@member("teacher", "admin")
def delete_slot(slot_id):
    changed = execute("DELETE FROM teacher_slots WHERE slot_id = %s AND (teacher_id = %s OR %s)",
                      (slot_id, g.account["user_id"], g.account["role"] == "admin"))
    if not changed:
        abort(404)
    flash("Time slot removed.", "success")
    return redirect(url_for(".teachers"))


@campus.route("/notifications", methods=["GET", "POST"])
@member()
def notifications():
    uid = g.account["user_id"]
    params = (uid, *notice_audience())
    if request.method == "POST":
        execute(f"""UPDATE notifications n LEFT JOIN announcements a ON a.announcement_id = n.announcement_id
                    SET n.read_at = CURRENT_TIMESTAMP
                    WHERE n.user_id = %s AND n.read_at IS NULL AND {NOTIFICATION_AUDIENCE}""", params)
        return redirect(url_for(".notifications"))
    items = query(f"""
        SELECT n.destination, n.announcement_id, n.created_at, n.read_at,
               CASE WHEN n.destination = 'announcements' THEN CONCAT('Campus announcement: ', a.title)
                    ELSE n.message END AS message
        FROM notifications n LEFT JOIN announcements a ON a.announcement_id = n.announcement_id
        WHERE n.user_id = %s AND {NOTIFICATION_AUDIENCE}
        ORDER BY n.notification_id DESC LIMIT 100
    """, params)
    return render_template("notifications.html", items=items)


SEARCH = {
    "resources": ("Study resources", "resources", """
        SELECT resource_id AS item_id, title, subject AS detail FROM resources
        WHERE approved AND CONCAT_WS(' ', title, subject, department, resource_type) LIKE %s ORDER BY uploaded_at DESC LIMIT 30
    """),
    "papers": ("Question papers", "resources", """
        SELECT paper_id AS item_id, title, CONCAT_WS(' · ', subject, department, exam_year) AS detail
        FROM question_papers WHERE CONCAT_WS(' ', title, subject, department, exam_type, exam_year) LIKE %s
        ORDER BY uploaded_at DESC LIMIT 30
    """),
    "skills": ("SkillSwap", "skillswap", """
        SELECT s.skill_id AS item_id, s.skill_name AS title, u.full_name AS detail FROM skills s
        JOIN users u ON s.owner_id = u.user_id WHERE u.active AND u.role = 'student'
          AND CONCAT_WS(' ', s.skill_name, s.description, s.category, s.level) LIKE %s
        ORDER BY s.created_at DESC LIMIT 30
    """),
    "items": ("Lost & Found", "lostandfound", """
        SELECT item_id, title, CONCAT_WS(' · ', item_type, location) AS detail FROM lost_found_items
        WHERE status IN ('open', 'claim_pending') AND CONCAT_WS(' ', title, description, category, location) LIKE %s
        ORDER BY created_at DESC LIMIT 30
    """),
}


@campus.get("/search")
@member()
def search():
    term = request.args.get("q", "").strip()[:120]
    kind = request.args.get("kind", "")
    pattern = "%" + term.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    results = {}
    if term:
        results = {key: query(sql.replace("LIKE %s", "LIKE %s ESCAPE '!'"), (pattern,))
                   for key, (_, _, sql) in SEARCH.items() if not kind or kind == key}
    return render_template("search.html", term=term, kind=kind, kinds=SEARCH, results=results)


@campus.get("/students/<int:user_id>")
@member()
def student(user_id):
    rows = query("SELECT full_name, department, semester FROM users WHERE user_id = %s AND active AND role = 'student'", (user_id,))
    if not rows:
        abort(404)
    return render_template("student.html", student=rows[0], departments=catalog(active=False)[0],
                           skills=query("SELECT skill_id, skill_name, category, level, description FROM skills WHERE owner_id = %s", (user_id,)),
                           interests=query("SELECT skill_name FROM skill_interests WHERE user_id = %s ORDER BY skill_name", (user_id,)))


UPLOAD_FIELDS = {
    "resources": "file_path", "papers": "file_path", "items": "photo_path", "requests": "file_path",
}
ADMIN_LISTS = {
    "accounts": ("Accounts", "users", "user_id", "full_name", "email, role, department, semester, active", "role IN ('student', 'teacher')"),
    "resources": ("Study resources", "resources", "resource_id", "title", "subject, department, approved", "TRUE"),
    "papers": ("Question papers", "question_papers", "paper_id", "title", "subject, department, exam_year", "TRUE"),
    "skills": ("Skill listings", "skills", "skill_id", "skill_name", "category, level, owner_id", "TRUE"),
    "requests": ("Skill requests", "skill_requests", "request_id", "status", "skill_id, requester_id", "TRUE"),
    "items": ("Lost & Found", "lost_found_items", "item_id", "title", "item_type, location, status, photo_name", "TRUE"),
}
CATALOG_TABLES = {"departments": "code", "semesters": "number", "subjects": "name"}


@campus.get("/admin")
@member("admin")
def admin():
    section = request.args.get("section", "accounts")
    if section == "departments":
        requests = query("""
            SELECT u.user_id, u.full_name, u.email, u.role, u.department_verified,
                   current_dept.name AS current_name, target.code, target.name, target.active
            FROM users u JOIN departments target ON target.code = u.requested_department
            LEFT JOIN departments current_dept ON current_dept.code = u.department
            WHERE u.active AND u.role IN ('student', 'teacher')
            ORDER BY u.full_name, u.user_id
        """)
        return render_template("admin.html", sections=ADMIN_LISTS, section=section, requests=requests)
    if section == "catalog":
        catalog_rows = {table: query(f"SELECT * FROM {table} ORDER BY {key}")
                        for table, key in CATALOG_TABLES.items()}
        return render_template("admin.html", sections=ADMIN_LISTS, section=section,
                               catalog_rows=catalog_rows, catalog_tables=CATALOG_TABLES)
    if section not in ADMIN_LISTS:
        abort(404)
    page = min(100000, max(1, request.args.get("page", 1, type=int)))
    label, table, key, title, fields, condition = ADMIN_LISTS[section]
    rows = query(f"""SELECT {key} AS item_id, {title} AS title, {fields} FROM {table}
                     WHERE {condition} ORDER BY {key} DESC LIMIT 51 OFFSET %s""", ((page - 1) * 50,))
    return render_template("admin.html", section=section, sections=ADMIN_LISTS, label=label,
                           rows=rows[:50], page=page, more=len(rows) > 50)


@campus.post("/admin/<section>/<int:item_id>")
@member("admin")
def moderate(section, item_id):
    action = request.form.get("action")
    if section not in ADMIN_LISTS:
        abort(404)
    _, table, key, _, _, _ = ADMIN_LISTS[section]
    if section == "accounts" and action in ("activate", "deactivate"):
        execute("""UPDATE users SET active = %s, session_version = session_version + 1
                   WHERE user_id = %s AND role IN ('student', 'teacher') AND active <> %s""",
                (action == "activate", item_id, action == "activate"))
    elif section == "resources" and action in ("approve", "unpublish"):
        execute("UPDATE resources SET approved = %s WHERE resource_id = %s", (action == "approve", item_id))
    elif section == "items" and action == "returned":
        if error := return_report(item_id):
            flash(error, "error")
            return redirect(url_for(".admin", section=section))
    elif action == "remove" and section != "accounts":
        with db.cursor(buffered=True) as cursor:
            removed_paths = []
            if section == "skills":
                cursor.execute("SELECT skill_id FROM skills WHERE skill_id = %s FOR UPDATE", (item_id,))
                cursor.fetchall()
                cursor.execute("SELECT file_path FROM skill_requests WHERE skill_id = %s FOR UPDATE", (item_id,))
                removed_paths = [row[0] for row in cursor.fetchall()]
                cursor.execute("DELETE FROM skill_requests WHERE skill_id = %s", (item_id,))
            elif section in UPLOAD_FIELDS:
                cursor.execute(f"SELECT {UPLOAD_FIELDS[section]} FROM {table} WHERE {key} = %s FOR UPDATE", (item_id,))
                removed_paths = [row[0] for row in cursor.fetchall()]
            cursor.execute(f"DELETE FROM {table} WHERE {key} = %s", (item_id,))
            if not cursor.rowcount:
                flash("This entry has already been removed.", "error")
                return redirect(url_for(".admin", section=section))
            cleanup_paths = queue_upload_cleanup(cursor, removed_paths)
        db.commit()
        try:
            deferred = clean_queued_uploads(cleanup_paths)
        except mysql.connector.Error as error:
            current_app.logger.warning("Upload cleanup stopped after MySQL error %s.", error.errno)
            deferred = len(cleanup_paths)
        if deferred:
            flash("Entry removed. File cleanup is queued for retry.", "success")
            return redirect(url_for(".admin", section=section))
    else:
        abort(400)
    flash("Changes saved.", "success")
    return redirect(url_for(".admin", section=section))


@campus.post("/admin/accounts/<int:user_id>/department")
@member("admin")
def review_department(user_id):
    action = request.form.get("action")
    requested = request.form.get("department", "")
    if action not in ("approve", "reject"):
        abort(400)
    with db.cursor(dictionary=True, buffered=True) as cursor:
        cursor.execute("""SELECT requested_department FROM users
                          WHERE user_id = %s AND active AND role IN ('student', 'teacher') FOR UPDATE""",
                       (user_id,))
        user = cursor.fetchone()
        if not user or not requested or user["requested_department"] != requested:
            flash("The department request has changed. Review the current request.", "error")
            return redirect(url_for(".admin", section="departments"))
        if action == "approve":
            cursor.execute("SELECT name, active FROM departments WHERE code = %s FOR UPDATE", (requested,))
            department = cursor.fetchone()
            if not department or not department["active"]:
                flash("This department is archived. Reject the request or activate the department.", "error")
                return redirect(url_for(".admin", section="departments"))
            cursor.execute("""UPDATE users
                              SET department = %s, department_verified = TRUE, requested_department = NULL
                              WHERE user_id = %s""", (requested, user_id))
            notify(cursor, user_id, f"Your request for {department['name']} was approved.", "profile")
        else:
            cursor.execute("UPDATE users SET requested_department = NULL WHERE user_id = %s", (user_id,))
            notify(cursor, user_id, "Your department request was declined.", "profile")
    db.commit()
    flash("Department request approved." if action == "approve" else "Department request declined.", "success")
    return redirect(url_for(".admin", section="departments"))


@campus.post("/admin/catalog/<table>")
@member("admin")
def edit_catalog(table):
    if table not in CATALOG_TABLES:
        abort(404)
    key = CATALOG_TABLES[table]
    value = request.form.get("value", "").strip()
    action = request.form.get("action")
    name = request.form.get("name", "").strip()
    if table == "semesters":
        valid = value.isascii() and value.isdecimal() and 1 <= len(value) <= 2 and 1 <= int(value) <= 99
    elif table == "departments":
        valid = bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value)) and len(value) <= 100
        valid = valid and (action != "save" or 1 <= len(name) <= 120)
    else:
        valid = 1 <= len(value) <= 120
    if not valid:
        flash("Check the catalog entry.", "error")
    elif action in ("activate", "archive"):
        execute(f"UPDATE {table} SET active = %s WHERE {key} = %s", (action == "activate", value))
        flash("Catalog updated.", "success")
    elif action == "save":
        if table == "departments":
            execute("""INSERT INTO departments (code, name) VALUES (%s, %s)
                       ON DUPLICATE KEY UPDATE name = %s""", (value, name, name))
        else:
            execute(f"INSERT IGNORE INTO {table} ({key}) VALUES (%s)", (value,))
        flash("Catalog updated.", "success")
    else:
        abort(400)
    return redirect(url_for(".admin", section="catalog"))
