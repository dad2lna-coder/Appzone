r"""
MailOps Updater: Phase 8 (Read-Only Mailbox Inventory Scanner)
- Pure Python stdlib (Windows Embeddable Python 3.14 compatible)
- AST-verified writes + automatic backups to data/backups/pre_phase8_<timestamp>/
- Strictly Read-Only (GET-only Graph calls; zero write/delete operations)
- Supports 50,000+ messages with pagination, 429/503 backoff, SQLite checkpoints,
  incremental sync, duplicate detection, and Disconnected Demo Mode simulation.
"""

import ast
import datetime
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TS = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
BACKUP_DIR = ROOT / "data" / "backups" / f"pre_phase8_{TS}"


def backup_file(path: Path) -> None:
    if not path.exists():
        return
    rel = path.relative_to(ROOT)
    dest = BACKUP_DIR / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest)


def safe_write_python(path: Path, content: str) -> bool:
    try:
        ast.parse(content, filename=str(path))
    except SyntaxError as exc:
        print(f"[BLOCKED] Refusing to write {path.relative_to(ROOT)}: SyntaxError line {exc.lineno}: {exc.msg}")
        return False
    backup_file(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"[OK] Wrote {path.relative_to(ROOT)} (AST verified)")
    return True


MAILBOX_SCANNER_PY = r'''"""
MailOps Phase 8: Read-Only Mailbox Inventory Scanner.
- Paginated Microsoft Graph retrieval (GET-only, metadata-first $select)
- HTTP 429 / 503 Retry-After & exponential backoff
- Durable SQLite checkpointing for 50,000+ message inventories
- Incremental sync & internetMessageId / graph_id duplicate detection
- Full Disconnected Demo Mode simulation for safe end-to-end testing
"""

from __future__ import annotations

import datetime
import json
import random
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from backend import graph_client

ROOT_DIR = Path(__file__).resolve().parent.parent
DB_PATH = ROOT_DIR / "data" / "mailops.db"

_SCAN_LOCK = threading.Lock()
_STOP_EVENT = threading.Event()
_SCAN_THREAD: threading.Thread | None = None

_STATE: dict[str, Any] = {
    "status": "idle",  # idle | running | paused | completed | error
    "mode": "demo",
    "sync_type": "incremental",
    "target_mailbox": "",
    "started_at": None,
    "finished_at": None,
    "folders_scanned": 0,
    "messages_fetched": 0,
    "messages_inserted": 0,
    "duplicates_skipped": 0,
    "pages_fetched": 0,
    "throttle_retries": 0,
    "max_messages": 500,
    "current_folder": "",
    "last_error": "",
    "checkpoint_saved_at": None,
}

GRAPH_SELECT_FIELDS = (
    "id,internetMessageId,conversationId,subject,from,toRecipients,"
    "receivedDateTime,hasAttachments,importance,isRead,parentFolderId,bodyPreview"
)


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _ensure_checkpoint_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scan_checkpoints (
            mailbox TEXT PRIMARY KEY,
            last_folder_id TEXT,
            next_link TEXT,
            last_received_at TEXT,
            messages_scanned INTEGER DEFAULT 0,
            updated_at TEXT
        )
        """
    )
    conn.commit()


def _get_checkpoint(conn: sqlite3.Connection, mailbox: str) -> dict[str, Any] | None:
    _ensure_checkpoint_table(conn)
    row = conn.execute(
        "SELECT mailbox, last_folder_id, next_link, last_received_at, messages_scanned, updated_at "
        "FROM scan_checkpoints WHERE mailbox = ?",
        (mailbox,),
    ).fetchone()
    if not row:
        return None
    return {
        "mailbox": row[0],
        "last_folder_id": row[1],
        "next_link": row[2],
        "last_received_at": row[3],
        "messages_scanned": row[4],
        "updated_at": row[5],
    }


def _save_checkpoint(
    conn: sqlite3.Connection,
    mailbox: str,
    last_folder_id: str,
    next_link: str,
    last_received_at: str,
    messages_scanned: int,
) -> None:
    _ensure_checkpoint_table(conn)
    now = _utc_now()
    conn.execute(
        """
        INSERT INTO scan_checkpoints (mailbox, last_folder_id, next_link, last_received_at, messages_scanned, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(mailbox) DO UPDATE SET
            last_folder_id = excluded.last_folder_id,
            next_link = excluded.next_link,
            last_received_at = CASE
                WHEN excluded.last_received_at > COALESCE(scan_checkpoints.last_received_at, '')
                THEN excluded.last_received_at
                ELSE scan_checkpoints.last_received_at
            END,
            messages_scanned = excluded.messages_scanned,
            updated_at = excluded.updated_at
        """,
        (mailbox, last_folder_id, next_link, last_received_at, messages_scanned, now),
    )
    conn.commit()
    with _SCAN_LOCK:
        _STATE["checkpoint_saved_at"] = now


def _get_in_memory_token() -> str | None:
    with graph_client._TOKEN_LOCK:
        tok = graph_client._TOKEN_STATE.get("access_token")
        exp = float(graph_client._TOKEN_STATE.get("expires_at", 0.0))
        if tok and time.time() < exp:
            return tok
    return None


def _graph_get_with_backoff(url: str, token: str, max_retries: int = 5) -> tuple[int, dict[str, Any]]:
    backoff = 2.0
    for attempt in range(max_retries + 1):
        if _STOP_EVENT.is_set():
            return 0, {"error": {"message": "Scan paused by operator"}}
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Prefer": 'outlook.body-content-type="text"',
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            code = exc.code
            if code in (429, 503, 504) and attempt < max_retries:
                retry_after = exc.headers.get("Retry-After")
                wait_s = float(retry_after) if (retry_after and retry_after.isdigit()) else backoff
                wait_s = min(max(wait_s, 1.0), 60.0)
                with _SCAN_LOCK:
                    _STATE["throttle_retries"] += 1
                time.sleep(wait_s)
                backoff = min(backoff * 2.0, 60.0)
                continue
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return code, json.loads(raw)
            except Exception:
                return code, {"error": {"code": str(code), "message": raw}}
        except Exception as exc:
            if attempt < max_retries:
                time.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
                continue
            return 0, {"error": {"code": "network_error", "message": str(exc)}}
    return 0, {"error": {"code": "retry_exhausted", "message": "Max retries exceeded"}}


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    try:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    except Exception:
        return []


def _upsert_mailbox_and_folder(conn: sqlite3.Connection, mailbox: str, folder_name: str, folder_graph_id: str) -> tuple[Any, Any]:
    mb_id = None
    mb_cols = _table_columns(conn, "mailboxes")
    if mb_cols:
        email_col = next((c for c in ("email", "email_address", "upn", "address", "name") if c in mb_cols), None)
        if email_col:
            row = conn.execute(f"SELECT id FROM mailboxes WHERE {email_col} = ? LIMIT 1", (mailbox,)).fetchone()
            if row:
                mb_id = row[0]
            else:
                data: dict[str, Any] = {email_col: mailbox}
                for c in mb_cols:
                    if c == "display_name":
                        data[c] = mailbox
                    elif c in ("mailbox_type", "type"):
                        data[c] = "shared"
                    elif c in ("created_at", "updated_at"):
                        data[c] = _utc_now()
                cols = ", ".join(data.keys())
                qs = ", ".join("?" for _ in data)
                cur = conn.execute(f"INSERT INTO mailboxes ({cols}) VALUES ({qs})", tuple(data.values()))
                mb_id = cur.lastrowid

    folder_id = None
    f_cols = _table_columns(conn, "folders")
    if f_cols:
        g_col = next((c for c in ("graph_id", "graph_folder_id", "external_id") if c in f_cols), None)
        n_col = next((c for c in ("display_name", "name", "folder_name") if c in f_cols), None)
        if g_col:
            row = conn.execute(f"SELECT id FROM folders WHERE {g_col} = ? LIMIT 1", (folder_graph_id,)).fetchone()
            if row:
                folder_id = row[0]
        if folder_id is None and n_col:
            row = conn.execute(f"SELECT id FROM folders WHERE {n_col} = ? LIMIT 1", (folder_name,)).fetchone()
            if row:
                folder_id = row[0]
        if folder_id is None:
            fdata: dict[str, Any] = {}
            if n_col:
                fdata[n_col] = folder_name
            if g_col:
                fdata[g_col] = folder_graph_id
            if "mailbox_id" in f_cols and mb_id is not None:
                fdata["mailbox_id"] = mb_id
            if "path" in f_cols:
                fdata["path"] = f"/{folder_name}"
            if "created_at" in f_cols:
                fdata["created_at"] = _utc_now()
            if fdata:
                cols = ", ".join(fdata.keys())
                qs = ", ".join("?" for _ in fdata)
                cur = conn.execute(f"INSERT INTO folders ({cols}) VALUES ({qs})", tuple(fdata.values()))
                folder_id = cur.lastrowid

    return mb_id, folder_id


def _insert_message_if_new(
    conn: sqlite3.Connection,
    msg: dict[str, Any],
    mb_id: Any,
    folder_id: Any,
    folder_name: str,
) -> bool:
    m_cols = _table_columns(conn, "messages")
    if not m_cols:
        return False

    graph_id = msg.get("id") or ""
    inet_id = msg.get("internetMessageId") or ""

    # Duplicate detection via internetMessageId or Graph ID
    for col, val in (
        ("internet_message_id", inet_id),
        ("graph_id", graph_id),
        ("graph_message_id", graph_id),
        ("external_id", graph_id),
    ):
        if col in m_cols and val:
            exists = conn.execute(f"SELECT 1 FROM messages WHERE {col} = ? LIMIT 1", (val,)).fetchone()
            if exists:
                return False

    sender_obj = (msg.get("from") or {}).get("emailAddress") or {}
    sender_email = sender_obj.get("address") or ""
    sender_name = sender_obj.get("name") or sender_email
    sender_domain = sender_email.split("@")[-1].lower() if "@" in sender_email else ""
    received = msg.get("receivedDateTime") or _utc_now()
    subject = msg.get("subject") or "(No Subject)"
    preview = msg.get("bodyPreview") or ""

    row: dict[str, Any] = {}
    mapping = {
        "mailbox_id": mb_id,
        "folder_id": folder_id,
        "folder_name": folder_name,
        "graph_id": graph_id,
        "graph_message_id": graph_id,
        "external_id": graph_id,
        "internet_message_id": inet_id,
        "conversation_id": msg.get("conversationId") or "",
        "subject": subject,
        "sender_email": sender_email,
        "sender_address": sender_email,
        "from_email": sender_email,
        "sender_name": sender_name,
        "from_name": sender_name,
        "sender_domain": sender_domain,
        "received_at": received,
        "received_date": received,
        "received_datetime": received,
        "body_preview": preview,
        "snippet": preview,
        "has_attachments": 1 if msg.get("hasAttachments") else 0,
        "is_read": 1 if msg.get("isRead") else 0,
        "importance": msg.get("importance") or "normal",
        "created_at": _utc_now(),
        "updated_at": _utc_now(),
    }
    for col in m_cols:
        if col in mapping and mapping[col] is not None:
            row[col] = mapping[col]

    if not row:
        return False

    cols = ", ".join(row.keys())
    qs = ", ".join("?" for _ in row)
    try:
        conn.execute(f"INSERT INTO messages ({cols}) VALUES ({qs})", tuple(row.values()))
        return True
    except sqlite3.IntegrityError:
        return False


def _run_demo_scan(mailbox: str, max_messages: int, sync_type: str) -> None:
    conn = sqlite3.connect(str(DB_PATH))
    try:
        mb_id, folder_id = _upsert_mailbox_and_folder(conn, mailbox, "Inbox (Scanned)", "demo-inbox-001")
        total = min(max_messages, 120)
        with _SCAN_LOCK:
            _STATE["folders_scanned"] = 1
            _STATE["current_folder"] = "Inbox (Scanned)"

        senders = [
            ("billing@vendor-alpha.com", "Vendor Alpha Billing"),
            ("alerts@security-ops.local", "Security Operations"),
            ("hr-updates@contoso.local", "Contoso HR"),
            ("projects@partner-beta.com", "Partner Beta PMO"),
        ]
        batch_size = 20
        for idx in range(total):
            if _STOP_EVENT.is_set():
                with _SCAN_LOCK:
                    _STATE["status"] = "paused"
                _save_checkpoint(conn, mailbox, "demo-inbox-001", f"demo://page/{idx}", _utc_now(), idx)
                return

            email, name = senders[idx % len(senders)]
            ts_str = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=idx * 7)).isoformat()
            # Intentionally create ~15% duplicate IDs in incremental mode to demonstrate dedupe
            msg_num = idx if (sync_type == "full" or idx % 7 != 0) else max(0, idx - 1)
            fake_msg = {
                "id": f"demo-scan-{msg_num}",
                "internetMessageId": f"<demo-scan-{msg_num}@mailops.local>",
                "conversationId": f"demo-conv-{msg_num // 3}",
                "subject": f"[Phase 8 Inventory Test #{msg_num}] Operational Update",
                "from": {"emailAddress": {"address": email, "name": name}},
                "receivedDateTime": ts_str,
                "hasAttachments": (idx % 4 == 0),
                "isRead": (idx % 2 == 0),
                "importance": "normal",
                "bodyPreview": "Read-only metadata inventory record generated in Disconnected Demo Mode.",
            }
            inserted = _insert_message_if_new(conn, fake_msg, mb_id, folder_id, "Inbox (Scanned)")
            with _SCAN_LOCK:
                _STATE["messages_fetched"] += 1
                if inserted:
                    _STATE["messages_inserted"] += 1
                else:
                    _STATE["duplicates_skipped"] += 1
                if (idx + 1) % batch_size == 0 or idx + 1 == total:
                    _STATE["pages_fetched"] += 1

            if (idx + 1) % batch_size == 0:
                conn.commit()
                _save_checkpoint(conn, mailbox, "demo-inbox-001", f"demo://page/{idx + 1}", ts_str, idx + 1)
                time.sleep(0.15)

        conn.commit()
        _save_checkpoint(conn, mailbox, "demo-inbox-001", "", _utc_now(), total)
        graph_client.log_audit_event("mailbox_scan_completed", f"mode=demo fetched={total}")
        with _SCAN_LOCK:
            _STATE["status"] = "completed"
            _STATE["finished_at"] = _utc_now()
    except Exception as exc:
        with _SCAN_LOCK:
            _STATE["status"] = "error"
            _STATE["last_error"] = str(exc)
    finally:
        conn.close()


def _run_live_scan(mailbox: str, max_messages: int, sync_type: str) -> None:
    token = _get_in_memory_token()
    if not token:
        with _SCAN_LOCK:
            _STATE["status"] = "error"
            _STATE["last_error"] = "No active in-memory Graph token. Sign in via Device Code first."
        return

    conn = sqlite3.connect(str(DB_PATH))
    try:
        cp = _get_checkpoint(conn, mailbox)
        since_filter = ""
        if sync_type == "incremental" and cp and cp.get("last_received_at"):
            since_filter = f"&$filter=receivedDateTime ge {urllib.parse.quote(cp['last_received_at'])}"

        folders_url = (
            f"https://graph.microsoft.com/v1.0/users/{urllib.parse.quote(mailbox)}/mailFolders"
            "?$top=50&$select=id,displayName,totalItemCount"
        )
        code, fdata = _graph_get_with_backoff(folders_url, token)
        if code != 200:
            err = fdata.get("error", {}).get("message", f"HTTP {code}")
            with _SCAN_LOCK:
                _STATE["status"] = "error"
                _STATE["last_error"] = f"Folder list failed: {err}"
            return

        folders = fdata.get("value", [])
        fetched_total = 0

        for folder in folders:
            if _STOP_EVENT.is_set() or fetched_total >= max_messages:
                break
            f_id = folder.get("id", "")
            f_name = folder.get("displayName", "Unknown")
            mb_id, local_folder_id = _upsert_mailbox_and_folder(conn, mailbox, f_name, f_id)
            with _SCAN_LOCK:
                _STATE["folders_scanned"] += 1
                _STATE["current_folder"] = f_name

            next_url = (
                f"https://graph.microsoft.com/v1.0/users/{urllib.parse.quote(mailbox)}"
                f"/mailFolders/{urllib.parse.quote(f_id)}/messages"
                f"?$top=100&$orderby=receivedDateTime desc&$select={GRAPH_SELECT_FIELDS}{since_filter}"
            )

            while next_url and fetched_total < max_messages:
                if _STOP_EVENT.is_set():
                    _save_checkpoint(conn, mailbox, f_id, next_url, _utc_now(), fetched_total)
                    with _SCAN_LOCK:
                        _STATE["status"] = "paused"
                    return

                mcode, mdata = _graph_get_with_backoff(next_url, token)
                if mcode != 200:
                    err = mdata.get("error", {}).get("message", f"HTTP {mcode}")
                    _save_checkpoint(conn, mailbox, f_id, next_url, _utc_now(), fetched_total)
                    with _SCAN_LOCK:
                        _STATE["status"] = "error"
                        _STATE["last_error"] = f"Messages fetch failed ({f_name}): {err}"
                    return

                items = mdata.get("value", [])
                latest_ts = ""
                for msg in items:
                    if fetched_total >= max_messages:
                        break
                    inserted = _insert_message_if_new(conn, msg, mb_id, local_folder_id, f_name)
                    fetched_total += 1
                    ts_val = msg.get("receivedDateTime") or ""
                    if ts_val > latest_ts:
                        latest_ts = ts_val
                    with _SCAN_LOCK:
                        _STATE["messages_fetched"] += 1
                        if inserted:
                            _STATE["messages_inserted"] += 1
                        else:
                            _STATE["duplicates_skipped"] += 1

                conn.commit()
                next_url = mdata.get("@odata.nextLink", "")
                with _SCAN_LOCK:
                    _STATE["pages_fetched"] += 1
                _save_checkpoint(conn, mailbox, f_id, next_url, latest_ts or _utc_now(), fetched_total)

        graph_client.log_audit_event("mailbox_scan_completed", f"mode=live mailbox={mailbox} fetched={fetched_total}")
        with _SCAN_LOCK:
            _STATE["status"] = "completed"
            _STATE["finished_at"] = _utc_now()
    except Exception as exc:
        with _SCAN_LOCK:
            _STATE["status"] = "error"
            _STATE["last_error"] = str(exc)
    finally:
        conn.close()


def get_status() -> dict[str, Any]:
    cfg = graph_client.load_config()
    mailbox = (cfg.get("shared_mailbox") or cfg.get("source_mailbox") or "shared-ops@contoso.local").strip()
    cp = None
    if DB_PATH.exists():
        try:
            conn = sqlite3.connect(str(DB_PATH))
            cp = _get_checkpoint(conn, mailbox)
            conn.close()
        except Exception:
            cp = None
    with _SCAN_LOCK:
        snap = dict(_STATE)
    snap["configured_mailbox"] = mailbox
    snap["demo_mode"] = bool(cfg.get("demo_mode", True))
    snap["checkpoint"] = cp
    return snap


def start_scan(payload: dict[str, Any]) -> dict[str, Any]:
    global _SCAN_THREAD
    with _SCAN_LOCK:
        if _STATE["status"] == "running":
            return {"ok": False, "error": "A mailbox scan is already running.", "state": dict(_STATE)}

    cfg = graph_client.load_config()
    demo_mode = bool(cfg.get("demo_mode", True))
    mailbox = (payload.get("mailbox") or cfg.get("shared_mailbox") or cfg.get("source_mailbox") or "").strip()
    if not mailbox:
        if demo_mode:
            mailbox = "shared-ops@contoso.local"
        else:
            return {"ok": False, "error": "Configure a Source or Shared Mailbox in Settings first."}

    max_messages = int(payload.get("max_messages") or 500)
    max_messages = max(10, min(max_messages, 250000))
    sync_type = "full" if payload.get("sync_type") == "full" else "incremental"

    _STOP_EVENT.clear()
    with _SCAN_LOCK:
        _STATE.update({
            "status": "running",
            "mode": "demo" if demo_mode else "live",
            "sync_type": sync_type,
            "target_mailbox": mailbox,
            "started_at": _utc_now(),
            "finished_at": None,
            "folders_scanned": 0,
            "messages_fetched": 0,
            "messages_inserted": 0,
            "duplicates_skipped": 0,
            "pages_fetched": 0,
            "throttle_retries": 0,
            "max_messages": max_messages,
            "current_folder": "Initializing...",
            "last_error": "",
        })

    target_fn = _run_demo_scan if demo_mode else _run_live_scan
    _SCAN_THREAD = threading.Thread(
        target=target_fn,
        args=(mailbox, max_messages, sync_type),
        daemon=True,
        name="MailOpsScanner",
    )
    _SCAN_THREAD.start()
    graph_client.log_audit_event("mailbox_scan_started", f"mode={_STATE['mode']} mailbox={mailbox} max={max_messages}")
    return {"ok": True, "state": get_status()}


def pause_scan() -> dict[str, Any]:
    _STOP_EVENT.set()
    return {"ok": True, "message": "Pause requested; checkpoint will be saved after current page.", "state": get_status()}


def reset_checkpoint() -> dict[str, Any]:
    cfg = graph_client.load_config()
    mailbox = (cfg.get("shared_mailbox") or cfg.get("source_mailbox") or "shared-ops@contoso.local").strip()
    if DB_PATH.exists():
        conn = sqlite3.connect(str(DB_PATH))
        _ensure_checkpoint_table(conn)
        conn.execute("DELETE FROM scan_checkpoints WHERE mailbox = ?", (mailbox,))
        conn.commit()
        conn.close()
    graph_client.log_audit_event("mailbox_scan_checkpoint_reset", f"mailbox={mailbox}")
    return {"ok": True, "state": get_status()}


def handle_api_get(path: str) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    if clean == "/api/v1/scanner/status":
        return 200, get_status()
    return None


def handle_api_post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    if clean == "/api/v1/scanner/start":
        return 200, start_scan(payload)
    if clean == "/api/v1/scanner/pause":
        return 200, pause_scan()
    if clean == "/api/v1/scanner/reset-checkpoint":
        return 200, reset_checkpoint()
    return None
'''


