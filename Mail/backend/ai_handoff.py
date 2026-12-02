"""
MailOps Work AI Handoff Module (Phase 6).
Handles sanitized JSON exports for external Work AI analysis and strict
validation + safe import of AI-generated classification results.

Mandatory safety rules:
1. Never export passwords, tokens, client secrets, or unauthorized body content.
2. Validate every imported source_message_id against local SQLite messages.
3. Never allow an imported AI file to approve or execute a migration.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from backend.classifier import LOW_CONFIDENCE_THRESHOLD, _ensure_studio_schema
from backend.config import resolve_project_path
from backend.database import Database, utc_now

EXPORT_SCHEMA_VERSION = "1.0"
MAX_EXPORT_LIMIT = 5000
EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def _redact_email(address: str | None) -> str:
    if not address:
        return ""
    addr = address.strip().lower()
    if "@" not in addr:
        return "[redacted]"
    _, domain = addr.split("@", 1)
    return f"redacted@{domain}"


def _sanitize_text(text: str | None, redact_emails: bool = True, max_len: int = 240) -> str:
    if not text:
        return ""
    cleaned = " ".join(str(text).split())
    if redact_emails:
        cleaned = EMAIL_RE.sub(r"redacted@\2", cleaned)
    return cleaned[:max_len]


def get_handoff_status(db: Database, config: dict[str, Any]) -> dict[str, Any]:
    """Return exportable queue counts and recent AI handoff audit history."""
    with db.connect() as conn:
        _ensure_studio_schema(conn)

        counts = {
            "unclassified": int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS c FROM messages m
                    LEFT JOIN classifications c ON c.message_id = m.id
                    WHERE c.id IS NULL AND m.migration_status != 'migrated'
                    """
                ).fetchone()["c"]
            ),
            "pending_review": int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS c FROM messages m
                    JOIN classifications c ON c.message_id = m.id
                    WHERE c.review_status IN ('pending_review', 'needs_review')
                      AND m.migration_status != 'migrated'
                    """
                ).fetchone()["c"]
            ),
            "low_confidence": int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS c FROM messages m
                    JOIN classifications c ON c.message_id = m.id
                    WHERE c.confidence < ? AND m.migration_status != 'migrated'
                    """,
                    (LOW_CONFIDENCE_THRESHOLD,),
                ).fetchone()["c"]
            ),
            "all_non_migrated": int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM messages WHERE migration_status != 'migrated'"
                ).fetchone()["c"]
            ),
        }

        recent_events = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, created_at, action, entity_id, details_json
                FROM audit_events
                WHERE category = 'ai_handoff'
                ORDER BY id DESC
                LIMIT 12
                """
            ).fetchall()
        ]
        for ev in recent_events:
            try:
                ev["details"] = json.loads(ev.get("details_json") or "{}")
            except json.JSONDecodeError:
                ev["details"] = {}

    exports_dir = resolve_project_path(config["storage"]["exports_dir"])
    return {
        "counts": counts,
        "exports_dir": str(exports_dir),
        "operating_mode": config["mode"]["operating_mode"],
        "recent_events": recent_events,
    }


def export_ai_package(
    db: Database,
    config: dict[str, Any],
    scope: str = "unclassified",
    limit: int = 250,
    redact_addresses: bool = True,
    include_body_preview: bool = False,
) -> dict[str, Any]:
    """Build a sanitized JSON analysis package for an external Work AI and save it to data/exports/."""
    if scope not in ("unclassified", "pending_review", "low_confidence", "all_non_migrated"):
        raise ValueError("Invalid export scope.")

    safe_limit = max(1, min(int(limit), MAX_EXPORT_LIMIT))

    with db.connect() as conn:
        _ensure_studio_schema(conn)

        where_clause = "WHERE m.migration_status != 'migrated'"
        args: list[Any] = []
        if scope == "unclassified":
            where_clause += " AND c.id IS NULL"
        elif scope == "pending_review":
            where_clause += " AND c.review_status IN ('pending_review', 'needs_review')"
        elif scope == "low_confidence":
            where_clause += " AND c.id IS NOT NULL AND c.confidence < ?"
            args.append(LOW_CONFIDENCE_THRESHOLD)

        rows = conn.execute(
            f"""
            SELECT
                m.id, m.source_message_id, m.subject, m.sender_name, m.sender_address,
                m.received_datetime, m.conversation_id, m.has_attachments,
                m.body_preview,
                sf.display_name AS source_folder,
                pf.full_path AS current_proposed_folder,
                c.category AS current_classification,
                c.confidence AS current_confidence
            FROM messages m
            LEFT JOIN classifications c ON c.message_id = m.id
            LEFT JOIN folders sf ON sf.id = m.source_folder_id
            LEFT JOIN folders pf ON pf.id = m.proposed_folder_id
            {where_clause}
            ORDER BY m.received_datetime DESC
            LIMIT ?
            """,
            [*args, safe_limit],
        ).fetchall()

        msg_ids = [int(r["id"]) for r in rows]
        rec_domains: dict[int, list[str]] = {}
        if msg_ids:
            placeholders = ",".join("?" for _ in msg_ids)
            for rr in conn.execute(
                f"SELECT message_id, address FROM recipients WHERE message_id IN ({placeholders})",
                msg_ids,
            ).fetchall():
                mid = int(rr["message_id"])
                addr = (rr["address"] or "").strip().lower()
                dom = addr.split("@", 1)[1] if "@" in addr else ""
                if dom:
                    rec_domains.setdefault(mid, [])
                    if dom not in rec_domains[mid]:
                        rec_domains[mid].append(dom)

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
            r["full_path"]
            for r in conn.execute(
                "SELECT full_path FROM folders WHERE folder_type = 'proposed' ORDER BY full_path ASC"
            ).fetchall()
        ]

        messages_out: list[dict[str, Any]] = []
        for r in rows:
            mid = int(r["id"])
            sender_addr = (r["sender_address"] or "").strip().lower()
            sender_domain = sender_addr.split("@", 1)[1] if "@" in sender_addr else ""
            item: dict[str, Any] = {
                "source_message_id": r["source_message_id"],
                "subject": _sanitize_text(r["subject"], redact_emails=redact_addresses, max_len=240),
                "sender_domain": sender_domain,
                "sender": _redact_email(sender_addr) if redact_addresses else sender_addr,
                "recipient_domains": rec_domains.get(mid, [])[:10],
                "received_datetime": r["received_datetime"],
                "source_folder": r["source_folder"] or "",
                "conversation_id": r["conversation_id"] or "",
                "has_attachments": bool(r["has_attachments"]),
                "current_classification": r["current_classification"],
                "current_confidence": r["current_confidence"],
                "current_proposed_folder": r["current_proposed_folder"],
            }
            if include_body_preview:
                item["sanitized_body_preview"] = _sanitize_text(
                    r["body_preview"], redact_emails=True, max_len=200
                )
            messages_out.append(item)

        package = {
            "schema_version": EXPORT_SCHEMA_VERSION,
            "package_type": "mailops_ai_export",
            "exported_at": utc_now(),
            "scope": scope,
            "sanitization_policy": {
                "addresses_redacted": bool(redact_addresses),
                "body_preview_included": bool(include_body_preview),
                "credentials_excluded": True,
            },
            "ai_instructions": {
                "task": (
                    "Classify each message in 'messages' using available_categories and "
                    "available_proposed_folders. Return ONLY valid JSON matching expected_import_schema."
                ),
                "rules": [
                    "Preserve every source_message_id character-for-character.",
                    "confidence must be a float between 0.0 and 1.0.",
                    "Set review_status to 'needs_review' when confidence < 0.70, else 'pending_review'.",
                    "Never mark messages as approved for migration.",
                ],
                "expected_import_schema": {
                    "schema_version": EXPORT_SCHEMA_VERSION,
                    "package_type": "mailops_ai_import",
                    "results": [
                        {
                            "source_message_id": "<exact source_message_id from export>",
                            "suggested_classification": "<category name>",
                            "proposed_destination_folder": "<full_path or null>",
                            "confidence": 0.85,
                            "reasoning": "<concise rationale citing signals>",
                            "review_status": "pending_review",
                        }
                    ],
                },
            },
            "available_categories": categories,
            "available_proposed_folders": proposed_folders,
            "message_count": len(messages_out),
            "messages": messages_out,
        }

        exports_dir = resolve_project_path(config["storage"]["exports_dir"])
        exports_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        filename = f"mailops-ai-export-{scope}-{stamp}.json"
        out_path = exports_dir / filename
        out_path.write_text(json.dumps(package, indent=2), encoding="utf-8", newline="\n")

        db.log_audit(
            conn,
            category="ai_handoff",
            action="export_ai_package",
            entity_type="export_file",
            entity_id=filename,
            details={
                "scope": scope,
                "message_count": len(messages_out),
                "addresses_redacted": bool(redact_addresses),
                "body_preview_included": bool(include_body_preview),
            },
        )

    return {
        "filename": filename,
        "saved_path": str(out_path),
        "message_count": len(messages_out),
        "package": package,
    }


def _extract_results_list(raw_payload: Any) -> list[dict[str, Any]]:
    if isinstance(raw_payload, list):
        return raw_payload
    if isinstance(raw_payload, dict):
        if isinstance(raw_payload.get("results"), list):
            return raw_payload["results"]
        if isinstance(raw_payload.get("classifications"), list):
            return raw_payload["classifications"]
    raise ValueError("Import JSON must be a list of results or an object containing a 'results' array.")


def _validate_results(
    conn: Any,
    raw_payload: Any,
    protect_approved: bool = True,
) -> dict[str, Any]:
    """Validate every AI classification record against SQLite without mutating data."""
    records = _extract_results_list(raw_payload)
    if not records:
        raise ValueError("Import JSON contains zero classification records.")

    folder_by_path: dict[str, tuple[int, str]] = {}
    folder_by_name: dict[str, tuple[int, str]] = {}
    folder_by_id: dict[int, tuple[int, str]] = {}
    for fr in conn.execute(
        "SELECT id, display_name, full_path FROM folders WHERE folder_type = 'proposed'"
    ).fetchall():
        fid = int(fr["id"])
        fp = fr["full_path"]
        dn = fr["display_name"]
        folder_by_id[fid] = (fid, fp)
        folder_by_path[fp.strip().lower()] = (fid, fp)
        folder_by_name.setdefault(dn.strip().lower(), (fid, fp))

    cat_folder_map = {
        r["category"].strip().lower(): (int(r["folder_id"]), r["full_path"])
        for r in conn.execute(
            """
            SELECT m.category, m.folder_id, f.full_path
            FROM folder_category_mappings m
            JOIN folders f ON f.id = m.folder_id
            WHERE f.folder_type = 'proposed'
            """
        ).fetchall()
    }

    candidate_ids = list(
        {
            str(item.get("source_message_id") or "").strip()
            for item in records
            if isinstance(item, dict) and str(item.get("source_message_id") or "").strip()
        }
    )
    db_messages: dict[str, dict[str, Any]] = {}
    for idx in range(0, len(candidate_ids), 500):
        chunk = candidate_ids[idx : idx + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT
                m.id, m.source_message_id, m.subject, m.migration_status,
                c.review_status AS existing_review_status
            FROM messages m
            LEFT JOIN classifications c ON c.message_id = m.id
            WHERE m.source_message_id IN ({placeholders})
            """,
            chunk,
        ).fetchall()
        for r in rows:
            db_messages[r["source_message_id"]] = dict(r)

    valid_items: list[dict[str, Any]] = []
    skipped_items: list[dict[str, Any]] = []
    error_items: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()
    coerced_review_count = 0
    unmatched_folder_count = 0

    for idx, rec in enumerate(records, start=1):
        if not isinstance(rec, dict):
            error_items.append({"row": idx, "source_message_id": "", "reason": "Record must be a JSON object."})
            continue

        src_id = str(rec.get("source_message_id") or "").strip()
        if not src_id:
            error_items.append({"row": idx, "source_message_id": "", "reason": "Missing source_message_id."})
            continue

        if src_id in seen_ids:
            error_items.append(
                {"row": idx, "source_message_id": src_id, "reason": "Duplicate source_message_id in import file."}
            )
            continue
        seen_ids.add(src_id)

        msg = db_messages.get(src_id)
        if not msg:
            error_items.append(
                {
                    "row": idx,
                    "source_message_id": src_id,
                    "reason": "Unknown source_message_id — not found in local SQLite database.",
                }
            )
            continue

        if msg["migration_status"] == "migrated":
            skipped_items.append(
                {"row": idx, "source_message_id": src_id, "reason": "Message already migrated (protected)."}
            )
            continue

        if protect_approved and (
            msg["migration_status"] == "approved"
            or msg["existing_review_status"] in ("approved", "overridden")
        ):
            skipped_items.append(
                {
                    "row": idx,
                    "source_message_id": src_id,
                    "reason": "Existing human-approved or manually overridden classification (protected).",
                }
            )
            continue

        category = " ".join(str(rec.get("suggested_classification") or "").strip().split())
        if not category:
            error_items.append(
                {"row": idx, "source_message_id": src_id, "reason": "Missing suggested_classification."}
            )
            continue

        try:
            confidence = float(rec.get("confidence"))
        except (TypeError, ValueError):
            error_items.append(
                {"row": idx, "source_message_id": src_id, "reason": "confidence must be a number between 0.0 and 1.0."}
            )
            continue

        if confidence < 0.0 or confidence > 1.0:
            error_items.append(
                {"row": idx, "source_message_id": src_id, "reason": f"confidence ({confidence}) out of range [0.0, 1.0]."}
            )
            continue
        confidence = round(confidence, 2)

        reasoning = str(rec.get("reasoning") or "").strip()
        if not reasoning:
            error_items.append(
                {"row": idx, "source_message_id": src_id, "reason": "Missing reasoning / rationale."}
            )
            continue

        requested_status = str(rec.get("review_status") or "pending_review").strip().lower()
        enforced_status = "needs_review" if confidence < LOW_CONFIDENCE_THRESHOLD else "pending_review"
        if requested_status not in ("pending_review", "needs_review", ""):
            coerced_review_count += 1

        raw_dest = rec.get("proposed_destination_folder")
        matched_folder_id: int | None = None
        matched_folder_path: str | None = None
        if raw_dest not in (None, ""):
            if isinstance(raw_dest, int) and raw_dest in folder_by_id:
                matched_folder_id, matched_folder_path = folder_by_id[raw_dest]
            else:
                key = str(raw_dest).strip().lower()
                if key in folder_by_path:
                    matched_folder_id, matched_folder_path = folder_by_path[key]
                elif key in folder_by_name:
                    matched_folder_id, matched_folder_path = folder_by_name[key]
                else:
                    unmatched_folder_count += 1
        if matched_folder_id is None and category.lower() in cat_folder_map:
            matched_folder_id, matched_folder_path = cat_folder_map[category.lower()]

        valid_items.append(
            {
                "row": idx,
                "message_id": int(msg["id"]),
                "source_message_id": src_id,
                "subject": msg["subject"] or "(No Subject)",
                "suggested_classification": category,
                "proposed_folder_id": matched_folder_id,
                "proposed_destination_folder": matched_folder_path,
                "confidence": confidence,
                "reasoning": reasoning[:1000],
                "review_status": enforced_status,
            }
        )

    if coerced_review_count > 0:
        warnings.append(
            f"{coerced_review_count} record(s) requested an auto-approved status and were safely downgraded to human review."
        )
    if unmatched_folder_count > 0:
        warnings.append(
            f"{unmatched_folder_count} record(s) referenced a destination folder not found in Folder Architect."
        )

    return {
        "total_records": len(records),
        "valid_count": len(valid_items),
        "skipped_count": len(skipped_items),
        "error_count": len(error_items),
        "warnings": warnings,
        "valid_items": valid_items,
        "skipped_items": skipped_items,
        "error_items": error_items,
    }


