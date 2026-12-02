r"""
MailOps Outlook Milestone 2 Updater (Temp-File COM Bridge + Bulletproof Live Scanner)
- Fixes [WinError 206] ("The filename or extension is too long") by writing the PowerShell
  scanner and JSON params to %TEMP% files and launching `powershell.exe -File ...`.
- Fixes silent PowerShell stderr / pipe deadlock by streaming stderr and surfacing any COM error.
- Fixes Outlook COM SafeArray lower-bound indexing in Table.GetArray() + adds automatic GetNextRow() fallback.
- Persists enumerated Outlook stores and Source/Shared selections in localStorage + backend config.
- Uses non-overlapping setTimeout polling (no Chrome setInterval violation).
- Keeps backend/main.py clean (no recursive sqlite3 patches, __future__ imports at top).
- Preserves live Outlook messages already in SQLite while keeping demo auto-seeding disabled.
"""

import ast
import datetime
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TS = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
BACKUP_DIR = ROOT / "data" / "backups" / f"pre_live_mode_{TS}"
DB_PATH = ROOT / "data" / "mailops.db"
LIVE_FLAG = ROOT / "data" / ".live_mode"
PURGE_FLAG = ROOT / "data" / ".pending_live_purge"


def backup_file(path: Path) -> None:
    if not path.exists():
        return
    dest = BACKUP_DIR / path.relative_to(ROOT)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(path, dest)
    except Exception as exc:
        print(f"[WARN] Could not back up {path.name}: {exc}")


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


def write_text(path: Path, content: str) -> None:
    backup_file(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"[OK] Wrote {path.relative_to(ROOT)}")


