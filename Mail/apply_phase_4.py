"""
MailOps Phase 4 Updater Script — Folder Architect.
Adds proposed-folder hierarchy management, classification-to-folder mapping,
unclassified message preview, explicit proposal approval, and JSON export.

Run from: C:\\Users\\James.R.Moore\\OneDrive - USTSA\\Desktop\\Dev\\Mail
"""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
FILES: dict[str, str] = {}

FILES["backend/folder_manager.py"] = r'''"""
MailOps Folder Architect Service (Phase 4).
Manages proposed destination folder hierarchies in SQLite.
All structural edits remain proposals (is_approved = 0) until explicitly approved.
Never modifies source folders or deletes messages.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.config import resolve_project_path
from backend.database import Database, utc_now

MAPPINGS_DDL = """
CREATE TABLE IF NOT EXISTS folder_category_mappings (
    category TEXT PRIMARY KEY,
    folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fcm_folder ON folder_category_mappings(folder_id);
"""


def _ensure_mapping_table(conn: sqlite3.Connection) -> None:
    conn.executescript(MAPPINGS_DDL)
    existing = int(conn.execute("SELECT COUNT(*) AS c FROM folder_category_mappings").fetchone()["c"])
    if existing == 0:
        # Bootstrap initial mappings from existing classified messages that already have a proposed_folder_id
        rows = conn.execute(
            """
            SELECT c.category, m.proposed_folder_id, COUNT(*) AS cnt
            FROM classifications c
            JOIN messages m ON m.id = c.message_id
            JOIN folders f ON f.id = m.proposed_folder_id
            WHERE f.folder_type = 'proposed'
            GROUP BY c.category, m.proposed_folder_id
            ORDER BY c.category, cnt DESC
            """
        ).fetchall()
        seen: set[str] = set()
        now = utc_now()
        for r in rows:
            cat = r["category"]
            if cat not in seen:
                seen.add(cat)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO folder_category_mappings (category, folder_id, updated_at)
                    VALUES (?, ?, ?)
                    """,
                    (cat, int(r["proposed_folder_id"]), now),
                )


def _get_destination_mailbox_id(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT id FROM mailboxes WHERE role = 'destination' ORDER BY id LIMIT 1"
    ).fetchone()
    if row:
        return int(row["id"])
    fallback = conn.execute("SELECT id FROM mailboxes ORDER BY id LIMIT 1").fetchone()
    if not fallback:
        raise ValueError("No mailbox configured in database. Seed demo data or configure mailboxes first.")
    return int(fallback["id"])


def _sanitize_folder_name(raw_name: str) -> str:
    name = " ".join((raw_name or "").strip().split())
    if not name:
        raise ValueError("Folder name cannot be empty.")
    if "/" in name or "\\" in name:
        raise ValueError("Folder name cannot contain '/' or '\\' characters.")
    if len(name) > 120:
        raise ValueError("Folder name must be 120 characters or fewer.")
    return name


def _collect_descendant_ids(conn: sqlite3.Connection, root_id: int) -> list[int]:
    rows = conn.execute(
        "SELECT id, parent_folder_id FROM folders WHERE folder_type = 'proposed'"
    ).fetchall()
    children_map: dict[int | None, list[int]] = {}
    for r in rows:
        pid = int(r["parent_folder_id"]) if r["parent_folder_id"] is not None else None
        children_map.setdefault(pid, []).append(int(r["id"]))

    descendants: list[int] = []
    stack = list(children_map.get(root_id, []))
    while stack:
        curr = stack.pop()
        descendants.append(curr)
        stack.extend(children_map.get(curr, []))
    return descendants


def _recompute_subtree_paths(conn: sqlite3.Connection, folder_id: int) -> None:
    row = conn.execute(
        "SELECT id, display_name, parent_folder_id FROM folders WHERE id = ?",
        (folder_id,),
    ).fetchone()
    if not row:
        return

    parent_path = ""
    if row["parent_folder_id"] is not None:
        p = conn.execute(
            "SELECT full_path FROM folders WHERE id = ?",
            (int(row["parent_folder_id"]),),
        ).fetchone()
        if p:
            parent_path = p["full_path"].rstrip("/")

    new_path = f"{parent_path}/{row['display_name']}"
    conn.execute(
        "UPDATE folders SET full_path = ?, updated_at = ? WHERE id = ?",
        (new_path, utc_now(), folder_id),
    )

    children = conn.execute(
        "SELECT id FROM folders WHERE parent_folder_id = ? AND folder_type = 'proposed'",
        (folder_id,),
    ).fetchall()
    for child in children:
        _recompute_subtree_paths(conn, int(child["id"]))


def _build_folder_tree(flat_folders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id: dict[int, dict[str, Any]] = {}
    for f in flat_folders:
        node = dict(f)
        node["children"] = []
        by_id[int(f["id"])] = node

    roots: list[dict[str, Any]] = []
    for node in by_id.values():
        pid = node.get("parent_folder_id")
        if pid is not None and int(pid) in by_id:
            by_id[int(pid)]["children"].append(node)
        else:
            roots.append(node)

    def _compute_rollups(node: dict[str, Any]) -> int:
        node["children"].sort(key=lambda c: c["display_name"].lower())
        child_total = sum(_compute_rollups(c) for c in node["children"])
        node["subtree_message_count"] = int(node["direct_message_count"]) + child_total
        return node["subtree_message_count"]

    roots.sort(key=lambda c: c["display_name"].lower())
    for root in roots:
        _compute_rollups(root)
    return roots


def get_folder_architect_state(db: Database) -> dict[str, Any]:
    """Return full proposed folder tree, flat list, category mappings, and unclassified queue."""
    with db.connect() as conn:
        _ensure_mapping_table(conn)

        folder_rows = conn.execute(
            """
            SELECT
                f.id, f.mailbox_id, f.parent_folder_id, f.display_name,
                f.full_path, f.folder_type, f.is_approved, f.created_at, f.updated_at,
                COUNT(m.id) AS direct_message_count
            FROM folders f
            LEFT JOIN messages m ON m.proposed_folder_id = f.id
            WHERE f.folder_type = 'proposed'
            GROUP BY f.id
            ORDER BY f.full_path ASC
            """
        ).fetchall()

        mapping_rows = conn.execute(
            "SELECT category, folder_id FROM folder_category_mappings ORDER BY category ASC"
        ).fetchall()
        categories_by_folder: dict[int, list[str]] = {}
        category_to_folder: dict[str, int] = {}
        for mr in mapping_rows:
            fid = int(mr["folder_id"])
            cat = mr["category"]
            categories_by_folder.setdefault(fid, []).append(cat)
            category_to_folder[cat] = fid

        flat_folders: list[dict[str, Any]] = []
        for r in folder_rows:
            item = dict(r)
            item["id"] = int(item["id"])
            item["parent_folder_id"] = (
                int(item["parent_folder_id"]) if item["parent_folder_id"] is not None else None
            )
            item["is_approved"] = bool(item["is_approved"])
            item["direct_message_count"] = int(item["direct_message_count"] or 0)
            item["assigned_categories"] = categories_by_folder.get(item["id"], [])
            flat_folders.append(item)

        tree = _build_folder_tree(flat_folders)

        # Available classifications and their message counts
        cat_rows = conn.execute(
            """
            SELECT c.category, COUNT(*) AS message_count
            FROM classifications c
            GROUP BY c.category
            ORDER BY c.category ASC
            """
        ).fetchall()
        available_categories = [
            {
                "category": r["category"],
                "message_count": int(r["message_count"]),
                "assigned_folder_id": category_to_folder.get(r["category"]),
            }
            for r in cat_rows
        ]

        # Unclassified messages summary + top 25 preview
        unclassified_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM messages m
                LEFT JOIN classifications c ON c.message_id = m.id
                WHERE c.id IS NULL
                """
            ).fetchone()["c"]
        )
        unclassified_preview = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    m.id, m.subject, m.sender_name, m.sender_address,
                    m.received_datetime, m.has_attachments,
                    sf.display_name AS source_folder_name
                FROM messages m
                LEFT JOIN classifications c ON c.message_id = m.id
                LEFT JOIN folders sf ON sf.id = m.source_folder_id
                WHERE c.id IS NULL
                ORDER BY m.received_datetime DESC
                LIMIT 25
                """
            ).fetchall()
        ]

        unassigned_classified_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM messages m
                JOIN classifications c ON c.message_id = m.id
                WHERE m.proposed_folder_id IS NULL
                """
            ).fetchone()["c"]
        )

        total_assigned_messages = sum(f["direct_message_count"] for f in flat_folders)
        approved_folders = sum(1 for f in flat_folders if f["is_approved"])

        return {
            "summary": {
                "total_proposed_folders": len(flat_folders),
                "approved_folders": approved_folders,
                "pending_proposals": len(flat_folders) - approved_folders,
                "total_assigned_messages": total_assigned_messages,
                "unclassified_messages": unclassified_count,
                "unassigned_classified_messages": unassigned_classified_count,
            },
            "tree": tree,
            "folders": flat_folders,
            "available_categories": available_categories,
            "unclassified_preview": unclassified_preview,
        }


def get_folder_messages_preview(db: Database, folder_id: int, limit: int = 20) -> list[dict[str, Any]]:
    """Return a sample of messages currently mapped to a proposed folder."""
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT
                m.id, m.subject, m.sender_name, m.sender_address,
                m.received_datetime, m.migration_status,
                c.category AS classification_category,
                c.confidence AS classification_confidence,
                sf.display_name AS source_folder_name
            FROM messages m
            LEFT JOIN classifications c ON c.message_id = m.id
            LEFT JOIN folders sf ON sf.id = m.source_folder_id
            WHERE m.proposed_folder_id = ?
            ORDER BY m.received_datetime DESC
            LIMIT ?
            """,
            (folder_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def create_proposed_folder(
    db: Database, display_name: str, parent_folder_id: int | None = None
) -> dict[str, Any]:
    """Create a new proposed folder (root or nested). Remains unapproved until approved."""
    clean_name = _sanitize_folder_name(display_name)
    now = utc_now()

    with db.connect() as conn:
        _ensure_mapping_table(conn)
        mailbox_id = _get_destination_mailbox_id(conn)
        parent_path = ""

        if parent_folder_id is not None:
            parent = conn.execute(
                "SELECT id, full_path, folder_type FROM folders WHERE id = ?",
                (parent_folder_id,),
            ).fetchone()
            if not parent or parent["folder_type"] != "proposed":
                raise ValueError("Parent folder must be an existing proposed folder.")
            parent_path = parent["full_path"].rstrip("/")

        dup = conn.execute(
            """
            SELECT id FROM folders
            WHERE folder_type = 'proposed'
              AND COALESCE(parent_folder_id, -1) = COALESCE(?, -1)
              AND lower(display_name) = lower(?)
            """,
            (parent_folder_id, clean_name),
        ).fetchone()
        if dup:
            raise ValueError(f"A sibling folder named '{clean_name}' already exists here.")

        full_path = f"{parent_path}/{clean_name}"
        cur = conn.execute(
            """
            INSERT INTO folders (
                mailbox_id, source_folder_id, parent_folder_id,
                display_name, full_path, folder_type,
                total_item_count, is_approved, created_at, updated_at
            ) VALUES (?, NULL, ?, ?, ?, 'proposed', 0, 0, ?, ?)
            """,
            (mailbox_id, parent_folder_id, clean_name, full_path, now, now),
        )
        new_id = int(cur.lastrowid)
        db.log_audit(
            conn,
            category="folders",
            action="create_proposed_folder",
            entity_type="folder",
            entity_id=str(new_id),
            details={"display_name": clean_name, "parent_folder_id": parent_folder_id, "full_path": full_path},
        )
        return {"id": new_id, "display_name": clean_name, "full_path": full_path, "is_approved": False}


def rename_proposed_folder(db: Database, folder_id: int, new_name: str) -> dict[str, Any]:
    """Rename a proposed folder and update descendant paths. Resets approval to proposal."""
    clean_name = _sanitize_folder_name(new_name)
    with db.connect() as conn:
        _ensure_mapping_table(conn)
        row = conn.execute(
            "SELECT id, display_name, parent_folder_id, folder_type FROM folders WHERE id = ?",
            (folder_id,),
        ).fetchone()
        if not row or row["folder_type"] != "proposed":
            raise ValueError("Proposed folder not found.")

        dup = conn.execute(
            """
            SELECT id FROM folders
            WHERE folder_type = 'proposed'
              AND id != ?
              AND COALESCE(parent_folder_id, -1) = COALESCE(?, -1)
              AND lower(display_name) = lower(?)
            """,
            (folder_id, row["parent_folder_id"], clean_name),
        ).fetchone()
        if dup:
            raise ValueError(f"A sibling folder named '{clean_name}' already exists.")

        old_name = row["display_name"]
        conn.execute(
            "UPDATE folders SET display_name = ?, is_approved = 0, updated_at = ? WHERE id = ?",
            (clean_name, utc_now(), folder_id),
        )
        _recompute_subtree_paths(conn, folder_id)
        updated = conn.execute("SELECT full_path FROM folders WHERE id = ?", (folder_id,)).fetchone()
        db.log_audit(
            conn,
            category="folders",
            action="rename_proposed_folder",
            entity_type="folder",
            entity_id=str(folder_id),
            details={"old_name": old_name, "new_name": clean_name, "full_path": updated["full_path"]},
        )
        return {"id": folder_id, "display_name": clean_name, "full_path": updated["full_path"]}


def move_proposed_folder(
    db: Database, folder_id: int, new_parent_id: int | None
) -> dict[str, Any]:
    """Rearrange a proposed folder under a new parent (or root when None). Prevents cycles."""
    with db.connect() as conn:
        _ensure_mapping_table(conn)
        row = conn.execute(
            "SELECT id, display_name, parent_folder_id, folder_type FROM folders WHERE id = ?",
            (folder_id,),
        ).fetchone()
        if not row or row["folder_type"] != "proposed":
            raise ValueError("Proposed folder not found.")

        if new_parent_id is not None:
            if new_parent_id == folder_id:
                raise ValueError("A folder cannot be moved into itself.")
            parent = conn.execute(
                "SELECT id, folder_type FROM folders WHERE id = ?",
                (new_parent_id,),
            ).fetchone()
            if not parent or parent["folder_type"] != "proposed":
                raise ValueError("Destination parent must be an existing proposed folder.")
            descendants = _collect_descendant_ids(conn, folder_id)
            if new_parent_id in descendants:
                raise ValueError("Cannot move a folder inside one of its own subfolders.")

        dup = conn.execute(
            """
            SELECT id FROM folders
            WHERE folder_type = 'proposed'
              AND id != ?
              AND COALESCE(parent_folder_id, -1) = COALESCE(?, -1)
              AND lower(display_name) = lower(?)
            """,
            (folder_id, new_parent_id, row["display_name"]),
        ).fetchone()
        if dup:
            raise ValueError(f"Destination already contains a folder named '{row['display_name']}'.")

        conn.execute(
            "UPDATE folders SET parent_folder_id = ?, is_approved = 0, updated_at = ? WHERE id = ?",
            (new_parent_id, utc_now(), folder_id),
        )
        _recompute_subtree_paths(conn, folder_id)
        updated = conn.execute("SELECT full_path FROM folders WHERE id = ?", (folder_id,)).fetchone()
        db.log_audit(
            conn,
            category="folders",
            action="move_proposed_folder",
            entity_type="folder",
            entity_id=str(folder_id),
            details={"new_parent_id": new_parent_id, "full_path": updated["full_path"]},
        )
        return {"id": folder_id, "parent_folder_id": new_parent_id, "full_path": updated["full_path"]}


def delete_proposed_folder(db: Database, folder_id: int) -> dict[str, Any]:
    """Delete a proposed folder and its proposed descendants. Unassigns messages safely."""
    with db.connect() as conn:
        _ensure_mapping_table(conn)
        row = conn.execute(
            "SELECT id, display_name, full_path, folder_type FROM folders WHERE id = ?",
            (folder_id,),
        ).fetchone()
        if not row or row["folder_type"] != "proposed":
            raise ValueError("Only proposed folders can be deleted.")

        all_ids = [folder_id, *_collect_descendant_ids(conn, folder_id)]
        placeholders = ",".join("?" for _ in all_ids)

        unassigned = conn.execute(
            f"UPDATE messages SET proposed_folder_id = NULL, updated_at = ? WHERE proposed_folder_id IN ({placeholders})",
            [utc_now(), *all_ids],
        ).rowcount
        conn.execute(
            f"DELETE FROM folder_category_mappings WHERE folder_id IN ({placeholders})",
            all_ids,
        )
        # Delete children before parents to satisfy foreign key constraints
        for fid in reversed(all_ids):
            conn.execute("DELETE FROM folders WHERE id = ? AND folder_type = 'proposed'", (fid,))

        db.log_audit(
            conn,
            category="folders",
            action="delete_proposed_folder",
            entity_type="folder",
            entity_id=str(folder_id),
            details={
                "deleted_path": row["full_path"],
                "folders_removed": len(all_ids),
                "messages_unassigned": int(unassigned),
            },
        )
        return {
            "deleted_folder_id": folder_id,
            "folders_removed": len(all_ids),
            "messages_unassigned": int(unassigned),
        }


def assign_classifications_to_folder(
    db: Database, folder_id: int, categories: list[str], apply_to_messages: bool = True
) -> dict[str, Any]:
    """Assign classification categories to a proposed folder and optionally route matching messages."""
    clean_cats = sorted({str(c).strip() for c in categories if str(c).strip()})
    now = utc_now()

    with db.connect() as conn:
        _ensure_mapping_table(conn)
        row = conn.execute(
            "SELECT id, full_path, folder_type FROM folders WHERE id = ?",
            (folder_id,),
        ).fetchone()
        if not row or row["folder_type"] != "proposed":
            raise ValueError("Proposed folder not found.")

        # Remove old mappings for this folder that are no longer checked
        old_rows = conn.execute(
            "SELECT category FROM folder_category_mappings WHERE folder_id = ?",
            (folder_id,),
        ).fetchall()
        old_cats = {r["category"] for r in old_rows}
        removed_cats = old_cats - set(clean_cats)

        for cat in removed_cats:
            conn.execute("DELETE FROM folder_category_mappings WHERE category = ?", (cat,))
            if apply_to_messages:
                conn.execute(
                    """
                    UPDATE messages
                    SET proposed_folder_id = NULL, updated_at = ?
                    WHERE proposed_folder_id = ?
                      AND migration_status != 'migrated'
                      AND id IN (SELECT message_id FROM classifications WHERE category = ?)
                    """,
                    (now, folder_id, cat),
                )

        messages_updated = 0
        for cat in clean_cats:
            conn.execute(
                """
                INSERT INTO folder_category_mappings (category, folder_id, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(category) DO UPDATE SET folder_id = excluded.folder_id, updated_at = excluded.updated_at
                """,
                (cat, folder_id, now),
            )
            if apply_to_messages:
                cur = conn.execute(
                    """
                    UPDATE messages
                    SET proposed_folder_id = ?, updated_at = ?
                    WHERE migration_status != 'migrated'
                      AND id IN (SELECT message_id FROM classifications WHERE category = ?)
                    """,
                    (folder_id, now, cat),
                )
                messages_updated += int(cur.rowcount)

        conn.execute(
            "UPDATE folders SET is_approved = 0, updated_at = ? WHERE id = ?",
            (now, folder_id),
        )
        db.log_audit(
            conn,
            category="folders",
            action="assign_classifications",
            entity_type="folder",
            entity_id=str(folder_id),
            details={
                "folder_path": row["full_path"],
                "categories": clean_cats,
                "messages_updated": messages_updated,
            },
        )
        return {
            "folder_id": folder_id,
            "categories": clean_cats,
            "messages_updated": messages_updated,
        }


def set_folder_approval(db: Database, folder_id: int, is_approved: bool) -> dict[str, Any]:
    """Explicitly approve a proposed folder or revert it back to proposal status."""
    now = utc_now()
    with db.connect() as conn:
        row = conn.execute(
            "SELECT id, full_path, folder_type FROM folders WHERE id = ?",
            (folder_id,),
        ).fetchone()
        if not row or row["folder_type"] != "proposed":
            raise ValueError("Proposed folder not found.")

        conn.execute(
            "UPDATE folders SET is_approved = ?, updated_at = ? WHERE id = ?",
            (1 if is_approved else 0, now, folder_id),
        )
        db.log_audit(
            conn,
            category="folders",
            action="approve_folder" if is_approved else "revert_folder_proposal",
            entity_type="folder",
            entity_id=str(folder_id),
            details={"full_path": row["full_path"], "is_approved": is_approved},
        )
        return {"id": folder_id, "is_approved": is_approved}


def approve_all_proposed_folders(db: Database) -> dict[str, Any]:
    """Explicitly approve all pending proposed folders."""
    now = utc_now()
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE folders SET is_approved = 1, updated_at = ? WHERE folder_type = 'proposed' AND is_approved = 0",
            (now,),
        )
        count = int(cur.rowcount)
        db.log_audit(
            conn,
            category="folders",
            action="approve_all_proposed_folders",
            entity_type="folders",
            details={"approved_count": count},
        )
        return {"approved_count": count}


def export_folder_structure(db: Database, config: dict[str, Any]) -> dict[str, Any]:
    """Export the proposed folder hierarchy as a documented JSON package and save a local copy."""
    state = get_folder_architect_state(db)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    export_payload = {
        "schema_version": "mailops.folder_structure.v1",
        "exported_at": utc_now(),
        "summary": state["summary"],
        "hierarchy": state["tree"],
    }

    exports_dir = resolve_project_path(config["paths"]["exports_dir"])
    exports_dir.mkdir(parents=True, exist_ok=True)
    filename = f"folder_structure_{ts}.json"
    export_file: Path = exports_dir / filename
    export_file.write_text(json.dumps(export_payload, indent=2), encoding="utf-8")

    with db.connect() as conn:
        db.log_audit(
            conn,
            category="folders",
            action="export_folder_structure",
            entity_type="export",
            entity_id=filename,
            details={"saved_path": str(export_file), "folder_count": state["summary"]["total_proposed_folders"]},
        )

    return {"filename": filename, "saved_path": str(export_file), "payload": export_payload}
'''

