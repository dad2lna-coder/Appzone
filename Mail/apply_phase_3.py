"""
MailOps Phase 3 Updater Script — Dashboard & Email Explorer.
Updates only the modular files required for Phase 3 while preserving
all existing SQLite data, configuration, and visual assets.

Run from: C:\\Users\\James.R.Moore\\OneDrive - USTSA\\Desktop\\Dev\\Mail
"""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
FILES: dict[str, str] = {}

FILES["backend/mailbox_analyzer.py"] = r'''"""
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
'''

FILES["backend/main.py"] = r'''"""
MailOps Local HTTP Server & API Router (Phase 3).
Uses only Python's standard library so portable Python runs with zero external installs.
"""

from __future__ import annotations

import json
import mimetypes
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from backend.config import PROJECT_ROOT, configure_logging, load_config, resolve_project_path
from backend.database import Database
from backend.mailbox_analyzer import (
    bulk_update_message_status,
    get_dashboard_metrics,
    get_explorer_filter_options,
    get_message_detail,
    query_messages,
)

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/png", ".png")

ALLOWED_STATIC_PREFIXES = ("/css/", "/js/", "/assets/")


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
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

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

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/v1/"):
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Unknown endpoint.")
            return
        self._handle_api_post(parsed.path)

    def _handle_api_get(self, path: str, query_params: dict[str, str]) -> None:
        try:
            if path == "/api/v1/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "data": {
                            "status": "healthy",
                            "app_name": self.server.config.get("app_name", "MailOps"),
                            "version": "0.3.0",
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
            if path == "/api/v1/settings":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.config})
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Endpoint not implemented: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_QUERY", str(exc))
        except Exception as exc:
            self.server.logger.exception("API GET error on %s", path)
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "SERVER_ERROR", str(exc))

    def _handle_api_post(self, path: str) -> None:
        try:
            payload = self._read_json_body()
            if path == "/api/v1/messages/bulk-status":
                result = bulk_update_message_status(
                    self.server.db,
                    payload.get("message_ids", []),
                    str(payload.get("status", "")).strip(),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": result})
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
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Endpoint not implemented: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_PAYLOAD", str(exc))
        except Exception as exc:
            self.server.logger.exception("API POST error on %s", path)
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "SERVER_ERROR", str(exc))


def run_server() -> None:
    config = load_config()
    logger = configure_logging(config)
    db = Database(resolve_project_path(config["database"]["path"]))
    db.initialize()

    if config["mode"]["operating_mode"] == "demo" and db.get_system_status()["counts"]["messages"] == 0:
        logger.info("Empty database detected in demo mode. Seeding initial 500-message demo dataset...")
        db.seed_demo_dataset(message_count=500)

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
'''

FILES["js/api.js"] = r'''/**
 * MailOps Frontend API Client (Phase 3).
 */

const API_BASE = "/api/v1";

async function request(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });

  const payload = await response.json().catch(() => ({
    ok: false,
    error: { code: "INVALID_JSON", message: `HTTP ${response.status}` },
  }));

  if (!response.ok || !payload.ok) {
    throw new Error(payload?.error?.message || `Request failed (${response.status})`);
  }
  return payload.data;
}

function toQueryString(params = {}) {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && String(v).trim() !== "") {
      qs.set(k, String(v).trim());
    }
  });
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

export const api = {
  getHealth: () => request("/health"),
  getStatus: () => request("/status"),
  getDashboard: () => request("/dashboard"),
  getSettings: () => request("/settings"),
  getMessageFilters: () => request("/messages/filters"),
  getMessages: (params = {}) => request(`/messages${toQueryString(params)}`),
  getMessageDetail: (id) => request(`/messages/${encodeURIComponent(id)}`),
  bulkUpdateMessageStatus: (messageIds, status) =>
    request("/messages/bulk-status", {
      method: "POST",
      body: JSON.stringify({ message_ids: messageIds, status }),
    }),
  seedDemo: (messageCount = 500) =>
    request("/demo/seed", {
      method: "POST",
      body: JSON.stringify({ message_count: messageCount }),
    }),
  resetDemo: () => request("/demo/reset", { method: "POST", body: JSON.stringify({}) }),
};
'''