OUTLOOK_SCANNER_PY = r'''"""
MailOps Classic Outlook Read-Only Inventory Scanner (Milestone 2 - Live + Turbo + Temp-File Bridge).
Uses PowerShell STA COM (-File in %TEMP%) + MAPI GetTable().GetArray(500) (with GetNextRow fallback).
Short-lived SQLite connections with 60s busy_timeout for OneDrive/Windows compatibility.
Read-only only. Zero body/attachment downloads. No Graph fallback.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

ROOT_DIR = Path(__file__).resolve().parent.parent
DB_PATH = ROOT_DIR / "data" / "mailops.db"
LIVE_FLAG = ROOT_DIR / "data" / ".live_mode"
PURGE_FLAG = ROOT_DIR / "data" / ".pending_live_purge"

DEFAULT_EXCLUDE = [
    "Deleted Items", "Junk Email", "Sync Issues", "Conflicts",
    "Local Failures", "Server Failures", "Outbox", "Drafts",
    "Calendar", "Contacts", "Tasks", "Notes", "Journal", "RSS Feeds",
    "Conversation History", "Suggested Contacts", "Quick Step Settings",
    "Yammer Root", "ExternalContacts", "Files", "PersonMetadata", "Recipient Cache",
]

_LOCK = threading.Lock()
_DB_WRITE_LOCK = threading.Lock()
_STOP = threading.Event()
_WORKER: threading.Thread | None = None
_PROC: subprocess.Popen | None = None
_TABLES_INITIALIZED = False

_STATE: dict[str, Any] = {
    "status": "idle",
    "store_name": "",
    "sync_mode": "incremental",
    "max_messages": 5000,
    "started_at": None,
    "finished_at": None,
    "current_folder": "",
    "folders_discovered": 0,
    "folders_completed": 0,
    "messages_scanned": 0,
    "messages_inserted": 0,
    "duplicates_skipped": 0,
    "errors": 0,
    "last_error": "",
    "rate_per_sec": 0.0,
    "last_message": "Ready for live read-only Outlook inventory scan.",
}

PS_SCAN_TEMPLATE = r"""
param(
    [Parameter(Mandatory=$true)]
    [string]$ParamsFile
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

function Emit-Line($prefix, $obj) {
    $j = $obj | ConvertTo-Json -Depth 6 -Compress
    Write-Output ($prefix + $j)
}

function Safe-DateStr($val) {
    if ($null -eq $val) { return "" }
    if ($val -is [DateTime]) { return $val.ToString("yyyy-MM-ddTHH:mm:ss") }
    return [string]$val
}

try {
    $ParamsJson = [System.IO.File]::ReadAllText($ParamsFile, [System.Text.Encoding]::UTF8)
    $Params = $ParamsJson | ConvertFrom-Json

    $outlook = $null
    try { $outlook = [Runtime.InteropServices.Marshal]::GetActiveObject("Outlook.Application") }
    catch { $outlook = New-Object -ComObject Outlook.Application }
    $ns = $outlook.GetNamespace("MAPI")

    $targetName = [string]$Params.store_name
    $maxMessages = [int]$Params.max_messages
    $batchSize = [int]$Params.batch_size
    if ($batchSize -lt 100) { $batchSize = 500 }
    $excludeList = @($Params.exclude_folders)
    $skipCompleted = [bool]$Params.skip_completed
    $completedIds = @($Params.completed_folder_ids)

    $targetStore = $null
    foreach ($st in $ns.Stores) {
        if ([string]$st.DisplayName -eq $targetName) { $targetStore = $st; break }
    }
    if ($null -eq $targetStore) {
        Emit-Line "MAILOPS_ERR:" @{ error = "Outlook store not found: $targetName" }
        exit 1
    }
    $storeId = [string]$targetStore.StoreID

    $folders = New-Object System.Collections.ArrayList
    function Collect-Folders($folder, $prefix, $depth) {
        if ($depth -gt 8) { return }
        $name = [string]$folder.Name
        if ($excludeList -contains $name) { return }
        $itemType = 0
        try { $itemType = [int]$folder.DefaultItemType } catch { $itemType = 0 }
        $path = if ($prefix) { "$prefix/$name" } else { $name }
        if ($itemType -eq 0) {
            $cnt = 0; $eid = ""
            try { $cnt = [int]$folder.Items.Count } catch {}
            try { $eid = [string]$folder.EntryID } catch {}
            if ($cnt -gt 0 -and $eid) {
                [void]$folders.Add(@{ name = $name; path = $path; entry_id = $eid; item_count = $cnt; folder_obj = $folder })
            }
        }
        try {
            foreach ($sub in $folder.Folders) { Collect-Folders $sub $path ($depth + 1) }
        } catch {}
    }

    $root = $targetStore.GetRootFolder()
    foreach ($sub in $root.Folders) { Collect-Folders $sub "" 0 }

    Emit-Line "MAILOPS_META:" @{ store_name = $targetName; store_id = $storeId; folder_count = $folders.Count }

    $PR_SENDER_NAME  = "http://schemas.microsoft.com/mapi/proptag/0x0C1A001F"
    $PR_SENDER_EMAIL = "http://schemas.microsoft.com/mapi/proptag/0x0C1F001F"
    $PR_SENDER_SMTP  = "http://schemas.microsoft.com/mapi/proptag/0x5D01001F"
    $PR_INET_MSG_ID  = "http://schemas.microsoft.com/mapi/proptag/0x1035001F"
    $PR_HASATTACH    = "http://schemas.microsoft.com/mapi/proptag/0x0E1B000B"

    $globalScanned = 0
    $skippedFolders = 0
    $capReached = $false

    foreach ($finfo in $folders) {
        if ($capReached) { break }
        $fEid = [string]$finfo.entry_id
        if ($skipCompleted -and ($completedIds -contains $fEid)) {
            $skippedFolders++
            Emit-Line "MAILOPS_FOLDER_SKIP:" @{ folder_entry_id = $fEid; folder_path = [string]$finfo.path }
            continue
        }

        Emit-Line "MAILOPS_FOLDER:" @{
            folder_entry_id = $fEid; folder_name = [string]$finfo.name
            folder_path = [string]$finfo.path; item_count = [int]$finfo.item_count
        }

        $folder = $finfo.folder_obj
        try {
            $table = $null
            try { $table = $folder.GetTable() }
            catch { $table = $folder.GetTable("", 0) }

            $extraCols = @(
                "EntryID", "Subject", "SenderName", "ReceivedTime", "Size",
                "UnRead", "MessageClass", "ConversationTopic", "Importance",
                $PR_SENDER_NAME, $PR_SENDER_EMAIL, $PR_SENDER_SMTP, $PR_INET_MSG_ID, $PR_HASATTACH
            )
            foreach ($col in $extraCols) {
                try { [void]$table.Columns.Add($col) } catch {}
            }

            $colIdx = @{}
            $cCount = [int]$table.Columns.Count
            for ($ci = 1; $ci -le $cCount; $ci++) {
                try {
                    $cname = ([string]$table.Columns.Item($ci).Name).ToLowerInvariant()
                    $colIdx[$cname] = ($ci - 1)
                } catch {}
            }

            $iEid   = if ($colIdx.ContainsKey("entryid")) { [int]$colIdx["entryid"] } else { -1 }
            $iSubj  = if ($colIdx.ContainsKey("subject")) { [int]$colIdx["subject"] } else { -1 }
            $iSname = if ($colIdx.ContainsKey("sendername")) { [int]$colIdx["sendername"] } else { -1 }
            $iPname = if ($colIdx.ContainsKey($PR_SENDER_NAME.ToLowerInvariant())) { [int]$colIdx[$PR_SENDER_NAME.ToLowerInvariant()] } else { -1 }
            $iPmail = if ($colIdx.ContainsKey($PR_SENDER_EMAIL.ToLowerInvariant())) { [int]$colIdx[$PR_SENDER_EMAIL.ToLowerInvariant()] } else { -1 }
            $iPsmtp = if ($colIdx.ContainsKey($PR_SENDER_SMTP.ToLowerInvariant())) { [int]$colIdx[$PR_SENDER_SMTP.ToLowerInvariant()] } else { -1 }
            $iRcv   = if ($colIdx.ContainsKey("receivedtime")) { [int]$colIdx["receivedtime"] } else { -1 }
            $iSize  = if ($colIdx.ContainsKey("size")) { [int]$colIdx["size"] } else { -1 }
            $iUnrd  = if ($colIdx.ContainsKey("unread")) { [int]$colIdx["unread"] } else { -1 }
            $iMcls  = if ($colIdx.ContainsKey("messageclass")) { [int]$colIdx["messageclass"] } else { -1 }
            $iTopic = if ($colIdx.ContainsKey("conversationtopic")) { [int]$colIdx["conversationtopic"] } else { -1 }
            $iImp   = if ($colIdx.ContainsKey("importance")) { [int]$colIdx["importance"] } else { -1 }
            $iInet  = if ($colIdx.ContainsKey($PR_INET_MSG_ID.ToLowerInvariant())) { [int]$colIdx[$PR_INET_MSG_ID.ToLowerInvariant()] } else { -1 }
            $iAtt   = if ($colIdx.ContainsKey($PR_HASATTACH.ToLowerInvariant())) { [int]$colIdx[$PR_HASATTACH.ToLowerInvariant()] } else { -1 }

            $folderScanned = 0
            $lastRcv = ""
            $useGetArray = $true

            while (-not $table.EndOfTable) {
                $take = $batchSize
                if ($maxMessages -gt 0) {
                    $rem = $maxMessages - $globalScanned
                    if ($rem -le 0) { $capReached = $true; break }
                    if ($rem -lt $take) { $take = $rem }
                }

                $batch = New-Object System.Collections.ArrayList

                if ($useGetArray) {
                    $rows = $null
                    try {
                        $rows = $table.GetArray($take)
                    } catch {
                        $useGetArray = $false
                    }

                    if ($useGetArray -and $null -ne $rows -and ($rows -is [Array]) -and $rows.Rank -eq 2) {
                        $rLo = $rows.GetLowerBound(0)
                        $rHi = $rows.GetUpperBound(0)
                        $cLo = $rows.GetLowerBound(1)
                        $cHi = $rows.GetUpperBound(1)

                        for ($r = $rLo; $r -le $rHi; $r++) {
                            $eid = if ($iEid -ge 0 -and ($cLo + $iEid) -le $cHi -and $null -ne $rows[$r, ($cLo + $iEid)]) { [string]$rows[$r, ($cLo + $iEid)] } else { "" }
                            if (-not $eid) { continue }

                            $subj = if ($iSubj -ge 0 -and ($cLo + $iSubj) -le $cHi -and $null -ne $rows[$r, ($cLo + $iSubj)]) { [string]$rows[$r, ($cLo + $iSubj)] } else { "" }

                            $sname = if ($iSname -ge 0 -and ($cLo + $iSname) -le $cHi -and $null -ne $rows[$r, ($cLo + $iSname)]) { [string]$rows[$r, ($cLo + $iSname)] } else { "" }
                            if (-not $sname -and $iPname -ge 0 -and ($cLo + $iPname) -le $cHi -and $null -ne $rows[$r, ($cLo + $iPname)]) { $sname = [string]$rows[$r, ($cLo + $iPname)] }

                            $smtp = if ($iPsmtp -ge 0 -and ($cLo + $iPsmtp) -le $cHi -and $null -ne $rows[$r, ($cLo + $iPsmtp)]) { [string]$rows[$r, ($cLo + $iPsmtp)] } else { "" }
                            $smail = if ($iPmail -ge 0 -and ($cLo + $iPmail) -le $cHi -and $null -ne $rows[$r, ($cLo + $iPmail)]) { [string]$rows[$r, ($cLo + $iPmail)] } else { "" }
                            $finalEmail = if ($smtp -and $smtp.Contains("@")) { $smtp } elseif ($smail -and $smail.Contains("@")) { $smail } else { "" }

                            $rcv = if ($iRcv -ge 0 -and ($cLo + $iRcv) -le $cHi) { Safe-DateStr $rows[$r, ($cLo + $iRcv)] } else { "" }
                            if ($rcv -and ($rcv -gt $lastRcv)) { $lastRcv = $rcv }

                            $szVal = 0
                            if ($iSize -ge 0 -and ($cLo + $iSize) -le $cHi -and $null -ne $rows[$r, ($cLo + $iSize)]) {
                                try { $szVal = [int]$rows[$r, ($cLo + $iSize)] } catch { $szVal = 0 }
                            }

                            $unreadVal = $false
                            if ($iUnrd -ge 0 -and ($cLo + $iUnrd) -le $cHi -and $null -ne $rows[$r, ($cLo + $iUnrd)]) {
                                try { $unreadVal = [bool]$rows[$r, ($cLo + $iUnrd)] } catch { $unreadVal = $false }
                            }

                            $attachVal = $false
                            if ($iAtt -ge 0 -and ($cLo + $iAtt) -le $cHi -and $null -ne $rows[$r, ($cLo + $iAtt)]) {
                                try { $attachVal = [bool]$rows[$r, ($cLo + $iAtt)] } catch { $attachVal = $false }
                            }

                            $impStr = "normal"
                            if ($iImp -ge 0 -and ($cLo + $iImp) -le $cHi -and $null -ne $rows[$r, ($cLo + $iImp)]) {
                                $ir = $rows[$r, ($cLo + $iImp)]
                                if ($ir -eq 2) { $impStr = "high" } elseif ($ir -eq 0) { $impStr = "low" }
                            }

                            $mcls = if ($iMcls -ge 0 -and ($cLo + $iMcls) -le $cHi -and $null -ne $rows[$r, ($cLo + $iMcls)]) { [string]$rows[$r, ($cLo + $iMcls)] } else { "IPM.Note" }
                            $topic = if ($iTopic -ge 0 -and ($cLo + $iTopic) -le $cHi -and $null -ne $rows[$r, ($cLo + $iTopic)]) { [string]$rows[$r, ($cLo + $iTopic)] } else { "" }
                            $inet = if ($iInet -ge 0 -and ($cLo + $iInet) -le $cHi -and $null -ne $rows[$r, ($cLo + $iInet)]) { [string]$rows[$r, ($cLo + $iInet)] } else { "" }

                            [void]$batch.Add(@{
                                entry_id = $eid
                                subject = $subj
                                sender_name = $sname
                                sender_email = $finalEmail
                                received_time = $rcv
                                size_bytes = $szVal
                                unread = $unreadVal
                                has_attachments = $attachVal
                                message_class = $mcls
                                conversation_topic = $topic
                                internet_message_id = $inet
                                importance = $impStr
                            })
                            $folderScanned++
                            $globalScanned++
                        }
                    } else {
                        # Fallback to GetNextRow if GetArray returned non-2D array
                        $useGetArray = $false
                    }
                }

                if (-not $useGetArray) {
                    $taken = 0
                    while ((-not $table.EndOfTable) -and ($taken -lt $take)) {
                        $row = $table.GetNextRow()
                        if ($null -eq $row) { break }
                        $vals = $row.GetValues()
                        if ($null -eq $vals) { continue }
                        $eid = if ($iEid -ge 0 -and $iEid -lt $vals.Length -and $null -ne $vals[$iEid]) { [string]$vals[$iEid] } else { "" }
                        if (-not $eid) { continue }

                        $subj = if ($iSubj -ge 0 -and $iSubj -lt $vals.Length -and $null -ne $vals[$iSubj]) { [string]$vals[$iSubj] } else { "" }
                        $sname = if ($iSname -ge 0 -and $iSname -lt $vals.Length -and $null -ne $vals[$iSname]) { [string]$vals[$iSname] } else { "" }
                        if (-not $sname -and $iPname -ge 0 -and $iPname -lt $vals.Length -and $null -ne $vals[$iPname]) { $sname = [string]$vals[$iPname] }
                        $smtp = if ($iPsmtp -ge 0 -and $iPsmtp -lt $vals.Length -and $null -ne $vals[$iPsmtp]) { [string]$vals[$iPsmtp] } else { "" }
                        $smail = if ($iPmail -ge 0 -and $iPmail -lt $vals.Length -and $null -ne $vals[$iPmail]) { [string]$vals[$iPmail] } else { "" }
                        $finalEmail = if ($smtp -and $smtp.Contains("@")) { $smtp } elseif ($smail -and $smail.Contains("@")) { $smail } else { "" }
                        $rcv = if ($iRcv -ge 0 -and $iRcv -lt $vals.Length) { Safe-DateStr $vals[$iRcv] } else { "" }
                        if ($rcv -and ($rcv -gt $lastRcv)) { $lastRcv = $rcv }
                        $szVal = 0; if ($iSize -ge 0 -and $iSize -lt $vals.Length -and $null -ne $vals[$iSize]) { try { $szVal = [int]$vals[$iSize] } catch {} }
                        $unreadVal = $false; if ($iUnrd -ge 0 -and $iUnrd -lt $vals.Length -and $null -ne $vals[$iUnrd]) { try { $unreadVal = [bool]$vals[$iUnrd] } catch {} }
                        $attachVal = $false; if ($iAtt -ge 0 -and $iAtt -lt $vals.Length -and $null -ne $vals[$iAtt]) { try { $attachVal = [bool]$vals[$iAtt] } catch {} }
                        $impStr = "normal"
                        if ($iImp -ge 0 -and $iImp -lt $vals.Length -and $null -ne $vals[$iImp]) {
                            if ($vals[$iImp] -eq 2) { $impStr = "high" } elseif ($vals[$iImp] -eq 0) { $impStr = "low" }
                        }
                        $mcls = if ($iMcls -ge 0 -and $iMcls -lt $vals.Length -and $null -ne $vals[$iMcls]) { [string]$vals[$iMcls] } else { "IPM.Note" }
                        $topic = if ($iTopic -ge 0 -and $iTopic -lt $vals.Length -and $null -ne $vals[$iTopic]) { [string]$vals[$iTopic] } else { "" }
                        $inet = if ($iInet -ge 0 -and $iInet -lt $vals.Length -and $null -ne $vals[$iInet]) { [string]$vals[$iInet] } else { "" }

                        [void]$batch.Add(@{
                            entry_id = $eid; subject = $subj; sender_name = $sname; sender_email = $finalEmail
                            received_time = $rcv; size_bytes = $szVal; unread = $unreadVal; has_attachments = $attachVal
                            message_class = $mcls; conversation_topic = $topic; internet_message_id = $inet; importance = $impStr
                        })
                        $taken++
                        $folderScanned++
                        $globalScanned++
                    }
                }

                if ($batch.Count -gt 0) {
                    Emit-Line "MAILOPS_BATCH:" @{ folder_entry_id = $fEid; folder_path = [string]$finfo.path; items = @($batch) }
                } else {
                    break
                }
                if ($maxMessages -gt 0 -and $globalScanned -ge $maxMessages) { $capReached = $true; break }
            }

            Emit-Line "MAILOPS_FOLDER_DONE:" @{
                folder_entry_id = $fEid; folder_path = [string]$finfo.path
                scanned = $folderScanned; completed = (-not $capReached); last_received_time = $lastRcv
            }
        } catch {
            Emit-Line "MAILOPS_FOLDER_ERR:" @{ folder_entry_id = $fEid; folder_path = [string]$finfo.path; error = $_.Exception.Message }
        }
    }

    Emit-Line "MAILOPS_DONE:" @{ total_scanned = $globalScanned; cap_reached = $capReached; skipped_folders = $skippedFolders }
} catch {
    Emit-Line "MAILOPS_ERR:" @{ error = $_.Exception.Message }
    exit 1
}
"""


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _connect_db(read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=5.0)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn
    conn = sqlite3.connect(str(DB_PATH), timeout=60.0)
    conn.execute("PRAGMA busy_timeout=60000")
    try:
        conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.OperationalError:
        pass
    return conn


def _with_db_write(fn: Callable[[sqlite3.Connection], Any], retries: int = 8) -> Any:
    """Open a short-lived SQLite connection, run fn(conn), commit, and close immediately."""
    delay = 0.25
    for attempt in range(retries):
        conn: sqlite3.Connection | None = None
        try:
            with _DB_WRITE_LOCK:
                conn = _connect_db(read_only=False)
                result = fn(conn)
                conn.commit()
                return result
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and attempt < retries - 1:
                time.sleep(delay)
                delay = min(delay * 1.8, 3.0)
                continue
            raise
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def _ensure_tables() -> None:
    global _TABLES_INITIALIZED
    if _TABLES_INITIALIZED:
        return

    def _init(conn: sqlite3.Connection) -> None:
        conn.execute("""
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
        """)
        conn.execute("""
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
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_outlook_map_inet ON outlook_item_map(internet_message_id)")

    _with_db_write(_init)
    _TABLES_INITIALIZED = True


def _table_schema(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return [
            {
                "name": str(r[1]),
                "type": str(r[2] or "").upper(),
                "notnull": bool(r[3]),
                "default": r[4],
                "pk": bool(r[5]),
            }
            for r in rows
        ]
    except Exception:
        return []


def _fill_required(row: dict[str, Any], schema: list[dict[str, Any]]) -> dict[str, Any]:
    for col in schema:
        cname = col["name"]
        if col["pk"] or cname in row:
            continue
        if col["notnull"] and col["default"] is None:
            ctype = col["type"]
            if any(t in ctype for t in ("INT", "REAL", "NUM", "FLOAT", "BOOL")):
                row[cname] = 0
            else:
                row[cname] = ""
    return row


def _ensure_mailbox(conn: sqlite3.Connection, store_name: str, store_id: str) -> int | None:
    schema = _table_schema(conn, "mailboxes")
    col_map = {c["name"]: c for c in schema}
    if not col_map:
        return None
    name_col = "display_name" if "display_name" in col_map else ("name" if "name" in col_map else None)
    addr_col = next((c for c in ("email_address", "address", "upn") if c in col_map), None)
    for c in (name_col, addr_col):
        if c:
            r = conn.execute(f"SELECT id FROM mailboxes WHERE {c} = ? LIMIT 1", (store_name,)).fetchone()
            if r:
                return int(r[0])
    now = _now_iso()
    row: dict[str, Any] = {}
    if name_col:
        row[name_col] = store_name
    if addr_col:
        row[addr_col] = store_name if "@" in store_name else f"{store_name.lower().replace(' ', '.')}@outlook.local"
    for k, v in [
        ("mailbox_type", "shared" if "scheduling" in store_name.lower() else "user"),
        ("role", "source"),
        ("external_id", store_id or store_name),
        ("graph_id", store_id or store_name),
        ("is_demo", 0),
        ("created_at", now),
        ("updated_at", now),
    ]:
        if k in col_map and (k not in ("mailbox_type", "role") or col_map[k]["default"] is None):
            row[k] = v
    row = _fill_required(row, schema)
    if not row:
        return None
    cur = conn.execute(
        f"INSERT INTO mailboxes ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
        tuple(row.values()),
    )
    return int(cur.lastrowid)


def _ensure_folder(conn: sqlite3.Connection, mailbox_id: int | None, feid: str, name: str, path: str, cnt: int) -> int | None:
    schema = _table_schema(conn, "folders")
    col_map = {c["name"]: c for c in schema}
    if not col_map:
        return None
    for c, v in [("external_id", feid), ("graph_id", feid), ("full_path", path), ("path", path)]:
        if c in col_map:
            r = conn.execute(f"SELECT id FROM folders WHERE {c} = ? LIMIT 1", (v,)).fetchone()
            if r:
                return int(r[0])
    now = _now_iso()
    row: dict[str, Any] = {}
    if mailbox_id is not None and "mailbox_id" in col_map:
        row["mailbox_id"] = mailbox_id
    if "display_name" in col_map:
        row["display_name"] = name
    elif "name" in col_map:
        row["name"] = name
    if "full_path" in col_map:
        row["full_path"] = path
    elif "path" in col_map:
        row["path"] = path
    for k, v in [
        ("external_id", feid),
        ("graph_id", feid),
        ("folder_type", "source"),
        ("is_proposed", 0),
        ("total_item_count", cnt),
        ("item_count", cnt),
        ("unread_item_count", 0),
        ("is_demo", 0),
        ("created_at", now),
        ("updated_at", now),
    ]:
        if k in col_map and (k != "folder_type" or col_map[k]["default"] is None):
            row[k] = v
    row = _fill_required(row, schema)
    if not row:
        return None
    cur = conn.execute(
        f"INSERT INTO folders ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
        tuple(row.values()),
    )
    return int(cur.lastrowid)


def _insert_batch(
    conn: sqlite3.Connection, mschema: list[dict[str, Any]], store_name: str, store_id: str,
    mailbox_id: int | None, folder_id: int | None, feid: str, fpath: str,
    items: list[dict[str, Any]],
) -> tuple[int, int, str]:
    now = _now_iso()
    col_map = {c["name"]: c for c in mschema}
    eids = [str(it.get("entry_id") or "").strip() for it in items]
    eids = [e for e in eids if e]
    existing_eids: set[str] = set()
    if eids:
        ph = ",".join("?" for _ in eids)
        existing_eids = {
            r[0] for r in conn.execute(
                f"SELECT outlook_entry_id FROM outlook_item_map WHERE outlook_entry_id IN ({ph})",
                eids,
            ).fetchall()
        }

    inets = [str(it.get("internet_message_id") or "").strip() for it in items]
    inets = [x for x in inets if x]
    existing_inets: set[str] = set()
    if inets:
        ph = ",".join("?" for _ in inets)
        existing_inets = {
            r[0] for r in conn.execute(
                f"SELECT internet_message_id FROM outlook_item_map WHERE store_name = ? AND internet_message_id IN ({ph})",
                [store_name, *inets],
            ).fetchall()
        }

    ins = 0
    skp = 0
    first_err = ""
    map_rows: list[tuple[Any, ...]] = []

    for it in items:
        eid = str(it.get("entry_id") or "").strip()
        if not eid:
            continue
        inet = str(it.get("internet_message_id") or "").strip()
        if eid in existing_eids or (inet and inet in existing_inets):
            skp += 1
            continue

        existing_eids.add(eid)
        if inet:
            existing_inets.add(inet)

        subj = str(it.get("subject") or "(No Subject)")
        sname = str(it.get("sender_name") or "")
        semail = str(it.get("sender_email") or (sname if "@" in sname else ""))
        sdom = semail.split("@", 1)[1].lower() if "@" in semail else ""
        rcv = str(it.get("received_time") or now)
        sz = int(it.get("size_bytes") or 0)
        topic = str(it.get("conversation_topic") or subj)
        h = hashlib.sha256(f"{store_name}|{inet or eid}".encode("utf-8", errors="ignore")).hexdigest()[:32]

        mid: int | None = None
        if col_map:
            row: dict[str, Any] = {}
            mapping = {
                "mailbox_id": mailbox_id or 0,
                "folder_id": folder_id or 0,
                "source_folder_id": folder_id or 0,
                "external_id": eid,
                "graph_id": eid,
                "internet_message_id": inet or f"outlook-{h}",
                "subject": subj,
                "sender_name": sname,
                "sender_email": semail,
                "sender_address": semail,
                "sender_domain": sdom,
                "recipients": "",
                "to_recipients": "",
                "received_at": rcv,
                "received_datetime": rcv,
                "received_date": rcv,
                "sent_at": rcv,
                "size_bytes": sz,
                "is_read": 0 if it.get("unread") else 1,
                "has_attachments": 1 if it.get("has_attachments") else 0,
                "importance": str(it.get("importance") or "normal"),
                "conversation_topic": topic,
                "conversation_id": hashlib.md5(topic.encode("utf-8", errors="ignore")).hexdigest()[:24],
                "folder_path": fpath,
                "source_folder_path": fpath,
                "message_class": str(it.get("message_class") or "IPM.Note"),
                "body_preview": "[Live Outlook COM Metadata]",
                "is_demo": 0,
                "created_at": now,
                "updated_at": now,
            }
            for k, v in mapping.items():
                if k in col_map and v is not None:
                    row[k] = v
            for status_col, fallback in [
                ("classification_status", "unclassified"),
                ("migration_status", "not_started"),
            ]:
                if status_col in col_map and col_map[status_col]["default"] is None:
                    row[status_col] = fallback
            row = _fill_required(row, mschema)
            if row:
                try:
                    cur = conn.execute(
                        f"INSERT OR IGNORE INTO messages ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                        tuple(row.values()),
                    )
                    if cur.lastrowid:
                        mid = int(cur.lastrowid)
                except Exception as exc:
                    if not first_err:
                        first_err = f"messages insert error: {exc}"

        map_rows.append((eid, store_name, store_id, feid, fpath, inet, mid, rcv, sz, now))
        ins += 1

    if map_rows:
        conn.executemany(
            """INSERT OR IGNORE INTO outlook_item_map
            (outlook_entry_id, store_name, store_id, folder_entry_id, folder_path,
             internet_message_id, message_id, received_time, size_bytes, indexed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            map_rows,
        )
    return ins, skp, first_err


def purge_demo_data() -> dict[str, Any]:
    """Clear seeded dummy/demo tables and lock MailOps into Live Outlook Mode."""
    LIVE_FLAG.parent.mkdir(parents=True, exist_ok=True)
    LIVE_FLAG.write_text(f"live_mode_enabled={_now_iso()}\n", encoding="utf-8")

    cleared: dict[str, int] = {}
    if DB_PATH.exists():
        _ensure_tables()
        data_tables = [
            "migration_items", "migration_jobs", "classifications", "classification_runs",
            "message_tags", "attachments", "proposed_folders", "conversations", "threads",
            "messages", "folders", "mailboxes",
            "outlook_item_map", "outlook_scan_checkpoints",
        ]

        def _do_purge(conn: sqlite3.Connection) -> None:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            conn.execute("PRAGMA foreign_keys=OFF")
            for tbl in data_tables:
                if tbl in tables:
                    cnt = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                    conn.execute(f"DELETE FROM {tbl}")
                    cleared[tbl] = int(cnt or 0)
            conn.execute("PRAGMA foreign_keys=ON")

        _with_db_write(_do_purge)

    if PURGE_FLAG.exists():
        try:
            PURGE_FLAG.unlink()
        except Exception:
            pass

    with _LOCK:
        _STATE.update({
            "status": "idle",
            "messages_scanned": 0,
            "messages_inserted": 0,
            "duplicates_skipped": 0,
            "folders_discovered": 0,
            "folders_completed": 0,
            "errors": 0,
            "last_error": "",
            "last_message": "Demo data purged! Live Outlook Mode active — click Start Read-Only Inventory Scan.",
        })
    return {"ok": True, "cleared": cleared, "state": get_scanner_status()}


def _consume_pending_purge() -> None:
    if PURGE_FLAG.exists() and _STATE.get("status") != "running":
        try:
            purge_demo_data()
        except Exception:
            pass


def _scan_worker(store_name: str, sync_mode: str, max_messages: int, exclude_system: bool) -> None:
    global _PROC
    scan_t0: float | None = None
    extra_output: list[str] = []
    ps_file: Path | None = None
    params_file: Path | None = None

    try:
        _consume_pending_purge()
        _ensure_tables()

        def _load_init(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], list[str]]:
            schema = _table_schema(conn, "messages")
            cids: list[str] = []
            if sync_mode == "incremental":
                cids = [
                    r[0] for r in conn.execute(
                        "SELECT folder_entry_id FROM outlook_scan_checkpoints WHERE store_name = ? AND status = 'completed'",
                        (store_name,),
                    ).fetchall()
                ]
            return schema, cids

        mschema, completed_ids = _with_db_write(_load_init)

        params = {
            "store_name": store_name,
            "max_messages": int(max_messages),
            "batch_size": 500,
            "exclude_folders": DEFAULT_EXCLUDE if exclude_system else [],
            "skip_completed": sync_mode == "incremental",
            "completed_folder_ids": completed_ids,
        }

        # Write script and params to %TEMP% files so Windows command line stays short (< 200 chars),
        # completely eliminating [WinError 206] "The filename or extension is too long".
        tmp_dir = Path(tempfile.gettempdir())
        run_tag = f"mailops_scan_{os.getpid()}_{int(time.time() * 1000)}"
        ps_file = tmp_dir / f"{run_tag}.ps1"
        params_file = tmp_dir / f"{run_tag}.json"
        ps_file.write_text(PS_SCAN_TEMPLATE, encoding="utf-8")
        params_file.write_text(json.dumps(params), encoding="utf-8")

        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy", "Bypass",
            "-STA",
            "-File", str(ps_file),
            "-ParamsFile", str(params_file),
        ]

        store_id = ""
        mailbox_id: int | None = None
        fmap: dict[str, int | None] = {}

        # Merge stderr into stdout so PowerShell can never deadlock on a full stderr buffer
        # and any unexpected PowerShell/COM error is surfaced cleanly in the UI.
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        with _LOCK:
            _PROC = proc
        assert proc.stdout is not None
        for raw in proc.stdout:
            if _STOP.is_set():
                try:
                    proc.terminate()
                except Exception:
                    pass
                break
            line = raw.strip()
            if not line:
                continue
            if line.startswith("MAILOPS_META:"):
                m = json.loads(line[13:])
                store_id = str(m.get("store_id") or "")
                mailbox_id = _with_db_write(lambda c: _ensure_mailbox(c, store_name, store_id))
                scan_t0 = time.time()
                with _LOCK:
                    _STATE["folders_discovered"] = int(m.get("folder_count") or 0)
                    _STATE["last_message"] = f"Discovered {_STATE['folders_discovered']} mail folders in {store_name}."
            elif line.startswith("MAILOPS_FOLDER_SKIP:"):
                with _LOCK:
                    _STATE["folders_completed"] += 1
            elif line.startswith("MAILOPS_FOLDER:"):
                f = json.loads(line[15:])
                feid = str(f.get("folder_entry_id") or "")
                fpath = str(f.get("folder_path") or "")
                fname = str(f.get("folder_name") or fpath)
                icnt = int(f.get("item_count") or 0)

                def _save_folder(conn: sqlite3.Connection) -> int | None:
                    fid = _ensure_folder(conn, mailbox_id, feid, fname, fpath, icnt)
                    conn.execute(
                        """INSERT INTO outlook_scan_checkpoints (store_name, folder_entry_id, folder_path, status, items_total, items_scanned, updated_at)
                        VALUES (?, ?, ?, 'in_progress', ?, 0, ?)
                        ON CONFLICT(store_name, folder_entry_id) DO UPDATE SET status='in_progress', items_total=excluded.items_total, updated_at=excluded.updated_at""",
                        (store_name, feid, fpath, icnt, _now_iso()),
                    )
                    return fid

                fmap[feid] = _with_db_write(_save_folder)
                with _LOCK:
                    _STATE["current_folder"] = f"{fpath} ({icnt:,} items)"
            elif line.startswith("MAILOPS_BATCH:"):
                if scan_t0 is None:
                    scan_t0 = time.time()
                b = json.loads(line[14:])
                feid = str(b.get("folder_entry_id") or "")
                fpath = str(b.get("folder_path") or "")
                items = b.get("items") or []
                ins, skp, batch_err = _with_db_write(
                    lambda c: _insert_batch(c, mschema, store_name, store_id, mailbox_id, fmap.get(feid), feid, fpath, items)
                )
                elapsed = max(0.1, time.time() - scan_t0)
                with _LOCK:
                    _STATE["messages_scanned"] += len(items)
                    _STATE["messages_inserted"] += ins
                    _STATE["duplicates_skipped"] += skp
                    _STATE["rate_per_sec"] = round(_STATE["messages_scanned"] / elapsed, 1)
                    if batch_err:
                        _STATE["errors"] += 1
                        _STATE["last_error"] = batch_err
                    _STATE["last_message"] = f"Scanning {fpath}: {_STATE['messages_scanned']:,} scanned ({_STATE['messages_inserted']:,} indexed)"
            elif line.startswith("MAILOPS_FOLDER_DONE:"):
                fd = json.loads(line[20:])
                st = "completed" if fd.get("completed") else "partial"
                _with_db_write(
                    lambda c: c.execute(
                        "UPDATE outlook_scan_checkpoints SET status=?, items_scanned=?, last_received_time=?, updated_at=? WHERE store_name=? AND folder_entry_id=?",
                        (st, int(fd.get("scanned") or 0), str(fd.get("last_received_time") or ""), _now_iso(), store_name, str(fd.get("folder_entry_id") or "")),
                    )
                )
                if st == "completed":
                    with _LOCK:
                        _STATE["folders_completed"] += 1
            elif line.startswith("MAILOPS_FOLDER_ERR:"):
                fe = json.loads(line[19:])
                err_txt = f"{fe.get('folder_path')}: {fe.get('error')}"
                with _LOCK:
                    _STATE["errors"] += 1
                    _STATE["last_error"] = err_txt
                    _STATE["last_message"] = f"Folder warning ({err_txt})"
            elif line.startswith("MAILOPS_ERR:"):
                er = json.loads(line[12:])
                err_txt = str(er.get("error") or "Outlook COM error")
                with _LOCK:
                    _STATE["status"] = "error"
                    _STATE["errors"] += 1
                    _STATE["last_error"] = err_txt
                    _STATE["last_message"] = err_txt
            elif line.startswith("MAILOPS_DONE:"):
                dn = json.loads(line[13:])
                cap = " (safety cap reached)" if dn.get("cap_reached") else ""
                skipped_f = int(dn.get("skipped_folders") or 0)
                with _LOCK:
                    _STATE["status"] = "completed"
                    _STATE["finished_at"] = _now_iso()
                    if _STATE["messages_scanned"] == 0 and skipped_f > 0 and sync_mode == "incremental":
                        _STATE["last_message"] = (
                            f"All {skipped_f} folders were already checkpointed. "
                            "Click 'Reset Checkpoints' or switch Sync Mode to 'Full Rescan' to scan again."
                        )
                    else:
                        err_suffix = f" | {_STATE['errors']} error(s) — last: {_STATE['last_error']}" if _STATE["errors"] > 0 else ""
                        _STATE["last_message"] = (
                            f"Scan complete{cap}: {_STATE['messages_scanned']:,} scanned, "
                            f"{_STATE['messages_inserted']:,} indexed, {_STATE['duplicates_skipped']:,} dupes skipped.{err_suffix}"
                        )
            else:
                if len(extra_output) < 8:
                    extra_output.append(line)

        rc = proc.wait(timeout=15)
        with _LOCK:
            if _STOP.is_set():
                _STATE["status"] = "paused"
                _STATE["finished_at"] = _now_iso()
                _STATE["last_message"] = "Scan paused. Checkpoints saved to SQLite."
            elif rc != 0 and _STATE["status"] != "error":
                detail = " | ".join(extra_output[:3]) or f"PowerShell exited with code {rc}"
                _STATE["status"] = "error"
                _STATE["errors"] += 1
                _STATE["last_error"] = detail
                _STATE["finished_at"] = _now_iso()
                _STATE["last_message"] = f"Outlook COM bridge error: {detail}"
            elif _STATE["status"] == "running":
                _STATE["status"] = "completed"
                _STATE["finished_at"] = _now_iso()
                if extra_output and _STATE["messages_scanned"] == 0:
                    _STATE["last_error"] = " | ".join(extra_output[:3])
    except Exception as exc:
        with _LOCK:
            _STATE["status"] = "error"
            _STATE["errors"] += 1
            _STATE["last_error"] = str(exc)
            _STATE["finished_at"] = _now_iso()
            _STATE["last_message"] = f"Scanner error: {exc}"
    finally:
        with _LOCK:
            _PROC = None
        for tmp_path in (ps_file, params_file):
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass


def get_scanner_status() -> dict[str, Any]:
    _consume_pending_purge()
    cp = {
        "total_folders": 0,
        "completed_folders": 0,
        "indexed_outlook_items": 0,
        "live_messages_in_db": 0,
        "live_mode": LIVE_FLAG.exists(),
    }
    if DB_PATH.exists():
        conn: sqlite3.Connection | None = None
        try:
            conn = _connect_db(read_only=True)
            try:
                r1 = conn.execute("SELECT COUNT(*), SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) FROM outlook_scan_checkpoints").fetchone()
                cp["total_folders"] = int(r1[0] or 0)
                cp["completed_folders"] = int(r1[1] or 0)
            except Exception:
                pass
            try:
                r2 = conn.execute("SELECT COUNT(*) FROM outlook_item_map").fetchone()
                cp["indexed_outlook_items"] = int(r2[0] or 0)
            except Exception:
                pass
            try:
                r3 = conn.execute("SELECT COUNT(*) FROM messages").fetchone()
                cp["live_messages_in_db"] = int(r3[0] or 0)
            except Exception:
                pass
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    with _LOCK:
        snap = dict(_STATE)
    snap["checkpoints"] = cp
    return snap


def start_scan(store_name: str, sync_mode: str = "incremental", max_messages: int = 5000, exclude_system: bool = True) -> dict[str, Any]:
    global _WORKER
    store_name = (store_name or "").strip()
    if not store_name:
        return {"ok": False, "error": "Select an Outlook mailbox store first."}
    with _LOCK:
        if _STATE["status"] == "running" and _WORKER is not None and _WORKER.is_alive():
            return {"ok": False, "error": "An Outlook scan is already running. Click Pause first if you want to restart it."}
        _STOP.clear()
        _STATE.update({
            "status": "running", "store_name": store_name, "sync_mode": sync_mode,
            "max_messages": int(max_messages), "started_at": _now_iso(), "finished_at": None,
            "current_folder": "Connecting to Classic Outlook...", "folders_discovered": 0,
            "folders_completed": 0, "messages_scanned": 0, "messages_inserted": 0,
            "duplicates_skipped": 0, "errors": 0, "last_error": "", "rate_per_sec": 0.0,
            "last_message": f"Starting live read-only scan on {store_name}...",
        })
    _WORKER = threading.Thread(target=_scan_worker, args=(store_name, sync_mode, int(max_messages), bool(exclude_system)), daemon=True)
    _WORKER.start()
    return {"ok": True, "state": get_scanner_status()}


def pause_scan() -> dict[str, Any]:
    _STOP.set()
    with _LOCK:
        if _PROC is not None:
            try:
                _PROC.terminate()
            except Exception:
                pass
        if _STATE["status"] == "running" and (_WORKER is None or not _WORKER.is_alive()):
            _STATE["status"] = "paused"
            _STATE["last_message"] = "Reset stale scan state. Ready to scan."
    return {"ok": True, "state": get_scanner_status()}


def reset_checkpoints(store_name: str = "") -> dict[str, Any]:
    if DB_PATH.exists():
        _ensure_tables()
        if store_name:
            _with_db_write(lambda c: c.execute("DELETE FROM outlook_scan_checkpoints WHERE store_name = ?", (store_name,)))
        else:
            _with_db_write(lambda c: c.execute("DELETE FROM outlook_scan_checkpoints"))
    return {"ok": True, "state": get_scanner_status()}


def handle_api_get(path: str) -> tuple[int, dict[str, Any]] | None:
    if path.split("?", 1)[0].rstrip("/") == "/api/v1/outlook/scanner/status":
        return 200, get_scanner_status()
    return None


def handle_api_post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    p = payload or {}
    if clean == "/api/v1/outlook/scanner/start":
        return 200, start_scan(
            store_name=str(p.get("store_name") or ""),
            sync_mode=str(p.get("sync_mode") or "incremental"),
            max_messages=int(p.get("max_messages") if p.get("max_messages") is not None else 5000),
            exclude_system=bool(p.get("exclude_system", True)),
        )
    if clean == "/api/v1/outlook/scanner/pause":
        return 200, pause_scan()
    if clean == "/api/v1/outlook/scanner/reset":
        return 200, reset_checkpoints(str(p.get("store_name") or ""))
    if clean == "/api/v1/outlook/scanner/purge-demo":
        return 200, purge_demo_data()
    return None
'''