FILES["backend/main.py"] = r'''"""
MailOps Local HTTP Server & API Router (Phase 4).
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
                            "version": "0.4.0",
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
 * MailOps Frontend API Client (Phase 4).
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

  // Phase 4: Folder Architect
  getFolders: () => request("/folders"),
  getFolderMessages: (folderId) => request(`/folders/${encodeURIComponent(folderId)}/messages`),
  exportFolders: () => request("/folders/export"),
  createFolder: (displayName, parentFolderId = null) =>
    request("/folders", {
      method: "POST",
      body: JSON.stringify({ display_name: displayName, parent_folder_id: parentFolderId }),
    }),
  renameFolder: (folderId, displayName) =>
    request(`/folders/${encodeURIComponent(folderId)}/rename`, {
      method: "POST",
      body: JSON.stringify({ display_name: displayName }),
    }),
  moveFolder: (folderId, parentFolderId = null) =>
    request(`/folders/${encodeURIComponent(folderId)}/move`, {
      method: "POST",
      body: JSON.stringify({ parent_folder_id: parentFolderId }),
    }),
  deleteFolder: (folderId) =>
    request(`/folders/${encodeURIComponent(folderId)}/delete`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
  assignFolderClassifications: (folderId, categories, applyToMessages = true) =>
    request(`/folders/${encodeURIComponent(folderId)}/classifications`, {
      method: "POST",
      body: JSON.stringify({ categories, apply_to_messages: applyToMessages }),
    }),
  approveFolder: (folderId, isApproved = true) =>
    request(`/folders/${encodeURIComponent(folderId)}/approve`, {
      method: "POST",
      body: JSON.stringify({ is_approved: isApproved }),
    }),
  approveAllFolders: () =>
    request("/folders/approve-all", { method: "POST", body: JSON.stringify({}) }),

  seedDemo: (messageCount = 500) =>
    request("/demo/seed", {
      method: "POST",
      body: JSON.stringify({ message_count: messageCount }),
    }),
  resetDemo: () => request("/demo/reset", { method: "POST", body: JSON.stringify({}) }),
};
'''

