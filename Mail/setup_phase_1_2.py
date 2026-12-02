"""
MailOps Phase 1 & Phase 2 Automated Project Setup Script.
Creates the complete modular directory layout, SQLite schema/seeder,
local HTTP server, frontend shell, and embeddable-Python launchers.

Run from: C:\\Users\\James.R.Moore\\OneDrive - USTSA\\Desktop\\Dev\\Mail
"""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

DIRECTORIES = [
    "css",
    "js",
    "backend",
    "data",
    "data/exports",
    "data/logs",
    "assets/branding",
    "assets/icons",
]

FILES: dict[str, str] = {}

FILES["requirements.txt"] = r'''# MailOps Python Dependencies
# Phases 1-6 use ONLY the Python 3.10+ standard library (zero external installs required).
# Uncomment the packages below in Phase 7 when enabling Microsoft Graph integration:
#
# msal>=1.28.0
# requests>=2.31.0
'''

FILES["data/config.json"] = r'''{
  "app_name": "MailOps",
  "version": "0.2.0",
  "server": {
    "host": "127.0.0.1",
    "port": 8080
  },
  "mode": {
    "operating_mode": "demo",
    "read_only_enforced": true
  },
  "database": {
    "path": "data/mailops.db"
  },
  "mailbox": {
    "source_mailbox_upn": "",
    "destination_shared_mailbox_upn": ""
  },
  "processing": {
    "graph_page_size": 100,
    "migration_batch_size": 50,
    "max_retries": 5
  },
  "logging": {
    "level": "INFO",
    "file": "data/logs/mailops.log"
  }
}
'''

FILES["run_mailops.py"] = r'''"""
Embeddable-Python-safe entry point for MailOps.
Ensures the project root is on sys.path before importing backend modules.
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.main import run_server

if __name__ == "__main__":
    run_server()
'''

FILES["start_mailops.bat"] = r'''@echo off
cd /d "C:\Users\James.R.Moore\OneDrive - USTSA\Desktop\Dev\Mail"
"C:\Users\James.R.Moore\OneDrive - USTSA\Desktop\Dev\python-3.14.10-embed-amd64\python.exe" run_mailops.py
pause
'''

FILES["backend/__init__.py"] = r'''"""MailOps backend package."""
'''

FILES["backend/config.py"] = r'''"""
MailOps configuration management.
Resolves all paths relative to the project root so portable Python installations
work cleanly without system-wide environment dependencies.
Never stores passwords, client secrets, or access tokens.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
EXPORTS_DIR = DATA_DIR / "exports"
LOGS_DIR = DATA_DIR / "logs"
DEFAULT_CONFIG_PATH = DATA_DIR / "config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "app_name": "MailOps",
    "version": "0.2.0",
    "server": {
        "host": "127.0.0.1",
        "port": 8080,
    },
    "mode": {
        "operating_mode": "demo",
        "read_only_enforced": True,
    },
    "database": {
        "path": "data/mailops.db",
    },
    "mailbox": {
        "source_mailbox_upn": "",
        "destination_shared_mailbox_upn": "",
    },
    "processing": {
        "graph_page_size": 100,
        "migration_batch_size": 50,
        "max_retries": 5,
    },
    "logging": {
        "level": "INFO",
        "file": "data/logs/mailops.log",
    },
}


def ensure_directories() -> None:
    """Create required local runtime directories if missing."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Load configuration from disk, creating defaults if not present."""
    ensure_directories()
    if not config_path.exists():
        config_path.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
        return dict(DEFAULT_CONFIG)

    raw = json.loads(config_path.read_text(encoding="utf-8"))
    return _deep_merge(DEFAULT_CONFIG, raw)


def resolve_project_path(relative_or_abs: str) -> Path:
    """Resolve a path relative to PROJECT_ROOT unless already absolute."""
    candidate = Path(relative_or_abs)
    return candidate if candidate.is_absolute() else (PROJECT_ROOT / candidate).resolve()


def configure_logging(config: dict[str, Any]) -> logging.Logger:
    """Configure file + console logging for MailOps."""
    ensure_directories()
    log_cfg = config.get("logging", {})
    level_name = str(log_cfg.get("level", "INFO")).upper()
    level = getattr(logging, level_name, logging.INFO)
    log_file = resolve_project_path(log_cfg.get("file", "data/logs/mailops.log"))
    log_file.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("mailops")
    logger.setLevel(level)
    if not logger.handlers:
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        logger.addHandler(console_handler)
    return logger
'''

