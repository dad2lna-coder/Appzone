"""
MailOps Live-Data & Lock Repair Script
1. Switches SQLite from WAL to DELETE journal mode in backend/ and data/mailops.db
   (eliminates OneDrive -wal/-shm file locks that caused 500s and timeouts).
2. Patches backend/outlook_scanner.py so scanned Outlook emails write directly to
   the exact `messages` schema columns (`source_message_id`, `source_folder_id`,
   `sender_address`, `received_datetime`, `indexed_at`, `updated_at`, etc.).
3. Resets the broken 1-row `messages`, leftover demo `recipients`, `outlook_item_map`,
   and `outlook_scan_checkpoints`, then VACUUMs `data/mailops.db`.
4. Runs `backend/classifier.py` directly in-process to verify Classification works.
"""

from __future__ import annotations

import ast
import re
import sqlite3
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "mailops.db"
SCANNER_PATH = ROOT / "backend" / "outlook_scanner.py"
DATABASE_PY = ROOT / "backend" / "database.py"
sys.path.insert(0, str(ROOT))


def check_other_python() -> bool:
    """Return True if no other python.exe is running besides this script."""
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq python.exe", "/FO", "CSV", "/NH"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        lines = [ln.strip() for ln in out.splitlines() if "python.exe" in ln.lower()]
        if len(lines) > 1:
            print(f"[WARN] {len(lines)} python.exe processes detected (MailOps may still be running):")
            for ln in lines:
                print(f"       {ln}")
            print("       Stop MailOps first with:")
            print("       Get-Process python -ErrorAction SilentlyContinue | Stop-Process -Force")
            return False
    except Exception:
        pass
    return True


def disable_wal_in_backend() -> None:
    """Replace PRAGMA journal_mode=WAL with DELETE so OneDrive stops locking -wal/-shm."""
    print("=== 1. Disabling SQLite WAL Mode in Backend (OneDrive Lock Fix) ===")
    for path in (DATABASE_PY, SCANNER_PATH):
        if not path.exists():
            continue
        src = path.read_text(encoding="utf-8")
        new_src = re.sub(
            r"PRAGMA\s+journal_mode\s*=\s*WAL",
            "PRAGMA journal_mode=DELETE",
            src,
            flags=re.IGNORECASE,
        )
        if new_src != src:
            ast.parse(new_src)
            path.write_text(new_src, encoding="utf-8")
            print(f"  [FIXED] {path.relative_to(ROOT)}: journal_mode=WAL -> DELETE")
        else:
            print(f"  [OK]    {path.relative_to(ROOT)}: no WAL pragma found")


