"""
MailOps Classic Outlook COM Connector (Milestone 1 - Read-Only).
Connects to the local authenticated Classic Outlook desktop profile without Graph credentials.
Never silently falls back to Microsoft Graph.

Driver strategy for Windows Embeddable Python 3.14:
  1. pywin32 (win32com.client + pythoncom) if installed in the portable runtime.
  2. Built-in Windows PowerShell 5.1 STA COM bridge (zero extra dependencies).
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "mailops.db"

OUTLOOK_READ_ONLY = True

EXCHANGE_STORE_TYPES = {
    0: "Other / Local",
    1: "Primary Exchange Mailbox",
    2: "Public Folders",
    3: "Local PST / OST Data File",
    4: "Delegate / Shared Mailbox",
}

DASL_INTERNET_MSG_ID = "http://schemas.microsoft.com/mapi/proptag/0x1035001F"
DASL_HAS_ATTACHMENTS = "http://schemas.microsoft.com/mapi/proptag/0x0E1B000B"
DASL_SENDER_EMAIL = "http://schemas.microsoft.com/mapi/proptag/0x0C1F001F"


def _log_audit(action: str, details: str = "") -> None:
    if not DB_PATH.exists():
        return
    try:
        conn = sqlite3.connect(str(DB_PATH))
        cols = [r[1] for r in conn.execute("PRAGMA table_info(audit_events)").fetchall()]
        if not cols:
            conn.close()
            return
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        row: dict[str, Any] = {}
        for col in cols:
            cl = col.lower()
            if cl in ("event_type", "action", "event_name"):
                row[col] = action
            elif cl in ("details", "detail", "message", "description", "payload", "metadata_json"):
                row[col] = details
            elif cl in ("actor", "user", "created_by"):
                row[col] = "local_operator"
            elif cl in ("created_at", "timestamp", "occurred_at"):
                row[col] = now
            elif cl in ("severity", "level"):
                row[col] = "info"
        if row:
            keys = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            conn.execute(f"INSERT INTO audit_events ({keys}) VALUES ({placeholders})", tuple(row.values()))
            conn.commit()
        conn.close()
    except Exception:
        pass


def load_outlook_config() -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    raw: dict[str, Any] = {}
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except Exception:
            pass
    return {
        "connector_mode": raw.get("connector_mode", "outlook_com"),
        "outlook_source_store_id": raw.get("outlook_source_store_id", ""),
        "outlook_source_store_name": raw.get("outlook_source_store_name", ""),
        "outlook_shared_store_id": raw.get("outlook_shared_store_id", ""),
        "outlook_shared_store_name": raw.get("outlook_shared_store_name", ""),
        "read_only_enforced": True,
    }


def save_outlook_config(updates: dict[str, Any]) -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    raw: dict[str, Any] = {}
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except Exception:
            pass

    allowed = (
        "connector_mode",
        "outlook_source_store_id",
        "outlook_source_store_name",
        "outlook_shared_store_id",
        "outlook_shared_store_name",
    )
    for k in allowed:
        if k in (updates or {}):
            raw[k] = updates[k]
    raw["read_only_enforced"] = True
    CONFIG_PATH.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    _log_audit(
        "outlook_config_updated",
        f"mode={raw.get('connector_mode')} source={raw.get('outlook_source_store_name')} shared={raw.get('outlook_shared_store_name')}",
    )
    return load_outlook_config()


def detect_com_environment() -> dict[str, Any]:
    has_pywin32 = False
    pywin32_error = ""
    try:
        import pythoncom  # noqa: F401
        import win32com.client  # noqa: F401
        has_pywin32 = True
    except Exception as exc:
        pywin32_error = str(exc)

    has_comtypes = False
    try:
        import comtypes.client  # noqa: F401
        has_comtypes = True
    except Exception:
        pass

    ps_path = shutil.which("powershell.exe") or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    has_powershell = Path(ps_path).exists()

    exe_dir = Path(sys.executable).resolve().parent
    pth_files = [p.name for p in exe_dir.glob("*._pth")]
    is_embeddable = len(pth_files) > 0

    if has_pywin32:
        active_driver = "pywin32"
    elif has_powershell:
        active_driver = "powershell_com_bridge"
    else:
        active_driver = "unavailable"

    return {
        "python_executable": sys.executable,
        "python_version": sys.version.split()[0],
        "is_embeddable_python": is_embeddable,
        "pth_files": pth_files,
        "has_pywin32": has_pywin32,
        "pywin32_note": "Available" if has_pywin32 else f"Not installed ({pywin32_error})",
        "has_comtypes": has_comtypes,
        "has_powershell_com": has_powershell,
        "active_driver": active_driver,
        "read_only_enforced": OUTLOOK_READ_ONLY,
        "graph_fallback_disabled": True,
    }


def _run_ps_json(ps_script: str, timeout: int = 45) -> dict[str, Any]:
    ps_exe = shutil.which("powershell.exe") or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    if not Path(ps_exe).exists():
        return {"ok": False, "error": "Windows PowerShell 5.1 not found and pywin32 is not installed."}

    wrapped = (
        "$ErrorActionPreference = 'Stop'\n"
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n"
        "try {\n"
        + ps_script
        + "\n} catch {\n"
        "  $err = @{ ok = $false; error = $_.Exception.Message; detail = ($_.Exception.ToString()) }\n"
        "  $err | ConvertTo-Json -Depth 4 -Compress\n"
        "}\n"
    )
    proc = subprocess.run(
        [ps_exe, "-NoProfile", "-NonInteractive", "-STA", "-Command", "-"],
        input=wrapped,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    out = (proc.stdout or "").strip()
    if not out:
        err_txt = (proc.stderr or "").strip() or f"PowerShell exited with code {proc.returncode}"
        return {"ok": False, "error": err_txt}

    # Parse last valid JSON line in case Outlook/PS emits startup notices
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except Exception:
                continue
    return {"ok": False, "error": f"Unexpected COM bridge output: {out[:400]}"}


def _ensure_list(val: Any) -> list[Any]:
    if val is None:
        return []
    if isinstance(val, list):
        return val
    return [val]


def probe_outlook_profile() -> dict[str, Any]:
    env = detect_com_environment()
    driver = env["active_driver"]
    if driver == "unavailable":
        return {
            "ok": False,
            "error": "No Outlook COM driver available (neither pywin32 nor PowerShell found). Graph fallback is disabled.",
            "environment": env,
        }

    if driver == "pywin32":
        res = _probe_via_pywin32()
    else:
        res = _probe_via_powershell()

    res["driver"] = driver
    res["environment"] = env
    res["read_only_enforced"] = True
    _log_audit("outlook_profile_probe", f"ok={res.get('ok')} driver={driver} stores={len(res.get('stores', []))}")
    return res


def _probe_via_pywin32() -> dict[str, Any]:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        outlook = win32com.client.Dispatch("Outlook.Application")
        ns = outlook.GetNamespace("MAPI")
        profile_name = ""
        current_user = ""
        try:
            profile_name = str(ns.CurrentProfileName or "")
        except Exception:
            pass
        try:
            current_user = str(ns.CurrentUser.Name or "")
        except Exception:
            pass

        stores: list[dict[str, Any]] = []
        for idx in range(1, ns.Stores.Count + 1):
            st = ns.Stores.Item(idx)
            stype = int(getattr(st, "ExchangeStoreType", 0) or 0)
            root_folder_count = 0
            root_entry_id = ""
            try:
                rf = st.GetRootFolder()
                root_folder_count = int(rf.Folders.Count)
                root_entry_id = str(rf.EntryID)
            except Exception:
                pass
            stores.append({
                "display_name": str(getattr(st, "DisplayName", "") or ""),
                "store_id": str(getattr(st, "StoreID", "") or ""),
                "exchange_store_type": stype,
                "store_type_label": EXCHANGE_STORE_TYPES.get(stype, f"Type {stype}"),
                "is_data_file_store": bool(getattr(st, "IsDataFileStore", False)),
                "root_folder_count": root_folder_count,
                "root_entry_id": root_entry_id,
            })

        return {
            "ok": True,
            "outlook_version": str(getattr(outlook, "Version", "") or ""),
            "profile_name": profile_name,
            "current_user": current_user,
            "stores": stores,
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": f"Failed to connect to Classic Outlook via pywin32: {exc}. Ensure Classic Outlook is open under the same Windows user elevation.",
            "stores": [],
        }
    finally:
        pythoncom.CoUninitialize()


def _probe_via_powershell() -> dict[str, Any]:
    ps = r"""