SCANNER_JS = r'''// MailOps Phase 8: Read-Only Mailbox Inventory Scanner UI (Vanilla ES Module)

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

const fmt = (n) => Number(n ?? 0).toLocaleString();

let _pollTimer = null;

export async function renderScannerPanel(container) {
  const root = typeof container === "string" ? document.querySelector(container) : container;
  if (!root) return;

  if (_pollTimer) {
    clearInterval(_pollTimer);
    _pollTimer = null;
  }

  root.innerHTML = `
    <div class="card" style="padding:18px;">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
        <div>
          <h3 style="margin:0 0 4px 0;">4. Read-Only Mailbox Inventory Scanner (Phase 8)</h3>
          <p style="margin:0;font-size:13px;opacity:0.8;">
            Paginated metadata-only retrieval with HTTP 429 backoff, SQLite checkpoints, and duplicate detection.
          </p>
        </div>
        <span id="scan-status-badge" style="padding:4px 10px;border-radius:999px;background:#e2e8f0;font-size:12px;font-weight:600;">
          IDLE
        </span>
      </div>

      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px;margin-top:14px;">
        <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">
          <span>Sync Mode</span>
          <select id="scan-sync-type">
            <option value="incremental">Incremental (resume from checkpoint)</option>
            <option value="full">Full Read-Only Inventory</option>
          </select>
        </label>
        <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">
          <span>Safety Message Cap (per run)</span>
          <select id="scan-max-msgs">
            <option value="100">100 (Quick Smoke Test)</option>
            <option value="500" selected>500 (Initial Validation)</option>
            <option value="5000">5,000 (Medium Batch)</option>
            <option value="50000">50,000 (Full Scale)</option>
            <option value="100000">100,000 (Enterprise Scale)</option>
          </select>
        </label>
      </div>

      <div style="display:flex;flex-wrap:wrap;gap:10px;margin-top:12px;">
        <button id="btn-scan-start" class="btn btn-primary">Start Read-Only Scan</button>
        <button id="btn-scan-pause" class="btn">Pause &amp; Save Checkpoint</button>
        <button id="btn-scan-reset" class="btn">Reset Checkpoint</button>
      </div>

      <div id="scan-metrics" style="margin-top:14px;font-size:13px;"></div>
    </div>
  `;

  async function refresh() {
    try {
      const s = await apiJson("/api/v1/scanner/status");
      const badge = root.querySelector("#scan-status-badge");
      const metrics = root.querySelector("#scan-metrics");
      if (!badge || !metrics) return;

      badge.textContent = String(s.status || "idle").toUpperCase();
      badge.style.background =
        s.status === "running" ? "#dbeafe" :
        s.status === "completed" ? "#dcfce7" :
        s.status === "error" ? "#fee2e2" : "#e2e8f0";
      badge.style.color =
        s.status === "running" ? "#1d4ed8" :
        s.status === "completed" ? "#15803d" :
        s.status === "error" ? "#b91c1c" : "#334155";

      const pct = s.max_messages ? Math.min(100, Math.round((Number(s.messages_fetched || 0) / Number(s.max_messages)) * 100)) : 0;
      const cp = s.checkpoint;

      metrics.innerHTML = `
        <div style="background:#e2e8f0;height:8px;border-radius:999px;overflow:hidden;margin-bottom:10px;">
          <div style="width:${pct}%;height:100%;background:#102746;transition:width 0.3s;"></div>
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;">
          <div><strong>Mode:</strong> ${esc(s.demo_mode ? "Demo" : "Live Graph")}</div>
          <div><strong>Mailbox:</strong> ${esc(s.target_mailbox || s.configured_mailbox)}</div>
          <div><strong>Folder:</strong> ${esc(s.current_folder || "-")}</div>
          <div><strong>Fetched:</strong> ${fmt(s.messages_fetched)} / ${fmt(s.max_messages)}</div>
          <div><strong>Inserted:</strong> ${fmt(s.messages_inserted)}</div>
          <div><strong>Duplicates Skipped:</strong> ${fmt(s.duplicates_skipped)}</div>
          <div><strong>Pages:</strong> ${fmt(s.pages_fetched)}</div>
          <div><strong>429 Backoffs:</strong> ${fmt(s.throttle_retries)}</div>
        </div>
        ${cp ? `<p style="margin:8px 0 0 0;font-size:12px;opacity:0.8;">Last Checkpoint: ${esc(cp.updated_at)} (${fmt(cp.messages_scanned)} msgs)</p>` : ""}
        ${s.last_error ? `<p style="margin:8px 0 0 0;color:#b91c1c;"><strong>Error:</strong> ${esc(s.last_error)}</p>` : ""}
      `;

      if (s.status !== "running" && _pollTimer) {
        clearInterval(_pollTimer);
        _pollTimer = null;
      }
    } catch (err) {
      const metrics = root.querySelector("#scan-metrics");
      if (metrics) metrics.innerHTML = `<p style="color:#b91c1c;">Status error: ${esc(err.message)}</p>`;
    }
  }

  root.querySelector("#btn-scan-start").addEventListener("click", async () => {
    const sync_type = root.querySelector("#scan-sync-type").value;
    const max_messages = Number(root.querySelector("#scan-max-msgs").value || 500);
    const res = await apiJson("/api/v1/scanner/start", {
      method: "POST",
      body: JSON.stringify({ sync_type, max_messages }),
    });
    if (!res.ok) {
      root.querySelector("#scan-metrics").innerHTML = `<p style="color:#b91c1c;">${esc(res.error)}</p>`;
      return;
    }
    await refresh();
    if (!_pollTimer) _pollTimer = setInterval(refresh, 1000);
  });

  root.querySelector("#btn-scan-pause").addEventListener("click", async () => {
    await apiJson("/api/v1/scanner/pause", { method: "POST", body: "{}" });
    await refresh();
  });

  root.querySelector("#btn-scan-reset").addEventListener("click", async () => {
    await apiJson("/api/v1/scanner/reset-checkpoint", { method: "POST", body: "{}" });
    await refresh();
  });

  await refresh();
}

export default { renderScannerPanel };
'''


