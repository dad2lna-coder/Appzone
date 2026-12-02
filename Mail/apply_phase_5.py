"""
MailOps Phase 5 Updater Script — Classification Studio.
Adds multi-signal heuristic analysis, classification rules management,
confidence scoring & rationale, review/unclassified queues, manual overrides,
and explicit bulk approval workflows.

Run from: C:\\Users\\James.R.Moore\\OneDrive - USTSA\\Desktop\\Dev\\Mail
"""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
FILES: dict[str, str] = {}

FILES["backend/classifier.py"] = r'''"""
MailOps Classification Studio Engine (Phase 5).
Analyzes indexed messages using sender patterns, recipient patterns,
subject keywords/similarity, conversation grouping, date windows,
existing source folders, and optional body content when authorized.

Safety rule: Never automatically marks messages as approved for migration.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from backend.database import Database, utc_now
from backend.folder_manager import _ensure_mapping_table

LOW_CONFIDENCE_THRESHOLD = 0.70

DEFAULT_RULES: list[dict[str, Any]] = [
    {
        "name": "Security, Compliance & Audits",
        "priority": 10,
        "target_category": "Compliance & Audit",
        "conditions": {
            "sender_patterns": ["security@", "audit@", "compliance@", "infosec"],
            "recipient_patterns": ["compliance@", "audit@"],
            "subject_keywords": ["audit", "compliance", "policy", "retention", "security", "access review", "hold"],
            "source_folders": ["Compliance", "Security", "Legal"],
            "include_body": True,
        },
    },
    {
        "name": "Finance, Invoices & Procurement",
        "priority": 20,
        "target_category": "Finance & Procurement",
        "conditions": {
            "sender_patterns": ["billing@", "finance@", "ap@", "invoices@", "procurement@"],
            "recipient_patterns": ["finance@", "accounting@"],
            "subject_keywords": ["invoice", "po #", "purchase order", "budget", "expense", "reimbursement", "quote"],
            "source_folders": ["Finance", "Invoices", "Procurement"],
            "include_body": True,
        },
    },
    {
        "name": "IT Operations & Incidents",
        "priority": 30,
        "target_category": "IT & Operations",
        "conditions": {
            "sender_patterns": ["servicedesk@", "it@", "ops@", "noreply@monitor", "alerts@"],
            "recipient_patterns": ["it-ops@", "helpdesk@"],
            "subject_keywords": ["incident", "outage", "ticket", "maintenance", "deployment", "server", "alert"],
            "source_folders": ["IT", "Operations", "Alerts"],
            "include_body": False,
        },
    },
    {
        "name": "Vendor & Contract Management",
        "priority": 40,
        "target_category": "Vendor Management",
        "conditions": {
            "sender_patterns": ["vendor", "partner", "accountexec", "renewals@"],
            "recipient_patterns": ["contracts@", "vendors@"],
            "subject_keywords": ["contract", "renewal", "sow", "msa", "agreement", "vendor", "sla"],
            "source_folders": ["Vendors", "Contracts"],
            "include_body": True,
        },
    },
    {
        "name": "HR, Staffing & Onboarding",
        "priority": 50,
        "target_category": "HR & Staffing",
        "conditions": {
            "sender_patterns": ["hr@", "people@", "recruiting@", "payroll@"],
            "recipient_patterns": ["hr@"],
            "subject_keywords": ["onboarding", "benefits", "pto", "timecard", "interview", "training", "personnel"],
            "source_folders": ["HR", "Personnel"],
            "include_body": False,
        },
    },
    {
        "name": "Project & Program Updates",
        "priority": 60,
        "target_category": "Project Operations",
        "conditions": {
            "sender_patterns": ["pmo@", "projects@"],
            "recipient_patterns": ["project-team@"],
            "subject_keywords": ["status report", "milestone", "roadmap", "kickoff", "sprint", "deliverable", "agenda"],
            "source_folders": ["Projects", "PMO"],
            "include_body": False,
        },
    },
]

RULES_DDL = """
CREATE TABLE IF NOT EXISTS classification_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    is_enabled INTEGER NOT NULL DEFAULT 1,
    target_category TEXT NOT NULL,
    target_folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL,
    conditions_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cr_priority ON classification_rules(priority, is_enabled);
"""


def _ensure_studio_schema(conn: sqlite3.Connection) -> None:
    """Safely ensure Phase 5 columns and rules table exist on existing SQLite DBs."""
    _ensure_mapping_table(conn)

    # Ensure classifications table has all Phase 5 review/rationale columns
    cls_cols = {r["name"] for r in conn.execute("PRAGMA table_info(classifications)").fetchall()}
    additions = [
        ("rationale", "TEXT DEFAULT ''"),
        ("review_status", "TEXT DEFAULT 'pending_review'"),
        ("source", "TEXT DEFAULT 'heuristic'"),
        ("suggested_folder_id", "INTEGER"),
        ("reviewed_at", "TEXT"),
        ("updated_at", "TEXT"),
    ]
    for col_name, col_def in additions:
        if col_name not in cls_cols:
            conn.execute(f"ALTER TABLE classifications ADD COLUMN {col_name} {col_def}")

    # Normalize any legacy NULL review_status values
    conn.execute(
        """
        UPDATE classifications
        SET review_status = CASE
            WHEN confidence < ? THEN 'needs_review'
            ELSE 'pending_review'
        END
        WHERE review_status IS NULL OR TRIM(review_status) = ''
        """,
        (LOW_CONFIDENCE_THRESHOLD,),
    )

    # Ensure classification_rules matches Phase 5 schema
    rule_cols = {r["name"] for r in conn.execute("PRAGMA table_info(classification_rules)").fetchall()}
    if not rule_cols:
        conn.executescript(RULES_DDL)
    elif "conditions_json" not in rule_cols:
        existing_count = int(conn.execute("SELECT COUNT(*) AS c FROM classification_rules").fetchone()["c"])
        if existing_count == 0:
            conn.execute("DROP TABLE classification_rules")
            conn.executescript(RULES_DDL)
        else:
            for col_name, col_def in [
                ("name", "TEXT DEFAULT 'Migrated Rule'"),
                ("priority", "INTEGER DEFAULT 100"),
                ("is_enabled", "INTEGER DEFAULT 1"),
                ("target_category", "TEXT DEFAULT 'General'"),
                ("target_folder_id", "INTEGER"),
                ("conditions_json", "TEXT DEFAULT '{}'"),
                ("updated_at", "TEXT"),
            ]:
                if col_name not in rule_cols:
                    conn.execute(f"ALTER TABLE classification_rules ADD COLUMN {col_name} {col_def}")

    # Seed starter operational rules once if table is empty
    rule_count = int(conn.execute("SELECT COUNT(*) AS c FROM classification_rules").fetchone()["c"])
    if rule_count == 0:
        now = utc_now()
        folder_map = {
            r["category"]: int(r["folder_id"])
            for r in conn.execute("SELECT category, folder_id FROM folder_category_mappings").fetchall()
        }
        for rule in DEFAULT_RULES:
            conn.execute(
                """
                INSERT INTO classification_rules (
                    name, priority, is_enabled, target_category,
                    target_folder_id, conditions_json, created_at, updated_at
                ) VALUES (?, ?, 1, ?, ?, ?, ?, ?)
                """,
                (
                    rule["name"],
                    rule["priority"],
                    rule["target_category"],
                    folder_map.get(rule["target_category"]),
                    json.dumps(rule["conditions"]),
                    now,
                    now,
                ),
            )


def _split_csv(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        return [p.strip() for p in value.split(",") if p.strip()]
    return []


def get_classification_summary(db: Database) -> dict[str, Any]:
    """Return high-level metrics for Classification Studio KPIs and filters."""
    with db.connect() as conn:
        _ensure_studio_schema(conn)

        total_messages = int(conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"])
        classified = int(conn.execute("SELECT COUNT(*) AS c FROM classifications").fetchone()["c"])
        unclassified = max(0, total_messages - classified)

        status_rows = conn.execute(
            "SELECT review_status, COUNT(*) AS c FROM classifications GROUP BY review_status"
        ).fetchall()
        status_counts = {r["review_status"]: int(r["c"]) for r in status_rows}

        low_confidence = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM classifications WHERE confidence < ?",
                (LOW_CONFIDENCE_THRESHOLD,),
            ).fetchone()["c"]
        )
        approved_for_migration = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM messages WHERE migration_status = 'approved'"
            ).fetchone()["c"]
        )
        active_rules = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM classification_rules WHERE is_enabled = 1"
            ).fetchone()["c"]
        )
        total_rules = int(
            conn.execute("SELECT COUNT(*) AS c FROM classification_rules").fetchone()["c"]
        )

        categories = [
            r["category"]
            for r in conn.execute(
                """
                SELECT category FROM (
                    SELECT DISTINCT category FROM classifications
                    UNION
                    SELECT DISTINCT target_category AS category FROM classification_rules
                    UNION
                    SELECT DISTINCT category FROM folder_category_mappings
                ) ORDER BY category ASC
                """
            ).fetchall()
            if r["category"]
        ]

        proposed_folders = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, display_name, full_path, is_approved
                FROM folders
                WHERE folder_type = 'proposed'
                ORDER BY full_path ASC
                """
            ).fetchall()
        ]

        return {
            "total_messages": total_messages,
            "classified_messages": classified,
            "unclassified_messages": unclassified,
            "pending_review": status_counts.get("pending_review", 0) + status_counts.get("needs_review", 0),
            "low_confidence_count": low_confidence,
            "approved_classifications": status_counts.get("approved", 0) + status_counts.get("overridden", 0),
            "approved_for_migration": approved_for_migration,
            "active_rules": active_rules,
            "total_rules": total_rules,
            "low_confidence_threshold": LOW_CONFIDENCE_THRESHOLD,
            "categories": categories,
            "proposed_folders": proposed_folders,
        }


def list_rules(db: Database) -> list[dict[str, Any]]:
    """Return all classification rules ordered by priority."""
    with db.connect() as conn:
        _ensure_studio_schema(conn)
        rows = conn.execute(
            """
            SELECT
                r.id, r.name, r.priority, r.is_enabled, r.target_category,
                r.target_folder_id, r.conditions_json, r.created_at, r.updated_at,
                f.full_path AS target_folder_path
            FROM classification_rules r
            LEFT JOIN folders f ON f.id = r.target_folder_id
            ORDER BY r.priority ASC, r.id ASC
            """
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["is_enabled"] = bool(item["is_enabled"])
            try:
                item["conditions"] = json.loads(item["conditions_json"] or "{}")
            except json.JSONDecodeError:
                item["conditions"] = {}
            out.append(item)
        return out


def create_rule(db: Database, payload: dict[str, Any]) -> dict[str, Any]:
    """Create a new classification rule."""
    name = " ".join(str(payload.get("name", "")).strip().split())
    target_category = " ".join(str(payload.get("target_category", "")).strip().split())
    if not name:
        raise ValueError("Rule name is required.")
    if not target_category:
        raise ValueError("Target classification category is required.")

    priority = max(1, min(int(payload.get("priority", 50)), 999))
    raw_fid = payload.get("target_folder_id")
    target_folder_id = int(raw_fid) if raw_fid not in (None, "") else None

    conditions = {
        "sender_patterns": _split_csv(payload.get("sender_patterns")),
        "recipient_patterns": _split_csv(payload.get("recipient_patterns")),
        "subject_keywords": _split_csv(payload.get("subject_keywords")),
        "source_folders": _split_csv(payload.get("source_folders")),
        "date_from": str(payload.get("date_from") or "").strip(),
        "date_to": str(payload.get("date_to") or "").strip(),
        "include_body": bool(payload.get("include_body", False)),
    }

    has_signal = any(
        [
            conditions["sender_patterns"],
            conditions["recipient_patterns"],
            conditions["subject_keywords"],
            conditions["source_folders"],
            conditions["date_from"],
            conditions["date_to"],
        ]
    )
    if not has_signal:
        raise ValueError("Provide at least one matching signal (sender, recipient, keyword, folder, or date range).")

    now = utc_now()
    with db.connect() as conn:
        _ensure_studio_schema(conn)
        cur = conn.execute(
            """
            INSERT INTO classification_rules (
                name, priority, is_enabled, target_category,
                target_folder_id, conditions_json, created_at, updated_at
            ) VALUES (?, ?, 1, ?, ?, ?, ?, ?)
            """,
            (name, priority, target_category, target_folder_id, json.dumps(conditions), now, now),
        )
        new_id = int(cur.lastrowid)
        db.log_audit(
            conn,
            category="classification",
            action="create_rule",
            entity_type="classification_rule",
            entity_id=str(new_id),
            details={"name": name, "target_category": target_category, "priority": priority},
        )
        return {"id": new_id, "name": name, "target_category": target_category}


def toggle_rule(db: Database, rule_id: int, is_enabled: bool) -> dict[str, Any]:
    with db.connect() as conn:
        _ensure_studio_schema(conn)
        cur = conn.execute(
            "UPDATE classification_rules SET is_enabled = ?, updated_at = ? WHERE id = ?",
            (1 if is_enabled else 0, utc_now(), rule_id),
        )
        if cur.rowcount == 0:
            raise ValueError("Classification rule not found.")
        db.log_audit(
            conn,
            category="classification",
            action="toggle_rule",
            entity_type="classification_rule",
            entity_id=str(rule_id),
            details={"is_enabled": is_enabled},
        )
        return {"id": rule_id, "is_enabled": is_enabled}


def delete_rule(db: Database, rule_id: int) -> dict[str, Any]:
    with db.connect() as conn:
        _ensure_studio_schema(conn)
        cur = conn.execute("DELETE FROM classification_rules WHERE id = ?", (rule_id,))
        if cur.rowcount == 0:
            raise ValueError("Classification rule not found.")
        db.log_audit(
            conn,
            category="classification",
            action="delete_rule",
            entity_type="classification_rule",
            entity_id=str(rule_id),
            details={},
        )
        return {"deleted_rule_id": rule_id}


def _evaluate_message_against_rules(
    msg: dict[str, Any],
    recipients_text: str,
    rules: list[dict[str, Any]],
    conv_majority: dict[str, tuple[str, int | None, int]],
    folder_map: dict[str, int],
    allow_body: bool,
) -> dict[str, Any] | None:
    """Score a message across rules + conversation grouping; return best suggestion or None."""
    sender_blob = f"{msg.get('sender_name') or ''} {msg.get('sender_address') or ''}".lower()
    subject_lower = (msg.get("subject") or "").lower()
    source_folder_lower = (msg.get("source_folder_name") or "").lower()
    body_lower = (msg.get("body_preview") or "").lower() if allow_body else ""
    received_date = (msg.get("received_datetime") or "")[:10]

    best: dict[str, Any] | None = None

    for rule in rules:
        cond = rule["conditions"]
        score = 0.0
        reasons: list[str] = []

        # Date window filter (if specified, message must fall within it)
        d_from = (cond.get("date_from") or "").strip()
        d_to = (cond.get("date_to") or "").strip()
        if d_from and received_date and received_date < d_from:
            continue
        if d_to and received_date and received_date > d_to:
            continue
        if d_from or d_to:
            score += 0.15
            reasons.append(f"date within [{d_from or '*'}..{d_to or '*'}]")

        # Sender pattern match
        s_hits = [p for p in cond.get("sender_patterns", []) if p.lower() in sender_blob]
        if s_hits:
            score += 0.35
            reasons.append(f"sender pattern ({', '.join(s_hits[:2])})")

        # Recipient pattern match
        r_hits = [p for p in cond.get("recipient_patterns", []) if p.lower() in recipients_text]
        if r_hits:
            score += 0.25
            reasons.append(f"recipient pattern ({', '.join(r_hits[:2])})")

        # Subject keywords / similarity
        kw_hits = [kw for kw in cond.get("subject_keywords", []) if kw.lower() in subject_lower]
        if kw_hits:
            score += min(0.45, 0.28 + 0.08 * (len(kw_hits) - 1))
            reasons.append(f"subject keywords ({', '.join(kw_hits[:3])})")

        # Existing source folder location
        f_hits = [sf for sf in cond.get("source_folders", []) if sf.lower() in source_folder_lower]
        if f_hits:
            score += 0.25
            reasons.append(f"source folder ({f_hits[0]})")

        # Body content (only when both rule and user run authorize body inspection)
        if allow_body and cond.get("include_body") and body_lower:
            body_hits = [kw for kw in cond.get("subject_keywords", []) if kw.lower() in body_lower]
            if body_hits:
                score += 0.18
                reasons.append(f"body keywords ({', '.join(body_hits[:2])})")

        if score <= 0:
            continue

        # Conversation grouping boost if sibling messages share this category
        conv_id = msg.get("conversation_id")
        if conv_id and conv_id in conv_majority:
            conv_cat, _, conv_cnt = conv_majority[conv_id]
            if conv_cat == rule["target_category"]:
                score += 0.15
                reasons.append(f"conversation thread consensus ({conv_cnt} sibling msg(s))")

        confidence = round(min(0.98, max(0.35, score)), 2)
        suggested_folder_id = rule["target_folder_id"] or folder_map.get(rule["target_category"])

        candidate = {
            "category": rule["target_category"],
            "confidence": confidence,
            "suggested_folder_id": suggested_folder_id,
            "rationale": f"Rule '{rule['name']}': " + "; ".join(reasons) + ".",
            "priority": rule["priority"],
        }
        if best is None or (candidate["confidence"], -candidate["priority"]) > (
            best["confidence"],
            -best["priority"],
        ):
            best = candidate

    # Fallback: conversation grouping alone if no rule matched
    if best is None:
        conv_id = msg.get("conversation_id")
        if conv_id and conv_id in conv_majority:
            conv_cat, conv_folder_id, conv_cnt = conv_majority[conv_id]
            best = {
                "category": conv_cat,
                "confidence": 0.62,
                "suggested_folder_id": conv_folder_id or folder_map.get(conv_cat),
                "rationale": f"Conversation grouping: {conv_cnt} related message(s) in this thread are classified as '{conv_cat}'. Requires human review.",
                "priority": 999,
            }

    return best


def run_classification_analysis(
    db: Database,
    scope: str = "unclassified",
    allow_body: bool = False,
) -> dict[str, Any]:
    """
    Run multi-signal classification analysis.
    scope: 'unclassified' (default) | 'pending' (unclassified + pending/needs_review).
    Never overwrites approved/overridden classifications or migrated messages.
    Never automatically approves messages for migration.
    """
    if scope not in ("unclassified", "pending"):
        raise ValueError("scope must be 'unclassified' or 'pending'.")

    now = utc_now()
    with db.connect() as conn:
        _ensure_studio_schema(conn)
        rules = [r for r in list_rules(db) if r["is_enabled"]]
        if not rules:
            raise ValueError("No enabled classification rules exist. Enable or create a rule first.")

        folder_map = {
            r["category"]: int(r["folder_id"])
            for r in conn.execute("SELECT category, folder_id FROM folder_category_mappings").fetchall()
        }

        # Build conversation consensus lookup from already-classified messages
        conv_rows = conn.execute(
            """
            SELECT m.conversation_id, c.category, m.proposed_folder_id, COUNT(*) AS cnt
            FROM messages m
            JOIN classifications c ON c.message_id = m.id
            WHERE m.conversation_id IS NOT NULL AND TRIM(m.conversation_id) != ''
            GROUP BY m.conversation_id, c.category
            ORDER BY m.conversation_id, cnt DESC
            """
        ).fetchall()
        conv_majority: dict[str, tuple[str, int | None, int]] = {}
        for cr in conv_rows:
            cid = cr["conversation_id"]
            if cid not in conv_majority:
                fid = int(cr["proposed_folder_id"]) if cr["proposed_folder_id"] is not None else None
                conv_majority[cid] = (cr["category"], fid, int(cr["cnt"]))

        if scope == "unclassified":
            msg_rows = conn.execute(
                """
                SELECT
                    m.id, m.subject, m.sender_name, m.sender_address,
                    m.received_datetime, m.conversation_id, m.body_preview,
                    sf.display_name AS source_folder_name
                FROM messages m
                LEFT JOIN classifications c ON c.message_id = m.id
                LEFT JOIN folders sf ON sf.id = m.source_folder_id
                WHERE c.id IS NULL AND m.migration_status != 'migrated'
                """
            ).fetchall()
        else:
            msg_rows = conn.execute(
                """
                SELECT
                    m.id, m.subject, m.sender_name, m.sender_address,
                    m.received_datetime, m.conversation_id, m.body_preview,
                    sf.display_name AS source_folder_name
                FROM messages m
                LEFT JOIN classifications c ON c.message_id = m.id
                LEFT JOIN folders sf ON sf.id = m.source_folder_id
                WHERE (c.id IS NULL OR c.review_status IN ('pending_review', 'needs_review'))
                  AND m.migration_status NOT IN ('approved', 'migrated')
                """
            ).fetchall()

        # Preload recipients per message in one query
        rec_map: dict[int, str] = {}
        if msg_rows:
            for rr in conn.execute("SELECT message_id, address, display_name FROM recipients").fetchall():
                mid = int(rr["message_id"])
                snippet = f"{rr['display_name'] or ''} {rr['address'] or ''}".lower()
                rec_map[mid] = (rec_map.get(mid, "") + " " + snippet).strip()

        evaluated = 0
        classified_count = 0
        low_conf_count = 0
        remained_unclassified = 0

        for row in msg_rows:
            evaluated += 1
            msg = dict(row)
            mid = int(msg["id"])
            suggestion = _evaluate_message_against_rules(
                msg, rec_map.get(mid, ""), rules, conv_majority, folder_map, allow_body
            )
            if not suggestion:
                remained_unclassified += 1
                continue

            review_status = (
                "needs_review" if suggestion["confidence"] < LOW_CONFIDENCE_THRESHOLD else "pending_review"
            )
            if review_status == "needs_review":
                low_conf_count += 1

            existing = conn.execute(
                "SELECT id FROM classifications WHERE message_id = ?", (mid,)
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE classifications
                    SET category = ?, confidence = ?, rationale = ?,
                        review_status = ?, source = 'heuristic',
                        suggested_folder_id = ?, updated_at = ?
                    WHERE message_id = ?
                    """,
                    (
                        suggestion["category"],
                        suggestion["confidence"],
                        suggestion["rationale"],
                        review_status,
                        suggestion["suggested_folder_id"],
                        now,
                        mid,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO classifications (
                        message_id, category, confidence, rationale,
                        review_status, source, suggested_folder_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'heuristic', ?, ?, ?)
                    """,
                    (
                        mid,
                        suggestion["category"],
                        suggestion["confidence"],
                        suggestion["rationale"],
                        review_status,
                        suggestion["suggested_folder_id"],
                        now,
                        now,
                    ),
                )

            if suggestion["suggested_folder_id"] is not None:
                conn.execute(
                    """
                    UPDATE messages
                    SET proposed_folder_id = ?, updated_at = ?
                    WHERE id = ? AND migration_status NOT IN ('approved', 'migrated')
                    """,
                    (suggestion["suggested_folder_id"], now, mid),
                )
            classified_count += 1

        db.log_audit(
            conn,
            category="classification",
            action="run_analysis",
            entity_type="messages",
            details={
                "scope": scope,
                "allow_body": allow_body,
                "evaluated": evaluated,
                "classified": classified_count,
                "low_confidence": low_conf_count,
                "remained_unclassified": remained_unclassified,
            },
        )
        return {
            "scope": scope,
            "evaluated": evaluated,
            "classified": classified_count,
            "low_confidence": low_conf_count,
            "remained_unclassified": remained_unclassified,
        }


def query_classification_queue(db: Database, params: dict[str, str]) -> dict[str, Any]:
    """Server-side paginated query for the Classification Studio review & unclassified queues."""
    queue_mode = (params.get("queue_mode") or "pending_review").strip()
    category = (params.get("category") or "").strip()
    search = (params.get("search") or "").strip()
    page = max(1, int(params.get("page", "1")))
    page_size = max(10, min(int(params.get("page_size", "25")), 100))
    offset = (page - 1) * page_size

    where: list[str] = []
    args: list[Any] = []

    if queue_mode == "pending_review":
        where.append("c.review_status IN ('pending_review', 'needs_review')")
    elif queue_mode == "low_confidence":
        where.append("c.id IS NOT NULL AND c.confidence < ?")
        args.append(LOW_CONFIDENCE_THRESHOLD)
    elif queue_mode == "unclassified":
        where.append("c.id IS NULL")
    elif queue_mode == "approved":
        where.append("c.review_status IN ('approved', 'overridden')")
    elif queue_mode != "all":
        raise ValueError(f"Unsupported queue_mode: {queue_mode}")

    if category:
        where.append("c.category = ?")
        args.append(category)

    if search:
        like = f"%{search}%"
        where.append("(m.subject LIKE ? OR m.sender_address LIKE ? OR m.sender_name LIKE ? OR COALESCE(c.rationale, '') LIKE ?)")
        args.extend([like, like, like, like])

    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    with db.connect() as conn:
        _ensure_studio_schema(conn)

        total = int(
            conn.execute(
                f"""
                SELECT COUNT(*) AS c
                FROM messages m
                LEFT JOIN classifications c ON c.message_id = m.id
                {where_sql}
                """,
                args,
            ).fetchone()["c"]
        )

        rows = conn.execute(
            f"""
            SELECT
                m.id, m.subject, m.sender_name, m.sender_address,
                m.received_datetime, m.conversation_id, m.migration_status,
                m.proposed_folder_id,
                sf.display_name AS source_folder_name,
                pf.full_path AS proposed_folder_path,
                c.category, c.confidence, c.rationale, c.review_status, c.source
            FROM messages m
            LEFT JOIN classifications c ON c.message_id = m.id
            LEFT JOIN folders sf ON sf.id = m.source_folder_id
            LEFT JOIN folders pf ON pf.id = m.proposed_folder_id
            {where_sql}
            ORDER BY
                CASE WHEN c.confidence IS NULL THEN 1 ELSE 0 END ASC,
                c.confidence ASC,
                m.received_datetime DESC
            LIMIT ? OFFSET ?
            """,
            [*args, page_size, offset],
        ).fetchall()

        return {
            "items": [dict(r) for r in rows],
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total_items": total,
                "total_pages": max(1, (total + page_size - 1) // page_size),
            },
        }


def override_message_classification(
    db: Database,
    message_id: int,
    category: str,
    proposed_folder_id: int | None,
    rationale: str,
    approve_for_migration: bool = False,
) -> dict[str, Any]:
    """Manually override a message's classification, destination folder, and rationale."""
    clean_cat = " ".join((category or "").strip().split())
    if not clean_cat:
        raise ValueError("Classification category is required.")
    clean_rationale = (rationale or "").strip() or "Manual operator override in Classification Studio."
    now = utc_now()

    with db.connect() as conn:
        _ensure_studio_schema(conn)
        msg = conn.execute(
            "SELECT id, migration_status FROM messages WHERE id = ?", (message_id,)
        ).fetchone()
        if not msg:
            raise ValueError("Message not found.")
        if msg["migration_status"] == "migrated":
            raise ValueError("Cannot override a message that has already been migrated.")

        if proposed_folder_id is not None:
            f_row = conn.execute(
                "SELECT id FROM folders WHERE id = ? AND folder_type = 'proposed'",
                (proposed_folder_id,),
            ).fetchone()
            if not f_row:
                raise ValueError("Selected destination must be an existing proposed folder.")

        if approve_for_migration and proposed_folder_id is None:
            raise ValueError("Select a proposed destination folder before approving for migration.")

        existing = conn.execute(
            "SELECT id FROM classifications WHERE message_id = ?", (message_id,)
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE classifications
                SET category = ?, confidence = 1.0, rationale = ?,
                    review_status = 'overridden', source = 'manual',
                    suggested_folder_id = ?, reviewed_at = ?, updated_at = ?
                WHERE message_id = ?
                """,
                (clean_cat, clean_rationale, proposed_folder_id, now, now, message_id),
            )
        else:
            conn.execute(
                """
                INSERT INTO classifications (
                    message_id, category, confidence, rationale,
                    review_status, source, suggested_folder_id, reviewed_at, created_at, updated_at
                ) VALUES (?, ?, 1.0, ?, 'overridden', 'manual', ?, ?, ?, ?)
                """,
                (message_id, clean_cat, clean_rationale, proposed_folder_id, now, now, now),
            )

        new_mig_status = "approved" if approve_for_migration else msg["migration_status"]
        conn.execute(
            "UPDATE messages SET proposed_folder_id = ?, migration_status = ?, updated_at = ? WHERE id = ?",
            (proposed_folder_id, new_mig_status, now, message_id),
        )
        db.log_audit(
            conn,
            category="classification",
            action="manual_override",
            entity_type="message",
            entity_id=str(message_id),
            details={
                "category": clean_cat,
                "proposed_folder_id": proposed_folder_id,
                "approve_for_migration": approve_for_migration,
            },
        )
        return {
            "message_id": message_id,
            "category": clean_cat,
            "proposed_folder_id": proposed_folder_id,
            "migration_status": new_mig_status,
        }


def bulk_approve_classifications(
    db: Database,
    message_ids: list[int],
    also_approve_for_migration: bool = False,
) -> dict[str, Any]:
    """
    Explicitly approve selected classifications.
    If also_approve_for_migration is True, only messages with an assigned proposed folder
    are promoted to migration_status = 'approved'.
    """
    clean_ids = sorted({int(mid) for mid in message_ids if str(mid).isdigit()})
    if not clean_ids:
        raise ValueError("Select at least one classified message to approve.")

    now = utc_now()
    placeholders = ",".join("?" for _ in clean_ids)

    with db.connect() as conn:
        _ensure_studio_schema(conn)
        cls_updated = conn.execute(
            f"""
            UPDATE classifications
            SET review_status = 'approved', reviewed_at = ?, updated_at = ?
            WHERE message_id IN ({placeholders})
            """,
            [now, now, *clean_ids],
        ).rowcount

        mig_updated = 0
        if also_approve_for_migration:
            mig_updated = conn.execute(
                f"""
                UPDATE messages
                SET migration_status = 'approved', updated_at = ?
                WHERE id IN ({placeholders})
                  AND proposed_folder_id IS NOT NULL
                  AND migration_status != 'migrated'
                  AND id IN (SELECT message_id FROM classifications)
                """,
                [now, *clean_ids],
            ).rowcount

        db.log_audit(
            conn,
            category="classification",
            action="bulk_approve",
            entity_type="messages",
            details={
                "requested": len(clean_ids),
                "classifications_approved": int(cls_updated),
                "approved_for_migration": int(mig_updated),
            },
        )
        return {
            "classifications_approved": int(cls_updated),
            "approved_for_migration": int(mig_updated),
        }
'''

