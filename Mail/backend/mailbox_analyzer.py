"""
MailOps Mailbox Analyzer & Query Service (Phase 3).
Provides:
- Live SQLite-backed Dashboard metrics, charts, and inventory progress.
- Server-side paginated, filtered, and sorted Email Explorer queries (50,000+ ready).
- Safe SQLite FTS5 keyword search with syntax sanitization.
- Full message detail retrieval including recipients, attachments, and thread siblings.
- Safe, audited bulk status tagging (non-destructive; never deletes or migrates).
"""

from __future__ import annotations

import re
from typing import Any

from backend.database import Database, utc_now

ALLOWED_SORT_COLUMNS: dict[str, str] = {
    "received_datetime": "m.received_datetime",
    "subject": "m.subject COLLATE NOCASE",
    "sender_address": "m.sender_address COLLATE NOCASE",
    "source_folder": "sf.display_name COLLATE NOCASE",
    "classification": "COALESCE(c.category, '') COLLATE NOCASE",
    "migration_status": "m.migration_status",
    "attachment_count": "m.attachment_count",
}

ALLOWED_BULK_STATUSES = {"unreviewed", "awaiting_review", "skipped"}


def _sanitize_fts_query(raw_keyword: str) -> str:
    """Convert arbitrary user text into a safe SQLite FTS5 prefix query."""
    tokens = re.findall(r"[A-Za-z0-9_.\-@]+", raw_keyword.strip())
    if not tokens:
        return ""
    safe_terms = [f'"{tok.replace(chr(34), chr(34) * 2)}"*' for tok in tokens[:10]]
    return " ".join(safe_terms)


