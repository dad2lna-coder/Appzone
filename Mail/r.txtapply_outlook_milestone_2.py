r"""
MailOps Outlook Milestone 2 Updater (High-Speed Read-Only MAPI Table Scanner)

- Streams metadata-only batches from Classic Outlook via MAPI GetTable()
  (zero message body or attachment downloads; constant low RAM for 50,000+ items).
- Persists directly into MailOps SQLite (mailboxes, folders, messages) plus
  outlook_scan_checkpoints and outlook_item_map for incremental sync, resume,
  and duplicate detection.
- Strictly read-only: never moves, modifies, or deletes live Outlook items.
- Never falls back to Microsoft Graph.
- AST-verified writes with automatic backups to data/backups/pre_outlook_m2_<ts>/.
"""

import ast
import datetime
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TS = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
BACKUP_DIR = ROOT / "data" / "backups" / f"pre_outlook_m2_{TS}"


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
        print(f"[BLOCKED] SyntaxError in {path.relative_to(ROOT)} line {exc.lineno}: {exc.msg}")
        return False
    backup_file(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"[OK] Wrote {path.relative_to(ROOT)} (AST verified)")
    return True


OUTLOOK_SCANNER_PY = r'''"""
MailOps Classic Outlook Read-Only Inventory Scanner (Milestone 2).
Uses PowerShell STA COM + MAPI GetTable() streaming batches into SQLite.
Read-only only. Zero body/attachment downloads. No Graph fallback.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DB_PATH = DATA_DIR / "mailops.db"
CONFIG_PATH = DATA_DIR / "config.json"

DEFAULT_EXCLUDE_FOLDERS = [
    "Deleted Items",
    "Junk Email",
    "Sync Issues",
    "Conflicts",
    "Local Failures",
    "Server Failures",
    "Outbox",
    "Drafts",
    "Calendar",
    "Contacts",
    "Tasks",
    "Notes",
    "Journal",
    "RSS Feeds",
    "Conversation History",
    "Suggested Contacts",
    "Quick Step Settings",
    "Yammer Root",
    "ExternalContacts",
    "Files",
    "PersonMetadata",
    "Recipient Cache",
]

_LOCK = threading.Lock()
_STOP_EVENT = threading.Event()
_WORKER: threading.Thread | None = None
_ACTIVE_PROC: subprocess.Popen | None = None

_STATE: dict[str, Any] = {
    "status": "idle",
    "store_name": "",
    "sync_mode": "incremental",
    "max_messages": 500,
    "started_at": None,
    "finished_at": None,
    "current_folder": "",
    "folders_discovered": 0,
    "folders_completed": 0,
    "messages_scanned": 0,
    "messages_inserted": 0,
    "duplicates_skipped": 0,
    "errors": 0,
    "rate_per_sec": 0.0,
    "last_message": "Ready for read-only Outlook inventory scan.",
}


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS outlook_scan_checkpoints (
            store_name TEXT NOT NULL,
            folder_entry_id TEXT NOT NULL,
            folder_path TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            items_total INTEGER NOT NULL DEFAULT 0,
            items_scanned INTEGER NOT NULL DEFAULT 0,
            last_received_time TEXT DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (store_name, folder_entry_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS outlook_item_map (
            outlook_entry_id TEXT PRIMARY KEY,
            store_name TEXT NOT NULL,
            store_id TEXT DEFAULT '',
            folder_entry_id TEXT NOT NULL,
            folder_path TEXT NOT NULL,
            internet_message_id TEXT DEFAULT '',
            message_id INTEGER,
            received_time TEXT DEFAULT '',
            size_bytes INTEGER DEFAULT 0,
            indexed_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_outlook_map_inet ON outlook_item_map(internet_message_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_outlook_map_store ON outlook_item_map(store_name, folder_entry_id)"
    )
    conn.commit()


def _table_cols(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {r[1] for r in rows}
    except Exception:
        return set()


def _log_audit(conn: sqlite3.Connection, action: str, details: str) -> None:
    cols = _table_cols(conn, "audit_events")
    if not cols:
        return
    now = _now_iso()
    row: dict[str, Any] = {}
    for col in cols:
        cl = col.lower()
        if cl in ("event_type", "action", "event_name"):
            row[col] = action
        elif cl in ("details", "detail", "message", "description", "payload", "metadata_json"):
            row[col] = details
        elif cl in ("actor", "user", "created_by"):
            row[col] = "outlook_scanner"
        elif cl in ("created_at", "timestamp", "occurred_at"):
            row[col] = now
        elif cl in ("severity", "level"):
            row[col] = "info"
    if row:
        try:
            k = ", ".join(row.keys())
            q = ", ".join("?" for _ in row)
            conn.execute(f"INSERT INTO audit_events ({k}) VALUES ({q})", tuple(row.values()))
        except Exception:
            pass


def _ensure_mailbox_row(conn: sqlite3.Connection, store_name: str, store_id: str) -> int | None:
    cols = _table_cols(conn, "mailboxes")
    if not cols:
        return None
    name_col = "display_name" if "display_name" in cols else ("name" if "name" in cols else None)
    addr_col = "email_address" if "email_address" in cols else ("address" if "address" in cols else ("upn" if "upn" in cols else None))

    if name_col:
        r = conn.execute(f"SELECT id FROM mailboxes WHERE {name_col} = ? LIMIT 1", (store_name,)).fetchone()
        if r:
            return int(r[0])
    if addr_col:
        r = conn.execute(f"SELECT id FROM mailboxes WHERE {addr_col} = ? LIMIT 1", (store_name,)).fetchone()
        if r:
            return int(r[0])

    now = _now_iso()
    row: dict[str, Any] = {}
    if name_col:
        row[name_col] = store_name
    if addr_col:
        row[addr_col] = store_name if "@" in store_name else f"{store_name.lower().replace(' ', '.')}@outlook.local"
    if "mailbox_type" in cols:
        row["mailbox_type"] = "shared" if "scheduling" in store_name.lower() else "user"
    if "role" in cols:
        row["role"] = "source"
    if "external_id" in cols:
        row["external_id"] = store_id or store_name
    if "graph_id" in cols:
        row["graph_id"] = store_id or store_name
    if "created_at" in cols:
        row["created_at"] = now
    if "updated_at" in cols:
        row["updated_at"] = now
    if "last_synced_at" in cols:
        row["last_synced_at"] = now

    if not row:
        return None
    try:
        k = ", ".join(row.keys())
        q = ", ".join("?" for _ in row)
        cur = conn.execute(f"INSERT INTO mailboxes ({k}) VALUES ({q})", tuple(row.values()))
        return int(cur.lastrowid)
    except Exception:
        return None


def _ensure_folder_row(
    conn: sqlite3.Connection,
    mailbox_id: int | None,
    folder_entry_id: str,
    folder_name: str,
    folder_path: str,
    item_count: int,
) -> int | None:
    cols = _table_cols(conn, "folders")
    if not cols:
        return None

    for lookup_col, val in (("external_id", folder_entry_id), ("graph_id", folder_entry_id), ("full_path", folder_path), ("path", folder_path)):
        if lookup_col in cols:
            if mailbox_id is not None and "mailbox_id" in cols:
                r = conn.execute(
                    f"SELECT id FROM folders WHERE mailbox_id = ? AND {lookup_col} = ? LIMIT 1",
                    (mailbox_id, val),
                ).fetchone()
            else:
                r = conn.execute(f"SELECT id FROM folders WHERE {lookup_col} = ? LIMIT 1", (val,)).fetchone()
            if r:
                fid = int(r[0])
                if "total_item_count" in cols:
                    conn.execute("UPDATE folders SET total_item_count = ? WHERE id = ?", (item_count, fid))
                elif "item_count" in cols:
                    conn.execute("UPDATE folders SET item_count = ? WHERE id = ?", (item_count, fid))
                return fid

    now = _now_iso()
    row: dict[str, Any] = {}
    if mailbox_id is not None and "mailbox_id" in cols:
        row["mailbox_id"] = mailbox_id
    if "display_name" in cols:
        row["display_name"] = folder_name
    elif "name" in cols:
        row["name"] = folder_name
    if "full_path" in cols:
        row["full_path"] = folder_path
    elif "path" in cols:
        row["path"] = folder_path
    if "external_id" in cols:
        row["external_id"] = folder_entry_id
    if "graph_id" in cols:
        row["graph_id"] = folder_entry_id
    if "folder_type" in cols:
        row["folder_type"] = "source"
    if "is_proposed" in cols:
        row["is_proposed"] = 0
    if "total_item_count" in cols:
        row["total_item_count"] = item_count
    elif "item_count" in cols:
        row["item_count"] = item_count
    if "created_at" in cols:
        row["created_at"] = now
    if "updated_at" in cols:
        row["updated_at"] = now

    if not row:
        return None
    try:
        k = ", ".join(row.keys())
        q = ", ".join("?" for _ in row)
        cur = conn.execute(f"INSERT INTO folders ({k}) VALUES ({q})", tuple(row.values()))
        return int(cur.lastrowid)
    except Exception:
        return None


def _insert_message_batch(
    conn: sqlite3.Connection,
    store_name: str,
    store_id: str,
    mailbox_id: int | None,
    folder_id: int | None,
    folder_entry_id: str,
    folder_path: str,
    items: list[dict[str, Any]],
) -> tuple[int, int]:
    """Insert a batch of metadata rows into SQLite messages + outlook_item_map. Returns (inserted, skipped)."""
    msg_cols = _table_cols(conn, "messages")
    now = _now_iso()
    inserted = 0
    skipped = 0

    for item in items:
        entry_id = str(item.get("entry_id") or "").strip()
        if not entry_id:
            continue
        inet_id = str(item.get("internet_message_id") or "").strip()

        # Duplicate check via outlook_item_map
        exists = conn.execute(
            "SELECT 1 FROM outlook_item_map WHERE outlook_entry_id = ? LIMIT 1",
            (entry_id,),
        ).fetchone()
        if exists:
            skipped += 1
            continue
        if inet_id:
            exists_inet = conn.execute(
                "SELECT 1 FROM outlook_item_map WHERE store_name = ? AND internet_message_id = ? LIMIT 1",
                (store_name, inet_id),
            ).fetchone()
            if exists_inet:
                skipped += 1
                continue

        subject = str(item.get("subject") or "(No Subject)")
        sender_name = str(item.get("sender_name") or "")
        sender_email = str(item.get("sender_email") or "")
        if not sender_email and "@" in sender_name:
            sender_email = sender_name
        sender_domain = sender_email.split("@", 1)[1].lower() if "@" in sender_email else ""
        received = str(item.get("received_time") or "")
        size_bytes = int(item.get("size_bytes") or 0)
        is_read = 0 if bool(item.get("unread")) else 1
        has_attach = 1 if bool(item.get("has_attachments")) else 0
        conv_topic = str(item.get("conversation_topic") or subject)
        importance = str(item.get("importance") or "normal")
        msg_class = str(item.get("message_class") or "IPM.Note")

        dedupe_hash = hashlib.sha256(
            f"{store_name}|{inet_id or entry_id}".encode("utf-8", errors="ignore")
        ).hexdigest()[:32]

        new_msg_id: int | None = None
        if msg_cols:
            row: dict[str, Any] = {}
            if mailbox_id is not None and "mailbox_id" in msg_cols:
                row["mailbox_id"] = mailbox_id
            if folder_id is not None and "folder_id" in msg_cols:
                row["folder_id"] = folder_id
            if folder_id is not None and "source_folder_id" in msg_cols:
                row["source_folder_id"] = folder_id
            if "external_id" in msg_cols:
                row["external_id"] = entry_id
            if "graph_id" in msg_cols:
                row["graph_id"] = entry_id
            if "internet_message_id" in msg_cols:
                row["internet_message_id"] = inet_id or f"outlook-{dedupe_hash}"
            if "subject" in msg_cols:
                row["subject"] = subject
            if "sender_name" in msg_cols:
                row["sender_name"] = sender_name
            if "sender_email" in msg_cols:
                row["sender_email"] = sender_email
            elif "sender_address" in msg_cols:
                row["sender_address"] = sender_email
            if "sender_domain" in msg_cols:
                row["sender_domain"] = sender_domain
            if "received_at" in msg_cols:
                row["received_at"] = received
            elif "received_datetime" in msg_cols:
                row["received_datetime"] = received
            elif "received_date" in msg_cols:
                row["received_date"] = received
            if "size_bytes" in msg_cols:
                row["size_bytes"] = size_bytes
            if "is_read" in msg_cols:
                row["is_read"] = is_read
            if "has_attachments" in msg_cols:
                row["has_attachments"] = has_attach
            if "importance" in msg_cols:
                row["importance"] = importance
            if "conversation_topic" in msg_cols:
                row["conversation_topic"] = conv_topic
            if "conversation_id" in msg_cols:
                row["conversation_id"] = hashlib.md5(conv_topic.encode("utf-8", errors="ignore")).hexdigest()[:24]
            if "folder_path" in msg_cols:
                row["folder_path"] = folder_path
            if "source_folder_path" in msg_cols:
                row["source_folder_path"] = folder_path
            if "message_class" in msg_cols:
                row["message_class"] = msg_class
            if "body_preview" in msg_cols:
                row["body_preview"] = "[Metadata-only Outlook COM scan - body not downloaded]"
            if "classification_status" in msg_cols:
                row["classification_status"] = "unclassified"
            if "migration_status" in msg_cols:
                row["migration_status"] = "not_started"
            if "is_demo" in msg_cols:
                row["is_demo"] = 0
            if "created_at" in msg_cols:
                row["created_at"] = now
            if "updated_at" in msg_cols:
                row["updated_at"] = now

            if row:
                try:
                    k = ", ".join(row.keys())
                    q = ", ".join("?" for _ in row)
                    cur = conn.execute(f"INSERT OR IGNORE INTO messages ({k}) VALUES ({q})", tuple(row.values()))
                    if cur.lastrowid:
                        new_msg_id = int(cur.lastrowid)
                except Exception:
                    pass

        conn.execute(
            """
            INSERT OR IGNORE INTO outlook_item_map
            (outlook_entry_id, store_name, store_id, folder_entry_id, folder_path,
             internet_message_id, message_id, received_time, size_bytes, indexed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry_id,
                store_name,
                store_id,
                folder_entry_id,
                folder_path,
                inet_id,
                new_msg_id,
                received,
                size_bytes,
                now,
            ),
        )
        inserted += 1

    conn.commit()
    return inserted, skipped


def _build_ps_scan_script(params: dict[str, Any]) -> str:
    params_b64 = base64.b64encode(json.dumps(params).encode("utf-8")).decode("ascii")
    return f"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

function Emit-Line($prefix, $obj) {{
    $j = $obj | ConvertTo-Json -Depth 6 -Compress
    Write-Output ($prefix + $j)
}}

function Get-RowVal($row, $colName) {{
    try {{
        $v = $row.Item($colName)
        if ($null -eq $v) {{ return "" }}
        return $v
    }} catch {{
        return ""
    }}
}}

try {{
    $ParamsJson = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String("{params_b64}"))
    $Params = $ParamsJson | ConvertFrom-Json

    $outlook = $null
    try {{
        $outlook = [Runtime.InteropServices.Marshal]::GetActiveObject("Outlook.Application")
    }} catch {{
        $outlook = New-Object -ComObject Outlook.Application
    }}
    $ns = $outlook.GetNamespace("MAPI")

    $targetName = [string]$Params.store_name
    $maxMessages = [int]$Params.max_messages
    $batchSize = [int]$Params.batch_size
    if ($batchSize -lt 50) {{ $batchSize = 250 }}
    $excludeList = @($Params.exclude_folders)
    $skipCompleted = [bool]$Params.skip_completed
    $completedIds = @($Params.completed_folder_ids)

    $targetStore = $null
    foreach ($st in $ns.Stores) {{
        if ([string]$st.DisplayName -eq $targetName) {{
            $targetStore = $st
            break
        }}
    }}
    if ($null -eq $targetStore) {{
        Emit-Line "MAILOPS_ERR:" @{{ error = "Outlook store not found: $targetName" }}
        exit 1
    }}
    $storeId = [string]$targetStore.StoreID

    $folders = New-Object System.Collections.ArrayList
    function Collect-Folders($folder, $prefix, $depth) {{
        if ($depth -gt 8) {{ return }}
        $name = [string]$folder.Name
        if ($excludeList -contains $name) {{ return }}
        $path = if ($prefix) {{ "$prefix/$name" }} else {{ $name }}
        $cnt = 0
        $eid = ""
        try {{ $cnt = [int]$folder.Items.Count }} catch {{}}
        try {{ $eid = [string]$folder.EntryID }} catch {{}}
        if ($cnt -gt 0 -and $eid) {{
            [void]$folders.Add(@{{
                name = $name
                path = $path
                entry_id = $eid
                item_count = $cnt
                folder_obj = $folder
            }})
        }}
        try {{
            foreach ($sub in $folder.Folders) {{
                Collect-Folders $sub $path ($depth + 1)
            }}
        }} catch {{}}
    }}

    $root = $targetStore.GetRootFolder()
    foreach ($sub in $root.Folders) {{
        Collect-Folders $sub "" 0
    }}

    Emit-Line "MAILOPS_META:" @{{
        store_name = $targetName
        store_id = $storeId
        folder_count = $folders.Count
    }}

    $PR_SENDER_EMAIL = "http://schemas.microsoft.com/mapi/proptag/0x0C1F001F"
    $PR_SENDER_SMTP  = "http://schemas.microsoft.com/mapi/proptag/0x5D01001F"
    $PR_INET_MSG_ID  = "http://schemas.microsoft.com/mapi/proptag/0x1035001F"
    $PR_HASATTACH    = "http://schemas.microsoft.com/mapi/proptag/0x0E1B000B"

    $globalScanned = 0
    $capReached = $false

    foreach ($finfo in $folders) {{
        if ($capReached) {{ break }}
        $fEid = [string]$finfo.entry_id
        if ($skipCompleted -and ($completedIds -contains $fEid)) {{
            Emit-Line "MAILOPS_FOLDER_SKIP:" @{{
                folder_entry_id = $fEid
                folder_path = [string]$finfo.path
            }}
            continue
        }}

        Emit-Line "MAILOPS_FOLDER:" @{{
            folder_entry_id = $fEid
            folder_name = [string]$finfo.name
            folder_path = [string]$finfo.path
            item_count = [int]$finfo.item_count
        }}

        $folder = $finfo.folder_obj
        try {{
            $table = $folder.GetTable()
            $table.Columns.RemoveAll()
            [void]$table.Columns.Add("EntryID")
            [void]$table.Columns.Add("Subject")
            [void]$table.Columns.Add("SenderName")
            [void]$table.Columns.Add("ReceivedTime")
            [void]$table.Columns.Add("Size")
            [void]$table.Columns.Add("UnRead")
            [void]$table.Columns.Add("MessageClass")
            [void]$table.Columns.Add("ConversationTopic")
            [void]$table.Columns.Add("Importance")
            try {{ [void]$table.Columns.Add($PR_SENDER_EMAIL) }} catch {{}}
            try {{ [void]$table.Columns.Add($PR_SENDER_SMTP) }} catch {{}}
            try {{ [void]$table.Columns.Add($PR_INET_MSG_ID) }} catch {{}}
            try {{ [void]$table.Columns.Add($PR_HASATTACH) }} catch {{}}
            try {{ $table.Sort("ReceivedTime", $true) }} catch {{}}

            $batch = New-Object System.Collections.ArrayList
            $folderScanned = 0
            $lastRcv = ""

            while (-not $table.EndOfTable) {{
                if ($maxMessages -gt 0 -and $globalScanned -ge $maxMessages) {{
                    $capReached = $true
                    break
                }}
                $row = $table.GetNextRow()
                $rcv = ""
                try {{
                    $dt = $row.Item("ReceivedTime")
                    if ($dt -is [DateTime]) {{ $rcv = $dt.ToString("yyyy-MM-ddTHH:mm:ss") }} else {{ $rcv = [string]$dt }}
                }} catch {{}}
                if (-not $lastRcv -and $rcv) {{ $lastRcv = $rcv }}

                $smtp = [string](Get-RowVal $row $PR_SENDER_SMTP)
                $smail = [string](Get-RowVal $row $PR_SENDER_EMAIL)
                $finalEmail = if ($smtp -and $smtp.Contains("@")) {{ $smtp }} elseif ($smail -and $smail.Contains("@")) {{ $smail }} else {{ "" }}

                $impRaw = Get-RowVal $row "Importance"
                $impStr = if ($impRaw -eq 2) {{ "high" }} elseif ($impRaw -eq 0) {{ "low" }} else {{ "normal" }}

                [void]$batch.Add(@{{
                    entry_id = [string](Get-RowVal $row "EntryID")
                    subject = [string](Get-RowVal $row "Subject")
                    sender_name = [string](Get-RowVal $row "SenderName")
                    sender_email = $finalEmail
                    received_time = $rcv
                    size_bytes = [int]((Get-RowVal $row "Size") -as [int])
                    unread = [bool](Get-RowVal $row "UnRead")
                    has_attachments = [bool](Get-RowVal $row $PR_HASATTACH)
                    message_class = [string](Get-RowVal $row "MessageClass")
                    conversation_topic = [string](Get-RowVal $row "ConversationTopic")
                    internet_message_id = [string](Get-RowVal $row $PR_INET_MSG_ID)
                    importance = $impStr
                }})
                $folderScanned++
                $globalScanned++

                if ($batch.Count -ge $batchSize) {{
                    Emit-Line "MAILOPS_BATCH:" @{{
                        folder_entry_id = $fEid
                        folder_path = [string]$finfo.path
                        items = @($batch)
                    }}
                    $batch.Clear()
                }}
            }}

            if ($batch.Count -gt 0) {{
                Emit-Line "MAILOPS_BATCH:" @{{
                    folder_entry_id = $fEid
                    folder_path = [string]$finfo.path
                    items = @($batch)
                }}
                $batch.Clear()
            }}

            Emit-Line "MAILOPS_FOLDER_DONE:" @{{
                folder_entry_id = $fEid
                folder_path = [string]$finfo.path
                scanned = $folderScanned
                completed = (-not $capReached)
                last_received_time = $lastRcv
            }}
        }} catch {{
            Emit-Line "MAILOPS_FOLDER_ERR:" @{{
                folder_entry_id = $fEid
                folder_path = [string]$finfo.path
                error = $_.Exception.Message
            }}
        }}
    }}

    Emit-Line "MAILOPS_DONE:" @{{
        total_scanned = $globalScanned
        cap_reached = $capReached
    }}
}} catch {{
    Emit-Line "MAILOPS_ERR:" @{{ error = $_.Exception.Message }}
    exit 1
}}
"""


def _scan_worker(store_name: str, sync_mode: str, max_messages: int, exclude_system: bool) -> None:
    global _ACTIVE_PROC
    t0 = time.time()
    conn = sqlite3.connect(str(DB_PATH))
    _ensure_tables(conn)

    completed_ids: list[str] = []
    if sync_mode == "incremental":
        rows = conn.execute(
            "SELECT folder_entry_id FROM outlook_scan_checkpoints WHERE store_name = ? AND status = 'completed'",
            (store_name,),
        ).fetchall()
        completed_ids = [r[0] for r in rows]

    params = {
        "store_name": store_name,
        "max_messages": int(max_messages),
        "batch_size": 250,
        "exclude_folders": DEFAULT_EXCLUDE_FOLDERS if exclude_system else [],
        "skip_completed": sync_mode == "incremental",
        "completed_folder_ids": completed_ids,
    }
    ps_script = _build_ps_scan_script(params)
    encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy", "Bypass",
        "-STA",
        "-EncodedCommand", encoded,
    ]

    store_id = ""
    mailbox_id: int | None = None
    folder_id_map: dict[str, int | None] = {}

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        with _LOCK:
            _ACTIVE_PROC = proc

        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if _STOP_EVENT.is_set():
                try:
                    proc.terminate()
                except Exception:
                    pass
                break

            line = raw_line.strip()
            if not line:
                continue

            if line.startswith("MAILOPS_META:"):
                meta = json.loads(line[len("MAILOPS_META:"):])
                store_id = str(meta.get("store_id") or "")
                mailbox_id = _ensure_mailbox_row(conn, store_name, store_id)
                conn.commit()
                with _LOCK:
                    _STATE["folders_discovered"] = int(meta.get("folder_count") or 0)
                    _STATE["last_message"] = f"Discovered {_STATE['folders_discovered']} non-empty folders in {store_name}."

            elif line.startswith("MAILOPS_FOLDER_SKIP:"):
                with _LOCK:
                    _STATE["folders_completed"] += 1

            elif line.startswith("MAILOPS_FOLDER:"):
                f = json.loads(line[len("MAILOPS_FOLDER:"):])
                feid = str(f.get("folder_entry_id") or "")
                fpath = str(f.get("folder_path") or "")
                fname = str(f.get("folder_name") or fpath)
                icount = int(f.get("item_count") or 0)
                fid = _ensure_folder_row(conn, mailbox_id, feid, fname, fpath, icount)
                folder_id_map[feid] = fid
                conn.execute(
                    """
                    INSERT INTO outlook_scan_checkpoints
                    (store_name, folder_entry_id, folder_path, status, items_total, items_scanned, updated_at)
                    VALUES (?, ?, ?, 'in_progress', ?, 0, ?)
                    ON CONFLICT(store_name, folder_entry_id) DO UPDATE SET
                        status='in_progress', items_total=excluded.items_total, updated_at=excluded.updated_at
                    """,
                    (store_name, feid, fpath, icount, _now_iso()),
                )
                conn.commit()
                with _LOCK:
                    _STATE["current_folder"] = f"{fpath} ({icount:,} items)"

            elif line.startswith("MAILOPS_BATCH:"):
                b = json.loads(line[len("MAILOPS_BATCH:"):])
                feid = str(b.get("folder_entry_id") or "")
                fpath = str(b.get("folder_path") or "")
                items = b.get("items") or []
                ins, skp = _insert_message_batch(
                    conn,
                    store_name,
                    store_id,
                    mailbox_id,
                    folder_id_map.get(feid),
                    feid,
                    fpath,
                    items,
                )
                elapsed = max(0.1, time.time() - t0)
                with _LOCK:
                    _STATE["messages_scanned"] += len(items)
                    _STATE["messages_inserted"] += ins
                    _STATE["duplicates_skipped"] += skp
                    _STATE["rate_per_sec"] = round(_STATE["messages_scanned"] / elapsed, 1)
                    _STATE["last_message"] = (
                        f"Scanning {fpath}: {_STATE['messages_scanned']:,} scanned "
                        f"({_STATE['messages_inserted']:,} indexed, {_STATE['duplicates_skipped']:,} dupes skipped)"
                    )

            elif line.startswith("MAILOPS_FOLDER_DONE:"):
                fd = json.loads(line[len("MAILOPS_FOLDER_DONE:"):])
                feid = str(fd.get("folder_entry_id") or "")
                st = "completed" if fd.get("completed") else "partial"
                conn.execute(
                    """
                    UPDATE outlook_scan_checkpoints
                    SET status = ?, items_scanned = ?, last_received_time = ?, updated_at = ?
                    WHERE store_name = ? AND folder_entry_id = ?
                    """,
                    (st, int(fd.get("scanned") or 0), str(fd.get("last_received_time") or ""), _now_iso(), store_name, feid),
                )
                conn.commit()
                with _LOCK:
                    if st == "completed":
                        _STATE["folders_completed"] += 1

            elif line.startswith("MAILOPS_FOLDER_ERR:"):
                fe = json.loads(line[len("MAILOPS_FOLDER_ERR:"):])
                with _LOCK:
                    _STATE["errors"] += 1
                    _STATE["last_message"] = f"Folder warning ({fe.get('folder_path')}): {fe.get('error')}"

            elif line.startswith("MAILOPS_ERR:"):
                er = json.loads(line[len("MAILOPS_ERR:"):])
                with _LOCK:
                    _STATE["status"] = "error"
                    _STATE["errors"] += 1
                    _STATE["last_message"] = str(er.get("error") or "Outlook COM scan error")

            elif line.startswith("MAILOPS_DONE:"):
                dn = json.loads(line[len("MAILOPS_DONE:"):])
                cap_note = " (safety cap reached)" if dn.get("cap_reached") else ""
                with _LOCK:
                    _STATE["status"] = "completed"
                    _STATE["finished_at"] = _now_iso()
                    _STATE["last_message"] = (
                        f"Scan complete{cap_note}: {_STATE['messages_scanned']:,} scanned, "
                        f"{_STATE['messages_inserted']:,} indexed into SQLite, "
                        f"{_STATE['duplicates_skipped']:,} duplicates skipped."
                    )

        proc.wait(timeout=10)
        with _LOCK:
            if _STOP_EVENT.is_set():
                _STATE["status"] = "paused"
                _STATE["finished_at"] = _now_iso()
                _STATE["last_message"] = "Scan paused. Checkpoints saved to SQLite."
            elif _STATE["status"] == "running":
                _STATE["status"] = "completed"
                _STATE["finished_at"] = _now_iso()

        _log_audit(
            conn,
            "outlook_inventory_scan",
            f"store={store_name} status={_STATE['status']} scanned={_STATE['messages_scanned']} inserted={_STATE['messages_inserted']}",
        )
        conn.commit()
    except Exception as exc:
        with _LOCK:
            _STATE["status"] = "error"
            _STATE["errors"] += 1
            _STATE["finished_at"] = _now_iso()
            _STATE["last_message"] = f"Scanner exception: {exc}"
    finally:
        with _LOCK:
            _ACTIVE_PROC = None
        conn.close()


def get_scanner_status() -> dict[str, Any]:
    cp_summary = {"total_folders": 0, "completed_folders": 0, "indexed_outlook_items": 0}
    if DB_PATH.exists():
        try:
            conn = sqlite3.connect(str(DB_PATH))
            _ensure_tables(conn)
            r1 = conn.execute("SELECT COUNT(*), SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) FROM outlook_scan_checkpoints").fetchone()
            r2 = conn.execute("SELECT COUNT(*) FROM outlook_item_map").fetchone()
            cp_summary["total_folders"] = int(r1[0] or 0)
            cp_summary["completed_folders"] = int(r1[1] or 0)
            cp_summary["indexed_outlook_items"] = int(r2[0] or 0)
            conn.close()
        except Exception:
            pass
    with _LOCK:
        snap = dict(_STATE)
    snap["checkpoints"] = cp_summary
    return snap


def start_scan(store_name: str, sync_mode: str = "incremental", max_messages: int = 500, exclude_system: bool = True) -> dict[str, Any]:
    global _WORKER
    store_name = (store_name or "").strip()
    if not store_name:
        return {"ok": False, "error": "Select an Outlook mailbox store before starting a scan."}

    with _LOCK:
        if _STATE["status"] == "running":
            return {"ok": False, "error": "An Outlook scan is already running."}
        _STOP_EVENT.clear()
        _STATE.update({
            "status": "running",
            "store_name": store_name,
            "sync_mode": sync_mode,
            "max_messages": int(max_messages),
            "started_at": _now_iso(),
            "finished_at": None,
            "current_folder": "Connecting to Classic Outlook...",
            "folders_discovered": 0,
            "folders_completed": 0,
            "messages_scanned": 0,
            "messages_inserted": 0,
            "duplicates_skipped": 0,
            "errors": 0,
            "rate_per_sec": 0.0,
            "last_message": f"Starting read-only MAPI GetTable() scan on {store_name}...",
        })

    _WORKER = threading.Thread(
        target=_scan_worker,
        args=(store_name, sync_mode, int(max_messages), bool(exclude_system)),
        daemon=True,
    )
    _WORKER.start()
    return {"ok": True, "state": get_scanner_status()}


def pause_scan() -> dict[str, Any]:
    _STOP_EVENT.set()
    with _LOCK:
        if _ACTIVE_PROC is not None:
            try:
                _ACTIVE_PROC.terminate()
            except Exception:
                pass
    return {"ok": True, "state": get_scanner_status()}


def reset_checkpoints(store_name: str = "") -> dict[str, Any]:
    if DB_PATH.exists():
        conn = sqlite3.connect(str(DB_PATH))
        _ensure_tables(conn)
        if store_name:
            conn.execute("DELETE FROM outlook_scan_checkpoints WHERE store_name = ?", (store_name,))
        else:
            conn.execute("DELETE FROM outlook_scan_checkpoints")
        conn.commit()
        conn.close()
    return {"ok": True, "state": get_scanner_status()}


def handle_api_get(path: str) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    if clean == "/api/v1/outlook/scanner/status":
        return 200, get_scanner_status()
    return None


def handle_api_post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    p = payload or {}
    if clean == "/api/v1/outlook/scanner/start":
        return 200, start_scan(
            store_name=str(p.get("store_name") or ""),
            sync_mode=str(p.get("sync_mode") or "incremental"),
            max_messages=int(p.get("max_messages") if p.get("max_messages") is not None else 500),
            exclude_system=bool(p.get("exclude_system", True)),
        )
    if clean == "/api/v1/outlook/scanner/pause":
        return 200, pause_scan()
    if clean == "/api/v1/outlook/scanner/reset":
        return 200, reset_checkpoints(str(p.get("store_name") or ""))
    return None
'''