OUTLOOK_SCANNER_JS = r'''// MailOps Outlook Read-Only Inventory Scanner UI (Milestone 2 - Live Data Edition)

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
  return data;
}

function fmt(v) {
  return Number(v ?? 0).toLocaleString();
}

export function mountOutlookScanner(container, getSelectedStoreFn) {
  if (!container) return;

  container.innerHTML = [
    '<div style="margin-top:16px;padding-top:14px;border-top:1px solid #cbd5e1;">',
    '  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">',
    '    <div>',
    '      <h4 style="margin:0 0 2px 0;">Milestone 2: Live Read-Only Outlook Inventory Scanner (50,000+ Scale)</h4>',
    '      <p style="margin:0;font-size:12px;opacity:0.85;">Streams MAPI GetTable() headers directly into SQLite (no bodies/attachments downloaded). Checkpointed &amp; resumable.</p>',
    '    </div>',
    '    <div style="display:flex;gap:6px;align-items:center;">',
    '      <span id="ol-live-badge" style="padding:4px 10px;border-radius:999px;background:#dcfce7;color:#166534;font-size:12px;font-weight:600;">LIVE DATA</span>',
    '      <span id="ol-scan-badge" style="padding:4px 10px;border-radius:999px;background:#e2e8f0;font-size:12px;font-weight:600;">IDLE</span>',
    '    </div>',
    '  </div>',
    '  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;margin-bottom:12px;">',
    '    <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">',
    '      <span><strong>Sync Mode</strong></span>',
    '      <select id="ol-scan-mode">',
    '        <option value="incremental" selected>Incremental (Skip Completed Folders)</option>',
    '        <option value="full">Full Rescan (All Folders)</option>',
    '      </select>',
    '    </label>',
    '    <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">',
    '      <span><strong>Safety Cap (Messages)</strong></span>',
    '      <select id="ol-scan-cap">',
    '        <option value="250">250 (Quick Smoke Test)</option>',
    '        <option value="1000">1,000 (Initial Validation)</option>',
    '        <option value="5000" selected>5,000 (Fast Live Batch)</option>',
    '        <option value="25000">25,000 (Large Mailbox)</option>',
    '        <option value="0">Unlimited (50,000+ Full Inventory)</option>',
    '      </select>',
    '    </label>',
    '    <label style="display:flex;align-items:center;gap:8px;font-size:13px;padding-top:18px;">',
    '      <input id="ol-scan-exclude" type="checkbox" checked />',
    '      <span>Skip Deleted/Junk/System folders</span>',
    '    </label>',
    '  </div>',
    '  <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;">',
    '    <button id="ol-scan-start" class="btn btn-primary">Start Read-Only Inventory Scan</button>',
    '    <button id="ol-scan-pause" class="btn">Pause &amp; Save Checkpoint</button>',
    '    <button id="ol-scan-reset" class="btn">Reset Checkpoints</button>',
    '    <button id="ol-scan-purge" class="btn" style="border-color:#dc2626;color:#991b1b;">Clear Demo Data (Live Mode)</button>',
    '  </div>',
    '  <div style="background:#e2e8f0;border-radius:6px;height:10px;overflow:hidden;margin-bottom:10px;">',
    '    <div id="ol-scan-bar" style="height:100%;width:0%;background:#102746;transition:width 0.3s;"></div>',
    '  </div>',
    '  <div id="ol-scan-stats" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:8px;font-size:12px;margin-bottom:8px;"></div>',
    '  <div id="ol-scan-msg" style="font-size:12px;opacity:0.9;"></div>',
    '  <div id="ol-scan-err" style="font-size:12px;color:#991b1b;font-weight:600;margin-top:4px;"></div>',
    '</div>'
  ].join("\n");

  const liveBadge = container.querySelector("#ol-live-badge");
  const badge = container.querySelector("#ol-scan-badge");
  const bar = container.querySelector("#ol-scan-bar");
  const stats = container.querySelector("#ol-scan-stats");
  const msg = container.querySelector("#ol-scan-msg");
  const errEl = container.querySelector("#ol-scan-err");
  const modeSel = container.querySelector("#ol-scan-mode");
  const capSel = container.querySelector("#ol-scan-cap");
  const exclChk = container.querySelector("#ol-scan-exclude");
  let pollTimer = null;
  let inFlight = false;

  function stopPolling() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function schedulePoll() {
    stopPolling();
    if (!container.isConnected) return;
    pollTimer = setTimeout(refresh, 2000);
  }

  function statBox(label, val) {
    return '<div style="background:#f8fafc;padding:8px;border-radius:6px;border:1px solid #e2e8f0;"><div style="opacity:0.7;">' + label + '</div><strong>' + val + '</strong></div>';
  }

  function renderState(s) {
    if (!container.isConnected) {
      stopPolling();
      return;
    }
    const st = String(s.status || "idle").toUpperCase();
    badge.textContent = st;
    badge.style.background = st === "RUNNING" ? "#dbeafe" : st === "COMPLETED" ? "#dcfce7" : st === "ERROR" ? "#fee2e2" : "#e2e8f0";
    badge.style.color = st === "RUNNING" ? "#1d4ed8" : st === "COMPLETED" ? "#166534" : st === "ERROR" ? "#991b1b" : "#334155";

    const cp = s.checkpoints || {};
    liveBadge.textContent = cp.live_mode ? "LIVE MODE" : "DEMO + LIVE";
    liveBadge.style.background = cp.live_mode ? "#dcfce7" : "#fef3c7";
    liveBadge.style.color = cp.live_mode ? "#166534" : "#92400e";

    const fDisc = Number(s.folders_discovered || 0);
    const fDone = Number(s.folders_completed || 0);
    const pct = st === "COMPLETED" ? 100 : fDisc > 0 ? Math.min(99, Math.round((fDone / fDisc) * 100)) : 0;
    bar.style.width = pct + "%";

    stats.innerHTML = [
      statBox("Scanned", fmt(s.messages_scanned)),
      statBox("Indexed (SQLite)", fmt(s.messages_inserted)),
      statBox("Messages in DB", fmt(cp.live_messages_in_db)),
      statBox("Dupes Skipped", fmt(s.duplicates_skipped)),
      statBox("Folders", fmt(fDone) + " / " + fmt(fDisc)),
      statBox("Errors", fmt(s.errors)),
      statBox("Speed", fmt(s.rate_per_sec) + " msg/s")
    ].join("");

    msg.textContent = (s.current_folder ? "[" + s.current_folder + "] " : "") + (s.last_message || "");
    errEl.textContent = s.last_error ? ("Last error: " + s.last_error) : "";

    if (st === "RUNNING") {
      schedulePoll();
    } else {
      stopPolling();
    }
  }

  async function refresh() {
    if (inFlight || !container.isConnected) return;
    inFlight = true;
    try {
      const data = await apiJson("/api/v1/outlook/scanner/status");
      renderState(data);
    } catch (e) {
      errEl.textContent = "Scanner status error: " + e.message;
      stopPolling();
    } finally {
      inFlight = false;
    }
  }

  container.querySelector("#ol-scan-start").addEventListener("click", async () => {
    const storeName = typeof getSelectedStoreFn === "function" ? getSelectedStoreFn() : "";
    if (!storeName) {
      errEl.textContent = "Select a Source Mailbox Store above first (or click 1. Connect & Enumerate Outlook Stores).";
      return;
    }
    errEl.textContent = "";
    msg.textContent = "Starting read-only scan on " + storeName + "...";
    try {
      const res = await apiJson("/api/v1/outlook/scanner/start", {
        method: "POST",
        body: JSON.stringify({
          store_name: storeName,
          sync_mode: modeSel.value,
          max_messages: Number(capSel.value),
          exclude_system: exclChk.checked
        })
      });
      if (res.ok === false) throw new Error(res.error || "Unable to start scan");
      renderState(res.state);
    } catch (e) {
      errEl.textContent = "Start failed: " + e.message;
    }
  });

  container.querySelector("#ol-scan-pause").addEventListener("click", async () => {
    try {
      const res = await apiJson("/api/v1/outlook/scanner/pause", { method: "POST", body: "{}" });
      renderState(res.state);
    } catch (e) {
      errEl.textContent = "Pause failed: " + e.message;
    }
  });

  container.querySelector("#ol-scan-reset").addEventListener("click", async () => {
    const storeName = typeof getSelectedStoreFn === "function" ? getSelectedStoreFn() : "";
    try {
      const res = await apiJson("/api/v1/outlook/scanner/reset", {
        method: "POST",
        body: JSON.stringify({ store_name: storeName })
      });
      errEl.textContent = "";
      msg.textContent = "Checkpoints reset. Ready to scan.";
      renderState(res.state);
    } catch (e) {
      errEl.textContent = "Reset failed: " + e.message;
    }
  });

  container.querySelector("#ol-scan-purge").addEventListener("click", async () => {
    if (!window.confirm("Clear all demo/cached messages and switch MailOps to 100% live Outlook data?")) return;
    try {
      const res = await apiJson("/api/v1/outlook/scanner/purge-demo", { method: "POST", body: "{}" });
      renderState(res.state);
    } catch (e) {
      errEl.textContent = "Purge failed: " + e.message;
    }
  });

  refresh();
}
'''


