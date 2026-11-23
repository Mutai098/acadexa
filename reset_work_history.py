"""Clear Acadexa work and worker-payment history without changing accounts.

SAFETY:
  1) Run `python backup_acadexa.py` first and confirm both backup files were created.
  2) Run `python reset_work_history.py --backup-confirmed --confirm RESET-ACADEXA-WORK-HISTORY`.

This script intentionally preserves users, clients, credentials, verification/activation
status, worker IDs, education, premium levels, loyalty/stars, activation/payment records,
repository tasks, settings, and account data. It clears assignment/work history, related
billing/earnings/withdrawals and allocation history. It does not delete repository files.
"""
from __future__ import annotations
import argparse
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
os.chdir(BASE)

parser = argparse.ArgumentParser(description="Reset Acadexa work and worker-payment history")
parser.add_argument("--backup-confirmed", action="store_true", help="Confirm backup_acadexa.py completed successfully")
parser.add_argument("--confirm", default="", help="Must equal RESET-ACADEXA-WORK-HISTORY")
args = parser.parse_args()
if not args.backup_confirmed:
    raise SystemExit("STOP: First run `python backup_acadexa.py`, verify the database and uploads backups, then rerun with --backup-confirmed.")
if args.confirm != "RESET-ACADEXA-WORK-HISTORY":
    raise SystemExit("STOP: destructive confirmation missing. Use --confirm RESET-ACADEXA-WORK-HISTORY")

import app as acadexa

# Initialize additive schema first; no account or repository rows are reset.
acadexa.init_db()

DELETE_ORDER = [
    # Worker withdrawal/payment allocations and withdrawal requests/history.
    "withdrawal_earning_allocations",
    "withdrawals",
    "tutor_balance_adjustments",
    "lesson_earning_records",
    # Assignment billing and worker earnings.
    "billing_batch_items",
    "billing_batches",
    "assignment_earnings",
    # Submission, completion, progress and task history.
    "assignment_submission_versions",
    "assignment_archives",
    "task_reminder_events",
    "assignment_saves",
    "worker_assignment_feed",
    "assignment_claims",
    # Allocation and preparation history; keep the reusable repository.
    "allocation_batch_items",
    "allocation_batches",
    "prepared_assignment_items",
    "prepared_assignment_batches",
    "client_worker_action_log",
    "assignment_email_events",
    # Work assignments themselves. task_repository remains untouched.
    "assignments",
]

# Work-related notifications are removed; unrelated account/security notifications remain.
conn = None
try:
    with acadexa.app.app_context():
        conn = acadexa.db()
        # Discover tables so this works with older installations and optional tables.
        backend = os.environ.get("DB_BACKEND", "postgresql").strip().lower()
        if backend in ("mysql", "mariadb"):
            existing = {r[0] for r in conn.execute("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA=DATABASE()").fetchall()}
        else:
            existing = {r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname=current_schema()").fetchall()}

        # Capture submission file references before deleting records; only files under uploads are removed.
        file_refs = []
        if "assignment_claims" in existing:
            for row in conn.execute("SELECT submission_path FROM assignment_claims WHERE COALESCE(submission_path,'')<>''").fetchall():
                file_refs.append(row[0])
        if "assignment_submission_versions" in existing:
            for row in conn.execute("SELECT pdf_path,docx_path,uploaded_path FROM assignment_submission_versions").fetchall():
                file_refs.extend([v for v in row if v])

        counts = {}
        try:
            for table in DELETE_ORDER:
                if table in existing:
                    count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    conn.execute(f"DELETE FROM {table}")
                    counts[table] = int(count or 0)
            if "notifications" in existing:
                # Notifications schema has type/title/body columns in supported versions.
                cols = {r[0] for r in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='notifications'").fetchall()} if backend not in ("mysql", "mariadb") else {r[0] for r in conn.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='notifications'").fetchall()}
                text_cols = [c for c in ("event_key", "title", "body") if c in cols]
                if text_cols:
                    # Use POSITION instead of LIKE wildcards. PyMySQL applies
                    # printf-style interpolation even when params=(), so literal
                    # percent signs in a no-parameter query raise TypeError.
                    keywords = ("task", "assignment", "submission", "payment", "billing")
                    clause = " OR ".join(
                        f"POSITION('{word}' IN LOWER(COALESCE({c},''))) > 0"
                        for c in text_cols for word in keywords
                    )
                    n = conn.execute(f"SELECT COUNT(*) FROM notifications WHERE {clause}").fetchone()[0]
                    conn.execute(f"DELETE FROM notifications WHERE {clause}")
                    counts["work_notifications"] = int(n or 0)
            # Do not touch whatsapp_activation_codes or user verification/activation fields.
            if "audit_logs" in existing:
                work_actions = ("%assignment%", "%task%", "%billing%", "%earning%", "%withdrawal%", "%worker_payment%")
                clauses = " OR ".join("LOWER(COALESCE(action,'')) LIKE ?" for _ in work_actions)
                old_audit = conn.execute(f"SELECT COUNT(*) FROM audit_logs WHERE {clauses}", work_actions).fetchone()[0]
                conn.execute(f"DELETE FROM audit_logs WHERE {clauses}", work_actions)
                counts["work_audit_logs"] = int(old_audit or 0)
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        # Remove only referenced submission artifacts; repository attachment files are not referenced here.
        upload_root = Path(acadexa.UPLOAD_DIR).resolve()
        removed_files = 0
        for rel in file_refs:
            try:
                target = (upload_root / str(rel)).resolve()
                if target.is_file() and upload_root in target.parents:
                    target.unlink()
                    removed_files += 1
            except (OSError, ValueError):
                pass
        print("Acadexa work-history reset completed.")
        for table, count in counts.items():
            print(f"  {table}: {count} row(s) cleared")
        print(f"  submission files removed: {removed_files}")
        print("Preserved: accounts, credentials, client records, email/activation status, worker IDs, education, premium, loyalty/stars, activation payments, settings and task repository.")
except Exception:
    raise
