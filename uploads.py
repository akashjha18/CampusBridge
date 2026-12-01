import os
from pathlib import Path
from uuid import uuid4

import click
from flask import current_app, send_file
from flask.cli import with_appcontext
from werkzeug.utils import secure_filename

from database import db, query


def upload_directory():
    configured = current_app.config.get("UPLOAD_FOLDER") or os.getenv("UPLOAD_FOLDER")
    return Path(configured or Path(current_app.root_path) / "uploads").resolve()


def resolve_upload_path(value):
    if not value:
        return None
    root = upload_directory()
    path = Path(value.replace("\\", "/"))
    if not path.is_absolute():
        if not path.parts or path.parts[0] != "uploads":
            return None
        path = root.joinpath(*path.parts[1:])
    try:
        path = path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    return path if path != root and path.is_relative_to(root) else None


def send_upload(value, **options):
    path = resolve_upload_path(value)
    if not path or not path.is_file():
        return None
    try:
        return send_file(path, **options)
    except FileNotFoundError:
        return None


def save_upload(file):
    root = upload_directory()
    root.mkdir(parents=True, exist_ok=True)
    original = (secure_filename(file.filename) or "download")[-200:]
    name = f"{uuid4().hex}_{original}"
    path = root / name
    try:
        file.save(path)
    except OSError:
        discard_upload(f"uploads/{name}")
        raise
    return original, f"uploads/{name}"


def discard_upload(value):
    path = resolve_upload_path(value)
    if path:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            current_app.logger.warning("An unsaved upload could not be removed.")


def queue_upload_cleanup(cursor, values):
    root = upload_directory()
    paths = set()
    for value in values:
        path = resolve_upload_path(value)
        if path and not path.is_dir():
            paths.add("uploads/" + path.relative_to(root).as_posix())
    paths = sorted(paths)
    if paths:
        cursor.executemany("""INSERT INTO upload_cleanup (file_path) VALUES (%s)
                              ON DUPLICATE KEY UPDATE file_path = upload_cleanup.file_path""",
                           [(path,) for path in paths])
    return paths


def clean_queued_uploads(paths):
    if not paths:
        return 0
    placeholders = ", ".join(["%s"] * len(paths))
    with db.cursor(buffered=True) as cursor:
        cursor.execute(f"""SELECT file_path FROM upload_cleanup WHERE file_path IN ({placeholders})
                           ORDER BY file_path FOR UPDATE""", paths)
        queued = [row[0] for row in cursor.fetchall()]
        # Check stored paths after locking the queue. Concurrent removals must queue
        # their path before committing, and new uploads always use new filenames.
        references = {
            resolve_upload_path(row["file_path"]) for row in query("""
                SELECT file_path FROM resources
                UNION ALL SELECT file_path FROM question_papers
                UNION ALL SELECT photo_path FROM lost_found_items WHERE photo_path IS NOT NULL
                UNION ALL SELECT file_path FROM skill_requests WHERE file_path IS NOT NULL
            """)
        } if queued else set()
        deferred = 0
        for value in queued:
            path = resolve_upload_path(value)
            try:
                if path and path not in references:
                    path.unlink(missing_ok=True)
            except OSError:
                current_app.logger.warning("A removed upload is queued for a cleanup retry.")
                deferred += 1
                continue
            cursor.execute("DELETE FROM upload_cleanup WHERE file_path = %s", (value,))
    db.commit()
    return deferred


@click.command("cleanup-uploads")
@with_appcontext
def cleanup_uploads():
    """Retry cleanup of files queued by admin removals."""
    paths = [row["file_path"] for row in query("SELECT file_path FROM upload_cleanup")]
    db.commit()
    deferred = clean_queued_uploads(paths)
    click.echo(f"Processed {len(paths)} queued upload(s). {deferred} still queued.")