$ol = New-Object -ComObject Outlook.Application
$ns = $ol.GetNamespace("MAPI")
$typeMap = @{ 0 = "Other / Local"; 1 = "Primary Exchange Mailbox"; 2 = "Public Folders"; 3 = "Local PST / OST Data File"; 4 = "Delegate / Shared Mailbox" }
$stores = @()
foreach ($st in $ns.Stores) {
  $stype = [int]$st.ExchangeStoreType
  $rfCount = 0
  $rfId = ""
  try {
    $rf = $st.GetRootFolder()
    $rfCount = [int]$rf.Folders.Count
    $rfId = [string]$rf.EntryID
  } catch {}
  $stores += @{
    display_name = [string]$st.DisplayName
    store_id = [string]$st.StoreID
    exchange_store_type = $stype
    store_type_label = $(if ($typeMap.ContainsKey($stype)) { $typeMap[$stype] } else { "Type $stype" })
    is_data_file_store = [bool]$st.IsDataFileStore
    root_folder_count = $rfCount
    root_entry_id = $rfId
  }
}
$curUser = ""
try { $curUser = [string]$ns.CurrentUser.Name } catch {}
$prof = ""
try { $prof = [string]$ns.CurrentProfileName } catch {}
@{
  ok = $true
  outlook_version = [string]$ol.Version
  profile_name = $prof
  current_user = $curUser
  stores = $stores
} | ConvertTo-Json -Depth 5 -Compress
"""
    res = _run_ps_json(ps)
    if res.get("ok"):
        res["stores"] = _ensure_list(res.get("stores"))
    return res


def enumerate_store_folders(store_id: str, max_depth: int = 8) -> dict[str, Any]:
    if not store_id:
        return {"ok": False, "error": "store_id is required"}

    env = detect_com_environment()
    driver = env["active_driver"]
    if driver == "pywin32":
        res = _folders_via_pywin32(store_id, max_depth)
    elif driver == "powershell_com_bridge":
        res = _folders_via_powershell(store_id, max_depth)
    else:
        return {"ok": False, "error": "No Outlook COM driver available."}

    res["driver"] = driver
    res["read_only_enforced"] = True
    _log_audit("outlook_folders_enumerated", f"ok={res.get('ok')} folders={len(res.get('folders', []))}")
    return res


def _folders_via_pywin32(store_id: str, max_depth: int) -> dict[str, Any]:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        outlook = win32com.client.Dispatch("Outlook.Application")
        ns = outlook.GetNamespace("MAPI")
        target = None
        for idx in range(1, ns.Stores.Count + 1):
            st = ns.Stores.Item(idx)
            if str(st.StoreID) == store_id:
                target = st
                break
        if target is None:
            return {"ok": False, "error": "Selected Outlook store was not found in the active profile."}

        folders: list[dict[str, Any]] = []
        total_items = 0

        def walk(folder: Any, prefix: str, depth: int) -> None:
            nonlocal total_items
            if depth > max_depth:
                return
            for i in range(1, folder.Folders.Count + 1):
                sub = folder.Folders.Item(i)
                name = str(getattr(sub, "Name", "") or "")
                fpath = f"{prefix}/{name}" if prefix else name
                default_type = int(getattr(sub, "DefaultItemType", -1))
                item_count = 0
                unread_count = 0
                try:
                    item_count = int(sub.Items.Count)
                    unread_count = int(getattr(sub, "UnReadItemCount", 0) or 0)
                except Exception:
                    pass
                if default_type == 0:
                    total_items += item_count
                folders.append({
                    "name": name,
                    "path": fpath,
                    "entry_id": str(sub.EntryID),
                    "store_id": store_id,
                    "depth": depth,
                    "default_item_type": default_type,
                    "is_mail_folder": default_type == 0,
                    "item_count": item_count,
                    "unread_count": unread_count,
                })
                try:
                    if sub.Folders.Count > 0:
                        walk(sub, fpath, depth + 1)
                except Exception:
                    pass

        walk(target.GetRootFolder(), "", 0)
        return {
            "ok": True,
            "store_name": str(target.DisplayName),
            "store_id": store_id,
            "folder_count": len(folders),
            "estimated_mail_items": total_items,
            "folders": folders,
        }
    except Exception as exc:
        return {"ok": False, "error": f"Folder enumeration failed: {exc}"}
    finally:
        pythoncom.CoUninitialize()


def _folders_via_powershell(store_id: str, max_depth: int) -> dict[str, Any]:
    safe_id = store_id.replace("'", "''")
    ps = f"""