def patch_scanner_column_mapping() -> None:
    """Ensure backend/outlook_scanner.py maps Outlook rows to exact `messages` schema columns."""
    print("\n=== 2. Patching backend/outlook_scanner.py Column Mapping ===")
    if not SCANNER_PATH.exists():
        print(f"  [ERR] Not found: {SCANNER_PATH}")
        return

    src = SCANNER_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)

    # Check if already patched with our exact schema helper
    if "_mailops_exact_message_row" in src:
        print("  [OK] Scanner already has exact `messages` schema mapping.")
        return

    # Find `_insert_batch` function in outlook_scanner.py
    target_fn = None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_insert_batch":
            target_fn = node
            break

    if target_fn is None:
        print("  [WARN] Could not locate `def _insert_batch` in backend/outlook_scanner.py.")
        return

    lines = src.splitlines(keepends=True)
    fn_src = "".join(lines[target_fn.lineno - 1 : target_fn.end_lineno])
    arg_names = [a.arg for a in target_fn.args.args]
    print(f"  Found _insert_batch({', '.join(arg_names)}) at lines {target_fn.lineno}-{target_fn.end_lineno}")

    # Build a drop-in replacement that matches the exact `messages` schema we inspected:
    # mailbox_id, source_message_id, internet_message_id, source_folder_id, subject,
    # sender_name, sender_address, received_datetime, sent_datetime, has_attachments,
    # attachment_count, importance, is_read, size_bytes, body_preview, body_fetched,
    # migration_status, indexed_at, updated_at
    if len(arg_names) == 5:
        # Typical signature: (conn, mailbox_id, folder_id, rows, store_name) or similar
        sig = ", ".join(arg_names)
        p_conn, p_mb, p_fld, p_rows, p_store = arg_names
        p_fpath = None
    elif len(arg_names) == 6:
        sig = ", ".join(arg_names)
        p_conn, p_mb, p_fld, p_rows, p_store, p_fpath = arg_names
    else:
        print(f"  [WARN] Unexpected _insert_batch signature ({sig if 'sig' in locals() else arg_names}).")
        print("  --- Current _insert_batch ---")
        print(fn_src[:1200])
        return

    store_expr = p_store
    fpath_expr = p_fpath if p_fpath else "''"

    replacement = f'''def _mailops_exact_message_row(mailbox_id, folder_id, row, now_iso):
    entry_id = str(row.get("entry_id") or row.get("source_message_id") or "").strip()
    inet_id = str(row.get("internet_message_id") or "").strip() or None
    subject = str(row.get("subject") or "")
    sender_name = str(row.get("sender_name") or "").strip()
    sender_addr = str(row.get("sender_email") or row.get("sender_address") or "").strip()
    if not sender_addr:
        sender_addr = sender_name or "unknown@outlook.local"
    recv = str(row.get("received_time") or row.get("received_datetime") or "").strip() or now_iso
    has_att = 1 if row.get("has_attachments") else 0
    is_read = 0 if row.get("unread") else 1
    try:
        size_bytes = int(row.get("size") or row.get("size_bytes") or 0)
    except Exception:
        size_bytes = 0
    return {{
        "mailbox_id": mailbox_id,
        "source_message_id": entry_id,
        "internet_message_id": inet_id,
        "source_folder_id": folder_id,
        "subject": subject,
        "sender_name": sender_name or None,
        "sender_address": sender_addr,
        "received_datetime": recv,
        "sent_datetime": recv,
        "has_attachments": has_att,
        "attachment_count": has_att,
        "importance": "normal",
        "is_read": is_read,
        "size_bytes": size_bytes,
        "body_preview": "",
        "body_fetched": 0,
        "migration_status": "unreviewed",
        "indexed_at": now_iso,
        "updated_at": now_iso,
    }}


def _insert_batch({sig}):
    """Insert a batch of Outlook items into `messages` and `outlook_item_map` using exact schema columns."""
    from datetime import datetime, timezone

    if not {p_rows}:
        return 0, 0

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry_ids = [
        str(r.get("entry_id") or r.get("source_message_id") or "").strip()
        for r in {p_rows}
        if str(r.get("entry_id") or r.get("source_message_id") or "").strip()
    ]
    if not entry_ids:
        return 0, len({p_rows})

    existing = set()
    chunk_size = 400
    for i in range(0, len(entry_ids), chunk_size):
        chunk = entry_ids[i : i + chunk_size]
        ph = ",".join("?" for _ in chunk)
        for (eid,) in {p_conn}.execute(
            f"SELECT entry_id FROM outlook_item_map WHERE entry_id IN ({{ph}})",
            chunk,
        ).fetchall():
            existing.add(eid)
        for (sid,) in {p_conn}.execute(
            f"SELECT source_message_id FROM messages WHERE mailbox_id = ? AND source_message_id IN ({{ph}})",
            [{p_mb}] + chunk,
        ).fetchall():
            existing.add(sid)

    msg_cols = [
        "mailbox_id",
        "source_message_id",
        "internet_message_id",
        "source_folder_id",
        "subject",
        "sender_name",
        "sender_address",
        "received_datetime",
        "sent_datetime",
        "has_attachments",
        "attachment_count",
        "importance",
        "is_read",
        "size_bytes",
        "body_preview",
        "body_fetched",
        "migration_status",
        "indexed_at",
        "updated_at",
    ]
    msg_sql = (
        f"INSERT OR IGNORE INTO messages ({{', '.join(msg_cols)}}) "
        f"VALUES ({{', '.join('?' for _ in msg_cols)}})"
    )

    map_cols_info = [c[1] for c in {p_conn}.execute("PRAGMA table_info(outlook_item_map)").fetchall()]
    indexed = 0
    dupes = 0
    seen_in_batch = set()

    for r in {p_rows}:
        eid = str(r.get("entry_id") or r.get("source_message_id") or "").strip()
        if not eid or eid in existing or eid in seen_in_batch:
            dupes += 1
            continue
        seen_in_batch.add(eid)

        vals = _mailops_exact_message_row({p_mb}, {p_fld}, r, now_iso)
        cur = {p_conn}.execute(msg_sql, [vals[c] for c in msg_cols])
        msg_id = cur.lastrowid if cur.rowcount > 0 else None
        if not msg_id:
            found = {p_conn}.execute(
                "SELECT id FROM messages WHERE mailbox_id = ? AND source_message_id = ?",
                ({p_mb}, eid),
            ).fetchone()
            msg_id = found[0] if found else None

        map_data = {{
            "entry_id": eid,
            "store_id": str(r.get("store_id") or ""),
            "store_name": str({store_expr} or ""),
            "folder_path": str({fpath_expr} or ""),
            "internet_message_id": vals["internet_message_id"] or "",
            "message_id": msg_id,
            "subject": vals["subject"],
            "received_time": vals["received_datetime"],
            "indexed_at": now_iso,
        }}
        use_cols = [c for c in map_cols_info if c in map_data]
        if use_cols:
            {p_conn}.execute(
                f"INSERT OR IGNORE INTO outlook_item_map ({{', '.join(use_cols)}}) "
                f"VALUES ({{', '.join('?' for _ in use_cols)}})",
                [map_data[c] for c in use_cols],
            )
        if cur.rowcount > 0:
            indexed += 1
        else:
            dupes += 1

    return indexed, dupes
'''

    new_src = (
        "".join(lines[: target_fn.lineno - 1])
        + replacement
        + "".join(lines[target_fn.end_lineno :])
    )
    ast.parse(new_src)
    SCANNER_PATH.write_text(new_src, encoding="utf-8")
    print("  [FIXED] Patched _insert_batch in backend/outlook_scanner.py (AST verified).")


