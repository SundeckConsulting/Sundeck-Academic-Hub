import gc
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import academic_server


class StudentOnlinePresenceTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self.tmpdir.name, "test_presence.db")
        self.orig_db_path = academic_server.DB_PATH
        academic_server.DB_PATH = self.db_path
        academic_server._ensure_core_tables()
        academic_server._rate_limit_records.clear()

        self.org_a = "org-presence-a"
        self.org_b = "org-presence-b"
        self.proj_a = "proj-presence-a"
        self.proj_b = "proj-presence-b"
        self.team_a = "team-presence-a"
        self.team_b = "team-presence-b"
        self.student_a1 = "stu-a1"
        self.student_a2 = "stu-a2"
        self.student_b1 = "stu-b1"

        future_otp_expiry = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()

        db = sqlite3.connect(self.db_path)
        try:
            db.execute("INSERT INTO organizations (id, name) VALUES (?, ?)", (self.org_a, "Uni A"))
            db.execute("INSERT INTO organizations (id, name) VALUES (?, ?)", (self.org_b, "Uni B"))
            db.execute(
                "INSERT INTO projects (id, organization_id, name) VALUES (?, ?, ?)",
                (self.proj_a, self.org_a, "Project A"),
            )
            db.execute(
                "INSERT INTO projects (id, organization_id, name) VALUES (?, ?, ?)",
                (self.proj_b, self.org_b, "Project B"),
            )
            db.execute(
                "INSERT INTO student_teams (id, organization_id, project_id, name, passcode) VALUES (?, ?, ?, ?, ?)",
                (self.team_a, self.org_a, self.proj_a, "Alpha Team", "111111"),
            )
            db.execute(
                "INSERT INTO student_teams (id, organization_id, project_id, name, passcode) VALUES (?, ?, ?, ?, ?)",
                (self.team_b, self.org_b, self.proj_b, "Beta Team", "222222"),
            )
            db.execute(
                """
                INSERT INTO students (id, organization_id, team_id, email, name, otp_code, otp_expiry, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (self.student_a1, self.org_a, self.team_a, "alice@uni-a.de", "Alice", "123456", future_otp_expiry),
            )
            db.execute(
                """
                INSERT INTO students (id, organization_id, team_id, email, name, otp_code, otp_expiry, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (self.student_a2, self.org_a, self.team_a, "bob@uni-a.de", "Bob", "654321", future_otp_expiry),
            )
            db.execute(
                """
                INSERT INTO students (id, organization_id, team_id, email, name, otp_code, otp_expiry, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (self.student_b1, self.org_b, self.team_b, "carol@uni-b.de", "Carol", "999999", future_otp_expiry),
            )
            db.commit()
        finally:
            db.close()

        self.client = academic_server.app.test_client()
        self.admin_token_a = academic_server._issue_admin_session(
            {"sub": "admin-a", "role": "admin", "organization_id": self.org_a}
        )
        self.admin_token_b = academic_server._issue_admin_session(
            {"sub": "admin-b", "role": "admin", "organization_id": self.org_b}
        )

    def tearDown(self):
        academic_server.DB_PATH = self.orig_db_path
        gc.collect()
        self.tmpdir.cleanup()

    def _admin_headers(self, token):
        return {"Authorization": f"Bearer {token}"}

    def test_login_sets_online_and_logout_clears_online(self):
        # Initially offline, raw last_seen_at is not exposed
        res_before = self.client.get(
            f"/api/admin/students?team_id={self.team_a}",
            headers=self._admin_headers(self.admin_token_a),
        )
        self.assertEqual(res_before.status_code, 200)
        students_before = {s["id"]: s for s in res_before.get_json()}
        self.assertFalse(students_before[self.student_a1]["is_online"])
        self.assertNotIn("last_seen_at", students_before[self.student_a1])

        # Login via OTP sets student online immediately
        login_res = self.client.post(
            "/api/students/auth/verify-otp",
            json={"email": "alice@uni-a.de", "otp": "123456"},
        )
        self.assertEqual(login_res.status_code, 200)
        student_token = login_res.get_json()["token"]

        res_online = self.client.get(
            f"/api/admin/students?team_id={self.team_a}",
            headers=self._admin_headers(self.admin_token_a),
        )
        students_online = {s["id"]: s for s in res_online.get_json()}
        self.assertTrue(students_online[self.student_a1]["is_online"])
        self.assertFalse(students_online[self.student_a2]["is_online"])
        self.assertNotIn("last_seen_at", students_online[self.student_a1])

        teams_res = self.client.get(
            f"/api/admin/students/teams?project_id={self.proj_a}",
            headers=self._admin_headers(self.admin_token_a),
        )
        self.assertEqual(teams_res.status_code, 200)
        self.assertEqual(teams_res.get_json()[0]["online_count"], 1)

        # Logout clears last_seen_at immediately -> offline
        logout_res = self.client.post(
            "/api/auth/session/logout",
            headers={"Authorization": f"Bearer {student_token}"},
        )
        self.assertEqual(logout_res.status_code, 200)

        res_after = self.client.get(
            f"/api/admin/students?team_id={self.team_a}",
            headers=self._admin_headers(self.admin_token_a),
        )
        students_after = {s["id"]: s for s in res_after.get_json()}
        self.assertFalse(students_after[self.student_a1]["is_online"])

        teams_after = self.client.get(
            f"/api/admin/students/teams?project_id={self.proj_a}",
            headers=self._admin_headers(self.admin_token_a),
        )
        self.assertEqual(teams_after.get_json()[0]["online_count"], 0)

        db = sqlite3.connect(self.db_path)
        try:
            row = db.execute("SELECT last_seen_at FROM students WHERE id = ?", (self.student_a1,)).fetchone()
            self.assertIsNone(row[0])
        finally:
            db.close()

    def test_stale_timestamp_over_120s_is_offline_and_heartbeat_refreshes_with_throttle(self):
        login_res = self.client.post(
            "/api/students/auth/verify-otp",
            json={"email": "alice@uni-a.de", "otp": "123456"},
        )
        self.assertEqual(login_res.status_code, 200)
        student_token = login_res.get_json()["token"]

        # Set last_seen_at to 130 seconds ago -> offline
        stale_iso = academic_server._utc_now_iso(datetime.now(timezone.utc) - timedelta(seconds=130))
        db = sqlite3.connect(self.db_path)
        try:
            db.execute("UPDATE students SET last_seen_at = ? WHERE id = ?", (stale_iso, self.student_a1))
            db.commit()
        finally:
            db.close()

        res_stale = self.client.get(
            f"/api/admin/students?team_id={self.team_a}",
            headers=self._admin_headers(self.admin_token_a),
        )
        students_stale = {s["id"]: s for s in res_stale.get_json()}
        self.assertFalse(students_stale[self.student_a1]["is_online"])

        # Heartbeat restores online status
        hb_res = self.client.post(
            "/api/auth/session/activity",
            headers={"Authorization": f"Bearer {student_token}"},
        )
        self.assertEqual(hb_res.status_code, 200)

        res_fresh = self.client.get(
            f"/api/admin/students?team_id={self.team_a}",
            headers=self._admin_headers(self.admin_token_a),
        )
        students_fresh = {s["id"]: s for s in res_fresh.get_json()}
        self.assertTrue(students_fresh[self.student_a1]["is_online"])

        # Throttle check: timestamp 5s ago should NOT be overwritten by an immediate heartbeat
        recent_iso = academic_server._utc_now_iso(datetime.now(timezone.utc) - timedelta(seconds=5))
        db = sqlite3.connect(self.db_path)
        try:
            db.execute("UPDATE students SET last_seen_at = ? WHERE id = ?", (recent_iso, self.student_a1))
            db.commit()
        finally:
            db.close()

        hb_throttled = self.client.post(
            "/api/auth/session/activity",
            headers={"Authorization": f"Bearer {student_token}"},
        )
        self.assertEqual(hb_throttled.status_code, 200)

        db = sqlite3.connect(self.db_path)
        try:
            unchanged = db.execute("SELECT last_seen_at FROM students WHERE id = ?", (self.student_a1,)).fetchone()[0]
            self.assertEqual(unchanged, recent_iso)
        finally:
            db.close()

    def test_online_count_respects_organization_isolation(self):
        now_iso = academic_server._utc_now_iso()
        db = sqlite3.connect(self.db_path)
        try:
            # Mark Alice (Org A) and Carol (Org B) online; also add a cross-org row sharing team_a id to verify isolation
            db.execute("UPDATE students SET last_seen_at = ? WHERE id IN (?, ?)", (now_iso, self.student_a1, self.student_b1))
            db.execute(
                """
                INSERT INTO students (id, organization_id, team_id, email, name, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("stu-b-cross", self.org_b, self.team_a, "cross@uni-b.de", "CrossOrg", now_iso),
            )
            db.commit()
        finally:
            db.close()

        # Org A should only count Alice (1 online, 2 members), never stu-b-cross
        res_teams_a = self.client.get(
            "/api/admin/students/teams",
            headers=self._admin_headers(self.admin_token_a),
        )
        self.assertEqual(res_teams_a.status_code, 200)
        teams_a = res_teams_a.get_json()
        self.assertEqual(len(teams_a), 1)
        self.assertEqual(teams_a[0]["id"], self.team_a)
        self.assertEqual(teams_a[0]["members_count"], 2)
        self.assertEqual(teams_a[0]["online_count"], 1)

        # Org B should only see Beta Team (1 online, 1 member)
        res_teams_b = self.client.get(
            "/api/admin/students/teams",
            headers=self._admin_headers(self.admin_token_b),
        )
        self.assertEqual(res_teams_b.status_code, 200)
        teams_b = res_teams_b.get_json()
        self.assertEqual(len(teams_b), 1)
        self.assertEqual(teams_b[0]["id"], self.team_b)
        self.assertEqual(teams_b[0]["members_count"], 1)
        self.assertEqual(teams_b[0]["online_count"], 1)


if __name__ == "__main__":
    unittest.main()
