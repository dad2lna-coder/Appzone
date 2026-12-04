"""
MailOps Classic Outlook COM Connector.
Supports Windows Embeddable Python 3.14 via a PowerShell STA COM bridge.
Never falls back to Microsoft Graph.

Filing actions (create a mail folder, move messages into a folder) are enabled.
Delete, send, and permanent purge are not implemented.
"""

from __future__ import annotations

import base64
import datetime
import json
import os
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "mailops.db"

JSON_START = "___MAILOPS_JSON_START___"
JSON_END = "___MAILOPS_JSON_END___"

try:
    import win32com.client  # type: ignore
    HAS_PYWIN32 = True
except Exception:
    HAS_PYWIN32 = False


def _load_config() -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg: dict[str, Any] = {
        "connector_mode": "outlook_com",
        "read_only_enforced": True,
        "outlook_source_store": "",
        "outlook_shared_store": "",
    }
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    cfg["read_only_enforced"] = True
    return cfg


def save_outlook_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = _load_config()
    for key in ("outlook_source_store", "outlook_shared_store", "connector_mode"):
        if key in updates:
            cfg[key] = str(updates[key] or "").strip()
    cfg["read_only_enforced"] = True
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    _log_audit(
        "outlook_config_saved",
        f"source={cfg.get('outlook_source_store')} shared={cfg.get('outlook_shared_store')}",
    )
    return cfg


