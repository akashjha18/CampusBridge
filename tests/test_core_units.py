"""Unit tests for account validation, safe upload handling, and claim returns."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from flask import Flask
from werkzeug.security import check_password_hash

import accounts
import lost_found_claims
import uploads


class AccountUnitTests(unittest.TestCase):
    def test_valid_email_accepts_standard_addresses(self):
        self.assertTrue(accounts.valid_email("student@campus.edu"))
        self.assertTrue(accounts.valid_email("a@b"))
        self.assertTrue(accounts.valid_email("first.last+tag@dept.example.org"))

    def test_valid_email_rejects_malformed_addresses(self):
        for bad in (
            "",
            "ab",
            "missing-at.example.com",
            "two@@example.com",
            "@example.com",
            "user@",
            "user name@example.com",
            "user@example.com\n",
            "a" * 245 + "@example.com",
        ):
            with self.subTest(email=bad):
                self.assertFalse(accounts.valid_email(bad))

    @patch("accounts.execute", return_value=1)
    def test_replace_password_hashes_and_bumps_session_version(self, mock_execute):
        changed = accounts.replace_password(7, "old-hash", "NewStrongPass!9")
        self.assertEqual(changed, 1)
        sql, params = mock_execute.call_args.args
        self.assertIn("session_version = session_version + 1", sql)
        new_hash, user_id, old_hash = params
        self.assertEqual(user_id, 7)
        self.assertEqual(old_hash, "old-hash")
        self.assertNotEqual(new_hash, "NewStrongPass!9")
        self.assertTrue(check_password_hash(new_hash, "NewStrongPass!9"))


class UploadUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.app = Flask(__name__)
        self.app.config["UPLOAD_FOLDER"] = str(self.root)
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.addCleanup(self.ctx.pop)

    def test_resolve_upload_path_allows_file_inside_root(self):
        target = self.root / "note.pdf"
        target.write_bytes(b"ok")
        self.assertEqual(uploads.resolve_upload_path("uploads/note.pdf"), target)
        self.assertEqual(uploads.resolve_upload_path("uploads\\note.pdf"), target)
        self.assertEqual(uploads.resolve_upload_path(str(target)), target)

    def test_resolve_upload_path_blocks_traversal_and_invalid_prefixes(self):
        outside = self.root.parent / "secret.txt"
        for value in (
            "",
            None,
            "note.pdf",
            "other/note.pdf",
            "uploads/../outside.txt",
            "uploads/..",
            "uploads",
            str(outside),
        ):
            with self.subTest(value=value):
                self.assertIsNone(uploads.resolve_upload_path(value))

    def test_save_upload_sanitizes_filename_and_writes_content(self):
        storage = MagicMock()
        storage.filename = "../../my notes?.pdf"

        def fake_save(path):
            Path(path).write_bytes(b"pdf-bytes")

        storage.save.side_effect = fake_save
        original, stored = uploads.save_upload(storage)
        self.assertNotIn("..", original)
        self.assertTrue(stored.startswith("uploads/"))
        saved = uploads.resolve_upload_path(stored)
        self.assertIsNotNone(saved)
        self.assertEqual(saved.read_bytes(), b"pdf-bytes")

    def test_save_upload_cleans_up_on_oserror(self):
        storage = MagicMock()
        storage.filename = "broken.pdf"

        def fail_save(path):
            Path(path).write_bytes(b"partial")
            raise OSError("disk full")

        storage.save.side_effect = fail_save
        with self.assertRaises(OSError):
            uploads.save_upload(storage)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_discard_upload_ignores_paths_outside_root(self):
        with TemporaryDirectory() as other_dir:
            sentinel = Path(other_dir) / "keep.txt"
            sentinel.write_text("keep", encoding="utf-8")
            uploads.discard_upload(str(sentinel))
            self.assertTrue(sentinel.exists())

    def test_queue_upload_cleanup_deduplicates_and_filters_invalid(self):
        (self.root / "a.txt").write_bytes(b"a")
        (self.root / "b.txt").write_bytes(b"b")
        (self.root / "nested").mkdir()
        cursor = MagicMock()
        queued = uploads.queue_upload_cleanup(
            cursor,
            ["uploads/b.txt", "uploads/a.txt", "uploads/a.txt", "uploads/nested", "uploads/../bad"],
        )
        self.assertEqual(queued, ["uploads/a.txt", "uploads/b.txt"])
        cursor.executemany.assert_called_once()


class FakeCursor:
    def __init__(self, responses):
        self.responses = list(responses)
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=()):
        self.executed.append((" ".join(sql.split()), params))

    def fetchone(self):
        return self.responses.pop(0) if self.responses else None


class LostFoundClaimsUnitTests(unittest.TestCase):
    def _run_return(self, responses, **kwargs):
        fake_cursor = FakeCursor(responses)
        fake_db = MagicMock()
        fake_db.cursor.return_value = fake_cursor
        with patch.object(lost_found_claims, "db", fake_db), \
                patch.object(lost_found_claims, "notify") as mock_notify:
            error = lost_found_claims.return_report(10, **kwargs)
        return error, fake_cursor, fake_db, mock_notify

    def test_unavailable_or_wrong_reporter(self):
        error, _, db, _ = self._run_return([None], reporter_id=1)
        self.assertEqual(error, "This report is unavailable.")
        db.commit.assert_not_called()

        error, _, db, _ = self._run_return(
            [{"item_type": "found", "title": "Keys", "reported_by": 2, "status": "open", "verify_answer": None}],
            reporter_id=1,
        )
        self.assertEqual(error, "This report is unavailable.")
        db.commit.assert_not_called()

    def test_pending_and_already_returned_blocked(self):
        error, _, db, _ = self._run_return(
            [{"item_type": "found", "title": "Keys", "reported_by": 1, "status": "claim_pending", "verify_answer": None}],
            reporter_id=1,
        )
        self.assertIn("pending claim", error)
        db.commit.assert_not_called()

        error, _, db, _ = self._run_return(
            [{"item_type": "found", "title": "Keys", "reported_by": 1, "status": "returned", "verify_answer": None}],
            reporter_id=1,
        )
        self.assertIn("already marked returned", error)
        db.commit.assert_not_called()

    def test_stale_expected_claim_id_rejected(self):
        error, _, db, _ = self._run_return(
            [
                {"item_type": "found", "title": "Keys", "reported_by": 1, "status": "claimed", "verify_answer": None},
                {"claim_id": 99, "claimed_by": 5},
            ],
            reporter_id=1,
            expected_claim_id=42,
        )
        self.assertIn("claim changed", error)
        db.commit.assert_not_called()

    def test_return_with_approved_claim_updates_and_notifies(self):
        error, cursor, db, mock_notify = self._run_return(
            [
                {"item_type": "found", "title": "Blue wallet", "reported_by": 1, "status": "claimed", "verify_answer": None},
                {"claim_id": 42, "claimed_by": 5},
            ],
            reporter_id=1,
            expected_claim_id=42,
        )
        self.assertIsNone(error)
        db.commit.assert_called_once()
        mock_notify.assert_called_once_with(
            cursor, 5, "Blue wallet was marked returned.", "lost_found_claims"
        )
        statements = [sql for sql, _ in cursor.executed]
        self.assertTrue(any("UPDATE lost_found_items SET status = 'returned'" in s for s in statements))
        self.assertTrue(any("UPDATE lost_found_claims SET status = 'returned'" in s for s in statements))
