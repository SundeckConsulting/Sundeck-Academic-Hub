import io
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import academic_server
from academic_server import app, DB_PATH, _issue_session, realtime_manager
import backfill_upload_dates
from storage_service import ObjectStorageService


class UploadImprovementsTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.org_id = "upload-test-org"
        self.project_id = "upload-test-proj"
        self.team_id = "upload-test-team"
        self.student_id = "upload-test-student"
        self.admin_id = "upload-test-admin"
        self.created_file_ids = []
        self.created_resource_ids = []

        self.student_token = _issue_session(
            {"sub": self.student_id, "role": "student", "organization_id": self.org_id},
            3600,
        )
        self.admin_token = _issue_session(
            {"sub": self.admin_id, "role": "admin", "organization_id": self.org_id},
            3600,
        )

        with sqlite3.connect(DB_PATH) as db:
            db.execute(
                "INSERT OR REPLACE INTO projects (id, organization_id, name) VALUES (?, ?, ?)",
                (self.project_id, self.org_id, "Upload Test Project"),
            )
            db.execute(
                "INSERT OR REPLACE INTO student_teams (id, project_id, organization_id, name, passcode) VALUES (?, ?, ?, ?, ?)",
                (self.team_id, self.project_id, self.org_id, "Upload Team", "999999"),
            )
            db.execute(
                "INSERT OR REPLACE INTO students (id, organization_id, team_id, name, email) VALUES (?, ?, ?, ?, ?)",
                (self.student_id, self.org_id, self.team_id, "Test Student", "upload-student@test.edu"),
            )
            academic_server._ensure_student_consent_table(db)
            db.execute(
                """
                INSERT OR REPLACE INTO student_consent_events
                    (id, student_id, consent_type, granted, wording_version, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    "upload-test-consent",
                    self.student_id,
                    "privacy_notice_ack",
                    1,
                    academic_server.STUDENT_PRIVACY_NOTICE_VERSION,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            db.commit()

    def tearDown(self):
        with sqlite3.connect(DB_PATH) as db:
            for fid in self.created_file_ids:
                db.execute("DELETE FROM student_files WHERE id = ?", (fid,))
            for rid in self.created_resource_ids:
                db.execute("DELETE FROM project_resources WHERE id = ?", (rid,))
            db.execute("DELETE FROM student_files WHERE team_id = ? AND organization_id = ?", (self.team_id, self.org_id))
            db.execute("DELETE FROM project_resources WHERE project_id = ? AND organization_id = ?", (self.project_id, self.org_id))
            db.execute("DELETE FROM student_consent_events WHERE id = ?", ("upload-test-consent",))
            db.execute("DELETE FROM students WHERE id = ?", (self.student_id,))
            db.execute("DELETE FROM student_teams WHERE id = ?", (self.team_id,))
            db.execute("DELETE FROM projects WHERE id = ?", (self.project_id,))
            db.commit()

    def test_storage_service_streaming_and_presign(self):
        svc = ObjectStorageService.__new__(ObjectStorageService)
        svc.bucket_name = "academichub"
        svc.client = MagicMock()
        svc.client.generate_presigned_url.return_value = "https://eu2.contabostorage.com/academichub/key?sig=1"
        svc.client.head_object.return_value = {
            "ContentLength": 1234,
            "LastModified": datetime(2026, 10, 5, 12, 0, 0, tzinfo=timezone.utc),
        }

        buf = io.BytesIO(b"hello world")
        ref = svc.upload_fileobj("org/team/test.pdf", buf, "application/pdf", {"org_id": "org"})
        self.assertEqual(ref, "s3://academichub/org/team/test.pdf")
        svc.client.upload_fileobj.assert_called_once()

        url = svc.generate_presigned_upload_url("org/team/test.pdf", "application/pdf", expires_seconds=300)
        self.assertIn("contabostorage.com", url)
        svc.client.generate_presigned_url.assert_called_once()

        head = svc.head_object(ref)
        self.assertEqual(head["ContentLength"], 1234)

    def test_student_presign_and_complete_lifecycle(self):
        fake_storage = MagicMock()
        fake_storage.is_enabled = True
        fake_storage.generate_presigned_upload_url.return_value = "https://eu2.contabostorage.com/academichub/signed-put"
        fake_storage.head_object.return_value = {"ContentLength": 2048}
        fake_storage.reference_for.side_effect = lambda key: f"s3://academichub/{key}"

        with patch.object(academic_server, "storage_service", fake_storage), \
             patch.object(realtime_manager, "broadcast") as mock_broadcast:
            # 1. Presign should validate and NOT trigger SSE broadcast
            res = self.client.post(
                "/api/students/files/presign",
                headers={"Authorization": f"Bearer {self.student_token}"},
                json={"file_name": "report.pdf", "file_size": 2048, "file_type": "application/pdf"},
            )
            self.assertEqual(res.status_code, 200)
            presign_data = res.get_json()
            self.assertEqual(presign_data["upload_url"], "https://eu2.contabostorage.com/academichub/signed-put")
            self.assertIn("upload_token", presign_data)
            mock_broadcast.assert_not_called()

            # 2. Complete should verify via head_object, insert explicit UTC uploaded_at, and broadcast SSE
            res2 = self.client.post(
                "/api/students/files/complete",
                headers={"Authorization": f"Bearer {self.student_token}"},
                json={"upload_token": presign_data["upload_token"]},
            )
            self.assertEqual(res2.status_code, 200)
            complete_data = res2.get_json()
            self.assertTrue(complete_data["success"])
            file_id = complete_data["file"]["id"]
            self.created_file_ids.append(file_id)
            self.assertIn("T", complete_data["file"]["uploaded_at"])
            self.assertTrue(mock_broadcast.called)

            with sqlite3.connect(DB_PATH) as db:
                row = db.execute("SELECT uploaded_at, file_size FROM student_files WHERE id = ?", (file_id,)).fetchone()
                self.assertIsNotNone(row)
                self.assertIsNotNone(row[0])
                self.assertIn("+00:00", row[0])
                self.assertEqual(row[1], 2048)

    def test_student_fallback_upload_streams_and_sets_utc_timestamp(self):
        fake_storage = MagicMock()
        fake_storage.is_enabled = True
        fake_storage.upload_fileobj.side_effect = lambda key, stream, ct, meta: f"s3://academichub/{key}"

        with patch.object(academic_server, "storage_service", fake_storage):
            res = self.client.post(
                "/api/students/files",
                headers={"Authorization": f"Bearer {self.student_token}"},
                data={"file": (io.BytesIO(b"pdf-bytes-content"), "fallback.pdf")},
                content_type="multipart/form-data",
            )
            self.assertEqual(res.status_code, 200)
            fake_storage.upload_fileobj.assert_called_once()
            fake_storage.upload_bytes.assert_not_called()

            with sqlite3.connect(DB_PATH) as db:
                row = db.execute(
                    "SELECT id, uploaded_at FROM student_files WHERE team_id = ? AND file_name = ?",
                    (self.team_id, "fallback.pdf"),
                ).fetchone()
                self.assertIsNotNone(row)
                self.created_file_ids.append(row[0])
                self.assertIn("+00:00", row[1])

    def test_admin_project_resource_presign_and_complete(self):
        fake_storage = MagicMock()
        fake_storage.is_enabled = True
        fake_storage.generate_presigned_upload_url.return_value = "https://eu2.contabostorage.com/academichub/admin-put"
        fake_storage.head_object.return_value = {"ContentLength": 4096}
        fake_storage.reference_for.side_effect = lambda key: f"s3://academichub/{key}"

        with patch.object(academic_server, "storage_service", fake_storage):
            res = self.client.post(
                f"/api/admin/projects/{self.project_id}/resources/presign",
                headers={"Authorization": f"Bearer {self.admin_token}"},
                json={"file_name": "syllabus.pdf", "file_size": 4096, "file_type": "application/pdf"},
            )
            self.assertEqual(res.status_code, 200)
            presign_data = res.get_json()

            res2 = self.client.post(
                f"/api/admin/projects/{self.project_id}/resources/complete",
                headers={"Authorization": f"Bearer {self.admin_token}"},
                json={"upload_token": presign_data["upload_token"]},
            )
            self.assertEqual(res2.status_code, 201)
            rid = res2.get_json()["resource"]["id"]
            self.created_resource_ids.append(rid)

    def test_backfill_script_dry_run_and_apply_on_temp_db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_db = os.path.join(tmpdir, "test_backfill.db")
            local_file = os.path.join(tmpdir, "local.txt")
            with open(local_file, "wb") as f:
                f.write(b"abc")

            db = sqlite3.connect(temp_db)
            try:
                db.execute(
                    """
                    CREATE TABLE student_files (
                        id TEXT PRIMARY KEY,
                        file_name TEXT,
                        file_path TEXT,
                        uploaded_at TEXT
                    )
                    """
                )
                db.execute("INSERT INTO student_files VALUES ('r1', 's3.pdf', 's3://academichub/a/b/s3.pdf', NULL)")
                db.execute("INSERT INTO student_files VALUES ('r2', 'local.txt', ?, '0')", (local_file,))
                db.execute("INSERT INTO student_files VALUES ('r3', 'valid.pdf', 's3://academichub/a/b/v.pdf', '2026-10-01T10:00:00+00:00')")
                db.commit()
            finally:
                db.close()

            fake_svc = MagicMock()
            fake_svc.is_enabled = True
            fake_svc.head_object.return_value = {
                "LastModified": datetime(2026, 9, 15, 8, 30, 0, tzinfo=timezone.utc)
            }

            with patch.object(backfill_upload_dates, "ObjectStorageService", return_value=fake_svc):
                rc = backfill_upload_dates.run_backfill(temp_db, batch_size=50, pause_seconds=0, dry_run=True)
                self.assertEqual(rc, 0)
                db = sqlite3.connect(temp_db)
                try:
                    self.assertIsNone(db.execute("SELECT uploaded_at FROM student_files WHERE id='r1'").fetchone()[0])
                finally:
                    db.close()

                rc2 = backfill_upload_dates.run_backfill(temp_db, batch_size=1, pause_seconds=0, dry_run=False)
                self.assertEqual(rc2, 0)
                db = sqlite3.connect(temp_db)
                try:
                    r1_ts = db.execute("SELECT uploaded_at FROM student_files WHERE id='r1'").fetchone()[0]
                    r2_ts = db.execute("SELECT uploaded_at FROM student_files WHERE id='r2'").fetchone()[0]
                    r3_ts = db.execute("SELECT uploaded_at FROM student_files WHERE id='r3'").fetchone()[0]
                    self.assertEqual(r1_ts, "2026-09-15T08:30:00+00:00")
                    self.assertIn("+00:00", r2_ts)
                    self.assertEqual(r3_ts, "2026-10-01T10:00:00+00:00")
                finally:
                    db.close()


if __name__ == "__main__":
    unittest.main()
