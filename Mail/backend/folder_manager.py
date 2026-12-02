"""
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