def wire_main_py() -> None:
    main_path = ROOT / "backend" / "main.py"
    if not main_path.exists():
        print("[SKIP] backend/main.py not found")
        return

    src = main_path.read_text(encoding="utf-8")
    if "_mailbox_scanner.handle_api_get" in src:
        print("[INFO] backend/main.py already wired for Phase 8 scanner routes")
        return

    tree = ast.parse(src, filename="backend/main.py")
    do_get_node = next((n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "do_GET"), None)
    do_post_node = next((n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "do_POST"), None)
    if not do_get_node or not do_post_node:
        print("[WARN] Could not locate do_GET/do_POST in backend/main.py; left untouched.")
        return

    lines = src.splitlines(keepends=True)
    import_line_idx = 0
    for n in tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            import_line_idx = n.end_lineno
        elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            import_line_idx = max(import_line_idx, n.end_lineno)

    def _indent(fn: ast.FunctionDef) -> tuple[int, str]:
        idx = fn.body[0].lineno - 1
        raw = lines[idx]
        return idx, raw[: len(raw) - len(raw.lstrip(" \t"))]

    get_idx, get_ind = _indent(do_get_node)
    post_idx, post_ind = _indent(do_post_node)

    get_hook = (
        f"{get_ind}_p8_res = _mailbox_scanner.handle_api_get(self.path)\n"
        f"{get_ind}if _p8_res is not None:\n"
        f"{get_ind}    _body = json.dumps(_p8_res[1]).encode('utf-8')\n"
        f"{get_ind}    self.send_response(_p8_res[0])\n"
        f"{get_ind}    self.send_header('Content-Type', 'application/json; charset=utf-8')\n"
        f"{get_ind}    self.send_header('Content-Length', str(len(_body)))\n"
        f"{get_ind}    self.end_headers()\n"
        f"{get_ind}    self.wfile.write(_body)\n"
        f"{get_ind}    return\n"
    )

    post_hook = (
        f"{post_ind}if self.path.split('?', 1)[0].rstrip('/') in ("
        f"'/api/v1/scanner/start', '/api/v1/scanner/pause', '/api/v1/scanner/reset-checkpoint'):\n"
        f"{post_ind}    _clen = int(self.headers.get('Content-Length', '0') or 0)\n"
        f"{post_ind}    _raw = self.rfile.read(_clen).decode('utf-8') if _clen > 0 else '{{}}'\n"
        f"{post_ind}    _payload = json.loads(_raw) if _raw.strip() else {{}}\n"
        f"{post_ind}    _p8_res = _mailbox_scanner.handle_api_post(self.path, _payload)\n"
        f"{post_ind}    _body = json.dumps(_p8_res[1]).encode('utf-8')\n"
        f"{post_ind}    self.send_response(_p8_res[0])\n"
        f"{post_ind}    self.send_header('Content-Type', 'application/json; charset=utf-8')\n"
        f"{post_ind}    self.send_header('Content-Length', str(len(_body)))\n"
        f"{post_ind}    self.end_headers()\n"
        f"{post_ind}    self.wfile.write(_body)\n"
        f"{post_ind}    return\n"
    )

    import_stmt = "from backend import mailbox_scanner as _mailbox_scanner\n"
    for idx, text in sorted([(get_idx, get_hook), (post_idx, post_hook), (import_line_idx, import_stmt)], key=lambda x: x[0], reverse=True):
        lines.insert(idx, text)

    safe_write_python(main_path, "".join(lines))


