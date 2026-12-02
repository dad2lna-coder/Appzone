"""Phase 11: confirm filed messages are still in the destination folder."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.database import utc_now
from backend.outlook_client import verify_saved_items

ROOT_DIR = Path(__file__).resolve().parent.parent
EXPORT_DIR = ROOT_DIR / "data" / "exports"


def verify_batch(db: Any, batch_id: int, dest_store: str) -> dict[str, Any]:
    dest_store = dest_store.strip()
    if not dest_store:
        return {"ok": False, "error": "Choose the destination mailbox before verification."}
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT o.id, o.destination_message_id, m.subject
            FROM migration_operations o
            JOIN messages m ON m.id = o.message_id
            WHERE o.batch_id = ?
              AND o.operation_status = 'succeeded'
              AND o.verification_status = 'pending'
              AND o.destination_message_id IS NOT NULL
              AND o.destination_message_id != ''
            ORDER BY o.id
            LIMIT 25
            """,
            (batch_id,),
        ).fetchall()
    if not rows:
        return {"ok": True, "batch_id": batch_id, "verified": 0, "mismatched": 0, "note": "Nothing is waiting to be verified."}
    checked = verify_saved_items(
        dest_store,
        [{"entry_id": row["destination_message_id"], "subject": row["subject"]} for row in rows],
    )
    if not checked.get("ok"):
        return checked
    by_id = {str(item.get("entry_id") or ""): item for item in checked.get("results") or []}
    verified = 0
    mismatched = 0
    now = utc_now()
    with db.connect() as conn:
        for row in rows:
            item = by_id.get(row["destination_message_id"], {})
            if item.get("ok") and item.get("subject_match"):
                verified += 1
                state = "passed"
                op = "verified"
            else:
                mismatched += 1
                state = "mismatch" if item.get("ok") else "failed"
                op = "succeeded"
            conn.execute(
                """
                UPDATE migration_operations
                SET verification_status = ?, verified_at = ?, operation_status = ?,
                    last_error = ?
                WHERE id = ?
                """,
                (state, now, op, None if state == "passed" else str(item.get("error") or "Subject did not match."), row["id"]),
            )
    return {"ok": mismatched == 0, "batch_id": batch_id, "verified": verified, "mismatched": mismatched}


def export_manifest(db: Any, batch_id: int) -> dict[str, Any]:
    with db.connect() as conn:
        batch = conn.execute("SELECT * FROM migration_batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            return {"ok": False, "error": "Batch not found."}
        ops = conn.execute(
            """
            SELECT o.operation_status, o.verification_status, o.metadata_notes AS folder_path,
                   o.destination_message_id, o.last_error, m.subject, m.sender_address
            FROM migration_operations o
            JOIN messages m ON m.id = o.message_id
            WHERE o.batch_id = ?
            ORDER BY o.id
            """,
            (batch_id,),
        ).fetchall()
    payload = {
        "batch": {key: batch[key] for key in batch.keys()},
        "operations": [dict(row) for row in ops],
    }
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = EXPORT_DIR / f"migration-batch-{batch_id}.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    with db.connect() as conn:
        conn.execute(
            "UPDATE migration_batches SET manifest_path = ?, updated_at = ? WHERE id = ?",
            (str(path), utc_now(), batch_id),
        )
    return {"ok": True, "filename": path.name, "payload": payload}
