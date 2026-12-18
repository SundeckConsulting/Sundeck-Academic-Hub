import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone

import academic_server
from academic_server import app, DB_PATH, _issue_session
import cleanup_orphans


class OrphanPreventionAndCleanupTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.org_id = "orphan-test-org"
        self.proj_a = "orphan-test-proj-a"
        self.proj_b = "orphan-test-proj-b"
        self.team_keep = "orphan-test-team-keep"
        self.team_del = "orphan-test-team-del"
        self.team_move = "orphan-test-team-move"
        self.student_keep = "orphan-test-stu-keep"

        self.admin_token = _issue_session(
            {"sub": "admin-orphan", "role": "admin", "organization_id": self.org_id},
            3600,
        )
        self.student_token = _issue_session(
            {"sub": self.student_keep, "role": "student", "organization_id": self.org_id},
            3600,
        )

        now = datetime.now(timezone.utc).isoformat()
        db = sqlite3.connect(DB_PATH)
        try:
            academic_server._ensure_project_management_tables(db)
            academic_server._ensure_student_consent_table(db)
            db.execute("INSERT OR REPLACE INTO projects (id, organization_id, name) VALUES (?, ?, ?)", (self.proj_a, self.org_id, "Proj A"))
            db.execute("INSERT OR REPLACE INTO projects (id, organization_id, name) VALUES (?, ?, ?)", (self.proj_b, self.org_id, "Proj B"))
            db.execute("INSERT OR REPLACE INTO student_teams (id, project_id, organization_id, name, passcode) VALUES (?, ?, ?, ?, ?)", (self.team_keep, self.proj_a, self.org_id, "Keep Team", "111111"))
            db.execute("INSERT OR REPLACE INTO student_teams (id, project_id, organization_id, name, passcode) VALUES (?, ?, ?, ?, ?)", (self.team_del, self.proj_a, self.org_id, "Delete Team", "222222"))
            db.execute("INSERT OR REPLACE INTO student_teams (id, project_id, organization_id, name, passcode) VALUES (?, ?, ?, ?, ?)", (self.team_move, self.proj_a, self.org_id, "Move Team", "333333"))
            db.execute("INSERT OR REPLACE INTO students (id, organization_id, team_id, name, email) VALUES (?, ?, ?, ?, ?)", (self.student_keep, self.org_id, self.team_keep, "Keep Student", "keep@orphan.test"))
            db.execute(
                """
                INSERT OR REPLACE INTO student_consent_events
                    (id, student_id, consent_type, granted, wording_version, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("orphan-test-consent", self.student_keep, "privacy_notice_ack", 1, academic_server.STUDENT_PRIVACY_NOTICE_VERSION, now),
            )

            # Seed WPs, activities, tasks, dependencies, deliverables, folders for team_del
            db.execute("INSERT OR REPLACE INTO work_packages (id, organization_id, project_id, team_id, name, description, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("wp-keep", self.org_id, self.proj_a, self.team_keep, "Keep WP", "", now))
            db.execute("INSERT OR REPLACE INTO activities (id, organization_id, project_id, work_package_id, name, description, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("act-keep", self.org_id, self.proj_a, "wp-keep", "Keep Act", "", now))
            db.execute("INSERT OR REPLACE INTO project_tasks (id, organization_id, project_id, team_id, activity_id, name, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("task-keep", self.org_id, self.proj_a, self.team_keep, "act-keep", "Keep Task", now))

            db.execute("INSERT OR REPLACE INTO work_packages (id, organization_id, project_id, team_id, name, description, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("wp-del", self.org_id, self.proj_a, self.team_del, "Delete WP", "", now))
            db.execute("INSERT OR REPLACE INTO activities (id, organization_id, project_id, work_package_id, name, description, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("act-del", self.org_id, self.proj_a, "wp-del", "Delete Act", "", now))
            db.execute("INSERT OR REPLACE INTO project_tasks (id, organization_id, project_id, team_id, activity_id, name, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("task-del", self.org_id, self.proj_a, self.team_del, "act-del", "Delete Task", now))
            db.execute("INSERT OR REPLACE INTO project_dependencies (id, organization_id, project_id, from_task_id, to_task_id, created_at, request_from_team_id, request_from_wp_id, request_from_act_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", ("dep-del-1", self.org_id, self.proj_a, "task-del", "task-keep", now, self.team_del, "wp-del", "act-del"))
            db.execute("INSERT OR REPLACE INTO project_dependencies (id, organization_id, project_id, from_task_id, to_task_id, created_at, request_from_team_id) VALUES (?, ?, ?, ?, ?, ?, ?)", ("dep-del-2", self.org_id, self.proj_a, "task-keep", f"TEAM_{self.team_del}", now, self.team_keep))
            db.execute("INSERT OR REPLACE INTO project_deliverables (id, organization_id, project_id, team_id, task_id, name, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("deliv-del", self.org_id, self.proj_a, self.team_del, "task-del", "Del Deliverable", now))
            db.execute("INSERT OR REPLACE INTO student_file_folders (id, team_id, organization_id, name) VALUES (?, ?, ?, ?)", ("folder-del", self.team_del, self.org_id, "Del Folder"))

            # Seed WPs, activities, tasks for team_move
            db.execute("INSERT OR REPLACE INTO work_packages (id, organization_id, project_id, team_id, name, description, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("wp-move", self.org_id, self.proj_a, self.team_move, "Move WP", "", now))
            db.execute("INSERT OR REPLACE INTO activities (id, organization_id, project_id, work_package_id, name, description, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("act-move", self.org_id, self.proj_a, "wp-move", "Move Act", "", now))
            db.execute("INSERT OR REPLACE INTO project_tasks (id, organization_id, project_id, team_id, activity_id, name, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("task-move", self.org_id, self.proj_a, self.team_move, "act-move", "Move Task", now))

            # Seed an already-orphaned WP + activity directly to verify defensive read filtering
            db.execute("INSERT OR REPLACE INTO work_packages (id, organization_id, project_id, team_id, name, description, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("wp-ghost", self.org_id, self.proj_a, "nonexistent-team-id", "Ghost WP", "", now))
            db.execute("INSERT OR REPLACE INTO activities (id, organization_id, project_id, work_package_id, name, description, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", ("act-ghost", self.org_id, self.proj_a, "wp-ghost", "Ghost Act", "", now))
            db.commit()
        finally:
            db.close()

    def tearDown(self):
        db = sqlite3.connect(DB_PATH)
        try:
            for tbl in ("project_dependencies", "project_deliverables", "project_tasks", "activities", "work_packages", "student_file_folders", "student_files", "students", "student_teams", "projects"):
                db.execute(f"DELETE FROM {tbl} WHERE organization_id = ?", (self.org_id,))
            db.execute("DELETE FROM student_consent_events WHERE id = ?", ("orphan-test-consent",))
            db.commit()
        finally:
            db.close()

    def test_delete_team_cascades_all_related_records(self):
        res = self.client.delete(
            f"/api/admin/students/teams/{self.team_del}",
            headers={"Authorization": f"Bearer {self.admin_token}"},
        )
        self.assertEqual(res.status_code, 200)

        db = sqlite3.connect(DB_PATH)
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM work_packages WHERE team_id = ?", (self.team_del,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM activities WHERE id = 'act-del'").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM project_tasks WHERE team_id = ?", (self.team_del,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM project_dependencies WHERE id IN ('dep-del-1', 'dep-del-2')").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM project_deliverables WHERE team_id = ?", (self.team_del,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM student_file_folders WHERE team_id = ?", (self.team_del,)).fetchone()[0], 0)
            # Keep team data untouched
            self.assertEqual(db.execute("SELECT COUNT(*) FROM work_packages WHERE id = 'wp-keep'").fetchone()[0], 1)
        finally:
            db.close()

    def test_update_team_project_moves_work_packages_activities_and_tasks(self):
        res = self.client.put(
            f"/api/admin/students/teams/{self.team_move}",
            headers={"Authorization": f"Bearer {self.admin_token}"},
            json={"name": "Move Team Renamed", "project_id": self.proj_b},
        )
        self.assertEqual(res.status_code, 200)

        db = sqlite3.connect(DB_PATH)
        try:
            self.assertEqual(db.execute("SELECT project_id FROM work_packages WHERE id = 'wp-move'").fetchone()[0], self.proj_b)
            self.assertEqual(db.execute("SELECT project_id FROM activities WHERE id = 'act-move'").fetchone()[0], self.proj_b)
            self.assertEqual(db.execute("SELECT project_id FROM project_tasks WHERE id = 'task-move'").fetchone()[0], self.proj_b)
        finally:
            db.close()

    def test_read_endpoints_exclude_orphaned_work_packages_and_activities(self):
        wp_res = self.client.get(
            f"/api/projects/{self.proj_a}/work_packages",
            headers={"Authorization": f"Bearer {self.student_token}"},
        )
        self.assertEqual(wp_res.status_code, 200)
        wp_ids = {w["id"] for w in wp_res.get_json()["work_packages"]}
        self.assertIn("wp-keep", wp_ids)
        self.assertNotIn("wp-ghost", wp_ids)

        act_res = self.client.get(
            f"/api/projects/{self.proj_a}/activities",
            headers={"Authorization": f"Bearer {self.student_token}"},
        )
        self.assertEqual(act_res.status_code, 200)
        act_ids = {a["id"] for a in act_res.get_json()["activities"]}
        self.assertIn("act-keep", act_ids)
        self.assertNotIn("act-ghost", act_ids)

    def test_cleanup_orphans_script_dry_run_and_execute(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_db = os.path.join(tmpdir, "temp_academic.db")
            db = sqlite3.connect(temp_db)
            try:
                db.execute("CREATE TABLE student_teams (id TEXT PRIMARY KEY, project_id TEXT, organization_id TEXT, name TEXT)")
                db.execute("CREATE TABLE work_packages (id TEXT PRIMARY KEY, organization_id TEXT, project_id TEXT, team_id TEXT, name TEXT, description TEXT, created_at TEXT)")
                db.execute("CREATE TABLE activities (id TEXT PRIMARY KEY, organization_id TEXT, project_id TEXT, work_package_id TEXT, name TEXT, description TEXT, created_at TEXT)")
                db.execute("CREATE TABLE project_tasks (id TEXT PRIMARY KEY, organization_id TEXT, project_id TEXT, team_id TEXT, activity_id TEXT, name TEXT, status TEXT, created_at TEXT)")
                db.execute("CREATE TABLE project_dependencies (id TEXT PRIMARY KEY, organization_id TEXT, project_id TEXT, from_task_id TEXT, to_task_id TEXT, request_from_team_id TEXT, request_from_wp_id TEXT, request_from_act_id TEXT)")
                db.execute("CREATE TABLE project_deliverables (id TEXT PRIMARY KEY, organization_id TEXT, project_id TEXT, team_id TEXT, task_id TEXT, name TEXT)")
                db.execute("CREATE TABLE student_file_folders (id TEXT PRIMARY KEY, team_id TEXT, organization_id TEXT, name TEXT)")

                db.execute("INSERT INTO student_teams VALUES ('t-live', 'p1', 'o1', 'Live Team')")
                db.execute("INSERT INTO work_packages VALUES ('wp-live', 'o1', 'p1', 't-live', 'Live WP', '', '2026-10-01')")
                db.execute("INSERT INTO work_packages VALUES ('wp-test', 'o1', 'p1', 't-dead', 'Test', '', '2026-10-01')")
                db.execute("INSERT INTO activities VALUES ('act-dead', 'o1', 'p1', 'wp-test', 'Dead Act', '', '2026-10-01')")
                db.execute("INSERT INTO project_tasks VALUES ('task-dead', 'o1', 'p1', 't-dead', 'act-dead', 'Dead Task', 'Open', '2026-10-01')")
                db.execute("INSERT INTO project_dependencies VALUES ('dep-dead', 'o1', 'p1', 'task-dead', 'TEAM_t-dead', 't-dead', 'wp-test', 'act-dead')")
                db.execute("INSERT INTO project_deliverables VALUES ('deliv-dead', 'o1', 'p1', 't-dead', 'task-dead', 'Dead Deliv')")
                db.execute("INSERT INTO student_file_folders VALUES ('fold-dead', 't-dead', 'o1', 'Dead Folder')")
                db.commit()
            finally:
                db.close()

            # Dry run leaves DB untouched and creates no .bak file
            self.assertEqual(cleanup_orphans.run_cleanup(temp_db, execute=False), 0)
            self.assertEqual([f for f in os.listdir(tmpdir) if f.endswith(".bak")], [])
            db = sqlite3.connect(temp_db)
            try:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM work_packages").fetchone()[0], 2)
            finally:
                db.close()

            # Execute creates .bak backup and deletes all orphaned rows while preserving live rows
            self.assertEqual(cleanup_orphans.run_cleanup(temp_db, execute=True), 0)
            baks = [f for f in os.listdir(tmpdir) if f.endswith(".bak")]
            self.assertEqual(len(baks), 1)
            db = sqlite3.connect(temp_db)
            try:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM work_packages").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM activities").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM project_tasks").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM project_dependencies").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM project_deliverables").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM student_file_folders").fetchone()[0], 0)
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