OUTLOOK_JS = r'''// MailOps Classic Outlook COM Integration Panel (Milestones 1 & 2 - Persistent Stores)
import { mountOutlookScanner } from "./outlook_scanner.js?v=m4";

const PREFS_KEY = "mailops_outlook_prefs_v1";

function loadPrefs() {
  try {
    const raw = window.localStorage.getItem(PREFS_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function savePrefs(patch) {
  try {
    const cur = loadPrefs();
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ ...cur, ...patch }));
  } catch {
    // Ignore storage quota errors
  }
}

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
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

export async function mountOutlookPanel(container) {
  if (!container) return;

  container.innerHTML = [
    '<div class="card" style="padding:18px;border:2px solid #102746;margin-bottom:16px;">',
    '  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px;">',
    '    <div>',
    '      <h3 style="margin:0 0 4px 0;">Classic Outlook Desktop Connector (Primary - COM)</h3>',
    '      <p style="margin:0;font-size:13px;opacity:0.85;">Uses your authenticated Classic Outlook profile directly. No Graph credentials required. Read-only mode enforced.</p>',
    '    </div>',
    '    <span style="padding:4px 10px;border-radius:999px;background:#dbeafe;color:#1d4ed8;font-size:12px;font-weight:600;">READ-ONLY COM</span>',
    '  </div>',
    '  <div id="ol-env" style="font-size:12px;opacity:0.85;margin-bottom:12px;">Checking portable Python COM bridge...</div>',
    '  <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;">',
    '    <button id="ol-btn-connect" class="btn btn-primary">1. Connect &amp; Enumerate Outlook Stores</button>',
    '    <button id="ol-btn-folders" class="btn">2. Inspect Source Folders (Read-Only)</button>',
    '  </div>',
    '  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px;margin-bottom:12px;">',
    '    <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">',
    '      <span><strong>Source Mailbox Store</strong></span>',
    '      <select id="ol-source-store"><option value="">-- Click Connect to load stores --</option></select>',
    '    </label>',
    '    <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">',
    '      <span><strong>Authorized Shared Mailbox Store</strong></span>',
    '      <select id="ol-shared-store"><option value="">-- Click Connect to load stores --</option></select>',
    '    </label>',
    '  </div>',
    '  <div style="margin-bottom:12px;">',
    '    <button id="ol-btn-save" class="btn">Save Selected Stores</button>',
    '  </div>',
    '  <div id="ol-status" style="font-size:13px;margin-bottom:10px;"></div>',
    '  <div id="ol-folders-box" style="max-height:240px;overflow:auto;"></div>',
    '  <div id="ol-preview-box" style="margin-top:12px;max-height:240px;overflow:auto;"></div>',
    '  <div id="ol-scanner-slot"></div>',
    '</div>'
  ].join("\n");

  const envEl = container.querySelector("#ol-env");
  const statusEl = container.querySelector("#ol-status");
  const srcSel = container.querySelector("#ol-source-store");
  const shrSel = container.querySelector("#ol-shared-store");
  const foldersBox = container.querySelector("#ol-folders-box");
  const previewBox = container.querySelector("#ol-preview-box");
  const scannerSlot = container.querySelector("#ol-scanner-slot");

  const prefs = loadPrefs();
  let cachedStores = Array.isArray(prefs.stores) ? prefs.stores : [];
  let savedSource = String(prefs.source_store || "");
  let savedShared = String(prefs.shared_store || "");

  function populateSelect(sel, stores, preferred) {
    sel.innerHTML = '<option value="">-- Select Store --</option>';
    const seen = new Set();
    for (const s of stores) {
      const name = typeof s === "string" ? s : String(s.display_name || s.name || s.DisplayName || "");
      if (!name || seen.has(name)) continue;
      seen.add(name);
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      if (preferred && name === preferred) opt.selected = true;
      sel.appendChild(opt);
    }
    if (preferred && !seen.has(preferred)) {
      const opt = document.createElement("option");
      opt.value = preferred;
      opt.textContent = preferred;
      opt.selected = true;
      sel.appendChild(opt);
    }
  }

  if (cachedStores.length > 0 || savedSource || savedShared) {
    populateSelect(srcSel, cachedStores, savedSource);
    populateSelect(shrSel, cachedStores, savedShared);
  }

  srcSel.addEventListener("change", () => {
    savedSource = srcSel.value;
    savePrefs({ source_store: savedSource });
  });

  shrSel.addEventListener("change", () => {
    savedShared = shrSel.value;
    savePrefs({ shared_store: savedShared });
  });

  async function loadStatus() {
    try {
      const st = await apiJson("/api/v1/outlook/status");
      const cfg = st.config || st;
      const srvSource = cfg.source_store || cfg.source_store_name || cfg.source_mailbox || "";
      const srvShared = cfg.shared_store || cfg.shared_store_name || cfg.target_store || "";
      if (srvSource) savedSource = srvSource;
      if (srvShared) savedShared = srvShared;
      if (Array.isArray(st.stores) && st.stores.length > 0) {
        cachedStores = st.stores.map((s) => (typeof s === "string" ? s : String(s.display_name || s.name || s.DisplayName || ""))).filter(Boolean);
      }
      savePrefs({ stores: cachedStores, source_store: savedSource, shared_store: savedShared });
      if (cachedStores.length > 0 || savedSource || savedShared) {
        populateSelect(srcSel, cachedStores, savedSource);
        populateSelect(shrSel, cachedStores, savedShared);
      }
      const drv = st.driver || (st.pywin32_available ? "pywin32" : "PowerShell STA COM");
      envEl.textContent = "COM Driver: " + drv + (savedSource ? " | Source: " + savedSource : "") + (savedShared ? " | Shared: " + savedShared : "");
    } catch (e) {
      envEl.textContent = "Status check: " + e.message;
    }
  }

  container.querySelector("#ol-btn-connect").addEventListener("click", async () => {
    statusEl.textContent = "Connecting to Classic Outlook profile...";
    try {
      const res = await apiJson("/api/v1/outlook/connect", { method: "POST", body: "{}" });
      if (res.ok === false || res.error) throw new Error(res.error || "Failed to connect to Outlook");
      const stores = res.stores || (res.data && res.data.stores) || [];
      cachedStores = stores.map((s) => (typeof s === "string" ? s : String(s.display_name || s.name || s.DisplayName || ""))).filter(Boolean);
      const preferredSrc = savedSource || srcSel.value;
      const preferredShr = savedShared || shrSel.value;
      populateSelect(srcSel, cachedStores, preferredSrc);
      populateSelect(shrSel, cachedStores, preferredShr);
      savePrefs({ stores: cachedStores, source_store: srcSel.value, shared_store: shrSel.value });
      const profile = res.profile || res.profile_name || "Outlook";
      statusEl.textContent = "Connected! Found " + cachedStores.length + " Outlook stores (Profile: " + profile + ").";
    } catch (e) {
      statusEl.textContent = "Connection error: " + e.message;
    }
  });

  container.querySelector("#ol-btn-save").addEventListener("click", async () => {
    savedSource = srcSel.value;
    savedShared = shrSel.value;
    savePrefs({ stores: cachedStores, source_store: savedSource, shared_store: savedShared });
    try {
      const res = await apiJson("/api/v1/outlook/config", {
        method: "POST",
        body: JSON.stringify({
          source_store: savedSource,
          source_store_name: savedSource,
          shared_store: savedShared,
          shared_store_name: savedShared,
        })
      });
      if (res.ok === false || res.error) throw new Error(res.error || "Save failed");
      statusEl.textContent = "Saved Outlook store selection (persisted across reloads).";
    } catch (e) {
      statusEl.textContent = "Saved locally; backend config note: " + e.message;
    }
  });

  container.querySelector("#ol-btn-folders").addEventListener("click", async () => {
    const store = srcSel.value || savedSource;
    if (!store) { statusEl.textContent = "Select a Source Mailbox Store first."; return; }
    statusEl.textContent = "Enumerating folders in " + store + "...";
    foldersBox.innerHTML = "";
    try {
      const res = await apiJson("/api/v1/outlook/folders", {
        method: "POST",
        body: JSON.stringify({ store_name: store })
      });
      if (res.ok === false || res.error) throw new Error(res.error || "Folder enumeration failed");
      const folders = res.folders || (res.data && res.data.folders) || [];
      statusEl.textContent = "Found " + folders.length + " folders in " + store + ".";
      let html = '<table style="width:100%;border-collapse:collapse;font-size:12px;"><thead><tr><th style="text-align:left;padding:6px;border-bottom:1px solid #cbd5e1;">Folder Path</th><th style="text-align:right;padding:6px;border-bottom:1px solid #cbd5e1;">Items</th><th style="padding:6px;border-bottom:1px solid #cbd5e1;">Action</th></tr></thead><tbody>';
      for (const f of folders.slice(0, 80)) {
        html += '<tr><td style="padding:5px;border-bottom:1px solid #e2e8f0;">' + esc(f.path || f.name) + '</td><td style="padding:5px;text-align:right;border-bottom:1px solid #e2e8f0;">' + fmt(f.item_count) + '</td><td style="padding:5px;text-align:center;border-bottom:1px solid #e2e8f0;"><button class="btn ol-prev-btn" data-eid="' + esc(f.entry_id) + '" style="font-size:11px;padding:2px 8px;">Preview (25)</button></td></tr>';
      }
      html += '</tbody></table>';
      foldersBox.innerHTML = html;
      foldersBox.querySelectorAll(".ol-prev-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          previewBox.textContent = "Loading 25 MAPI GetTable() headers...";
          try {
            const p = await apiJson("/api/v1/outlook/preview", {
              method: "POST",
              body: JSON.stringify({ store_name: store, folder_entry_id: btn.dataset.eid, limit: 25 })
            });
            if (p.ok === false || p.error) throw new Error(p.error || "Preview failed");
            const items = p.items || (p.data && p.data.items) || [];
            let ph = '<div style="font-size:12px;font-weight:600;margin-bottom:6px;">Metadata Preview (' + items.length + ' items, no bodies downloaded)</div><table style="width:100%;border-collapse:collapse;font-size:12px;"><thead><tr><th style="text-align:left;padding:4px;border-bottom:1px solid #cbd5e1;">Received</th><th style="text-align:left;padding:4px;border-bottom:1px solid #cbd5e1;">Sender</th><th style="text-align:left;padding:4px;border-bottom:1px solid #cbd5e1;">Subject</th></tr></thead><tbody>';
            for (const it of items) {
              ph += '<tr><td style="padding:4px;border-bottom:1px solid #e2e8f0;white-space:nowrap;">' + esc(it.received_time) + '</td><td style="padding:4px;border-bottom:1px solid #e2e8f0;">' + esc(it.sender_name || it.sender_email) + '</td><td style="padding:4px;border-bottom:1px solid #e2e8f0;">' + esc(it.subject) + '</td></tr>';
            }
            ph += '</tbody></table>';
            previewBox.innerHTML = ph;
          } catch (err) {
            previewBox.textContent = "Preview error: " + err.message;
          }
        });
      });
    } catch (e) {
      statusEl.textContent = "Folder error: " + e.message;
    }
  });

  await loadStatus();
  mountOutlookScanner(scannerSlot, () => srcSel.value || savedSource);
}

export const renderOutlookPanel = mountOutlookPanel;
export default mountOutlookPanel;
'''