FILES["js/dashboard.js"] = r'''/**
 * MailOps Dashboard Module (Phase 3).
 * All metrics, progress bars, charts, and activity logs derive directly from SQLite.
 */

import { api } from "./api.js";

const CHART_PALETTE = ["#2563EB", "#16845B", "#38BDF8", "#D97706", "#6366F1", "#64748B", "#DC4444"];

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtDate(iso) {
  return iso ? iso.slice(0, 10) : "—";
}

function fmtDateTime(iso) {
  return iso ? iso.replace("T", " ").replace("Z", " UTC") : "—";
}

function buildDonutSvg(items, totalLabel, totalValue) {
  const total = items.reduce((acc, item) => acc + item.count, 0) || 1;
  const radius = 56;
  const circumference = 2 * Math.PI * radius;
  let offset = 0;

  const segments = items
    .map((item, idx) => {
      const dash = (item.count / total) * circumference;
      const color = CHART_PALETTE[idx % CHART_PALETTE.length];
      const seg = `<circle cx="75" cy="75" r="${radius}" fill="transparent"
        stroke="${color}" stroke-width="18"
        stroke-dasharray="${dash.toFixed(2)} ${(circumference - dash).toFixed(2)}"
        stroke-dashoffset="${(-offset).toFixed(2)}"
        transform="rotate(-90 75 75)" />`;
      offset += dash;
      return seg;
    })
    .join("");

  return `
    <svg class="donut-svg" viewBox="0 0 150 150" width="150" height="150" role="img" aria-label="${esc(totalLabel)}">
      <circle cx="75" cy="75" r="${radius}" fill="transparent" stroke="#E2E8F0" stroke-width="18" />
      ${segments}
      <text x="75" y="72" text-anchor="middle" class="donut-total">${esc(totalValue)}</text>
      <text x="75" y="89" text-anchor="middle" class="donut-sub">${esc(totalLabel)}</text>
    </svg>
  `;
}

function buildMonthlyBarChart(series) {
  if (!series || series.length === 0) {
    return `<div class="empty-state">No dated messages indexed yet.</div>`;
  }
  const maxCount = Math.max(...series.map((s) => s.count), 1);
  const bars = series
    .map((item) => {
      const pct = Math.max(4, Math.round((item.count / maxCount) * 100));
      return `
        <div class="bar-col" title="${esc(item.month)}: ${item.count.toLocaleString()} messages">
          <span class="bar-val">${item.count}</span>
          <div class="bar-track"><div class="bar-fill" style="height:${pct}%"></div></div>
          <span class="bar-label">${esc(item.month.slice(2))}</span>
        </div>
      `;
    })
    .join("");
  return `<div class="bar-chart">${bars}</div>`;
}

function mailboxBadgeClass(status) {
  if (status === "connected") return "badge--success";
  if (status === "demo") return "badge--warning";
  if (status === "error") return "badge--danger";
  return "badge--neutral";
}

export async function renderDashboard(container) {
  const data = await api.getDashboard();
  const k = data.kpis;
  const prog = data.inventory_progress;

  const sourceMb = data.mailboxes.find((m) => m.role === "source");
  const destMb = data.mailboxes.find((m) => m.role === "destination");

  const classifiedPct = k.total_messages ? Math.round((k.classified / k.total_messages) * 100) : 0;
  const approvedPct = k.total_messages ? Math.round((k.approved / k.total_messages) * 100) : 0;

  const categoryLegend = data.category_breakdown
    .map((item, idx) => {
      const pct = k.total_messages ? Math.round((item.count / k.total_messages) * 100) : 0;
      const color = CHART_PALETTE[idx % CHART_PALETTE.length];
      return `
        <li class="legend-item">
          <span class="legend-swatch" style="background:${color}"></span>
          <span class="legend-name">${esc(item.category)}</span>
          <span class="legend-val">${item.count.toLocaleString()} <small>(${pct}%)</small></span>
        </li>
      `;
    })
    .join("");

  const maxFolderCount = Math.max(...data.folder_breakdown.map((f) => f.count), 1);
  const folderBars = data.folder_breakdown
    .map((f) => {
      const pct = Math.round((f.count / maxFolderCount) * 100);
      return `
        <div class="hbar-row">
          <div class="hbar-meta">
            <span class="hbar-name" title="${esc(f.full_path)}">${esc(f.name)}</span>
            <span class="hbar-count">${f.count.toLocaleString()}</span>
          </div>
          <div class="progress-track progress-track--sm">
            <div class="progress-fill" style="width:${pct}%"></div>
          </div>
        </div>
      `;
    })
    .join("");

  const auditRows = data.recent_audit
    .map((ev) => {
      const sevCls =
        ev.severity === "error"
          ? "badge--danger"
          : ev.severity === "warning"
            ? "badge--warning"
            : "badge--success";
      return `
        <tr>
          <td class="mono">${esc(fmtDateTime(ev.event_time))}</td>
          <td>${esc(ev.actor)}</td>
          <td><span class="badge badge--neutral">${esc(ev.category)}</span></td>
          <td>${esc(ev.action)}</td>
          <td><span class="badge ${sevCls}">${esc(ev.severity)}</span></td>
        </tr>`;
    })
    .join("");

  const progBadgeCls =
    prog.status === "completed"
      ? "badge--success"
      : prog.status === "error"
        ? "badge--danger"
        : "badge--warning";

  container.innerHTML = `
    <div class="mailbox-strip">
      <div class="card mailbox-card">
        <div class="card-header" style="margin-bottom:8px;">
          <span class="kpi-label">Source Mailbox</span>
          <span class="badge ${mailboxBadgeClass(sourceMb?.connection_status)}">
            ${esc(sourceMb ? sourceMb.connection_status : "Not Configured")}
          </span>
        </div>
        <div class="mailbox-name">${esc(sourceMb?.display_name || "No source mailbox configured")}</div>
        <div class="mono kpi-meta">${esc(sourceMb?.email_address || "—")}</div>
        <div class="kpi-meta" style="margin-top:6px;">
          Access: <strong>${sourceMb?.is_read_only ? "Read-Only" : "Read/Write"}</strong>
          &bull; Last sync: ${esc(fmtDateTime(sourceMb?.last_synced_at))}
        </div>
      </div>

      <div class="card mailbox-card">
        <div class="card-header" style="margin-bottom:8px;">
          <span class="kpi-label">Destination Shared Mailbox</span>
          <span class="badge ${mailboxBadgeClass(destMb?.connection_status)}">
            ${esc(destMb ? destMb.connection_status : "Not Configured")}
          </span>
        </div>
        <div class="mailbox-name">${esc(destMb?.display_name || "No shared mailbox configured")}</div>
        <div class="mono kpi-meta">${esc(destMb?.email_address || "—")}</div>
        <div class="kpi-meta" style="margin-top:6px;">
          Access: <strong>${destMb?.is_read_only ? "Read-Only" : "Read/Write"}</strong>
          &bull; Target folders: ${k.proposed_folders} proposed
        </div>
      </div>
    </div>

    <div class="card inventory-card">
      <div class="card-header" style="margin-bottom:8px;">
        <div>
          <h2 class="card-title">Mailbox Inventory Progress</h2>
          <div class="kpi-meta">
            Sync type: <strong>${esc(prog.sync_type)}</strong> &bull;
            ${prog.items_processed.toLocaleString()} items indexed across ${prog.pages_processed.toLocaleString()} page(s)
            &bull; Updated ${esc(fmtDateTime(prog.updated_at))}
          </div>
        </div>
        <div class="toolbar-actions">
          <span class="badge ${progBadgeCls}">${esc(prog.status)} (${prog.percent_complete}%)</span>
          <button id="btn-seed-500" class="btn" type="button">Seed 500</button>
          <button id="btn-seed-5000" class="btn btn--primary" type="button">Load-Test 5,000</button>
        </div>
      </div>
      <div class="progress-track">
        <div class="progress-fill progress-fill--accent" style="width:${prog.percent_complete}%"></div>
      </div>
    </div>

    <div class="grid-4">
      <div class="card">
        <div class="kpi-label">Total Indexed Messages</div>
        <div class="kpi-value">${k.total_messages.toLocaleString()}</div>
        <div class="kpi-meta">${fmtDate(k.date_range.earliest)} &rarr; ${fmtDate(k.date_range.latest)}</div>
      </div>
      <div class="card">
        <div class="kpi-label">Folders &amp; Senders</div>
        <div class="kpi-value">${k.total_folders.toLocaleString()}</div>
        <div class="kpi-meta">${k.total_senders.toLocaleString()} senders &bull; ${k.total_conversations.toLocaleString()} threads</div>
      </div>
      <div class="card">
        <div class="kpi-label">Messages Classified</div>
        <div class="kpi-value">${k.classified.toLocaleString()}</div>
        <div class="kpi-meta">${classifiedPct}% of inventory &bull; ${k.unclassified.toLocaleString()} unclassified</div>
      </div>
      <div class="card">
        <div class="kpi-label">Awaiting Review</div>
        <div class="kpi-value kpi-value--warning">${k.awaiting_review.toLocaleString()}</div>
        <div class="kpi-meta">${k.unreviewed.toLocaleString()} unreviewed in queue</div>
      </div>
    </div>

    <div class="grid-4">
      <div class="card">
        <div class="kpi-label">Approved for Migration</div>
        <div class="kpi-value kpi-value--primary">${k.approved.toLocaleString()}</div>
        <div class="kpi-meta">${approvedPct}% of total inventory</div>
      </div>
      <div class="card">
        <div class="kpi-label">Successfully Migrated</div>
        <div class="kpi-value kpi-value--success">${k.migrated.toLocaleString()}</div>
        <div class="kpi-meta">Verified destination copies</div>
      </div>
      <div class="card">
        <div class="kpi-label">Failed Operations</div>
        <div class="kpi-value ${k.failed > 0 ? "kpi-value--danger" : ""}">${k.failed.toLocaleString()}</div>
        <div class="kpi-meta">Requires retry or inspection</div>
      </div>
      <div class="card">
        <div class="kpi-label">With Attachments</div>
        <div class="kpi-value">${k.messages_with_attachments.toLocaleString()}</div>
        <div class="kpi-meta">${k.skipped.toLocaleString()} marked skipped</div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Classification Distribution</h2>
          <a href="#explorer" class="text-link">Explore Inventory &rarr;</a>
        </div>
        <div class="donut-layout">
          ${buildDonutSvg(data.category_breakdown, "Messages", k.total_messages.toLocaleString())}
          <ul class="legend-list">${categoryLegend}</ul>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Indexed Volume by Month</h2>
          <span class="kpi-meta">Last 12 active months</span>
        </div>
        ${buildMonthlyBarChart(data.monthly_volume)}
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Top Source Folders</h2>
          <span class="kpi-meta">${k.source_folders} source folders</span>
        </div>
        <div class="hbar-list">
          ${folderBars || '<div class="empty-state">No source folders indexed.</div>'}
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Recent Application Activity</h2>
          <span class="kpi-meta">Latest audit events</span>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr><th>Timestamp</th><th>Actor</th><th>Category</th><th>Action</th><th>Severity</th></tr>
            </thead>
            <tbody>
              ${auditRows || '<tr><td colspan="5">No audit events recorded yet.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  `;

  container.querySelector("#btn-seed-500")?.addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    ev.target.textContent = "Seeding...";
    await api.seedDemo(500);
    await renderDashboard(container);
  });

  container.querySelector("#btn-seed-5000")?.addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    ev.target.textContent = "Seeding 5,000...";
    await api.seedDemo(5000);
    await renderDashboard(container);
  });
}
'''