def validate_ai_import(
    db: Database,
    raw_payload: Any,
    protect_approved: bool = True,
) -> dict[str, Any]:
    """Dry-run validation of an AI import payload (no DB writes)."""
    with db.connect() as conn:
        _ensure_studio_schema(conn)
        report = _validate_results(conn, raw_payload, protect_approved=protect_approved)
        return {
            "total_records": report["total_records"],
            "valid_count": report["valid_count"],
            "skipped_count": report["skipped_count"],
            "error_count": report["error_count"],
            "warnings": report["warnings"],
            "preview_valid": report["valid_items"][:25],
            "preview_skipped": report["skipped_items"][:25],
            "preview_errors": report["error_items"][:50],
        }


def commit_ai_import(
    db: Database,
    raw_payload: Any,
    protect_approved: bool = True,
    source_filename: str = "uploaded.json",
) -> dict[str, Any]:
    """Validate and commit AI classification results into SQLite. Never approves migration."""
    now = utc_now()
    with db.connect() as conn:
        _ensure_studio_schema(conn)
        report = _validate_results(conn, raw_payload, protect_approved=protect_approved)
        valid_items = report["valid_items"]
        if not valid_items:
            raise ValueError("No valid records to import. Fix validation errors first.")

        inserted = 0
        updated = 0
        for item in valid_items:
            mid = item["message_id"]
            existing = conn.execute(
                "SELECT id FROM classifications WHERE message_id = ?", (mid,)
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE classifications
                    SET category = ?, confidence = ?, rationale = ?,
                        review_status = ?, source = 'ai_import',
                        suggested_folder_id = ?, updated_at = ?
                    WHERE message_id = ?
                    """,
                    (
                        item["suggested_classification"],
                        item["confidence"],
                        item["reasoning"],
                        item["review_status"],
                        item["proposed_folder_id"],
                        now,
                        mid,
                    ),
                )
                updated += 1
            else:
                conn.execute(
                    """
                    INSERT INTO classifications (
                        message_id, category, confidence, rationale,
                        review_status, source, suggested_folder_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'ai_import', ?, ?, ?)
                    """,
                    (
                        mid,
                        item["suggested_classification"],
                        item["confidence"],
                        item["reasoning"],
                        item["review_status"],
                        item["proposed_folder_id"],
                        now,
                        now,
                    ),
                )
                inserted += 1

            if item["proposed_folder_id"] is not None:
                conn.execute(
                    """
                    UPDATE messages
                    SET proposed_folder_id = ?, updated_at = ?
                    WHERE id = ? AND migration_status NOT IN ('approved', 'migrated')
                    """,
                    (item["proposed_folder_id"], now, mid),
                )

        db.log_audit(
            conn,
            category="ai_handoff",
            action="import_ai_results",
            entity_type="import_file",
            entity_id=source_filename[:120],
            details={
                "total_records": report["total_records"],
                "inserted": inserted,
                "updated": updated,
                "skipped": report["skipped_count"],
                "errors": report["error_count"],
                "protect_approved": protect_approved,
            },
        )

        return {
            "total_records": report["total_records"],
            "imported_count": inserted + updated,
            "inserted": inserted,
            "updated": updated,
            "skipped_count": report["skipped_count"],
            "error_count": report["error_count"],
            "warnings": report["warnings"],
        }


def generate_demo_ai_sample(db: Database, limit: int = 15) -> dict[str, Any]:
    """Generate a realistic sample Work AI response matching real DB source_message_ids for testing."""
    safe_limit = max(1, min(int(limit), 50))
    with db.connect() as conn:
        _ensure_studio_schema(conn)
        rows = conn.execute(
            """
            SELECT m.source_message_id, m.subject
            FROM messages m
            LEFT JOIN classifications c ON c.message_id = m.id
            WHERE m.migration_status != 'migrated'
            ORDER BY CASE WHEN c.id IS NULL THEN 0 ELSE 1 END ASC, m.received_datetime DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()

        folders = [
            r["full_path"]
            for r in conn.execute(
                "SELECT full_path FROM folders WHERE folder_type = 'proposed' ORDER BY full_path ASC"
            ).fetchall()
        ]
        default_folder = folders[0] if folders else None

        samples: list[dict[str, Any]] = []
        for idx, r in enumerate(rows):
            subj = (r["subject"] or "").lower()
            if any(k in subj for k in ("invoice", "budget", "po", "quote", "expense")):
                cat, conf, reason = "Finance & Procurement", 0.91, "Work AI: financial/invoice terminology in subject."
            elif any(k in subj for k in ("audit", "policy", "compliance", "security")):
                cat, conf, reason = "Compliance & Audit", 0.89, "Work AI: compliance and governance signals."
            elif any(k in subj for k in ("incident", "outage", "ticket", "server", "alert")):
                cat, conf, reason = "IT & Operations", 0.86, "Work AI: operational incident/infrastructure pattern."
            elif any(k in subj for k in ("contract", "vendor", "renewal", "sla")):
                cat, conf, reason = "Vendor Management", 0.84, "Work AI: vendor/contractual subject signals."
            else:
                cat = "Project Operations"
                conf = 0.64 if idx % 3 == 0 else 0.78
                reason = "Work AI: general operational thread; flagged for reviewer confirmation."

            samples.append(
                {
                    "source_message_id": r["source_message_id"],
                    "suggested_classification": cat,
                    "proposed_destination_folder": default_folder,
                    "confidence": conf,
                    "reasoning": reason,
                    "review_status": "needs_review" if conf < LOW_CONFIDENCE_THRESHOLD else "pending_review",
                }
            )

        return {
            "schema_version": EXPORT_SCHEMA_VERSION,
            "package_type": "mailops_ai_import",
            "generated_for_demo_testing": True,
            "results": samples,
        }