FILES["backend/database.py"] = r'''"""
MailOps SQLite Database Layer (Phase 2).
- Normalized schema designed for 50,000+ indexed messages.
- WAL journal mode, foreign key enforcement, composite indexes, and FTS5 search.
- Realistic, deterministic demonstration dataset seeder for offline development.
"""

from __future__ import annotations

import json
import random
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 1

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS mailboxes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL CHECK (role IN ('source', 'destination')),
    display_name TEXT NOT NULL,
    email_address TEXT NOT NULL UNIQUE,
    tenant_id TEXT,
    connection_status TEXT NOT NULL DEFAULT 'disconnected'
        CHECK (connection_status IN ('disconnected', 'demo', 'connected', 'error')),
    is_read_only INTEGER NOT NULL DEFAULT 1,
    last_synced_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS folders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mailbox_id INTEGER NOT NULL REFERENCES mailboxes(id) ON DELETE CASCADE,
    source_folder_id TEXT,
    parent_folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL,
    display_name TEXT NOT NULL,
    full_path TEXT NOT NULL,
    folder_type TEXT NOT NULL DEFAULT 'source'
        CHECK (folder_type IN ('source', 'proposed', 'destination')),
    is_approved INTEGER NOT NULL DEFAULT 0,
    well_known_name TEXT,
    total_item_count INTEGER NOT NULL DEFAULT 0,
    unread_item_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(mailbox_id, source_folder_id)
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mailbox_id INTEGER NOT NULL REFERENCES mailboxes(id) ON DELETE CASCADE,
    source_conversation_id TEXT NOT NULL,
    topic_subject TEXT,
    message_count INTEGER NOT NULL DEFAULT 0,
    first_message_at TEXT,
    last_message_at TEXT,
    UNIQUE(mailbox_id, source_conversation_id)
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mailbox_id INTEGER NOT NULL REFERENCES mailboxes(id) ON DELETE CASCADE,
    source_message_id TEXT NOT NULL,
    internet_message_id TEXT,
    conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
    source_folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL,
    subject TEXT NOT NULL DEFAULT '',
    sender_name TEXT,
    sender_address TEXT NOT NULL,
    received_datetime TEXT NOT NULL,
    sent_datetime TEXT,
    has_attachments INTEGER NOT NULL DEFAULT 0,
    attachment_count INTEGER NOT NULL DEFAULT 0,
    importance TEXT DEFAULT 'normal',
    is_read INTEGER NOT NULL DEFAULT 1,
    size_bytes INTEGER DEFAULT 0,
    body_preview TEXT,
    body_fetched INTEGER NOT NULL DEFAULT 0,
    body_content_type TEXT,
    body_content TEXT,
    proposed_folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL,
    migration_status TEXT NOT NULL DEFAULT 'unreviewed'
        CHECK (migration_status IN (
            'unreviewed', 'classified', 'awaiting_review',
            'approved', 'queued', 'migrated', 'failed', 'skipped'
        )),
    destination_message_id TEXT,
    destination_folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL,
    indexed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(mailbox_id, source_message_id)
);

CREATE TABLE IF NOT EXISTS recipients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    recipient_type TEXT NOT NULL CHECK (recipient_type IN ('to', 'cc', 'bcc')),
    display_name TEXT,
    email_address TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    source_attachment_id TEXT,
    name TEXT NOT NULL,
    content_type TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    is_inline INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS classification_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT,
    match_field TEXT NOT NULL
        CHECK (match_field IN ('sender', 'recipient', 'subject', 'keyword', 'folder', 'domain')),
    match_operator TEXT NOT NULL
        CHECK (match_operator IN ('contains', 'equals', 'starts_with', 'ends_with', 'regex')),
    match_value TEXT NOT NULL,
    target_category TEXT NOT NULL,
    target_folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    is_enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS classifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL UNIQUE REFERENCES messages(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    proposed_folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('rule', 'ai_import', 'manual')),
    rule_id INTEGER REFERENCES classification_rules(id) ON DELETE SET NULL,
    confidence REAL NOT NULL DEFAULT 0.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
    rationale TEXT,
    review_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (review_status IN ('pending', 'approved', 'rejected', 'overridden')),
    reviewed_by TEXT,
    reviewed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS migration_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    source_mailbox_id INTEGER NOT NULL REFERENCES mailboxes(id),
    destination_mailbox_id INTEGER NOT NULL REFERENCES mailboxes(id),
    is_dry_run INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN (
            'draft', 'approved', 'running', 'paused',
            'completed', 'completed_with_errors', 'failed', 'cancelled'
        )),
    total_messages INTEGER NOT NULL DEFAULT 0,
    processed_messages INTEGER NOT NULL DEFAULT 0,
    succeeded_messages INTEGER NOT NULL DEFAULT 0,
    failed_messages INTEGER NOT NULL DEFAULT 0,
    approved_by TEXT,
    approved_at TEXT,
    started_at TEXT,
    completed_at TEXT,
    manifest_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS migration_operations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES migration_batches(id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES messages(id),
    source_message_id TEXT NOT NULL,
    destination_folder_id INTEGER REFERENCES folders(id),
    destination_message_id TEXT,
    operation_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (operation_status IN ('pending', 'in_progress', 'succeeded', 'failed', 'verified', 'skipped')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    verification_status TEXT DEFAULT 'pending'
        CHECK (verification_status IN ('pending', 'passed', 'mismatch', 'failed')),
    metadata_notes TEXT,
    executed_at TEXT,
    verified_at TEXT,
    UNIQUE(batch_id, message_id)
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_time TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'system',
    category TEXT NOT NULL,
    action TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'info' CHECK (severity IN ('info', 'warning', 'error')),
    entity_type TEXT,
    entity_id TEXT,
    details_json TEXT
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mailbox_id INTEGER NOT NULL REFERENCES mailboxes(id) ON DELETE CASCADE,
    folder_id INTEGER REFERENCES folders(id) ON DELETE CASCADE,
    sync_type TEXT NOT NULL CHECK (sync_type IN ('full_scan', 'delta_sync', 'migration')),
    cursor_token TEXT,
    pages_processed INTEGER NOT NULL DEFAULT 0,
    items_processed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'idle' CHECK (status IN ('idle', 'running', 'paused', 'completed', 'error')),
    last_error TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_received ON messages(received_datetime DESC);
CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(sender_address);
CREATE INDEX IF NOT EXISTS idx_messages_source_folder ON messages(source_folder_id);
CREATE INDEX IF NOT EXISTS idx_messages_proposed_folder ON messages(proposed_folder_id);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_messages_status ON messages(migration_status);
CREATE INDEX IF NOT EXISTS idx_messages_attachments ON messages(has_attachments);
CREATE INDEX IF NOT EXISTS idx_messages_internet_id ON messages(internet_message_id);
CREATE INDEX IF NOT EXISTS idx_recipients_message ON recipients(message_id);
CREATE INDEX IF NOT EXISTS idx_recipients_email ON recipients(email_address);
CREATE INDEX IF NOT EXISTS idx_attachments_message ON attachments(message_id);
CREATE INDEX IF NOT EXISTS idx_classifications_status ON classifications(review_status);
CREATE INDEX IF NOT EXISTS idx_classifications_category ON classifications(category);
CREATE INDEX IF NOT EXISTS idx_migration_ops_batch_status ON migration_operations(batch_id, operation_status);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_events(event_time DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    subject,
    sender_name,
    sender_address,
    body_preview,
    content='messages',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, subject, sender_name, sender_address, body_preview)
    VALUES (new.id, new.subject, new.sender_name, new.sender_address, new.body_preview);
END;

CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, subject, sender_name, sender_address, body_preview)
    VALUES ('delete', old.id, old.subject, old.sender_name, old.sender_address, old.body_preview);
END;

CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, subject, sender_name, sender_address, body_preview)
    VALUES ('delete', old.id, old.subject, old.sender_name, old.sender_address, old.body_preview);
    INSERT INTO messages_fts(rowid, subject, sender_name, sender_address, body_preview)
    VALUES (new.id, new.subject, new.sender_name, new.sender_address, new.body_preview);
END;
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Database:
    """SQLite database manager for MailOps."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        """Create schema and record schema version if new."""
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            now = utc_now()
            conn.execute(
                """
                INSERT OR IGNORE INTO app_settings (key, value_json, updated_at)
                VALUES ('schema_version', ?, ?)
                """,
                (json.dumps(SCHEMA_VERSION), now),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO app_settings (key, value_json, updated_at)
                VALUES ('operating_mode', '"demo"', ?)
                """,
                (now,),
            )

    def log_audit(
        self,
        conn: sqlite3.Connection,
        category: str,
        action: str,
        severity: str = "info",
        actor: str = "system",
        entity_type: str | None = None,
        entity_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO audit_events
                (event_time, actor, category, action, severity, entity_type, entity_id, details_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now(),
                actor,
                category,
                action,
                severity,
                entity_type,
                entity_id,
                json.dumps(details) if details else None,
            ),
        )

    def get_system_status(self) -> dict[str, Any]:
        """Return live counts directly from SQLite tables (never hardcoded)."""
        with self.connect() as conn:
            counts: dict[str, int] = {}
            for table in (
                "mailboxes",
                "folders",
                "conversations",
                "messages",
                "recipients",
                "attachments",
                "classifications",
                "classification_rules",
                "migration_batches",
                "migration_operations",
                "audit_events",
            ):
                row = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
                counts[table] = int(row["c"]) if row else 0

            mailboxes = [
                dict(row)
                for row in conn.execute(
                    "SELECT id, role, display_name, email_address, connection_status, is_read_only, last_synced_at FROM mailboxes ORDER BY role"
                ).fetchall()
            ]

            date_row = conn.execute(
                "SELECT MIN(received_datetime) AS earliest, MAX(received_datetime) AS latest FROM messages"
            ).fetchone()

            sender_row = conn.execute(
                "SELECT COUNT(DISTINCT sender_address) AS unique_senders FROM messages"
            ).fetchone()

            status_breakdown = {
                row["migration_status"]: int(row["c"])
                for row in conn.execute(
                    "SELECT migration_status, COUNT(*) AS c FROM messages GROUP BY migration_status"
                ).fetchall()
            }

            recent_audit = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT id, event_time, actor, category, action, severity, entity_type, entity_id
                    FROM audit_events
                    ORDER BY id DESC
                    LIMIT 8
                    """
                ).fetchall()
            ]

            return {
                "schema_version": SCHEMA_VERSION,
                "database_path": str(self.db_path),
                "counts": counts,
                "unique_senders": int(sender_row["unique_senders"]) if sender_row else 0,
                "date_range": {
                    "earliest": date_row["earliest"] if date_row else None,
                    "latest": date_row["latest"] if date_row else None,
                },
                "message_status_breakdown": status_breakdown,
                "mailboxes": mailboxes,
                "recent_audit": recent_audit,
            }

    def reset_demo_data(self) -> None:
        """Clear operational tables cleanly for a fresh demo seed."""
        with self.connect() as conn:
            for table in (
                "migration_operations",
                "migration_batches",
                "classifications",
                "classification_rules",
                "attachments",
                "recipients",
                "messages",
                "conversations",
                "sync_checkpoints",
                "folders",
                "mailboxes",
            ):
                conn.execute(f"DELETE FROM {table}")
            self.log_audit(
                conn,
                category="system",
                action="demo_dataset_reset",
                details={"reason": "User requested clean demo reset"},
            )

    def seed_demo_dataset(self, message_count: int = 500, seed: int = 42) -> dict[str, Any]:
        """Populate a realistic operational Microsoft 365 demonstration dataset."""
        rng = random.Random(seed)
        now_dt = datetime.now(timezone.utc)
        now_str = utc_now()

        self.reset_demo_data()

        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO mailboxes
                    (role, display_name, email_address, tenant_id, connection_status, is_read_only, last_synced_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "source",
                    "Alex Rivera (Work Mailbox)",
                    "alex.rivera@contoso-ops.gov",
                    "demo-tenant-0000-0000",
                    "demo",
                    1,
                    now_str,
                    now_str,
                    now_str,
                ),
            )
            source_mb_id = cur.lastrowid

            cur = conn.execute(
                """
                INSERT INTO mailboxes
                    (role, display_name, email_address, tenant_id, connection_status, is_read_only, last_synced_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "destination",
                    "Operations Shared Mailbox",
                    "operations-shared@contoso-ops.gov",
                    "demo-tenant-0000-0000",
                    "demo",
                    1,
                    now_str,
                    now_str,
                    now_str,
                ),
            )
            dest_mb_id = cur.lastrowid

            source_folders_spec = [
                ("Inbox", "/Inbox", "inbox"),
                ("Sent Items", "/Sent Items", "sentitems"),
                ("Archive", "/Archive", "archive"),
                ("Vendors & Procurement", "/Inbox/Vendors & Procurement", None),
                ("Compliance & Audits", "/Inbox/Compliance & Audits", None),
                ("Facilities & Fleet", "/Inbox/Facilities & Fleet", None),
                ("IT & Security", "/Inbox/IT & Security", None),
                ("HR & Training", "/Inbox/HR & Training", None),
            ]
            source_folder_ids: dict[str, int] = {}
            inbox_id: int | None = None
            for name, path, well_known in source_folders_spec:
                parent_id = inbox_id if path.startswith("/Inbox/") else None
                c = conn.execute(
                    """
                    INSERT INTO folders
                        (mailbox_id, source_folder_id, parent_folder_id, display_name, full_path,
                         folder_type, is_approved, well_known_name, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'source', 1, ?, ?, ?)
                    """,
                    (
                        source_mb_id,
                        f"AAMkDemoFolder-{uuid.uuid5(uuid.NAMESPACE_DNS, path).hex[:16]}",
                        parent_id,
                        name,
                        path,
                        well_known,
                        now_str,
                        now_str,
                    ),
                )
                fid = int(c.lastrowid)
                source_folder_ids[name] = fid
                if name == "Inbox":
                    inbox_id = fid

            proposed_specs = [
                ("01 - Operations", "/01 - Operations", None),
                ("Vendor Contracts", "/01 - Operations/Vendor Contracts", "01 - Operations"),
                ("Facilities & Maintenance", "/01 - Operations/Facilities & Maintenance", "01 - Operations"),
                ("02 - Compliance & Records", "/02 - Compliance & Records", None),
                ("Quarterly Audits", "/02 - Compliance & Records/Quarterly Audits", "02 - Compliance & Records"),
                ("03 - IT & Access", "/03 - IT & Access", None),
                ("04 - Internal Reference", "/04 - Internal Reference", None),
            ]
            proposed_folder_ids: dict[str, int] = {}
            for name, path, parent_name in proposed_specs:
                parent_id = proposed_folder_ids.get(parent_name) if parent_name else None
                c = conn.execute(
                    """
                    INSERT INTO folders
                        (mailbox_id, source_folder_id, parent_folder_id, display_name, full_path,
                         folder_type, is_approved, created_at, updated_at)
                    VALUES (?, NULL, ?, ?, ?, 'proposed', 0, ?, ?)
                    """,
                    (dest_mb_id, parent_id, name, path, now_str, now_str),
                )
                proposed_folder_ids[name] = int(c.lastrowid)

            rules_spec = [
                ("Procurement Invoices", "sender", "contains", "procurement", "Vendor Management", "Vendor Contracts", 10),
                ("Audit Requests", "subject", "contains", "Audit", "Compliance & Audit", "Quarterly Audits", 20),
                ("Facilities Work Orders", "subject", "contains", "Work Order", "Facilities", "Facilities & Maintenance", 30),
                ("IT Security Notices", "domain", "contains", "secops", "IT & Security", "03 - IT & Access", 40),
            ]
            rule_ids: dict[str, int] = {}
            for name, field, op, val, cat, folder_name, prio in rules_spec:
                c = conn.execute(
                    """
                    INSERT INTO classification_rules
                        (name, description, match_field, match_operator, match_value,
                         target_category, target_folder_id, priority, is_enabled, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        name,
                        f"Auto-seeded demo rule for {cat}",
                        field,
                        op,
                        val,
                        cat,
                        proposed_folder_ids[folder_name],
                        prio,
                        now_str,
                        now_str,
                    ),
                )
                rule_ids[cat] = int(c.lastrowid)

            profiles = [
                {
                    "category": "Vendor Management",
                    "source_folder": "Vendors & Procurement",
                    "proposed_folder": "Vendor Contracts",
                    "senders": [
                        ("Dana Kowalski", "dkowalski@procurement-partner.com"),
                        ("Marcus Vance", "billing@northstar-supply.com"),
                        ("Elena Rostova", "contracts@meridian-logistics.com"),
                    ],
                    "subjects": [
                        "PO #48219 - Quarterly Equipment Renewal Quote",
                        "Invoice #INV-90412 - Annual Maintenance Agreement",
                        "RE: Vendor Onboarding Packet & W-9 Confirmation",
                        "Contract Amendment Draft - FY2025 Fleet Services",
                    ],
                    "attachments": [
                        ("Quote_FY25.pdf", "application/pdf", 245000),
                        ("Invoice_90412.pdf", "application/pdf", 182400),
                    ],
                },
                {
                    "category": "Compliance & Audit",
                    "source_folder": "Compliance & Audits",
                    "proposed_folder": "Quarterly Audits",
                    "senders": [
                        ("Priya Nair", "pnair@contoso-ops.gov"),
                        ("Internal Audit Office", "audit-desk@contoso-ops.gov"),
                    ],
                    "subjects": [
                        "Q3 Records Retention Compliance Checklist",
                        "Audit Finding #2025-14 - Evidence Request",
                        "RE: Annual Policy Attestation & Sign-off",
                        "FOIA / Public Records Hold Notice - Action Required",
                    ],
                    "attachments": [
                        ("Audit_Checklist.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", 96200),
                    ],
                },
                {
                    "category": "Facilities",
                    "source_folder": "Facilities & Fleet",
                    "proposed_folder": "Facilities & Maintenance",
                    "senders": [
                        ("Facilities Dispatch", "facilities@contoso-ops.gov"),
                        ("Jordan Blake", "jblake@contoso-ops.gov"),
                    ],
                    "subjects": [
                        "Work Order #WO-7731 - HVAC Preventive Service Building B",
                        "Fleet Vehicle Inspection Schedule - Next Month",
                        "Badge Access Audit & After-Hours Entry Log",
                    ],
                    "attachments": [
                        ("Inspection_Schedule.pdf", "application/pdf", 132000),
                    ],
                },
                {
                    "category": "IT & Security",
                    "source_folder": "IT & Security",
                    "proposed_folder": "03 - IT & Access",
                    "senders": [
                        ("Enterprise SecOps", "alerts@secops.contoso-ops.gov"),
                        ("M365 Service Desk", "m365-admin@contoso-ops.gov"),
                    ],
                    "subjects": [
                        "Shared Mailbox Delegation Request #INC-30911",
                        "Scheduled Maintenance: Exchange Online Conditional Access",
                        "Monthly Phishing Simulation Metrics & Summary",
                    ],
                    "attachments": [],
                },
                {
                    "category": "Internal Operations",
                    "source_folder": "Inbox",
                    "proposed_folder": "04 - Internal Reference",
                    "senders": [
                        ("Morgan Chen", "mchen@contoso-ops.gov"),
                        ("Taylor Brooks", "tbrooks@contoso-ops.gov"),
                        ("HR Communications", "hr-updates@contoso-ops.gov"),
                    ],
                    "subjects": [
                        "Weekly Operations Standup Notes & Action Items",
                        "Updated Travel Reimbursement Procedure",
                        "RE: Cross-Team Coverage Schedule for Q4",
                        "Staff Directory & Escalation Tree Update",
                    ],
                    "attachments": [
                        ("Standup_Notes.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", 54100),
                    ],
                },
            ]

            conversation_count = max(25, message_count // 4)
            conversations: list[tuple[int, dict[str, Any], str]] = []
            for idx in range(conversation_count):
                prof = rng.choice(profiles)
                subj = rng.choice(prof["subjects"])
                conv_src_id = f"AAQkDemoConv-{idx:06d}"
                c = conn.execute(
                    """
                    INSERT INTO conversations (mailbox_id, source_conversation_id, topic_subject, message_count)
                    VALUES (?, ?, ?, 0)
                    """,
                    (source_mb_id, conv_src_id, subj),
                )
                conversations.append((int(c.lastrowid), prof, subj))

            status_weights = [
                ("unreviewed", 0.28),
                ("awaiting_review", 0.24),
                ("classified", 0.16),
                ("approved", 0.18),
                ("migrated", 0.12),
                ("failed", 0.02),
            ]
            statuses = [s for s, _ in status_weights]
            weights = [w for _, w in status_weights]

            for i in range(message_count):
                conv_id, prof, base_subject = rng.choice(conversations)
                sender_name, sender_addr = rng.choice(prof["senders"])
                days_ago = rng.randint(0, 720)
                minutes_offset = rng.randint(0, 1439)
                rec_dt = now_dt - timedelta(days=days_ago, minutes=minutes_offset)
                rec_iso = rec_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

                src_folder_name = prof["source_folder"] if rng.random() > 0.2 else "Inbox"
                src_folder_id = source_folder_ids[src_folder_name]
                prop_folder_id = proposed_folder_ids[prof["proposed_folder"]]

                mig_status = rng.choices(statuses, weights=weights, k=1)[0]
                has_att = 1 if (prof["attachments"] and rng.random() < 0.42) else 0
                att_count = 1 if has_att else 0
                subject = base_subject if rng.random() > 0.35 else f"RE: {base_subject}"
                preview = (
                    f"Operational correspondence regarding {base_subject}. "
                    f"Reference ID #{10000 + i} for {prof['category']} tracking."
                )

                dest_msg_id = f"AAMkDestMsg-{i:07d}" if mig_status == "migrated" else None
                dest_folder_id = prop_folder_id if mig_status == "migrated" else None

                c = conn.execute(
                    """
                    INSERT INTO messages (
                        mailbox_id, source_message_id, internet_message_id, conversation_id,
                        source_folder_id, subject, sender_name, sender_address,
                        received_datetime, sent_datetime, has_attachments, attachment_count,
                        importance, is_read, size_bytes, body_preview,
                        proposed_folder_id, migration_status, destination_message_id,
                        destination_folder_id, indexed_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source_mb_id,
                        f"AAMkDemoMsg-{i:07d}",
                        f"<demo-msg-{i:07d}@contoso-ops.gov>",
                        conv_id,
                        src_folder_id,
                        subject,
                        sender_name,
                        sender_addr,
                        rec_iso,
                        rec_iso,
                        has_att,
                        att_count,
                        "high" if rng.random() < 0.1 else "normal",
                        1 if rng.random() > 0.12 else 0,
                        rng.randint(12_000, 480_000),
                        preview,
                        prop_folder_id if mig_status != "unreviewed" else None,
                        mig_status,
                        dest_msg_id,
                        dest_folder_id,
                        now_str,
                        now_str,
                    ),
                )
                msg_id = int(c.lastrowid)

                conn.execute(
                    """
                    INSERT INTO recipients (message_id, recipient_type, display_name, email_address)
                    VALUES (?, 'to', 'Alex Rivera', 'alex.rivera@contoso-ops.gov')
                    """,
                    (msg_id,),
                )
                if rng.random() < 0.35:
                    conn.execute(
                        """
                        INSERT INTO recipients (message_id, recipient_type, display_name, email_address)
                        VALUES (?, 'cc', 'Operations Shared Mailbox', 'operations-shared@contoso-ops.gov')
                        """,
                        (msg_id,),
                    )

                if has_att:
                    att_name, att_mime, att_size = rng.choice(prof["attachments"])
                    conn.execute(
                        """
                        INSERT INTO attachments (message_id, source_attachment_id, name, content_type, size_bytes, is_inline)
                        VALUES (?, ?, ?, ?, ?, 0)
                        """,
                        (msg_id, f"att-{i:07d}-1", att_name, att_mime, att_size),
                    )

                if mig_status != "unreviewed":
                    review_state = "approved" if mig_status in ("approved", "migrated") else "pending"
                    source_type = rng.choice(["rule", "ai_import", "manual"])
                    confidence = round(rng.uniform(0.68, 0.98), 2)
                    conn.execute(
                        """
                        INSERT INTO classifications (
                            message_id, category, proposed_folder_id, source_type,
                            rule_id, confidence, rationale, review_status,
                            reviewed_by, reviewed_at, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            msg_id,
                            prof["category"],
                            prop_folder_id,
                            source_type,
                            rule_ids.get(prof["category"]) if source_type == "rule" else None,
                            confidence,
                            f"Matched {prof['category']} pattern via {source_type} signal.",
                            review_state,
                            "alex.rivera@contoso-ops.gov" if review_state == "approved" else None,
                            now_str if review_state == "approved" else None,
                            now_str,
                            now_str,
                        ),
                    )

            conn.execute(
                """
                UPDATE conversations
                SET message_count = (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = conversations.id),
                    first_message_at = (SELECT MIN(received_datetime) FROM messages m WHERE m.conversation_id = conversations.id),
                    last_message_at = (SELECT MAX(received_datetime) FROM messages m WHERE m.conversation_id = conversations.id)
                """
            )
            conn.execute(
                """
                UPDATE folders
                SET total_item_count = (
                    SELECT COUNT(*) FROM messages m
                    WHERE (folders.folder_type = 'source' AND m.source_folder_id = folders.id)
                       OR (folders.folder_type = 'proposed' AND m.proposed_folder_id = folders.id)
                ),
                unread_item_count = (
                    SELECT COUNT(*) FROM messages m
                    WHERE folders.folder_type = 'source'
                      AND m.source_folder_id = folders.id
                      AND m.is_read = 0
                )
                """
            )

            conn.execute(
                """
                INSERT INTO sync_checkpoints
                    (mailbox_id, sync_type, pages_processed, items_processed, status, updated_at)
                VALUES (?, 'full_scan', ?, ?, 'completed', ?)
                """,
                (source_mb_id, max(1, message_count // 100), message_count, now_str),
            )
            self.log_audit(
                conn,
                category="database",
                action="demo_dataset_seeded",
                details={"message_count": message_count, "seed": seed},
            )

        return self.get_system_status()
'''

