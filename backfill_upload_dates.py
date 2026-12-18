#!/usr/bin/env python3
"""
Safe, idempotent online backfill for missing or epoch-zero `student_files.uploaded_at` timestamps.

Usage:
    python backfill_upload_dates.py --dry-run
    python backfill_upload_dates.py
"""
import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

from storage_service import ObjectStorageService


DEFAULT_DB_PATH = os.path.join(BASE_DIR, "academic.db")


def resolve_timestamp(file_path, storage_service):
    """Return (iso_utc_timestamp, source_label) or (None, reason)."""
    if not file_path:
        return None, "empty file_path"

    if isinstance(file_path, str) and file_path.startswith("s3://"):
        if not storage_service.is_enabled:
            return None, "object storage disabled"
        head = storage_service.head_object(file_path)
        if not head:
            return None, "s3 object not found"
        last_modified = head.get("LastModified")
        if not isinstance(last_modified, datetime):
            return None, "s3 LastModified unavailable"
        if last_modified.tzinfo is None:
            last_modified = last_modified.replace(tzinfo=timezone.utc)
        return last_modified.astimezone(timezone.utc).isoformat(), "s3:LastModified"

    if os.path.isfile(file_path):
        mtime = os.path.getmtime(file_path)
        return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(), "local:mtime"

    return None, "local file missing"


def run_backfill(db_path, batch_size=50, pause_seconds=0.1, dry_run=False):
    if not os.path.isfile(db_path):
        print(f"ERROR: Database file not found: {db_path}", file=sys.stderr)
        return 1

    storage_service = ObjectStorageService()
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 5000;")
        journal_mode = conn.execute("PRAGMA journal_mode = WAL;").fetchone()
        print(
            f"[backfill] Connected to {db_path} "
            f"(journal_mode={journal_mode[0] if journal_mode else 'unknown'}, "
            f"storage_enabled={storage_service.is_enabled}, dry_run={dry_run})"
        )

        rows = conn.execute(
            """
            SELECT id, file_name, file_path, uploaded_at
            FROM student_files
            WHERE uploaded_at IS NULL
               OR TRIM(CAST(uploaded_at AS TEXT)) = ''
               OR TRIM(CAST(uploaded_at AS TEXT)) = '0'
            """
        ).fetchall()

        total_candidates = len(rows)
        print(f"[backfill] Found {total_candidates} row(s) with NULL/empty/'0' uploaded_at.")
        if total_candidates == 0:
            return 0

        updates = []
        s3_resolved = 0
        local_resolved = 0
        skipped = 0

        for row in rows:
            ts, source = resolve_timestamp(row["file_path"], storage_service)
            if ts:
                updates.append((ts, row["id"], row["file_name"], source))
                if source.startswith("s3:"):
                    s3_resolved += 1
                else:
                    local_resolved += 1
            else:
                skipped += 1
                print(
                    f"  [skip] id={row['id']} file={row['file_name']!r} "
                    f"reason={source} path={row['file_path']!r}"
                )

        print(
            f"[backfill] Resolvable: {len(updates)} "
            f"(S3: {s3_resolved}, local: {local_resolved}); skipped: {skipped}."
        )

        if dry_run:
            for ts, row_id, file_name, source in updates[:20]:
                print(f"  [dry-run] id={row_id} file={file_name!r} -> {ts} ({source})")
            if len(updates) > 20:
                print(f"  [dry-run] ... and {len(updates) - 20} more row(s).")
            print("[backfill] Dry-run complete. No database rows were modified.")
            return 0

        updated_total = 0
        for start in range(0, len(updates), batch_size):
            batch = updates[start : start + batch_size]
            cur = conn.cursor()
            for ts, row_id, _file_name, _source in batch:
                cur.execute(
                    """
                    UPDATE student_files
                    SET uploaded_at = ?
                    WHERE id = ?
                      AND (
                          uploaded_at IS NULL
                          OR TRIM(CAST(uploaded_at AS TEXT)) = ''
                          OR TRIM(CAST(uploaded_at AS TEXT)) = '0'
                      )
                    """,
                    (ts, row_id),
                )
                updated_total += cur.rowcount
            conn.commit()
            print(
                f"[backfill] Committed batch {(start // batch_size) + 1} "
                f"({min(start + batch_size, len(updates))}/{len(updates)} processed, "
                f"{updated_total} updated)."
            )
            if start + batch_size < len(updates) and pause_seconds > 0:
                time.sleep(pause_seconds)

        print(f"[backfill] Completed successfully. Total rows updated: {updated_total}.")
        return 0
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(
        description="Backfill missing student_files.uploaded_at timestamps from Contabo S3 or local disk."
    )
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to SQLite database (default: academic.db)")
    parser.add_argument("--batch-size", type=int, default=50, help="Rows updated per transaction (default: 50)")
    parser.add_argument("--pause", type=float, default=0.1, help="Seconds to pause between batches (default: 0.1)")
    parser.add_argument("--dry-run", action="store_true", help="Report affected rows without modifying the database")
    args = parser.parse_args()
    sys.exit(run_backfill(args.db, batch_size=max(1, args.batch_size), pause_seconds=max(0.0, args.pause), dry_run=args.dry_run))


if __name__ == "__main__":
    main()