SQLITE_PATCH_TOKENS = (
    "_mailops_sqlite_connect",
    "_mailops_safe_connect",
    "_orig_sqlite_connect",
    "_mailops_timeout_patched",
    "_mailops_sqlite3",
)


def _strip_sqlite_monkeypatches(src: str) -> str:
    """AST-safely remove any injected sqlite3.connect monkey-patch blocks."""
    lines = src.splitlines(keepends=True)
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return src

    remove_indices: set[int] = set()
    for node in tree.body:
        start = getattr(node, "lineno", None)
        end = getattr(node, "end_lineno", None)
        if start is None or end is None:
            continue
        segment = "".join(lines[start - 1 : end])
        if any(tok in segment for tok in SQLITE_PATCH_TOKENS):
            for idx in range(start - 1, end):
                remove_indices.add(idx)

    cleaned: list[str] = []
    for idx, ln in enumerate(lines):
        if idx in remove_indices:
            continue
        if "MAILOPS_GLOBAL_SQLITE_LOCK_PATCH" in ln or "MAILOPS_SQLITE" in ln:
            continue
        cleaned.append(ln)
    return "".join(cleaned)


def _hoist_future_imports(src: str) -> str:
    """Ensure every `from __future__ import ...` sits at the very top of the file."""
    lines = src.splitlines(keepends=True)
    future_lines: list[str] = []
    other_lines: list[str] = []
    seen: set[str] = set()
    for ln in lines:
        if re.match(r"^\s*from\s+__future__\s+import\s+.+$", ln):
            key = ln.strip()
            if key not in seen:
                seen.add(key)
                future_lines.append(key + "\n")
        else:
            other_lines.append(ln)
    if not future_lines:
        return src
    header: list[str] = []
    idx = 0
    while idx < len(other_lines) and (
        other_lines[idx].startswith("#!") or "coding" in other_lines[idx]
    ):
        header.append(other_lines[idx])
        idx += 1
    return "".join(header) + "".join(future_lines) + "\n" + "".join(other_lines[idx:])