OUTLOOK_SCANNER_JS = r'''// MailOps Outlook Read-Only Inventory Scanner UI (Milestone 2)

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function esc(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmt(v) {
  return Number(v ?? 0).toLocaleString();
}

export function mountOutlookScanner(container, getSelectedStoreFn) {
  if (!container) return;

  container.innerHTML = `
    <div style="margin-top:16px;padding-top:14px;border-top:1px solid #cbd5e1;">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
        <div>
          <h4 style="margin:0 0 2px 0;">Milestone 2: Read-Only Outlook Inventory Scanner (50,000+ Scale)</h4>
          <p style="margin:0;font-size:12px;opacity:0.85;">
            Streams MAPI GetTable() headers directly into SQLite (no bodies/attachments downloaded). Checkpointed &amp; resumable.
          </p>
        </div>
        <span id="ol-scan-badge" style="padding:4px 10px;border-radius:999px;background:#e2e8f0;font-size:12px;font-weight:600;">IDLE</span>
      </div>

      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;margin-bottom:12px;">
        <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">
          <span><strong>Sync Mode</strong></span>
          <select id="ol-scan-mode">
            <option value="incremental" selected>Incremental (Skip Completed Folders)</option>
            <option value="full">Full Rescan (All Folders)</option>
          </select>
        </label>
        <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">
          <span><strong>Safety Cap (Messages)</strong></span>
          <select id="ol-scan-cap">
            <option value="250">250 (Quick Smoke Test)</option>
            <option value="1000" selected>1,000 (Initial Validation)</option>
            <option value="5000">5,000 (Medium Batch)</option>
            <option value="25000">25,000 (Large Mailbox)</option>
            <option value="0">Unlimited (50,000+ Full Inventory)</option>
          </select>
        </label>
        <label style="display:flex;align-items:center;gap:8px;font-size:13px;padding-top:18px;">
          <input id="ol-scan-exclude" type="checkbox" checked />
          <span>Skip Deleted/Junk/System folders</span>
        </label>
      </div>

      <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;">
        <button id="ol-scan-start" class="btn btn-primary">Start Read-Only Inventory Scan</button>
        <button id="ol-scan-pause" class="btn">Pause &amp; Save Checkpoint</button>
        <button id="ol-scan-reset" class="btn">Reset Checkpoints</button>
      </div>

      <div style="background:#e2e8f0;border-radius:6px;height:10px;overflow:hidden;margin-bottom:10px;">
        <div id="ol-scan-bar" style="height:100%;width:0%;background:#102746;transition:width 0.3s;"></div>
      </div>

      <div id="ol-scan-stats" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;font-size:12px;margin-bottom:8px;"></div>
      <div id="ol-scan-msg" style="font-size:12px;opacity:0.9;"></div>
    </div>
  `;

  const badge = container.querySelector("#ol-scan-badge");
  const bar = container.querySelector("#ol-scan-bar");
  const stats = container.querySelector("#ol-scan-stats");
  const msg = container.querySelector("#ol-scan-msg");
  const modeSel = container.querySelector("#ol-scan-mode");
  const capSel = container.querySelector("#ol-scan-cap");
  const exclChk = container.querySelector("#ol-scan-exclude");

  let pollTimer = null;

  function renderState(s) {
    const st = String(s.status || "idle").toUpperCase();
    badge.textContent = st;
    badge.style.background =
      st === "RUNNING" ? "#dbeafe" : st === "COMPLETED" ? "#dcfce7" : st === "ERROR" ? "#fee2e2" : "#e2e8f0";
    badge.style.color =
      st === "RUNNING" ? "#1d4ed8" : st === "COMPLETED" ? "#166534" : st === "ERROR" ? "#991b1b" : "#334155";

    const fDisc = Number(s.folders_discovered || 0);
    const fDone = Number(s.folders_completed || 0);
    const pct = st === "COMPLETED" ? 100 : fDisc > 0 ? Math.min(99, Math.round((fDone / fDisc) * 100)) : 0;
    bar.style.width = `${pct}%`;

    const cp = s.checkpoints || {};
    stats.innerHTML = `
      <div style="background:#f8fafc;padding:8px;border-radius:6px;border:1px solid #e2e8f0;">
        <div style="opacity:0.7;">Scanned</div><strong>${fmt(s.messages_scanned)}</strong>
      </div>
      <div style="background:#f8fafc;padding:8px;border-radius:6px;border:1px solid #e2e8f0;">
        <div style="opacity:0.7;">Indexed (New)</div><strong>${fmt(s.messages_inserted)}</strong>
      </div>
      <div style="background:#f8fafc;padding:8px;border-radius:6px;border:1px solid #e2e8f0;">
        <div style="opacity:0.7;">Dupes Skipped</div><strong>${fmt(s.duplicates_skipped)}</strong>
      </div>
      <div style="background:#f8fafc;padding:8px;border-radius:6px;border:1px solid #e2e8f0;">
        <div style="opacity:0.7;">Folders</div><strong>${fmt(fDone)} / ${fmt(fDisc)}</strong>
      </div>
      <div style="background:#f8fafc;padding:8px;border-radius:6px;border:1px solid #e2e8f0;">
        <div style="opacity:0.7;">Speed</div><strong>${Number(s.rate_per_sec || 0).toFixed(1)}/s</strong>
      </div>
      <div style="background:#f8fafc;padding:8px;border-radius:6px;border:1px solid #e2e8f0;">
        <div style="opacity:0.7;">Total Outlook Indexed</div><strong>${fmt(cp.indexed_outlook_items)}</strong>
      </div>
    `;
    msg.innerHTML = `<strong>Current:</strong> ${esc(s.current_folder || "-")} | ${esc(s.last_message || "")}`;

    if (st === "RUNNING" && !pollTimer) {
      pollTimer = setInterval(refreshStatus, 1500);
    } else if (st !== "RUNNING" && pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function refreshStatus() {
    try {
      const s = await apiJson("/api/v1/outlook/scanner/status");
      renderState(s);
    } catch (err) {
      msg.textContent = `Status error: ${err.message}`;
    }
  }

  container.querySelector("#ol-scan-start").addEventListener("click", async () => {
    const storeName = getSelectedStoreFn ? getSelectedStoreFn() : "";
    if (!storeName) {
      msg.innerHTML = `<span style="color:#b91c1c;">Select a Source Mailbox Store above first (click "1. Connect &amp; Enumerate Outlook Stores" if empty).</span>`;
      return;
    }
    try {
      const res = await apiJson("/api/v1/outlook/scanner/start", {
        method: "POST",
        body: JSON.stringify({
          store_name: storeName,
          sync_mode: modeSel.value,
          max_messages: Number(capSel.value),
          exclude_system: exclChk.checked,
        }),
      });
      if (!res.ok) {
        msg.innerHTML = `<span style="color:#b91c1c;">${esc(res.error)}</span>`;
        return;
      }
      renderState(res.state);
    } catch (err) {
      msg.innerHTML = `<span style="color:#b91c1c;">Start failed: ${esc(err.message)}</span>`;
    }
  });

  container.querySelector("#ol-scan-pause").addEventListener("click", async () => {
    try {
      const res = await apiJson("/api/v1/outlook/scanner/pause", { method: "POST", body: "{}" });
      renderState(res.state);
    } catch (err) {
      msg.textContent = `Pause error: ${err.message}`;
    }
  });

  container.querySelector("#ol-scan-reset").addEventListener("click", async () => {
    const storeName = getSelectedStoreFn ? getSelectedStoreFn() : "";
    try {
      const res = await apiJson("/api/v1/outlook/scanner/reset", {
        method: "POST",
        body: JSON.stringify({ store_name: storeName }),
      });
      renderState(res.state);
      msg.textContent = "Scan checkpoints reset.";
    } catch (err) {
      msg.textContent = `Reset error: ${err.message}`;
    }
  });

  refreshStatus();
}
'''


