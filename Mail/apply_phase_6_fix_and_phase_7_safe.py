r"""
MailOps Safe Updater: Phase 6 Hotfix + Phase 7 (Settings & M365 Graph Connection)
- Uses AST verification before writing any Python file (cannot break backend/main.py).
- Backs up all touched files to data/backups/pre_phase7_safe_<timestamp>/.
"""

import ast
import datetime
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TS = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
BACKUP_DIR = ROOT / "data" / "backups" / f"pre_phase7_safe_{TS}"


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


def patch_classification_js() -> None:
    js_path = ROOT / "js" / "classification.js"
    if not js_path.exists():
        print("[SKIP] js/classification.js not found")
        return

    src = js_path.read_text(encoding="utf-8")
    original = src

    helper = "const _fmtNum = (v) => Number(v ?? 0).toLocaleString();\n"
    if "const _fmtNum" not in src:
        src = helper + src

    pattern = re.compile(
        r"(?<![\w\.\)])([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)\.toLocaleString\(\)"
    )

    def _repl(match: re.Match) -> str:
        chain = match.group(1)
        root_ident = chain.split(".")[0]
        if root_ident in {"window", "Math", "Number", "Date", "Object", "Array"}:
            return match.group(0)
        safe_chain = "?. ".join(chain.split(".")).replace("?. ", "?.")
        return f"_fmtNum({safe_chain})"

    src, count = pattern.subn(_repl, src)
    if src != original:
        backup_file(js_path)
        js_path.write_text(src, encoding="utf-8")
        print(f"[OK] Patched js/classification.js ({count} .toLocaleString() call(s) guarded)")
    else:
        print("[INFO] js/classification.js already guarded or no matching .toLocaleString() calls found")