$ol = New-Object -ComObject Outlook.Application
$ns = $ol.GetNamespace("MAPI")
$target = $null
foreach ($st in $ns.Stores) {{
  if ([string]$st.StoreID -eq '{safe_id}') {{ $target = $st; break }}
}}
if ($null -eq $target) {{ throw "Selected Outlook store was not found in the active profile." }}

$script:folders = New-Object System.Collections.ArrayList
$script:totalMail = 0

function Walk-Folder($f, $prefix, $depth) {{
  if ($depth -gt {int(max_depth)}) {{ return }}
  foreach ($sub in $f.Folders) {{
    $name = [string]$sub.Name
    $fpath = if ($prefix) {{ "$prefix/$name" }} else {{ $name }}
    $dtype = -1
    $icount = 0
    $ucount = 0
    try {{ $dtype = [int]$sub.DefaultItemType }} catch {{}}
    try {{ $icount = [int]$sub.Items.Count }} catch {{}}
    try {{ $ucount = [int]$sub.UnReadItemCount }} catch {{}}
    if ($dtype -eq 0) {{ $script:totalMail += $icount }}
    [void]$script:folders.Add(@{{
      name = $name
      path = $fpath
      entry_id = [string]$sub.EntryID
      store_id = '{safe_id}'
      depth = $depth
      default_item_type = $dtype
      is_mail_folder = ($dtype -eq 0)
      item_count = $icount
      unread_count = $ucount
    }})
    try {{
      if ($sub.Folders.Count -gt 0) {{ Walk-Folder $sub $fpath ($depth + 1) }}
    }} catch {{}}
  }}
}}

