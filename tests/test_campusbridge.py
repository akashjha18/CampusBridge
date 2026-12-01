import io
import os
import re
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from werkzeug.security import generate_password_hash

from database import connect, execute, query


@unittest.skipUnless(os.getenv("CAMPUSCONNECT_RUN_INTEGRATION") == "1",
                     "Set CAMPUSCONNECT_RUN_INTEGRATION=1 to create disposable MySQL schemas.")
class CampusBridgeIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app

        cls.module = app
        cls.app = app.app
        cls.password = "integration-password"
        cls.password_hash = generate_password_hash(cls.password)

    def setUp(self):
        self.schema = "campusconnect_test_" + uuid4().hex
        self.original_database = os.environ["DB_NAME"]
        self.schema_command("CREATE DATABASE", self.schema + " CHARACTER SET utf8mb4")
        self.addCleanup(self.remove_schema)
        self.enterContext(patch.dict(os.environ, {"DB_NAME": self.schema}))
        self.uploads = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(self.app.config, {"TESTING": True, "UPLOAD_FOLDER": self.uploads}))
        self.enterContext(patch.object(self.module.limiter, "enabled", False))
        result = self.app.test_cli_runner().invoke(args=["init-db"])
        self.assertEqual(result.exit_code, 0, result.output or str(result.exception))

    @staticmethod
    def schema_command(command, schema):
        with connect() as conn, conn.cursor() as cursor:
            cursor.execute(f"{command} {schema}")

    def remove_schema(self):
        with patch.dict(os.environ, {"DB_NAME": self.original_database}):
            self.schema_command("DROP DATABASE IF EXISTS", self.schema)

    def records(self, sql, params=()):
        with self.app.app_context():
            return query(sql, params)

    def write(self, sql, params=()):
        with self.app.app_context():
            return execute(sql, params)

    def post(self, client, source, endpoint, *, follow=True, **data):
        page = client.get(source)
        self.assertEqual(page.status_code, 200)
        token = re.search(rb'<meta name="csrf-token" content="([^"]+)"', page.data)[1].decode()
        return client.post(endpoint, data=dict(data, csrf_token=token), follow_redirects=follow)

    def login(self, email, password=None):
        client = self.app.test_client()
        response = self.post(client, "/login", "/login", follow=False, email=email,
                             password=password or self.password)
        self.assertEqual(response.location, "/dashboard")
        return client

    def account(self, handle, role="student", department="computer-science", verified=True):
        email = f"{handle}@campusconnect.test"
        self.write("""
            INSERT INTO users (full_name, email, password, role, department, department_verified, semester)
            VALUES (%s, %s, %s, %s, %s, %s, 2)
        """, (handle, email, self.password_hash, role, department, verified))
        return self.login(email)

    def test_lost_item_claim_privacy_rejection_and_return(self):
        finder, learner = self.account("finder"), self.account("learner")
        self.post(finder, "/lostandfound", "/lostandfound/report", item_type="found", title="Blue wallet",
                  category="Accessories", description="Small zip wallet", location="Library",
                  event_date=date.today().isoformat())
        item = self.records("SELECT item_id FROM lost_found_items")[0]["item_id"]
        claim_url = f"/lostandfound/{item}/claim"
        history_url = "/lostandfound/claims"
        self.assertIn(b"Add identifying details", self.post(learner, "/lostandfound", claim_url).data)
        self.assertIn(b"Awaiting review", self.post(
            learner, "/lostandfound", claim_url, details="A red seam inside").data)
        self.assertNotIn(b"finder@campusconnect.test", learner.get(history_url).data)
        self.assertIn(b"Claim under review", finder.get("/lostandfound").data)
        claim = self.records("SELECT claim_id FROM lost_found_claims")[0]["claim_id"]
        decide_url = f"/lostandfound/{item}/claims/{claim}/decide"
        self.assertEqual(self.post(learner, history_url, decide_url, action="approve").status_code, 404)
        self.assertIn(b"Claim rejected", self.post(finder, history_url, decide_url, action="reject").data)
        self.post(learner, "/lostandfound", claim_url, details="A stamped initial inside")
        claim = self.records("SELECT MAX(claim_id) AS id FROM lost_found_claims")[0]["id"]
        self.post(finder, history_url, f"/lostandfound/{item}/claims/{claim}/decide", action="approve")
        self.assertIn(b"finder@campusconnect.test", learner.get(history_url).data)
        self.post(finder, history_url, f"/lostandfound/{item}/resolve", claim_id=claim)
        self.assertEqual([row["status"] for row in self.records(
            "SELECT status FROM lost_found_claims ORDER BY claim_id")], ["rejected", "returned"])
        self.assertIn(b"Returned", learner.get(history_url).data)

    def test_department_approval_controls_notices_and_notifications(self):
        admin = self.account("admin", "admin")
        teacher = self.account("teacher", "teacher")
        learner = self.account("learner", verified=False)
        self.assertEqual(teacher.get("/admin").status_code, 403)
        self.assertIn(b"Library Room 9", self.post(
            teacher, "/teachers", "/teachers/slots", weekday=2, start="10:00", end="11:00",
            room="Library Room 9").data)
        fields = dict(title="Restricted notice", body="Course details", department="computer-science")
        self.post(admin, "/announcements", "/announcements/post", **fields)
        notice = self.records("SELECT announcement_id FROM announcements")[0]["announcement_id"]
        self.assertEqual(learner.get(f"/announcements/{notice}").status_code, 404)
        self.post(learner, "/profile", "/profile", name="Learner", semester=2, department_verified=1)
        self.assertNotIn(b"Restricted notice", learner.get("/dashboard").data)
        self.post(learner, "/profile", "/profile/department", department="computer-science")
        learner_id = self.records("SELECT user_id FROM users WHERE email='learner@campusconnect.test'")[0]["user_id"]
        decision = f"/admin/accounts/{learner_id}/department"
        self.assertEqual(self.post(learner, "/profile", decision,
                                   department="computer-science", action="approve").status_code, 403)
        self.post(admin, "/admin?section=departments", decision, department="computer-science", action="approve")
        self.assertEqual(learner.get(f"/announcements/{notice}").status_code, 200)
        self.post(admin, "/announcements", "/announcements/post",
                  **dict(fields, title="New restricted notice"))
        self.assertIn(b"New restricted notice", learner.get("/notifications").data)
        self.post(learner, "/profile", "/profile/department", department="management")
        self.assertIn(b"New restricted notice", learner.get("/notifications").data)
        self.post(admin, "/admin?section=departments", decision, department="management", action="approve")
        self.assertNotIn(b"New restricted notice", learner.get("/notifications").data)

    def test_reset_invalidates_all_sessions_and_link(self):
        first = self.account("learner")
        second = self.login("learner@campusconnect.test")
        reset_browser = self.app.test_client()
        with (
            patch.dict(os.environ, {"PUBLIC_ORIGIN": "http://127.0.0.1:5000"}),
            patch.object(self.module, "send_reset_email") as sender,
        ):
            self.post(reset_browser, "/forgot-password", "/forgot-password",
                      email="learner@campusconnect.test")
            sender.assert_called_once()
            reset_path = urlsplit(sender.call_args.args[1]).path
        self.assertIn(b"Password updated", self.post(
            reset_browser, reset_path, reset_path, password="new-integration-password").data)
        for client in (first, second):
            self.assertEqual(client.get("/dashboard").location, "/login")
        self.assertEqual(reset_browser.get(reset_path).location, "/forgot-password")
        self.login("learner@campusconnect.test", "new-integration-password")

    def test_catalog_and_shared_file_cleanup(self):
        learner, admin = self.account("learner"), self.account("admin", "admin")
        fields = dict(title="Audit notes", department="computer-science", semester=2,
                      resource_type="Notes", agree=1)
        self.assertIn(b"active subject", self.post(
            learner, "/resources", "/upload-resource", **fields, subject="Unlisted",
            file=(io.BytesIO(b"Notes"), "notes.txt")).data)
        self.assertFalse(list(self.uploads.iterdir()))
        self.post(learner, "/resources", "/upload-resource", **fields, subject="Data Structures",
                  file=(io.BytesIO(b"Notes"), "notes.txt"))
        original = self.records("SELECT resource_id, file_path FROM resources")[0]
        physical = self.uploads / Path(original["file_path"]).name
        self.assertTrue(physical.is_file())
        self.write("""
            INSERT INTO resources (title, subject, department, semester, resource_type,
                                   file_name, file_path, uploaded_by, approved)
            SELECT 'Shared notes', subject, department, semester, resource_type,
                   file_name, %s, uploaded_by, TRUE FROM resources WHERE resource_id = %s
        """, (str(physical), original["resource_id"]))
        shared = self.records("SELECT MAX(resource_id) AS id FROM resources")[0]["id"]
        self.post(admin, "/admin?section=resources", f"/admin/resources/{original['resource_id']}",
                  action="remove")
        self.assertTrue(physical.is_file())
        self.post(admin, "/admin?section=resources", f"/admin/resources/{shared}", action="remove")
        self.assertFalse(physical.exists())

    def test_deleted_notice_removes_notification_and_unread_count(self):
        admin, learner = self.account("admin", "admin"), self.account("learner")
        self.post(admin, "/announcements", "/announcements/post", title="Workshop moved",
                  body="New room details", department="computer-science")
        notice = self.records("SELECT announcement_id FROM announcements")[0]["announcement_id"]
        self.assertIn(f'href="/announcements/{notice}"'.encode(), learner.get("/notifications").data)
        self.assertIn(b"Notifications (1)", learner.get("/dashboard").data)
        self.post(admin, "/announcements", f"/announcements/{notice}/delete")
        self.assertFalse(self.records("SELECT * FROM notifications WHERE announcement_id=%s", (notice,)))
        self.assertEqual(learner.get(f"/announcements/{notice}").status_code, 404)
        self.assertNotIn(b"Notifications (1)", learner.get("/dashboard").data)

    def test_locked_attachment_stays_queued_for_retry(self):
        learner, admin = self.account("learner"), self.account("admin", "admin")
        self.post(learner, "/resources", "/upload-resource", title="Locked notes",
                  department="computer-science", semester=2, resource_type="Notes", agree=1,
                  subject="Data Structures", file=(io.BytesIO(b"Notes"), "notes.txt"))
        row = self.records("SELECT resource_id, file_path FROM resources")[0]
        physical = self.uploads / Path(row["file_path"]).name
        with patch.object(Path, "unlink", side_effect=PermissionError):
            response = self.post(admin, "/admin?section=resources",
                                 f"/admin/resources/{row['resource_id']}", action="remove")
        self.assertIn(b"queued for retry", response.data)
        self.assertFalse(self.records("SELECT resource_id FROM resources"))
        self.assertTrue(physical.is_file())
        self.assertTrue(self.records("SELECT file_path FROM upload_cleanup"))
        cleanup = self.app.test_cli_runner().invoke(args=["cleanup-uploads"])
        self.assertEqual(cleanup.exit_code, 0, cleanup.output)
        self.assertFalse(physical.exists())
        self.assertFalse(self.records("SELECT file_path FROM upload_cleanup"))

    def test_skill_retry_cooldown_and_stale_decision(self):
        owner, learner = self.account("owner"), self.account("learner")
        self.post(owner, "/skillswap", "/skillswap/add", skill_name="Python", category="Programming",
                  level="Beginner", description="Try a practice exercise")
        skill = self.records("SELECT skill_id FROM skills")[0]["skill_id"]
        request_url = f"/skillswap/{skill}/request"
        self.post(learner, "/skillswap", request_url)
        exchange = self.records("SELECT request_id FROM skill_requests")[0]["request_id"]
        respond = f"/skillswap/request/{exchange}/respond"
        self.post(owner, "/skillswap", respond, action="decline", attempt=1)
        self.assertIn(b"Wait 24 hours", self.post(learner, "/skillswap", request_url).data)
        self.write("UPDATE skill_requests SET declined_at=CURRENT_TIMESTAMP - INTERVAL 24 HOUR")
        self.assertIn(b"Request sent again", self.post(learner, "/skillswap", request_url).data)
        self.assertIn(b"This request is not available", self.post(
            owner, "/skillswap", respond, action="decline", attempt=1).data)
        self.assertIn(b"Request accepted", self.post(owner, "/skillswap", respond, action="accept",
                      attempt=2, delivery="notes", teacher_note="Read chapter one").data)
        self.assertEqual(self.records("SELECT status, attempt FROM skill_requests"),
                         [{"status": "accepted", "attempt": 2}])