def patch_main_py() -> None:
    main_py = ROOT / "backend" / "main.py"
    if not main_py.exists():
        print("[WARN] backend/main.py not found")
        return

    src = main_py.read_text(encoding="utf-8")
    updated = _hoist_future_imports(src)
    updated = _strip_sqlite_monkeypatches(updated)

    if "outlook_scanner" not in updated:
        imp = "from backend import outlook_scanner as _outlook_scanner\n"
        if "outlook_client" in updated:
            updated = re.sub(r"(.*outlook_client.*\n)", r"\1" + imp, updated, count=1)
        else:
            lines = updated.splitlines(keepends=True)
            insert_at = 0
            for i, ln in enumerate(lines):
                if re.match(r"^\s*from\s+__future__\s+import\s+.+$", ln):
                    insert_at = i + 1
            lines.insert(insert_at, imp)
            updated = "".join(lines)

        def inject_method(code: str, method_name: str, hook_lines: list[str]) -> str:
            tree = ast.parse(code)
            target = None
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name == method_name:
                    target = node
                    break
            if not target or not target.body:
                return code
            lines = code.splitlines(keepends=True)
            insert_idx = target.body[0].lineno - 1
            indent = " " * target.body[0].col_offset
            block = "".join(indent + ln + "\n" for ln in hook_lines)
            lines.insert(insert_idx, block)
            return "".join(lines)

        get_hook = [
            "if self.path.startswith('/api/v1/outlook/scanner/'):",
            "    _res = _outlook_scanner.handle_api_get(self.path)",
            "    if _res is not None:",
            "        _code, _data = _res",
            "        _body = json.dumps(_data).encode('utf-8')",
            "        self.send_response(_code)",
            "        self.send_header('Content-Type', 'application/json')",
            "        self.send_header('Content-Length', str(len(_body)))",
            "        self.end_headers()",
            "        self.wfile.write(_body)",
            "        return",
        ]
        post_hook = [
            "if self.path.startswith('/api/v1/outlook/scanner/'):",
            "    _len = int(self.headers.get('Content-Length', '0') or 0)",
            "    _raw = self.rfile.read(_len).decode('utf-8', errors='replace') if _len > 0 else '{}'",
            "    try:",
            "        _payload = json.loads(_raw) if _raw.strip() else {}",
            "    except Exception:",
            "        _payload = {}",
            "    _res = _outlook_scanner.handle_api_post(self.path, _payload)",
            "    if _res is not None:",
            "        _code, _data = _res",
            "        _body = json.dumps(_data).encode('utf-8')",
            "        self.send_response(_code)",
            "        self.send_header('Content-Type', 'application/json')",
            "        self.send_header('Content-Length', str(len(_body)))",
            "        self.end_headers()",
            "        self.wfile.write(_body)",
            "        return",
        ]
        updated = inject_method(updated, "do_GET", get_hook)
        updated = inject_method(updated, "do_POST", post_hook)

    updated = _hoist_future_imports(updated)
    if updated != src:
        safe_write_python(main_py, updated)
    else:
        ast.parse(src, filename=str(main_py))
        print("[OK] backend/main.py already clean and valid")


