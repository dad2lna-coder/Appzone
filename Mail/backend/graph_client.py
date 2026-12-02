"""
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
    mode_cfg = cfg.get("mode")
    if isinstance(mode_cfg, dict) and "operating_mode" in mode_cfg:
        cfg["demo_mode"] = mode_cfg.get("operating_mode") == "demo"
    mailbox_cfg = cfg.get("mailbox")
    if isinstance(mailbox_cfg, dict):
        if not cfg.get("source_mailbox"):
            cfg["source_mailbox"] = str(mailbox_cfg.get("source_mailbox_upn") or "")
        if not cfg.get("shared_mailbox"):
            cfg["shared_mailbox"] = str(mailbox_cfg.get("destination_shared_mailbox_upn") or "")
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
    if "demo_mode" in clean:
        mode_cfg = dict(cfg["mode"]) if isinstance(cfg.get("mode"), dict) else {}
        mode_cfg["operating_mode"] = "demo" if bool(clean["demo_mode"]) else "live"
        mode_cfg["read_only_enforced"] = True
        cfg["mode"] = mode_cfg
    if "source_mailbox" in clean or "shared_mailbox" in clean:
        mailbox_cfg = dict(cfg["mailbox"]) if isinstance(cfg.get("mailbox"), dict) else {}
        if "source_mailbox" in clean:
            mailbox_cfg["source_mailbox_upn"] = str(clean["source_mailbox"] or "")
        if "shared_mailbox" in clean:
            mailbox_cfg["destination_shared_mailbox_upn"] = str(clean["shared_mailbox"] or "")
        cfg["mailbox"] = mailbox_cfg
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
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_events'"
            ).fetchone()
            if not exists:
                return
            now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            category = "graph" if action.startswith("graph") else "settings"
            conn.execute(
                """
                INSERT INTO audit_events
                    (event_time, actor, category, action, severity, details_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (now, "local_operator", category, action, "info", details),
            )
            conn.commit()
        finally:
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
