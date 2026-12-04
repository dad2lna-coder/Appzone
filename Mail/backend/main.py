from __future__ import annotations
















"""
MailOps Local HTTP Server & API Router (Phase 6).
Uses only Python's standard library so portable Python runs with zero external installs.
"""


import csv
import io
import json
import mimetypes
import re
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from backend.ai_handoff import (
    commit_ai_import,
    export_ai_package,
    generate_demo_ai_sample,
    get_handoff_status,
    validate_ai_import,
)
from backend.classifier import (
    bulk_approve_classifications,
    create_rule,
    delete_rule,
    get_classification_summary,
    list_rules,
    override_message_classification,
    query_classification_queue,
    run_classification_analysis,
    toggle_rule,
)
from backend.config import PROJECT_ROOT, configure_logging, load_config, resolve_project_path
from backend.database import Database, utc_now
from backend.folder_manager import (
    approve_all_proposed_folders,
    assign_classifications_to_folder,
    create_proposed_folder,
    delete_proposed_folder,
    export_folder_structure,
    get_folder_architect_state,
    get_folder_messages_preview,
    move_proposed_folder,
    rename_proposed_folder,
    set_folder_approval,
)
from backend.mailbox_analyzer import (
    bulk_update_message_status,
    get_dashboard_metrics,
    get_explorer_filter_options,
    get_message_detail,
    query_messages,
)
from backend import graph_client as _graph_client
from backend import outlook_connector as _outlook_connector
from backend import outlook_client as _outlook_client
from backend import outlook_scanner as _outlook_scanner

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/png", ".png")

ALLOWED_STATIC_PREFIXES = ("/css/", "/js/", "/assets/")
_MIGRATE_LIMIT = 25