FILES["js/folders.js"] = r'''/**
 * MailOps Folder Architect Module (Phase 4).
 * Design, nest, rename, rearrange, assign classifications, preview counts,
 * review unclassified messages, approve proposals, and export JSON.
 */

import { api } from "./api.js";

const state = {
  selectedView: "folder", // "folder" | "unclassified"
  selectedFolderId: null,
  filterText: "",
  notice: null, // { type: "success"|"error", text: string }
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

function collectDescendantIds(folders, rootId) {
  const result = new Set([rootId]);
  let added = true;
  while (added) {
    added = false;
    for (const f of folders) {
      if (f.parent_folder_id !== null && result.has(f.parent_folder_id) && !result.has(f.id)) {
        result.add(f.id);
        added = true;
      }
    }
  }
  return result;
}

function renderTreeNodes(nodes, depth = 0, filterLower = "") {
  return nodes
    .map((node) => {
      const childHtml = renderTreeNodes(node.children || [], depth + 1, filterLower);
      const matchesSelf =
        !filterLower ||
        node.display_name.toLowerCase().includes(filterLower) ||
        node.full_path.toLowerCase().includes(filterLower) ||
        (node.assigned_categories || []).some((c) => c.toLowerCase().includes(filterLower));

      if (!matchesSelf && !childHtml) return "";

      const isActive = state.selectedView === "folder" && state.selectedFolderId === node.id;
      const statusPill = node.is_approved
        ? `<span class="badge badge--success">Approved</span>`
        : `<span class="badge badge--warning">Proposal</span>`;

      const catPills = (node.assigned_categories || [])
        .map((c) => `<span class="cat-chip">${esc(c)}</span>`)
        .join("");

      return `
        <div class="tree-branch">
          <div class="tree-row ${isActive ? "tree-row--active" : ""}" style="padding-left:${12 + depth * 20}px" data-folder-id="${node.id}">
            <div class="tree-row-main">
              <span class="tree-icon" aria-hidden="true">&#128193;</span>
              <span class="tree-name">${esc(node.display_name)}</span>
              ${statusPill}
            </div>
            <div class="tree-row-meta">
              <span class="count-pill" title="Direct: ${node.direct_message_count} | Including subfolders: ${node.subtree_message_count}">
                ${node.subtree_message_count.toLocaleString()}
              </span>
            </div>
          </div>
          ${catPills ? `<div class="tree-cats" style="padding-left:${36 + depth * 20}px">${catPills}</div>` : ""}
          ${childHtml}
        </div>
      `;
    })
    .join("");
}

function triggerJsonDownload(filename, dataObj) {
  const blob = new Blob([JSON.stringify(dataObj, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export async function renderFolders(container) {
  const data = await api.getFolders();
  const s = data.summary;

  if (
    state.selectedView === "folder" &&
    (!state.selectedFolderId || !data.folders.some((f) => f.id === state.selectedFolderId))
  ) {
    state.selectedFolderId = data.folders.length ? data.folders[0].id : null;
  }

  const selectedFolder =
    state.selectedView === "folder"
      ? data.folders.find((f) => f.id === state.selectedFolderId) || null
      : null;

  let folderMessages = [];
  if (selectedFolder) {
    const msgRes = await api.getFolderMessages(selectedFolder.id);
    folderMessages = msgRes.items || [];
  }

  const noticeHtml = state.notice
    ? `<div class="notice-banner notice-banner--${state.notice.type}">
         <span>${esc(state.notice.text)}</span>
         <button type="button" class="icon-close" id="btn-dismiss-notice">&times;</button>
       </div>`
    : "";

  const treeHtml = renderTreeNodes(data.tree, 0, state.filterText.trim().toLowerCase());

  let rightPaneHtml = "";
  if (state.selectedView === "unclassified") {
    const rows = data.unclassified_preview
      .map(
        (m) => `
          <tr>
            <td class="col-subject"><div class="subject-text">${esc(m.subject || "(No Subject)")}</div></td>
            <td>${esc(m.sender_name || m.sender_address)}</td>
            <td>${esc(m.source_folder_name || "—")}</td>
            <td class="mono nowrap">${fmtDate(m.received_datetime)}</td>
          </tr>
        `
      )
      .join("");

    rightPaneHtml = `
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Unclassified Messages Queue</h2>
            <div class="kpi-meta">${s.unclassified_messages.toLocaleString()} message(s) have no classification yet.</div>
          </div>
          <a href="#explorer" class="btn btn--primary">Open in Explorer</a>
        </div>
        <p class="kpi-meta" style="margin-top:0;">
          Unclassified messages are never auto-assigned to migration folders. Review them in Classification Studio (Phase 5) or export them for Work AI analysis (Phase 6).
        </p>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr><th>Subject</th><th>Sender</th><th>Source Folder</th><th>Received (UTC)</th></tr>
            </thead>
            <tbody>
              ${rows || '<tr><td colspan="4" class="empty-state">All indexed messages are classified.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;
  } else if (selectedFolder) {
    const excludedIds = collectDescendantIds(data.folders, selectedFolder.id);
    const parentOptions = [
      `<option value="" ${selectedFolder.parent_folder_id === null ? "selected" : ""}>(Top-Level Root)</option>`,
      ...data.folders
        .filter((f) => !excludedIds.has(f.id))
        .map(
          (f) =>
            `<option value="${f.id}" ${f.id === selectedFolder.parent_folder_id ? "selected" : ""}>${esc(f.full_path)}</option>`
        ),
    ].join("");

    const assignedSet = new Set(selectedFolder.assigned_categories || []);
    const folderLookup = new Map(data.folders.map((f) => [f.id, f.full_path]));

    const catCheckboxes = data.available_categories
      .map((c) => {
        const checked = assignedSet.has(c.category) ? "checked" : "";
        const mappedElsewhere =
          c.assigned_folder_id && c.assigned_folder_id !== selectedFolder.id
            ? `<span class="kpi-meta">(currently &rarr; ${esc(folderLookup.get(c.assigned_folder_id) || "other")})</span>`
            : "";
        return `
          <label class="checkbox-row">
            <input type="checkbox" name="category" value="${esc(c.category)}" ${checked} />
            <span><strong>${esc(c.category)}</strong> <small class="kpi-meta">(${c.message_count.toLocaleString()} msgs)</small> ${mappedElsewhere}</span>
          </label>
        `;
      })
      .join("");

    const previewRows = folderMessages
      .map(
        (m) => `
          <tr>
            <td class="col-subject"><div class="subject-text">${esc(m.subject || "(No Subject)")}</div></td>
            <td>${esc(m.sender_name || m.sender_address)}</td>
            <td>${esc(m.classification_category || "—")}</td>
            <td class="mono nowrap">${fmtDate(m.received_datetime)}</td>
          </tr>
        `
      )
      .join("");

    rightPaneHtml = `
      <div class="card">
        <div class="card-header">
          <div>
            <div class="kpi-label">Proposed Shared Mailbox Path</div>
            <h2 class="card-title mono" style="font-size:16px;margin-top:4px;">${esc(selectedFolder.full_path)}</h2>
          </div>
          <div class="toolbar-actions">
            ${
              selectedFolder.is_approved
                ? `<span class="badge badge--success">Approved</span>
                   <button id="btn-toggle-approve" class="btn" type="button" data-next="0">Revert to Proposal</button>`
                : `<span class="badge badge--warning">Proposal Only</span>
                   <button id="btn-toggle-approve" class="btn btn--primary" type="button" data-next="1">Approve Folder</button>`
            }
          </div>
        </div>

        <div class="grid-2" style="margin-bottom:14px;">
          <div class="mini-stat">
            <span class="kpi-label">Direct Messages Mapped</span>
            <strong class="mini-stat-val">${selectedFolder.direct_message_count.toLocaleString()}</strong>
          </div>
          <div class="mini-stat">
            <span class="kpi-label">Assigned Classifications</span>
            <strong class="mini-stat-val">${(selectedFolder.assigned_categories || []).length}</strong>
          </div>
        </div>

        <div class="architect-forms">
          <form id="form-rename-folder" class="inline-form">
            <div class="field" style="flex:1;">
              <label for="input-rename">Rename Folder</label>
              <input id="input-rename" type="text" value="${esc(selectedFolder.display_name)}" required maxlength="120" />
            </div>
            <button type="submit" class="btn">Rename</button>
          </form>

          <form id="form-move-folder" class="inline-form">
            <div class="field" style="flex:1;">
              <label for="select-parent">Parent Folder (Rearrange Hierarchy)</label>
              <select id="select-parent">${parentOptions}</select>
            </div>
            <button type="submit" class="btn">Move</button>
          </form>

          <form id="form-create-subfolder" class="inline-form">
            <div class="field" style="flex:1;">
              <label for="input-subfolder">Create Nested Subfolder Inside "${esc(selectedFolder.display_name)}"</label>
              <input id="input-subfolder" type="text" placeholder="e.g., 2026 Q1, Escalations, Vendor Audits" required maxlength="120" />
            </div>
            <button type="submit" class="btn btn--primary">Add Subfolder</button>
          </form>
        </div>
      </div>

      <div class="card" style="margin-top:16px;">
        <div class="card-header">
          <div>
            <h3 class="card-title">Assign Classifications to This Folder</h3>
            <div class="kpi-meta">Matching classified messages will be routed to this proposed folder (migration approval remains separate).</div>
          </div>
        </div>
        <form id="form-assign-cats">
          <div class="checkbox-grid">
            ${catCheckboxes || '<div class="kpi-meta">No classifications found in database yet.</div>'}
          </div>
          <div class="toolbar-actions" style="margin-top:12px;">
            <button type="submit" class="btn btn--primary">Save Classification Mapping</button>
          </div>
        </form>
      </div>

      <div class="card" style="margin-top:16px;">
        <div class="card-header">
          <h3 class="card-title">Mapped Messages Preview (Latest ${folderMessages.length})</h3>
          <span class="kpi-meta">${selectedFolder.direct_message_count.toLocaleString()} total mapped</span>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr><th>Subject</th><th>Sender</th><th>Classification</th><th>Received (UTC)</th></tr>
            </thead>
            <tbody>
              ${previewRows || '<tr><td colspan="4" class="empty-state">No messages currently mapped to this proposed folder.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card danger-zone" style="margin-top:16px;">
        <div class="card-header" style="margin-bottom:0;">
          <div>
            <h3 class="card-title">Delete Proposed Folder</h3>
            <div class="kpi-meta">Removes this proposed folder and any nested proposed subfolders. Source messages are never deleted.</div>
          </div>
          <button id="btn-delete-folder" class="btn btn--danger" type="button">Delete Proposal</button>
        </div>
      </div>
    `;
  } else {
    rightPaneHtml = `
      <div class="card empty-state">
        No proposed folders exist yet. Create a root folder on the left to begin designing your target shared-mailbox hierarchy.
      </div>
    `;
  }

  container.innerHTML = `
    ${noticeHtml}

    <div class="grid-4">
      <div class="card">
        <div class="kpi-label">Proposed Folders</div>
        <div class="kpi-value">${s.total_proposed_folders.toLocaleString()}</div>
        <div class="kpi-meta">${s.approved_folders} approved &bull; ${s.pending_proposals} pending</div>
      </div>
      <div class="card">
        <div class="kpi-label">Messages Mapped</div>
        <div class="kpi-value kpi-value--primary">${s.total_assigned_messages.toLocaleString()}</div>
        <div class="kpi-meta">Assigned to proposed folders</div>
      </div>
      <div class="card">
        <div class="kpi-label">Classified but Unmapped</div>
        <div class="kpi-value">${s.unassigned_classified_messages.toLocaleString()}</div>
        <div class="kpi-meta">Need a folder mapping</div>
      </div>
      <div class="card">
        <div class="kpi-label">Unclassified Messages</div>
        <div class="kpi-value kpi-value--warning">${s.unclassified_messages.toLocaleString()}</div>
        <div class="kpi-meta">Awaiting classification</div>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px;">
      <div class="card-header" style="margin-bottom:0;flex-wrap:wrap;">
        <form id="form-create-root" class="inline-form" style="flex:1;min-width:260px;">
          <input id="input-root-folder" type="text" placeholder="New top-level proposed folder name..." required maxlength="120" style="flex:1;max-width:340px;" />
          <button type="submit" class="btn btn--primary">+ New Root Folder</button>
        </form>
        <div class="toolbar-actions">
          <button id="btn-approve-all" class="btn" type="button" ${s.pending_proposals === 0 ? "disabled" : ""}>
            Approve All Proposals (${s.pending_proposals})
          </button>
          <button id="btn-export-folders" class="btn" type="button">Export JSON</button>
        </div>
      </div>
    </div>

    <div class="architect-layout">
      <div class="card architect-tree-pane">
        <div class="card-header">
          <h2 class="card-title">Proposed Hierarchy</h2>
          <span class="badge badge--neutral">Draft Blueprint</span>
        </div>
        <div class="field" style="margin-bottom:12px;">
          <input id="input-tree-filter" type="text" placeholder="Filter folders or categories..." value="${esc(state.filterText)}" />
        </div>
        <div class="tree-container">
          ${treeHtml || '<div class="empty-state">No folders match filter.</div>'}
        </div>
        <div class="tree-divider"></div>
        <div class="tree-row ${state.selectedView === "unclassified" ? "tree-row--active" : ""}" id="row-unclassified">
          <div class="tree-row-main">
            <span class="tree-icon" aria-hidden="true">&#9888;</span>
            <span class="tree-name">Unclassified Messages</span>
          </div>
          <span class="badge badge--warning">${s.unclassified_messages.toLocaleString()}</span>
        </div>
      </div>

      <div class="architect-detail-pane">
        ${rightPaneHtml}
      </div>
    </div>
  `;

  async function runAction(fn, successMsg) {
    try {
      await fn();
      state.notice = { type: "success", text: successMsg };
    } catch (err) {
      state.notice = { type: "error", text: err.message };
    }
    await renderFolders(container);
  }

  container.querySelector("#btn-dismiss-notice")?.addEventListener("click", () => {
    state.notice = null;
    renderFolders(container);
  });

  container.querySelector("#input-tree-filter")?.addEventListener("input", (ev) => {
    state.filterText = ev.target.value;
    renderFolders(container);
  });

  container.querySelectorAll("[data-folder-id]").forEach((el) => {
    el.addEventListener("click", () => {
      state.selectedView = "folder";
      state.selectedFolderId = Number(el.dataset.folderId);
      renderFolders(container);
    });
  });

  container.querySelector("#row-unclassified")?.addEventListener("click", () => {
    state.selectedView = "unclassified";
    renderFolders(container);
  });

  container.querySelector("#form-create-root")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const name = container.querySelector("#input-root-folder").value.trim();
    if (!name) return;
    await runAction(async () => {
      const created = await api.createFolder(name, null);
      state.selectedView = "folder";
      state.selectedFolderId = created.id;
    }, `Created proposed root folder "${name}".`);
  });

  container.querySelector("#btn-approve-all")?.addEventListener("click", async () => {
    await runAction(
      () => api.approveAllFolders(),
      "All pending folder proposals have been approved."
    );
  });

  container.querySelector("#btn-export-folders")?.addEventListener("click", async () => {
    await runAction(async () => {
      const exported = await api.exportFolders();
      triggerJsonDownload(exported.filename, exported.payload);
    }, "Exported folder structure JSON (downloaded and saved to data/exports/).");
  });

  if (selectedFolder) {
    container.querySelector("#btn-toggle-approve")?.addEventListener("click", async (ev) => {
      const nextApproved = ev.target.dataset.next === "1";
      await runAction(
        () => api.approveFolder(selectedFolder.id, nextApproved),
        nextApproved
          ? `Approved folder "${selectedFolder.full_path}".`
          : `Reverted "${selectedFolder.full_path}" back to Proposal status.`
      );
    });

    container.querySelector("#form-rename-folder")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const newName = container.querySelector("#input-rename").value.trim();
      await runAction(
        () => api.renameFolder(selectedFolder.id, newName),
        `Renamed folder to "${newName}" (marked as Proposal pending approval).`
      );
    });

    container.querySelector("#form-move-folder")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const val = container.querySelector("#select-parent").value;
      const newParentId = val === "" ? null : Number(val);
      await runAction(
        () => api.moveFolder(selectedFolder.id, newParentId),
        "Updated folder hierarchy (marked as Proposal pending approval)."
      );
    });

    container.querySelector("#form-create-subfolder")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const subName = container.querySelector("#input-subfolder").value.trim();
      if (!subName) return;
      await runAction(async () => {
        const created = await api.createFolder(subName, selectedFolder.id);
        state.selectedFolderId = created.id;
      }, `Created nested subfolder "${subName}".`);
    });

    container.querySelector("#form-assign-cats")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const checked = Array.from(
        container.querySelectorAll('#form-assign-cats input[name="category"]:checked')
      ).map((cb) => cb.value);
      await runAction(
        () => api.assignFolderClassifications(selectedFolder.id, checked, true),
        `Saved ${checked.length} classification mapping(s) for "${selectedFolder.display_name}".`
      );
    });

    container.querySelector("#btn-delete-folder")?.addEventListener("click", async () => {
      const ok = window.confirm(
        `Delete proposed folder "${selectedFolder.full_path}" and any nested proposed subfolders?\n\nSource messages will NOT be deleted.`
      );
      if (!ok) return;
      await runAction(async () => {
        await api.deleteFolder(selectedFolder.id);
        state.selectedFolderId = null;
      }, `Deleted proposed folder "${selectedFolder.full_path}".`);
    });
  }
}
'''