def wire_main_py() -> None:
    main_path = ROOT / "backend" / "main.py"
    if not main_path.exists():
        print("[SKIP] backend/main.py not found")
        return

    src = main_path.read_text(encoding="utf-8")
    if "_outlook_scanner.handle_api_get" in src:
        print("[INFO] backend/main.py already wired for Outlook Milestone 2 scanner routes")
        return

    try:
        tree = ast.parse(src, filename="backend/main.py")
    except SyntaxError as exc:
        print(f"[FAIL] backend/main.py has syntax error line {exc.lineno}: {exc.msg}")
        return

    do_get_node = None
    do_post_node = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            if node.name == "do_GET" and do_get_node is None:
                do_get_node = node
            elif node.name == "do_POST" and do_post_node is None:
                do_post_node = node

    if not do_get_node or not do_post_node:
        print("[WARN] Could not locate do_GET/do_POST in backend/main.py")
        return

    lines = src.splitlines(keepends=True)
    import_line_idx = 0
    for n in tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            import_line_idx = n.end_lineno
        elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            import_line_idx = max(import_line_idx, n.end_lineno)

    def _indent_of(fn: ast.FunctionDef) -> tuple[int, str]:
        idx = fn.body[0].lineno - 1
        raw = lines[idx]
        return idx, raw[: len(raw) - len(raw.lstrip(" \t"))]

    get_idx, get_ind = _indent_of(do_get_node)
    post_idx, post_ind = _indent_of(do_post_node)

    get_hook = (
        f"{get_ind}_ols_res = _outlook_scanner.handle_api_get(self.path)\n"
        f"{get_ind}if _ols_res is not None:\n"
        f"{get_ind}    _body = json.dumps(_ols_res[1]).encode('utf-8')\n"
        f"{get_ind}    self.send_response(_ols_res[0])\n"
        f"{get_ind}    self.send_header('Content-Type', 'application/json; charset=utf-8')\n"
        f"{get_ind}    self.send_header('Content-Length', str(len(_body)))\n"
        f"{get_ind}    self.end_headers()\n"
        f"{get_ind}    self.wfile.write(_body)\n"
        f"{get_ind}    return\n"
    )

    post_hook = (
        f"{post_ind}if self.path.split('?', 1)[0].rstrip('/').startswith('/api/v1/outlook/scanner/'):\n"
        f"{post_ind}    _clen = int(self.headers.get('Content-Length', '0') or 0)\n"
        f"{post_ind}    _raw = self.rfile.read(_clen).decode('utf-8') if _clen > 0 else '{{}}'\n"
        f"{post_ind}    _payload = json.loads(_raw) if _raw.strip() else {{}}\n"
        f"{post_ind}    _ols_res = _outlook_scanner.handle_api_post(self.path, _payload)\n"
        f"{post_ind}    if _ols_res is not None:\n"
        f"{post_ind}        _body = json.dumps(_ols_res[1]).encode('utf-8')\n"
        f"{post_ind}        self.send_response(_ols_res[0])\n"
        f"{post_ind}        self.send_header('Content-Type', 'application/json; charset=utf-8')\n"
        f"{post_ind}        self.send_header('Content-Length', str(len(_body)))\n"
        f"{post_ind}        self.end_headers()\n"
        f"{post_ind}        self.wfile.write(_body)\n"
        f"{post_ind}        return\n"
    )

    import_stmt = "from backend import outlook_scanner as _outlook_scanner\n"

    for idx, text in sorted(
        [(get_idx, get_hook), (post_idx, post_hook), (import_line_idx, import_stmt)],
        key=lambda x: x[0],
        reverse=True,
    ):
        lines.insert(idx, text)

    safe_write_python(main_path, "".join(lines))