def _migrate_table(conn: Any, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _migrate_mailbox(conn: Any, role: str, display_name: str) -> int:
    name = (display_name or role).strip() or role
    email = f"{role}.{name}".replace(" ", "")[:180] + "@outlook.local"
    row = conn.execute("SELECT id FROM mailboxes WHERE email_address = ?", (email,)).fetchone()
    if row:
        return int(row["id"])
    now = utc_now()
    cur = conn.execute(
        """
        INSERT INTO mailboxes (
            role, display_name, email_address, tenant_id, connection_status,
            is_read_only, last_synced_at, created_at, updated_at
        ) VALUES (?, ?, ?, '', 'connected', 0, ?, ?, ?)
        """,
        (role, name, email, now, now, now),
    )
    return int(cur.lastrowid)


def _migrate_candidates(conn: Any) -> list[Any]:
    cls_cols = {row["name"] for row in conn.execute("PRAGMA table_info(classifications)").fetchall()}
    if "suggested_folder_id" in cls_cols and "proposed_folder_id" in cls_cols:
        class_folder = "COALESCE(c.suggested_folder_id, c.proposed_folder_id)"
    elif "suggested_folder_id" in cls_cols:
        class_folder = "c.suggested_folder_id"
    elif "proposed_folder_id" in cls_cols:
        class_folder = "c.proposed_folder_id"
    else:
        class_folder = "NULL"
    if _migrate_table(conn, "outlook_item_map"):
        entry = """
            COALESCE(
                NULLIF(m.source_message_id, ''),
                (
                    SELECT om.outlook_entry_id FROM outlook_item_map om
                    WHERE om.message_id = m.id
                      AND om.internet_message_id != ''
                      AND om.internet_message_id = IFNULL(m.internet_message_id, '')
                    LIMIT 1
                ),
                (
                    SELECT om.outlook_entry_id FROM outlook_item_map om
                    WHERE om.message_id = m.id
                      AND (SELECT COUNT(*) FROM outlook_item_map om2 WHERE om2.message_id = m.id) = 1
                    LIMIT 1
                )
            )
        """
    else:
        entry = "NULLIF(m.source_message_id, '')"
    return conn.execute(
        f"""
        SELECT m.id, m.subject, m.migration_status, m.proposed_folder_id,
               {entry} AS entry_id,
               COALESCE(
                    (SELECT full_path FROM folders WHERE id = m.proposed_folder_id),
                    (
                        SELECT f.full_path FROM classifications c
                        JOIN folders f ON f.id = {class_folder}
                        WHERE c.message_id = m.id
                        ORDER BY c.id DESC LIMIT 1
                    )
               ) AS folder_path
        FROM messages m
        WHERE m.migration_status NOT IN ('migrated', 'skipped')
          AND (
                m.migration_status IN ('classified', 'approved', 'queued', 'failed')
                OR EXISTS (SELECT 1 FROM classifications c WHERE c.message_id = m.id)
          )
        """
    ).fetchall()


def migration_status(db: Database, config: dict[str, Any]) -> dict[str, Any]:
    with db.connect() as conn:
        counts = {
            row["migration_status"]: int(row["c"])
            for row in conn.execute(
                "SELECT migration_status, COUNT(*) AS c FROM messages GROUP BY migration_status"
            )
        }
        ready = missing_entry = missing_folder = 0
        for row in _migrate_candidates(conn):
            if not row["folder_path"]:
                missing_folder += 1
            elif not row["entry_id"]:
                missing_entry += 1
            else:
                ready += 1
        latest = conn.execute(
            """
            SELECT id, batch_code, name, status, total_messages, succeeded_messages, failed_messages
            FROM migration_batches ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
    mode = (config.get("mode") or {}).get("operating_mode", "live")
    return {
        "operating_mode": mode,
        "live": mode != "demo",
        "counts": counts,
        "ready": ready,
        "missing_entry_id": missing_entry,
        "missing_folder": missing_folder,
        "latest_batch": dict(latest) if latest else None,
        "source_store": config.get("outlook_source_store") or "",
        "dest_store": config.get("outlook_shared_store") or "",
    }


def build_batch(db: Database, source_store: str, dest_store: str) -> dict[str, Any]:
    source_store = source_store.strip()
    dest_store = dest_store.strip() or source_store
    if not source_store:
        return {"ok": False, "error": "Select the source mailbox in Settings first."}
    now = utc_now()
    with db.connect() as conn:
        ready = []
        skipped = {"missing_folder": 0, "missing_entry_id": 0}
        for row in _migrate_candidates(conn):
            if not row["folder_path"]:
                skipped["missing_folder"] += 1
            elif not row["entry_id"]:
                skipped["missing_entry_id"] += 1
            else:
                ready.append(row)
        if not ready:
            return {
                "ok": False,
                "error": (
                    "No classified message can be filed yet. "
                    f"Missing a folder: {skipped['missing_folder']}. "
                    f"Missing an Outlook EntryID: {skipped['missing_entry_id']}."
                ),
                "skipped": skipped,
            }
        source_id = _migrate_mailbox(conn, "source", source_store)
        dest_id = _migrate_mailbox(conn, "destination", dest_store)
        code = "LIVE-" + now.replace("-", "").replace(":", "")
        cur = conn.execute(
            """
            INSERT INTO migration_batches (
                batch_code, name, source_mailbox_id, destination_mailbox_id, is_dry_run, status,
                total_messages, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 1, 'draft', ?, ?, ?)
            """,
            (code, f"File into {dest_store}", source_id, dest_id, len(ready), now, now),
        )
        batch_id = int(cur.lastrowid)
        for row in ready:
            conn.execute(
                """
                INSERT INTO migration_operations (
                    batch_id, message_id, source_message_id, destination_folder_id,
                    operation_status, metadata_notes
                ) VALUES (?, ?, ?, ?, 'pending', ?)
                """,
                (batch_id, row["id"], row["entry_id"], row["proposed_folder_id"], row["folder_path"]),
            )
            conn.execute(
                "UPDATE messages SET migration_status = 'queued', updated_at = ? WHERE id = ?",
                (now, row["id"]),
            )
    return {"ok": True, "batch_id": batch_id, "batch_code": code, "queued": len(ready), "skipped": skipped}


def dry_run(db: Database, batch_id: int) -> dict[str, Any]:
    with db.connect() as conn:
        batch = conn.execute("SELECT * FROM migration_batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            return {"ok": False, "error": "Batch not found."}
        rows = conn.execute(
            """
            SELECT o.id, o.message_id, o.metadata_notes AS folder_path, o.operation_status, m.subject
            FROM migration_operations o
            JOIN messages m ON m.id = o.message_id
            WHERE o.batch_id = ?
            ORDER BY o.id LIMIT 40
            """,
            (batch_id,),
        ).fetchall()
        conn.execute(
            "UPDATE migration_batches SET is_dry_run = 1, status = 'approved', updated_at = ? WHERE id = ?",
            (utc_now(), batch_id),
        )
    return {
        "ok": True,
        "batch_id": batch_id,
        "status": "dry_run",
        "preview": [dict(row) for row in rows],
        "note": "Nothing was moved. Run the batch to file these messages.",
    }


def run_batch(db: Database, batch_id: int, source_store: str, dest_store: str) -> dict[str, Any]:
    source_store = source_store.strip()
    dest_store = dest_store.strip() or source_store
    if not source_store:
        return {"ok": False, "error": "Select the source mailbox in Settings first."}
    try:
        from backend.outlook_client import file_messages
    except ImportError:
        return {"ok": False, "error": "Replace backend/outlook_client.py. This copy cannot file mail."}
    with db.connect() as conn:
        pending = conn.execute(
            """
            SELECT o.id, o.message_id, o.source_message_id, o.metadata_notes AS folder_path, m.subject
            FROM migration_operations o
            JOIN messages m ON m.id = o.message_id
            WHERE o.batch_id = ? AND o.operation_status IN ('pending', 'failed')
            ORDER BY o.id LIMIT ?
            """,
            (batch_id, _MIGRATE_LIMIT),
        ).fetchall()
    if not pending:
        return {"ok": True, "batch_id": batch_id, "moved": 0, "failed": 0, "note": "No pending messages in this batch."}
    groups: dict[str, list[Any]] = {}
    for row in pending:
        groups.setdefault(row["folder_path"] or "", []).append(row)
    moved = 0
    failed = 0
    now = utc_now()
    errors: list[str] = []
    for folder_path, rows in groups.items():
        if not folder_path:
            failed += len(rows)
            errors.append("A queued message has no folder path.")
            continue
        result = file_messages(source_store, dest_store, folder_path, [row["source_message_id"] for row in rows])
        by_source = {str(item.get("source_entry_id") or ""): item for item in result.get("results") or []}
        with db.connect() as conn:
            if not result.get("ok"):
                err = str(result.get("error") or "Outlook move failed.")
                errors.append(err)
                for row in rows:
                    failed += 1
                    conn.execute(
                        """
                        UPDATE migration_operations
                        SET operation_status = 'failed', attempt_count = attempt_count + 1,
                            last_error = ?, executed_at = ?
                        WHERE id = ?
                        """,
                        (err, now, row["id"]),
                    )
                    conn.execute(
                        "UPDATE messages SET migration_status = 'failed', updated_at = ? WHERE id = ?",
                        (now, row["message_id"]),
                    )
                continue
            for row in rows:
                item = by_source.get(row["source_message_id"], {})
                if item.get("ok"):
                    moved += 1
                    conn.execute(
                        """
                        UPDATE migration_operations
                        SET operation_status = 'succeeded', destination_message_id = ?,
                            attempt_count = attempt_count + 1, last_error = NULL,
                            verification_status = 'pending', executed_at = ?
                        WHERE id = ?
                        """,
                        (item.get("destination_entry_id") or "", now, row["id"]),
                    )
                    conn.execute(
                        """
                        UPDATE messages
                        SET migration_status = 'migrated', destination_message_id = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (item.get("destination_entry_id") or "", now, row["message_id"]),
                    )
                else:
                    failed += 1
                    err = str(item.get("error") or result.get("error") or "Move failed.")
                    errors.append(err)
                    conn.execute(
                        """
                        UPDATE migration_operations
                        SET operation_status = 'failed', attempt_count = attempt_count + 1,
                            last_error = ?, executed_at = ?
                        WHERE id = ?
                        """,
                        (err, now, row["id"]),
                    )
                    conn.execute(
                        "UPDATE messages SET migration_status = 'failed', updated_at = ? WHERE id = ?",
                        (now, row["message_id"]),
                    )
    with db.connect() as conn:
        totals = conn.execute(
            """
            SELECT
                SUM(CASE WHEN operation_status = 'succeeded' THEN 1 ELSE 0 END) AS ok_n,
                SUM(CASE WHEN operation_status = 'failed' THEN 1 ELSE 0 END) AS bad_n,
                SUM(CASE WHEN operation_status IN ('pending', 'in_progress') THEN 1 ELSE 0 END) AS left_n
            FROM migration_operations WHERE batch_id = ?
            """,
            (batch_id,),
        ).fetchone()
        left_n = int(totals["left_n"] or 0)
        status = "completed" if left_n == 0 and int(totals["bad_n"] or 0) == 0 else (
            "completed_with_errors" if left_n == 0 else "running"
        )
        conn.execute(
            """
            UPDATE migration_batches
            SET is_dry_run = 0, status = ?, processed_messages = processed_messages + ?,
                succeeded_messages = ?, failed_messages = ?, started_at = COALESCE(started_at, ?),
                completed_at = CASE WHEN ? = 0 THEN ? ELSE NULL END, updated_at = ?
            WHERE id = ?
            """,
            (status, moved + failed, int(totals["ok_n"] or 0), int(totals["bad_n"] or 0), now, left_n, now, now, batch_id),
        )
    return {"ok": failed == 0, "batch_id": batch_id, "moved": moved, "failed": failed, "errors": errors[:5]}


def verify_batch(db: Database, batch_id: int, dest_store: str) -> dict[str, Any]:
    dest_store = dest_store.strip()
    if not dest_store:
        return {"ok": False, "error": "Choose the destination mailbox before verification."}
    try:
        from backend.outlook_client import verify_saved_items
    except ImportError:
        return {"ok": False, "error": "Replace backend/outlook_client.py. This copy cannot verify moved mail."}
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT o.id, o.destination_message_id, m.subject
            FROM migration_operations o
            JOIN messages m ON m.id = o.message_id
            WHERE o.batch_id = ? AND o.operation_status = 'succeeded'
              AND o.verification_status = 'pending'
              AND o.destination_message_id IS NOT NULL AND o.destination_message_id != ''
            ORDER BY o.id LIMIT 25
            """,
            (batch_id,),
        ).fetchall()
    if not rows:
        return {"ok": True, "batch_id": batch_id, "verified": 0, "mismatched": 0, "note": "Nothing is waiting to be verified."}
    checked = verify_saved_items(
        dest_store,
        [{"entry_id": row["destination_message_id"], "subject": row["subject"]} for row in rows],
    )
    if not checked.get("ok"):
        return checked
    by_id = {str(item.get("entry_id") or ""): item for item in checked.get("results") or []}
    verified = mismatched = 0
    now = utc_now()
    with db.connect() as conn:
        for row in rows:
            item = by_id.get(row["destination_message_id"], {})
            if item.get("ok") and item.get("subject_match"):
                verified += 1
                state, op, err = "passed", "verified", None
            else:
                mismatched += 1
                state = "mismatch" if item.get("ok") else "failed"
                op, err = "succeeded", str(item.get("error") or "Subject did not match.")
            conn.execute(
                """
                UPDATE migration_operations
                SET verification_status = ?, verified_at = ?, operation_status = ?, last_error = ?
                WHERE id = ?
                """,
                (state, now, op, err, row["id"]),
            )
    return {"ok": mismatched == 0, "batch_id": batch_id, "verified": verified, "mismatched": mismatched}


def export_manifest(db: Database, batch_id: int) -> dict[str, Any]:
    with db.connect() as conn:
        batch = conn.execute("SELECT * FROM migration_batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            return {"ok": False, "error": "Batch not found."}
        ops = conn.execute(
            """
            SELECT o.operation_status, o.verification_status, o.metadata_notes AS folder_path,
                   o.destination_message_id, o.last_error, m.subject, m.sender_address
            FROM migration_operations o
            JOIN messages m ON m.id = o.message_id
            WHERE o.batch_id = ? ORDER BY o.id
            """,
            (batch_id,),
        ).fetchall()
    payload = {"batch": {key: batch[key] for key in batch.keys()}, "operations": [dict(row) for row in ops]}
    export_dir = PROJECT_ROOT / "data" / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    path = export_dir / f"migration-batch-{batch_id}.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    with db.connect() as conn:
        conn.execute(
            "UPDATE migration_batches SET manifest_path = ?, updated_at = ? WHERE id = ?",
            (str(path), utc_now(), batch_id),
        )
    return {"ok": True, "filename": path.name, "payload": payload}



def _snippet(value: Any, limit: int = 400) -> str:
    text = " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())
    return text[:limit]


def _work_ai_query(conn: Any) -> list[Any]:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    folder_sql = "COALESCE(sf.full_path, '')"
    if "outlook_item_map" in tables:
        folder_sql = """
            COALESCE(
                NULLIF(sf.full_path, ''),
                (SELECT om.folder_path FROM outlook_item_map om
                 WHERE om.message_id = m.id AND IFNULL(om.folder_path, '') != ''
                 LIMIT 1),
                ''
            )
        """
    return conn.execute(
        f"""
        SELECT
            COALESCE(m.sender_name, '') AS sender,
            COALESCE(m.sender_address, '') AS sender_address,
            COALESCE(m.subject, '') AS subject,
            COALESCE(m.received_datetime, '') AS received,
            COALESCE(m.body_preview, '') AS body_preview,
            CASE WHEN COALESCE(m.has_attachments, 0) = 1 THEN 'yes' ELSE 'no' END AS has_attachment,
            COALESCE(m.attachment_count, 0) AS attachment_count,
            {folder_sql} AS folder_path
        FROM messages m
        LEFT JOIN folders sf ON sf.id = m.source_folder_id
        ORDER BY m.received_datetime DESC
        """
    ).fetchall()


def _subject_group(subject: str) -> str:
    text = " ".join(str(subject or "").split())
    while True:
        nxt = re.sub(r"^(re|fw|fwd|aw|wg)\s*:\s*", "", text, flags=re.I)
        if nxt == text:
            break
        text = nxt
    text = re.sub(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b", "", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "", text)
    text = " ".join(text.split()).strip(" -:")
    return text or "(no subject)"


def _work_ai_summary(rows: list[Any]) -> dict[str, Any]:
    folders: dict[str, int] = {}
    senders: dict[str, int] = {}
    subjects: dict[str, int] = {}
    domains: dict[str, int] = {}
    months: dict[str, int] = {}
    attachments = 0
    earliest = ""
    latest = ""
    for row in rows:
        folder = row["folder_path"] or "(no folder)"
        folders[folder] = folders.get(folder, 0) + 1
        name = str(row["sender"] or "").strip()
        address = str(row["sender_address"] or "").strip()
        if address.lower() == "unknown":
            address = ""
        who = f"{name} <{address}>" if name and address else (address or name or "(unknown sender)")
        senders[who] = senders.get(who, 0) + 1
        subjects[_subject_group(str(row["subject"] or ""))] = subjects.get(_subject_group(str(row["subject"] or "")), 0) + 1
        domain = address.split("@", 1)[1].lower() if "@" in address else "(none)"
        domains[domain] = domains.get(domain, 0) + 1
        received = str(row["received"] or "")
        if len(received) >= 7:
            month = received[:7]
            months[month] = months.get(month, 0) + 1
        if received and (not earliest or received < earliest):
            earliest = received
        if received and received > latest:
            latest = received
        if row["has_attachment"] == "yes":
            attachments += 1

    def top(counts: dict[str, int], key: str, limit: int = 100) -> list[dict[str, Any]]:
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
        return [{key: name, "count": count} for name, count in ranked]

    return {
        "message_count": len(rows),
        "with_attachment": attachments,
        "without_attachment": len(rows) - attachments,
        "earliest": earliest,
        "latest": latest,
        "by_sender": top(senders, "sender"),
        "by_subject": top(subjects, "subject"),
        "by_folder": top(folders, "folder"),
        "by_sender_domain": top(domains, "domain"),
        "by_month": [{"month": name, "count": count} for name, count in sorted(months.items())],
    }


def build_work_ai_export(db: Database) -> tuple[str, dict[str, Any]]:
    with db.connect() as conn:
        rows = _work_ai_query(conn)
    summary = _work_ai_summary(rows)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "sender", "sender_address", "subject", "received", "body_preview",
        "has_attachment", "attachment_count", "folder_path",
    ])
    for row in rows:
        writer.writerow([
            row["sender"],
            row["sender_address"],
            row["subject"],
            row["received"],
            _snippet(row["body_preview"]),
            row["has_attachment"],
            row["attachment_count"],
            row["folder_path"],
        ])
    export_dir = PROJECT_ROOT / "data" / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "work-ai.csv").write_text(buffer.getvalue(), encoding="utf-8-sig")
    (export_dir / "work-ai-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return buffer.getvalue(), summary


_WORK_AI_HEADER = [
    "sender", "sender_address", "subject", "received", "body_preview",
    "has_attachment", "attachment_count", "folder_path",
]


def _work_ai_csv(rows: list[Any]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_WORK_AI_HEADER)
    for row in rows:
        writer.writerow([
            row["sender"],
            row["sender_address"],
            row["subject"],
            row["received"],
            "" if str(row["body_preview"] or "").strip() == "[Live Outlook COM Metadata]" else _snippet(row["body_preview"], 200),
            row["has_attachment"],
            row["attachment_count"],
            row["folder_path"],
        ])
    return buffer.getvalue()


def build_work_ai_parts(db: Database, rows_per_file: int = 1000) -> dict[str, Any]:
    """Write the mail table as separate CSVs. Default 1,000 rows, capped at 15,000."""
    per_file = min(15000, max(100, int(rows_per_file or 1000)))
    with db.connect() as conn:
        rows = _work_ai_query(conn)
    summary = _work_ai_summary(rows)
    part_count = max(1, (len(rows) + per_file - 1) // per_file) if rows else 0
    export_dir = PROJECT_ROOT / "data" / "exports" / "work-ai-parts"
    export_dir.mkdir(parents=True, exist_ok=True)
    for old in export_dir.glob("work-ai-part-*.csv"):
        old.unlink()
    summary_text = json.dumps(summary, indent=2)
    (export_dir / "work-ai-summary.json").write_text(summary_text, encoding="utf-8")
    parts: list[dict[str, Any]] = []
    for index in range(part_count):
        start = index * per_file
        chunk = rows[start:start + per_file]
        name = f"work-ai-part-{index + 1:02d}.csv"
        (export_dir / name).write_text(_work_ai_csv(chunk), encoding="utf-8-sig")
        parts.append({
            "file": name,
            "href": f"/api/v1/export/work-ai-parts/{name}",
            "from_row": start + 1,
            "to_row": start + len(chunk),
            "rows": len(chunk),
        })
    manifest = {
        "message_count": len(rows),
        "rows_per_file": per_file,
        "part_count": part_count,
        "folder": str(export_dir),
        "summary_href": "/api/v1/export/work-ai-parts/work-ai-summary.json",
        "parts": parts,
    }
    (export_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


class MailOpsHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], config: dict[str, Any], db: Database, logger: Any):
        self.config = config
        self.db = db
        self.logger = logger
        super().__init__(server_address, MailOpsRequestHandler)


class MailOpsRequestHandler(BaseHTTPRequestHandler):
    server: MailOpsHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        self.server.logger.info("%s - %s", self.address_string(), format % args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"ok": False, "error": {"code": code, "message": message}})

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw.strip() else {}

    def _serve_file(self, file_path: Path) -> None:
        resolved = file_path.resolve()
        if PROJECT_ROOT not in resolved.parents and resolved != PROJECT_ROOT:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "Access denied.")
            return
        if not resolved.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        content_type, _ = mimetypes.guess_type(str(resolved))
        data = resolved.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        _ols_res = _outlook_scanner.handle_api_get(self.path)
        if _ols_res is not None:
            _body = json.dumps(_ols_res[1]).encode('utf-8')
            self.send_response(_ols_res[0])
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
            return
        _ol_res = _outlook_client.handle_api_get(self.path)
        if _ol_res is not None:
            _body = json.dumps(_ol_res[1]).encode('utf-8')
            self.send_response(_ol_res[0])
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
            return
        _ol_res = _outlook_connector.handle_api_get(self.path)
        if _ol_res is not None:
            _body = json.dumps(_ol_res[1]).encode('utf-8')
            self.send_response(_ol_res[0])
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
            return
        _p7_res = _graph_client.handle_api_get(self.path)
        if _p7_res is not None:
            _body = json.dumps(_p7_res[1]).encode('utf-8')
            self.send_response(_p7_res[0])
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
            return
        parsed = urlparse(self.path)
        path = parsed.path
        query_params = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}

        if path.startswith("/api/v1/"):
            self._handle_api_get(path, query_params)
            return
        if path in ("/", "/index.html"):
            self._serve_file(PROJECT_ROOT / "index.html")
            return
        if any(path.startswith(prefix) for prefix in ALLOWED_STATIC_PREFIXES):
            self._serve_file(PROJECT_ROOT / path.lstrip("/"))
            return
        self.send_error(HTTPStatus.NOT_FOUND, "Resource not found")

    def _dispatch_plugin_post(self, clean_path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        if clean_path.startswith("/api/v1/outlook/scanner/"):
            res = _outlook_scanner.handle_api_post(self.path, payload)
            if res is not None:
                return res
        if clean_path.startswith("/api/v1/outlook/"):
            res = _outlook_client.handle_api_post(self.path, payload)
            if res is not None:
                return res
            res = _outlook_connector.handle_api_post(self.path, payload)
            if res is not None:
                return res
        if clean_path in (
            "/api/v1/settings",
            "/api/v1/graph/device-code",
            "/api/v1/graph/poll",
            "/api/v1/graph/sign-out",
            "/api/v1/graph/test",
            "/api/v1/backups",
        ):
            res = _graph_client.handle_api_post(self.path, payload)
            if res is not None:
                return res
        return None

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        clean_path = parsed.path.rstrip("/")
        if not parsed.path.startswith("/api/v1/"):
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Unknown endpoint.")
            return
        try:
            payload = self._read_json_body()
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_PAYLOAD", str(exc))
            return
        plugin_res = self._dispatch_plugin_post(clean_path, payload)
        if plugin_res is not None:
            self._send_json(plugin_res[0], plugin_res[1])
            return
        self._handle_api_post(parsed.path, payload)

    def _handle_api_get(self, path: str, query_params: dict[str, str]) -> None:
        try:
            if path == "/api/v1/export/work-ai-parts":
                raw_rows = query_params.get("rows", "1000")
                try:
                    per_file = int(raw_rows)
                except ValueError:
                    per_file = 1000
                manifest = build_work_ai_parts(self.server.db, per_file)
                self._send_json(HTTPStatus.OK, {"ok": True, "data": manifest})
                return
            if path.startswith("/api/v1/export/work-ai-parts/"):
                name = path.rsplit("/", 1)[-1]
                allowed = name in {"manifest.json", "work-ai-summary.json"} or (
                    name.startswith("work-ai-part-") and name.endswith(".csv") and name[13:-4].isdigit()
                )
                part_path = PROJECT_ROOT / "data" / "exports" / "work-ai-parts" / name
                if not allowed or not part_path.is_file():
                    self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "That part is not written yet. Chop the table first.")
                    return
                body = part_path.read_bytes()
                content_type = "application/json; charset=utf-8" if name.endswith(".json") else "text/csv; charset=utf-8"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path in ("/api/v1/export/work-ai.csv", "/api/v1/export/work-ai-summary.json"):
                csv_text, summary = build_work_ai_export(self.server.db)
                if path.endswith(".json"):
                    body = json.dumps(summary, indent=2).encode("utf-8")
                    filename = "work-ai-summary.json"
                    content_type = "application/json; charset=utf-8"
                else:
                    body = csv_text.encode("utf-8-sig")
                    filename = "work-ai.csv"
                    content_type = "text/csv; charset=utf-8"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/v1/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "data": {
                            "status": "healthy",
                            "app_name": self.server.config.get("app_name", "MailOps"),
                            "version": "0.6.0",
                            "python_version": sys.version.split()[0],
                            "operating_mode": self.server.config["mode"]["operating_mode"],
                            "read_only_enforced": self.server.config["mode"]["read_only_enforced"],
                        },
                    },
                )
                return
            if path == "/api/v1/status":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.db.get_system_status()})
                return
            if path == "/api/v1/dashboard":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_dashboard_metrics(self.server.db)})
                return
            if path == "/api/v1/messages/filters":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_explorer_filter_options(self.server.db)})
                return
            if path == "/api/v1/messages":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": query_messages(self.server.db, query_params)})
                return
            if path.startswith("/api/v1/messages/"):
                raw_id = path.removeprefix("/api/v1/messages/").strip("/")
                if raw_id.isdigit():
                    detail = get_message_detail(self.server.db, int(raw_id))
                    if detail is None:
                        self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Message not found.")
                        return
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": detail})
                    return
            if path == "/api/v1/folders":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_folder_architect_state(self.server.db)})
                return
            if path == "/api/v1/folders/export":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": export_folder_structure(self.server.db, self.server.config)},
                )
                return
            if path.startswith("/api/v1/folders/") and path.endswith("/messages"):
                parts = path.strip("/").split("/")
                if len(parts) == 5 and parts[3].isdigit():
                    items = get_folder_messages_preview(self.server.db, int(parts[3]))
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": {"items": items}})
                    return
            if path == "/api/v1/classification/summary":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_classification_summary(self.server.db)})
                return
            if path == "/api/v1/classification/queue":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": query_classification_queue(self.server.db, query_params)},
                )
                return
            if path == "/api/v1/classification/rules":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": {"items": list_rules(self.server.db)}})
                return
            if path == "/api/v1/ai/status":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": get_handoff_status(self.server.db, self.server.config)},
                )
                return
            if path == "/api/v1/migration/status":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": migration_status(self.server.db, self.server.config)},
                )
                return
            if path == "/api/v1/migration/manifest":
                batch_id = int(query_params.get("batch_id") or 0)
                self._send_json(HTTPStatus.OK, {"ok": True, "data": export_manifest(self.server.db, batch_id)})
                return
            if path == "/api/v1/settings":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.config})
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Endpoint not implemented: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_QUERY", str(exc))
        except Exception as exc:
            self.server.logger.exception("API GET error on %s", path)
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "SERVER_ERROR", str(exc))

    def _handle_api_post(self, path: str, payload: dict[str, Any] | None = None) -> None:
        try:
            if payload is None:
                payload = self._read_json_body()
            if path == "/api/v1/messages/bulk-status":
                result = bulk_update_message_status(
                    self.server.db,
                    payload.get("message_ids", []),
                    str(payload.get("status", "")).strip(),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": result})
                return
            if path == "/api/v1/folders":
                parent_raw = payload.get("parent_folder_id")
                parent_id = int(parent_raw) if parent_raw not in (None, "") else None
                result = create_proposed_folder(
                    self.server.db, str(payload.get("display_name", "")), parent_id
                )
                self._send_json(HTTPStatus.CREATED, {"ok": True, "data": result})
                return
            if path == "/api/v1/folders/approve-all":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": approve_all_proposed_folders(self.server.db)})
                return
            if path.startswith("/api/v1/folders/"):
                parts = path.strip("/").split("/")
                if len(parts) == 5 and parts[3].isdigit():
                    fid = int(parts[3])
                    action = parts[4]
                    if action == "rename":
                        res = rename_proposed_folder(self.server.db, fid, str(payload.get("display_name", "")))
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "move":
                        p_raw = payload.get("parent_folder_id")
                        new_pid = int(p_raw) if p_raw not in (None, "") else None
                        res = move_proposed_folder(self.server.db, fid, new_pid)
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "delete":
                        res = delete_proposed_folder(self.server.db, fid)
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "classifications":
                        res = assign_classifications_to_folder(
                            self.server.db,
                            fid,
                            list(payload.get("categories", [])),
                            bool(payload.get("apply_to_messages", True)),
                        )
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "approve":
                        res = set_folder_approval(self.server.db, fid, bool(payload.get("is_approved", True)))
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
            if path == "/api/v1/classification/analyze":
                res = run_classification_analysis(
                    self.server.db,
                    scope=str(payload.get("scope", "unclassified")),
                    allow_body=bool(payload.get("allow_body", False)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/classification/rules":
                res = create_rule(self.server.db, payload)
                self._send_json(HTTPStatus.CREATED, {"ok": True, "data": res})
                return
            if path.startswith("/api/v1/classification/rules/"):
                parts = path.strip("/").split("/")
                if len(parts) == 6 and parts[4].isdigit():
                    rid = int(parts[4])
                    action = parts[5]
                    if action == "toggle":
                        res = toggle_rule(self.server.db, rid, bool(payload.get("is_enabled", True)))
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "delete":
                        res = delete_rule(self.server.db, rid)
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
            if path.startswith("/api/v1/classification/messages/") and path.endswith("/override"):
                parts = path.strip("/").split("/")
                if len(parts) == 6 and parts[4].isdigit():
                    mid = int(parts[4])
                    pf_raw = payload.get("proposed_folder_id")
                    pf_id = int(pf_raw) if pf_raw not in (None, "") else None
                    res = override_message_classification(
                        self.server.db,
                        mid,
                        str(payload.get("category", "")),
                        pf_id,
                        str(payload.get("rationale", "")),
                        bool(payload.get("approve_for_migration", False)),
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                    return
            if path == "/api/v1/classification/bulk-approve":
                res = bulk_approve_classifications(
                    self.server.db,
                    list(payload.get("message_ids", [])),
                    bool(payload.get("also_approve_for_migration", False)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/ai/export":
                res = export_ai_package(
                    self.server.db,
                    self.server.config,
                    scope=str(payload.get("scope", "unclassified")),
                    limit=int(payload.get("limit", 250)),
                    redact_addresses=bool(payload.get("redact_addresses", True)),
                    include_body_preview=bool(payload.get("include_body_preview", False)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/ai/import/validate":
                res = validate_ai_import(
                    self.server.db,
                    payload.get("import_data"),
                    protect_approved=bool(payload.get("protect_approved", True)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/ai/import/commit":
                res = commit_ai_import(
                    self.server.db,
                    payload.get("import_data"),
                    protect_approved=bool(payload.get("protect_approved", True)),
                    source_filename=str(payload.get("source_filename", "pasted.json")),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/ai/demo-sample":
                if self.server.config["mode"]["operating_mode"] != "demo":
                    self._send_error_json(HTTPStatus.CONFLICT, "NOT_IN_DEMO_MODE", "Demo sample disabled.")
                    return
                res = generate_demo_ai_sample(self.server.db, limit=int(payload.get("limit", 15)))
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/demo/seed":
                if self.server.config["mode"]["operating_mode"] != "demo":
                    self._send_error_json(HTTPStatus.CONFLICT, "NOT_IN_DEMO_MODE", "Demo seeding disabled.")
                    return
                count = max(50, min(int(payload.get("message_count", 500)), 50_000))
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.db.seed_demo_dataset(count)})
                return
            if path == "/api/v1/demo/reset":
                if self.server.config["mode"]["operating_mode"] != "demo":
                    self._send_error_json(HTTPStatus.CONFLICT, "NOT_IN_DEMO_MODE", "Demo reset disabled.")
                    return
                self.server.db.reset_demo_data()
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.db.get_system_status()})
                return
            if path == "/api/v1/migration/batch":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": build_batch(
                    self.server.db,
                    str(payload.get("source_store") or ""),
                    str(payload.get("dest_store") or ""),
                )})
                return
            if path == "/api/v1/migration/dry-run":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": dry_run(
                    self.server.db, int(payload.get("batch_id") or 0)
                )})
                return
            if path == "/api/v1/migration/run":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": run_batch(
                    self.server.db,
                    int(payload.get("batch_id") or 0),
                    str(payload.get("source_store") or ""),
                    str(payload.get("dest_store") or ""),
                )})
                return
            if path == "/api/v1/migration/verify":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": verify_batch(
                    self.server.db,
                    int(payload.get("batch_id") or 0),
                    str(payload.get("dest_store") or payload.get("source_store") or ""),
                )})
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Endpoint not implemented: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_PAYLOAD", str(exc))
        except Exception as exc:
            self.server.logger.exception("API POST error on %s", path)
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "SERVER_ERROR", str(exc))


def _leave_demo_mode(config: dict[str, Any]) -> dict[str, Any]:
    """Demo was the old default. Outlook filing runs live, and this rewrites the local config."""
    mode = config.setdefault("mode", {})
    mode["operating_mode"] = "live"
    mode["read_only_enforced"] = False
    config["demo_mode"] = False
    path = PROJECT_ROOT / "data" / "config.json"
    raw: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except Exception:
            raw = {}
    raw_mode = raw.get("mode") if isinstance(raw.get("mode"), dict) else {}
    raw_mode["operating_mode"] = "live"
    raw_mode["read_only_enforced"] = False
    raw["mode"] = raw_mode
    raw["demo_mode"] = False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    flag = PROJECT_ROOT / "data" / ".live_mode"
    if not flag.exists():
        flag.write_text("live_mode_enabled=1\n", encoding="utf-8")
    return config


def run_server() -> None:
    config = _leave_demo_mode(load_config())
    logger = configure_logging(config)
    db = Database(resolve_project_path(config["database"]["path"]))
    db.initialize()

    host = config["server"]["host"]
    port = int(config["server"]["port"])
    httpd = MailOpsHTTPServer((host, port), config=config, db=db, logger=logger)
    logger.info("MailOps server running at http://%s:%d (mode=%s)", host, port, config["mode"]["operating_mode"])
    print(f"\n  MailOps is running at: http://{host}:{port}\n  Press Ctrl+C to stop.\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down MailOps server.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    run_server()
