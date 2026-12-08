"""Run every html-digester check. From apps/html-digester: python tests/run_all.py"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
DIGEST = ROOT / "digest.py"

# fixture -> (analyze exit code, apply exit code). 1 = verify: FAIL on purpose.
EXPECTED = {
    "already-split.html": (2, 2),
    "asi.html": (0, 0),
    "base.html": (0, 1),
    "cp1252.html": (0, 0),
    "emoji.html": (0, 0),
    "kinds.html": (0, 0),
    "long.html": (0, 0),
    "missing.html": (0, 1),
    "module-import.html": (2, 2),
    "oddbyte.html": (0, 0),
    "refused.html": (2, 2),
    "regex.html": (0, 0),
    "sample.html": (0, 0),
    "relative/page.html": (0, 0),
    "relative/gt.html": (0, 0),
}

failures: list[str] = []


def run(work: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(DIGEST), *args],
        cwd=work,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def check(ok: bool, label: str) -> None:
    print(("ok   " if ok else "FAIL ") + label)
    if not ok:
        failures.append(label)


def copy_fixtures(work: Path) -> None:
    for path in TESTS.iterdir():
        if path.is_file() and path.suffix.lower() in (".html", ".png"):
            shutil.copy2(path, work / path.name)
    shutil.copytree(TESTS / "relative", work / "relative")


def fixtures(work: Path) -> None:
    for rel, (want_analyze, want_apply) in EXPECTED.items():
        got_analyze = run(work, "analyze", rel).returncode
        got_apply = run(work, "apply", rel).returncode
        check(
            (got_analyze, got_apply) == (want_analyze, want_apply),
            f"{rel}: analyze={got_analyze} apply={got_apply} (want {want_analyze}/{want_apply})",
        )


def guard(work: Path) -> None:
    out = work / "sample.digest"
    check((out / ".digest-manifest.json").is_file(), "apply writes .digest-manifest.json")
    check(run(work, "apply", "sample.html").returncode == 0, "re-apply of an unedited split works")
    main_js = sorted((out / "js").glob("*.js"))[0]
    edited_rel = f"js/{main_js.name}"
    main_js.write_text(main_js.read_text(encoding="utf-8") + "\n// my edit\n", encoding="utf-8")
    refused = run(work, "apply", "sample.html")
    check(refused.returncode == 2 and edited_rel in refused.stderr, "apply refuses after a split file is edited")
    check("// my edit" in main_js.read_text(encoding="utf-8"), "edited file is left alone")
    check(run(work, "apply", "sample.html", "--force").returncode == 0, "apply --force overwrites")
    check("// my edit" not in main_js.read_text(encoding="utf-8"), "--force rewrote the edited file")
    (out / "js" / "extra.js").write_text("// added\n", encoding="utf-8")
    check(run(work, "apply", "sample.html").returncode == 2, "apply refuses when a file was added to js/")
    run(work, "apply", "sample.html", "--force")
    (out / ".digest-manifest.json").unlink()
    check(run(work, "apply", "sample.html").returncode == 2, "apply refuses split output without a manifest")


def module_code(work: Path) -> None:
    proc = run(work, "analyze", "module-import.html")
    check(proc.returncode == 2 and "ES module" in proc.stderr, "analyze refuses an inline script with a top-level import")
    check(not (work / "module-import.digest").exists(), "no output folder for a refused module script")


def emoji(work: Path) -> None:
    source = (work / "emoji.html").read_text(encoding="utf-8")
    out = "".join(path.read_text(encoding="utf-8") for path in sorted((work / "emoji.digest" / "js").glob("*.js")))
    for piece in (
        'function cheer(name) {\n  return "🎉🎉 " + name + " 😀";\n}',
        "function plain(x) {\n  return x + 1;\n}",
        'const wave = (who) => "👋 " + who;',
        'var banner = "😀 hello 🎉";',
    ):
        assert piece in source
        check(piece in out, f"emoji: split output has {piece.splitlines()[0]!r} exactly")


def quoted_gt(work: Path) -> None:
    page = (work / "relative" / "gt.digest" / "index.html").read_text(encoding="utf-8")
    check('<img onclick="if(a>b)go()" src="../img/logo.png"' in page, "a quoted > does not stop src rewriting")
    check("""title='x > y' src="../frames/inner.html\"""" in page, "a quoted > in single quotes does not stop src rewriting either")


def harvest_checks() -> None:
    proc = subprocess.run([sys.executable, str(TESTS / "check_harvest.py")], cwd=ROOT, capture_output=True, text=True)
    check(proc.returncode == 0, "tests/check_harvest.py")
    if proc.returncode != 0:
        print(proc.stdout[-2000:] + proc.stderr[-2000:])


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        copy_fixtures(work)
        fixtures(work)
        guard(work)
        quoted_gt(work)
        module_code(work)
        emoji(work)
    harvest_checks()
    print(f"{len(failures)} failure(s)" if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