def bump_settings_cache_buster() -> None:
    settings_js = ROOT / "js" / "settings.js"
    if not settings_js.exists():
        return
    src = settings_js.read_text(encoding="utf-8")
    updated = re.sub(r"\./outlook\.js(\?v=[a-zA-Z0-9_-]+)?", "./outlook.js?v=m4", src)
    if updated != src:
        write_text(settings_js, updated)


def disable_demo_autoseed() -> None:
    """Guard any backend seed_demo / seed_data functions so dummy data never re-appears."""
    LIVE_FLAG.parent.mkdir(parents=True, exist_ok=True)
    LIVE_FLAG.write_text(f"live_mode_enabled={datetime.datetime.now(datetime.timezone.utc).isoformat()}\n", encoding="utf-8")
    print(f"[OK] Enabled Live Mode sentinel: {LIVE_FLAG.relative_to(ROOT)}")

    backend_dir = ROOT / "backend"
    if not backend_dir.exists():
        return

    guard_marker = "data/.live_mode"
    for py_file in sorted(backend_dir.glob("*.py")):
        if py_file.name in ("outlook_scanner.py", "outlook_client.py"):
            continue
        src = py_file.read_text(encoding="utf-8")
        if guard_marker in src:
            continue
        try:
            tree = ast.parse(src, filename=str(py_file))
        except SyntaxError:
            continue

        targets = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and any(k in node.name.lower() for k in ("seed_demo", "seed_data", "seed_database", "populate_demo", "init_demo"))
        ]
        if not targets:
            continue

        lines = src.splitlines(keepends=True)
        for node in sorted(targets, key=lambda n: n.lineno, reverse=True):
            if not node.body:
                continue
            first_stmt = node.body[0]
            if (
                isinstance(first_stmt, ast.Expr)
                and isinstance(first_stmt.value, ast.Constant)
                and isinstance(first_stmt.value.value, str)
                and len(node.body) > 1
            ):
                first_stmt = node.body[1]
            insert_idx = first_stmt.lineno - 1
            indent = " " * first_stmt.col_offset
            guard = (
                f"{indent}if (__import__('pathlib').Path(__file__).resolve().parent.parent / 'data' / '.live_mode').exists():  # data/.live_mode\n"
                f"{indent}    return\n"
            )
            lines.insert(insert_idx, guard)

        patched = "".join(lines)
        if safe_write_python(py_file, patched):
            print(f"[OK] Guarded demo auto-seeder in {py_file.relative_to(ROOT)}")