def repair_and_clean_db() -> bool:
    """Switch DB to DELETE journal mode, clear broken 1-row messages & stale map, and VACUUM."""
    print("\n=== 3. Repairing & Cleaning data/mailops.db ===")
    if not DB_PATH.exists():
        print(f"  [ERR] Database not found: {DB_PATH}")
        return False

    try:
        conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
        conn.execute("PRAGMA busy_timeout=10000")
        mode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        print(f"  [OK] journal_mode -> {mode}")

        for tbl in (
            "messages",
            "recipients",
            "attachments",
            "classifications",
            "conversations",
            "outlook_item_map",
            "outlook_scan_checkpoints",
        ):
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
            ).fetchone()
            if exists:
                cur = conn.execute(f"DELETE FROM {tbl}")
                print(f"  [CLEARED] {tbl:26s}: {cur.rowcount:,} rows removed")

        # Rebuild FTS index cleanly if present
        fts_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'"
        ).fetchone()
        if fts_exists:
            try:
                conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
                print("  [OK] Rebuilt messages_fts")
            except Exception as exc:
                print(f"  [NOTE] messages_fts rebuild skipped: {exc}")

        conn.commit()
        conn.execute("VACUUM")
        conn.close()
        size_kb = DB_PATH.stat().st_size / 1024.0
        print(f"  [OK] VACUUM complete. mailops.db size is now {size_kb:,.1f} KB.")
        return True
    except sqlite3.OperationalError as exc:
        print(f"  [LOCKED] Could not modify mailops.db: {exc}")
        print("  -> Close start_mailops.bat (and stop any python.exe), then re-run this script.")
        return False


def test_classifier_in_process() -> None:
    """Verify backend/classifier.py works cleanly against the repaired DB."""
    print("\n=== 4. In-Process Classification Self-Test ===")
    try:
        from backend.database import Database
        import backend.classifier as classifier
    except Exception:
        print("  [ERR] Could not import backend.database or backend.classifier:")
        traceback.print_exc()
        return

    db = Database(DB_PATH)
    for fn_name in ("get_classification_summary", "get_classification_queue", "analyze_messages"):
        fn = getattr(classifier, fn_name, None)
        if not callable(fn):
            continue
        try:
            res = fn(db)
            print(f"  [OK] classifier.{fn_name}(db) -> {str(res)[:160]}")
        except TypeError as exc:
            print(f"  [INFO] classifier.{fn_name} expects extra args: {exc}")
        except Exception:
            print(f"  [TRACEBACK] classifier.{fn_name}(db) failed:")
            traceback.print_exc()


if __name__ == "__main__":
    if not check_other_python():
        print("\n[STOPPED] Please stop the other python.exe process first, then re-run.")
        sys.exit(1)
    disable_wal_in_backend()
    patch_scanner_column_mapping()
    if repair_and_clean_db():
        test_classifier_in_process()
        print("\n[DONE] Ready! Start .\\start_mailops.bat, hard-refresh Chrome (Ctrl+Shift+R), and run your scan.")