def mount_in_outlook_js() -> None:
    ol_path = ROOT / "js" / "outlook.js"
    if not ol_path.exists():
        print("[SKIP] js/outlook.js not found")
        return
    src = ol_path.read_text(encoding="utf-8")
    if "mountOutlookScanner" in src:
        print("[INFO] js/outlook.js already mounts Outlook Scanner")
        return

    backup_file(ol_path)
    src = 'import { mountOutlookScanner } from "./outlook_scanner.js";\n' + src

    marker = '<div id="ol-preview-box" style="margin-top:14px;"></div>'
    if marker in src:
        src = src.replace(
            marker,
            marker + '\n      <div id="ol-scanner-mount"></div>',
            1,
        )

    hook = 'container.querySelector("#ol-btn-inspect-shr")'
    if hook in src:
        src = src.replace(
            hook,
            'mountOutlookScanner(container.querySelector("#ol-scanner-mount"), () => srcSel.value);\n  ' + hook,
            1,
        )

    ol_path.write_text(src, encoding="utf-8")
    print("[OK] Mounted Outlook Scanner UI inside js/outlook.js")


def main() -> None:
    print("=== MailOps Outlook Milestone 2 Updater (Read-Only Inventory Scanner) ===")
    safe_write_python(ROOT / "backend" / "outlook_scanner.py", OUTLOOK_SCANNER_PY)

    js_path = ROOT / "js" / "outlook_scanner.js"
    backup_file(js_path)
    js_path.parent.mkdir(parents=True, exist_ok=True)
    js_path.write_text(OUTLOOK_SCANNER_JS, encoding="utf-8")
    print("[OK] Wrote js/outlook_scanner.js")

    wire_main_py()
    mount_in_outlook_js()
    print("\n[DONE] Restart MailOps with .\\start_mailops.bat, open Settings, select your Source Mailbox, and run a 250- or 1,000-message read-only test scan.")


if __name__ == "__main__":
    main()