FILES["backend/main.py"] = r'''"""
MailOps Local HTTP Server & API Router (Phase 5).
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
from urllib.parse import parse_qs, urlparse

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from backend.classifier import (
    bulk_approve_classifications,
    create_rule,
    delete_rule,
    get_classification_summary,
    list_rules,
    override_message_classification,
    query_classification_queue,
    run_classification_analysis,
    toggle_rule,
)
from backend.config import PROJECT_ROOT, configure_logging, load_config, resolve_project_path
from backend.database import Database
from backend.folder_manager import (
    approve_all_proposed_folders,
    assign_classifications_to_folder,
    create_proposed_folder,
    delete_proposed_folder,
    export_folder_structure,
    get_folder_architect_state,
    get_folder_messages_preview,
    move_proposed_folder,
    rename_proposed_folder,
    set_folder_approval,
)
from backend.mailbox_analyzer import (
    bulk_update_message_status,
    get_dashboard_metrics,
    get_explorer_filter_options,
    get_message_detail,
    query_messages,
)

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/png", ".png")

ALLOWED_STATIC_PREFIXES = ("/css/", "/js/", "/assets/")


class MailOpsHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], config: dict[str, Any], db: Database, logger: Any):
        self.config = config
        self.db = db
        self.logger = logger
        super().__init__(server_address, MailOpsRequestHandler)


class MailOpsRequestHandler(BaseHTTPRequestHandler):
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
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _serve_file(self, file_path: Path) -> None:
        resolved = file_path.resolve()
        if PROJECT_ROOT not in resolved.parents and resolved != PROJECT_ROOT:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "Access denied.")
            return
        if not resolved.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        content_type, _ = mimetypes.guess_type(str(resolved))
        data = resolved.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query_params = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}

        if path.startswith("/api/v1/"):
            self._handle_api_get(path, query_params)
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
        if not parsed.path.startswith("/api/v1/"):
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Unknown endpoint.")
            return
        self._handle_api_post(parsed.path)

    def _handle_api_get(self, path: str, query_params: dict[str, str]) -> None:
        try:
            if path == "/api/v1/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "data": {
                            "status": "healthy",
                            "app_name": self.server.config.get("app_name", "MailOps"),
                            "version": "0.5.0",
                            "python_version": sys.version.split()[0],
                            "operating_mode": self.server.config["mode"]["operating_mode"],
                            "read_only_enforced": self.server.config["mode"]["read_only_enforced"],
                        },
                    },
                )
                return
            if path == "/api/v1/status":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.db.get_system_status()})
                return
            if path == "/api/v1/dashboard":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_dashboard_metrics(self.server.db)})
                return
            if path == "/api/v1/messages/filters":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_explorer_filter_options(self.server.db)})
                return
            if path == "/api/v1/messages":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": query_messages(self.server.db, query_params)})
                return
            if path.startswith("/api/v1/messages/"):
                raw_id = path.removeprefix("/api/v1/messages/").strip("/")
                if raw_id.isdigit():
                    detail = get_message_detail(self.server.db, int(raw_id))
                    if detail is None:
                        self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Message not found.")
                        return
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": detail})
                    return
            if path == "/api/v1/folders":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_folder_architect_state(self.server.db)})
                return
            if path == "/api/v1/folders/export":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": export_folder_structure(self.server.db, self.server.config)},
                )
                return
            if path.startswith("/api/v1/folders/") and path.endswith("/messages"):
                parts = path.strip("/").split("/")
                if len(parts) == 5 and parts[3].isdigit():
                    items = get_folder_messages_preview(self.server.db, int(parts[3]))
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": {"items": items}})
                    return
            # Phase 5: Classification Studio
            if path == "/api/v1/classification/summary":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_classification_summary(self.server.db)})
                return
            if path == "/api/v1/classification/queue":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": query_classification_queue(self.server.db, query_params)},
                )
                return
            if path == "/api/v1/classification/rules":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": {"items": list_rules(self.server.db)}})
                return
            if path == "/api/v1/settings":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.config})
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Endpoint not implemented: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_QUERY", str(exc))
        except Exception as exc:
            self.server.logger.exception("API GET error on %s", path)
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "SERVER_ERROR", str(exc))

    def _handle_api_post(self, path: str) -> None:
        try:
            payload = self._read_json_body()
            if path == "/api/v1/messages/bulk-status":
                result = bulk_update_message_status(
                    self.server.db,
                    payload.get("message_ids", []),
                    str(payload.get("status", "")).strip(),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": result})
                return
            if path == "/api/v1/folders":
                parent_raw = payload.get("parent_folder_id")
                parent_id = int(parent_raw) if parent_raw not in (None, "") else None
                result = create_proposed_folder(
                    self.server.db, str(payload.get("display_name", "")), parent_id
                )
                self._send_json(HTTPStatus.CREATED, {"ok": True, "data": result})
                return
            if path == "/api/v1/folders/approve-all":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": approve_all_proposed_folders(self.server.db)})
                return
            if path.startswith("/api/v1/folders/"):
                parts = path.strip("/").split("/")
                if len(parts) == 5 and parts[3].isdigit():
                    fid = int(parts[3])
                    action = parts[4]
                    if action == "rename":
                        res = rename_proposed_folder(self.server.db, fid, str(payload.get("display_name", "")))
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "move":
                        p_raw = payload.get("parent_folder_id")
                        new_pid = int(p_raw) if p_raw not in (None, "") else None
                        res = move_proposed_folder(self.server.db, fid, new_pid)
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "delete":
                        res = delete_proposed_folder(self.server.db, fid)
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "classifications":
                        res = assign_classifications_to_folder(
                            self.server.db,
                            fid,
                            list(payload.get("categories", [])),
                            bool(payload.get("apply_to_messages", True)),
                        )
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "approve":
                        res = set_folder_approval(self.server.db, fid, bool(payload.get("is_approved", True)))
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
            # Phase 5: Classification Studio
            if path == "/api/v1/classification/analyze":
                res = run_classification_analysis(
                    self.server.db,
                    scope=str(payload.get("scope", "unclassified")),
                    allow_body=bool(payload.get("allow_body", False)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/classification/rules":
                res = create_rule(self.server.db, payload)
                self._send_json(HTTPStatus.CREATED, {"ok": True, "data": res})
                return
            if path.startswith("/api/v1/classification/rules/"):
                parts = path.strip("/").split("/")
                if len(parts) == 6 and parts[4].isdigit():
                    rid = int(parts[4])
                    action = parts[5]
                    if action == "toggle":
                        res = toggle_rule(self.server.db, rid, bool(payload.get("is_enabled", True)))
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "delete":
                        res = delete_rule(self.server.db, rid)
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
            if path.startswith("/api/v1/classification/messages/") and path.endswith("/override"):
                parts = path.strip("/").split("/")
                if len(parts) == 6 and parts[4].isdigit():
                    mid = int(parts[4])
                    pf_raw = payload.get("proposed_folder_id")
                    pf_id = int(pf_raw) if pf_raw not in (None, "") else None
                    res = override_message_classification(
                        self.server.db,
                        mid,
                        str(payload.get("category", "")),
                        pf_id,
                        str(payload.get("rationale", "")),
                        bool(payload.get("approve_for_migration", False)),
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                    return
            if path == "/api/v1/classification/bulk-approve":
                res = bulk_approve_classifications(
                    self.server.db,
                    list(payload.get("message_ids", [])),
                    bool(payload.get("also_approve_for_migration", False)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/demo/seed":
                if self.server.config["mode"]["operating_mode"] != "demo":
                    self._send_error_json(HTTPStatus.CONFLICT, "NOT_IN_DEMO_MODE", "Demo seeding disabled.")
                    return
                count = max(50, min(int(payload.get("message_count", 500)), 50_000))
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.db.seed_demo_dataset(count)})
                return
            if path == "/api/v1/demo/reset":
                if self.server.config["mode"]["operating_mode"] != "demo":
                    self._send_error_json(HTTPStatus.CONFLICT, "NOT_IN_DEMO_MODE", "Demo reset disabled.")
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
    db = Database(resolve_project_path(config["database"]["path"]))
    db.initialize()

    if config["mode"]["operating_mode"] == "demo" and db.get_system_status()["counts"]["messages"] == 0:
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

FILES["js/api.js"] = r'''/**
 * MailOps Frontend API Client (Phase 5).
 */