FILES["backend/main.py"] = r'''"""
MailOps Local HTTP Server & API Router (Phase 1 & Phase 2).
Uses only Python's standard library so portable Python runs with zero external installs.
"""

from __future__ import annotations

import json
import mimetypes
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Ensure project root is importable under Windows embeddable Python
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from backend.config import (
    PROJECT_ROOT,
    configure_logging,
    load_config,
    resolve_project_path,
)
from backend.database import Database

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/png", ".png")

ALLOWED_STATIC_PREFIXES = ("/css/", "/js/", "/assets/")


class MailOpsHTTPServer(ThreadingHTTPServer):
    """HTTP server carrying shared config, logger, and SQLite Database handle."""

    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], config: dict[str, Any], db: Database, logger: Any):
        self.config = config
        self.db = db
        self.logger = logger
        super().__init__(server_address, MailOpsRequestHandler)


class MailOpsRequestHandler(BaseHTTPRequestHandler):
    """Handles static UI assets and documented /api/v1/* JSON endpoints."""

    server: MailOpsHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        self.server.logger.info("%s - %s", self.address_string(), format % args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"ok": False, "error": {"code": code, "message": message}})

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_file(self, file_path: Path) -> None:
        resolved = file_path.resolve()
        if PROJECT_ROOT not in resolved.parents and resolved != PROJECT_ROOT:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "Access denied.")
            return
        if not resolved.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return

        content_type, _ = mimetypes.guess_type(str(resolved))
        content_type = content_type or "application/octet-stream"
        data = resolved.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path.startswith("/api/v1/"):
            self._handle_api_get(path)
            return

        if path in ("/", "/index.html"):
            self._serve_file(PROJECT_ROOT / "index.html")
            return

        if any(path.startswith(prefix) for prefix in ALLOWED_STATIC_PREFIXES):
            self._serve_file(PROJECT_ROOT / path.lstrip("/"))
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Resource not found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith("/api/v1/"):
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Unknown endpoint.")
            return
        self._handle_api_post(path)

    def _handle_api_get(self, path: str) -> None:
        try:
            if path == "/api/v1/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "data": {
                            "status": "healthy",
                            "app_name": self.server.config.get("app_name", "MailOps"),
                            "version": self.server.config.get("version", "0.2.0"),
                            "python_version": sys.version.split()[0],
                            "operating_mode": self.server.config["mode"]["operating_mode"],
                            "read_only_enforced": self.server.config["mode"]["read_only_enforced"],
                        },
                    },
                )
                return

            if path == "/api/v1/status":
                status = self.server.db.get_system_status()
                self._send_json(HTTPStatus.OK, {"ok": True, "data": status})
                return

            if path == "/api/v1/settings":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.config})
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Endpoint not implemented: {path}")
        except Exception as exc:
            self.server.logger.exception("API GET error on %s", path)
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "SERVER_ERROR", str(exc))

    def _handle_api_post(self, path: str) -> None:
        try:
            payload = self._read_json_body()

            if path == "/api/v1/demo/seed":
                if self.server.config["mode"]["operating_mode"] != "demo":
                    self._send_error_json(
                        HTTPStatus.CONFLICT,
                        "NOT_IN_DEMO_MODE",
                        "Demo seeding is disabled outside demo operating mode.",
                    )
                    return
                count = int(payload.get("message_count", 500))
                count = max(50, min(count, 50_000))
                result = self.server.db.seed_demo_dataset(message_count=count)
                self._send_json(HTTPStatus.OK, {"ok": True, "data": result})
                return

            if path == "/api/v1/demo/reset":
                if self.server.config["mode"]["operating_mode"] != "demo":
                    self._send_error_json(
                        HTTPStatus.CONFLICT,
                        "NOT_IN_DEMO_MODE",
                        "Demo reset is disabled outside demo operating mode.",
                    )
                    return
                self.server.db.reset_demo_data()
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.db.get_system_status()})
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Endpoint not implemented: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_PAYLOAD", str(exc))
        except Exception as exc:
            self.server.logger.exception("API POST error on %s", path)
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "SERVER_ERROR", str(exc))


def run_server() -> None:
    config = load_config()
    logger = configure_logging(config)
    db_path = resolve_project_path(config["database"]["path"])
    db = Database(db_path)
    db.initialize()

    status = db.get_system_status()
    if config["mode"]["operating_mode"] == "demo" and status["counts"]["messages"] == 0:
        logger.info("Empty database detected in demo mode. Seeding initial 500-message demo dataset...")
        db.seed_demo_dataset(message_count=500)

    host = config["server"]["host"]
    port = int(config["server"]["port"])
    httpd = MailOpsHTTPServer((host, port), config=config, db=db, logger=logger)
    logger.info("MailOps server running at http://%s:%d (mode=%s)", host, port, config["mode"]["operating_mode"])
    print(f"\n  MailOps is running at: http://{host}:{port}\n  Press Ctrl+C to stop.\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down MailOps server.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    run_server()
'''