GRAPH_CLIENT_PY = r'''"""
MailOps Phase 7: Microsoft Graph Authorization, Settings, Diagnostics & SQLite Backups.
Pure Python stdlib (compatible with Windows Embeddable Python 3.14).
Tokens are stored strictly in-memory and never persisted to disk or config.json.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "mailops.db"
BACKUP_DIR = DATA_DIR / "backups"

FORBIDDEN_CONFIG_KEYS = {
    "client_secret",
    "password",
    "access_token",
    "refresh_token",
    "id_token",
    "token",
    "secret",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "demo_mode": True,
    "read_only_enforced": True,
    "tenant_id": "",
    "client_id": "",
    "source_mailbox": "",
    "shared_mailbox": "",
    "requested_scopes": [
        "User.Read",
        "Mail.ReadBasic.Shared",
        "Mail.Read.Shared",
    ],
}

_TOKEN_LOCK = threading.Lock()
_TOKEN_STATE: dict[str, Any] = {
    "access_token": None,
    "expires_at": 0.0,
    "scopes": [],
    "account_hint": "",
    "device_code": None,
    "device_expires_at": 0.0,
    "device_interval": 5,
}


def _strip_secrets(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k.lower() not in FORBIDDEN_CONFIG_KEYS}


def load_config() -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(_strip_secrets(raw))
        except Exception:
            pass
    # Safety guardrail: read-only stays enforced unless explicitly unlocked in later phases
    cfg["read_only_enforced"] = True
    return cfg


def save_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    clean = _strip_secrets(updates or {})
    allowed = {
        "demo_mode",
        "tenant_id",
        "client_id",
        "source_mailbox",
        "shared_mailbox",
        "requested_scopes",
    }
    for key in allowed:
        if key in clean:
            cfg[key] = clean[key]
    cfg["read_only_enforced"] = True
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    log_audit_event("settings_updated", f"demo_mode={cfg['demo_mode']} shared_mailbox={cfg['shared_mailbox']}")
    return cfg


def log_audit_event(action: str, details: str = "") -> None:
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


def get_auth_status() -> dict[str, Any]:
    cfg = load_config()
    with _TOKEN_LOCK:
        now = time.time()
        has_token = bool(_TOKEN_STATE["access_token"]) and now < float(_TOKEN_STATE["expires_at"])
        expires_in = max(0, int(float(_TOKEN_STATE["expires_at"]) - now)) if has_token else 0
        pending_device = bool(_TOKEN_STATE["device_code"]) and now < float(_TOKEN_STATE["device_expires_at"])
        scopes = list(_TOKEN_STATE["scopes"])
        account = _TOKEN_STATE["account_hint"]
    return {
        "demo_mode": bool(cfg["demo_mode"]),
        "read_only_enforced": True,
        "authenticated": True if cfg["demo_mode"] else has_token,
        "token_in_memory": has_token,
        "expires_in_seconds": expires_in,
        "pending_device_code": pending_device,
        "granted_scopes": scopes,
        "account_hint": "demo.operator@contoso.local" if cfg["demo_mode"] else account,
    }


def sign_out() -> dict[str, Any]:
    with _TOKEN_LOCK:
        _TOKEN_STATE["access_token"] = None
        _TOKEN_STATE["expires_at"] = 0.0
        _TOKEN_STATE["scopes"] = []
        _TOKEN_STATE["account_hint"] = ""
        _TOKEN_STATE["device_code"] = None
        _TOKEN_STATE["device_expires_at"] = 0.0
    log_audit_event("graph_sign_out", "Cleared in-memory OAuth token state")
    return {"ok": True, "status": get_auth_status()}


def _http_post_form(url: str, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
    body = urllib.parse.urlencode(form).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"error": "http_error", "error_description": raw}
    except Exception as exc:
        return 0, {"error": "network_error", "error_description": str(exc)}


def _http_get_graph(url: str, token: str) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"error": {"code": str(exc.code), "message": raw}}
    except Exception as exc:
        return 0, {"error": {"code": "network_error", "message": str(exc)}}


def start_device_code_flow() -> dict[str, Any]:
    cfg = load_config()
    if cfg["demo_mode"]:
        return {
            "ok": True,
            "demo_mode": True,
            "message": "Disconnected Demo Mode is active. Turn off Demo Mode to authenticate with Microsoft 365.",
        }
    tenant = (cfg.get("tenant_id") or "").strip()
    client_id = (cfg.get("client_id") or "").strip()
    if not tenant or not client_id:
        return {"ok": False, "error": "Tenant ID and Client ID are required before starting Device Code sign-in."}

    scopes = [s for s in cfg.get("requested_scopes", []) if s != "Mail.ReadWrite.Shared"]
    if "User.Read" not in scopes:
        scopes.insert(0, "User.Read")

    url = f"https://login.microsoftonline.com/{urllib.parse.quote(tenant)}/oauth2/v2.0/devicecode"
    code, data = _http_post_form(url, {"client_id": client_id, "scope": " ".join(scopes)})
    if code != 200 or "device_code" not in data:
        return {
            "ok": False,
            "error": data.get("error_description") or data.get("error") or f"Device code request failed ({code})",
        }

    with _TOKEN_LOCK:
        _TOKEN_STATE["device_code"] = data["device_code"]
        _TOKEN_STATE["device_expires_at"] = time.time() + int(data.get("expires_in", 900))
        _TOKEN_STATE["device_interval"] = int(data.get("interval", 5))

    log_audit_event("graph_device_code_started", f"scopes={','.join(scopes)}")
    return {
        "ok": True,
        "user_code": data.get("user_code"),
        "verification_uri": data.get("verification_uri"),
        "message": data.get("message"),
        "expires_in": data.get("expires_in", 900),
        "interval": data.get("interval", 5),
    }


def poll_device_code_token() -> dict[str, Any]:
    cfg = load_config()
    if cfg["demo_mode"]:
        return {"ok": True, "status": "demo_mode", "auth": get_auth_status()}

    with _TOKEN_LOCK:
        device_code = _TOKEN_STATE.get("device_code")
        expires_at = float(_TOKEN_STATE.get("device_expires_at", 0.0))

    if not device_code or time.time() >= expires_at:
        return {"ok": False, "status": "expired", "error": "No active device code session. Start sign-in again."}

    tenant = (cfg.get("tenant_id") or "").strip()
    client_id = (cfg.get("client_id") or "").strip()
    url = f"https://login.microsoftonline.com/{urllib.parse.quote(tenant)}/oauth2/v2.0/token"
    code, data = _http_post_form(
        url,
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": client_id,
            "device_code": device_code,
        },
    )
    if code == 200 and "access_token" in data:
        granted = (data.get("scope") or "").split()
        with _TOKEN_LOCK:
            _TOKEN_STATE["access_token"] = data["access_token"]
            _TOKEN_STATE["expires_at"] = time.time() + int(data.get("expires_in", 3600))
            _TOKEN_STATE["scopes"] = granted
            _TOKEN_STATE["device_code"] = None
            _TOKEN_STATE["device_expires_at"] = 0.0
        log_audit_event("graph_sign_in_success", f"granted_scopes={','.join(granted)}")
        return {"ok": True, "status": "authenticated", "auth": get_auth_status()}

    err = data.get("error", "unknown_error")
    if err in ("authorization_pending", "slow_down"):
        return {"ok": True, "status": "pending", "message": "Waiting for you to complete sign-in in the browser."}

    return {"ok": False, "status": "failed", "error": data.get("error_description") or err}


def _scope_matrix(granted: list[str], demo_mode: bool) -> list[dict[str, Any]]:
    gset = {s.lower() for s in granted}
    return [
        {
            "scope": "Mail.ReadBasic.Shared",
            "purpose": "Phase 8 read-only header/metadata inventory for shared mailbox",
            "status": "simulated" if demo_mode else ("granted" if "mail.readbasic.shared" in gset else "missing"),
        },
        {
            "scope": "Mail.Read.Shared",
            "purpose": "Phase 9 selective body fetch when explicitly authorized",
            "status": "simulated" if demo_mode else ("granted" if "mail.read.shared" in gset else "missing"),
        },
        {
            "scope": "Mail.ReadWrite.Shared",
            "purpose": "Phases 10-12 controlled migration (locked while Read-Only is enforced)",
            "status": "locked_read_only",
        },
    ]


def test_connection() -> dict[str, Any]:
    cfg = load_config()
    if cfg["demo_mode"]:
        return {
            "ok": True,
            "mode": "demo",
            "read_only_enforced": True,
            "signed_in_user": "demo.operator@contoso.local",
            "target_mailbox": cfg.get("shared_mailbox") or "shared-ops@contoso.local (Demo)",
            "folder_probe_count": 12,
            "scope_matrix": _scope_matrix([], demo_mode=True),
            "checks": [
                {"name": "Operating Mode", "ok": True, "detail": "Disconnected Demo Mode active (zero live Graph traffic)"},
                {"name": "Read-Only Guardrail", "ok": True, "detail": "Enforced; write scopes blocked"},
                {"name": "Local SQLite Database", "ok": DB_PATH.exists(), "detail": str(DB_PATH)},
            ],
        }

    with _TOKEN_LOCK:
        token = _TOKEN_STATE.get("access_token")
        valid = bool(token) and time.time() < float(_TOKEN_STATE.get("expires_at", 0.0))
        granted = list(_TOKEN_STATE.get("scopes", []))

    if not valid or not token:
        return {
            "ok": False,
            "mode": "live",
            "error": "Not signed in. Start Device Code sign-in first.",
            "scope_matrix": _scope_matrix([], demo_mode=False),
        }

    checks: list[dict[str, Any]] = []
    me_code, me_data = _http_get_graph("https://graph.microsoft.com/v1.0/me?$select=displayName,userPrincipalName,mail", token)
    upn = me_data.get("userPrincipalName") or me_data.get("mail") or ""
    if me_code == 200:
        with _TOKEN_LOCK:
            _TOKEN_STATE["account_hint"] = upn
        checks.append({"name": "Graph /me Identity", "ok": True, "detail": f"Signed in as {upn}"})
    else:
        checks.append({"name": "Graph /me Identity", "ok": False, "detail": str(me_data.get("error", me_code))})

    mailbox = (cfg.get("shared_mailbox") or cfg.get("source_mailbox") or "").strip()
    folder_count = 0
    if mailbox:
        mb_url = f"https://graph.microsoft.com/v1.0/users/{urllib.parse.quote(mailbox)}/mailFolders?$top=5&$select=id,displayName,totalItemCount"
        mb_code, mb_data = _http_get_graph(mb_url, token)
        if mb_code == 200:
            folder_count = len(mb_data.get("value", []))
            checks.append({"name": f"Read-Only Probe ({mailbox})", "ok": True, "detail": f"Retrieved {folder_count} sample folder(s)"})
        else:
            err_msg = mb_data.get("error", {}).get("message", str(mb_code))
            checks.append({"name": f"Read-Only Probe ({mailbox})", "ok": False, "detail": err_msg})
    else:
        checks.append({"name": "Shared Mailbox Probe", "ok": False, "detail": "No source or shared mailbox configured yet"})

    all_ok = all(c["ok"] for c in checks)
    log_audit_event("graph_connection_test", f"ok={all_ok} mailbox={mailbox}")
    return {
        "ok": all_ok,
        "mode": "live",
        "read_only_enforced": True,
        "signed_in_user": upn,
        "target_mailbox": mailbox,
        "folder_probe_count": folder_count,
        "scope_matrix": _scope_matrix(granted, demo_mode=False),
        "checks": checks,
    }


def list_db_backups() -> list[dict[str, Any]]:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    items = []
    for p in sorted(BACKUP_DIR.glob("mailops_*.db"), reverse=True):
        st = p.stat()
        items.append({
            "filename": p.name,
            "size_kb": round(st.st_size / 1024, 1),
            "created_at": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return items[:20]


def create_db_backup() -> dict[str, Any]:
    if not DB_PATH.exists():
        return {"ok": False, "error": "SQLite database not found at data/mailops.db"}
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = BACKUP_DIR / f"mailops_{ts}.db"
    src_conn = sqlite3.connect(str(DB_PATH))
    dst_conn = sqlite3.connect(str(dest))
    try:
        with dst_conn:
            src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    log_audit_event("db_backup_created", dest.name)
    return {"ok": True, "filename": dest.name, "backups": list_db_backups()}


def handle_api_get(path: str) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    if clean == "/api/v1/settings":
        return 200, {"config": load_config(), "auth": get_auth_status(), "backups": list_db_backups()}
    if clean == "/api/v1/graph/status":
        return 200, get_auth_status()
    if clean == "/api/v1/backups":
        return 200, {"backups": list_db_backups()}
    return None


def handle_api_post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    clean = path.split("?", 1)[0].rstrip("/")
    if clean == "/api/v1/settings":
        return 200, {"ok": True, "config": save_config(payload), "auth": get_auth_status()}
    if clean == "/api/v1/graph/device-code":
        return 200, start_device_code_flow()
    if clean == "/api/v1/graph/poll":
        return 200, poll_device_code_token()
    if clean == "/api/v1/graph/sign-out":
        return 200, sign_out()
    if clean == "/api/v1/graph/test":
        return 200, test_connection()
    if clean == "/api/v1/backups":
        return 200, create_db_backup()
    return None
'''