const API_BASE = "/api/v1";

async function request(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });

  const payload = await response.json().catch(() => ({
    ok: false,
    error: { code: "INVALID_JSON", message: `HTTP ${response.status}` },
  }));

  if (!response.ok || !payload.ok) {
    throw new Error(payload?.error?.message || `Request failed (${response.status})`);
  }
  return payload.data;
}

function toQueryString(params = {}) {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && String(v).trim() !== "") {
      qs.set(k, String(v).trim());
    }
  });
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

export const api = {
  getHealth: () => request("/health"),
  getStatus: () => request("/status"),
  getDashboard: () => request("/dashboard"),
  getSettings: () => request("/settings"),
  getMessageFilters: () => request("/messages/filters"),
  getMessages: (params = {}) => request(`/messages${toQueryString(params)}`),
  getMessageDetail: (id) => request(`/messages/${encodeURIComponent(id)}`),
  bulkUpdateMessageStatus: (messageIds, status) =>
    request("/messages/bulk-status", {
      method: "POST",
      body: JSON.stringify({ message_ids: messageIds, status }),
    }),

  // Phase 4: Folder Architect
  getFolders: () => request("/folders"),
  getFolderMessages: (folderId) => request(`/folders/${encodeURIComponent(folderId)}/messages`),
  exportFolders: () => request("/folders/export"),
  createFolder: (displayName, parentFolderId = null) =>
    request("/folders", {
      method: "POST",
      body: JSON.stringify({ display_name: displayName, parent_folder_id: parentFolderId }),
    }),
  renameFolder: (folderId, displayName) =>
    request(`/folders/${encodeURIComponent(folderId)}/rename`, {
      method: "POST",
      body: JSON.stringify({ display_name: displayName }),
    }),
  moveFolder: (folderId, parentFolderId = null) =>
    request(`/folders/${encodeURIComponent(folderId)}/move`, {
      method: "POST",
      body: JSON.stringify({ parent_folder_id: parentFolderId }),
    }),
  deleteFolder: (folderId) =>
    request(`/folders/${encodeURIComponent(folderId)}/delete`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
  assignFolderClassifications: (folderId, categories, applyToMessages = true) =>
    request(`/folders/${encodeURIComponent(folderId)}/classifications`, {
      method: "POST",
      body: JSON.stringify({ categories, apply_to_messages: applyToMessages }),
    }),
  approveFolder: (folderId, isApproved = true) =>
    request(`/folders/${encodeURIComponent(folderId)}/approve`, {
      method: "POST",
      body: JSON.stringify({ is_approved: isApproved }),
    }),
  approveAllFolders: () =>
    request("/folders/approve-all", { method: "POST", body: JSON.stringify({}) }),

  // Phase 5: Classification Studio
  getClassificationSummary: () => request("/classification/summary"),
  getClassificationQueue: (params = {}) =>
    request(`/classification/queue${toQueryString(params)}`),
  getClassificationRules: () => request("/classification/rules"),
  createClassificationRule: (payload) =>
    request("/classification/rules", { method: "POST", body: JSON.stringify(payload) }),
  toggleClassificationRule: (ruleId, isEnabled) =>
    request(`/classification/rules/${encodeURIComponent(ruleId)}/toggle`, {
      method: "POST",
      body: JSON.stringify({ is_enabled: isEnabled }),
    }),
  deleteClassificationRule: (ruleId) =>
    request(`/classification/rules/${encodeURIComponent(ruleId)}/delete`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
  runClassificationAnalysis: (scope = "unclassified", allowBody = false) =>
    request("/classification/analyze", {
      method: "POST",
      body: JSON.stringify({ scope, allow_body: allowBody }),
    }),
  overrideMessageClassification: (messageId, payload) =>
    request(`/classification/messages/${encodeURIComponent(messageId)}/override`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  bulkApproveClassifications: (messageIds, alsoApproveForMigration = false) =>
    request("/classification/bulk-approve", {
      method: "POST",
      body: JSON.stringify({
        message_ids: messageIds,
        also_approve_for_migration: alsoApproveForMigration,
      }),
    }),

  seedDemo: (messageCount = 500) =>
    request("/demo/seed", {
      method: "POST",
      body: JSON.stringify({ message_count: messageCount }),
    }),
  resetDemo: () => request("/demo/reset", { method: "POST", body: JSON.stringify({}) }),
};
'''

FILES["js/classification.js"] = r'''/**
 * MailOps Classification Studio Module (Phase 5).
 * Multi-signal analysis, confidence & rationale review, manual overrides,
 * bulk approval, unclassified queue, and classification rules management.
 */

import { api } from "./api.js";

const state = {
  activeTab: "queue", // "queue" | "unclassified" | "rules"
  queueMode: "pending_review", // "pending_review" | "low_confidence" | "approved" | "all"
  categoryFilter: "",
  search: "",
  page: 1,
  pageSize: 25,
  allowBody: false,
  selectedIds: new Set(),
  overrideItem: null,
  notice: null,
};

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtDate(iso) {
  return iso ? iso.replace("T", " ").slice(0, 16) : "—";
}

function renderConfidenceBadge(confidence) {
  if (confidence === null || confidence === undefined) {
    return `<span class="badge badge--neutral">Unclassified</span>`;
  }
  const pct = Math.round(Number(confidence) * 100);
  let cls = "conf-fill--high";
  let badge = "badge--success";
  if (pct < 70) {
    cls = "conf-fill--low";
    badge = "badge--warning";
  } else if (pct < 85) {
    cls = "conf-fill--med";
    badge = "badge--info";
  }
  return `
    <div class="conf-cell">
      <span class="badge ${badge}">${pct}%</span>
      <div class="conf-bar"><div class="conf-fill ${cls}" style="width:${pct}%"></div></div>
    </div>
  `;
}

function renderReviewStatusBadge(status) {
  const map = {
    pending_review: ["Pending Review", "badge--info"],
    needs_review: ["Low Confidence", "badge--warning"],
    approved: ["Approved", "badge--success"],
    overridden: ["Overridden", "badge--success"],
  };
  const [label, cls] = map[status] || ["Unclassified", "badge--neutral"];
  return `<span class="badge ${cls}">${label}</span>`;
}

function renderOverridePanel(item, summary) {
  if (!item) return "";
  const folderOptions = [
    `<option value="">(No destination folder yet)</option>`,
    ...summary.proposed_folders.map(
      (f) =>
        `<option value="${f.id}" ${Number(item.proposed_folder_id) === Number(f.id) ? "selected" : ""}>${esc(f.full_path)}</option>`
    ),
  ].join("");

  const catSuggestions = summary.categories
    .map((c) => `<option value="${esc(c)}"></option>`)
    .join("");

  return `
    <div class="card override-card" style="margin-bottom:16px;">
      <div class="card-header">
        <div>
          <span class="badge badge--info">Manual Override</span>
          <h3 class="card-title" style="margin-top:6px;">${esc(item.subject || "(No Subject)")}</h3>
          <div class="kpi-meta">From: ${esc(item.sender_name || item.sender_address)} &bull; Received: ${fmtDate(item.received_datetime)}</div>
        </div>
        <button type="button" class="icon-close" id="btn-close-override">&times;</button>
      </div>
      <form id="form-override" class="override-grid">
        <div class="field">
          <label for="ov-category">Classification Category</label>
          <input id="ov-category" type="text" list="ov-category-list" value="${esc(item.category || "")}" required placeholder="e.g., Compliance & Audit" />
          <datalist id="ov-category-list">${catSuggestions}</datalist>
        </div>
        <div class="field">
          <label for="ov-folder">Proposed Destination Folder</label>
          <select id="ov-folder">${folderOptions}</select>
        </div>
        <div class="field" style="grid-column: 1 / -1;">
          <label for="ov-rationale">Classification Rationale / Operator Note</label>
          <input id="ov-rationale" type="text" value="${esc(item.rationale || "")}" placeholder="Explain why this classification & destination were chosen..." />
        </div>
        <div class="toolbar-actions" style="grid-column: 1 / -1; justify-content: space-between;">
          <label class="checkbox-inline">
            <input type="checkbox" id="ov-approve-mig" ${item.migration_status === "approved" ? "checked" : ""} />
            <span>Also explicitly approve this message for migration (requires destination folder)</span>
          </label>
          <div class="toolbar-actions">
            <button type="button" class="btn" id="btn-cancel-override">Cancel</button>
            <button type="submit" class="btn btn--primary">Save Override</button>
          </div>
        </div>
      </form>
    </div>
  `;
}

function renderRulesTab(rules, summary) {
  const folderOptions = [
    `<option value="">(Use Folder Architect Category Mapping)</option>`,
    ...summary.proposed_folders.map((f) => `<option value="${f.id}">${esc(f.full_path)}</option>`),
  ].join("");

  const ruleRows = rules
    .map((r) => {
      const c = r.conditions || {};
      const signals = [];
      if (c.sender_patterns?.length) signals.push(`Sender: ${c.sender_patterns.join(", ")}`);
      if (c.recipient_patterns?.length) signals.push(`Recipient: ${c.recipient_patterns.join(", ")}`);
      if (c.subject_keywords?.length) signals.push(`Keywords: ${c.subject_keywords.join(", ")}`);
      if (c.source_folders?.length) signals.push(`Folders: ${c.source_folders.join(", ")}`);
      if (c.date_from || c.date_to) signals.push(`Dates: ${c.date_from || "*"}..${c.date_to || "*"}`);
      if (c.include_body) signals.push("Body scan enabled");

      return `
        <tr>
          <td class="mono">${r.priority}</td>
          <td><strong>${esc(r.name)}</strong></td>
          <td><span class="cat-chip">${esc(r.target_category)}</span></td>
          <td class="mono">${esc(r.target_folder_path || "(Mapped by category)")}</td>
          <td class="rationale-cell">${esc(signals.join(" | ") || "—")}</td>
          <td>
            <span class="badge ${r.is_enabled ? "badge--success" : "badge--neutral"}">
              ${r.is_enabled ? "Enabled" : "Disabled"}
            </span>
          </td>
          <td class="nowrap">
            <button type="button" class="btn btn--sm btn-toggle-rule" data-id="${r.id}" data-next="${r.is_enabled ? "0" : "1"}">
              ${r.is_enabled ? "Disable" : "Enable"}
            </button>
            <button type="button" class="btn btn--sm btn--danger btn-delete-rule" data-id="${r.id}">Delete</button>
          </td>
        </tr>
      `;
    })
    .join("");

  return `
    <div class="card" style="margin-bottom:16px;">
      <div class="card-header">
        <h2 class="card-title">Create Multi-Signal Classification Rule</h2>
        <span class="kpi-meta">Comma-separate multiple patterns or keywords</span>
      </div>
      <form id="form-create-rule" class="rule-form-grid">
        <div class="field">
          <label for="r-name">Rule Name</label>
          <input id="r-name" type="text" required placeholder="e.g., Legal Discovery & Holds" />
        </div>
        <div class="field">
          <label for="r-category">Target Classification</label>
          <input id="r-category" type="text" required placeholder="e.g., Compliance & Audit" />
        </div>
        <div class="field">
          <label for="r-priority">Priority (1 = highest)</label>
          <input id="r-priority" type="number" value="50" min="1" max="999" />
        </div>
        <div class="field">
          <label for="r-folder">Target Proposed Folder (Optional)</label>
          <select id="r-folder">${folderOptions}</select>
        </div>
        <div class="field">
          <label for="r-senders">Sender Patterns</label>
          <input id="r-senders" type="text" placeholder="e.g., legal@, counsel@, @lawfirm.com" />
        </div>
        <div class="field">
          <label for="r-recipients">Recipient Patterns</label>
          <input id="r-recipients" type="text" placeholder="e.g., records@, compliance@" />
        </div>
        <div class="field">
          <label for="r-keywords">Subject Keywords</label>
          <input id="r-keywords" type="text" placeholder="e.g., subpoena, legal hold, preservation" />
        </div>
        <div class="field">
          <label for="r-folders">Existing Source Folders</label>
          <input id="r-folders" type="text" placeholder="e.g., Legal, Compliance" />
        </div>
        <div class="field">
          <label for="r-date-from">Received From (Optional)</label>
          <input id="r-date-from" type="date" />
        </div>
        <div class="field">
          <label for="r-date-to">Received To (Optional)</label>
          <input id="r-date-to" type="date" />
        </div>
        <div class="toolbar-actions" style="grid-column: 1 / -1; justify-content: space-between;">
          <label class="checkbox-inline">
            <input type="checkbox" id="r-body" />
            <span>Allow body preview matching when authorized during analysis</span>
          </label>
          <button type="submit" class="btn btn--primary">+ Add Classification Rule</button>
        </div>
      </form>
    </div>

    <div class="card">
      <div class="card-header">
        <h2 class="card-title">Configured Rules (${rules.length})</h2>
        <span class="kpi-meta">Evaluated alongside conversation-thread consensus</span>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>Pri</th><th>Rule Name</th><th>Target Category</th><th>Destination</th>
              <th>Signals</th><th>Status</th><th>Actions</th>
            </tr>
          </thead>
          <tbody>
            ${ruleRows || '<tr><td colspan="7" class="empty-state">No rules configured yet.</td></tr>'}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

export async function renderClassification(container) {
  const effectiveQueueMode =
    state.activeTab === "unclassified" ? "unclassified" : state.queueMode;

  const [summary, queueRes, rulesRes] = await Promise.all([
    api.getClassificationSummary(),
    state.activeTab === "rules"
      ? Promise.resolve({ items: [], pagination: { page: 1, total_pages: 1, total_items: 0 } })
      : api.getClassificationQueue({
          queue_mode: effectiveQueueMode,
          category: state.activeTab === "unclassified" ? "" : state.categoryFilter,
          search: state.search,
          page: state.page,
          page_size: state.pageSize,
        }),
    state.activeTab === "rules" ? api.getClassificationRules() : Promise.resolve({ items: [] }),
  ]);

  const items = queueRes.items || [];
  const pag = queueRes.pagination;

  const noticeHtml = state.notice
    ? `<div class="notice-banner notice-banner--${state.notice.type}">
         <span>${esc(state.notice.text)}</span>
         <button type="button" class="icon-close" id="btn-dismiss-notice">&times;</button>
       </div>`
    : "";

  let mainBodyHtml = "";
  if (state.activeTab === "rules") {
    mainBodyHtml = renderRulesTab(rulesRes.items || [], summary);
  } else {
    const catOpts = [
      `<option value="">All Categories</option>`,
      ...summary.categories.map(
        (c) => `<option value="${esc(c)}" ${c === state.categoryFilter ? "selected" : ""}>${esc(c)}</option>`
      ),
    ].join("");

    const rowsHtml = items
      .map((m) => {
        const checked = state.selectedIds.has(m.id) ? "checked" : "";
        return `
          <tr>
            <td><input type="checkbox" class="cls-row-check" data-id="${m.id}" ${checked} /></td>
            <td class="col-subject">
              <div class="subject-text">${esc(m.subject || "(No Subject)")}</div>
              <div class="kpi-meta">${esc(m.sender_name || m.sender_address)} &bull; ${esc(m.source_folder_name || "—")} &bull; ${fmtDate(m.received_datetime)}</div>
            </td>
            <td>${m.category ? `<span class="cat-chip">${esc(m.category)}</span>` : '<span class="kpi-meta">—</span>'}</td>
            <td>${renderConfidenceBadge(m.confidence)}</td>
            <td class="mono">${esc(m.proposed_folder_path || "Unassigned")}</td>
            <td class="rationale-cell">${esc(m.rationale || "No heuristic match yet.")}</td>
            <td>${renderReviewStatusBadge(m.review_status)}</td>
            <td class="nowrap">
              <button type="button" class="btn btn--sm btn-override-row" data-id="${m.id}">Override</button>
            </td>
          </tr>
        `;
      })
      .join("");

    const allChecked = items.length > 0 && items.every((m) => state.selectedIds.has(m.id));

    mainBodyHtml = `
      ${renderOverridePanel(state.overrideItem, summary)}

      <div class="card">
        <div class="studio-toolbar">
          ${
            state.activeTab === "queue"
              ? `<div class="field">
                   <label for="flt-queue-mode">Queue View</label>
                   <select id="flt-queue-mode">
                     <option value="pending_review" ${state.queueMode === "pending_review" ? "selected" : ""}>Pending Review (${summary.pending_review})</option>
                     <option value="low_confidence" ${state.queueMode === "low_confidence" ? "selected" : ""}>Low Confidence &lt; 70% (${summary.low_confidence_count})</option>
                     <option value="approved" ${state.queueMode === "approved" ? "selected" : ""}>Approved / Overridden (${summary.approved_classifications})</option>
                     <option value="all" ${state.queueMode === "all" ? "selected" : ""}>All Messages (${summary.total_messages})</option>
                   </select>
                 </div>
                 <div class="field">
                   <label for="flt-category">Category</label>
                   <select id="flt-category">${catOpts}</select>
                 </div>`
              : ""
          }
          <div class="field" style="flex:1;min-width:220px;">
            <label for="flt-search">Search Subject, Sender, or Rationale</label>
            <input id="flt-search" type="text" value="${esc(state.search)}" placeholder="Filter queue..." />
          </div>
          <div class="toolbar-actions" style="align-self:flex-end;">
            <button type="button" class="btn" id="btn-apply-filter">Filter</button>
          </div>
        </div>

        <div class="bulk-bar" style="margin:12px 0;">
          <span class="kpi-meta"><strong>${state.selectedIds.size}</strong> selected</span>
          <div class="toolbar-actions">
            <button type="button" class="btn btn--sm" id="btn-bulk-approve-cls" ${state.selectedIds.size === 0 ? "disabled" : ""}>
              Approve Classification Only
            </button>
            <button type="button" class="btn btn--sm btn--primary" id="btn-bulk-approve-mig" ${state.selectedIds.size === 0 ? "disabled" : ""}>
              Approve Classification &amp; Migration
            </button>
          </div>
        </div>

        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th style="width:32px;"><input type="checkbox" id="chk-select-all" ${allChecked ? "checked" : ""} /></th>
                <th>Message &amp; Sender</th>
                <th>Classification</th>
                <th>Confidence</th>
                <th>Suggested Destination</th>
                <th>Classification Rationale</th>
                <th>Review Status</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              ${rowsHtml || '<tr><td colspan="8" class="empty-state">No messages match this queue filter.</td></tr>'}
            </tbody>
          </table>
        </div>

        <div class="pagination-bar" style="margin-top:12px;">
          <span class="kpi-meta">Showing page ${pag.page} of ${pag.total_pages} (${pag.total_items.toLocaleString()} messages)</span>
          <div class="toolbar-actions">
            <button type="button" class="btn btn--sm" id="btn-prev-page" ${pag.page <= 1 ? "disabled" : ""}>&larr; Previous</button>
            <button type="button" class="btn btn--sm" id="btn-next-page" ${pag.page >= pag.total_pages ? "disabled" : ""}>Next &rarr;</button>
          </div>
        </div>
      </div>
    `;
  }

  container.innerHTML = `
    ${noticeHtml}

    <div class="grid-4">
      <div class="card">
        <div class="kpi-label">Classified Messages</div>
        <div class="kpi-value kpi-value--primary">${summary.classified_messages.toLocaleString()}</div>
        <div class="kpi-meta">of ${summary.total_messages.toLocaleString()} indexed</div>
      </div>
      <div class="card">
        <div class="kpi-label">Awaiting Review</div>
        <div class="kpi-value">${summary.pending_review.toLocaleString()}</div>
        <div class="kpi-meta">${summary.low_confidence_count.toLocaleString()} low confidence (&lt;70%)</div>
      </div>
      <div class="card">
        <div class="kpi-label">Unclassified Queue</div>
        <div class="kpi-value kpi-value--warning">${summary.unclassified_messages.toLocaleString()}</div>
        <div class="kpi-meta">Never auto-approved for migration</div>
      </div>
      <div class="card">
        <div class="kpi-label">Active Rules</div>
        <div class="kpi-value">${summary.active_rules} <span class="kpi-meta">/ ${summary.total_rules}</span></div>
        <div class="kpi-meta">${summary.approved_for_migration.toLocaleString()} approved for migration</div>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px;">
      <div class="card-header" style="margin-bottom:0;flex-wrap:wrap;gap:12px;">
        <div class="studio-tabs">
          <button type="button" class="tab-btn ${state.activeTab === "queue" ? "tab-btn--active" : ""}" data-tab="queue">
            Review Queue (${summary.pending_review})
          </button>
          <button type="button" class="tab-btn ${state.activeTab === "unclassified" ? "tab-btn--active" : ""}" data-tab="unclassified">
            Unclassified Queue (${summary.unclassified_messages})
          </button>
          <button type="button" class="tab-btn ${state.activeTab === "rules" ? "tab-btn--active" : ""}" data-tab="rules">
            Classification Rules (${summary.total_rules})
          </button>
        </div>
        <div class="toolbar-actions" style="flex-wrap:wrap;">
          <label class="checkbox-inline" title="Only inspect body previews when authorized">
            <input type="checkbox" id="chk-allow-body" ${state.allowBody ? "checked" : ""} />
            <span>Include Body Preview</span>
          </label>
          <button type="button" class="btn btn--primary" id="btn-run-unclassified">Analyze Unclassified</button>
          <button type="button" class="btn" id="btn-run-pending">Re-Analyze Pending</button>
        </div>
      </div>
    </div>

    ${mainBodyHtml}
  `;

  async function runAction(fn, successMsg) {
    try {
      const res = await fn();
      state.notice = {
        type: "success",
        text: typeof successMsg === "function" ? successMsg(res) : successMsg,
      };
    } catch (err) {
      state.notice = { type: "error", text: err.message };
    }
    await renderClassification(container);
  }

  container.querySelector("#btn-dismiss-notice")?.addEventListener("click", () => {
    state.notice = null;
    renderClassification(container);
  });

  container.querySelectorAll("[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeTab = btn.dataset.tab;
      state.page = 1;
      state.selectedIds.clear();
      state.overrideItem = null;
      renderClassification(container);
    });
  });

  container.querySelector("#chk-allow-body")?.addEventListener("change", (ev) => {
    state.allowBody = ev.target.checked;
  });

  container.querySelector("#btn-run-unclassified")?.addEventListener("click", async () => {
    await runAction(
      () => api.runClassificationAnalysis("unclassified", state.allowBody),
      (r) =>
        `Analyzed ${r.evaluated} unclassified message(s): ${r.classified} classified (${r.low_confidence} flagged low-confidence), ${r.remained_unclassified} remained unclassified.`
    );
  });

  container.querySelector("#btn-run-pending")?.addEventListener("click", async () => {
    await runAction(
      () => api.runClassificationAnalysis("pending", state.allowBody),
      (r) =>
        `Re-analyzed ${r.evaluated} pending/unclassified message(s): ${r.classified} updated (${r.low_confidence} low-confidence). Approved messages untouched.`
    );
  });

  if (state.activeTab !== "rules") {
    const applyFilters = () => {
      const qm = container.querySelector("#flt-queue-mode");
      const cf = container.querySelector("#flt-category");
      const sr = container.querySelector("#flt-search");
      if (qm) state.queueMode = qm.value;
      if (cf) state.categoryFilter = cf.value;
      if (sr) state.search = sr.value.trim();
      state.page = 1;
      state.selectedIds.clear();
      renderClassification(container);
    };

    container.querySelector("#btn-apply-filter")?.addEventListener("click", applyFilters);
    container.querySelector("#flt-queue-mode")?.addEventListener("change", applyFilters);
    container.querySelector("#flt-category")?.addEventListener("change", applyFilters);
    container.querySelector("#flt-search")?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") applyFilters();
    });

    container.querySelector("#chk-select-all")?.addEventListener("change", (ev) => {
      if (ev.target.checked) {
        items.forEach((m) => state.selectedIds.add(m.id));
      } else {
        items.forEach((m) => state.selectedIds.delete(m.id));
      }
      renderClassification(container);
    });

    container.querySelectorAll(".cls-row-check").forEach((cb) => {
      cb.addEventListener("change", () => {
        const id = Number(cb.dataset.id);
        if (cb.checked) state.selectedIds.add(id);
        else state.selectedIds.delete(id);
        renderClassification(container);
      });
    });

    container.querySelectorAll(".btn-override-row").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = Number(btn.dataset.id);
        state.overrideItem = items.find((m) => m.id === id) || null;
        renderClassification(container);
      });
    });

    container.querySelector("#btn-close-override")?.addEventListener("click", () => {
      state.overrideItem = null;
      renderClassification(container);
    });
    container.querySelector("#btn-cancel-override")?.addEventListener("click", () => {
      state.overrideItem = null;
      renderClassification(container);
    });

    container.querySelector("#form-override")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const targetId = state.overrideItem.id;
      const folderVal = container.querySelector("#ov-folder").value;
      await runAction(async () => {
        await api.overrideMessageClassification(targetId, {
          category: container.querySelector("#ov-category").value.trim(),
          proposed_folder_id: folderVal === "" ? null : Number(folderVal),
          rationale: container.querySelector("#ov-rationale").value.trim(),
          approve_for_migration: container.querySelector("#ov-approve-mig").checked,
        });
        state.overrideItem = null;
      }, `Saved manual classification override for message #${targetId}.`);
    });

    container.querySelector("#btn-bulk-approve-cls")?.addEventListener("click", async () => {
      const ids = Array.from(state.selectedIds);
      await runAction(async () => {
        const res = await api.bulkApproveClassifications(ids, false);
        state.selectedIds.clear();
        return res;
      }, (r) => `Approved classification for ${r.classifications_approved} message(s).`);
    });

    container.querySelector("#btn-bulk-approve-mig")?.addEventListener("click", async () => {
      const ids = Array.from(state.selectedIds);
      const ok = window.confirm(
        `Explicitly approve ${ids.length} selected message(s) for migration?\n\nOnly classified messages with an assigned destination folder will be promoted.`
      );
      if (!ok) return;
      await runAction(async () => {
        const res = await api.bulkApproveClassifications(ids, true);
        state.selectedIds.clear();
        return res;
      }, (r) => `Approved ${r.classifications_approved} classification(s) and promoted ${r.approved_for_migration} message(s) for migration.`);
    });

    container.querySelector("#btn-prev-page")?.addEventListener("click", () => {
      if (state.page > 1) {
        state.page -= 1;
        renderClassification(container);
      }
    });
    container.querySelector("#btn-next-page")?.addEventListener("click", () => {
      if (state.page < pag.total_pages) {
        state.page += 1;
        renderClassification(container);
      }
    });
  } else {
    container.querySelector("#form-create-rule")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const payload = {
        name: container.querySelector("#r-name").value.trim(),
        target_category: container.querySelector("#r-category").value.trim(),
        priority: Number(container.querySelector("#r-priority").value || 50),
        target_folder_id: container.querySelector("#r-folder").value || null,
        sender_patterns: container.querySelector("#r-senders").value,
        recipient_patterns: container.querySelector("#r-recipients").value,
        subject_keywords: container.querySelector("#r-keywords").value,
        source_folders: container.querySelector("#r-folders").value,
        date_from: container.querySelector("#r-date-from").value,
        date_to: container.querySelector("#r-date-to").value,
        include_body: container.querySelector("#r-body").checked,
      };
      await runAction(
        () => api.createClassificationRule(payload),
        `Created classification rule "${payload.name}".`
      );
    });

    container.querySelectorAll(".btn-toggle-rule").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextEnabled = btn.dataset.next === "1";
        await runAction(
          () => api.toggleClassificationRule(Number(btn.dataset.id), nextEnabled),
          nextEnabled ? "Rule enabled." : "Rule disabled."
        );
      });
    });

    container.querySelectorAll(".btn-delete-rule").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!window.confirm("Delete this classification rule?")) return;
        await runAction(
          () => api.deleteClassificationRule(Number(btn.dataset.id)),
          "Classification rule deleted."
        );
      });
    });
  }
}
'''

PHASE_5_CSS = r'''
/* === PHASE 5: CLASSIFICATION STUDIO === */
.studio-tabs { display: flex; gap: 6px; flex-wrap: wrap; }
.tab-btn {
  padding: 7px 14px; border-radius: var(--radius-sm); border: 1px solid var(--color-border);
  background: #F8FAFC; color: var(--color-text-secondary); font-weight: 600;
  font-size: 13px; cursor: pointer; font-family: var(--font-sans);
}
.tab-btn:hover { background: #EFF6FF; color: var(--color-primary); }
.tab-btn--active {
  background: var(--color-primary); color: #FFFFFF; border-color: var(--color-primary);
}

.studio-toolbar { display: flex; flex-wrap: wrap; gap: 12px; align-items: flex-end; }
.bulk-bar {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 8px 12px; background: #F8FAFC; border: 1px solid var(--color-border);
  border-radius: var(--radius-sm); flex-wrap: wrap;
}
.conf-cell { display: flex; flex-direction: column; gap: 4px; min-width: 78px; }
.conf-bar { height: 5px; background: #E2E8F0; border-radius: 999px; overflow: hidden; }
.conf-fill { height: 100%; border-radius: 999px; }
.conf-fill--high { background: var(--color-success); }
.conf-fill--med  { background: var(--color-primary); }
.conf-fill--low  { background: var(--color-warning); }

.rationale-cell { max-width: 300px; font-size: 12px; color: var(--color-text-secondary); line-height: 1.4; }
.override-card { border-color: #93C5FD; background: #F8FBFF; }
.override-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.rule-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.checkbox-inline { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; cursor: pointer; }
.btn--sm { padding: 4px 10px; font-size: 12px; height: auto; }

@media (max-width: 900px) {
  .override-grid, .rule-form-grid { grid-template-columns: 1fr; }
}
'''

CSS_MARKER = "/* === PHASE 5: CLASSIFICATION STUDIO === */"


def main() -> None:
    print(f"Applying MailOps Phase 5 updates to: {BASE_DIR}\n")
    for rel_path, content in FILES.items():
        target = BASE_DIR / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        print(f"  [UPDATED] {rel_path}")

    css_path = BASE_DIR / "css" / "styles.css"
    existing_css = css_path.read_text(encoding="utf-8") if css_path.exists() else ""
    if CSS_MARKER in existing_css:
        existing_css = existing_css.split(CSS_MARKER)[0].rstrip()
    updated_css = existing_css.rstrip() + "\n\n" + PHASE_5_CSS.lstrip()
    css_path.write_text(updated_css, encoding="utf-8", newline="\n")
    print("  [UPDATED] css/styles.css (appended Phase 5 styles)")

    print("\nPhase 5 update complete! Restart MailOps and press Ctrl+F5 in your browser.")


if __name__ == "__main__":
    main()