FILES["backend/graph_client.py"] = r'''"""Phase 7: Microsoft Graph delegated authentication and connection-testing client."""
'''

FILES["backend/mailbox_scanner.py"] = r'''"""Phase 8: Read-only paginated metadata inventory and delta sync engine."""
'''

FILES["backend/mailbox_analyzer.py"] = r'''"""Phase 5/9: Sender, recipient, conversation, and keyword analysis utilities."""
'''

FILES["backend/classifier.py"] = r'''"""Phase 5/6: Rule evaluation engine and Work AI JSON export/import validator."""
'''

FILES["backend/folder_manager.py"] = r'''"""Phase 4: Proposed folder hierarchy builder, validator, and JSON exporter."""
'''

FILES["backend/migration_engine.py"] = r'''"""Phase 10: Cross-mailbox transfer engine with batching, throttling, and checkpoints."""
'''

FILES["backend/verification.py"] = r'''"""Phase 11: Post-migration verification, manifest auditing, and integrity checks."""
'''

FILES["index.html"] = r'''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>MailOps — Microsoft 365 Email Operations Workbench</title>
  <link rel="icon" type="image/svg+xml" href="assets/branding/mailops-mark.svg" />
  <link rel="stylesheet" href="css/styles.css" />
</head>
<body>
  <div id="app-shell" class="app-shell">
    <aside id="sidebar" class="sidebar" aria-label="Primary Navigation">
      <div class="sidebar-header">
        <a href="#dashboard" class="brand" data-route="dashboard">
          <img src="assets/branding/mailops-mark.svg" alt="MailOps Logo" class="brand-mark" width="34" height="34" />
          <span class="brand-name">MailOps</span>
        </a>
        <button id="sidebar-toggle" class="icon-btn sidebar-toggle" type="button" title="Toggle sidebar" aria-label="Toggle sidebar">
          <span aria-hidden="true">&#9776;</span>
        </button>
      </div>

      <nav class="nav-menu">
        <a href="#dashboard" class="nav-item active" data-route="dashboard">
          <span class="nav-icon" data-icon="layout-dashboard"></span>
          <span class="nav-label">Dashboard</span>
        </a>
        <a href="#explorer" class="nav-item" data-route="explorer">
          <span class="nav-icon" data-icon="mail"></span>
          <span class="nav-label">Email Explorer</span>
        </a>
        <a href="#folders" class="nav-item" data-route="folders">
          <span class="nav-icon" data-icon="folder-tree"></span>
          <span class="nav-label">Folder Architect</span>
        </a>
        <a href="#classification" class="nav-item" data-route="classification">
          <span class="nav-icon" data-icon="tags"></span>
          <span class="nav-label">Classification Studio</span>
        </a>
        <a href="#migration" class="nav-item" data-route="migration">
          <span class="nav-icon" data-icon="arrow-left-right"></span>
          <span class="nav-label">Migration Center</span>
        </a>
        <a href="#settings" class="nav-item" data-route="settings">
          <span class="nav-icon" data-icon="settings"></span>
          <span class="nav-label">Settings</span>
        </a>
      </nav>

      <div class="sidebar-footer">
        <div id="sidebar-connection" class="connection-pill">
          <span class="status-dot status-dot--warning"></span>
          <div class="connection-meta">
            <span class="connection-title" id="sidebar-mode-label">Demo Mode</span>
            <span class="connection-sub" id="sidebar-ro-label">Read-Only Enforced</span>
          </div>
        </div>
      </div>
    </aside>

    <div class="workspace">
      <header class="topbar">
        <div class="topbar-left">
          <h1 id="view-title" class="view-title">Dashboard</h1>
          <span id="view-subtitle" class="view-subtitle">Operational Overview &amp; Mailbox Inventory</span>
        </div>
        <div class="topbar-right">
          <span id="mode-badge" class="badge badge--warning">Demo Mode &bull; Read-Only</span>
          <span id="health-badge" class="badge badge--neutral">Connecting...</span>
        </div>
      </header>

      <main id="view-container" class="view-container" tabindex="-1">
        <div class="loading-state">Loading MailOps workspace...</div>
      </main>
    </div>
  </div>

  <script type="module" src="js/app.js"></script>
</body>
</html>
'''

