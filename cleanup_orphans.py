#!/usr/bin/env python3
"""
Standalone cleanup script for orphaned Academic Hub records whose parent team
(or parent work package / activity / task) was deleted.

Defaults to --dry-run (read-only). Pass --execute to create a timestamped .bak
copy of the SQLite database and delete the orphaned records in a transaction.

Usage:
    python cleanup_orphans.py /path/to/academic.db
    python cleanup_orphans.py /path/to/academic.db --dry-run
    python cleanup_orphans.py /path/to/academic.db --execute
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime


def _table_exists(cur, table_name):
    row = cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _create_online_backup(db_path):
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = f"{db_path}.{ts}.bak"
    src = sqlite3.connect(db_path, timeout=10.0)
    dst = sqlite3.connect(backup_path)
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()
    return backup_path


def find_orphans(conn):
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    if not _table_exists(cur, "student_teams"):
        raise RuntimeError("Table 'student_teams' does not exist in this database.")

    teams_by_id = {
        row["id"]: dict(row)
        for row in cur.execute("SELECT id, project_id, organization_id, name FROM student_teams").fetchall()
    }
    valid_team_ids = set(teams_by_id.keys())

    # 1. Orphaned work packages (team_id missing from student_teams)
    orphan_wps = []
    valid_wp_ids = set()
    mismatched_project_wps = []
    if _table_exists(cur, "work_packages"):
        for row in cur.execute("SELECT * FROM work_packages").fetchall():
            wp = dict(row)
            team = teams_by_id.get(wp["team_id"])
            if team is None:
                orphan_wps.append(wp)
            else:
                valid_wp_ids.add(wp["id"])
                if team.get("project_id") != wp.get("project_id"):
                    mismatched_project_wps.append((wp, team))

    # 2. Orphaned activities (work_package_id not in surviving work_packages)
    orphan_activities = []
    valid_act_ids = set()
    if _table_exists(cur, "activities"):
        for row in cur.execute("SELECT * FROM activities").fetchall():
            act = dict(row)
            if act["work_package_id"] not in valid_wp_ids:
                orphan_activities.append(act)
            else:
                valid_act_ids.add(act["id"])

    # 3. Orphaned tasks (team_id not in student_teams OR non-null activity_id not in surviving activities)
    orphan_tasks = []
    valid_task_ids = set()
    if _table_exists(cur, "project_tasks"):
        for row in cur.execute("SELECT * FROM project_tasks").fetchall():
            task = dict(row)
            act_id = task.get("activity_id")
            if task["team_id"] not in valid_team_ids or (act_id and act_id not in valid_act_ids):
                orphan_tasks.append(task)
            else:
                valid_task_ids.add(task["id"])

    # 4. Orphaned dependencies
    orphan_deps = []
    if _table_exists(cur, "project_dependencies"):
        for row in cur.execute("SELECT * FROM project_dependencies").fetchall():
            dep = dict(row)
            reasons = []
            req_team = dep.get("request_from_team_id")
            req_wp = dep.get("request_from_wp_id")
            req_act = dep.get("request_from_act_id")
            from_tid = dep.get("from_task_id") or ""
            to_tid = dep.get("to_task_id") or ""

            if req_team and req_team not in valid_team_ids:
                reasons.append(f"deleted request_from_team_id={req_team}")
            if req_wp and req_wp not in valid_wp_ids:
                reasons.append(f"orphaned request_from_wp_id={req_wp}")
            if req_act and req_act not in valid_act_ids:
                reasons.append(f"orphaned request_from_act_id={req_act}")
            if to_tid.startswith("TEAM_"):
                target_team = to_tid[5:]
                if target_team not in valid_team_ids:
                    reasons.append(f"deleted target team={target_team}")
            elif to_tid and to_tid not in valid_task_ids:
                reasons.append(f"orphaned to_task_id={to_tid}")
            if from_tid and not from_tid.startswith("PENDING_") and from_tid not in valid_task_ids:
                reasons.append(f"orphaned from_task_id={from_tid}")

            if reasons:
                dep["_reasons"] = ", ".join(reasons)
                orphan_deps.append(dep)

    # 5. Orphaned project deliverables
    orphan_deliverables = []
    if _table_exists(cur, "project_deliverables"):
        for row in cur.execute("SELECT * FROM project_deliverables").fetchall():
            deliv = dict(row)
            if deliv["team_id"] not in valid_team_ids:
                orphan_deliverables.append(deliv)

    # 6. Orphaned student file folders
    orphan_folders = []
    if _table_exists(cur, "student_file_folders"):
        for row in cur.execute("SELECT * FROM student_file_folders").fetchall():
            folder = dict(row)
            if folder["team_id"] not in valid_team_ids:
                orphan_folders.append(folder)

    return {
        "work_packages": orphan_wps,
        "activities": orphan_activities,
        "project_tasks": orphan_tasks,
        "project_dependencies": orphan_deps,
        "project_deliverables": orphan_deliverables,
        "student_file_folders": orphan_folders,
        "mismatched_project_wps": mismatched_project_wps,
    }


def _print_report(orphans, db_path, execute):
    mode = "EXECUTE" if execute else "DRY-RUN (no changes will be made)"
    print(f"=== Orphan Cleanup Report [{mode}] ===")
    print(f"Database: {db_path}\n")

    print(f"Orphaned work_packages: {len(orphans['work_packages'])}")
    for wp in orphans["work_packages"]:
        print(
            f"  - id={wp['id']} name={wp['name']!r} "
            f"team_id={wp['team_id']} project_id={wp['project_id']} created_at={wp.get('created_at')}"
        )

    print(f"\nOrphaned activities: {len(orphans['activities'])}")
    for act in orphans["activities"]:
        print(
            f"  - id={act['id']} name={act['name']!r} "
            f"work_package_id={act['work_package_id']} project_id={act['project_id']}"
        )

    print(f"\nOrphaned project_tasks: {len(orphans['project_tasks'])}")
    for task in orphans["project_tasks"]:
        print(
            f"  - id={task['id']} name={task['name']!r} "
            f"team_id={task['team_id']} activity_id={task.get('activity_id')} status={task.get('status')}"
        )

    print(f"\nOrphaned project_dependencies: {len(orphans['project_dependencies'])}")
    for dep in orphans["project_dependencies"]:
        print(
            f"  - id={dep['id']} from_task_id={dep.get('from_task_id')} "
            f"to_task_id={dep.get('to_task_id')} reason=({dep.get('_reasons')})"
        )

    print(f"\nOrphaned project_deliverables: {len(orphans['project_deliverables'])}")
    for deliv in orphans["project_deliverables"]:
        print(
            f"  - id={deliv['id']} name={deliv['name']!r} "
            f"team_id={deliv['team_id']} project_id={deliv['project_id']}"
        )

    print(f"\nOrphaned student_file_folders: {len(orphans['student_file_folders'])}")
    for folder in orphans["student_file_folders"]:
        print(
            f"  - id={folder['id']} name={folder['name']!r} team_id={folder['team_id']}"
        )

    if orphans["mismatched_project_wps"]:
        print(f"\n[WARNING] Work packages whose team exists in a DIFFERENT project: {len(orphans['mismatched_project_wps'])}")
        for wp, team in orphans["mismatched_project_wps"]:
            print(
                f"  - wp_id={wp['id']} name={wp['name']!r} wp.project_id={wp['project_id']} "
                f"vs team={team['name']!r} team.project_id={team['project_id']}"
            )


def run_cleanup(db_path, execute=False):
    if not os.path.isfile(db_path):
        print(f"ERROR: Database file not found: {db_path}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(db_path, timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout = 5000;")
        orphans = find_orphans(conn)
        _print_report(orphans, db_path, execute=execute)

        total = sum(
            len(orphans[k])
            for k in (
                "work_packages",
                "activities",
                "project_tasks",
                "project_dependencies",
                "project_deliverables",
                "student_file_folders",
            )
        )
        print(f"\nTotal orphaned rows detected: {total}")

        if not execute:
            print("Dry-run complete. Re-run with --execute to back up and delete these rows.")
            return 0

        if total == 0:
            print("Nothing to delete.")
            return 0

        backup_path = _create_online_backup(db_path)
        print(f"Created online backup: {backup_path}")

        cur = conn.cursor()
        deleted = {}
        deletion_order = [
            "project_dependencies",
            "project_deliverables",
            "project_tasks",
            "activities",
            "work_packages",
            "student_file_folders",
        ]
        for table in deletion_order:
            ids = [row["id"] for row in orphans[table]]
            if not ids:
                deleted[table] = 0
                continue
            placeholders = ",".join("?" for _ in ids)
            cur.execute(f"DELETE FROM {table} WHERE id IN ({placeholders})", ids)
            deleted[table] = cur.rowcount

        conn.commit()
        print("Cleanup committed successfully:")
        for table in deletion_order:
            print(f"  - {table}: deleted {deleted[table]} row(s)")
        return 0
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(
        description="Inspect and clean up orphaned Academic Hub rows referencing deleted teams."
    )
    parser.add_argument("db_path", help="Path to SQLite database (e.g. /path/to/academic.db)")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="List orphaned rows without modifying the database (default).",
    )
    mode_group.add_argument(
        "--execute",
        action="store_true",
        help="Create a timestamped .bak backup and delete all detected orphaned rows.",
    )
    args = parser.parse_args()
    sys.exit(run_cleanup(args.db_path, execute=args.execute))


if __name__ == "__main__":
    main()