SETTINGS_JS = r'''// MailOps Phase 7: Settings & Microsoft Graph Connection Testing (Vanilla ES Module)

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

export async function renderSettings(container) {
  const root = typeof container === "string" ? document.querySelector(container) : container;
  if (!root) return;

  root.innerHTML = `<div class="card"><p>Loading Settings &amp; Microsoft Graph diagnostics...</p></div>`;

  let state;
  try {
    state = await apiJson("/api/v1/settings");
  } catch (err) {
    root.innerHTML = `<div class="card"><h3>Settings</h3><p class="text-danger">Unable to load settings: ${esc(err.message)}</p></div>`;
    return;
  }

  const cfg = state.config || {};
  const auth = state.auth || {};
  const backups = state.backups || [];

  root.innerHTML = `
    <div class="settings-view" style="display:grid;gap:16px;max-width:1040px;">
      <div class="card" style="padding:18px;">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
          <div>
            <h2 style="margin:0 0 4px 0;">Settings &amp; Microsoft Graph Connection</h2>
            <p style="margin:0;opacity:0.8;">Configure delegated least-privilege access, Disconnected Demo Mode, and SQLite backups.</p>
          </div>
          <span style="padding:6px 12px;border-radius:999px;background:#e6f4ea;color:#137333;font-weight:600;font-size:12px;">
            Read-Only Enforced
          </span>
        </div>
      </div>

      <div class="card" style="padding:18px;">
        <h3 style="margin-top:0;">1. Operating Mode &amp; Mailbox Configuration</h3>
        <label style="display:flex;align-items:center;gap:10px;margin-bottom:14px;cursor:pointer;">
          <input type="checkbox" id="cfg-demo-mode" ${cfg.demo_mode ? "checked" : ""} />
          <span><strong>Disconnected Demo Mode</strong> (no live Microsoft Graph network calls; uses local SQLite dataset)</span>
        </label>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;">
          <label style="display:flex;flex-direction:column;gap:4px;">
            <span>Entra Tenant ID (GUID or domain)</span>
            <input id="cfg-tenant-id" type="text" value="${esc(cfg.tenant_id)}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" />
          </label>
          <label style="display:flex;flex-direction:column;gap:4px;">
            <span>App Registration Client ID (Public Client)</span>
            <input id="cfg-client-id" type="text" value="${esc(cfg.client_id)}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" />
          </label>
          <label style="display:flex;flex-direction:column;gap:4px;">
            <span>Source Mailbox (UPN / Email)</span>
            <input id="cfg-source-mb" type="email" value="${esc(cfg.source_mailbox)}" placeholder="operator@company.com" />
          </label>
          <label style="display:flex;flex-direction:column;gap:4px;">
            <span>Shared / Target Mailbox (UPN / Email)</span>
            <input id="cfg-shared-mb" type="email" value="${esc(cfg.shared_mailbox)}" placeholder="shared-inbox@company.com" />
          </label>
        </div>
        <div style="margin-top:14px;display:flex;align-items:center;gap:12px;">
          <button id="btn-save-settings" class="btn btn-primary">Save Configuration</button>
          <span id="settings-save-msg" style="font-size:13px;"></span>
        </div>
        <p style="margin:10px 0 0 0;font-size:12px;opacity:0.75;">
          Security rule: No passwords, client secrets, or OAuth tokens are ever stored in config.json or browser storage.
        </p>
      </div>

      <div class="card" style="padding:18px;">
        <h3 style="margin-top:0;">2. Delegated Sign-In (Device Code Flow) &amp; Connection Test</h3>
        <p style="margin:0 0 12px 0;font-size:13px;">
          Status: <strong>${auth.authenticated ? "Ready" : "Not Signed In"}</strong>
          ${auth.account_hint ? ` (${esc(auth.account_hint)})` : ""}
        </p>
        <div style="display:flex;flex-wrap:wrap;gap:10px;margin-bottom:12px;">
          <button id="btn-start-device" class="btn btn-primary">Start Device Code Sign-In</button>
          <button id="btn-poll-device" class="btn">Check Sign-In Status</button>
          <button id="btn-test-conn" class="btn">Test Graph Connection</button>
          <button id="btn-sign-out" class="btn">Sign Out (Clear Memory)</button>
        </div>
        <div id="device-code-box" style="display:none;padding:12px;border:1px solid #cbd5e1;border-radius:8px;margin-bottom:12px;background:#f8fafc;"></div>
        <div id="diag-output"></div>
      </div>

      <div class="card" style="padding:18px;">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
          <h3 style="margin:0;">3. SQLite Database Backups</h3>
          <button id="btn-create-backup" class="btn btn-primary">Create Backup Now</button>
        </div>
        <div id="backup-list" style="margin-top:12px;">
          ${renderBackupTable(backups)}
        </div>
      </div>
    </div>
  `;

  root.querySelector("#btn-save-settings").addEventListener("click", async () => {
    const msg = root.querySelector("#settings-save-msg");
    msg.textContent = "Saving...";
    try {
      await apiJson("/api/v1/settings", {
        method: "POST",
        body: JSON.stringify({
          demo_mode: root.querySelector("#cfg-demo-mode").checked,
          tenant_id: root.querySelector("#cfg-tenant-id").value.trim(),
          client_id: root.querySelector("#cfg-client-id").value.trim(),
          source_mailbox: root.querySelector("#cfg-source-mb").value.trim(),
          shared_mailbox: root.querySelector("#cfg-shared-mb").value.trim(),
        }),
      });
      msg.textContent = "Saved.";
      setTimeout(() => renderSettings(root), 400);
    } catch (err) {
      msg.textContent = `Error: ${err.message}`;
    }
  });

  root.querySelector("#btn-start-device").addEventListener("click", async () => {
    const box = root.querySelector("#device-code-box");
    box.style.display = "block";
    box.innerHTML = "Requesting device code from Microsoft Entra ID...";
    try {
      const data = await apiJson("/api/v1/graph/device-code", { method: "POST", body: "{}" });
      if (!data.ok) {
        box.innerHTML = `<span style="color:#b91c1c;">${esc(data.error)}</span>`;
        return;
      }
      if (data.demo_mode) {
        box.innerHTML = `<span>${esc(data.message)}</span>`;
        return;
      }
      box.innerHTML = `
        <div><strong>Step 1:</strong> Open <a href="${esc(data.verification_uri)}" target="_blank" rel="noopener">${esc(data.verification_uri)}</a></div>
        <div style="margin-top:6px;"><strong>Step 2:</strong> Enter code: <code style="font-size:16px;padding:2px 8px;background:#e2e8f0;border-radius:4px;">${esc(data.user_code)}</code></div>
        <div style="margin-top:6px;font-size:12px;opacity:0.8;">After approving in your browser, click <strong>Check Sign-In Status</strong>.</div>
      `;
    } catch (err) {
      box.innerHTML = `<span style="color:#b91c1c;">${esc(err.message)}</span>`;
    }
  });

  root.querySelector("#btn-poll-device").addEventListener("click", async () => {
    const box = root.querySelector("#device-code-box");
    box.style.display = "block";
    try {
      const data = await apiJson("/api/v1/graph/poll", { method: "POST", body: "{}" });
      if (data.status === "authenticated") {
        box.innerHTML = `<strong style="color:#137333;">Signed in! Token held in memory only.</strong>`;
        setTimeout(() => renderSettings(root), 500);
      } else if (data.status === "pending") {
        box.innerHTML = `<span>${esc(data.message)}</span>`;
      } else {
        box.innerHTML = `<span style="color:#b91c1c;">${esc(data.error || data.status)}</span>`;
      }
    } catch (err) {
      box.innerHTML = `<span style="color:#b91c1c;">${esc(err.message)}</span>`;
    }
  });

  root.querySelector("#btn-sign-out").addEventListener("click", async () => {
    await apiJson("/api/v1/graph/sign-out", { method: "POST", body: "{}" });
    renderSettings(root);
  });

  root.querySelector("#btn-test-conn").addEventListener("click", async () => {
    const out = root.querySelector("#diag-output");
    out.innerHTML = "Running diagnostics...";
    try {
      const res = await apiJson("/api/v1/graph/test", { method: "POST", body: "{}" });
      const checksHtml = (res.checks || [])
        .map((c) => `<li><strong>${esc(c.name)}:</strong> ${c.ok ? "PASS" : "FAIL"} — ${esc(c.detail)}</li>`)
        .join("");
      const scopesHtml = (res.scope_matrix || [])
        .map((s) => `<tr><td><code>${esc(s.scope)}</code></td><td>${esc(s.status)}</td><td>${esc(s.purpose)}</td></tr>`)
        .join("");
      out.innerHTML = `
        ${res.error ? `<p style="color:#b91c1c;"><strong>${esc(res.error)}</strong></p>` : ""}
        ${checksHtml ? `<ul style="margin:8px 0 12px 18px;">${checksHtml}</ul>` : ""}
        <table style="width:100%;border-collapse:collapse;font-size:13px;">
          <thead><tr><th style="text-align:left;border-bottom:1px solid #cbd5e1;padding:6px;">Scope</th><th style="text-align:left;border-bottom:1px solid #cbd5e1;padding:6px;">Status</th><th style="text-align:left;border-bottom:1px solid #cbd5e1;padding:6px;">Purpose</th></tr></thead>
          <tbody>${scopesHtml}</tbody>
        </table>
      `;
    } catch (err) {
      out.innerHTML = `<p style="color:#b91c1c;">Diagnostic error: ${esc(err.message)}</p>`;
    }
  });

  root.querySelector("#btn-create-backup").addEventListener("click", async () => {
    const listEl = root.querySelector("#backup-list");
    try {
      const res = await apiJson("/api/v1/backups", { method: "POST", body: "{}" });
      listEl.innerHTML = renderBackupTable(res.backups || []);
    } catch (err) {
      listEl.innerHTML = `<p style="color:#b91c1c;">Backup failed: ${esc(err.message)}</p>`;
    }
  });
}

function renderBackupTable(backups) {
  if (!backups.length) return `<p style="opacity:0.75;margin:0;">No SQLite backups created yet.</p>`;
  const rows = backups
    .map((b) => `<tr><td style="padding:6px 0;"><code>${esc(b.filename)}</code></td><td>${esc(b.size_kb)} KB</td><td>${esc(b.created_at)}</td></tr>`)
    .join("");
  return `<table style="width:100%;border-collapse:collapse;font-size:13px;"><thead><tr><th style="text-align:left;border-bottom:1px solid #cbd5e1;padding:6px 0;">File</th><th style="text-align:left;border-bottom:1px solid #cbd5e1;">Size</th><th style="text-align:left;border-bottom:1px solid #cbd5e1;">Created</th></tr></thead><tbody>${rows}</tbody></table>`;
}

export const initSettings = renderSettings;
export default { renderSettings, initSettings };
'''