FILES["css/styles.css"] = r'''/* MailOps Visual System — Microsoft 365 Operations Console */

:root {
  --color-sidebar: #102746;
  --color-sidebar-hover: #193760;
  --color-sidebar-active: rgba(37, 99, 235, 0.28);
  --color-primary: #2563EB;
  --color-primary-hover: #1D4ED8;
  --color-accent: #38BDF8;
  --color-bg: #F4F7FB;
  --color-surface: #FFFFFF;
  --color-text-primary: #172B4D;
  --color-text-secondary: #64748B;
  --color-border: #DCE4EF;
  --color-success: #16845B;
  --color-success-bg: #E8F6F0;
  --color-warning: #D97706;
  --color-warning-bg: #FEF5E7;
  --color-danger: #DC4444;
  --color-danger-bg: #FDECEC;

  --sidebar-width: 248px;
  --sidebar-collapsed: 72px;
  --topbar-height: 64px;
  --radius-sm: 6px;
  --radius-md: 10px;
  --shadow-card: 0 1px 3px rgba(16, 39, 70, 0.06), 0 1px 2px rgba(16, 39, 70, 0.04);
  --font-sans: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, "Helvetica Neue", Arial, sans-serif;
  --font-mono: "Cascadia Code", Consolas, "Courier New", monospace;
}

*, *::before, *::after {
  box-sizing: border-box;
}

html, body {
  margin: 0;
  padding: 0;
  height: 100%;
  font-family: var(--font-sans);
  font-size: 14px;
  color: var(--color-text-primary);
  background: var(--color-bg);
  -webkit-font-smoothing: antialiased;
}

.app-shell {
  display: flex;
  min-height: 100vh;
}

.sidebar {
  width: var(--sidebar-width);
  background: var(--color-sidebar);
  color: #E2E8F0;
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
  transition: width 0.2s ease;
  position: sticky;
  top: 0;
  height: 100vh;
}

.app-shell.sidebar-collapsed .sidebar {
  width: var(--sidebar-collapsed);
}

.app-shell.sidebar-collapsed .brand-name,
.app-shell.sidebar-collapsed .nav-label,
.app-shell.sidebar-collapsed .connection-meta {
  display: none;
}

.sidebar-header {
  height: var(--topbar-height);
  padding: 0 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  text-decoration: none;
  color: #FFFFFF;
}

.brand-mark {
  border-radius: 8px;
  flex-shrink: 0;
}

.brand-name {
  font-size: 18px;
  font-weight: 700;
  letter-spacing: -0.01em;
}

.sidebar-toggle {
  background: transparent;
  border: 1px solid rgba(255, 255, 255, 0.16);
  color: #CBD5E1;
  border-radius: var(--radius-sm);
  width: 30px;
  height: 30px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.sidebar-toggle:hover {
  background: var(--color-sidebar-hover);
  color: #FFFFFF;
}

.nav-menu {
  padding: 14px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex: 1;
}

.nav-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border-radius: 8px;
  color: #CBD5E1;
  text-decoration: none;
  font-weight: 500;
  position: relative;
  transition: background 0.15s ease, color 0.15s ease;
}

.nav-item:hover {
  background: var(--color-sidebar-hover);
  color: #FFFFFF;
}

.nav-item.active {
  background: var(--color-sidebar-active);
  color: #FFFFFF;
}

.nav-item.active::before {
  content: "";
  position: absolute;
  left: 0;
  top: 7px;
  bottom: 7px;
  width: 3px;
  border-radius: 0 3px 3px 0;
  background: var(--color-accent);
}

.nav-icon {
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.nav-icon svg {
  width: 18px;
  height: 18px;
}

.sidebar-footer {
  padding: 14px 12px;
  border-top: 1px solid rgba(255, 255, 255, 0.08);
}

.connection-pill {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.06);
}

.connection-meta {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.connection-title {
  font-size: 12px;
  font-weight: 600;
  color: #FFFFFF;
}

.connection-sub {
  font-size: 11px;
  color: #94A3B8;
}

.status-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  flex-shrink: 0;
}

.status-dot--success { background: var(--color-success); }
.status-dot--warning { background: var(--color-warning); }
.status-dot--danger  { background: var(--color-danger); }

.badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  border: 1px solid transparent;
}

.badge--success { background: var(--color-success-bg); color: var(--color-success); }
.badge--warning { background: var(--color-warning-bg); color: var(--color-warning); }
.badge--danger  { background: var(--color-danger-bg);  color: var(--color-danger); }
.badge--neutral { background: #E2E8F0; color: var(--color-text-secondary); }

.workspace {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.topbar {
  height: var(--topbar-height);
  background: var(--color-surface);
  border-bottom: 1px solid var(--color-border);
  padding: 0 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  position: sticky;
  top: 0;
  z-index: 10;
}

.topbar-left {
  display: flex;
  align-items: baseline;
  gap: 12px;
  min-width: 0;
}

.view-title {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--color-text-primary);
}

.view-subtitle {
  font-size: 13px;
  color: var(--color-text-secondary);
}

.topbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.view-container {
  padding: 24px;
  flex: 1;
}

.grid-4 {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 16px;
  margin-bottom: 20px;
}

.grid-2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
  margin-bottom: 20px;
}

.card {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-card);
  padding: 18px 20px;
}

.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.card-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.kpi-label {
  font-size: 12px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  color: var(--color-text-secondary);
}

.kpi-value {
  font-size: 26px;
  font-weight: 700;
  margin: 6px 0 4px;
  color: var(--color-text-primary);
}

.kpi-meta {
  font-size: 12px;
  color: var(--color-text-secondary);
}

.btn {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--color-border);
  background: var(--color-surface);
  color: var(--color-text-primary);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.btn:hover { background: #F8FAFC; }
.btn--primary {
  background: var(--color-primary);
  border-color: var(--color-primary);
  color: #FFFFFF;
}
.btn--primary:hover { background: var(--color-primary-hover); }
.btn--danger {
  color: var(--color-danger);
  border-color: #F5C2C2;
}
.btn--danger:hover { background: var(--color-danger-bg); }

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.data-table th,
.data-table td {
  text-align: left;
  padding: 9px 10px;
  border-bottom: 1px solid var(--color-border);
}

.data-table th {
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--color-text-secondary);
  background: #F8FAFC;
}

.mono {
  font-family: var(--font-mono);
  font-size: 12px;
}

.phase-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  background: #EFF6FF;
  border: 1px solid #BFDBFE;
  border-radius: var(--radius-md);
  padding: 14px 18px;
  margin-bottom: 20px;
}

.loading-state {
  padding: 40px;
  text-align: center;
  color: var(--color-text-secondary);
}

@media (max-width: 1100px) {
  .grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .grid-2 { grid-template-columns: 1fr; }
}
'''

