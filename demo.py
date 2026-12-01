import io
import os
import re
from pathlib import Path

import click
from flask import current_app
from flask.cli import with_appcontext
from werkzeug.datastructures import FileStorage
from werkzeug.security import generate_password_hash

from database import db
from uploads import discard_upload, save_upload, upload_directory


@click.command("seed-demo")
@click.password_option()
@with_appcontext
def seed_demo(password):
    """Populate an empty, dedicated demo database."""
    if not re.fullmatch(r"campusconnect_demo(?:_[a-z0-9]+)?", os.getenv("DB_NAME", "")):
        raise click.ClickException("Choose an empty database named campusconnect_demo or campusconnect_demo_<suffix>.")
    if upload_directory() == (Path(current_app.root_path) / "uploads").resolve():
        raise click.ClickException("Set UPLOAD_FOLDER to a separate demo directory.")
    if not 8 <= len(password) <= 128:
        raise click.ClickException("Use a password between 8 and 128 characters.")

    path = None
    try:
        with db.cursor(buffered=True) as cursor:
            cursor.execute("SELECT user_id FROM users LIMIT 1 FOR UPDATE")
            if cursor.fetchone():
                raise click.ClickException("The demo database already contains accounts.")
            ids = {}
            accounts = [
                ("admin", "Demo Administrator", "admin", None),
                ("teacher", "Demo Teacher", "teacher", None),
                ("learner", "Demo Learner", "student", 2),
                ("partner", "Demo Partner", "student", 2),
            ]
            for handle, name, role, semester in accounts:
                cursor.execute("""
                    INSERT INTO users (full_name, email, password, role, department, semester, department_verified)
                    VALUES (%s, %s, %s, %s, 'computer-science', %s, TRUE)
                """, (name, f"{handle}@campusconnect.test", generate_password_hash(password), role, semester))
                ids[handle] = cursor.lastrowid

            name, path = save_upload(FileStorage(io.BytesIO(
                b"Data Structures practice notes\n\nCompare arrays and linked lists.\n"), filename="practice-notes.txt"))
            cursor.execute("""
                INSERT INTO resources (title, department, subject, semester, resource_type,
                                       file_name, file_path, uploaded_by, approved)
                VALUES ('Data Structures practice notes', 'computer-science', 'Data Structures', 2,
                        'Notes', %s, %s, %s, TRUE)
            """, (name, path, ids["teacher"]))
            cursor.execute("""
                INSERT INTO teacher_slots (teacher_id, weekday, start_time, end_time, room)
                VALUES (%s, 2, '10:00:00', '11:00:00', 'Library Room 12')
            """, (ids["teacher"],))
            cursor.execute("""
                INSERT INTO skills (owner_id, skill_name, category, level, description)
                VALUES (%s, 'Python Basics', 'Programming', 'Beginner', 'Practise functions and loops together.')
            """, (ids["partner"],))
            cursor.execute("INSERT INTO skill_interests (user_id, skill_name) VALUES (%s, 'Python Basics')",
                           (ids["learner"],))
            cursor.execute("""
                INSERT INTO lost_found_items (item_type, title, category, description, location, event_date, reported_by)
                VALUES ('found', 'Blue pencil case', 'Accessories', 'Small zip case', 'Main library', CURRENT_DATE, %s)
            """, (ids["partner"],))
            cursor.execute("""
                INSERT INTO announcements (title, body, department, category, posted_by)
                VALUES ('Computer Science workshop', 'Bring your practice notes to Library Room 12.',
                        'computer-science', 'Workshop & Seminar', %s)
            """, (ids["admin"],))
            notice_id = cursor.lastrowid
            cursor.execute("""
                INSERT INTO notifications (user_id, message, destination, announcement_id)
                SELECT user_id, 'Campus announcement', 'announcements', %s FROM users WHERE user_id <> %s
            """, (notice_id, ids["admin"]))
        db.commit()
    except Exception:
        db.rollback()
        discard_upload(path)
        raise
    click.echo("Demo ready. Sign in with admin, teacher, learner or partner at campusconnect.test.")