def get_dashboard_metrics(db: Database) -> dict[str, Any]:
    """Compile all Dashboard KPIs, progress indicators, and chart series from SQLite."""
    with db.connect() as conn:
        mailboxes = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, role, display_name, email_address, tenant_id,
                       connection_status, is_read_only, last_synced_at
                FROM mailboxes
                ORDER BY CASE role WHEN 'source' THEN 0 ELSE 1 END
                """
            ).fetchall()
        ]

        totals_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_messages,
                COUNT(DISTINCT sender_address) AS total_senders,
                COUNT(DISTINCT conversation_id) AS total_conversations,
                SUM(CASE WHEN has_attachments = 1 THEN 1 ELSE 0 END) AS messages_with_attachments,
                MIN(received_datetime) AS earliest_date,
                MAX(received_datetime) AS latest_date
            FROM messages
            """
        ).fetchone()

        total_folders = int(conn.execute("SELECT COUNT(*) AS c FROM folders").fetchone()["c"])
        source_folders_count = int(
            conn.execute("SELECT COUNT(*) AS c FROM folders WHERE folder_type = 'source'").fetchone()["c"]
        )
        proposed_folders_count = int(
            conn.execute("SELECT COUNT(*) AS c FROM folders WHERE folder_type = 'proposed'").fetchone()["c"]
        )
        classified_count = int(
            conn.execute("SELECT COUNT(*) AS c FROM classifications").fetchone()["c"]
        )

        status_rows = conn.execute(
            "SELECT migration_status, COUNT(*) AS count FROM messages GROUP BY migration_status"
        ).fetchall()
        status_counts = {r["migration_status"]: int(r["count"]) for r in status_rows}

        category_breakdown = [
            {"category": r["category"], "count": int(r["count"])}
            for r in conn.execute(
                """
                SELECT COALESCE(c.category, 'Unclassified') AS category, COUNT(*) AS count
                FROM messages m
                LEFT JOIN classifications c ON c.message_id = m.id
                GROUP BY COALESCE(c.category, 'Unclassified')
                ORDER BY count DESC
                """
            ).fetchall()
        ]

        folder_breakdown = [
            {
                "id": int(r["id"]),
                "name": r["display_name"],
                "full_path": r["full_path"],
                "count": int(r["count"]),
            }
            for r in conn.execute(
                """
                SELECT f.id, f.display_name, f.full_path, COUNT(m.id) AS count
                FROM folders f
                LEFT JOIN messages m ON m.source_folder_id = f.id
                WHERE f.folder_type = 'source'
                GROUP BY f.id
                ORDER BY count DESC
                LIMIT 8
                """
            ).fetchall()
        ]

        monthly_volume = [
            {"month": r["month"], "count": int(r["count"])}
            for r in conn.execute(
                """
                SELECT substr(received_datetime, 1, 7) AS month, COUNT(*) AS count
                FROM messages
                WHERE received_datetime IS NOT NULL
                GROUP BY substr(received_datetime, 1, 7)
                ORDER BY month DESC
                LIMIT 12
                """
            ).fetchall()
        ]
        monthly_volume.reverse()

        checkpoint_row = conn.execute(
            """
            SELECT sync_type, pages_processed, items_processed, status, last_error, updated_at
            FROM sync_checkpoints
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()

        recent_audit = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, event_time, actor, category, action, severity, entity_type, entity_id, details_json
                FROM audit_events
                ORDER BY id DESC
                LIMIT 12
                """
            ).fetchall()
        ]

        total_messages = int(totals_row["total_messages"] or 0)
        unclassified_count = max(0, total_messages - classified_count)

        inventory_progress = {
            "status": checkpoint_row["status"] if checkpoint_row else "idle",
            "sync_type": checkpoint_row["sync_type"] if checkpoint_row else "full_scan",
            "pages_processed": int(checkpoint_row["pages_processed"]) if checkpoint_row else 0,
            "items_processed": int(checkpoint_row["items_processed"]) if checkpoint_row else total_messages,
            "percent_complete": 100 if (checkpoint_row and checkpoint_row["status"] == "completed") else (
                0 if total_messages == 0 else 100
            ),
            "updated_at": checkpoint_row["updated_at"] if checkpoint_row else None,
            "last_error": checkpoint_row["last_error"] if checkpoint_row else None,
        }

        return {
            "mailboxes": mailboxes,
            "kpis": {
                "total_messages": total_messages,
                "total_folders": total_folders,
                "source_folders": source_folders_count,
                "proposed_folders": proposed_folders_count,
                "total_senders": int(totals_row["total_senders"] or 0),
                "total_conversations": int(totals_row["total_conversations"] or 0),
                "messages_with_attachments": int(totals_row["messages_with_attachments"] or 0),
                "date_range": {
                    "earliest": totals_row["earliest_date"],
                    "latest": totals_row["latest_date"],
                },
                "classified": classified_count,
                "unclassified": unclassified_count,
                "awaiting_review": status_counts.get("awaiting_review", 0),
                "approved": status_counts.get("approved", 0),
                "migrated": status_counts.get("migrated", 0),
                "failed": status_counts.get("failed", 0),
                "unreviewed": status_counts.get("unreviewed", 0),
                "skipped": status_counts.get("skipped", 0),
            },
            "status_breakdown": status_counts,
            "category_breakdown": category_breakdown,
            "folder_breakdown": folder_breakdown,
            "monthly_volume": monthly_volume,
            "inventory_progress": inventory_progress,
            "recent_audit": recent_audit,
        }