Walk-Folder ($target.GetRootFolder()) "" 0
@{{
  ok = $true
  store_name = [string]$target.DisplayName
  store_id = '{safe_id}'
  folder_count = $script:folders.Count
  estimated_mail_items = $script:totalMail
  folders = @($script:folders)
}} | ConvertTo-Json -Depth 5 -Compress
"""
    res = _run_ps_json(ps, timeout=90)
    if res.get("ok"):
        res["folders"] = _ensure_list(res.get("folders"))
    return res


def preview_folder_table(store_id: str, folder_entry_id: str, limit: int = 25) -> dict[str, Any]:
    """Read-only MAPI GetTable() metadata preview. Never downloads bodies or attachments."""
    if not store_id or not folder_entry_id:
        return {"ok": False, "error": "store_id and folder_entry_id are required"}
    limit = max(1, min(int(limit or 25), 200))

    env = detect_com_environment()
    driver = env["active_driver"]
    if driver == "pywin32":
        res = _preview_table_pywin32(store_id, folder_entry_id, limit)
    elif driver == "powershell_com_bridge":
        res = _preview_table_powershell(store_id, folder_entry_id, limit)
    else:
        return {"ok": False, "error": "No Outlook COM driver available."}

    res["driver"] = driver
    res["bodies_downloaded"] = False
    res["attachments_downloaded"] = False
    return res


def _preview_table_pywin32(store_id: str, folder_entry_id: str, limit: int) -> dict[str, Any]:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        outlook = win32com.client.Dispatch("Outlook.Application")
        ns = outlook.GetNamespace("MAPI")
        folder = ns.GetFolderFromID(folder_entry_id, store_id)
        table = folder.GetTable()
        table.Columns.RemoveAll()
        cols = [
            "EntryID",
            "Subject",
            "SenderName",
            "ReceivedTime",
            "Size",
            "MessageClass",
            "UnRead",
            "ConversationTopic",
            DASL_INTERNET_MSG_ID,
            DASL_HAS_ATTACHMENTS,
            DASL_SENDER_EMAIL,
        ]
        for c in cols:
            table.Columns.Add(c)

        rows: list[dict[str, Any]] = []
        while not table.EndOfTable and len(rows) < limit:
            r = table.GetNextRow()
            vals = r.GetValues()
            rows.append({
                "entry_id": str(vals[0] or ""),
                "subject": str(vals[1] or ""),
                "sender_name": str(vals[2] or ""),
                "received_time": str(vals[3] or ""),
                "size_bytes": int(vals[4] or 0),
                "message_class": str(vals[5] or ""),
                "unread": bool(vals[6]),
                "conversation_topic": str(vals[7] or ""),
                "internet_message_id": str(vals[8] or ""),
                "has_attachments": bool(vals[9]),
                "sender_email": str(vals[10] or ""),
            })

        return {
            "ok": True,
            "folder_name": str(folder.Name),
            "total_in_table": int(table.GetRowCount()),
            "returned": len(rows),
            "items": rows,
        }
    except Exception as exc:
        return {"ok": False, "error": f"MAPI GetTable preview failed: {exc}"}
    finally:
        pythoncom.CoUninitialize()


def _preview_table_powershell(store_id: str, folder_entry_id: str, limit: int) -> dict[str, Any]:
    s_store = store_id.replace("'", "''")
    s_entry = folder_entry_id.replace("'", "''")
    ps = f"""
