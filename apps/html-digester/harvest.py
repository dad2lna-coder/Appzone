"""Copy top-level functions into a parts bin. Nothing here is imported."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import digest

# Edit this dict to change categories.
# A keyword matches the function name (split on camelCase) always.
# It matches the source only when it is 6 characters or longer and stands
# alone, so "string" does not fire inside "stringify".
CATEGORY_RULES = {
    "text": ["text", "string", "trim", "escape", "slug", "html", "title", "label", "format", "upper", "lower", "name"],
    "dates": ["date", "time", "dayjs", "moment", "stamp", "calendar", "weekday", "month", "year"],
    "numbers": ["number", "count", "sum", "total", "avg", "percent", "round", "calc", "parsefloat", "parseint"],
    "tables": ["table", "tbody", "thead", "cell", "grid", "column"],
    "files": ["file", "csv", "excel", "xlsx", "xls", "sheet", "spreadsheet", "download", "upload", "blob"],
    "dom": ["dom", "render", "element", "classlist", "innerhtml", "textcontent", "queryselector", "getelementbyid", "document", "show", "hide", "highlight"],
    "storage": ["storage", "localstorage", "sessionstorage", "cookie", "indexeddb", "save", "load", "draft", "cache", "persist"],
    "network": ["fetch", "ajax", "http", "xhr", "socket", "websocket", "request"],
    "events": ["event", "click", "handler", "listen", "keydown", "keyup", "submit", "drag", "pointer", "onchange", "oninput"],
    "misc": [],
}

LANGUAGE = {
    "AggregateError", "Array", "ArrayBuffer", "BigInt", "BigInt64Array", "BigUint64Array",
    "Boolean", "DataView", "Date", "Error", "EvalError", "Float32Array", "Float64Array",
    "Function", "Infinity", "Int16Array", "Int32Array", "Int8Array", "Intl", "JSON",
    "Map", "Math", "NaN", "Number", "Object", "Promise", "Proxy", "RangeError",
    "ReferenceError", "Reflect", "RegExp", "Set", "String", "Symbol", "SyntaxError",
    "TypeError", "URIError", "Uint16Array", "Uint32Array", "Uint8Array", "Uint8ClampedArray",
    "WeakMap", "WeakSet", "arguments", "decodeURI", "decodeURIComponent", "encodeURI",
    "encodeURIComponent", "escape", "eval", "isFinite", "isNaN", "parseFloat", "parseInt",
    "undefined", "unescape",
}

# Browser globals every page has. They do not make a function less portable.
WEB_GLOBALS = {
    "document", "window", "console", "localStorage", "sessionStorage", "fetch", "location", "navigator",
    "setTimeout", "setInterval", "clearTimeout", "clearInterval", "alert", "confirm", "prompt",
    "globalThis", "self", "history", "performance", "crypto", "indexedDB", "atob", "btoa",
    "requestAnimationFrame", "cancelAnimationFrame", "queueMicrotask", "structuredClone",
    "getComputedStyle", "matchMedia", "AbortController", "Blob", "CustomEvent", "DOMParser", "Event",
    "File", "FileReader", "FormData", "Headers", "HTMLElement", "Image", "IntersectionObserver",
    "MutationObserver", "Node", "Request", "ResizeObserver", "Response", "TextDecoder", "TextEncoder",
    "URL", "URLSearchParams", "WebSocket", "Worker", "XMLHttpRequest",
}
BUILT_IN = LANGUAGE | WEB_GLOBALS

VERBS = {
    "add": "Adds",
    "build": "Builds",
    "calc": "Calculates",
    "clear": "Clears",
    "compute": "Computes",
    "create": "Creates",
    "delete": "Deletes",
    "escape": "Escapes",
    "filter": "Filters",
    "find": "Finds",
    "format": "Formats",
    "get": "Gets",
    "has": "Checks",
    "hide": "Hides",
    "init": "Initializes",
    "is": "Checks",
    "load": "Loads",
    "make": "Makes",
    "parse": "Parses",
    "remove": "Removes",
    "render": "Renders",
    "save": "Saves",
    "set": "Sets",
    "show": "Shows",
    "sort": "Sorts",
    "update": "Updates",
    "validate": "Validates",
}

ACRONYMS = {"html": "HTML", "csv": "CSV", "xml": "XML", "json": "JSON", "url": "URL", "id": "ID", "dom": "DOM"}

HARVEST_KINDS = {"function_declaration", "function_expression", "arrow_function"}
SKIP_DIRS = {"node_modules", ".git"}
# Skipped inside a folder input unless --include-vendor / --include-tests. A folder named directly is always read.
VENDOR_DIRS = {"vendor"}
TEST_DIRS = {"tests"}


def cmd_harvest(argv: list[str]) -> int:
    out_dir, target, error, include = parse_args(argv)
    if error:
        print(digest.USAGE.strip(), file=sys.stderr)
        print(error, file=sys.stderr)
        return 2
    if not target.exists():
        print(f"Not found: {target}", file=sys.stderr)
        return 2
    if target.is_file() and target.suffix.lower() not in {".html", ".htm", ".js"}:
        print("Expected an .html, .htm, or .js file, or a folder.", file=sys.stderr)
        return 2
    if out_dir.exists() and not out_dir.is_dir():
        print(f"--out is not a folder: {out_dir}", file=sys.stderr)
        return 2

    files = collect_files(target, out_dir, include)
    units = []
    for path in files:
        try:
            scripts = scripts_in(path)
        except OSError as exc:
            print(f"warning: could not read {display_path(path)}: {exc}", file=sys.stderr)
            continue
        for script in scripts:
            units.append({"path": path, "script": script})

    hits = []
    if units:
        analyzed = digest.run_js_analyzer([{"code": item["script"]["code"]} for item in units], [], harvest=True)
        results = {item.get("id"): item for item in analyzed.get("scripts") or []}
        for index, unit in enumerate(units):
            result = results.get(index) or {"ok": False, "error": "no analyzer result", "functions": []}
            path = unit["path"]
            script = unit["script"]
            if not result.get("ok"):
                print(
                    f"warning: {display_path(path)}:{script['line']} did not parse: {result.get('error') or 'parse failed'}",
                    file=sys.stderr,
                )
                continue
            code = script["code"]
            for fn in result.get("functions") or []:
                hit = build_hit(path, target, script, code, fn)
                if hit:
                    hits.append(hit)

    pieces = merge_hits(hits)
    write_snippets(out_dir, pieces)
    write_index(out_dir, pieces)
    print(f"Wrote {len(pieces)} snippet(s) in {out_dir}")
    print(f"Wrote {out_dir / 'INDEX.md'}")
    return 0


def parse_args(argv: list[str]) -> tuple[Path, Path | None, str, set[str]]:
    out = Path("snippets")
    include = set()
    positional = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--out":
            if index + 1 >= len(argv):
                return out, None, "--out needs a folder.", include
            out = Path(argv[index + 1])
            index += 2
            continue
        if arg.startswith("--out="):
            out = Path(arg.split("=", 1)[1] or "")
            if not str(out):
                return out, None, "--out needs a folder.", include
            index += 1
            continue
        if arg in ("--include-vendor", "--include-tests"):
            include.add(arg[len("--include-"):])
            index += 1
            continue
        if arg.startswith("-"):
            return out, None, f"Unknown option: {arg}", include
        positional.append(arg)
        index += 1
    if len(positional) != 1:
        return out, None, "harvest needs one file or folder.", include
    return out, Path(positional[0]), "", include


def collect_files(target: Path, out_dir: Path, include: set[str] | None = None) -> list[Path]:
    if target.is_file():
        return [target]
    include = include or set()
    skip = set(SKIP_DIRS)
    if "vendor" not in include:
        skip |= VENDOR_DIRS
    if "tests" not in include:
        skip |= TEST_DIRS
    out_resolved = out_dir.resolve()
    found = []
    for dirpath, dirnames, filenames in os.walk(target):
        current = Path(dirpath)
        if current.resolve() == out_resolved:
            dirnames[:] = []
            continue
        dirnames[:] = [
            name for name in dirnames
            if name.lower() not in skip
            and not name.endswith(".digest")
            and (current / name).resolve() != out_resolved
        ]
        for name in sorted(filenames):
            if Path(name).suffix.lower() in {".html", ".htm", ".js"}:
                found.append(current / name)
    found.sort(key=lambda item: item.as_posix().lower())
    return found


def scripts_in(path: Path) -> list[dict]:
    _raw, text = digest.read_html(path)
    if path.suffix.lower() == ".js":
        if not text.strip():
            return []
        return [{"code": text, "codeLine": 1, "line": 1}]
    doc = digest.parse_html(text)
    scripts = []
    for script in doc["scripts"]:
        if script["inline"] and script["code"].strip():
            scripts.append({
                "code": script["code"],
                "codeLine": script["codeLine"],
                "line": script["line"],
            })
    return scripts


def build_hit(path: Path, root: Path, script: dict, code: str, fn: dict) -> dict | None:
    kind = fn.get("kind")
    if kind not in HARVEST_KINDS:
        return None
    if kind != "function_declaration" and fn.get("binding") != "var":
        return None
    start = int(fn.get("sourceStart", fn.get("start", 0)))
    end = int(fn.get("sourceEnd", fn.get("end", start)))
    if fn.get("sourcePrefix") is not None:
        start = max(0, min(start, len(code)))
        source = fn["sourcePrefix"] + code[start:max(start, min(end, len(code)))] + (fn.get("sourceSuffix") or "")
        source_at = start
    else:
        source, source_at = source_text(code, start, end)
    if not source.strip():
        return None
    name = str(fn.get("name") or "").strip()
    if not name:
        return None
    comment = leading_summary(code, int(fn.get("summaryStart", start)))
    guessed = comment is None
    what = comment if comment else guess_what(name)
    returns = format_returns(fn.get("returns"))
    needs = portability_needs(fn)
    within = code.count("\n", 0, source_at) + 1
    line = script["codeLine"] + within - 1
    return {
        "name": name,
        "source": source,
        "norm": fn.get("norm") or "",
        "what": what,
        "guessed": guessed,
        "params": list(fn.get("params") or []),
        "returns": returns,
        "needs": needs,
        "category": categorize(name, source),
        "path": display_path(path),
        "line": line,
        "app": app_label(path, root),
    }


def source_text(code: str, start: int, end: int) -> tuple[str, int]:
    start = max(0, min(start, len(code)))
    end = max(start, min(end, len(code)))
    line_start = code.rfind("\n", 0, start) + 1
    if code[line_start:start].strip() == "":
        start = line_start
    return code[start:end], start


def merge_hits(hits: list[dict]) -> list[dict]:
    groups = []
    by_norm = {}
    unique = 0
    for hit in hits:
        norm = hit["norm"]
        if not norm:
            unique += 1
            norm = f"unique-{unique}"
        existing = by_norm.get(norm)
        if existing is None:
            piece = {
                "name": hit["name"],
                "names": [hit["name"]],
                "source": hit["source"],
                "what": hit["what"],
                "guessed": hit["guessed"],
                "params": hit["params"],
                "returns": hit["returns"],
                "needs": list(hit["needs"]),
                "category": hit["category"],
                "sources": [{"path": hit["path"], "line": hit["line"], "name": hit["name"]}],
                "app": hit["app"],
            }
            by_norm[norm] = piece
            groups.append(piece)
            continue
        existing["sources"].append({"path": hit["path"], "line": hit["line"], "name": hit["name"]})
        if hit["name"] not in existing["names"]:
            existing["names"].append(hit["name"])
        if existing["guessed"] and not hit["guessed"]:
            existing["what"] = hit["what"]
            existing["guessed"] = False
        for item in hit["needs"]:
            if item not in existing["needs"]:
                existing["needs"].append(item)
    assign_filenames(groups)
    return groups


def assign_filenames(groups: list[dict]) -> None:
    by_name = {}
    for piece in groups:
        by_name.setdefault(piece["name"], []).append(piece)
    used = {category: set() for category in CATEGORY_RULES}
    for piece in groups:
        siblings = by_name[piece["name"]]
        if len(siblings) == 1:
            base = safe_name(piece["name"]) + ".js"
        else:
            base = safe_name(piece["name"]) + "__" + safe_name(piece["app"]) + ".js"
        category = piece["category"]
        filename = take_filename(used[category], base)
        piece["filename"] = filename
        piece["rel"] = f"{category}/{filename}"
        piece["standalone"] = not piece["needs"]


def take_filename(used: set[str], base: str) -> str:
    # used holds lowercase names: Windows treats Foo.js and foo.js as the same file.
    if base.lower() not in used:
        used.add(base.lower())
        return base
    stem = base[:-3] if base.endswith(".js") else base
    number = 2
    while True:
        candidate = f"{stem}-{number}.js"
        if candidate.lower() not in used:
            used.add(candidate.lower())
            return candidate
        number += 1


def write_snippets(out_dir: Path, pieces: list[dict]) -> set[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = set()
    inputs = set()
    for piece in pieces:
        for source in piece["sources"]:
            inputs.add(Path(source["path"]).resolve())
    for piece in pieces:
        folder = out_dir / piece["category"]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / piece["filename"]
        text = render_snippet(piece)
        path.write_bytes(text.encode("utf-8"))
        written.add(path.resolve())
    for category in CATEGORY_RULES:
        folder = out_dir / category
        if not folder.is_dir():
            continue
        for path in folder.glob("*.js"):
            if path.resolve() in written or path.resolve() in inputs:
                continue
            if is_old_snippet(path):
                path.unlink()
        if folder.exists() and not any(folder.iterdir()):
            folder.rmdir()
    return written


def is_old_snippet(path: Path) -> bool:
    """True only for a file an earlier harvest wrote (its header comment). Anything else is left alone."""
    try:
        with path.open("rb") as handle:
            head = handle.read(8192).decode("utf-8", "replace")
    except OSError:
        return False
    end = head.find("\n */\n")
    if not head.startswith("/* ") or end < 0:
        return False
    header = head[:end]
    return "\n * Portability: " in header and "\n * Source: " in header


def write_index(out_dir: Path, pieces: list[dict]) -> None:
    lines = [
        "# Snippets",
        "",
        "Copy a file into another app. Nothing here is imported.",
        "",
    ]
    if not pieces:
        lines.append("No top-level functions found.")
        lines.append("")
    for category in CATEGORY_RULES:
        rows = [piece for piece in pieces if piece["category"] == category]
        if not rows:
            continue
        rows.sort(key=lambda piece: (0 if piece["standalone"] else 1, piece["name"].lower(), piece["rel"]))
        lines.append(f"## {category}")
        lines.append("")
        lines.append("| Function | What | Portability | File |")
        lines.append("| --- | --- | --- | --- |")
        for piece in rows:
            port = "standalone" if piece["standalone"] else "needs: " + ", ".join(piece["needs"])
            link = piece["rel"]
            lines.append(
                "| "
                + " | ".join([
                    cell(piece["name"]),
                    cell(piece["what"]),
                    cell(port),
                    f"[{cell(link)}]({link})",
                ])
                + " |"
            )
        lines.append("")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "INDEX.md").write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def render_snippet(piece: dict) -> str:
    what = piece["what"]
    if piece["guessed"] and not what.endswith("(guessed)"):
        what = what + " (guessed)"
    lines = [
        f"/* {comment_safe(piece['name'])}",
        f" * What: {comment_safe(what)}",
        " * Params: " + (", ".join(piece["params"]) if piece["params"] else "none"),
    ]
    if piece["returns"]:
        lines.append(f" * Returns: {comment_safe(piece['returns'])}")
    if piece["standalone"]:
        lines.append(" * Portability: standalone")
    else:
        lines.append(" * Portability: needs: " + comment_safe(", ".join(piece["needs"])))
    others = [name for name in piece["names"] if name != piece["name"]]
    if others:
        lines.append(" * Also named: " + comment_safe(", ".join(others)))
    for source in piece["sources"]:
        lines.append(f" * Source: {comment_safe(source['path'])}:{source['line']}")
    lines.append(" */")
    body = piece["source"]
    text = "\n".join(lines) + "\n" + body
    if not text.endswith("\n"):
        text += "\n"
    return text


def categorize(name: str, source: str) -> str:
    tokens = name_tokens(name)
    body = source.lower()
    best_category = "misc"
    best_score = 0
    for category, keywords in CATEGORY_RULES.items():
        if category == "misc":
            continue
        score = 0
        for keyword in keywords:
            if keyword in tokens:
                score += 3
            elif len(keyword) >= 6 and re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", body):
                score += 1
        if score > best_score:
            best_score = score
            best_category = category
    return best_category


def portability_needs(fn: dict) -> list[str]:
    name = fn.get("name")
    nested = set(fn.get("nested") or [])
    calls = []
    for item in fn.get("calls") or []:
        if item in BUILT_IN or item == name or item in nested or item in calls:
            continue
        calls.append(item)
    callset = set(calls)
    globals_ = []
    for item in list(fn.get("reads") or []) + list(fn.get("writes") or []):
        if item in BUILT_IN or item == name or item in nested or item in callset or item in globals_:
            continue
        globals_.append(item)
    selectors = []
    for dom_id in fn.get("domIds") or []:
        shown = show_selector("#" + str(dom_id))
        if shown not in selectors:
            selectors.append(shown)
    for selector in fn.get("selectors") or []:
        shown = show_selector(str(selector))
        plain = shown[1:] if shown.startswith("#") else None
        if shown in selectors:
            continue
        if plain and ("#" + plain) in selectors:
            continue
        selectors.append(shown)
    if fn.get("domDynamic"):
        selectors.append("dynamic DOM query")
    globals_.sort()
    selectors.sort(key=lambda item: (not item.startswith("#"), item))
    return globals_ + selectors + sorted(calls)


def show_selector(selector: str) -> str:
    if re.fullmatch(r"#[A-Za-z_][\w:-]*", selector):
        return selector
    if any(char in selector for char in ", \t"):
        return '"' + selector.replace('"', "'") + '"'
    return selector


def format_returns(info) -> str | None:
    if not isinstance(info, dict) or not info.get("saw"):
        return "undefined"
    kinds = [kind for kind in info.get("kinds") or [] if kind]
    unknown = bool(info.get("unknown"))
    if not kinds:
        return None if unknown else "undefined"
    if unknown:
        kinds = kinds + ["not inferred"]
    return " | ".join(kinds)


def guess_what(name: str) -> str:
    words = split_name(name)
    if not words:
        return "Does something. (guessed)"
    first = words[0].lower()
    rest = " ".join(pretty_token(word) for word in words[1:])
    if first in VERBS:
        text = VERBS[first] + ((" " + rest) if rest else "")
    else:
        text = " ".join(pretty_token(word) for word in words)
    if text:
        text = text[0].upper() + text[1:]
    if not text.endswith("."):
        text += "."
    return text + " (guessed)"


def pretty_token(word: str) -> str:
    lower = word.lower()
    if lower in ACRONYMS:
        return ACRONYMS[lower]
    return lower


def leading_summary(code: str, start: int) -> str | None:
    index = start
    while index > 0 and code[index - 1] in " \t":
        index -= 1
    if index >= 2 and code[index - 2:index] == "*/":
        begin = code.rfind("/*", 0, index)
        if begin >= 0:
            summary = jsdoc_line(code[begin + 2:index - 2])
            if summary:
                return summary
    lines = code[:start].splitlines()
    if start > 0 and not code[:start].endswith(("\n", "\r")):
        if lines and lines[-1].strip():
            return None
        lines = lines[:-1]
    row = len(lines) - 1
    blank = False
    while row >= 0 and lines[row].strip() == "":
        if blank:
            return None
        blank = True
        row -= 1
    if row < 0:
        return None
    stripped = lines[row].strip()
    if stripped.endswith("*/"):
        blob = "\n".join(lines[:row + 1])
        begin = blob.rfind("/*")
        if begin < 0:
            return None
        return jsdoc_line(blob[begin + 2:blob.rfind("*/")])
    collected = []
    while row >= 0 and lines[row].strip().startswith("//"):
        collected.append(lines[row].strip()[2:].strip())
        row -= 1
    if not collected:
        return None
    collected.reverse()
    text = " ".join(part for part in collected if part)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:240] if text else None


def jsdoc_line(block: str) -> str | None:
    parts = []
    for raw in block.splitlines():
        line = raw.strip()
        if line.startswith("*"):
            line = line[1:].strip()
        if not line or line.startswith("@"):
            if parts:
                break
            continue
        parts.append(line)
        if line.endswith("."):
            break
    if not parts:
        return None
    text = re.sub(r"\s+", " ", " ".join(parts)).strip()
    return text[:240] if text else None


def name_tokens(name: str) -> set[str]:
    return set(split_name(name))


def split_name(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    return [part.lower() for part in re.split(r"[^A-Za-z0-9]+", spaced) if part]


WINDOWS_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])")


def safe_name(name: str) -> str:
    if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", name):
        cleaned = name
    else:
        cleaned = re.sub(r"[^A-Za-z0-9_$]+", "_", name).strip("_") or "fn"
    if WINDOWS_RESERVED.fullmatch(cleaned):
        cleaned = "_" + cleaned
    return cleaned


def app_label(path: Path, root: Path) -> str:
    if root.is_dir():
        try:
            label = "-".join(path.resolve().relative_to(root.resolve()).with_suffix("").parts)
        except ValueError:
            label = path.stem
    else:
        label = path.stem
    label = re.sub(r"[^A-Za-z0-9]+", "-", label).strip("-").lower()
    return label or "app"


def display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def comment_safe(text: str) -> str:
    return text.replace("*/", "* /")


def cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")

