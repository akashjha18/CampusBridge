import os
from pathlib import Path

import click
import mysql.connector
from flask import g
from werkzeug.local import LocalProxy


def connect():
    options = dict(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        connection_timeout=5,
    )
    if ca := os.getenv("DB_SSL_CA"):
        options.update(ssl_ca=ca, ssl_verify_cert=True, ssl_verify_identity=True)
    return mysql.connector.connect(**options)


def get_connection():
    if "db" not in g:
        g.db = connect()
    return g.db


db = LocalProxy(get_connection)


def query(sql, params=()):
    with db.cursor(dictionary=True, buffered=True) as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def execute(sql, params=()):
    with db.cursor() as cursor:
        cursor.execute(sql, params)
        changed = cursor.rowcount
    db.commit()
    return changed


def notify(cursor, user_id, message, destination):
    cursor.execute("INSERT INTO notifications (user_id, message, destination) VALUES (%s, %s, %s)",
                   (user_id, message, destination))


def init_app(app):
    @app.teardown_appcontext
    def close_connection(_error):
        if connection := g.pop("db", None):
            connection.close()

    @app.cli.command("init-db")
    def init_db():
        """Create tables and upgrade existing CampusBridge tables in place."""
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        for statement in schema.split(";"):
            if statement.strip():
                execute(statement)

        columns = {
            "users": {
                "active": "BOOLEAN NOT NULL DEFAULT TRUE",
                "session_version": "INT UNSIGNED NOT NULL DEFAULT 1",
                "department_verified": "BOOLEAN NOT NULL DEFAULT FALSE",
                "requested_department": "VARCHAR(100) NULL",
            },
            "resources": {
                "department": "VARCHAR(100) NULL",
                "approved": "BOOLEAN NOT NULL DEFAULT TRUE",
            },
            "lost_found_items": {
                "photo_name": "VARCHAR(255) NULL",
                "photo_path": "VARCHAR(500) NULL",
                "verify_question": "VARCHAR(255) NULL",
                "verify_answer": "VARCHAR(255) NULL",
            },
            "announcements": {"category": "VARCHAR(30) NOT NULL DEFAULT 'Academic'"},
            "notifications": {"announcement_id": "INT NULL"},
            "skill_requests": {
                "delivery": "VARCHAR(10) NULL", "session_time": "DATETIME NULL",
                "meet_link": "VARCHAR(500) NULL", "resource_link": "VARCHAR(500) NULL",
                "file_name": "VARCHAR(255) NULL", "file_path": "VARCHAR(500) NULL",
                "teacher_note": "VARCHAR(500) NULL", "rating": "TINYINT NULL",
                "feedback": "VARCHAR(500) NULL",
                "declined_at": "DATETIME NULL",
                "attempt": "INT UNSIGNED NOT NULL DEFAULT 1",
            },
        }
        for table, definitions in columns.items():
            existing = {row["Field"] for row in query(f"SHOW COLUMNS FROM {table}")}
            for column, definition in definitions.items():
                if column not in existing:
                    execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            if table == "users" and "requested_department" not in existing:
                execute("""UPDATE users u JOIN departments d ON d.code = u.department AND d.active
                           SET u.requested_department = u.department
                           WHERE u.role IN ('student', 'teacher') AND NOT u.department_verified
                             AND u.requested_department IS NULL""")

        for table, column, values in (
            ("users", "role", {"student", "teacher", "admin"}),
            ("skill_requests", "status", {"pending", "declined", "accepted", "completed"}),
            ("lost_found_items", "status", {"open", "claim_pending", "claimed", "returned"}),
        ):
            existing_type = query(f"SHOW COLUMNS FROM {table} LIKE %s", (column,))[0]["Type"]
            default = {"users": "student", "skill_requests": "pending", "lost_found_items": "open"}[table]
            if existing_type.startswith("enum(") and any(f"'{value}'" not in existing_type for value in values):
                execute(f"ALTER TABLE {table} MODIFY {column} VARCHAR(20) NOT NULL DEFAULT '{default}'")

        execute("""UPDATE resources r JOIN users u ON r.uploaded_by = u.user_id
                   SET r.department = u.department WHERE r.department IS NULL""")
        execute("""DELETE n FROM notifications n
                   LEFT JOIN announcements a ON n.announcement_id = a.announcement_id
                   WHERE n.destination = 'announcements' AND n.announcement_id IS NOT NULL
                     AND a.announcement_id IS NULL""")
        click.echo("CampusBridge database is ready.")