def wire_main_py() -> None:
    main_path = ROOT / "backend" / "main.py"
    if not main_path.exists():
        print("[SKIP] backend/main.py not found")
        return

    src = main_path.read_text(encoding="utf-8")
    if "graph_client.handle_api_get" in src:
        print("[INFO] backend/main.py already wired for Phase 7 routes")
        return

    try:
        tree = ast.parse(src, filename="backend/main.py")
    except SyntaxError as exc:
        print(f"[FAIL] backend/main.py has an existing syntax error on line {exc.lineno}: {exc.msg}")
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
        print("[INFO] backend/main.py does not use standard do_GET/do_POST handlers.")
        print("       Left backend/main.py untouched so nothing breaks. Top-level functions/classes:")
        for n in tree.body:
            if isinstance(n, (ast.ClassDef, ast.FunctionDef)):
                print(f"       - {type(n).__name__}: {n.name} (line {n.lineno})")
        return

    lines = src.splitlines(keepends=True)

    # Determine safe import insertion line (right after __future__ / module docstring / top imports)
    import_line_idx = 0
    for n in tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            import_line_idx = n.end_lineno
        elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            import_line_idx = max(import_line_idx, n.end_lineno)

    def _body_indent(fn: ast.FunctionDef) -> tuple[int, str]:
        first_stmt = fn.body[0]
        line_idx = first_stmt.lineno - 1
        raw_line = lines[line_idx]
        indent = raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]
        return line_idx, indent

    get_idx, get_ind = _body_indent(do_get_node)
    post_idx, post_ind = _body_indent(do_post_node)

    get_hook = (
        f"{get_ind}_p7_res = _graph_client.handle_api_get(self.path)\n"
        f"{get_ind}if _p7_res is not None:\n"
        f"{get_ind}    _body = json.dumps(_p7_res[1]).encode('utf-8')\n"
        f"{get_ind}    self.send_response(_p7_res[0])\n"
        f"{get_ind}    self.send_header('Content-Type', 'application/json; charset=utf-8')\n"
        f"{get_ind}    self.send_header('Content-Length', str(len(_body)))\n"
        f"{get_ind}    self.end_headers()\n"
        f"{get_ind}    self.wfile.write(_body)\n"
        f"{get_ind}    return\n"
    )

    post_hook = (
        f"{post_ind}if self.path.split('?', 1)[0].rstrip('/') in ("
        f"'/api/v1/settings', '/api/v1/graph/device-code', '/api/v1/graph/poll', "
        f"'/api/v1/graph/sign-out', '/api/v1/graph/test', '/api/v1/backups'):\n"
        f"{post_ind}    _clen = int(self.headers.get('Content-Length', '0') or 0)\n"
        f"{post_ind}    _raw = self.rfile.read(_clen).decode('utf-8') if _clen > 0 else '{{}}'\n"
        f"{post_ind}    _payload = json.loads(_raw) if _raw.strip() else {{}}\n"
        f"{post_ind}    _p7_res = _graph_client.handle_api_post(self.path, _payload)\n"
        f"{post_ind}    _body = json.dumps(_p7_res[1]).encode('utf-8')\n"
        f"{post_ind}    self.send_response(_p7_res[0])\n"
        f"{post_ind}    self.send_header('Content-Type', 'application/json; charset=utf-8')\n"
        f"{post_ind}    self.send_header('Content-Length', str(len(_body)))\n"
        f"{post_ind}    self.end_headers()\n"
        f"{post_ind}    self.wfile.write(_body)\n"
        f"{post_ind}    return\n"
    )

    import_stmt = "import json\nfrom backend import graph_client as _graph_client\n"

    # Insert from bottom to top so line indices never shift
    insertions = sorted(
        [(get_idx, get_hook), (post_idx, post_hook), (import_line_idx, import_stmt)],
        key=lambda x: x[0],
        reverse=True,
    )
    for idx, text in insertions:
        lines.insert(idx, text)

    new_src = "".join(lines)
    safe_write_python(main_path, new_src)


def main() -> None:
    print("=== MailOps Safe Updater: Phase 6 Hotfix + Phase 7 ===")
    patch_classification_js()
    safe_write_python(ROOT / "backend" / "graph_client.py", GRAPH_CLIENT_PY)

    settings_path = ROOT / "js" / "settings.js"
    backup_file(settings_path)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(SETTINGS_JS, encoding="utf-8")
    print("[OK] Wrote js/settings.js")

    wire_main_py()
    print("\n[DONE] Restart MailOps with .\\start_mailops.bat and test Classification Studio + Settings.")


if __name__ == "__main__":
    main()
