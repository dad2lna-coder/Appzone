"""Harvest checks. Run from apps/html-digester: python tests/check_harvest.py"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import digest  # noqa: E402
import harvest  # noqa: E402

SAMPLE_HASH = "54a861de476d517459d3388625c25aa08f68e6b96dc10e7aa8263dc0b713db11"
KINDS_HASH = "606876a5e140422e59447c5b75c11e50e8c6f6490d0951a31ff4adde01f2e3e6"


def main() -> None:
    os.chdir(ROOT)
    checks = [analyze_unchanged, folder_bin, sample_bin, kinds_bin, cli]
    for check in checks:
        check()
        print(f"ok {check.__name__}")
    print("harvest checks passed")


def analyze_unchanged() -> None:
    for path, expected in (
        (Path("tests/sample.html"), SAMPLE_HASH),
        (Path("tests/kinds.html"), KINDS_HASH),
    ):
        raw, html = digest.read_html(path)
        model = digest.build_model(path, raw, html, digest.parse_html(html))
        model.pop("generatedAt", None)
        model.pop("source", None)
        digest_hash = hashlib.sha256(json.dumps(model, sort_keys=True).encode()).hexdigest()
        assert digest_hash == expected, path


def folder_bin() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "snippets"
        code = harvest.cmd_harvest(["tests/harvest", "--out", str(out)])
        assert code == 0, code
        files = sorted(path.relative_to(out).as_posix() for path in out.rglob("*.js"))
        assert files == [
            "dom/showPanel.js",
            "files/toCsv.js",
            "misc/add.js",
            "misc/marker.js",
            "misc/pad__one.js",
            "misc/pad__two.js",
            "text/label__one.js",
            "text/label__two.js",
        ], files
        to_csv = read_snippet(out / "files" / "toCsv.js")
        assert "Builds a CSV line from cells." in to_csv[0]
        assert "(guessed)" not in to_csv[0]
        assert "Source: tests/harvest/one.js:2" in to_csv[0]
        assert "Source: tests/harvest/two.js:1" in to_csv[0]
        assert to_csv[1] == 'function toCsv(cells) {\n  return cells.join(",");\n}'
        assert "import " not in to_csv[0] and not to_csv[1].lstrip().startswith("import")
        added = read_snippet(out / "misc" / "add.js")
        assert "Adds. (guessed)" in added[0]
        assert "Params: a, b" in added[0]
        assert "Portability: standalone" in added[0]
        assert "Source: tests/harvest/one.js:6" in added[0]
        assert "Source: tests/harvest/two.js:5" in added[0]
        assert "// sum" not in added[1]
        assert added[1] == "function add(a, b) {\n  return a + b;\n}"
        pad_one = read_snippet(out / "misc" / "pad__one.js")
        pad_two = read_snippet(out / "misc" / "pad__two.js")
        assert "Shifts a number up." in pad_one[0]
        assert "(guessed)" not in pad_one[0]
        assert "Pad. (guessed)" in pad_two[0]
        assert "return n + 1;" in pad_one[1]
        assert "return n + 2;" in pad_two[1]
        label_one = read_snippet(out / "text" / "label__one.js")
        label_two = read_snippet(out / "text" / "label__two.js")
        assert label_one[1] == "const label = (s) => s.trim();"
        assert label_two[1] == "var label = function (s) {\n  return s.trim();\n};"
        assert "Params: s" in label_two[0]
        assert "Portability: standalone" in label_one[0] and "Portability: standalone" in label_two[0]
        panel = read_snippet(out / "dom" / "showPanel.js")
        assert "Portability: needs: document, #panel" in panel[0]
        assert 'document.getElementById("panel")' in panel[1]
        marker = read_snippet(out / "misc" / "marker.js")
        assert "Returns: number" in marker[0]
        assert "function marker()" in marker[1]
        index = (out / "INDEX.md").read_text(encoding="utf-8")
        assert "## files" in index and "## dom" in index and "## text" in index
        assert index.index("standalone") < index.index("needs:")
        misc = section(index, "misc")
        names = [line.split("|")[1].strip() for line in misc.splitlines() if line.startswith("| ") and "Function" not in line and "---" not in line]
        assert names == ["add", "marker", "pad", "pad"], names
        assert "bad.js" not in index


def sample_bin() -> None:
    sample = Path("tests/sample.html")
    before = sample.read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "snippets"
        assert harvest.cmd_harvest([str(sample), "--out", str(out)]) == 0
        files = list(out.rglob("*.js"))
        assert len(files) == 28, len(files)
        escape = read_snippet(out / "text" / "escapeHtml.js")
        assert "Portability: standalone" in escape[0]
        assert "Escapes HTML. (guessed)" in escape[0]
        assert "Params: value" in escape[0]
        assert escape[1] in sample.read_text(encoding="utf-8")
        assert escape[1].lstrip().startswith("function escapeHtml")
        formatted = read_snippet(out / "text" / "formatName.js")
        assert "var formatName = function (person)" in formatted[1]
        assert formatted[1] in sample.read_text(encoding="utf-8")
        assert "Portability: standalone" in formatted[0]
        title = read_snippet(out / "text" / "pageTitle.js")
        assert "needs: APP_BUILD" in title[0]
        assert "Returns: string" in title[0]
        index = (out / "INDEX.md").read_text(encoding="utf-8")
        text = section(index, "text")
        rows = table_rows(text)
        standalone = [row[0] for row in rows if row[2] == "standalone"]
        rest = [row[0] for row in rows if row[2] != "standalone"]
        assert standalone and rows[:len(standalone)] == [row for row in rows if row[2] == "standalone"]
        assert "escapeHtml" in standalone and "formatName" in standalone
        assert "pageTitle" in rest
        assert "Box" not in index
    assert sample.read_bytes() == before


def kinds_bin() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "snippets"
        assert harvest.cmd_harvest(["tests/kinds.html", "--out", str(out)]) == 0
        files = sorted(path.relative_to(out).as_posix() for path in out.rglob("*.js"))
        assert "Box" not in " ".join(files)
        assert len(files) == 6, files
        arrow = read_snippet(out / "misc" / "arrow.js")
        assert arrow[1] == "var arrow = (n) => n + 1;"
        assert "Params: n" in arrow[0]
        assert "Portability: standalone" in arrow[0]
        label = read_snippet(out / "text" / "label.js")
        assert 'return "ok";' in label[1]
        assert "Returns: string" in label[0]
        real = read_snippet(out / "dom" / "real.js")
        assert "Portability: needs: document, #panel, arrow, label" in real[0]
        fourth = read_snippet(out / "misc" / "fourth.js")
        assert "Returns: number" in fourth[0]


def cli() -> None:
    missing = subprocess.run(
        [sys.executable, "digest.py", "harvest"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert missing.returncode == 2, missing.returncode
    assert "harvest" in missing.stderr
    help_text = subprocess.run(
        [sys.executable, "digest.py", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert help_text.returncode == 0
    assert "harvest" in help_text.stdout
    analyze = subprocess.run(
        [sys.executable, "digest.py", "analyze"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert analyze.returncode == 2


def read_snippet(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8")
    marker = "\n */\n"
    at = text.find(marker)
    assert at > 0, path
    header = text[:at + len("\n */")]
    body = text[at + len(marker):]
    if body.endswith("\n"):
        body = body[:-1]
    return header, body


def section(index: str, name: str) -> str:
    start = index.index(f"## {name}")
    rest = index[start + 1:]
    nxt = rest.find("\n## ")
    return index[start:] if nxt < 0 else index[start:start + 1 + nxt]


def table_rows(section_text: str) -> list[list[str]]:
    rows = []
    for line in section_text.splitlines():
        if not line.startswith("| ") or "Function" in line or line.startswith("| ---"):
            continue
        cells = [part.strip() for part in line.strip("|").split("|")]
        rows.append(cells)
    return rows


if __name__ == "__main__":
    main()
