r"""
MailOps Outlook Milestone 1 Updater (Classic Outlook COM - Read-Only)

- Pure stdlib + hardened PowerShell STA COM bridge (-EncodedCommand UTF-16LE)
  with automatic pywin32 support if installed.
- Connects to existing authenticated Classic Outlook profile (no Graph credentials).
- Enumerates Source & Shared Mailbox stores, folder trees, and fast MAPI GetTable()
  metadata previews (no body or attachment downloads).
- AST-verified writes with automatic backups to data/backups/pre_outlook_m1_<ts>/.
"""

import ast
import datetime
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TS = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
BACKUP_DIR = ROOT / "data" / "backups" / f"pre_outlook_m1_{TS}"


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


OUTLOOK_CLIENT_PY = r'''"""
MailOps Classic Outlook COM Connector (Milestone 1 - Read-Only).
Supports Windows Embeddable Python 3.14 via a hardened PowerShell STA COM bridge
using UTF-16LE -EncodedCommand, and uses pywin32 automatically if installed.
Never falls back to Microsoft Graph. Never moves or modifies live items.
"""

from __future__ import annotations

import base64
import datetime
import json
import sqlite3
import subprocess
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
        cols = [r[1] for r in conn.execute("PRAGMA table_info(audit_events)").fetchall()]
        if cols:
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            row: dict[str, Any] = {}
            for col in cols:
                cl = col.lower()
                if cl in ("event_type", "action", "event_name"):
                    row[col] = action
                elif cl in ("details", "detail", "message", "description", "payload", "metadata_json"):
                    row[col] = details
                elif cl in ("actor", "user", "created_by"):
                    row[col] = "outlook_com_operator"
                elif cl in ("created_at", "timestamp", "occurred_at"):
                    row[col] = now
                elif cl in ("severity", "level"):
                    row[col] = "info"
            if row:
                keys = ", ".join(row.keys())
                q = ", ".join("?" for _ in row)
                conn.execute(f"INSERT INTO audit_events ({keys}) VALUES ({q})", tuple(row.values()))
                conn.commit()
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
        "read_only_enforced": True,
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
            foreach ($sub in $folder.Folders) {
                Walk-Folder $sub $path ($depth + 1)
            }
        } catch {}
    }

    $root = $targetStore.GetRootFolder()
    foreach ($sub in $root.Folders) {
        Walk-Folder $sub "" 0
    }

    Emit-MailOpsJson @{
        ok = $true
        store_name = $targetName
        folder_count = $results.Count
        folders = @($results)
    }
    """
    res = _run_ps_com(ps, {"store_name": store_name, "max_depth": int(max_depth)}, timeout=60)
    if res.get("ok"):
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


def handle_api_get(path: str) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    if clean == "/api/v1/outlook/status":
        return 200, get_status()
    return None


def handle_api_post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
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
    return None
'''


