r"""
MailOps Recovery & Diagnostics Script
1. Checks backend Python files for syntax errors and prints what broke.
2. Restores original files from the earliest data/backups/pre_phase7_* backup.
3. Verifies the restored files compile cleanly.
"""

import ast
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKUP_ROOT = ROOT / "data" / "backups"


def check_syntax(rel_path: str) -> bool:
    p = ROOT / rel_path
    if not p.exists():
        print(f"[SKIP] {rel_path} not found")
        return True
    try:
        ast.parse(p.read_text(encoding="utf-8"), filename=rel_path)
        print(f"[OK]   {rel_path} syntax valid")
        return True
    except SyntaxError as exc:
        print(f"[FAIL] {rel_path} line {exc.lineno}: {exc.msg}")
        if exc.text:
            print(f"       >> {exc.text.strip()}")
        return False


def main() -> None:
    print("=== 1. Diagnosing Current Files ===")
    for rel in ("backend/main.py", "backend/classifier.py", "backend/graph_client.py"):
        check_syntax(rel)

    print("\n=== 2. Locating Pre-Phase-7 Backup ===")
    backups = sorted(BACKUP_ROOT.glob("pre_phase7_*")) if BACKUP_ROOT.exists() else []
    if not backups:
        print("[WARN] No pre_phase7_* backup folder found under data/backups/.")
        sys.exit(1)

    # Pick the earliest pre_phase7_* backup so we restore the clean pre-patch originals
    source_backup = backups[0]
    print(f"[INFO] Restoring from: {source_backup.relative_to(ROOT)}")

    restored = 0
    for src in source_backup.rglob("*"):
        if src.is_file():
            rel = src.relative_to(source_backup)
            dest = ROOT / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            print(f"[RESTORED] {rel}")
            restored += 1

    print(f"\n=== 3. Verifying Restored Files ({restored} restored) ===")
    all_ok = True
    for rel in ("backend/main.py", "backend/classifier.py"):
        if not check_syntax(rel):
            all_ok = False

    if all_ok:
        print("\n[SUCCESS] MailOps restored to pre-Phase-7 state. Restart with .\\start_mailops.bat")
    else:
        print("\n[WARN] One or more restored files still have syntax errors. Share the output above.")


if __name__ == "__main__":
    main()