$ol = New-Object -ComObject Outlook.Application
$ns = $ol.GetNamespace("MAPI")
$folder = $ns.GetFolderFromID('{s_entry}', '{s_store}')
$table = $folder.GetTable()
$table.Columns.RemoveAll()
$cols = @(
  "EntryID", "Subject", "SenderName", "ReceivedTime", "Size",
  "MessageClass", "UnRead", "ConversationTopic",
  "{DASL_INTERNET_MSG_ID}", "{DASL_HAS_ATTACHMENTS}", "{DASL_SENDER_EMAIL}"
)
foreach ($c in $cols) {{ [void]$table.Columns.Add($c) }}
$total = [int]$table.GetRowCount()
$items = New-Object System.Collections.ArrayList
while ((-not $table.EndOfTable) -and ($items.Count -lt {int(limit)})) {{
  $r = $table.GetNextRow()
  $v = $r.GetValues()
  $dt = ""
  try {{ if ($v[3]) {{ $dt = ([datetime]$v[3]).ToString("o") }} }} catch {{ $dt = [string]$v[3] }}
  [void]$items.Add(@{{
    entry_id = [string]$v[0]
    subject = [string]$v[1]
    sender_name = [string]$v[2]
    received_time = $dt
    size_bytes = $(if ($v[4]) {{ [int]$v[4] }} else {{ 0 }})
    message_class = [string]$v[5]
    unread = [bool]$v[6]
    conversation_topic = [string]$v[7]
    internet_message_id = [string]$v[8]
    has_attachments = [bool]$v[9]
    sender_email = [string]$v[10]
  }})
}}
@{{
  ok = $true
  folder_name = [string]$folder.Name
  total_in_table = $total
  returned = $items.Count
  items = @($items)
}} | ConvertTo-Json -Depth 5 -Compress
"""
    res = _run_ps_json(ps, timeout=60)
    if res.get("ok"):
        res["items"] = _ensure_list(res.get("items"))
    return res


def handle_api_get(path: str) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    if clean == "/api/v1/outlook/status":
        return 200, {
            "ok": True,
            "config": load_outlook_config(),
            "environment": detect_com_environment(),
            "read_only_enforced": OUTLOOK_READ_ONLY,
        }
    return None


def handle_api_post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    if clean == "/api/v1/outlook/config":
        return 200, {"ok": True, "config": save_outlook_config(payload or {})}
    if clean == "/api/v1/outlook/probe":
        return 200, probe_outlook_profile()
    if clean == "/api/v1/outlook/folders":
        return 200, enumerate_store_folders(
            str((payload or {}).get("store_id", "")),
            int((payload or {}).get("max_depth", 8) or 8),
        )
    if clean == "/api/v1/outlook/preview-table":
        return 200, preview_folder_table(
            str((payload or {}).get("store_id", "")),
            str((payload or {}).get("folder_entry_id", "")),
            int((payload or {}).get("limit", 25) or 25),
        )
    return None