OUTLOOK_JS = r'''// MailOps Classic Outlook COM Integration Panel (Milestone 1 - Read-Only)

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

function fmtNum(v) {
  return Number(v ?? 0).toLocaleString();
}

export async function mountOutlookPanel(container) {
  if (!container) return;

  let status = {};
  try {
    status = await apiJson("/api/v1/outlook/status");
  } catch (err) {
    container.innerHTML = `<div class="card" style="padding:16px;"><p style="color:#b91c1c;">Unable to load Outlook status: ${esc(err.message)}</p></div>`;
    return;
  }

  container.innerHTML = `
    <div class="card" style="padding:18px;margin-bottom:18px;border-left:4px solid #102746;">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px;">
        <div>
          <h3 style="margin:0 0 4px 0;">Classic Outlook Desktop Integration (Primary Connector)</h3>
          <p style="margin:0;font-size:13px;opacity:0.85;">
            Driver: <strong>${esc(status.driver)}</strong> | No Graph credentials required | Read-only inventory mode
          </p>
        </div>
        <span style="padding:5px 11px;border-radius:999px;background:#e6f4ea;color:#137333;font-weight:600;font-size:12px;">
          Read-Only Enforced
        </span>
      </div>

      <div style="display:flex;flex-wrap:wrap;gap:10px;margin-bottom:14px;">
        <button id="ol-btn-connect" class="btn btn-primary">1. Connect &amp; Enumerate Outlook Stores</button>
        <button id="ol-btn-save" class="btn">Save Selected Stores</button>
        <button id="ol-btn-inspect-src" class="btn">2. Inspect Source Folders (Read-Only)</button>
        <button id="ol-btn-inspect-shr" class="btn">Inspect Shared Mailbox Folders (Read-Only)</button>
      </div>

      <div id="ol-conn-msg" style="font-size:13px;margin-bottom:12px;"></div>

      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px;margin-bottom:12px;">
        <label style="display:flex;flex-direction:column;gap:4px;">
          <span><strong>Source Mailbox Store</strong></span>
          <select id="ol-src-select">
            <option value="${esc(status.outlook_source_store)}">${esc(status.outlook_source_store || "-- Connect to list stores --")}</option>
          </select>
        </label>
        <label style="display:flex;flex-direction:column;gap:4px;">
          <span><strong>Authorized Shared Mailbox Store</strong></span>
          <select id="ol-shr-select">
            <option value="${esc(status.outlook_shared_store)}">${esc(status.outlook_shared_store || "-- Connect to list stores --")}</option>
          </select>
        </label>
      </div>

      <div id="ol-folders-box" style="margin-top:12px;"></div>
      <div id="ol-preview-box" style="margin-top:14px;"></div>
    </div>
  `;

  const msgEl = container.querySelector("#ol-conn-msg");
  const srcSel = container.querySelector("#ol-src-select");
  const shrSel = container.querySelector("#ol-shr-select");
  const foldersBox = container.querySelector("#ol-folders-box");
  const previewBox = container.querySelector("#ol-preview-box");

  function populateSelect(sel, stores, currentVal) {
    const opts = ['<option value="">-- Select Outlook Store --</option>'];
    for (const st of stores) {
      const name = st.display_name || "";
      const selected = name === currentVal ? "selected" : "";
      opts.push(`<option value="${esc(name)}" ${selected}>${esc(name)}</option>`);
    }
    sel.innerHTML = opts.join("");
  }

  container.querySelector("#ol-btn-connect").addEventListener("click", async () => {
    msgEl.innerHTML = "Connecting to Classic Outlook profile via STA COM bridge...";
    try {
      const res = await apiJson("/api/v1/outlook/connect", { method: "POST", body: "{}" });
      if (!res.ok) {
        msgEl.innerHTML = `<span style="color:#b91c1c;"><strong>Connection failed:</strong> ${esc(res.error)} ${res.hint ? "-- " + esc(res.hint) : ""}</span>`;
        return;
      }
      const stores = res.stores || [];
      populateSelect(srcSel, stores, srcSel.value || status.outlook_source_store);
      populateSelect(shrSel, stores, shrSel.value || status.outlook_shared_store);
      msgEl.innerHTML = `<span style="color:#137333;"><strong>Connected!</strong> Profile: <code>${esc(res.profile_name || "Default")}</code> | User: <strong>${esc(res.current_user || "Active")}</strong> | Stores found: <strong>${fmtNum(stores.length)}</strong></span>`;
    } catch (err) {
      msgEl.innerHTML = `<span style="color:#b91c1c;">Error: ${esc(err.message)}</span>`;
    }
  });

  container.querySelector("#ol-btn-save").addEventListener("click", async () => {
    msgEl.textContent = "Saving store selection...";
    try {
      await apiJson("/api/v1/outlook/config", {
        method: "POST",
        body: JSON.stringify({
          connector_mode: "outlook_com",
          outlook_source_store: srcSel.value,
          outlook_shared_store: shrSel.value,
        }),
      });
      msgEl.innerHTML = `<span style="color:#137333;">Saved Source and Shared Mailbox store selection.</span>`;
    } catch (err) {
      msgEl.innerHTML = `<span style="color:#b91c1c;">Save failed: ${esc(err.message)}</span>`;
    }
  });

  async function inspectFolders(storeName, label) {
    if (!storeName) {
      foldersBox.innerHTML = `<p style="color:#b91c1c;">Select a ${esc(label)} store first.</p>`;
      return;
    }
    foldersBox.innerHTML = `<p>Enumerating folders in <strong>${esc(storeName)}</strong> (read-only)...</p>`;
    previewBox.innerHTML = "";
    try {
      const res = await apiJson("/api/v1/outlook/folders", {
        method: "POST",
        body: JSON.stringify({ store_name: storeName, max_depth: 5 }),
      });
      if (!res.ok) {
        foldersBox.innerHTML = `<p style="color:#b91c1c;">${esc(res.error)}</p>`;
        return;
      }
      const folders = res.folders || [];
      const totalItems = folders.reduce((acc, f) => acc + Number(f.item_count || 0), 0);
      const rows = folders.map((f) => `
        <tr>
          <td style="padding:6px 8px;border-bottom:1px solid #e2e8f0;">${esc(f.path)}</td>
          <td style="padding:6px 8px;border-bottom:1px solid #e2e8f0;text-align:right;">${fmtNum(f.item_count)}</td>
          <td style="padding:6px 8px;border-bottom:1px solid #e2e8f0;text-align:right;">${fmtNum(f.unread_count)}</td>
          <td style="padding:6px 8px;border-bottom:1px solid #e2e8f0;text-align:right;">
            <button class="btn ol-btn-preview" data-store="${esc(storeName)}" data-entry="${esc(f.entry_id)}" data-path="${esc(f.path)}" style="padding:3px 8px;font-size:12px;">Preview Metadata (25)</button>
          </td>
        </tr>
      `).join("");

      foldersBox.innerHTML = `
        <h4 style="margin:8px 0;">${esc(label)}: ${esc(storeName)} -- ${fmtNum(folders.length)} folders, ${fmtNum(totalItems)} total items</h4>
        <div style="max-height:320px;overflow:auto;border:1px solid #cbd5e1;border-radius:6px;">
          <table style="width:100%;border-collapse:collapse;font-size:13px;">
            <thead style="background:#f1f5f9;position:sticky;top:0;">
              <tr>
                <th style="text-align:left;padding:6px 8px;">Folder Path</th>
                <th style="text-align:right;padding:6px 8px;">Items</th>
                <th style="text-align:right;padding:6px 8px;">Unread</th>
                <th style="text-align:right;padding:6px 8px;">Action</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      `;

      foldersBox.querySelectorAll(".ol-btn-preview").forEach((btn) => {
        btn.addEventListener("click", () => {
          previewFolder(btn.dataset.store, btn.dataset.entry, btn.dataset.path);
        });
      });
    } catch (err) {
      foldersBox.innerHTML = `<p style="color:#b91c1c;">Error: ${esc(err.message)}</p>`;
    }
  }

  async function previewFolder(storeName, entryId, folderPath) {
    previewBox.innerHTML = `<p>Reading MAPI GetTable() metadata for <strong>${esc(folderPath)}</strong> (no bodies/attachments)...</p>`;
    try {
      const res = await apiJson("/api/v1/outlook/preview", {
        method: "POST",
        body: JSON.stringify({ store_name: storeName, folder_entry_id: entryId, limit: 25 }),
      });
      if (!res.ok) {
        previewBox.innerHTML = `<p style="color:#b91c1c;">${esc(res.error)}</p>`;
        return;
      }
      const items = res.items || [];
      const rows = items.map((m) => `
        <tr>
          <td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;white-space:nowrap;">${esc(m.received_time)}</td>
          <td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;">${esc(m.sender_name)}</td>
          <td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;">${esc(m.subject)}</td>
          <td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;text-align:right;">${fmtNum(Math.round((m.size_bytes || 0) / 1024))} KB</td>
        </tr>
      `).join("");
      previewBox.innerHTML = `
        <h4 style="margin:8px 0;">Metadata Preview: ${esc(folderPath)} (${fmtNum(items.length)} of ${fmtNum(res.total_items)} items)</h4>
        <p style="margin:0 0 6px 0;font-size:12px;opacity:0.8;">${esc(res.method)}</p>
        <div style="max-height:280px;overflow:auto;border:1px solid #cbd5e1;border-radius:6px;">
          <table style="width:100%;border-collapse:collapse;font-size:12px;">
            <thead style="background:#f1f5f9;position:sticky;top:0;">
              <tr>
                <th style="text-align:left;padding:5px 8px;">Received</th>
                <th style="text-align:left;padding:5px 8px;">Sender</th>
                <th style="text-align:left;padding:5px 8px;">Subject</th>
                <th style="text-align:right;padding:5px 8px;">Size</th>
              </tr>
            </thead>
            <tbody>${rows || '<tr><td colspan="4" style="padding:8px;">No items in this folder.</td></tr>'}</tbody>
          </table>
        </div>
      `;
    } catch (err) {
      previewBox.innerHTML = `<p style="color:#b91c1c;">Preview error: ${esc(err.message)}</p>`;
    }
  }

  container.querySelector("#ol-btn-inspect-src").addEventListener("click", () => inspectFolders(srcSel.value, "Source Mailbox"));
  container.querySelector("#ol-btn-inspect-shr").addEventListener("click", () => inspectFolders(shrSel.value, "Shared Mailbox"));
}
'''