FILES["js/api.js"] = r'''/**
 * MailOps Frontend API Client.
 * Centralizes all communication with the local Python backend (/api/v1/*).
 */

const API_BASE = "/api/v1";

async function request(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });

  const payload = await response.json().catch(() => ({
    ok: false,
    error: { code: "INVALID_JSON", message: `HTTP ${response.status}` },
  }));

  if (!response.ok || !payload.ok) {
    const msg = payload?.error?.message || `Request failed (${response.status})`;
    throw new Error(msg);
  }
  return payload.data;
}

export const api = {
  getHealth: () => request("/health"),
  getStatus: () => request("/status"),
  getSettings: () => request("/settings"),
  seedDemo: (messageCount = 500) =>
    request("/demo/seed", {
      method: "POST",
      body: JSON.stringify({ message_count: messageCount }),
    }),
  resetDemo: () =>
    request("/demo/reset", {
      method: "POST",
      body: JSON.stringify({}),
    }),
};
'''

FILES["js/navigation.js"] = r'''/**
 * MailOps Client-Side Router, Sidebar Controller & Inline SVG Icon Loader.
 * Loads supplied currentColor SVGs from assets/icons/ so CSS controls icon tinting.
 */

const iconCache = new Map();

export async function loadIcons(root = document) {
  const placeholders = root.querySelectorAll("[data-icon]");
  await Promise.all(
    Array.from(placeholders).map(async (el) => {
      const name = el.getAttribute("data-icon");
      if (!name) return;
      if (!iconCache.has(name)) {
        try {
          const resp = await fetch(`assets/icons/${name}.svg`);
          iconCache.set(name, resp.ok ? await resp.text() : "");
        } catch {
          iconCache.set(name, "");
        }
      }
      const svg = iconCache.get(name);
      if (svg) el.innerHTML = svg;
    })
  );
}

export function createRouter(routes, containerEl, titleEl, subtitleEl) {
  let currentRoute = null;

  async function navigate(routeKey) {
    const key = routes[routeKey] ? routeKey : "dashboard";
    if (window.location.hash !== `#${key}`) {
      window.location.hash = `#${key}`;
    }

    currentRoute = key;
    const route = routes[key];

    titleEl.textContent = route.title;
    subtitleEl.textContent = route.subtitle;

    document.querySelectorAll(".nav-item").forEach((link) => {
      link.classList.toggle("active", link.dataset.route === key);
    });

    containerEl.innerHTML = `<div class="loading-state">Loading ${route.title}...</div>`;
    try {
      await route.render(containerEl);
      await loadIcons(containerEl);
    } catch (err) {
      containerEl.innerHTML = `
        <div class="card">
          <h2 class="card-title">Unable to load ${route.title}</h2>
          <p class="kpi-meta">${err.message}</p>
        </div>
      `;
    }
  }

  window.addEventListener("hashchange", () => {
    const hashKey = window.location.hash.replace(/^#/, "") || "dashboard";
    if (hashKey !== currentRoute) navigate(hashKey);
  });

  document.querySelectorAll("[data-route]").forEach((el) => {
    el.addEventListener("click", (ev) => {
      ev.preventDefault();
      navigate(el.dataset.route);
    });
  });

  return { navigate };
}

export function initSidebarToggle() {
  const shell = document.getElementById("app-shell");
  const toggleBtn = document.getElementById("sidebar-toggle");
  const saved = localStorage.getItem("mailops.sidebarCollapsed") === "true";
  if (saved) shell.classList.add("sidebar-collapsed");

  toggleBtn?.addEventListener("click", () => {
    shell.classList.toggle("sidebar-collapsed");
    localStorage.setItem(
      "mailops.sidebarCollapsed",
      String(shell.classList.contains("sidebar-collapsed"))
    );
  });
}
'''