def purge_demo_db() -> None:
    if not DB_PATH.exists():
        print("[INFO] data/mailops.db not found yet (will be created on startup).")
        return

    backup_file(DB_PATH)
    print(f"[OK] Backed up data/mailops.db to {BACKUP_DIR.relative_to(ROOT)}")

    data_tables = [
        "migration_items", "migration_jobs", "classifications", "classification_runs",
        "message_tags", "attachments", "proposed_folders", "conversations", "threads",
        "messages", "folders", "mailboxes",
        "outlook_item_map", "outlook_scan_checkpoints",
    ]

    for attempt in range(4):
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
            conn.execute("PRAGMA busy_timeout=10000")
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            live_mapped = 0
            msg_count = 0
            if "outlook_item_map" in tables:
                live_mapped = int(conn.execute("SELECT COUNT(*) FROM outlook_item_map").fetchone()[0] or 0)
            if "messages" in tables:
                msg_count = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] or 0)
            if live_mapped > 0 and live_mapped >= msg_count:
                print(f"[OK] Preserved {msg_count:,} live Outlook messages already in SQLite.")
                return

            conn.execute("PRAGMA foreign_keys=OFF")
            total_removed = 0
            for tbl in data_tables:
                if tbl in tables:
                    cnt = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] or 0)
                    if cnt > 0:
                        conn.execute(f"DELETE FROM {tbl}")
                        print(f"[PURGE] Cleared {cnt:,} demo/old rows from {tbl}")
                        total_removed += cnt
            conn.execute("PRAGMA foreign_keys=ON")
            conn.commit()
            if PURGE_FLAG.exists():
                PURGE_FLAG.unlink()
            print(f"[OK] Demo purge complete ({total_removed:,} rows cleared). MailOps is now 100% Live Outlook Mode.")
            return
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                if attempt < 3:
                    print(f"[WAIT] data/mailops.db is locked (retry {attempt + 1}/3)...")
                    time.sleep(1.5)
                    continue
                PURGE_FLAG.parent.mkdir(parents=True, exist_ok=True)
                PURGE_FLAG.write_text(f"pending_purge={TS}\n", encoding="utf-8")
                print("[INFO] Queued automatic purge (data/.pending_live_purge) on next startup.")
                return
            raise
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def verify_powershell_template() -> None:
    """Syntax-check the embedded PowerShell scanner template using Windows PowerShell."""
    import sys
    sys.path.insert(0, str(ROOT))
    from backend import outlook_scanner as os_mod

    tmp_ps = Path(tempfile.gettempdir()) / f"mailops_verify_scanner_{TS}.ps1"
    tmp_ps.write_text(os_mod.PS_SCAN_TEMPLATE, encoding="utf-8")
    try:
        chk = (
            "$errs = $null; "
            f"[System.Management.Automation.Language.Parser]::ParseFile('{tmp_ps}', [ref]$null, [ref]$errs) | Out-Null; "
            "if ($errs.Count -gt 0) { $errs | ForEach-Object { Write-Output $_.Message }; exit 1 } "
            "else { Write-Output 'PS_SYNTAX_OK' }"
        )
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", chk],
            capture_output=True, text=True, timeout=15,
        )
        if res.returncode != 0 or "PS_SYNTAX_OK" not in res.stdout:
            raise RuntimeError(f"PowerShell syntax check failed: {res.stdout.strip()} {res.stderr.strip()}")
        print("[PASS] Embedded PowerShell COM scanner syntax verified")
    finally:
        try:
            tmp_ps.unlink(missing_ok=True)
        except Exception:
            pass


def main() -> None:
    print("=== MailOps Live Outlook Scanner (Temp-File COM Bridge Update) ===")
    safe_write_python(ROOT / "backend" / "outlook_scanner.py", OUTLOOK_SCANNER_PY)
    write_text(ROOT / "js" / "outlook_scanner.js", OUTLOOK_SCANNER_JS)
    write_text(ROOT / "js" / "outlook.js", OUTLOOK_JS)
    bump_settings_cache_buster()
    patch_main_py()
    disable_demo_autoseed()
    purge_demo_db()
    verify_powershell_template()

    main_py = ROOT / "backend" / "main.py"
    if main_py.exists():
        main_src = main_py.read_text(encoding="utf-8")
        ast.parse(main_src, filename=str(main_py))
        for bad_tok in SQLITE_PATCH_TOKENS:
            assert bad_tok not in main_src, f"Leftover sqlite patch token found in backend/main.py: {bad_tok}"
        print("[PASS] backend/main.py verified clean")

    print("[PASS] All checks passed — restart start_mailops.bat and run your scan!")


if __name__ == "__main__":
    main()