def wire_main_py() -> None:
    main_path = ROOT / "backend" / "main.py"
    if not main_path.exists():
        print("[SKIP] backend/main.py not found")
        return

    src = main_path.read_text(encoding="utf-8")
    if "_outlook_client.handle_api_get" in src:
        print("[INFO] backend/main.py already wired for Outlook Milestone 1 routes")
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
        print("[WARN] Could not locate do_GET/do_POST in backend/main.py; left untouched.")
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
        f"{get_ind}_ol_res = _outlook_client.handle_api_get(self.path)\n"
        f"{get_ind}if _ol_res is not None:\n"
        f"{get_ind}    _body = json.dumps(_ol_res[1]).encode('utf-8')\n"
        f"{get_ind}    self.send_response(_ol_res[0])\n"
        f"{get_ind}    self.send_header('Content-Type', 'application/json; charset=utf-8')\n"
        f"{get_ind}    self.send_header('Content-Length', str(len(_body)))\n"
        f"{get_ind}    self.end_headers()\n"
        f"{get_ind}    self.wfile.write(_body)\n"
        f"{get_ind}    return\n"
    )

    post_hook = (
        f"{post_ind}if self.path.split('?', 1)[0].rstrip('/').startswith('/api/v1/outlook/'):\n"
        f"{post_ind}    _clen = int(self.headers.get('Content-Length', '0') or 0)\n"
        f"{post_ind}    _raw = self.rfile.read(_clen).decode('utf-8') if _clen > 0 else '{{}}'\n"
        f"{post_ind}    _payload = json.loads(_raw) if _raw.strip() else {{}}\n"
        f"{post_ind}    _ol_res = _outlook_client.handle_api_post(self.path, _payload)\n"
        f"{post_ind}    if _ol_res is not None:\n"
        f"{post_ind}        _body = json.dumps(_ol_res[1]).encode('utf-8')\n"
        f"{post_ind}        self.send_response(_ol_res[0])\n"
        f"{post_ind}        self.send_header('Content-Type', 'application/json; charset=utf-8')\n"
        f"{post_ind}        self.send_header('Content-Length', str(len(_body)))\n"
        f"{post_ind}        self.end_headers()\n"
        f"{post_ind}        self.wfile.write(_body)\n"
        f"{post_ind}        return\n"
    )

    import_stmt = "import json\nfrom backend import outlook_client as _outlook_client\n"

    for idx, text in sorted(
        [(get_idx, get_hook), (post_idx, post_hook), (import_line_idx, import_stmt)],
        key=lambda x: x[0],
        reverse=True,
    ):
        lines.insert(idx, text)

    safe_write_python(main_path, "".join(lines))


