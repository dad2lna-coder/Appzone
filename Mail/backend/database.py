"""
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
PRAGMA journal_mode=DELETE;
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
        if (__import__('pathlib').Path(__file__).resolve().parent.parent / 'data' / '.live_mode').exists():  # data/.live_mode
            return {
                "ok": False,
                "seeded": False,
                "reason": "live_mode",
                "message": "Live mode is on. Demo mail was not loaded.",
            }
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