def get_explorer_filter_options(db: Database) -> dict[str, Any]:
    """Return distinct folders, classifications, and statuses for Email Explorer filter dropdowns."""
    with db.connect() as conn:
        folders = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, display_name, full_path, total_item_count
                FROM folders
                WHERE folder_type = 'source'
                ORDER BY full_path ASC
                """
            ).fetchall()
        ]
        classifications = [
            r["category"]
            for r in conn.execute(
                "SELECT DISTINCT category FROM classifications ORDER BY category ASC"
            ).fetchall()
        ]
        statuses = [
            "unreviewed",
            "classified",
            "awaiting_review",
            "approved",
            "queued",
            "migrated",
            "failed",
            "skipped",
        ]
        return {"folders": folders, "classifications": classifications, "statuses": statuses}


def query_messages(db: Database, params: dict[str, str]) -> dict[str, Any]:
    """Execute a paginated, multi-facet filtered and sorted query against messages."""
    page = max(1, int(params.get("page", "1") or "1"))
    page_size = max(10, min(200, int(params.get("page_size", "50") or "50")))
    sort_by = params.get("sort_by", "received_datetime")
    sort_col = ALLOWED_SORT_COLUMNS.get(sort_by, "m.received_datetime")
    sort_dir = "ASC" if params.get("sort_dir", "desc").lower() == "asc" else "DESC"

    where_clauses: list[str] = []
    bind_values: list[Any] = []
    joins = """
        FROM messages m
        LEFT JOIN folders sf ON sf.id = m.source_folder_id
        LEFT JOIN folders pf ON pf.id = m.proposed_folder_id
        LEFT JOIN conversations conv ON conv.id = m.conversation_id
        LEFT JOIN classifications c ON c.message_id = m.id
    """

    keyword = (params.get("keyword") or "").strip()
    if keyword:
        fts_query = _sanitize_fts_query(keyword)
        if fts_query:
            where_clauses.append("m.id IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?)")
            bind_values.append(fts_query)

    subject = (params.get("subject") or "").strip()
    if subject:
        where_clauses.append("m.subject LIKE ?")
        bind_values.append(f"%{subject}%")

    sender = (params.get("sender") or "").strip()
    if sender:
        where_clauses.append("(m.sender_address LIKE ? OR COALESCE(m.sender_name, '') LIKE ?)")
        bind_values.extend([f"%{sender}%", f"%{sender}%"])

    recipient = (params.get("recipient") or "").strip()
    if recipient:
        where_clauses.append(
            """
            EXISTS (
                SELECT 1 FROM recipients r
                WHERE r.message_id = m.id
                  AND (r.email_address LIKE ? OR COALESCE(r.display_name, '') LIKE ?)
            )
            """
        )
        bind_values.extend([f"%{recipient}%", f"%{recipient}%"])

    folder_id = (params.get("folder_id") or "").strip()
    if folder_id.isdigit():
        where_clauses.append("m.source_folder_id = ?")
        bind_values.append(int(folder_id))

    date_from = (params.get("date_from") or "").strip()
    if date_from:
        where_clauses.append("m.received_datetime >= ?")
        bind_values.append(f"{date_from}T00:00:00Z")

    date_to = (params.get("date_to") or "").strip()
    if date_to:
        where_clauses.append("m.received_datetime <= ?")
        bind_values.append(f"{date_to}T23:59:59Z")

    has_attachments = (params.get("has_attachments") or "").strip().lower()
    if has_attachments in ("1", "true", "yes"):
        where_clauses.append("m.has_attachments = 1")
    elif has_attachments in ("0", "false", "no"):
        where_clauses.append("m.has_attachments = 0")

    classification = (params.get("classification") or "").strip()
    if classification == "__unclassified__":
        where_clauses.append("c.id IS NULL")
    elif classification:
        where_clauses.append("c.category = ?")
        bind_values.append(classification)

    migration_status = (params.get("migration_status") or "").strip()
    if migration_status:
        where_clauses.append("m.migration_status = ?")
        bind_values.append(migration_status)

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    with db.connect() as conn:
        total_items = int(
            conn.execute(f"SELECT COUNT(*) AS c {joins} {where_sql}", bind_values).fetchone()["c"]
        )
        total_pages = max(1, (total_items + page_size - 1) // page_size)
        if page > total_pages:
            page = total_pages
        offset = (page - 1) * page_size

        rows = conn.execute(
            f"""
            SELECT
                m.id, m.source_message_id, m.subject, m.sender_name, m.sender_address,
                m.received_datetime, m.has_attachments, m.attachment_count, m.is_read,
                m.importance, m.migration_status,
                sf.display_name AS source_folder_name,
                sf.full_path AS source_folder_path,
                pf.display_name AS proposed_folder_name,
                pf.full_path AS proposed_folder_path,
                conv.source_conversation_id AS conversation_key,
                COALESCE(conv.message_count, 1) AS conversation_count,
                c.category AS classification_category,
                c.confidence AS classification_confidence,
                c.review_status AS classification_review_status,
                (SELECT GROUP_CONCAT(r.email_address, ', ') FROM recipients r WHERE r.message_id = m.id) AS recipients_summary
            {joins}
            {where_sql}
            ORDER BY {sort_col} {sort_dir}, m.id DESC
            LIMIT ? OFFSET ?
            """,
            [*bind_values, page_size, offset],
        ).fetchall()

        items = [dict(r) for r in rows]

    return {
        "items": items,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total_items": total_items,
            "total_pages": total_pages,
        },
        "sort": {"sort_by": sort_by, "sort_dir": sort_dir.lower()},
    }


def get_message_detail(db: Database, message_id: int) -> dict[str, Any] | None:
    """Return full metadata, recipients, attachments, classification, and conversation thread."""
    with db.connect() as conn:
        row = conn.execute(
            """
            SELECT
                m.*,
                sf.display_name AS source_folder_name,
                sf.full_path AS source_folder_path,
                pf.display_name AS proposed_folder_name,
                pf.full_path AS proposed_folder_path,
                df.display_name AS destination_folder_name,
                df.full_path AS destination_folder_path,
                conv.source_conversation_id AS conversation_key,
                conv.topic_subject AS conversation_topic,
                COALESCE(conv.message_count, 1) AS conversation_count,
                c.category AS classification_category,
                c.confidence AS classification_confidence,
                c.source_type AS classification_source_type,
                c.rationale AS classification_rationale,
                c.review_status AS classification_review_status,
                c.reviewed_by AS classification_reviewed_by,
                c.reviewed_at AS classification_reviewed_at
            FROM messages m
            LEFT JOIN folders sf ON sf.id = m.source_folder_id
            LEFT JOIN folders pf ON pf.id = m.proposed_folder_id
            LEFT JOIN folders df ON df.id = m.destination_folder_id
            LEFT JOIN conversations conv ON conv.id = m.conversation_id
            LEFT JOIN classifications c ON c.message_id = m.id
            WHERE m.id = ?
            """,
            (message_id,),
        ).fetchone()

        if not row:
            return None

        detail = dict(row)
        detail["recipients"] = [
            dict(r)
            for r in conn.execute(
                """
                SELECT recipient_type, display_name, email_address
                FROM recipients
                WHERE message_id = ?
                ORDER BY CASE recipient_type WHEN 'to' THEN 0 WHEN 'cc' THEN 1 ELSE 2 END, id
                """,
                (message_id,),
            ).fetchall()
        ]
        detail["attachments"] = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, source_attachment_id, name, content_type, size_bytes, is_inline
                FROM attachments
                WHERE message_id = ?
                ORDER BY id
                """,
                (message_id,),
            ).fetchall()
        ]

        thread_messages: list[dict[str, Any]] = []
        if detail.get("conversation_id"):
            thread_messages = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, subject, sender_name, sender_address, received_datetime, migration_status
                    FROM messages
                    WHERE conversation_id = ?
                    ORDER BY received_datetime ASC
                    LIMIT 25
                    """,
                    (detail["conversation_id"],),
                ).fetchall()
            ]
        detail["thread_messages"] = thread_messages
        return detail


def bulk_update_message_status(db: Database, message_ids: list[int], new_status: str) -> dict[str, Any]:
    """Safely tag selected messages with a non-destructive review status."""
    if new_status not in ALLOWED_BULK_STATUSES:
        raise ValueError(
            f"Unsupported bulk status '{new_status}'. Allowed: {sorted(ALLOWED_BULK_STATUSES)}"
        )

    clean_ids = sorted({int(mid) for mid in message_ids if str(mid).isdigit()})
    if not clean_ids:
        raise ValueError("No valid message IDs supplied.")

    now = utc_now()
    placeholders = ",".join("?" for _ in clean_ids)
    with db.connect() as conn:
        cur = conn.execute(
            f"""
            UPDATE messages
            SET migration_status = ?, updated_at = ?
            WHERE id IN ({placeholders})
              AND migration_status != 'migrated'
            """,
            [new_status, now, *clean_ids],
        )
        updated_count = int(cur.rowcount)
        db.log_audit(
            conn,
            category="explorer",
            action="bulk_status_update",
            entity_type="messages",
            details={
                "requested_count": len(clean_ids),
                "updated_count": updated_count,
                "new_status": new_status,
            },
        )
    return {"updated_count": updated_count, "new_status": new_status}
