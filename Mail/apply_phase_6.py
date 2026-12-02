"""
MailOps Updater: Phase 6 Hotfix + Phase 7 (Settings & Microsoft Graph Auth)
Run from project root:
  C:\Users\James.R.Moore\OneDrive - USTSA\Desktop\Dev\python-3.14.10-embed-amd64\python.exe apply_phase_6_fix_and_phase_7.py
"""

from __future__ import annotations

import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND_DIR = ROOT / "backend"
JS_DIR = ROOT / "js"
DATA_DIR = ROOT / "data"
STAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
BACKUP_DIR = DATA_DIR / "backups" / f"pre_phase7_{STAMP}"


def backup_if_exists(path: Path) -> None:
    if path.exists():
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        rel = path.relative_to(ROOT)
        dest = BACKUP_DIR / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)


def write_file(path: Path, content: str) -> None:
    backup_if_exists(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    print(f"[OK] Wrote {path.relative_to(ROOT)}")


# ---------------------------------------------------------------------------
# 1. Hotfix: Classification Studio (js/classification.js + backend/classifier.py)
# ---------------------------------------------------------------------------

def patch_classification_js() -> None:
    target = JS_DIR / "classification.js"
    if not target.exists():
        print(f"[SKIP] {target} not found.")
        return

    src = target.read_text(encoding="utf-8")
    updated = src

    helper = "const _safeNum = (v) => Number(v ?? 0).toLocaleString();\n"
    if "const _safeNum" not in updated:
        updated = helper + updated

    # Rewrite member/identifier .toLocaleString() calls to null-safe _safeNum(...)
    pattern = re.compile(
        r"(?<!Number\()(?<!_safeNum\()([a-zA-Z_$][\w$]*(?:\??\.[a-zA-Z_$][\w$]*)+|[a-zA-Z_$][\w$]*)\.toLocaleString\(\)"
    )

    def _repl(match: re.Match) -> str:
        expr = match.group(1)
        # Convert plain dot chains to optional chaining for nested undefined safety
        safe_expr = re.sub(r"(?<!\?)\.", "?.", expr)
        return f"_safeNum({safe_expr})"

    updated = pattern.sub(_repl, updated)

    if updated != src:
        write_file(target, updated)
        print("[FIX] Patched js/classification.js with defensive _safeNum formatting.")
    else:
        print("[INFO] js/classification.js already patched or no unsafe .toLocaleString() found.")


CLASSIFIER_NORMALIZER = '''

# --- Phase 6 Hotfix: Defensive summary & queue key alignment ---
def normalize_classification_summary(raw: dict | None) -> dict:
    """Guarantee aligned numeric keys so UI formatting never hits undefined."""
    d = dict(raw or {})
    total = int(d.get("total_messages", d.get("total", d.get("message_count", 0))) or 0)
    classified = int(d.get("classified_messages", d.get("classified", d.get("classified_count", 0))) or 0)
    unclassified = int(d.get("unclassified_messages", d.get("unclassified", max(total - classified, 0))) or 0)
    pending = int(d.get("pending_review", d.get("pending", d.get("needs_review", 0))) or 0)
    approved = int(d.get("approved_messages", d.get("approved", d.get("approved_count", 0))) or 0)
    overridden = int(d.get("overridden_messages", d.get("overridden", d.get("manual_overrides", 0))) or 0)
    rules_cnt = int(d.get("active_rules", d.get("rules_count", d.get("rule_count", 0))) or 0)
    avg_conf = float(d.get("avg_confidence", d.get("average_confidence", 0.0)) or 0.0)

    d.update({
        "total": total,
        "total_messages": total,
        "classified": classified,
        "classified_messages": classified,
        "classified_count": classified,
        "unclassified": unclassified,
        "unclassified_messages": unclassified,
        "pending_review": pending,
        "pending": pending,
        "needs_review": pending,
        "approved": approved,
        "approved_messages": approved,
        "approved_count": approved,
        "overridden": overridden,
        "overridden_messages": overridden,
        "active_rules": rules_cnt,
        "rules_count": rules_cnt,
        "avg_confidence": round(avg_conf, 4),
        "average_confidence": round(avg_conf, 4),
    })
    return d


def normalize_classification_queue(raw: dict | None) -> dict:
    """Guarantee aligned pagination keys on classification queue responses."""
    d = dict(raw or {})
    items = d.get("items") or d.get("messages") or d.get("queue") or []
    total = int(d.get("total", d.get("total_items", d.get("count", len(items)))) or 0)
    page = int(d.get("page", 1) or 1)
    page_size = int(d.get("page_size", d.get("limit", 25)) or 25)
    total_pages = max(1, (total + page_size - 1) // page_size) if page_size > 0 else 1
    pag = dict(d.get("pagination") or {})
    pag.setdefault("total", total)
    pag.setdefault("page", page)
    pag.setdefault("page_size", page_size)
    pag.setdefault("total_pages", total_pages)
    d.update({
        "items": items,
        "total": total,
        "total_items": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "pagination": pag,
    })
    return d
'''


def patch_classifier_py() -> None:
    target = BACKEND_DIR / "classifier.py"
    if not target.exists():
        print(f"[SKIP] {target} not found.")
        return

    src = target.read_text(encoding="utf-8")
    if "def normalize_classification_summary" in src:
        print("[INFO] backend/classifier.py already contains summary normalizers.")
        return

    updated = src.rstrip() + "\n" + CLASSIFIER_NORMALIZER

    # Wrap direct return dicts inside get_summary / classification_summary if present
    updated = re.sub(
        r"(def\s+(?:get_classification_summary|get_summary|classification_summary)\b[\s\S]*?return\s+)(\{[\s\S]*?\})",
        r"\1normalize_classification_summary(\2)",
        updated,
        count=1,
    )
    write_file(target, updated)
    print("[FIX] Patched backend/classifier.py with normalized summary/queue helpers.")


# ---------------------------------------------------------------------------
# 2. Phase 7: backend/graph_client.py
# ---------------------------------------------------------------------------

GRAPH_CLIENT_PY = '''"""
MailOps Phase 7: Microsoft Graph Delegated Auth, Settings, Diagnostics & DB Backup.

Security invariants:
- No passwords, access tokens, refresh tokens, or client secrets are ever written
  to data/config.json, SQLite, frontend JS, or exported packages.
- Access tokens live strictly in-memory for the active Python process.
- Read-only enforcement is enabled by default; write scopes are advisory/locked
  until explicit operator approval in Phases 10-12.
"""

from __future__ import annotations

import base64
import json
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "mailops.db"
BACKUP_ROOT = DATA_DIR / "backups"

FORBIDDEN_CONFIG_KEYS = {
    "access_token",
    "refresh_token",
    "id_token",
    "client_secret",
    "password",
    "secret",
    "token",
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "tenant_id": "",
    "client_id": "",
    "primary_mailbox": "",
    "shared_mailbox": "",
    "permission_profile": "Mail.ReadBasic.Shared",
    "disconnected_demo_mode": True,
    "read_only_enforced": True,
    "graph_base_url": "https://graph.microsoft.com/v1.0",
}

PERMISSION_PROFILES: dict[str, list[str]] = {
    "Mail.ReadBasic.Shared": ["User.Read", "Mail.ReadBasic.Shared"],
    "Mail.Read.Shared": ["User.Read", "Mail.ReadBasic.Shared", "Mail.Read.Shared"],
    "Mail.ReadWrite.Shared": [
        "User.Read",
        "Mail.ReadBasic.Shared",
        "Mail.Read.Shared",
        "Mail.ReadWrite.Shared",
    ],
}

# Strictly in-memory token & device-code session store (never persisted)
_SESSION: dict[str, Any] = {
    "access_token": None,
    "expires_at": 0.0,
    "scopes": [],
    "account_upn": "",
    "account_name": "",
    "pending_device_code": None,
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_config(cfg: dict[str, Any]) -> dict[str, Any]:
    clean = {}
    for k, v in cfg.items():
        if str(k).lower() in FORBIDDEN_CONFIG_KEYS:
            continue
        clean[k] = v
    return clean


def load_settings() -> dict[str, Any]:
    merged = dict(DEFAULT_SETTINGS)
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged.update(_sanitize_config(raw))
        except Exception:
            pass
    # Read-only remains enforced unless explicitly unlocked in later phases
    merged["read_only_enforced"] = True
    return merged


def save_settings(payload: dict[str, Any]) -> dict[str, Any]:
    current = load_settings()
    allowed = {
        "tenant_id",
        "client_id",
        "primary_mailbox",
        "shared_mailbox",
        "permission_profile",
        "disconnected_demo_mode",
    }
    for key in allowed:
        if key in payload:
            val = payload[key]
            if isinstance(val, str):
                val = val.strip()
            current[key] = val

    if current.get("permission_profile") not in PERMISSION_PROFILES:
        current["permission_profile"] = "Mail.ReadBasic.Shared"

    current["read_only_enforced"] = True
    sanitized = _sanitize_config(current)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(sanitized, indent=2), encoding="utf-8")
    record_audit_event(
        "settings.updated",
        f"Updated MailOps settings (demo_mode={sanitized['disconnected_demo_mode']}, profile={sanitized['permission_profile']})",
    )
    return sanitized


def record_audit_event(event_type: str, details: str, actor: str = "operator") -> None:
    if not DB_PATH.exists():
        return
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(audit_events)").fetchall()]
            if not cols:
                return
            row_map = {
                "event_type": event_type,
                "action": event_type,
                "category": "settings",
                "actor": actor,
                "user": actor,
                "details": details,
                "message": details,
                "payload_json": json.dumps({"details": details}),
                "created_at": _utc_now(),
                "timestamp": _utc_now(),
            }
            use_cols = [c for c in cols if c in row_map]
            if not use_cols:
                return
            placeholders = ", ".join("?" for _ in use_cols)
            col_sql = ", ".join(use_cols)
            conn.execute(
                f"INSERT INTO audit_events ({col_sql}) VALUES ({placeholders})",
                [row_map[c] for c in use_cols],
            )
            conn.commit()
    except Exception:
        pass


def decode_jwt_claims(token: str) -> dict[str, Any]:
    """Decode JWT payload without verifying signature (read-only claim inspection)."""
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return {}
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return {}


def get_auth_status() -> dict[str, Any]:
    cfg = load_settings()
    now = time.time()
    token = _SESSION.get("access_token")
    expires_at = float(_SESSION.get("expires_at") or 0.0)
    authenticated = bool(token and expires_at > now + 30)
    if not authenticated and token:
        clear_session()
    return {
        "authenticated": authenticated,
        "disconnected_demo_mode": bool(cfg.get("disconnected_demo_mode")),
        "read_only_enforced": True,
        "account_upn": _SESSION.get("account_upn") if authenticated else "",
        "account_name": _SESSION.get("account_name") if authenticated else "",
        "granted_scopes": _SESSION.get("scopes", []) if authenticated else [],
        "expires_in_seconds": max(0, int(expires_at - now)) if authenticated else 0,
        "has_pending_device_code": bool(_SESSION.get("pending_device_code")),
        "token_storage": "in-memory-only",
    }


def clear_session() -> dict[str, Any]:
    _SESSION.update({
        "access_token": None,
        "expires_at": 0.0,
        "scopes": [],
        "account_upn": "",
        "account_name": "",
        "pending_device_code": None,
    })
    record_audit_event("graph.signout", "Cleared in-memory Microsoft Graph session.")
    return {"ok": True, "authenticated": False}


def _http_form_post(url: str, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
    data = urllib.parse.urlencode(form).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(body)
        except Exception:
            return exc.code, {"error": "http_error", "error_description": body}
    except Exception as exc:
        return 0, {"error": "network_error", "error_description": str(exc)}


def _graph_get(url: str, token: str) -> tuple[int, dict[str, Any]]:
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
        body = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(body)
        except Exception:
            return exc.code, {"error": {"code": str(exc.code), "message": body}}
    except Exception as exc:
        return 0, {"error": {"code": "network_error", "message": str(exc)}}


def start_device_code_flow() -> dict[str, Any]:
    cfg = load_settings()
    if cfg.get("disconnected_demo_mode"):
        return {
            "ok": False,
            "error": "Disconnected Demo Mode is enabled. Disable Demo Mode to sign in to Microsoft 365.",
        }
    tenant_id = cfg.get("tenant_id", "").strip()
    client_id = cfg.get("client_id", "").strip()
    if not tenant_id or not client_id:
        return {
            "ok": False,
            "error": "Tenant ID and Application (Client) ID are required before starting Device Code sign-in.",
        }

    profile = cfg.get("permission_profile", "Mail.ReadBasic.Shared")
    # Never request write scope while read-only enforcement is active
    requested_scopes = [
        s for s in PERMISSION_PROFILES.get(profile, ["User.Read", "Mail.ReadBasic.Shared"])
        if s != "Mail.ReadWrite.Shared"
    ]
    scope_str = " ".join(requested_scopes)
    url = f"https://login.microsoftonline.com/{urllib.parse.quote(tenant_id)}/oauth2/v2.0/devicecode"
    status, data = _http_form_post(url, {"client_id": client_id, "scope": scope_str})

    if status != 200 or "device_code" not in data:
        return {
            "ok": False,
            "error": data.get("error_description") or data.get("error") or "Failed to start device code flow.",
        }

    _SESSION["pending_device_code"] = {
        "device_code": data["device_code"],
        "tenant_id": tenant_id,
        "client_id": client_id,
        "expires_at": time.time() + int(data.get("expires_in", 900)),
        "interval": int(data.get("interval", 5)),
    }
    record_audit_event("graph.device_code.started", f"Requested delegated scopes: {scope_str}")
    return {
        "ok": True,
        "user_code": data.get("user_code"),
        "verification_uri": data.get("verification_uri") or "https://microsoft.com/devicelogin",
        "expires_in": int(data.get("expires_in", 900)),
        "message": data.get("message", ""),
        "requested_scopes": requested_scopes,
    }


def poll_device_code_token() -> dict[str, Any]:
    pending = _SESSION.get("pending_device_code")
    if not pending:
        return {"ok": False, "status": "no_flow", "error": "No active device code session."}
    if time.time() > float(pending.get("expires_at", 0)):
        _SESSION["pending_device_code"] = None
        return {"ok": False, "status": "expired", "error": "Device code expired. Start a new sign-in."}

    url = (
        f"https://login.microsoftonline.com/"
        f"{urllib.parse.quote(pending['tenant_id'])}/oauth2/v2.0/token"
    )
    status, data = _http_form_post(
        url,
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": pending["client_id"],
            "device_code": pending["device_code"],
        },
    )

    if status == 200 and "access_token" in data:
        token = data["access_token"]
        claims = decode_jwt_claims(token)
        scopes = sorted(set((claims.get("scp") or data.get("scope") or "").split()))
        _SESSION["access_token"] = token
        _SESSION["expires_at"] = time.time() + int(data.get("expires_in", 3600))
        _SESSION["scopes"] = scopes
        _SESSION["account_upn"] = claims.get("preferred_username") or claims.get("upn") or ""
        _SESSION["account_name"] = claims.get("name") or ""
        _SESSION["pending_device_code"] = None
        record_audit_event("graph.signin.success", f"Authenticated {_SESSION['account_upn']} with scopes: {', '.join(scopes)}")
        return {"ok": True, "status": "authenticated", "auth": get_auth_status()}

    err = data.get("error", "")
    if err == "authorization_pending":
        return {"ok": True, "status": "pending", "message": "Waiting for browser sign-in completion..."}
    if err == "slow_down":
        return {"ok": True, "status": "pending", "message": "Polling slightly too fast; waiting a moment..."}

    _SESSION["pending_device_code"] = None
    return {
        "ok": False,
        "status": "failed",
        "error": data.get("error_description") or err or "Device code authentication failed.",
    }


def _evaluate_scope_matrix(granted: list[str], demo_mode: bool = False) -> list[dict[str, Any]]:
    granted_set = set(granted)
    specs = [
        ("User.Read", "Operator identity verification (/me)", "required", False),
        ("Mail.ReadBasic.Shared", "Shared mailbox inventory & headers (Phase 8)", "required", False),
        ("Mail.Read.Shared", "Selective message body read (Phase 9)", "optional", False),
        ("Mail.ReadWrite.Shared", "Write / migration operations (Locked until Phases 10-12)", "deferred", True),
    ]
    rows = []
    for scope, purpose, level, locked in specs:
        if locked:
            state = "deferred"
            note = "Disabled while Read-Only enforcement is active"
        elif demo_mode:
            state = "simulated"
            note = "Simulated pass (Disconnected Demo Mode)"
        elif scope in granted_set:
            state = "granted"
            note = "Present in active delegated token"
        else:
            state = "missing"
            note = "Not present in token scopes"
        rows.append({
            "scope": scope,
            "purpose": purpose,
            "level": level,
            "status": state,
            "note": note,
        })
    return rows


def test_graph_connection() -> dict[str, Any]:
    cfg = load_settings()
    shared = cfg.get("shared_mailbox", "").strip()

    if cfg.get("disconnected_demo_mode"):
        record_audit_event("graph.test.demo", "Ran simulated connection check in Disconnected Demo Mode.")
        return {
            "ok": True,
            "mode": "demo",
            "checked_at": _utc_now(),
            "checks": [
                {
                    "name": "Graph API Reachability (/me)",
                    "status": "simulated",
                    "detail": "Skipped outbound network call (Disconnected Demo Mode active).",
                },
                {
                    "name": "Shared Mailbox Read Check",
                    "status": "simulated",
                    "detail": f"Simulated read-only check for {shared or 'demo-shared@contoso.com'}.",
                },
            ],
            "scope_matrix": _evaluate_scope_matrix([], demo_mode=True),
        }

    auth = get_auth_status()
    if not auth["authenticated"]:
        return {
            "ok": False,
            "mode": "live",
            "checked_at": _utc_now(),
            "error": "Not signed in. Start Device Code sign-in first.",
            "checks": [],
            "scope_matrix": _evaluate_scope_matrix([], demo_mode=False),
        }

    token = _SESSION["access_token"]
    base = cfg.get("graph_base_url", "https://graph.microsoft.com/v1.0").rstrip("/")
    checks = []

    me_status, me_data = _graph_get(f"{base}/me?$select=displayName,userPrincipalName,mail", token)
    if me_status == 200:
        upn = me_data.get("userPrincipalName") or me_data.get("mail") or auth["account_upn"]
        checks.append({
            "name": "Graph API Reachability (/me)",
            "status": "pass",
            "detail": f"Connected as {me_data.get('displayName', '')} ({upn})".strip(),
        })
    else:
        msg = (me_data.get("error") or {}).get("message", f"HTTP {me_status}")
        checks.append({
            "name": "Graph API Reachability (/me)",
            "status": "fail",
            "detail": msg,
        })

    if shared:
        enc_shared = urllib.parse.quote(shared)
        mb_status, mb_data = _graph_get(
            f"{base}/users/{enc_shared}/mailFolders?$top=5&$select=id,displayName,totalItemCount",
            token,
        )
        if mb_status == 200:
            folders = mb_data.get("value") or []
            checks.append({
                "name": f"Shared Mailbox Read Check ({shared})",
                "status": "pass",
                "detail": f"Read-only access verified ({len(folders)} top-level folders sampled).",
            })
        else:
            msg = (mb_data.get("error") or {}).get("message", f"HTTP {mb_status}")
            checks.append({
                "name": f"Shared Mailbox Read Check ({shared})",
                "status": "fail",
                "detail": msg,
            })
    else:
        checks.append({
            "name": "Shared Mailbox Read Check",
            "status": "warn",
            "detail": "No Shared Mailbox UPN configured yet.",
        })

    overall_ok = all(c["status"] in ("pass", "warn") for c in checks)
    record_audit_event("graph.test.live", f"Live Graph connection test completed (ok={overall_ok}).")
    return {
        "ok": overall_ok,
        "mode": "live",
        "checked_at": _utc_now(),
        "checks": checks,
        "scope_matrix": _evaluate_scope_matrix(auth["granted_scopes"], demo_mode=False),
    }


def create_db_backup() -> dict[str, Any]:
    if not DB_PATH.exists():
        return {"ok": False, "error": f"Database not found at {DB_PATH}"}
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    name = f"mailops_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    dest = BACKUP_ROOT / name
    with sqlite3.connect(DB_PATH) as src_conn, sqlite3.connect(dest) as dst_conn:
        src_conn.backup(dst_conn)
    size_bytes = dest.stat().st_size
    record_audit_event("system.backup.created", f"Created SQLite backup {name} ({size_bytes} bytes)")
    return {
        "ok": True,
        "filename": name,
        "path": str(dest),
        "size_bytes": size_bytes,
        "created_at": _utc_now(),
    }


def list_db_backups() -> dict[str, Any]:
    items = []
    if BACKUP_ROOT.exists():
        for p in sorted(BACKUP_ROOT.glob("mailops_backup_*.db"), reverse=True)[:20]:
            st = p.stat()
            items.append({
                "filename": p.name,
                "size_bytes": st.st_size,
                "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
            })
    return {"ok": True, "backups": items}


def handle_phase7_request(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]] | None:
    """Framework-agnostic router for Phase 7 endpoints. Returns (status, json_dict) or None."""
    clean_path = path.split("?", 1)[0].rstrip("/")
    m = method.upper()
    payload = body or {}

    if clean_path == "/api/v1/settings" and m == "GET":
        return 200, {"ok": True, "settings": load_settings(), "auth": get_auth_status()}
    if clean_path == "/api/v1/settings" and m in ("POST", "PUT"):
        return 200, {"ok": True, "settings": save_settings(payload), "auth": get_auth_status()}
    if clean_path == "/api/v1/graph/status" and m == "GET":
        return 200, {"ok": True, "auth": get_auth_status()}
    if clean_path == "/api/v1/graph/device-code/start" and m == "POST":
        res = start_device_code_flow()
        return (200 if res.get("ok") else 400), res
    if clean_path == "/api/v1/graph/device-code/poll" and m == "POST":
        return 200, poll_device_code_token()
    if clean_path == "/api/v1/graph/test" and m == "POST":
        return 200, test_graph_connection()
    if clean_path == "/api/v1/graph/signout" and m == "POST":
        return 200, clear_session()
    if clean_path == "/api/v1/system/backup" and m == "POST":
        res = create_db_backup()
        return (200 if res.get("ok") else 500), res
    if clean_path == "/api/v1/system/backups" and m == "GET":
        return 200, list_db_backups()

    return None
'''


# ---------------------------------------------------------------------------
# 3. Phase 7: js/settings.js
# ---------------------------------------------------------------------------

SETTINGS_JS = '''// MailOps Phase 7: Settings, Microsoft Graph Delegated Auth & DB Backup UI
// Security: No tokens or secrets are stored in localStorage, sessionStorage, or DOM state.

const _fmtBytes = (b) => {
  const n = Number(b ?? 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
};

const _esc = (s) =>
  String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");

async function _api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok && !data.error) {
    throw new Error(`HTTP ${res.status}`);
  }
  return data;
}

function _badge(status) {
  const map = {
    pass: ["#0f766e", "#ccfbf1", "PASS"],
    granted: ["#0f766e", "#ccfbf1", "GRANTED"],
    simulated: ["#1d4ed8", "#dbeafe", "DEMO"],
    warn: ["#b45309", "#fef3c7", "WARN"],
    deferred: ["#475569", "#e2e8f0", "LOCKED"],
    missing: ["#b91c1c", "#fee2e2", "MISSING"],
    fail: ["#b91c1c", "#fee2e2", "FAIL"],
  };
  const [fg, bg, label] = map[status] || ["#334155", "#f1f5f9", String(status || "INFO").toUpperCase()];
  return `<span style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;color:${fg};background:${bg};">${label}</span>`;
}

export async function renderSettingsView(container) {
  if (!container) return;
  container.innerHTML = `<div class="panel" style="padding:20px;">Loading Settings &amp; Graph Diagnostics...</div>`;

  let state = { settings: {}, auth: {}, backups: [], deviceFlow: null, diag: null };

  async function loadAll() {
    const [sData, bData] = await Promise.all([
      _api("/api/v1/settings"),
      _api("/api/v1/system/backups"),
    ]);
    state.settings = sData.settings || {};
    state.auth = sData.auth || {};
    state.backups = bData.backups || [];
    draw();
  }

  function draw() {
    const s = state.settings;
    const a = state.auth;
    const demo = Boolean(s.disconnected_demo_mode);

    container.innerHTML = `
      <div class="settings-view" style="display:flex;flex-direction:column;gap:16px;max-width:1100px;">
        <div class="card" style="padding:16px 20px;border-left:4px solid #102746;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
          <div>
            <h2 style="margin:0 0 4px 0;">Settings &amp; Microsoft Graph Connection</h2>
            <div style="font-size:13px;color:#475569;">
              Read-Only Enforcement: <strong>ACTIVE</strong> &middot; Token Storage: <strong>In-Memory Only</strong> (never written to <code>config.json</code>)
            </div>
          </div>
          <label style="display:flex;align-items:center;gap:8px;font-weight:600;cursor:pointer;">
            <input type="checkbox" id="mo-demo-toggle" ${demo ? "checked" : ""} />
            Disconnected Demo Mode
          </label>
        </div>

        <div id="mo-settings-toast" style="display:none;padding:10px 14px;border-radius:6px;font-size:13px;"></div>

        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:16px;">
          <div class="card" style="padding:18px 20px;">
            <h3 style="margin-top:0;">Microsoft 365 &amp; Mailbox Configuration</h3>
            <form id="mo-settings-form" style="display:flex;flex-direction:column;gap:10px;">
              <label style="font-size:13px;">Tenant ID (Directory ID)
                <input id="mo-tenant-id" type="text" value="${_esc(s.tenant_id)}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" style="width:100%;margin-top:4px;padding:8px;" />
              </label>
              <label style="font-size:13px;">Application (Client) ID (Public Client / Delegated)
                <input id="mo-client-id" type="text" value="${_esc(s.client_id)}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" style="width:100%;margin-top:4px;padding:8px;" />
              </label>
              <label style="font-size:13px;">Operator Primary Mailbox (UPN)
                <input id="mo-primary-mb" type="email" value="${_esc(s.primary_mailbox)}" placeholder="operator@contoso.com" style="width:100%;margin-top:4px;padding:8px;" />
              </label>
              <label style="font-size:13px;">Target Shared Mailbox (UPN)
                <input id="mo-shared-mb" type="email" value="${_esc(s.shared_mailbox)}" placeholder="shared-ops@contoso.com" style="width:100%;margin-top:4px;padding:8px;" />
              </label>
              <label style="font-size:13px;">Least-Privilege Permission Profile
                <select id="mo-perm-profile" style="width:100%;margin-top:4px;padding:8px;">
                  <option value="Mail.ReadBasic.Shared" ${s.permission_profile === "Mail.ReadBasic.Shared" ? "selected" : ""}>Mail.ReadBasic.Shared (Recommended — Inventory &amp; Headers)</option>
                  <option value="Mail.Read.Shared" ${s.permission_profile === "Mail.Read.Shared" ? "selected" : ""}>Mail.Read.Shared (Selective Body Classification — Phase 9)</option>
                  <option value="Mail.ReadWrite.Shared" ${s.permission_profile === "Mail.ReadWrite.Shared" ? "selected" : ""}>Mail.ReadWrite.Shared (Advisory Only — Locked until Phases 10-12)</option>
                </select>
              </label>
              <div style="margin-top:6px;">
                <button type="submit" class="btn btn-primary">Save Configuration</button>
              </div>
            </form>
          </div>

          <div class="card" style="padding:18px 20px;display:flex;flex-direction:column;gap:12px;">
            <h3 style="margin:0;">Delegated Authentication (Device Code Flow)</h3>
            <div style="font-size:13px;padding:10px;background:#f8fafc;border-radius:6px;border:1px solid #e2e8f0;">
              <div><strong>Status:</strong> ${
                demo
                  ? _badge("simulated") + " Disconnected Demo Mode"
                  : a.authenticated
                    ? _badge("pass") + ` Signed in as ${_esc(a.account_upn || "Authenticated Operator")}`
                    : _badge("warn") + " Not Signed In"
              }</div>
              ${a.authenticated ? `<div style="margin-top:4px;color:#475569;">Session expires in ~${Math.ceil((a.expires_in_seconds || 0) / 60)} min</div>` : ""}
            </div>

            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button id="mo-start-auth" class="btn btn-primary" ${demo ? "disabled" : ""}>Start Device Code Sign-In</button>
              <button id="mo-test-conn" class="btn">Test Graph Connection</button>
              ${a.authenticated ? `<button id="mo-signout" class="btn">Sign Out</button>` : ""}
            </div>

            ${state.deviceFlow ? `
              <div style="padding:12px;border:1px solid #93c5fd;background:#eff6ff;border-radius:6px;font-size:13px;">
                <div><strong>1.</strong> Open <code>${_esc(state.deviceFlow.verification_uri)}</code></div>
                <div style="margin:6px 0;"><strong>2.</strong> Enter code: <code style="font-size:16px;font-weight:700;padding:2px 6px;background:#fff;border-radius:4px;">${_esc(state.deviceFlow.user_code)}</code></div>
                <button id="mo-poll-auth" class="btn btn-primary" style="margin-top:6px;">Complete / Check Sign-In</button>
              </div>
            ` : ""}
          </div>
        </div>

        <div class="card" style="padding:18px 20px;">
          <h3 style="margin-top:0;">Connection &amp; Least-Privilege Permission Diagnostics</h3>
          ${state.diag ? `
            <div style="font-size:12px;color:#64748b;margin-bottom:10px;">Last checked: ${_esc(state.diag.checked_at)} (${_esc(state.diag.mode)} mode)</div>
            <table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:14px;">
              <thead><tr style="text-align:left;border-bottom:1px solid #e2e8f0;"><th style="padding:6px;">Check</th><th style="padding:6px;">Status</th><th style="padding:6px;">Details</th></tr></thead>
              <tbody>
                ${(state.diag.checks || []).map((c) => `
                  <tr style="border-bottom:1px solid #f1f5f9;">
                    <td style="padding:6px;font-weight:600;">${_esc(c.name)}</td>
                    <td style="padding:6px;">${_badge(c.status)}</td>
                    <td style="padding:6px;">${_esc(c.detail)}</td>
                  </tr>`).join("")}
              </tbody>
            </table>
            <table style="width:100%;border-collapse:collapse;font-size:13px;">
              <thead><tr style="text-align:left;border-bottom:1px solid #e2e8f0;"><th style="padding:6px;">Delegated Scope</th><th style="padding:6px;">Purpose</th><th style="padding:6px;">State</th><th style="padding:6px;">Notes</th></tr></thead>
              <tbody>
                ${(state.diag.scope_matrix || []).map((r) => `
                  <tr style="border-bottom:1px solid #f1f5f9;">
                    <td style="padding:6px;"><code>${_esc(r.scope)}</code></td>
                    <td style="padding:6px;">${_esc(r.purpose)}</td>
                    <td style="padding:6px;">${_badge(r.status)}</td>
                    <td style="padding:6px;color:#475569;">${_esc(r.note)}</td>
                  </tr>`).join("")}
              </tbody>
            </table>
          ` : `<div style="font-size:13px;color:#64748b;">Click <strong>Test Graph Connection</strong> to verify Graph API reachability, shared mailbox access, and least-privilege scopes.</div>`}
        </div>

        <div class="card" style="padding:18px 20px;">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
            <h3 style="margin:0;">SQLite Database Backups</h3>
            <button id="mo-create-backup" class="btn btn-primary">Create Backup Now</button>
          </div>
          ${state.backups.length ? `
            <table style="width:100%;border-collapse:collapse;font-size:13px;">
              <thead><tr style="text-align:left;border-bottom:1px solid #e2e8f0;"><th style="padding:6px;">Backup File</th><th style="padding:6px;">Size</th><th style="padding:6px;">Timestamp (UTC)</th></tr></thead>
              <tbody>
                ${state.backups.map((b) => `
                  <tr style="border-bottom:1px solid #f1f5f9;">
                    <td style="padding:6px;"><code>${_esc(b.filename)}</code></td>
                    <td style="padding:6px;">${_fmtBytes(b.size_bytes)}</td>
                    <td style="padding:6px;">${_esc(b.modified_at)}</td>
                  </tr>`).join("")}
              </tbody>
            </table>
          ` : `<div style="font-size:13px;color:#64748b;">No backups created yet. Backups are stored locally in <code>data/backups/</code>.</div>`}
        </div>
      </div>
    `;

    bindEvents();
  }

  function showToast(msg, isErr = false) {
    const el = container.querySelector("#mo-settings-toast");
    if (!el) return;
    el.style.display = "block";
    el.style.background = isErr ? "#fee2e2" : "#dcfce7";
    el.style.color = isErr ? "#991b1b" : "#166534";
    el.textContent = msg;
  }

  function bindEvents() {
    container.querySelector("#mo-demo-toggle")?.addEventListener("change", async (e) => {
      try {
        const res = await _api("/api/v1/settings", {
          method: "POST",
          body: JSON.stringify({ disconnected_demo_mode: e.target.checked }),
        });
        state.settings = res.settings;
        state.auth = res.auth;
        state.deviceFlow = null;
        draw();
        showToast(`Disconnected Demo Mode ${e.target.checked ? "enabled" : "disabled"}.`);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    container.querySelector("#mo-settings-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await _api("/api/v1/settings", {
          method: "POST",
          body: JSON.stringify({
            tenant_id: container.querySelector("#mo-tenant-id").value,
            client_id: container.querySelector("#mo-client-id").value,
            primary_mailbox: container.querySelector("#mo-primary-mb").value,
            shared_mailbox: container.querySelector("#mo-shared-mb").value,
            permission_profile: container.querySelector("#mo-perm-profile").value,
          }),
        });
        state.settings = res.settings;
        state.auth = res.auth;
        draw();
        showToast("Settings saved safely to data/config.json.");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    container.querySelector("#mo-start-auth")?.addEventListener("click", async () => {
      try {
        const res = await _api("/api/v1/graph/device-code/start", { method: "POST" });
        if (!res.ok) return showToast(res.error || "Unable to start device code flow.", true);
        state.deviceFlow = res;
        draw();
        showToast("Device code generated. Sign in via browser, then click Complete / Check Sign-In.");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    container.querySelector("#mo-poll-auth")?.addEventListener("click", async () => {
      try {
        const res = await _api("/api/v1/graph/device-code/poll", { method: "POST" });
        if (res.status === "authenticated") {
          state.auth = res.auth;
          state.deviceFlow = null;
          draw();
          showToast("Signed in to Microsoft Graph (token stored in memory only).");
        } else if (res.status === "pending") {
          showToast(res.message || "Still waiting for sign-in...");
        } else {
          state.deviceFlow = null;
          draw();
          showToast(res.error || "Sign-in failed.", true);
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });

    container.querySelector("#mo-signout")?.addEventListener("click", async () => {
      await _api("/api/v1/graph/signout", { method: "POST" });
      await loadAll();
      showToast("In-memory Graph session cleared.");
    });

    container.querySelector("#mo-test-conn")?.addEventListener("click", async () => {
      try {
        const res = await _api("/api/v1/graph/test", { method: "POST" });
        state.diag = res;
        draw();
        if (res.error) showToast(res.error, true);
        else showToast("Connection & permission diagnostics completed.");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    container.querySelector("#mo-create-backup")?.addEventListener("click", async () => {
      try {
        const res = await _api("/api/v1/system/backup", { method: "POST" });
        if (!res.ok) return showToast(res.error || "Backup failed.", true);
        const bData = await _api("/api/v1/system/backups");
        state.backups = bData.backups || [];
        draw();
        showToast(`Created backup: ${res.filename}`);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  await loadAll();
}

export const initSettings = renderSettingsView;
export default renderSettingsView;
'''


# ---------------------------------------------------------------------------
# 4. Wire Phase 7 routes into backend/main.py (auto-detect BaseHTTPRequestHandler)
# ---------------------------------------------------------------------------

def patch_main_py() -> None:
    target = BACKEND_DIR / "main.py"
    if not target.exists():
        print(f"[WARN] {target} not found; wire handle_phase7_request manually.")
        return

    src = target.read_text(encoding="utf-8")
    if "handle_phase7_request" in src:
        print("[INFO] backend/main.py already wired for Phase 7.")
        return

    updated = src
    import_line = "from backend.graph_client import handle_phase7_request\n"
    if "from backend." not in updated and "import backend." not in updated:
        import_line = "from graph_client import handle_phase7_request\n"

    # Insert import after first block of imports
    lines = updated.splitlines(keepends=True)
    insert_at = 0
    for idx, line in enumerate(lines):
        if line.startswith("import ") or line.startswith("from "):
            insert_at = idx + 1
    lines.insert(insert_at, import_line)
    updated = "".join(lines)

    # Inject Phase 7 hook into BaseHTTPRequestHandler do_GET and do_POST if present
    get_hook = (
        "        _p7 = handle_phase7_request('GET', self.path)\n"
        "        if _p7 is not None:\n"
        "            _st, _pl = _p7\n"
        "            _raw = json.dumps(_pl).encode('utf-8')\n"
        "            self.send_response(_st)\n"
        "            self.send_header('Content-Type', 'application/json')\n"
        "            self.send_header('Content-Length', str(len(_raw)))\n"
        "            self.end_headers()\n"
        "            self.wfile.write(_raw)\n"
        "            return\n"
    )
    post_hook = (
        "        if self.path.startswith(('/api/v1/settings', '/api/v1/graph/', '/api/v1/system/')):\n"
        "            _len = int(self.headers.get('Content-Length', '0') or '0')\n"
        "            _body = json.loads(self.rfile.read(_len).decode('utf-8')) if _len > 0 else {}\n"
        "            _p7 = handle_phase7_request('POST', self.path, _body)\n"
        "            if _p7 is not None:\n"
        "                _st, _pl = _p7\n"
        "                _raw = json.dumps(_pl).encode('utf-8')\n"
        "                self.send_response(_st)\n"
        "                self.send_header('Content-Type', 'application/json')\n"
        "                self.send_header('Content-Length', str(len(_raw)))\n"
        "                self.end_headers()\n"
        "                self.wfile.write(_raw)\n"
        "                return\n"
    )

    wired = False
    if re.search(r"def\s+do_GET\s*\(self\)\s*:", updated):
        updated = re.sub(r"(def\s+do_GET\s*\(self\)\s*:\s*\n)", r"\1" + get_hook, updated, count=1)
        wired = True
    if re.search(r"def\s+do_POST\s*\(self\)\s*:", updated):
        updated = re.sub(r"(def\s+do_POST\s*\(self\)\s*:\s*\n)", r"\1" + post_hook, updated, count=1)
        wired = True

    if wired:
        write_file(target, updated)
        print("[OK] Wired Phase 7 routes into backend/main.py.")
    else:
        print("[WARN] Could not auto-detect do_GET/do_POST in backend/main.py. Wire handle_phase7_request() manually.")


def check_frontend_router() -> None:
    app_js = JS_DIR / "app.js"
    if not app_js.exists():
        print("[INFO] js/app.js not found; ensure your sidebar Settings tab calls renderSettingsView(container) from ./settings.js.")
        return
    src = app_js.read_text(encoding="utf-8")
    if "./settings.js" in src:
        print("[INFO] js/app.js already imports ./settings.js.")
    else:
        print(
            "[NOTE] js/app.js does not yet import ./settings.js.\n"
            "       Add: import { renderSettingsView } from './settings.js';\n"
            "       and call renderSettingsView(viewContainer) when navigating to the Settings view."
        )


def main() -> None:
    if not BACKEND_DIR.exists() or not JS_DIR.exists():
        print(f"[ERROR] Run this script from the MailOps root directory (expected backend/ and js/ under {ROOT}).")
        sys.exit(1)

    print("=== Applying MailOps Phase 6 Hotfix + Phase 7 ===")
    patch_classification_js()
    patch_classifier_py()
    write_file(BACKEND_DIR / "graph_client.py", GRAPH_CLIENT_PY)
    write_file(JS_DIR / "settings.js", SETTINGS_JS)
    patch_main_py()
    check_frontend_router()
    print(f"=== Done! Backups saved to {BACKUP_DIR} ===")


if __name__ == "__main__":
    main()
