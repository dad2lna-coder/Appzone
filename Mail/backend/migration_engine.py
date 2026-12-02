"""Phase 10 and 12: live Outlook batches, dry-run, and filing into folders."""

from __future__ import annotations

import json
from typing import Any

from backend.database import utc_now
from backend.outlook_client import file_messages

RUN_LIMIT = 25


def _table_exists(conn: Any, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _ensure_mailbox(conn: Any, role: str, display_name: str) -> int:
    name = (display_name or role).strip() or role
    email = f"{role}.{name}".replace(" ", "")[:180] + "@outlook.local"
    row = conn.execute(
        "SELECT id FROM mailboxes WHERE email_address = ?",
        (email,),
    ).fetchone()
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


def _entry_sql(conn: Any) -> str:
    if not _table_exists(conn, "outlook_item_map"):
        return "NULLIF(m.source_message_id, '')"
    return """
        COALESCE(
            NULLIF(m.source_message_id, ''),
            (
                SELECT om.outlook_entry_id FROM outlook_item_map om
                WHERE om.message_id = m.id
                  AND om.internet_message_id != ''
                  AND om.internet_message_id = m.internet_message_id
                LIMIT 1
            )
        )
    """


def _candidate_rows(conn: Any) -> list[Any]:
    entry = _entry_sql(conn)
    return conn.execute(
        f"""
        SELECT
            m.id,
            m.subject,
            m.migration_status,
            m.proposed_folder_id,
            {entry} AS entry_id,
            COALESCE(
                (SELECT full_path FROM folders WHERE id = m.proposed_folder_id),
                (
                    SELECT f.full_path
                    FROM classifications c
                    JOIN folders f ON f.id = c.proposed_folder_id
                    WHERE c.message_id = m.id
                    ORDER BY c.id DESC
                    LIMIT 1
                )
            ) AS folder_path
        FROM messages m
        WHERE m.migration_status IN ('classified', 'approved', 'queued', 'failed')
        """
    ).fetchall()


def migration_status(db: Any, config: dict[str, Any]) -> dict[str, Any]:
    with db.connect() as conn:
        counts = {
            row["migration_status"]: int(row["c"])
            for row in conn.execute(
                "SELECT migration_status, COUNT(*) AS c FROM messages GROUP BY migration_status"
            )
        }
        ready = 0
        missing_entry = 0
        missing_folder = 0
        for row in _candidate_rows(conn):
            if not row["folder_path"]:
                missing_folder += 1
            elif not row["entry_id"]:
                missing_entry += 1
            else:
                ready += 1
        latest = conn.execute(
            "SELECT id, batch_code, name, status, total_messages, succeeded_messages, failed_messages FROM migration_batches ORDER BY id DESC LIMIT 1"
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


def build_batch(db: Any, source_store: str, dest_store: str) -> dict[str, Any]:
    source_store = source_store.strip()
    dest_store = dest_store.strip() or source_store
    if not source_store:
        return {"ok": False, "error": "Select the source mailbox in Settings first."}
    now = utc_now()
    with db.connect() as conn:
        ready = []
        skipped = {"missing_folder": 0, "missing_entry_id": 0}
        for row in _candidate_rows(conn):
            if not row["folder_path"]:
                skipped["missing_folder"] += 1
            elif not row["entry_id"]:
                skipped["missing_entry_id"] += 1
            else:
                ready.append(row)
        if not ready:
            return {
                "ok": False,
                "error": "Nothing is ready to file. Classify mail into a folder and scan Outlook so each message has an EntryID.",
                "skipped": skipped,
            }
        source_id = _ensure_mailbox(conn, "source", source_store)
        dest_id = _ensure_mailbox(conn, "destination", dest_store)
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


def dry_run(db: Any, batch_id: int) -> dict[str, Any]:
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
            ORDER BY o.id
            LIMIT 40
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


def run_batch(db: Any, batch_id: int, source_store: str, dest_store: str) -> dict[str, Any]:
    source_store = source_store.strip()
    dest_store = dest_store.strip() or source_store
    if not source_store:
        return {"ok": False, "error": "Select the source mailbox in Settings first."}
    with db.connect() as conn:
        pending = conn.execute(
            """
            SELECT o.id, o.message_id, o.source_message_id, o.metadata_notes AS folder_path, m.subject
            FROM migration_operations o
            JOIN messages m ON m.id = o.message_id
            WHERE o.batch_id = ? AND o.operation_status IN ('pending', 'failed')
            ORDER BY o.id
            LIMIT ?
            """,
            (batch_id, RUN_LIMIT),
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
        result = file_messages(
            source_store,
            dest_store,
            folder_path,
            [row["source_message_id"] for row in rows],
        )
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
    return {
        "ok": failed == 0,
        "batch_id": batch_id,
        "moved": moved,
        "failed": failed,
        "errors": errors[:5],
    }