def mount_scanner_in_settings_js() -> None:
    settings_path = ROOT / "js" / "settings.js"
    if not settings_path.exists():
        print("[SKIP] js/settings.js not found")
        return

    src = settings_path.read_text(encoding="utf-8")
    if "renderScannerPanel" in src:
        print("[INFO] js/settings.js already mounts the Phase 8 Scanner panel")
        return

    backup_file(settings_path)
    src = 'import { renderScannerPanel } from "./scanner.js";\n' + src

    mount_html = '<div id="phase8-scanner-mount"></div>\n    </div>\n  `;'
    if '    </div>\n  `;' in src:
        src = src.replace('    </div>\n  `;', mount_html, 1)

    hook_target = 'root.querySelector("#btn-create-backup")'
    if hook_target in src:
        src = src.replace(
            hook_target,
            'renderScannerPanel(root.querySelector("#phase8-scanner-mount"));\n\n  ' + hook_target,
            1,
        )

    settings_path.write_text(src, encoding="utf-8")
    print("[OK] Mounted Phase 8 Scanner panel inside js/settings.js")


def main() -> None:
    print("=== MailOps Updater: Phase 8 (Read-Only Mailbox Inventory Scanner) ===")
    safe_write_python(ROOT / "backend" / "mailbox_scanner.py", MAILBOX_SCANNER_PY)

    scanner_js_path = ROOT / "js" / "scanner.js"
    backup_file(scanner_js_path)
    scanner_js_path.parent.mkdir(parents=True, exist_ok=True)
    scanner_js_path.write_text(SCANNER_JS, encoding="utf-8")
    print("[OK] Wrote js/scanner.js")

    wire_main_py()
    mount_scanner_in_settings_js()
    print("\n[DONE] Restart MailOps with .\\start_mailops.bat and open Settings to test the Phase 8 Scanner.")


if __name__ == "__main__":
    main()
