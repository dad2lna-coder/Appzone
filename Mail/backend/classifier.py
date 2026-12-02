"""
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