def _log_audit(action: str, details: str = "") -> None:
    if not DB_PATH.exists():
        return
    try:
        conn = sqlite3.connect(str(DB_PATH))
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_events'"
            ).fetchone()
            if not exists:
                return
            now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute(
                """
                INSERT INTO audit_events
                    (event_time, actor, category, action, severity, details_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (now, "outlook_com_operator", "outlook", action, "info", details),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def _run_ps_com(body_ps: str, params: dict[str, Any] | None = None, timeout: int = 45) -> dict[str, Any]:
    """Execute a PowerShell STA script via UTF-16LE -EncodedCommand and parse marked JSON."""
    params_b64 = base64.b64encode(json.dumps(params or {}).encode("utf-8")).decode("ascii")
    wrapper = f"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

function Emit-MailOpsJson($obj) {{
    $json = $obj | ConvertTo-Json -Depth 8 -Compress
    Write-Output "{JSON_START}"
    Write-Output $json
    Write-Output "{JSON_END}"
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

{body_ps}
}} catch {{
    $msg = $_.Exception.Message
    if ($_.Exception.InnerException) {{
        $msg = $msg + " | " + $_.Exception.InnerException.Message
    }}
    Emit-MailOpsJson @{{
        ok = $false
        error = $msg
        hint = "Ensure Classic Outlook desktop is open under the same Windows user and elevation level as MailOps."
    }}
}}
"""
    encoded = base64.b64encode(wrapper.encode("utf-16le")).decode("ascii")
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy", "Bypass",
        "-STA",
        "-EncodedCommand", encoded,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Outlook COM call timed out after {timeout}s. Check if Outlook is showing a prompt."}
    except Exception as exc:
        return {"ok": False, "error": f"Failed to launch PowerShell STA bridge: {exc}"}

    out = proc.stdout or ""
    err = (proc.stderr or "").strip()

    s_idx = out.find(JSON_START)
    e_idx = out.find(JSON_END)
    if s_idx != -1 and e_idx != -1 and e_idx > s_idx:
        payload_str = out[s_idx + len(JSON_START):e_idx].strip()
        try:
            return json.loads(payload_str)
        except Exception as exc:
            return {"ok": False, "error": f"Invalid JSON from Outlook bridge: {exc}", "raw": payload_str[:400]}

    return {
        "ok": False,
        "error": f"PowerShell STA bridge returned no JSON marker (exit={proc.returncode}).",
        "stderr": err[:400],
        "stdout": out.strip()[:400],
    }


def get_status() -> dict[str, Any]:
    cfg = _load_config()
    return {
        "ok": True,
        "driver": "pywin32" if HAS_PYWIN32 else "PowerShell STA COM (Portable Python 3.14)",
        "pywin32_installed": HAS_PYWIN32,
        "read_only_enforced": False,
        "file_actions": ["create_folder", "move_messages"],
        "connector_mode": cfg.get("connector_mode", "outlook_com"),
        "outlook_source_store": cfg.get("outlook_source_store", ""),
        "outlook_shared_store": cfg.get("outlook_shared_store", ""),
    }


def connect_and_list_stores() -> dict[str, Any]:
    ps = r"""
    $profileName = ""
    $currentUser = ""
    try { $profileName = [string]$ns.CurrentProfileName } catch {}
    try { $currentUser = [string]$ns.CurrentUser.Name } catch {}

    $stores = @()
    foreach ($st in $ns.Stores) {
        $rootName = ""
        try { $rootName = [string]$st.GetRootFolder().Name } catch {}
        $stores += @{
            display_name = [string]$st.DisplayName
            store_id = [string]$st.StoreID
            exchange_store_type = [int]$st.ExchangeStoreType
            is_data_file_store = [bool]$st.IsDataFileStore
            root_folder_name = $rootName
        }
    }

    Emit-MailOpsJson @{
        ok = $true
        driver = "PowerShell STA COM"
        profile_name = $profileName
        current_user = $currentUser
        store_count = $stores.Count
        stores = @($stores)
    }
    """
    res = _run_ps_com(ps, timeout=45)
    if res.get("ok"):
        _log_audit("outlook_connected", f"profile={res.get('profile_name')} stores={res.get('store_count')}")
    return res


def list_folders(store_name: str, max_depth: int = 5) -> dict[str, Any]:
    if not store_name:
        return {"ok": False, "error": "store_name is required."}
    ps = r"""
    $targetName = [string]$Params.store_name
    $maxDepth = [int]$Params.max_depth
    $targetStore = $null
    foreach ($st in $ns.Stores) {
        if ([string]$st.DisplayName -eq $targetName) {
            $targetStore = $st
            break
        }
    }
    if ($null -eq $targetStore) {
        Emit-MailOpsJson @{ ok = $false; error = "Store not found: $targetName" }
        return
    }

    $results = New-Object System.Collections.ArrayList
    function Walk-Folder($folder, $prefix, $depth) {
        if ($depth -gt $maxDepth) { return }
        $name = [string]$folder.Name
        $path = if ($prefix) { "$prefix/$name" } else { $name }
        $count = 0
        $unread = 0
        $entryId = ""
        try { $count = [int]$folder.Items.Count } catch {}
        try { $unread = [int]$folder.UnReadItemCount } catch {}
        try { $entryId = [string]$folder.EntryID } catch {}
        [void]$results.Add(@{
            name = $name
            path = $path
            entry_id = $entryId
            item_count = $count
            unread_count = $unread
            depth = $depth
        })
        try {
            $childCount = [int]$folder.Folders.Count
            for ($i = 1; $i -le $childCount; $i++) {
                Walk-Folder ($folder.Folders.Item($i)) $path ($depth + 1)
            }
        } catch {}
    }

    $root = $targetStore.GetRootFolder()
    $rootCount = [int]$root.Folders.Count
    for ($i = 1; $i -le $rootCount; $i++) {
        Walk-Folder ($root.Folders.Item($i)) "" 0
    }

    Emit-MailOpsJson @{
        ok = $true
        store_name = $targetName
        folder_count = $results.Count
        folders = @($results)
    }
    """
    res = _run_ps_com(ps, {"store_name": store_name, "max_depth": int(max_depth)}, timeout=90)
    if res.get("ok"):
        export_dir = DATA_DIR / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        (export_dir / "folder-structure.json").write_text(
            json.dumps(
                {
                    "store_name": res.get("store_name") or store_name,
                    "folder_count": res.get("folder_count") or 0,
                    "folders": res.get("folders") or [],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        _log_audit("outlook_folders_inspected", f"store={store_name} folders={res.get('folder_count')}")
    return res


def preview_folder_metadata(store_name: str, folder_entry_id: str, limit: int = 25) -> dict[str, Any]:
    """Fast MAPI GetTable() metadata preview: reads headers only, never downloads bodies or attachments."""
    if not folder_entry_id:
        return {"ok": False, "error": "folder_entry_id is required."}
    ps = r"""
    $targetName = [string]$Params.store_name
    $entryId = [string]$Params.folder_entry_id
    $limit = [int]$Params.limit
    if ($limit -lt 1) { $limit = 25 }
    if ($limit -gt 100) { $limit = 100 }

    $storeId = $null
    if ($targetName) {
        foreach ($st in $ns.Stores) {
            if ([string]$st.DisplayName -eq $targetName) {
                $storeId = [string]$st.StoreID
                break
            }
        }
    }

    $folder = if ($storeId) { $ns.GetFolderFromID($entryId, $storeId) } else { $ns.GetFolderFromID($entryId) }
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
    try { $table.Sort("ReceivedTime", $true) } catch {}

    $rows = @()
    $n = 0
    while (-not $table.EndOfTable -and $n -lt $limit) {
        $row = $table.GetNextRow()
        $rcv = ""
        try {
            $dt = $row["ReceivedTime"]
            if ($dt -is [DateTime]) { $rcv = $dt.ToString("yyyy-MM-dd HH:mm:ss") } else { $rcv = [string]$dt }
        } catch {}
        $rows += @{
            entry_id = [string]$row["EntryID"]
            subject = [string]$row["Subject"]
            sender_name = [string]$row["SenderName"]
            received_time = $rcv
            size_bytes = [int]($row["Size"] -as [int])
            unread = [bool]$row["UnRead"]
            message_class = [string]$row["MessageClass"]
            conversation_topic = [string]$row["ConversationTopic"]
        }
        $n++
    }

    Emit-MailOpsJson @{
        ok = $true
        folder_name = [string]$folder.Name
        total_items = [int]$folder.Items.Count
        preview_count = $rows.Count
        method = "MAPI GetTable (Metadata Only - No Body/Attachments)"
        items = @($rows)
    }
    """
    return _run_ps_com(
        ps,
        {"store_name": store_name, "folder_entry_id": folder_entry_id, "limit": int(limit)},
        timeout=60,
    )


_BAD_FOLDER_CHARS = set('\\/:*?"<>|')


def _clean_folder_name(name: str) -> str:
    cleaned = " ".join(str(name or "").split())
    if not cleaned or len(cleaned) > 120:
        raise ValueError("Folder name is required and must be 120 characters or less.")
    if any(ch in cleaned for ch in _BAD_FOLDER_CHARS):
        raise ValueError('Folder name cannot include \\ / : * ? " < > |')
    return cleaned


def _parse_marked_json(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
    out = stdout or ""
    err = (stderr or "").strip()
    s_idx = out.find(JSON_START)
    e_idx = out.find(JSON_END)
    if s_idx != -1 and e_idx != -1 and e_idx > s_idx:
        payload_str = out[s_idx + len(JSON_START):e_idx].strip()
        try:
            parsed = json.loads(payload_str)
            return parsed if isinstance(parsed, dict) else {"ok": False, "error": "Outlook bridge returned a non-object."}
        except Exception as exc:
            return {"ok": False, "error": f"Invalid JSON from Outlook bridge: {exc}", "raw": payload_str[:400]}
    return {
        "ok": False,
        "error": f"PowerShell STA bridge returned no JSON marker (exit={returncode}).",
        "stderr": err[:400],
        "stdout": out.strip()[:400],
    }


def _run_ps_file(body_ps: str, params: dict[str, Any] | None = None, timeout: int = 120) -> dict[str, Any]:
    """Run a COM script from a temp file so long EntryID lists do not hit the Windows command-line limit."""
    tmp = Path(tempfile.gettempdir())
    tag = f"mailops_file_{os.getpid()}_{int(time.time() * 1000)}"
    ps_path = tmp / f"{tag}.ps1"
    params_path = tmp / f"{tag}.json"
    script = f"""
param(
    [Parameter(Mandatory=$true)]
    [string]$ParamsFile
)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

function Emit-MailOpsJson($obj) {{
    $json = $obj | ConvertTo-Json -Depth 8 -Compress
    Write-Output "{JSON_START}"
    Write-Output $json
    Write-Output "{JSON_END}"
}}

try {{
    $ParamsJson = [System.IO.File]::ReadAllText($ParamsFile, [System.Text.Encoding]::UTF8)
    $Params = $ParamsJson | ConvertFrom-Json
    $outlook = $null
    try {{ $outlook = [Runtime.InteropServices.Marshal]::GetActiveObject("Outlook.Application") }} catch {{
        $outlook = New-Object -ComObject Outlook.Application
    }}
    $ns = $outlook.GetNamespace("MAPI")
{body_ps}
}} catch {{
    $msg = $_.Exception.Message
    if ($_.Exception.InnerException) {{ $msg = $msg + " | " + $_.Exception.InnerException.Message }}
    Emit-MailOpsJson @{{
        ok = $false
        error = $msg
        hint = "Ensure Classic Outlook desktop is open under the same Windows user and elevation level as MailOps."
    }}
}}
"""
    try:
        ps_path.write_text(script, encoding="utf-8-sig")
        params_path.write_text(json.dumps(params or {}), encoding="utf-8")
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy", "Bypass",
                "-STA",
                "-File", str(ps_path),
                "-ParamsFile", str(params_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Outlook COM call timed out after {timeout}s. Check if Outlook is showing a prompt."}
    except Exception as exc:
        return {"ok": False, "error": f"Failed to launch PowerShell STA bridge: {exc}"}
    finally:
        for path in (ps_path, params_path):
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
    return _parse_marked_json(proc.stdout, proc.stderr, proc.returncode)


def _find_store_ps() -> str:
    return r"""
    $targetName = [string]$Params.store_name
    $targetStore = $null
    foreach ($st in $ns.Stores) {
        if ([string]$st.DisplayName -eq $targetName) { $targetStore = $st; break }
    }
    if ($null -eq $targetStore) {
        Emit-MailOpsJson @{ ok = $false; error = "Store not found: $targetName" }
        return
    }
    $storeId = [string]$targetStore.StoreID
"""


def _log_action(line: str) -> None:
    try:
        log_dir = DATA_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with (log_dir / "outlook_actions.log").open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {line}\n")
    except Exception:
        pass


def _folder_parts(folder_name: str, folder_path: str) -> list[str]:
    raw = str(folder_path or "").strip() or str(folder_name or "").strip()
    parts: list[str] = []
    for piece in raw.replace("\\", "/").split("/"):
        if not piece.strip():
            continue
        parts.append(_clean_folder_name(piece))
    if not parts:
        raise ValueError("Folder name is required and must be 120 characters or less.")
    if len(parts) > 8:
        raise ValueError("Use at most 8 folder levels.")
    return parts


def create_mail_folder(
    store_name: str,
    folder_name: str = "",
    parent_entry_id: str = "",
    folder_path: str = "",
) -> dict[str, Any]:
    """Create a visible mail folder under Inbox, or under the chosen parent. Does not delete or send."""
    if not str(store_name or "").strip():
        return {"ok": False, "error": "Select an Outlook store first."}
    try:
        parts = _folder_parts(folder_name, folder_path)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not str(parent_entry_id or "").strip():
        return create_in_mailbox(store_name, folder_name, folder_path)
    ps = _find_store_ps() + r"""
    $parentId = [string]$Params.parent_entry_id
    if ($parentId) {
        $parent = $ns.GetFolderFromID($parentId, $storeId)
    } else {
        $parent = Open-MailboxInbox ([string]$Params.store_name)
    }
    $created = $null
    $lastExisted = $false
    foreach ($part in @($Params.parts)) {
        $name = [string]$part
        if (-not $name) { continue }
        $found = $null
        foreach ($child in $parent.Folders) {
            if ([string]$child.Name -eq $name) { $found = $child; break }
        }
        if ($null -eq $found) {
            $found = $parent.Folders.Add($name)
            try {
                $found.PropertyAccessor.SetProperty("http://schemas.microsoft.com/mapi/proptag/0x3613001E", "IPF.Note")
            } catch {}
            $lastExisted = $false
        } else {
            $lastExisted = $true
        }
        $parent = $found
        $created = $found
    }
    if ($null -eq $created) { throw "Outlook did not return the new folder." }
    $livePath = ""
    try { $livePath = [string]$created.FolderPath } catch {}
    if (-not $livePath) { throw "Outlook accepted the name but did not return a folder path." }
    Emit-MailOpsJson @{
        ok = $true
        action = "create_folder"
        store_name = $targetName
        folder_name = [string]$created.Name
        entry_id = [string]$created.EntryID
        folder_path = $livePath
        already_existed = [bool]$lastExisted
        parent_entry_id = $parentId
    }
"""
    payload = {
        "store_name": store_name.strip(),
        "parts": parts,
        "parent_entry_id": str(parent_entry_id or "").strip(),
    }
    res = _run_ps_com(ps, payload, timeout=60)
    if res.get("ok"):
        _log_action(f"create ok store={store_name} path={res.get('folder_path')} existed={res.get('already_existed')}")
        _log_audit("outlook_folder_created", f"store={store_name} path={res.get('folder_path')}")
    else:
        _log_action(f"create failed store={store_name} parts={parts} error={res.get('error')} stderr={res.get('stderr')}")
    return res


def move_messages(store_name: str, destination_entry_id: str, entry_ids: list[Any]) -> dict[str, Any]:
    """Move existing mail items into a folder. This files them. It does not delete or send."""
    if not str(store_name or "").strip():
        return {"ok": False, "error": "Select an Outlook store first."}
    destination_entry_id = str(destination_entry_id or "").strip()
    if not destination_entry_id:
        return {"ok": False, "error": "Choose the folder to file into."}
    ids = []
    seen: set[str] = set()
    for raw in entry_ids or []:
        eid = str(raw or "").strip()
        if eid and eid not in seen:
            seen.add(eid)
            ids.append(eid)
    if not ids:
        return {"ok": False, "error": "Check at least one message to file."}
    if len(ids) > 100:
        return {"ok": False, "error": "File up to 100 messages at a time."}
    ps = _find_store_ps() + r"""
    $destId = [string]$Params.destination_entry_id
    $dest = $ns.GetFolderFromID($destId, $storeId)
    $moved = 0
    $skipped = 0
    $failures = New-Object System.Collections.ArrayList
    foreach ($eid in @($Params.entry_ids)) {
        $id = [string]$eid
        if (-not $id) { continue }
        try {
            $item = $ns.GetItemFromID($id, $storeId)
            $cls = ""
            try { $cls = [string]$item.MessageClass } catch { $cls = "" }
            if ($cls -and -not $cls.StartsWith("IPM.Note")) {
                $skipped++
                continue
            }
            [void]$item.Move($dest)
            $moved++
        } catch {
            if ($failures.Count -lt 8) {
                [void]$failures.Add(@{ entry_id = $id; error = $_.Exception.Message })
            }
        }
    }
    Emit-MailOpsJson @{
        ok = $true
        action = "move_messages"
        store_name = $targetName
        destination_name = [string]$dest.Name
        destination_entry_id = $destId
        requested = @($Params.entry_ids).Count
        moved = $moved
        skipped_non_mail = $skipped
        failed = $failures.Count
        failures = @($failures)
    }
"""
    res = _run_ps_file(
        ps,
        {
            "store_name": store_name.strip(),
            "destination_entry_id": destination_entry_id,
            "entry_ids": ids,
        },
        timeout=180,
    )
    if res.get("ok"):
        _log_audit(
            "outlook_messages_filed",
            f"store={store_name} dest={res.get('destination_name')} moved={res.get('moved')} failed={res.get('failed')}",
        )
    return res


def _result_list(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        return [value]
    return []


def file_messages(
    source_store: str,
    dest_store: str,
    folder_path: str,
    entry_ids: list[Any],
) -> dict[str, Any]:
    """Create the destination folder path and move mail into it. Same store files in place."""
    if not str(source_store or "").strip():
        return {"ok": False, "error": "Select the source Outlook mailbox first."}
    try:
        parts = _folder_parts("", folder_path)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    ids: list[str] = []
    seen: set[str] = set()
    for raw in entry_ids or []:
        eid = str(raw or "").strip()
        if eid and eid not in seen:
            seen.add(eid)
            ids.append(eid)
    if not ids:
        return {"ok": False, "error": "No Outlook EntryIDs to file."}
    if len(ids) > 25:
        return {"ok": False, "error": "File up to 25 messages per run."}
    ps = _MAILBOX_PS + r"""
    $source = Open-MailboxInbox ([string]$Params.source_store)
    $destInbox = Open-MailboxInbox ([string]$Params.dest_store)
    $parent = New-MailFolderUnder $destInbox $Params.parts ([string]$Params.dest_store)
    $sourceStoreId = ""
    try { $sourceStoreId = [string]$source.Store.StoreID } catch {}
    $results = New-Object System.Collections.ArrayList
    foreach ($eid in @($Params.entry_ids)) {
        $id = [string]$eid
        if (-not $id) { continue }
        try {
            if ($sourceStoreId) { $item = $ns.GetItemFromID($id, $sourceStoreId) }
            else { $item = $ns.GetItemFromID($id) }
            $cls = ""
            try { $cls = [string]$item.MessageClass } catch {}
            if ($cls -and -not $cls.StartsWith("IPM.Note")) {
                [void]$results.Add(@{ ok = $false; skipped = $true; source_entry_id = $id; error = "Not a mail item" })
                continue
            }
            $subject = ""
            try { $subject = [string]$item.Subject } catch {}
            $moved = $item.Move($parent)
            $newId = ""
            try { $newId = [string]$moved.EntryID } catch {}
            if (-not $newId) { throw "Move did not return a destination item." }
            [void]$results.Add(@{ ok = $true; source_entry_id = $id; destination_entry_id = $newId; subject = $subject })
        } catch {
            [void]$results.Add(@{ ok = $false; source_entry_id = $id; error = $_.Exception.Message })
        }
    }
    $livePath = ""
    try { $livePath = [string]$parent.FolderPath } catch {}
    Emit-MailOpsJson @{
        ok = $true
        action = "file_messages"
        source_store = [string]$Params.source_store
        dest_store = [string]$Params.dest_store
        folder_path = $livePath
        results = @($results)
    }
"""
    res = _run_ps_file(
        ps,
        {
            "source_store": source_store.strip(),
            "dest_store": str(dest_store or source_store).strip(),
            "parts": parts,
            "entry_ids": ids,
        },
        timeout=180,
    )
    if res.get("ok"):
        res["results"] = _result_list(res.get("results"))
        _log_action(
            f"file store={source_store} dest={dest_store or source_store} path={res.get('folder_path')} n={len(ids)}"
        )
    else:
        _log_action(f"file failed store={source_store} path={folder_path} error={res.get('error')}")
    return res


def verify_saved_items(store_name: str, checks: list[dict[str, Any]]) -> dict[str, Any]:
    """Confirm moved items still exist in the destination store."""
    if not str(store_name or "").strip():
        return {"ok": False, "error": "Destination store is required to verify."}
    payload_checks = []
    for row in checks or []:
        eid = str(row.get("entry_id") or "").strip()
        if eid:
            payload_checks.append({"entry_id": eid, "subject": str(row.get("subject") or "")})
    if not payload_checks:
        return {"ok": True, "results": []}
    if len(payload_checks) > 25:
        payload_checks = payload_checks[:25]
    ps = r"""
    $targetName = [string]$Params.store_name
    $targetStore = $null
    foreach ($st in $ns.Stores) {
        if ([string]$st.DisplayName -eq $targetName) { $targetStore = $st; break }
    }
    if ($null -eq $targetStore) { throw "Store not found: $targetName" }
    $storeId = [string]$targetStore.StoreID
    $results = New-Object System.Collections.ArrayList
    foreach ($check in @($Params.checks)) {
        $id = [string]$check.entry_id
        $expected = [string]$check.subject
        try {
            $item = $ns.GetItemFromID($id, $storeId)
            $subject = ""
            try { $subject = [string]$item.Subject } catch {}
            $folderPath = ""
            try { $folderPath = [string]$item.Parent.FolderPath } catch {}
            $match = (-not $expected) -or ($subject -eq $expected)
            [void]$results.Add(@{ ok = $true; entry_id = $id; subject = $subject; folder_path = $folderPath; subject_match = [bool]$match })
        } catch {
            [void]$results.Add(@{ ok = $false; entry_id = $id; error = $_.Exception.Message })
        }
    }
    Emit-MailOpsJson @{ ok = $true; results = @($results) }
"""
    res = _run_ps_file(ps, {"store_name": store_name.strip(), "checks": payload_checks}, timeout=120)
    if res.get("ok"):
        res["results"] = _result_list(res.get("results"))
    return res


_MAILBOX_PS = r"""
function Norm([string]$value) { return ($value.ToLower() -replace '[^a-z0-9]', '') }

function Show-Folder($folder) {
    if ($null -eq $folder) { return $null }
    $before = ""
    try { $before = [string]$folder.Store.StoreID } catch {}
    $explorer = $null
    try { $explorer = $outlook.ActiveExplorer() } catch {}
    if ($null -eq $explorer) {
        try { $folder.Display() } catch {}
        try { $explorer = $outlook.ActiveExplorer() } catch {}
    }
    if ($null -eq $explorer) { return $folder }
    try { $explorer.CurrentFolder = $folder } catch { return $folder }
    Start-Sleep -Milliseconds 800
    $current = $null
    try { $current = $explorer.CurrentFolder } catch { return $folder }
    $after = ""
    try { $after = [string]$current.Store.StoreID } catch {}
    if ($before -and $after -and $before -ne $after) { return $folder }
    if ($null -eq $current) { return $folder }
    return $current
}

function Bind-Folder($folder) {
    if ($null -eq $folder) { return $null }
    $eid = ""
    $storeId = ""
    try { $eid = [string]$folder.EntryID } catch {}
    try { $storeId = [string]$folder.StoreID } catch {}
    if (-not $storeId) { try { $storeId = [string]$folder.Store.StoreID } catch {} }
    if ($eid -and $storeId) {
        try { return $ns.GetFolderFromID($eid, $storeId) } catch { return $folder }
    }
    return $folder
}

function Open-MailboxInbox([string]$name) {
    $wanted = $name.Trim()
    if (-not $wanted) { throw "Choose a mailbox from the list." }
    $want = Norm $wanted
    $alias = $want
    if ($wanted -match "@") { $alias = Norm ($wanted.Split("@")[0]) }
    $exact = $null
    $loose = $null
    $seen = New-Object System.Collections.ArrayList
    $candidates = New-Object System.Collections.ArrayList
    for ($i = 1; $i -le $ns.Stores.Count; $i++) {
        $store = $ns.Stores.Item($i)
        $label = [string]$store.DisplayName
        $root = $null
        try { $root = $store.GetRootFolder() } catch { $root = $null }
        if ($label -and $root) { [void]$candidates.Add(@{ label = $label; root = $root }) }
    }
    for ($i = 1; $i -le $ns.Folders.Count; $i++) {
        $root = $ns.Folders.Item($i)
        $label = [string]$root.Name
        if ($label) { [void]$candidates.Add(@{ label = $label; root = $root }) }
    }
    foreach ($candidate in $candidates) {
        $label = [string]$candidate.label
        if (-not $seen.Contains($label)) { [void]$seen.Add($label) }
        $key = Norm $label
        if ($key -eq $want -or ($alias -and $key -eq $alias)) { $exact = $candidate.root; break }
        if ($alias.Length -ge 4 -and $key.Contains($alias) -and $null -eq $loose) { $loose = $candidate.root }
    }
    $chosen = $exact
    if ($null -eq $chosen) { $chosen = $loose }
    if ($null -eq $chosen) {
        throw "That mailbox is not open in Outlook. Open mailboxes: $($seen -join ' | ')"
    }
    $chosen = Bind-Folder $chosen
    $inbox = $null
    try { $inbox = $chosen.Folders.Item("Inbox") } catch { $inbox = $null }
    if ($null -eq $inbox) {
        for ($i = 1; $i -le $chosen.Folders.Count; $i++) {
            $child = $chosen.Folders.Item($i)
            if ([string]$child.Name -eq "Inbox") { $inbox = $child; break }
            for ($j = 1; $j -le $child.Folders.Count; $j++) {
                $grand = $child.Folders.Item($j)
                if ([string]$grand.Name -eq "Inbox") { $inbox = $grand; break }
            }
            if ($inbox) { break }
        }
    }
    if ($null -eq $inbox) { throw "Outlook opened '$wanted' but did not expose an Inbox." }
    return Show-Folder (Bind-Folder $inbox)
}

function New-MailFolderUnder($parent, $parts, [string]$expectName) {
    $folder = Show-Folder (Bind-Folder $parent)
    foreach ($part in @($parts)) {
        $partName = [string]$part
        if (-not $partName) { continue }
        $found = $null
        try { $found = $folder.Folders.Item($partName) } catch { $found = $null }
        if ($null -eq $found) {
            for ($i = 1; $i -le $folder.Folders.Count; $i++) {
                $child = $folder.Folders.Item($i)
                if ([string]$child.Name -eq $partName) { $found = $child; break }
            }
        }
        if ($null -eq $found) { $found = $folder.Folders.Add($partName) }
        $folder = Show-Folder (Bind-Folder $found)
    }
    $path = ""
    $storeName = ""
    $madeId = ""
    try { $path = [string]$folder.FolderPath } catch {}
    try { $storeName = [string]$folder.Store.DisplayName } catch {}
    try { $madeId = [string]$folder.Store.StoreID } catch {}
    $defaultId = ""
    $defaultName = ""
    try { $defaultId = [string]$ns.DefaultStore.StoreID } catch {}
    try { $defaultName = [string]$ns.DefaultStore.DisplayName } catch {}
    $askedForDefault = (Norm $expectName) -eq (Norm $defaultName)
    if (-not $askedForDefault -and $madeId -and $defaultId -and $madeId -eq $defaultId) {
        throw "The folder was not created in '$expectName'. Outlook stayed on $defaultName."
    }
    if (-not $path) { throw "Outlook did not keep the new folder in '$expectName'." }
    return $folder
}
"""


def create_in_mailbox(mailbox: str, folder_name: str = "", folder_path: str = "") -> dict[str, Any]:
    """Create a mail folder under a mailbox Inbox. An address opens that shared mailbox, not the default one."""
    if not str(mailbox or "").strip():
        return {"ok": False, "error": "Type the destination mailbox."}
    try:
        parts = _folder_parts(folder_name, folder_path)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    ps = _MAILBOX_PS + r"""
    $inbox = Open-MailboxInbox ([string]$Params.mailbox)
    $created = New-MailFolderUnder $inbox $Params.parts ([string]$Params.mailbox)
    $livePath = ""
    $storeName = ""
    try { $livePath = [string]$created.FolderPath } catch {}
    try { $storeName = [string]$created.Store.DisplayName } catch {}
    if (-not $livePath) { throw "Outlook did not keep the new folder." }
    Emit-MailOpsJson @{
        ok = $true
        folder_name = [string]$created.Name
        folder_path = $livePath
        store_name = $storeName
        mailbox = [string]$Params.mailbox
    }
"""
    res = _run_ps_file(ps, {"mailbox": mailbox.strip(), "parts": parts}, timeout=90)
    if res.get("ok"):
        _log_action(f"create mailbox={mailbox} path={res.get('folder_path')}")
    else:
        _log_action(f"create mailbox failed mailbox={mailbox} error={res.get('error')}")
    return res


def move_inbox_messages(source_mailbox: str, dest_mailbox: str, folder_name: str, limit: int = 25) -> dict[str, Any]:
    """Move up to 25 messages from the source Inbox into a folder under the destination Inbox."""
    if not str(source_mailbox or "").strip():
        return {"ok": False, "error": "Type the source mailbox."}
    dest_mailbox = str(dest_mailbox or source_mailbox).strip()
    try:
        parts = _folder_parts(folder_name, "")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        limit = max(1, min(int(limit or 25), 25))
    except (TypeError, ValueError):
        limit = 25
    ps = _MAILBOX_PS + r"""
    $source = Open-MailboxInbox ([string]$Params.source_mailbox)
    $destInbox = Open-MailboxInbox ([string]$Params.dest_mailbox)
    $dest = New-MailFolderUnder $destInbox $Params.parts ([string]$Params.dest_mailbox)
    $sourceStoreId = ""
    try { $sourceStoreId = [string]$source.Store.StoreID } catch {}
    $items = $source.Items
    try { $items.Sort("[ReceivedTime]", $true) } catch {}
    $ids = New-Object System.Collections.ArrayList
    $guard = [Math]::Min([int]$items.Count, 200)
    for ($n = 1; $n -le $guard -and $ids.Count -lt [int]$Params.limit; $n++) {
        try {
            $item = $items.Item($n)
            if ([int]$item.Class -ne 43) { continue }
            [void]$ids.Add([string]$item.EntryID)
        } catch {}
    }
    $moved = 0
    $failed = 0
    $lastError = ""
    $subjects = New-Object System.Collections.ArrayList
    foreach ($id in $ids) {
        try {
            if ($sourceStoreId) { $item = $ns.GetItemFromID([string]$id, $sourceStoreId) }
            else { $item = $ns.GetItemFromID([string]$id) }
            $subject = ""
            try { $subject = [string]$item.Subject } catch {}
            $null = $item.Move($dest)
            $moved++
            if ($subjects.Count -lt 8) { [void]$subjects.Add($subject) }
        } catch {
            $failed++
            $lastError = $_.Exception.Message
        }
    }
    if ($moved -eq 0) {
        if ($ids.Count -eq 0) { throw "No mail was found in that source Inbox." }
        throw "Outlook refused the move. $lastError"
    }
    $livePath = ""
    $storeName = ""
    try { $livePath = [string]$dest.FolderPath } catch {}
    try { $storeName = [string]$dest.Store.DisplayName } catch {}
    Emit-MailOpsJson @{
        ok = $true
        moved = $moved
        failed = $failed
        found = $ids.Count
        folder_path = $livePath
        store_name = $storeName
        subjects = @($subjects)
    }
"""
    res = _run_ps_file(
        ps,
        {
            "source_mailbox": source_mailbox.strip(),
            "dest_mailbox": dest_mailbox,
            "parts": parts,
            "limit": limit,
        },
        timeout=180,
    )
    if res.get("ok"):
        res["subjects"] = res.get("subjects") if isinstance(res.get("subjects"), list) else []
        _log_action(
            f"move inbox source={source_mailbox} dest={dest_mailbox} path={res.get('folder_path')} moved={res.get('moved')}"
        )
    else:
        _log_action(f"move inbox failed source={source_mailbox} dest={dest_mailbox} error={res.get('error')}")
    return res


def list_open_mailboxes() -> dict[str, Any]:
    """Names of the mailbox roots already open in this Outlook window."""
    ps = r"""
    $rows = New-Object System.Collections.ArrayList
    $seen = @{}
    function Add-MailboxName([string]$name) {
        if (-not $name) { return }
        if ($seen.ContainsKey($name)) { return }
        $seen[$name] = $true
        [void]$rows.Add(@{ name = $name })
    }
    for ($i = 1; $i -le $ns.Stores.Count; $i++) {
        Add-MailboxName ([string]$ns.Stores.Item($i).DisplayName)
    }
    for ($i = 1; $i -le $ns.Folders.Count; $i++) {
        Add-MailboxName ([string]$ns.Folders.Item($i).Name)
    }
    Emit-MailOpsJson @{ ok = $true; mailboxes = @($rows) }
"""
    res = _run_ps_file(ps, {}, timeout=60)
    if res.get("ok"):
        res["mailboxes"] = _result_list(res.get("mailboxes"))
    return res


def create_in_open_folder(folder_name: str) -> dict[str, Any]:
    """Create a folder inside whichever mail folder is selected in Outlook."""
    try:
        parts = _folder_parts(folder_name, "")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    ps = r"""
    $explorer = $null
    try { $explorer = $outlook.ActiveExplorer() } catch {}
    if ($null -eq $explorer -or $null -eq $explorer.CurrentFolder) {
        throw "Click the shared mailbox Inbox in Outlook first, then come back and create the folder."
    }
    $parent = $explorer.CurrentFolder
    $parentPath = [string]$parent.FolderPath
    foreach ($part in @($Params.parts)) {
        $partName = [string]$part
        if (-not $partName) { continue }
        $found = $null
        try { $found = $parent.Folders.Item($partName) } catch { $found = $null }
        if ($null -eq $found) {
            try { $found = $parent.Folders.Add($partName) } catch {
                throw "Outlook refused to create '$partName' in $parentPath. If an Allow prompt is behind the browser, click Allow. $($_.Exception.Message)"
            }
        }
        $parent = $found
    }
    $path = ""
    $storeName = ""
    try { $path = [string]$parent.FolderPath } catch {}
    try { $storeName = [string]$parent.Store.DisplayName } catch {}
    if (-not $path) { throw "Outlook did not keep the folder." }
    try { $explorer.CurrentFolder = $parent } catch {}
    Emit-MailOpsJson @{ ok = $true; folder_path = $path; store_name = $storeName; parent_path = $parentPath }
"""
    res = _run_ps_file(ps, {"parts": parts}, timeout=90)
    if res.get("ok"):
        _log_action(f"create open path={res.get('folder_path')}")
    else:
        _log_action(f"create open failed error={res.get('error')}")
    return res


def trash_my_subject(subject: str) -> dict[str, Any]:
    """Move every message in the user's own mailbox whose subject contains this text to Deleted Items."""
    needle = " ".join(str(subject or "").split())
    if len(needle) < 4:
        return {"ok": False, "error": "Type at least 4 characters of the subject."}
    ps = r"""
    $needle = ([string]$Params.subject).Trim()
    if ($needle.Length -lt 4) { throw "Type at least 4 characters of the subject." }
    $store = $ns.DefaultStore
    $storeId = [string]$store.StoreID
    $deletedId = ""
    try { $deletedId = [string]$store.GetDefaultFolder(3).EntryID } catch {}
    $like = $needle.ToLower().Replace("'", "''")
    $filter = "@SQL=""urn:schemas:httpmail:subject"" LIKE '%$like%'"
    $ids = New-Object System.Collections.ArrayList
    function Collect-Mail($folder, $depth) {
        if ($depth -gt 8) { return }
        $isMail = $false
        try { $isMail = ([int]$folder.DefaultItemType -eq 0) } catch {}
        $fid = ""
        try { $fid = [string]$folder.EntryID } catch {}
        if ($isMail -and -not ($fid -and $fid -eq $deletedId)) {
            try {
                $hits = $folder.Items.Restrict($filter)
                $count = [int]$hits.Count
                for ($n = 1; $n -le $count; $n++) {
                    try {
                        $item = $hits.Item($n)
                        if ([int]$item.Class -ne 43) { continue }
                        [void]$ids.Add([string]$item.EntryID)
                    } catch {}
                }
            } catch {}
        }
        try {
            $childCount = [int]$folder.Folders.Count
            for ($i = 1; $i -le $childCount; $i++) {
                Collect-Mail ($folder.Folders.Item($i)) ($depth + 1)
            }
        } catch {}
    }
    Collect-Mail ($store.GetRootFolder()) 0
    $trashed = 0
    $failed = 0
    $lastError = ""
    $samples = New-Object System.Collections.ArrayList
    foreach ($id in $ids) {
        try {
            $item = $ns.GetItemFromID([string]$id, $storeId)
            $sample = ""
            try { $sample = [string]$item.Subject } catch {}
            $item.Delete()
            $trashed++
            if ($samples.Count -lt 5 -and $sample) { [void]$samples.Add($sample) }
        } catch {
            $failed++
            $lastError = $_.Exception.Message
        }
    }
    if ($ids.Count -eq 0) { throw "No mail in your mailbox has that subject." }
    if ($trashed -eq 0) { throw "Outlook refused to move them to Deleted Items. $lastError" }
    Emit-MailOpsJson @{
        ok = $true
        matched = $ids.Count
        trashed = $trashed
        failed = $failed
        mailbox = [string]$store.DisplayName
        samples = @($samples)
    }
"""
    res = _run_ps_file(ps, {"subject": needle}, timeout=900)
    if res.get("ok"):
        res["samples"] = res.get("samples") if isinstance(res.get("samples"), list) else []
        _log_action(f"trash subject={needle!r} trashed={res.get('trashed')} failed={res.get('failed')}")
    else:
        _log_action(f"trash failed subject={needle!r} error={res.get('error')}")
    return res


def map_mail_columns(store_name: str, folder_name: str = "Inbox") -> dict[str, Any]:
    """Read the Access mail columns from one folder inside the mailbox, not the store root."""
    if not str(store_name or "").strip():
        return {"ok": False, "error": "Select a mailbox first."}
    ps = r"""
    function Clip($val) {
        if ($null -eq $val) { return "" }
        $text = ([string]$val) -replace "\s+", " "
        $text = $text.Trim()
        if ($text.Length -gt 180) { return $text.Substring(0, 180) }
        return $text
    }
    $targetName = [string]$Params.store_name
    $wantFolder = [string]$Params.folder_name
    if (-not $wantFolder) { $wantFolder = "Inbox" }
    $store = $null
    foreach ($candidate in $ns.Stores) {
        if ([string]$candidate.DisplayName -eq $targetName) { $store = $candidate; break }
    }
    if ($null -eq $store) { throw "Outlook store not found: $targetName" }
    $script:inbox = $null
    function Find-MailFolder($folder, $depth) {
        if ($null -ne $script:inbox -or $depth -gt 6) { return }
        try {
            $count = [int]$folder.Folders.Count
            for ($i = 1; $i -le $count; $i++) {
                $child = $folder.Folders.Item($i)
                if ([string]$child.Name -eq $wantFolder) { $script:inbox = $child; return }
                Find-MailFolder $child ($depth + 1)
                if ($null -ne $script:inbox) { return }
            }
        } catch {}
    }
    Find-MailFolder ($store.GetRootFolder()) 0
    if ($null -eq $script:inbox) { throw "No folder named $wantFolder inside that mailbox." }
    $inbox = $script:inbox
    $item = $null
    $items = $inbox.Items
    try { $items.Sort("[ReceivedTime]", $true) } catch {}
    $limit = [Math]::Min(40, [int]$items.Count)
    for ($n = 1; $n -le $limit; $n++) {
        try {
            $candidate = $items.Item($n)
            if ([int]$candidate.Class -eq 43) { $item = $candidate; break }
        } catch {}
    }
    if ($null -eq $item) { throw "That folder has no mail item to sample." }

    $columns = New-Object System.Collections.ArrayList
    $senderName = ""
    $senderAddress = ""
    $senderSmtp = ""
    $senderError = ""
    try {
        $sender = $item.Sender
        if ($null -eq $sender) { $senderError = "Sender object is null" }
        else {
            try { $senderName = [string]$sender.Name } catch { $senderError = $_.Exception.Message }
            try { $senderAddress = [string]$sender.Address } catch { if (-not $senderError) { $senderError = $_.Exception.Message } }
            try {
                $exUser = $sender.GetExchangeUser()
                if ($null -ne $exUser) { $senderSmtp = [string]$exUser.PrimarySmtpAddress }
            } catch { if (-not $senderError) { $senderError = $_.Exception.Message } }
        }
    } catch { $senderError = $_.Exception.Message }
    $bodyText = ""
    $bodyError = ""
    try { $bodyText = Clip ([string]$item.Body) } catch { $bodyError = $_.Exception.Message }
    if (-not $bodyText) {
        try { $bodyText = Clip ([string]$item.GetInspector.WordEditor.Content.Text) } catch { if (-not $bodyError) { $bodyError = $_.Exception.Message } }
    }
    [void]$columns.Add(@{ heading = "Sender.Name"; property = "sender"; value = $senderName; error = $senderError })
    [void]$columns.Add(@{ heading = "Sender.Address"; property = "sender"; value = $senderAddress; error = "" })
    [void]$columns.Add(@{ heading = "Sender.Smtp"; property = "sender"; value = $senderSmtp; error = "" })
    [void]$columns.Add(@{ heading = "Body"; property = "body"; value = $bodyText; error = $bodyError })
    $viewError = ""
    try {
        foreach ($p in $item.ItemProperties) {
            $name = ""
            $type = ""
            $value = ""
            $readError = ""
            try { $name = [string]$p.Name } catch {}
            try { $type = [string]$p.Type } catch {}
            try { $value = Clip $p.Value } catch { $readError = $_.Exception.Message }
            [void]$columns.Add(@{ heading = $name; property = $type; value = $value; error = $readError })
        }
    } catch {
        $viewError = $_.Exception.Message
    }
    try {
        foreach ($p in $item.UserProperties) {
            $name = ""
            $value = ""
            $readError = ""
            try { $name = "User:" + [string]$p.Name } catch { $name = "User" }
            try { $value = Clip $p.Value } catch { $readError = $_.Exception.Message }
            [void]$columns.Add(@{ heading = $name; property = "user"; value = $value; error = $readError })
        }
    } catch {}
    $tableColumns = New-Object System.Collections.ArrayList
    $tableError = ""
    try {
        $table = $inbox.GetTable()
        $row = $table.GetNextRow()
        $vals = $row.GetValues()
        for ($i = 0; $i -lt $vals.Length; $i++) {
            $name = "column-" + ($i + 1)
            try { if (($i + 1) -le [int]$table.Columns.Count) { $name = [string]$table.Columns.Item($i + 1).Name } } catch {}
            [void]$tableColumns.Add(@{ column = $name; sample = (Clip $vals[$i]) })
        }
    } catch { $tableError = $_.Exception.Message }
    Emit-MailOpsJson @{
        ok = $true
        store_name = $targetName
        folder = [string]$inbox.FolderPath
        sample_subject = (Clip $item.Subject)
        column_count = $columns.Count
        columns = @($columns)
        table_columns = @($tableColumns)
        view_error = $viewError
        table_error = $tableError
    }
"""
    res = _run_ps_file(ps, {"store_name": store_name.strip(), "folder_name": (folder_name or "Inbox").strip() or "Inbox"}, timeout=90)
    if res.get("ok"):
        res["columns"] = res.get("columns") if isinstance(res.get("columns"), list) else []
        export_dir = DATA_DIR / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        (export_dir / "email-columns.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    return res


def handle_api_get(path: str) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    if clean == "/api/v1/outlook/status":
        return 200, get_status()
    if clean == "/api/v1/outlook/mailboxes":
        return 200, list_open_mailboxes()
    return None


def handle_api_post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    if clean == "/api/v1/outlook/columns":
        return 200, map_mail_columns(
            str((payload or {}).get("store_name") or ""),
            str((payload or {}).get("folder_name") or "Inbox"),
        )
    if clean == "/api/v1/outlook/trash":
        return 200, trash_my_subject(str((payload or {}).get("subject") or ""))
    if clean == "/api/v1/outlook/connect":
        return 200, connect_and_list_stores()
    if clean == "/api/v1/outlook/config":
        return 200, {"ok": True, "config": save_outlook_config(payload or {})}
    if clean == "/api/v1/outlook/folders":
        return 200, list_folders(
            str((payload or {}).get("store_name") or ""),
            int((payload or {}).get("max_depth") or 5),
        )
    if clean == "/api/v1/outlook/preview":
        return 200, preview_folder_metadata(
            str((payload or {}).get("store_name") or ""),
            str((payload or {}).get("folder_entry_id") or ""),
            int((payload or {}).get("limit") or 25),
        )
    if clean == "/api/v1/outlook/folders/create":
        body = payload or {}
        return 200, create_mail_folder(
            str(body.get("store_name") or ""),
            str(body.get("folder_name") or ""),
            str(body.get("parent_entry_id") or ""),
            str(body.get("folder_path") or ""),
        )
    if clean == "/api/v1/outlook/messages/move":
        return 200, move_messages(
            str((payload or {}).get("store_name") or ""),
            str((payload or {}).get("destination_entry_id") or ""),
            list((payload or {}).get("entry_ids") or []),
        )
    if clean == "/api/v1/outlook/folder/open":
        body = payload or {}
        return 200, create_in_open_folder(str(body.get("folder_name") or ""))
    if clean == "/api/v1/outlook/mailbox/folder":
        body = payload or {}
        return 200, create_in_mailbox(
            str(body.get("mailbox") or ""),
            str(body.get("folder_name") or ""),
            str(body.get("folder_path") or ""),
        )
    if clean == "/api/v1/outlook/mailbox/move":
        body = payload or {}
        return 200, move_inbox_messages(
            str(body.get("source_mailbox") or ""),
            str(body.get("dest_mailbox") or ""),
            str(body.get("folder_name") or ""),
            int(body.get("limit") or 25),
        )
    return None