def mount_in_settings_js() -> None:
    settings_path = ROOT / "js" / "settings.js"
    if not settings_path.exists():
        print("[SKIP] js/settings.js not found")
        return
    src = settings_path.read_text(encoding="utf-8")
    if "mountOutlookPanel" in src:
        print("[INFO] js/settings.js already mounts Outlook panel")
        return

    backup_file(settings_path)
    if "import { mountOutlookPanel }" not in src:
        src = 'import { mountOutlookPanel } from "./outlook.js";\n' + src

    anchor = '<div class="settings-view"'
    idx = src.find(anchor)
    if idx != -1:
        gt = src.find(">", idx)
        if gt != -1:
            src = src[: gt + 1] + '\n      <div id="outlook-com-mount"></div>' + src[gt + 1 :]

    hook_anchor = 'root.querySelector("#btn-save-settings")'
    if hook_anchor in src:
        src = src.replace(
            hook_anchor,
            'mountOutlookPanel(root.querySelector("#outlook-com-mount"));\n\n  ' + hook_anchor,
            1,
        )

    settings_path.write_text(src, encoding="utf-8")
    print("[OK] Mounted Classic Outlook COM panel at top of js/settings.js")


def run_cli_self_test() -> None:
    print("\n--- Running Outlook COM Self-Test (Read-Only) ---")
    sys.path.insert(0, str(ROOT))
    try:
        from backend import outlook_client

        st = outlook_client.get_status()
        print(f"Driver: {st.get('driver')}")
        res = outlook_client.connect_and_list_stores()
        if res.get("ok"):
            print(f"[PASS] Connected to Outlook! Profile={res.get('profile_name')!r}, User={res.get('current_user')!r}")
            for s in res.get("stores", []):
                print(f"  - Store: {s.get('display_name')} (root={s.get('root_folder_name')}, type={s.get('exchange_store_type')})")
        else:
            print(f"[FAIL] {res.get('error')}")
            if res.get("hint"):
                print(f"       Hint: {res.get('hint')}")
            if res.get("stderr"):
                print(f"       Stderr: {res.get('stderr')}")
    except Exception as exc:
        print(f"[FAIL] Self-test exception: {exc}")


def main() -> None:
    print("=== MailOps Outlook Milestone 1 Updater (Hardened COM Bridge) ===")
    safe_write_python(ROOT / "backend" / "outlook_client.py", OUTLOOK_CLIENT_PY)

    js_path = ROOT / "js" / "outlook.js"
    backup_file(js_path)
    js_path.parent.mkdir(parents=True, exist_ok=True)
    js_path.write_text(OUTLOOK_JS, encoding="utf-8")
    print("[OK] Wrote js/outlook.js")

    wire_main_py()
    mount_in_settings_js()
    run_cli_self_test()
    print("\n[DONE] Restart MailOps with .\\start_mailops.bat and open Settings.")


if __name__ == "__main__":
    main()