PHASE_4_CSS = r'''
/* === PHASE 4: FOLDER ARCHITECT === */
.notice-banner {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 10px 16px; border-radius: var(--radius-md); margin-bottom: 16px;
  font-size: 13px; font-weight: 600;
}
.notice-banner--success { background: var(--color-success-bg); color: var(--color-success); border: 1px solid #B7E4D1; }
.notice-banner--error   { background: var(--color-danger-bg);  color: var(--color-danger);  border: 1px solid #F5C2C2; }

.architect-layout { display: grid; grid-template-columns: 360px 1fr; gap: 16px; align-items: start; }
.architect-tree-pane { position: sticky; top: 84px; max-height: calc(100vh - 104px); overflow-y: auto; }
.tree-container { display: flex; flex-direction: column; gap: 4px; }
.tree-row {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding: 8px 10px; border-radius: var(--radius-sm); cursor: pointer;
  border: 1px solid transparent; transition: background 0.12s ease;
}
.tree-row:hover { background: #F8FAFC; }
.tree-row--active { background: #EFF6FF; border-color: #93C5FD; }
.tree-row-main { display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1; }
.tree-name { font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tree-icon { font-size: 14px; flex-shrink: 0; }
.count-pill {
  font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 999px;
  background: #F1F5F9; color: var(--color-text-secondary);
}
.tree-cats { display: flex; flex-wrap: wrap; gap: 4px; margin: 2px 0 6px; }
.cat-chip {
  font-size: 11px; padding: 1px 7px; border-radius: 4px;
  background: var(--color-info-bg); color: var(--color-info); font-weight: 600;
}
.tree-divider { height: 1px; background: var(--color-border); margin: 12px 0; }

.mini-stat {
  padding: 10px 14px; background: #F8FAFC; border: 1px solid var(--color-border);
  border-radius: var(--radius-sm); display: flex; flex-direction: column; gap: 4px;
}
.mini-stat-val { font-size: 20px; color: var(--color-text-primary); }

.architect-forms { display: flex; flex-direction: column; gap: 12px; }
.inline-form { display: flex; align-items: flex-end; gap: 10px; }
.inline-form input[type="text"], .inline-form select {
  height: 34px; padding: 0 9px; border: 1px solid var(--color-border);
  border-radius: var(--radius-sm); font-family: var(--font-sans); font-size: 13px;
}
.checkbox-grid {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 14px;
}
.checkbox-row {
  display: flex; align-items: flex-start; gap: 8px; padding: 8px 10px;
  border: 1px solid var(--color-border); border-radius: var(--radius-sm);
  cursor: pointer; font-size: 13px;
}
.checkbox-row:hover { background: #F8FAFC; }
.danger-zone { border-color: #F5C2C2; background: #FFFDFD; }

@media (max-width: 1080px) {
  .architect-layout { grid-template-columns: 1fr; }
  .architect-tree-pane { position: static; max-height: none; }
  .checkbox-grid { grid-template-columns: 1fr; }
}
'''

CSS_MARKER = "/* === PHASE 4: FOLDER ARCHITECT === */"


def main() -> None:
    print(f"Applying MailOps Phase 4 updates to: {BASE_DIR}\n")
    for rel_path, content in FILES.items():
        target = BASE_DIR / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        print(f"  [UPDATED] {rel_path}")

    css_path = BASE_DIR / "css" / "styles.css"
    existing_css = css_path.read_text(encoding="utf-8") if css_path.exists() else ""
    if CSS_MARKER in existing_css:
        existing_css = existing_css.split(CSS_MARKER)[0].rstrip()
    updated_css = existing_css.rstrip() + "\n\n" + PHASE_4_CSS.lstrip()
    css_path.write_text(updated_css, encoding="utf-8", newline="\n")
    print("  [UPDATED] css/styles.css (appended Phase 4 styles)")

    print("\nPhase 4 update complete! Restart MailOps and press Ctrl+F5 in your browser.")


if __name__ == "__main__":
    main()