FILES["js/app.js"] = r'''/**
 * MailOps Application Bootstrap (Phase 1).
 */

import { api } from "./api.js";
import { createRouter, initSidebarToggle, loadIcons } from "./navigation.js";
import { renderDashboard } from "./dashboard.js";
import { renderExplorer } from "./explorer.js";
import { renderFolders } from "./folders.js";
import { renderClassification } from "./classification.js";
import { renderMigration } from "./migration.js";
import { renderSettings } from "./settings.js";

const ROUTES = {
  dashboard: {
    title: "Dashboard",
    subtitle: "Operational Overview & Mailbox Inventory",
    render: renderDashboard,
  },
  explorer: {
    title: "Email Explorer",
    subtitle: "Searchable & Filterable Mailbox Inventory",
    render: renderExplorer,
  },
  folders: {
    title: "Folder Architect",
    subtitle: "Proposed Shared Mailbox Hierarchy",
    render: renderFolders,
  },
  classification: {
    title: "Classification Studio",
    subtitle: "Rules, Confidence Review & Work AI Handoff",
    render: renderClassification,
  },
  migration: {
    title: "Migration Center",
    subtitle: "Approved Batches, Dry-Run & Verification",
    render: renderMigration,
  },
  settings: {
    title: "Settings",
    subtitle: "Mailbox Configuration, Database & Safety Controls",
    render: renderSettings,
  },
};

async function updateHealthBadges() {
  const healthBadge = document.getElementById("health-badge");
  const modeBadge = document.getElementById("mode-badge");
  const sidebarMode = document.getElementById("sidebar-mode-label");
  const sidebarRo = document.getElementById("sidebar-ro-label");

  try {
    const health = await api.getHealth();
    healthBadge.className = "badge badge--success";
    healthBadge.textContent = `Backend Online • Python ${health.python_version}`;

    const modeText = health.operating_mode === "demo" ? "Demo Mode" : "Live Tenant";
    const roText = health.read_only_enforced ? "Read-Only" : "Write Enabled";
    modeBadge.className = health.operating_mode === "demo" ? "badge badge--warning" : "badge badge--success";
    modeBadge.textContent = `${modeText} • ${roText}`;
    sidebarMode.textContent = modeText;
    sidebarRo.textContent = health.read_only_enforced ? "Read-Only Enforced" : "Write Authorized";
  } catch {
    healthBadge.className = "badge badge--danger";
    healthBadge.textContent = "Backend Unreachable";
  }
}

async function init() {
  initSidebarToggle();
  await loadIcons(document);
  await updateHealthBadges();

  const router = createRouter(
    ROUTES,
    document.getElementById("view-container"),
    document.getElementById("view-title"),
    document.getElementById("view-subtitle")
  );

  const initialRoute = window.location.hash.replace(/^#/, "") || "dashboard";
  await router.navigate(initialRoute);
}

document.addEventListener("DOMContentLoaded", init);
'''