FILES["js/explorer.js"] = r'''/**
 * MailOps Email Explorer Module (Phase 3).
 * Server-side paginated inventory (50,000+ ready) with FTS5 keyword search,
 * multi-facet filtering, sorting, bulk selection, and message detail drawer.
 */

import { api } from "./api.js";

const state = {
  page: 1,
  page_size: 50,
  sort_by: "received_datetime",
  sort_dir: "desc",
  keyword: "",
  subject: "",
  sender: "",
  recipient: "",
  folder_id: "",
  has_attachments: "",
  classification: "",
  migration_status: "",
  date_from: "",
  date_to: "",
  selectedIds: new Set(),
  activeMessageId: null,
};

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtDate(iso) {
  return iso ? iso.replace("T", " ").slice(0, 16) : "—";
}

function fmtBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function statusBadge(status) {
  const map = {
    migrated: "badge--success",
    approved: "badge--primary",
    classified: "badge--info",
    awaiting_review: "badge--warning",
    failed: "badge--danger",
    skipped: "badge--neutral",
    unreviewed: "badge--neutral",
    queued: "badge--info",
  };
  const cls = map[status] || "badge--neutral";
  return `<span class="badge ${cls}">${esc(String(status || "unreviewed").replaceAll("_", " "))}</span>`;
}

function sortIndicator(col) {
  if (state.sort_by !== col) return `<span class="sort-arrow">&#8597;</span>`;
  return state.sort_dir === "asc"
    ? `<span class="sort-arrow sort-arrow--active">&#9650;</span>`
    : `<span class="sort-arrow sort-arrow--active">&#9660;</span>`;
}

export async function renderExplorer(container) {
  const filterOptions = await api.getMessageFilters();

  const folderOpts = filterOptions.folders
    .map(
      (f) =>
        `<option value="${f.id}" ${String(f.id) === state.folder_id ? "selected" : ""}>${esc(f.full_path)} (${f.total_item_count})</option>`
    )
    .join("");

  const classOpts = [
    `<option value="__unclassified__" ${state.classification === "__unclassified__" ? "selected" : ""}>Unclassified Only</option>`,
    ...filterOptions.classifications.map(
      (cat) =>
        `<option value="${esc(cat)}" ${cat === state.classification ? "selected" : ""}>${esc(cat)}</option>`
    ),
  ].join("");

  const statusOpts = filterOptions.statuses
    .map(
      (st) =>
        `<option value="${esc(st)}" ${st === state.migration_status ? "selected" : ""}>${esc(st.replaceAll("_", " "))}</option>`
    )
    .join("");

  container.innerHTML = `
    <div class="explorer-layout">
      <div class="explorer-main">
        <form id="explorer-filters" class="card filter-card">
          <div class="filter-grid">
            <div class="field field--wide">
              <label for="f-keyword">Keyword (Full-Text Search)</label>
              <input id="f-keyword" name="keyword" type="text" placeholder="Search subject, sender, or preview..." value="${esc(state.keyword)}" />
            </div>
            <div class="field">
              <label for="f-sender">Sender</label>
              <input id="f-sender" name="sender" type="text" placeholder="Name or email" value="${esc(state.sender)}" />
            </div>
            <div class="field">
              <label for="f-recipient">Recipient</label>
              <input id="f-recipient" name="recipient" type="text" placeholder="To / Cc address" value="${esc(state.recipient)}" />
            </div>
            <div class="field">
              <label for="f-subject">Subject Contains</label>
              <input id="f-subject" name="subject" type="text" placeholder="Invoice, Audit..." value="${esc(state.subject)}" />
            </div>
            <div class="field">
              <label for="f-folder">Source Folder</label>
              <select id="f-folder" name="folder_id">
                <option value="">All Folders</option>
                ${folderOpts}
              </select>
            </div>
            <div class="field">
              <label for="f-classification">Classification</label>
              <select id="f-classification" name="classification">
                <option value="">All Classifications</option>
                ${classOpts}
              </select>
            </div>
            <div class="field">
              <label for="f-status">Migration Status</label>
              <select id="f-status" name="migration_status">
                <option value="">All Statuses</option>
                ${statusOpts}
              </select>
            </div>
            <div class="field">
              <label for="f-attachments">Attachments</label>
              <select id="f-attachments" name="has_attachments">
                <option value="" ${state.has_attachments === "" ? "selected" : ""}>Any</option>
                <option value="true" ${state.has_attachments === "true" ? "selected" : ""}>Has Attachments</option>
                <option value="false" ${state.has_attachments === "false" ? "selected" : ""}>No Attachments</option>
              </select>
            </div>
            <div class="field">
              <label for="f-date-from">Date From</label>
              <input id="f-date-from" name="date_from" type="date" value="${esc(state.date_from)}" />
            </div>
            <div class="field">
              <label for="f-date-to">Date To</label>
              <input id="f-date-to" name="date_to" type="date" value="${esc(state.date_to)}" />
            </div>
            <div class="filter-actions">
              <button type="submit" class="btn btn--primary">Apply Filters</button>
              <button type="button" id="btn-reset-filters" class="btn">Reset</button>
            </div>
          </div>
        </form>

        <div id="bulk-bar" class="bulk-bar" hidden>
          <div><strong id="bulk-count">0</strong> message(s) selected</div>
          <div class="toolbar-actions">
            <button type="button" class="btn" data-bulk-status="awaiting_review">Queue for Review</button>
            <button type="button" class="btn" data-bulk-status="skipped">Mark Skipped</button>
            <button type="button" class="btn" data-bulk-status="unreviewed">Reset Unreviewed</button>
            <button type="button" id="btn-clear-selection" class="btn">Clear Selection</button>
          </div>
        </div>

        <div class="card table-card">
          <div id="explorer-table-wrap" class="table-wrap">
            <div class="loading-state">Loading indexed messages...</div>
          </div>
          <div id="explorer-pagination" class="pagination-bar"></div>
        </div>
      </div>

      <aside id="message-drawer" class="card detail-drawer" hidden>
        <div class="drawer-header">
          <h2 class="card-title">Message Inspector</h2>
          <button id="btn-close-drawer" class="icon-close" type="button" aria-label="Close inspector">&times;</button>
        </div>
        <div id="drawer-body" class="drawer-body"></div>
      </aside>
    </div>
  `;

  const form = container.querySelector("#explorer-filters");
  const bulkBar = container.querySelector("#bulk-bar");
  const bulkCountEl = container.querySelector("#bulk-count");
  const tableWrap = container.querySelector("#explorer-table-wrap");
  const paginationEl = container.querySelector("#explorer-pagination");
  const drawerEl = container.querySelector("#message-drawer");
  const drawerBody = container.querySelector("#drawer-body");

  function updateBulkBar() {
    bulkBar.hidden = state.selectedIds.size === 0;
    bulkCountEl.textContent = state.selectedIds.size.toLocaleString();
  }

  async function openDrawer(messageId) {
    state.activeMessageId = messageId;
    drawerEl.hidden = false;
    drawerBody.innerHTML = `<div class="loading-state">Loading message metadata...</div>`;
    try {
      const m = await api.getMessageDetail(messageId);
      const recipsHtml = m.recipients.length
        ? m.recipients
            .map(
              (r) =>
                `<li><span class="badge badge--neutral">${esc(r.recipient_type.toUpperCase())}</span> ${esc(r.display_name || "")} <span class="mono">&lt;${esc(r.email_address)}&gt;</span></li>`
            )
            .join("")
        : `<li class="kpi-meta">No recipients recorded.</li>`;

      const attHtml = m.attachments.length
        ? m.attachments
            .map(
              (a) =>
                `<li><strong>${esc(a.name)}</strong> <span class="kpi-meta">(${esc(a.content_type || "binary")}, ${fmtBytes(a.size_bytes)})</span></li>`
            )
            .join("")
        : `<li class="kpi-meta">No attachments.</li>`;

      const threadHtml = m.thread_messages.length
        ? m.thread_messages
            .map(
              (t) => `
              <li class="thread-item ${t.id === m.id ? "thread-item--active" : ""}" data-thread-id="${t.id}">
                <div class="thread-subj">${esc(t.subject)}</div>
                <div class="kpi-meta">${esc(t.sender_address)} &bull; ${fmtDate(t.received_datetime)}</div>
              </li>`
            )
            .join("")
        : `<li class="kpi-meta">Single-message thread.</li>`;

      drawerBody.innerHTML = `
        <div class="drawer-section">
          <div class="drawer-subject">${esc(m.subject || "(No Subject)")}</div>
          <div class="drawer-badges">
            ${statusBadge(m.migration_status)}
            ${m.classification_category ? `<span class="badge badge--info">${esc(m.classification_category)} (${Math.round((m.classification_confidence || 0) * 100)}%)</span>` : `<span class="badge badge--neutral">Unclassified</span>`}
          </div>
        </div>

        <div class="drawer-section">
          <div class="drawer-label">Metadata</div>
          <dl class="meta-list">
            <dt>Sender</dt><dd>${esc(m.sender_name || "")} <span class="mono">&lt;${esc(m.sender_address)}&gt;</span></dd>
            <dt>Received</dt><dd class="mono">${fmtDate(m.received_datetime)} UTC</dd>
            <dt>Source Folder</dt><dd>${esc(m.source_folder_path || "—")}</dd>
            <dt>Proposed Dest</dt><dd>${esc(m.proposed_folder_path || "Not assigned")}</dd>
            <dt>Source ID</dt><dd class="mono">${esc(m.source_message_id)}</dd>
            <dt>Conversation</dt><dd class="mono">${esc(m.conversation_key || "—")} (${m.conversation_count} msg)</dd>
            <dt>Size</dt><dd>${fmtBytes(m.size_bytes)}</dd>
          </dl>
        </div>

        <div class="drawer-section">
          <div class="drawer-label">Body Preview</div>
          <div class="preview-box">${esc(m.body_preview || "No body preview indexed.")}</div>
        </div>

        ${
          m.classification_rationale
            ? `<div class="drawer-section">
                 <div class="drawer-label">Classification Rationale (${esc(m.classification_source_type || "rule")})</div>
                 <div class="preview-box">${esc(m.classification_rationale)}</div>
               </div>`
            : ""
        }

        <div class="drawer-section">
          <div class="drawer-label">Recipients (${m.recipients.length})</div>
          <ul class="compact-list">${recipsHtml}</ul>
        </div>

        <div class="drawer-section">
          <div class="drawer-label">Attachments (${m.attachments.length})</div>
          <ul class="compact-list">${attHtml}</ul>
        </div>

        <div class="drawer-section">
          <div class="drawer-label">Conversation Thread (${m.thread_messages.length})</div>
          <ul class="thread-list">${threadHtml}</ul>
        </div>
      `;

      drawerBody.querySelectorAll("[data-thread-id]").forEach((el) => {
        el.addEventListener("click", () => openDrawer(Number(el.dataset.threadId)));
      });
    } catch (err) {
      drawerBody.innerHTML = `<div class="empty-state">Error loading details: ${esc(err.message)}</div>`;
    }
  }

  async function loadPage() {
    tableWrap.innerHTML = `<div class="loading-state">Querying SQLite inventory...</div>`;
    const result = await api.getMessages({
      page: state.page,
      page_size: state.page_size,
      sort_by: state.sort_by,
      sort_dir: state.sort_dir,
      keyword: state.keyword,
      subject: state.subject,
      sender: state.sender,
      recipient: state.recipient,
      folder_id: state.folder_id,
      has_attachments: state.has_attachments,
      classification: state.classification,
      migration_status: state.migration_status,
      date_from: state.date_from,
      date_to: state.date_to,
    });

    const { items, pagination } = result;
    const allOnPageSelected = items.length > 0 && items.every((item) => state.selectedIds.has(item.id));

    const rowsHtml = items
      .map((m) => {
        const checked = state.selectedIds.has(m.id) ? "checked" : "";
        const activeCls = state.activeMessageId === m.id ? "row-active" : "";
        const attTag = m.has_attachments
          ? `<span class="att-pill" title="${m.attachment_count} attachment(s)">&#128206; ${m.attachment_count}</span>`
          : "—";
        const confText =
          m.classification_confidence != null
            ? ` <small class="kpi-meta">${Math.round(m.classification_confidence * 100)}%</small>`
            : "";

        return `
          <tr class="clickable-row ${activeCls}" data-msg-id="${m.id}">
            <td class="col-check">
              <input type="checkbox" class="row-check" data-id="${m.id}" ${checked} aria-label="Select message ${m.id}" />
            </td>
            <td class="col-subject">
              <div class="subject-text ${m.is_read ? "" : "subject-unread"}" title="${esc(m.subject)}">${esc(m.subject || "(No Subject)")}</div>
              <div class="kpi-meta mono">${esc(m.conversation_key || "—")} (${m.conversation_count})</div>
            </td>
            <td>
              <div>${esc(m.sender_name || m.sender_address)}</div>
              <div class="kpi-meta mono">${esc(m.sender_address)}</div>
            </td>
            <td class="col-recip" title="${esc(m.recipients_summary || "")}">${esc(m.recipients_summary || "—")}</td>
            <td class="mono nowrap">${fmtDate(m.received_datetime)}</td>
            <td>${esc(m.source_folder_name || "—")}</td>
            <td class="nowrap">${attTag}</td>
            <td>${m.classification_category ? esc(m.classification_category) + confText : '<span class="kpi-meta">Unclassified</span>'}</td>
            <td>${esc(m.proposed_folder_name || "—")}</td>
            <td class="nowrap">${statusBadge(m.migration_status)}</td>
          </tr>
        `;
      })
      .join("");

    tableWrap.innerHTML = `
      <table class="data-table explorer-table">
        <thead>
          <tr>
            <th class="col-check">
              <input type="checkbox" id="check-all-page" ${allOnPageSelected ? "checked" : ""} aria-label="Select all messages on page" />
            </th>
            <th class="sortable" data-sort="subject">Subject / Thread ${sortIndicator("subject")}</th>
            <th class="sortable" data-sort="sender_address">Sender ${sortIndicator("sender_address")}</th>
            <th>Recipients</th>
            <th class="sortable" data-sort="received_datetime">Received (UTC) ${sortIndicator("received_datetime")}</th>
            <th class="sortable" data-sort="source_folder">Folder ${sortIndicator("source_folder")}</th>
            <th class="sortable" data-sort="attachment_count">Att. ${sortIndicator("attachment_count")}</th>
            <th class="sortable" data-sort="classification">Classification ${sortIndicator("classification")}</th>
            <th>Proposed Dest.</th>
            <th class="sortable" data-sort="migration_status">Status ${sortIndicator("migration_status")}</th>
          </tr>
        </thead>
        <tbody>
          ${rowsHtml || '<tr><td colspan="10" class="empty-state">No messages match the current filters.</td></tr>'}
        </tbody>
      </table>
    `;

    const startIdx = pagination.total_items === 0 ? 0 : (pagination.page - 1) * pagination.page_size + 1;
    const endIdx = Math.min(pagination.page * pagination.page_size, pagination.total_items);

    paginationEl.innerHTML = `
      <div class="kpi-meta">
        Showing <strong>${startIdx.toLocaleString()}&ndash;${endIdx.toLocaleString()}</strong>
        of <strong>${pagination.total_items.toLocaleString()}</strong> messages
      </div>
      <div class="pagination-controls">
        <label class="kpi-meta" for="page-size-select">Rows:</label>
        <select id="page-size-select" class="page-size-select">
          ${[25, 50, 100, 200]
            .map((sz) => `<option value="${sz}" ${sz === state.page_size ? "selected" : ""}>${sz}</option>`)
            .join("")}
        </select>
        <button type="button" class="btn" id="pg-first" ${pagination.page <= 1 ? "disabled" : ""}>&laquo; First</button>
        <button type="button" class="btn" id="pg-prev" ${pagination.page <= 1 ? "disabled" : ""}>&lsaquo; Prev</button>
        <span class="kpi-meta">Page <strong>${pagination.page}</strong> of <strong>${pagination.total_pages}</strong></span>
        <button type="button" class="btn" id="pg-next" ${pagination.page >= pagination.total_pages ? "disabled" : ""}>Next &rsaquo;</button>
        <button type="button" class="btn" id="pg-last" ${pagination.page >= pagination.total_pages ? "disabled" : ""}>Last &raquo;</button>
      </div>
    `;

    tableWrap.querySelectorAll("th.sortable").forEach((th) => {
      th.addEventListener("click", () => {
        const col = th.dataset.sort;
        if (state.sort_by === col) {
          state.sort_dir = state.sort_dir === "asc" ? "desc" : "asc";
        } else {
          state.sort_by = col;
          state.sort_dir = col === "received_datetime" ? "desc" : "asc";
        }
        state.page = 1;
        loadPage();
      });
    });

    tableWrap.querySelector("#check-all-page")?.addEventListener("change", (ev) => {
      items.forEach((item) => {
        if (ev.target.checked) state.selectedIds.add(item.id);
        else state.selectedIds.delete(item.id);
      });
      tableWrap.querySelectorAll(".row-check").forEach((cb) => {
        cb.checked = ev.target.checked;
      });
      updateBulkBar();
    });

    tableWrap.querySelectorAll(".row-check").forEach((cb) => {
      cb.addEventListener("click", (ev) => ev.stopPropagation());
      cb.addEventListener("change", (ev) => {
        const id = Number(ev.target.dataset.id);
        if (ev.target.checked) state.selectedIds.add(id);
        else state.selectedIds.delete(id);
        updateBulkBar();
      });
    });

    tableWrap.querySelectorAll("tr.clickable-row").forEach((tr) => {
      tr.addEventListener("click", () => {
        tableWrap.querySelectorAll("tr.row-active").forEach((el) => el.classList.remove("row-active"));
        tr.classList.add("row-active");
        openDrawer(Number(tr.dataset.msgId));
      });
    });

    paginationEl.querySelector("#page-size-select")?.addEventListener("change", (ev) => {
      state.page_size = Number(ev.target.value);
      state.page = 1;
      loadPage();
    });
    paginationEl.querySelector("#pg-first")?.addEventListener("click", () => {
      state.page = 1;
      loadPage();
    });
    paginationEl.querySelector("#pg-prev")?.addEventListener("click", () => {
      state.page = Math.max(1, state.page - 1);
      loadPage();
    });
    paginationEl.querySelector("#pg-next")?.addEventListener("click", () => {
      state.page = Math.min(pagination.total_pages, state.page + 1);
      loadPage();
    });
    paginationEl.querySelector("#pg-last")?.addEventListener("click", () => {
      state.page = pagination.total_pages;
      loadPage();
    });

    updateBulkBar();
  }

  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(form);
    for (const key of [
      "keyword", "subject", "sender", "recipient", "folder_id",
      "has_attachments", "classification", "migration_status", "date_from", "date_to",
    ]) {
      state[key] = String(fd.get(key) || "").trim();
    }
    state.page = 1;
    loadPage();
  });

  container.querySelector("#btn-reset-filters")?.addEventListener("click", () => {
    Object.assign(state, {
      page: 1, keyword: "", subject: "", sender: "", recipient: "",
      folder_id: "", has_attachments: "", classification: "",
      migration_status: "", date_from: "", date_to: "",
    });
    renderExplorer(container);
  });

  container.querySelector("#btn-clear-selection")?.addEventListener("click", () => {
    state.selectedIds.clear();
    loadPage();
  });

  container.querySelectorAll("[data-bulk-status]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (state.selectedIds.size === 0) return;
      btn.disabled = true;
      try {
        await api.bulkUpdateMessageStatus(Array.from(state.selectedIds), btn.dataset.bulkStatus);
        state.selectedIds.clear();
        await loadPage();
      } finally {
        btn.disabled = false;
      }
    });
  });

  container.querySelector("#btn-close-drawer")?.addEventListener("click", () => {
    drawerEl.hidden = true;
    state.activeMessageId = null;
  });

  await loadPage();
}
'''

FILES["css/styles.css"] = r'''/* MailOps Visual System — Microsoft 365 Operations Console (Phase 3) */

:root {
  --color-sidebar: #102746;
  --color-sidebar-hover: #193760;
  --color-sidebar-active: rgba(37, 99, 235, 0.28);
  --color-primary: #2563EB;
  --color-primary-hover: #1D4ED8;
  --color-accent: #38BDF8;
  --color-bg: #F4F7FB;
  --color-surface: #FFFFFF;
  --color-text-primary: #172B4D;
  --color-text-secondary: #64748B;
  --color-border: #DCE4EF;
  --color-success: #16845B;
  --color-success-bg: #E8F6F0;
  --color-warning: #D97706;
  --color-warning-bg: #FEF5E7;
  --color-danger: #DC4444;
  --color-danger-bg: #FDECEC;
  --color-info: #0284C7;
  --color-info-bg: #E0F2FE;

  --sidebar-width: 248px;
  --sidebar-collapsed: 72px;
  --topbar-height: 64px;
  --radius-sm: 6px;
  --radius-md: 10px;
  --shadow-card: 0 1px 3px rgba(16, 39, 70, 0.06), 0 1px 2px rgba(16, 39, 70, 0.04);
  --font-sans: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, "Helvetica Neue", Arial, sans-serif;
  --font-mono: "Cascadia Code", Consolas, "Courier New", monospace;
}

*, *::before, *::after { box-sizing: border-box; }

html, body {
  margin: 0; padding: 0; height: 100%;
  font-family: var(--font-sans); font-size: 14px;
  color: var(--color-text-primary); background: var(--color-bg);
  -webkit-font-smoothing: antialiased;
}

.app-shell { display: flex; min-height: 100vh; }

.sidebar {
  width: var(--sidebar-width); background: var(--color-sidebar); color: #E2E8F0;
  display: flex; flex-direction: column; flex-shrink: 0;
  transition: width 0.2s ease; position: sticky; top: 0; height: 100vh;
}
.app-shell.sidebar-collapsed .sidebar { width: var(--sidebar-collapsed); }
.app-shell.sidebar-collapsed .brand-name,
.app-shell.sidebar-collapsed .nav-label,
.app-shell.sidebar-collapsed .connection-meta { display: none; }

.sidebar-header {
  height: var(--topbar-height); padding: 0 16px;
  display: flex; align-items: center; justify-content: space-between;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}
.brand { display: flex; align-items: center; gap: 10px; text-decoration: none; color: #FFFFFF; }
.brand-mark { border-radius: 8px; flex-shrink: 0; }
.brand-name { font-size: 18px; font-weight: 700; letter-spacing: -0.01em; }

.sidebar-toggle {
  background: transparent; border: 1px solid rgba(255, 255, 255, 0.16); color: #CBD5E1;
  border-radius: var(--radius-sm); width: 30px; height: 30px; cursor: pointer;
  display: inline-flex; align-items: center; justify-content: center;
}
.sidebar-toggle:hover { background: var(--color-sidebar-hover); color: #FFFFFF; }

.nav-menu { padding: 14px 10px; display: flex; flex-direction: column; gap: 4px; flex: 1; }
.nav-item {
  display: flex; align-items: center; gap: 12px; padding: 10px 12px; border-radius: 8px;
  color: #CBD5E1; text-decoration: none; font-weight: 500; position: relative;
  transition: background 0.15s ease, color 0.15s ease;
}
.nav-item:hover { background: var(--color-sidebar-hover); color: #FFFFFF; }
.nav-item.active { background: var(--color-sidebar-active); color: #FFFFFF; }
.nav-item.active::before {
  content: ""; position: absolute; left: 0; top: 7px; bottom: 7px; width: 3px;
  border-radius: 0 3px 3px 0; background: var(--color-accent);
}
.nav-icon { width: 20px; height: 20px; display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; }
.nav-icon svg { width: 18px; height: 18px; }

.sidebar-footer { padding: 14px 12px; border-top: 1px solid rgba(255, 255, 255, 0.08); }
.connection-pill {
  display: flex; align-items: center; gap: 10px; padding: 8px 10px;
  border-radius: 8px; background: rgba(255, 255, 255, 0.06);
}
.connection-meta { display: flex; flex-direction: column; min-width: 0; }
.connection-title { font-size: 12px; font-weight: 600; color: #FFFFFF; }
.connection-sub { font-size: 11px; color: #94A3B8; }

.status-dot { width: 9px; height: 9px; border-radius: 50%; flex-shrink: 0; }
.status-dot--success { background: var(--color-success); }
.status-dot--warning { background: var(--color-warning); }
.status-dot--danger  { background: var(--color-danger); }

.badge {
  display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px;
  border-radius: 999px; font-size: 12px; font-weight: 600;
  text-transform: capitalize; white-space: nowrap;
}
.badge--success { background: var(--color-success-bg); color: var(--color-success); }
.badge--warning { background: var(--color-warning-bg); color: var(--color-warning); }
.badge--danger  { background: var(--color-danger-bg);  color: var(--color-danger); }
.badge--primary { background: #DBEAFE; color: var(--color-primary); }
.badge--info    { background: var(--color-info-bg); color: var(--color-info); }
.badge--neutral { background: #E2E8F0; color: var(--color-text-secondary); }

.workspace { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.topbar {
  height: var(--topbar-height); background: var(--color-surface);
  border-bottom: 1px solid var(--color-border); padding: 0 24px;
  display: flex; align-items: center; justify-content: space-between;
  gap: 16px; position: sticky; top: 0; z-index: 10;
}
.topbar-left { display: flex; align-items: baseline; gap: 12px; min-width: 0; }
.view-title { margin: 0; font-size: 20px; font-weight: 700; color: var(--color-text-primary); }
.view-subtitle { font-size: 13px; color: var(--color-text-secondary); }
.topbar-right { display: flex; align-items: center; gap: 10px; }
.view-container { padding: 20px 24px; flex: 1; }

.grid-4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px; margin-bottom: 16px; }
.grid-2, .mailbox-strip { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin-bottom: 16px; }

.card {
  background: var(--color-surface); border: 1px solid var(--color-border);
  border-radius: var(--radius-md); box-shadow: var(--shadow-card); padding: 16px 20px;
}
.card-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.card-title { margin: 0; font-size: 15px; font-weight: 600; color: var(--color-text-primary); }
.mailbox-name { font-size: 16px; font-weight: 700; margin-bottom: 2px; }
.inventory-card { margin-bottom: 16px; }
.toolbar-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }

.kpi-label {
  font-size: 11px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.04em; color: var(--color-text-secondary);
}
.kpi-value { font-size: 26px; font-weight: 700; margin: 5px 0 3px; color: var(--color-text-primary); }
.kpi-value--primary { color: var(--color-primary); }
.kpi-value--success { color: var(--color-success); }
.kpi-value--warning { color: var(--color-warning); }
.kpi-value--danger  { color: var(--color-danger); }
.kpi-meta { font-size: 12px; color: var(--color-text-secondary); }
.text-link { color: var(--color-primary); text-decoration: none; font-size: 12px; font-weight: 600; }
.text-link:hover { text-decoration: underline; }

.btn {
  display: inline-flex; align-items: center; gap: 6px; padding: 7px 12px;
  border-radius: var(--radius-sm); border: 1px solid var(--color-border);
  background: var(--color-surface); color: var(--color-text-primary);
  font-size: 13px; font-weight: 600; cursor: pointer;
}
.btn:hover:not(:disabled) { background: #F8FAFC; }
.btn:disabled { opacity: 0.5; cursor: not-allowed; }
.btn--primary { background: var(--color-primary); border-color: var(--color-primary); color: #FFFFFF; }
.btn--primary:hover:not(:disabled) { background: var(--color-primary-hover); }
.btn--danger { color: var(--color-danger); border-color: #F5C2C2; }
.btn--danger:hover:not(:disabled) { background: var(--color-danger-bg); }

/* Progress bars & Dashboard charts */
.progress-track { width: 100%; height: 10px; background: #E2E8F0; border-radius: 999px; overflow: hidden; }
.progress-track--sm { height: 7px; }
.progress-fill { height: 100%; background: var(--color-primary); border-radius: 999px; transition: width 0.25s ease; }
.progress-fill--accent { background: linear-gradient(90deg, var(--color-primary), var(--color-accent)); }

.donut-layout { display: flex; align-items: center; gap: 24px; flex-wrap: wrap; }
.donut-svg { flex-shrink: 0; }
.donut-total { font-size: 18px; font-weight: 700; fill: var(--color-text-primary); }
.donut-sub { font-size: 11px; fill: var(--color-text-secondary); }
.legend-list { list-style: none; margin: 0; padding: 0; flex: 1; min-width: 180px; display: flex; flex-direction: column; gap: 8px; }
.legend-item { display: flex; align-items: center; gap: 8px; font-size: 13px; }
.legend-swatch { width: 10px; height: 10px; border-radius: 3px; flex-shrink: 0; }
.legend-name { flex: 1; color: var(--color-text-primary); }
.legend-val { font-weight: 600; color: var(--color-text-primary); }

.bar-chart { display: flex; align-items: flex-end; gap: 8px; height: 170px; padding-top: 12px; }
.bar-col { flex: 1; display: flex; flex-direction: column; align-items: center; height: 100%; min-width: 24px; }
.bar-val { font-size: 10px; color: var(--color-text-secondary); margin-bottom: 4px; }
.bar-track {
  flex: 1; width: 100%; max-width: 28px; display: flex; align-items: flex-end;
  background: #F1F5F9; border-radius: 4px 4px 0 0; overflow: hidden;
}
.bar-fill { width: 100%; background: linear-gradient(180deg, var(--color-accent), var(--color-primary)); border-radius: 4px 4px 0 0; }
.bar-label { font-size: 10px; color: var(--color-text-secondary); margin-top: 6px; }

.hbar-list { display: flex; flex-direction: column; gap: 10px; }
.hbar-meta { display: flex; justify-content: space-between; font-size: 13px; margin-bottom: 4px; }
.hbar-name { font-weight: 500; }
.hbar-count { font-weight: 600; color: var(--color-text-secondary); }

/* Tables */
.table-wrap { width: 100%; overflow-x: auto; }
.table-card { padding: 0; overflow: hidden; }
.data-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.data-table th, .data-table td {
  text-align: left; padding: 9px 10px;
  border-bottom: 1px solid var(--color-border); vertical-align: top;
}
.data-table th {
  font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em;
  color: var(--color-text-secondary); background: #F8FAFC; white-space: nowrap;
}
.data-table th.sortable { cursor: pointer; user-select: none; }
.data-table th.sortable:hover { background: #EEF2F7; color: var(--color-text-primary); }
.sort-arrow { margin-left: 4px; opacity: 0.4; font-size: 10px; }
.sort-arrow--active { opacity: 1; color: var(--color-primary); }

.clickable-row { cursor: pointer; }
.clickable-row:hover { background: #F8FAFC; }
.clickable-row.row-active { background: #EFF6FF; }

.col-check { width: 34px; text-align: center; }
.col-subject { max-width: 300px; }
.subject-text { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 290px; }
.subject-unread { font-weight: 700; }
.col-recip { max-width: 180px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.nowrap { white-space: nowrap; }
.att-pill { font-size: 12px; color: var(--color-text-secondary); font-weight: 600; }

/* Email Explorer Filters & Drawer */
.explorer-layout { display: flex; gap: 16px; align-items: flex-start; }
.explorer-main { flex: 1; min-width: 0; }
.filter-card { margin-bottom: 14px; }
.filter-grid {
  display: grid; grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px 12px; align-items: end;
}
.field { display: flex; flex-direction: column; gap: 4px; }
.field--wide { grid-column: span 2; }
.field label {
  font-size: 11px; font-weight: 600; text-transform: uppercase;
  letter-spacing: 0.03em; color: var(--color-text-secondary);
}
.field input, .field select, .page-size-select {
  height: 34px; padding: 0 9px; border: 1px solid var(--color-border);
  border-radius: var(--radius-sm); font-family: var(--font-sans); font-size: 13px;
  color: var(--color-text-primary); background: #FFFFFF;
}
.field input:focus, .field select:focus {
  outline: 2px solid rgba(37, 99, 235, 0.25); border-color: var(--color-primary);
}
.filter-actions { display: flex; gap: 8px; justify-content: flex-end; grid-column: span 2; }

.bulk-bar {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 10px 16px; margin-bottom: 12px; background: #EFF6FF;
  border: 1px solid #BFDBFE; border-radius: var(--radius-md);
}
.pagination-bar {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 12px 16px; background: #F8FAFC;
  border-top: 1px solid var(--color-border); flex-wrap: wrap;
}
.pagination-controls { display: flex; align-items: center; gap: 8px; }

.detail-drawer {
  width: 390px; flex-shrink: 0; position: sticky; top: 84px;
  max-height: calc(100vh - 104px); overflow-y: auto;
}
.drawer-header {
  display: flex; align-items: center; justify-content: space-between;
  padding-bottom: 10px; margin-bottom: 12px; border-bottom: 1px solid var(--color-border);
}
.icon-close {
  background: transparent; border: none; font-size: 22px; line-height: 1;
  color: var(--color-text-secondary); cursor: pointer;
}
.icon-close:hover { color: var(--color-text-primary); }
.drawer-section { margin-bottom: 14px; }
.drawer-subject { font-size: 15px; font-weight: 700; margin-bottom: 8px; }
.drawer-badges { display: flex; gap: 6px; flex-wrap: wrap; }
.drawer-label {
  font-size: 11px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.04em; color: var(--color-text-secondary); margin-bottom: 6px;
}
.meta-list { display: grid; grid-template-columns: 98px 1fr; gap: 4px 8px; margin: 0; font-size: 12px; }
.meta-list dt { color: var(--color-text-secondary); font-weight: 600; }
.meta-list dd { margin: 0; word-break: break-word; }

.preview-box {
  padding: 10px 12px; background: #F8FAFC; border: 1px solid var(--color-border);
  border-radius: var(--radius-sm); font-size: 13px; line-height: 1.45;
}
.compact-list, .thread-list {
  list-style: none; margin: 0; padding: 0;
  display: flex; flex-direction: column; gap: 6px; font-size: 12px;
}
.thread-item {
  padding: 8px 10px; border: 1px solid var(--color-border);
  border-radius: var(--radius-sm); cursor: pointer;
}
.thread-item:hover { background: #F8FAFC; }
.thread-item--active { background: #EFF6FF; border-color: #93C5FD; }
.thread-subj { font-weight: 600; margin-bottom: 2px; }

.mono { font-family: var(--font-mono); font-size: 12px; }
.loading-state, .empty-state { padding: 24px; text-align: center; color: var(--color-text-secondary); }
.placeholder-card { max-width: 680px; }
.placeholder-card h2 { margin-top: 0; }
.placeholder-card p { color: var(--color-text-secondary); line-height: 1.5; }

@media (max-width: 1200px) {
  .grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .filter-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .explorer-layout { flex-direction: column; }
  .detail-drawer { width: 100%; position: static; max-height: none; }
}
@media (max-width: 820px) {
  .grid-2, .mailbox-strip, .grid-4, .filter-grid { grid-template-columns: 1fr; }
  .field--wide, .filter-actions { grid-column: span 1; }
}
'''


def main() -> None:
    print(f"Applying MailOps Phase 3 updates to: {BASE_DIR}\n")
    for rel_path, content in FILES.items():
        target = BASE_DIR / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        print(f"  [UPDATED] {rel_path}")
    print("\nPhase 3 update complete! Restart MailOps and press Ctrl+F5 in your browser.")


if __name__ == "__main__":
    main()