FILES["js/dashboard.js"] = r'''/**
 * Dashboard Module (Phase 1-2 Live SQLite Verification View; expanded in Phase 3).
 * Every metric shown is queried directly from SQLite via /api/v1/status.
 */

import { api } from "./api.js";

function fmtDate(iso) {
  return iso ? iso.slice(0, 10) : "—";
}

export async function renderDashboard(container) {
  const status = await api.getStatus();
  const c = status.counts;
  const breakdown = status.message_status_breakdown || {};

  const mailboxRows = status.mailboxes
    .map(
      (m) => `
      <tr>
        <td><strong>${m.role.toUpperCase()}</strong></td>
        <td>${m.display_name}</td>
        <td class="mono">${m.email_address}</td>
        <td><span class="badge badge--warning">${m.connection_status}</span></td>
        <td>${m.is_read_only ? "Read-Only" : "Read/Write"}</td>
      </tr>`
    )
    .join("");

  const auditRows = status.recent_audit
    .map(
      (ev) => `
      <tr>
        <td class="mono">${ev.event_time}</td>
        <td>${ev.category}</td>
        <td>${ev.action}</td>
        <td><span class="badge badge--neutral">${ev.severity}</span></td>
      </tr>`
    )
    .join("");

  container.innerHTML = `
    <div class="phase-banner">
      <div>
        <strong>Phase 1 &amp; Phase 2 Active:</strong>
        Application shell, local Python API, normalized SQLite schema (v${status.schema_version}), and demo dataset are operational.
      </div>
      <div style="display:flex; gap:8px;">
        <button id="btn-seed-500" class="btn btn--primary" type="button">Reseed 500 Demo Messages</button>
        <button id="btn-seed-5000" class="btn" type="button">Load-Test 5,000 Messages</button>
      </div>
    </div>

    <div class="grid-4">
      <div class="card">
        <div class="kpi-label">Indexed Messages</div>
        <div class="kpi-value">${c.messages.toLocaleString()}</div>
        <div class="kpi-meta">${fmtDate(status.date_range.earliest)} &rarr; ${fmtDate(status.date_range.latest)}</div>
      </div>
      <div class="card">
        <div class="kpi-label">Folders &amp; Senders</div>
        <div class="kpi-value">${c.folders.toLocaleString()}</div>
        <div class="kpi-meta">${status.unique_senders.toLocaleString()} unique senders &bull; ${c.conversations.toLocaleString()} threads</div>
      </div>
      <div class="card">
        <div class="kpi-label">Classified / Review</div>
        <div class="kpi-value">${c.classifications.toLocaleString()}</div>
        <div class="kpi-meta">${(breakdown.awaiting_review || 0).toLocaleString()} awaiting review &bull; ${(breakdown.approved || 0).toLocaleString()} approved</div>
      </div>
      <div class="card">
        <div class="kpi-label">Migrated / Failed</div>
        <div class="kpi-value">${(breakdown.migrated || 0).toLocaleString()}</div>
        <div class="kpi-meta">${(breakdown.failed || 0).toLocaleString()} failed operations</div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Configured Mailboxes</h2>
        </div>
        <table class="data-table">
          <thead>
            <tr><th>Role</th><th>Display Name</th><th>Address</th><th>Status</th><th>Mode</th></tr>
          </thead>
          <tbody>${mailboxRows || '<tr><td colspan="5">No mailboxes configured.</td></tr>'}</tbody>
        </table>
      </div>

      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Recent Audit Events</h2>
        </div>
        <table class="data-table">
          <thead>
            <tr><th>Timestamp (UTC)</th><th>Category</th><th>Action</th><th>Severity</th></tr>
          </thead>
          <tbody>${auditRows || '<tr><td colspan="4">No audit events recorded.</td></tr>'}</tbody>
        </table>
      </div>
    </div>
  `;

  container.querySelector("#btn-seed-500")?.addEventListener("click", async () => {
    await api.seedDemo(500);
    await renderDashboard(container);
  });

  container.querySelector("#btn-seed-5000")?.addEventListener("click", async () => {
    await api.seedDemo(5000);
    await renderDashboard(container);
  });
}
'''

FILES["js/explorer.js"] = r'''/** Email Explorer Module — Full paginated search & filter UI scheduled for Phase 3. */
export async function renderExplorer(container) {
  container.innerHTML = `
    <div class="card">
      <h2 class="card-title">Email Explorer (Scheduled for Phase 3)</h2>
      <p class="kpi-meta">
        Server-side paginated inventory, multi-facet filtering, sorting, and bulk selection
        for 50,000+ indexed messages will be implemented in Phase 3.
      </p>
    </div>
  `;
}
'''

FILES["js/folders.js"] = r'''/** Folder Architect Module — Scheduled for Phase 4. */
export async function renderFolders(container) {
  container.innerHTML = `
    <div class="card">
      <h2 class="card-title">Folder Architect (Scheduled for Phase 4)</h2>
      <p class="kpi-meta">
        Nested proposed folder tree creation, renaming, hierarchy rearrangement, classification mapping,
        and JSON structure export will be implemented in Phase 4.
      </p>
    </div>
  `;
}
'''

FILES["js/classification.js"] = r'''/** Classification Studio Module — Scheduled for Phases 5 & 6. */
export async function renderClassification(container) {
  container.innerHTML = `
    <div class="card">
      <h2 class="card-title">Classification Studio (Scheduled for Phases 5 &amp; 6)</h2>
      <p class="kpi-meta">
        Rule-based analysis, confidence scoring, manual overrides, bulk approval, and
        sanitized Work AI JSON export/import workflows will be implemented in Phases 5 and 6.
      </p>
    </div>
  `;
}
'''

FILES["js/migration.js"] = r'''/** Migration Center Module — Scheduled for Phases 10-12. */
export async function renderMigration(container) {
  container.innerHTML = `
    <div class="card">
      <h2 class="card-title">Migration Center (Scheduled for Phases 10&ndash;12)</h2>
      <p class="kpi-meta">
        Approved batch management, dry-run validation, checkpoint recovery, cross-mailbox transfer,
        and post-migration verification will be built after Graph authorization is verified in Phases 7&ndash;9.
      </p>
    </div>
  `;
}
'''

FILES["js/settings.js"] = r'''/** Settings Module — Displays non-secret runtime config & demo database controls. */
import { api } from "./api.js";

export async function renderSettings(container) {
  const [cfg, status] = await Promise.all([api.getSettings(), api.getStatus()]);
  container.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h2 class="card-title">Runtime Configuration (Non-Secret)</h2></div>
        <table class="data-table">
          <tbody>
            <tr><th>Operating Mode</th><td>${cfg.mode.operating_mode}</td></tr>
            <tr><th>Read-Only Enforced</th><td>${cfg.mode.read_only_enforced ? "Yes" : "No"}</td></tr>
            <tr><th>SQLite Database</th><td class="mono">${status.database_path}</td></tr>
            <tr><th>Graph Page Size</th><td>${cfg.processing.graph_page_size}</td></tr>
            <tr><th>Migration Batch Size</th><td>${cfg.processing.migration_batch_size}</td></tr>
            <tr><th>Log File</th><td class="mono">${cfg.logging.file}</td></tr>
          </tbody>
        </table>
      </div>
      <div class="card">
        <div class="card-header"><h2 class="card-title">Demonstration Database Controls</h2></div>
        <p class="kpi-meta">
          Manage the local SQLite demonstration dataset. No Microsoft 365 credentials or tokens
          are stored in configuration files or frontend code.
        </p>
        <div style="display:flex; gap:10px; margin-top:16px;">
          <button id="settings-seed" class="btn btn--primary" type="button">Seed 500 Messages</button>
          <button id="settings-reset" class="btn btn--danger" type="button">Reset Demo Data</button>
        </div>
      </div>
    </div>
  `;

  container.querySelector("#settings-seed")?.addEventListener("click", async () => {
    await api.seedDemo(500);
    await renderSettings(container);
  });
  container.querySelector("#settings-reset")?.addEventListener("click", async () => {
    await api.resetDemo();
    await renderSettings(container);
  });
}
'''

FILES["README.md"] = r'''# MailOps — Microsoft 365 Email Classification, Organization & Migration Workbench

Locally hosted, modular workbench built with **HTML5, CSS3, Vanilla JavaScript (ES Modules), Portable Python, and SQLite**.

## Quick Start (Portable Embeddable Python on Windows)
1. Copy the supplied visual assets into:
   - `assets/branding/mailops-mark.svg` and `mailops-mark.png`
   - `assets/icons/*.svg` (all 10 supplied icons)
2. Double-click `start_mailops.bat` or run:

    & "C:\Users\James.R.Moore\OneDrive - USTSA\Desktop\Dev\python-3.14.10-embed-amd64\python.exe" run_mailops.py

3. Open `http://127.0.0.1:8080` in your browser.
'''


def main() -> None:
    print(f"Setting up MailOps Phase 1 & 2 in: {BASE_DIR}\n")

    for rel_dir in DIRECTORIES:
        target_dir = BASE_DIR / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)

    for rel_path, content in FILES.items():
        target_file = BASE_DIR / rel_path
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text(content, encoding="utf-8")
        print(f"  [OK] {rel_path}")

    print(f"\nCreated {len(FILES)} files across {len(DIRECTORIES)} directories.")
    print("Next steps:")
    print("  1. Copy mailops-mark.svg / mailops-mark.png into assets/branding/")
    print("  2. Copy the 10 SVG icons into assets/icons/")
    print("  3. Double-click start_mailops.bat (or run run_mailops.py) and open http://127.0.0.1:8080")


if __name__ == "__main__":
    main()
