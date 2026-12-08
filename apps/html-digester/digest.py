#!/usr/bin/env python3
"""Analyze a monolithic HTML file and split its inline scripts into classic files.

Usage:
  python digest.py analyze path\\to\\app.html
  python digest.py apply path\\to\\app.html [--force]
  python digest.py harvest path\\to\\file-or-folder [--out snippets] [--include-vendor] [--include-tests]

The input file is never modified. Output goes in a sibling folder named
<stem>.digest.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
JS_ANALYZER = ROOT / "analyze_js.js"
VENDOR = ROOT / "vendor"

JS_TYPES = {
    "",
    "text/javascript",
    "application/javascript",
    "text/ecmascript",
    "application/ecmascript",
    "text/jscript",
    "application/x-javascript",
    "module",
}

BUILTINS = {
    "AggregateError", "Array", "ArrayBuffer", "AsyncFunction", "Atan2", "Audio",
    "BigInt", "BigInt64Array", "Blob", "Boolean", "CustomEvent", "DOMParser",
    "DataView", "Date", "Error", "EvalError", "Event", "File", "FileReader",
    "Float32Array", "Float64Array", "FormData", "Function", "Headers",
    "HTMLElement", "Image", "Infinity", "Int16Array", "Int32Array", "Int8Array",
    "Intl", "JSON", "Map", "Math", "MutationObserver", "NaN", "Node", "Number",
    "Object", "Promise", "Proxy", "RangeError", "ReferenceError", "Reflect",
    "RegExp", "Request", "ResizeObserver", "Response", "Set", "String", "Symbol",
    "SyntaxError", "TextDecoder", "TextEncoder", "TypeError", "URIError", "URL",
    "URLSearchParams", "Uint16Array", "Uint32Array", "Uint8Array",
    "Uint8ClampedArray", "WeakMap", "WeakSet", "WebSocket", "Worker", "XMLHttpRequest",
    "abort", "alert", "atob", "btoa", "cancelAnimationFrame", "clearImmediate",
    "clearInterval", "clearTimeout", "close", "confirm", "console", "crypto",
    "decodeURI", "decodeURIComponent", "document", "encodeURI", "encodeURIComponent",
    "escape", "eval", "event", "fetch", "focus", "frames", "getComputedStyle",
    "globalThis", "history", "isFinite", "isNaN", "localStorage", "location",
    "matchMedia", "navigator", "open", "opener", "parent", "parseFloat", "parseInt",
    "performance", "print", "prompt", "queueMicrotask", "requestAnimationFrame",
    "screen", "scrollBy", "scrollTo", "self", "sessionStorage", "setImmediate",
    "setInterval", "setTimeout", "structuredClone", "top", "undefined", "unescape",
    "visualViewport", "window",
}

LIBRARY_HINTS = [
    ("jquery", "jQuery"),
    ("lodash", "Lodash"),
    ("underscore", "Underscore"),
    ("dayjs", "Day.js"),
    ("moment", "Moment.js"),
    ("vue", "Vue"),
    ("react-dom", "React DOM"),
    ("react", "React"),
    ("alpine", "Alpine.js"),
    ("htmx", "htmx"),
    ("bootstrap", "Bootstrap"),
    ("sortable", "SortableJS"),
    ("chart", "Chart.js"),
    ("d3", "D3"),
    ("tailwind", "Tailwind"),
    ("fontawesome", "Font Awesome"),
    ("font-awesome", "Font Awesome"),
    ("popper", "Popper"),
    ("axios", "Axios"),
    ("leaflet", "Leaflet"),
    ("three", "Three.js"),
]

USAGE = """\
usage:
  python digest.py analyze path\\to\\app.html
  python digest.py apply path\\to\\app.html [--force]
  python digest.py harvest path\\to\\file-or-folder [--out snippets] [--include-vendor] [--include-tests]
"""


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(USAGE.strip())
        return 0 if len(argv) > 1 else 2
    if argv[1] == "harvest":
        import harvest
        return harvest.cmd_harvest(argv[2:])
    args = argv[2:]
    force = argv[1] == "apply" and "--force" in args
    if force:
        args = [arg for arg in args if arg != "--force"]
    if argv[1] not in ("analyze", "apply") or len(args) != 1:
        print(USAGE.strip(), file=sys.stderr)
        return 2
    html_path = Path(args[0])
    if not html_path.is_file():
        print(f"File not found: {html_path}", file=sys.stderr)
        return 2
    if html_path.suffix.lower() not in (".html", ".htm"):
        print("Expected an .html or .htm file.", file=sys.stderr)
        return 2
    if argv[1] == "analyze":
        return cmd_analyze(html_path)
    return cmd_apply(html_path, force)


def cmd_analyze(html_path: Path) -> int:
    if in_digest_dir(html_path):
        print(
            "Refusing: this file is inside a .digest folder. Use the original HTML, not the split output.",
            file=sys.stderr,
        )
        return 2
    raw, html = read_html(html_path)
    doc = parse_html(html)
    refusal = refusal_reason(doc)
    if refusal:
        print(f"Refusing: {refusal}", file=sys.stderr)
        return 2
    model = build_model(html_path, raw, html, doc)
    refusal = module_refusal(model)
    if refusal:
        print(f"Refusing: {refusal}", file=sys.stderr)
        return 2
    if model["parseErrors"]:
        print("Refusing: an inline script did not parse, so the split would be a guess.", file=sys.stderr)
        for err in model["parseErrors"]:
            print(f"  script {err['script']} (line {err['line']}): {err['message']}", file=sys.stderr)
        return 2
    out_dir = digest_dir(html_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "analysis.json").write_text(json.dumps(model, indent=2) + "\n", encoding="utf-8")
    (out_dir / "report.md").write_text(render_report(model), encoding="utf-8")
    groups = {
        "note": (
            "Function name -> module name. Move function declarations between modules, then run apply. "
            "prelude is reserved. main means the statement stays in main.js. "
            "Function expressions, arrows, and classes are always main."
        ),
        "sourceHash": hashlib.sha256(raw).hexdigest(),
        "assignments": model["groups"],
    }
    groups_text = json.dumps(groups, indent=2) + "\n"
    groups_path = out_dir / "groups.json"
    print(f"Wrote {out_dir / 'report.md'}")
    print(f"Wrote {out_dir / 'analysis.json'}")
    if groups_path.is_file():
        proposed = out_dir / "groups.proposed.json"
        proposed.write_text(groups_text, encoding="utf-8")
        print(f"Kept {groups_path}")
        print(f"Wrote {proposed}")
    else:
        groups_path.write_text(groups_text, encoding="utf-8")
        print(f"Wrote {groups_path}")
    modules = sorted(set(model["groups"].values()))
    print(f"Proposed {len(modules)} module(s): {', '.join(modules) if modules else '(none)'}")
    print("Edit groups.json, then run apply.")
    return 0


def cmd_apply(html_path: Path, force: bool = False) -> int:
    import emit

    if in_digest_dir(html_path):
        print(
            "Refusing: this file is inside a .digest folder. Use the original HTML, not the split output.",
            file=sys.stderr,
        )
        return 2
    raw, html = read_html(html_path)
    before = hashlib.sha256(raw).hexdigest()
    doc = parse_html(html)
    refusal = refusal_reason(doc)
    if refusal:
        print(f"Refusing: {refusal}", file=sys.stderr)
        return 2
    model = build_model(html_path, raw, html, doc)
    refusal = module_refusal(model)
    if refusal:
        print(f"Refusing: {refusal}", file=sys.stderr)
        return 2
    if model["parseErrors"]:
        print("Refusing: an inline script did not parse, so the split would be a guess.", file=sys.stderr)
        for err in model["parseErrors"]:
            print(f"  script {err['script']}: {err['message']}", file=sys.stderr)
        return 2
    groups_path = digest_dir(html_path) / "groups.json"
    if not groups_path.is_file():
        print(f"Missing {groups_path}. Run analyze first.", file=sys.stderr)
        return 2
    edited = emit.edited_outputs(digest_dir(html_path))
    if edited and not force:
        print(
            f"Refusing: {digest_dir(html_path)} was edited after the last apply "
            f"({', '.join(edited[:5])}{', ...' if len(edited) > 5 else ''}). "
            "The split files are the source of truth now. Use --force to overwrite them from the original HTML.",
            file=sys.stderr,
        )
        return 2
    code = emit.apply_split(html_path, html, doc, model, groups_path)
    after = hashlib.sha256(html_path.read_bytes()).hexdigest()
    if after != before:
        print("Input file changed while apply ran. That should not happen.", file=sys.stderr)
        return 1
    return code


def digest_dir(html_path: Path) -> Path:
    return html_path.parent / f"{html_path.stem}.digest"


def in_digest_dir(path: Path) -> bool:
    return any(parent.name.endswith(".digest") for parent in path.resolve().parents)


def read_html(path: Path) -> tuple[bytes, str]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw, raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            pass
    try:
        return raw, raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return raw, raw.decode("cp1252")
    except UnicodeDecodeError:
        try:
            return raw, raw.decode("cp1252", errors="replace")
        except UnicodeDecodeError:
            return raw, raw.decode("latin-1")


class DocumentParser(HTMLParser):
    def __init__(self, html: str):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.scripts = []
        self.styles = []
        self.links = []
        self.handlers = []
        self.ids = []
        self._open = []
        self._line_starts = [0]

    def feed(self, data: str) -> None:
        # HTMLParser counts lines by "\n" only; build the same table once.
        self._line_starts = [0] + [m.end() for m in re.finditer("\n", self.html)]
        super().feed(data)

    def abspos(self, line: int, offset: int) -> int:
        if line - 1 >= len(self._line_starts):
            return len(self.html)
        return min(len(self.html), self._line_starts[line - 1] + offset)

    def line_of(self, pos: int) -> int:
        return bisect.bisect_right(self._line_starts, pos)

    def tag_end(self, start: int) -> int:
        quote = ""
        i = start
        while i < len(self.html):
            ch = self.html[i]
            if quote:
                if ch == quote:
                    quote = ""
            elif ch in ("'", '"'):
                quote = ch
            elif ch == ">":
                return i
            i += 1
        return max(start, len(self.html) - 1)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._begin(tag, attrs, self.getpos())

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._begin(tag, attrs, self.getpos())
        if tag in ("script", "style"):
            self._close(tag, self.getpos())

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._close(tag, self.getpos())

    def _begin(self, tag: str, attrs: list[tuple[str, str | None]], pos: tuple[int, int]) -> None:
        line, col = pos
        start = self.abspos(line, col)
        attr_map = {}
        for key, value in attrs:
            attr_map[key.lower()] = "" if value is None else value
        if tag in ("script", "style"):
            self._open.append({
                "tag": tag,
                "start": start,
                "start_end": self.tag_end(start),
                "attrs": attr_map,
                "line": line,
            })
        element_id = unescape(attr_map["id"]).strip() if attr_map.get("id") else ""
        if element_id:
            self.ids.append({"id": element_id, "tag": tag, "line": line, "pos": start})
        for key, value in attr_map.items():
            if key.startswith("on") and len(key) > 2:
                self.handlers.append({
                    "event": key,
                    "tag": tag,
                    "id": element_id,
                    "code": unescape(value),
                    "line": line,
                    "pos": start,
                })
        if tag == "link" and "stylesheet" in attr_map.get("rel", "").lower():
            self.links.append({"href": unescape(attr_map.get("href", "")), "line": line})

    def _close(self, tag: str, pos: tuple[int, int]) -> None:
        line, col = pos
        end_start = self.abspos(line, col)
        end = self.tag_end(end_start) + 1
        for index in range(len(self._open) - 1, -1, -1):
            if self._open[index]["tag"] != tag:
                continue
            item = self._open.pop(index)
            item["end"] = end
            item["code"] = self.html[item["start_end"] + 1:end_start]
            item["codeLine"] = self.line_of(item["start_end"] + 1)
            if tag == "script":
                self.scripts.append(item)
            else:
                self.styles.append(item)
            break


def parse_html(html: str) -> dict:
    parser = DocumentParser(html)
    parser.feed(html)
    parser.close()
    scripts = []
    for item in parser.scripts:
        attrs = item["attrs"]
        type_attr = attrs.get("type", "").strip().lower()
        src = unescape(attrs["src"]).strip() if "src" in attrs else ""
        is_js = type_attr in JS_TYPES
        scripts.append({
            "start": item["start"],
            "end": item["end"],
            "line": item["line"],
            "codeLine": item["codeLine"],
            "attrs": attrs,
            "code": item["code"] if is_js and not src else "",
            "src": src,
            "inline": bool(is_js and not src),
            "external": bool(src),
            "js": is_js or bool(src),
            "module": type_attr == "module" and not src,
            "tagText": parser.html[item["start"]:item["end"]],
        })
    styles = []
    for item in parser.styles:
        attrs = item["attrs"]
        type_attr = attrs.get("type", "").strip().lower()
        media = attrs.get("media", "").strip().lower()
        plain = type_attr in ("", "text/css") and media in ("", "all")
        extra = [key for key in attrs if key not in ("type", "media")]
        styles.append({
            "start": item["start"],
            "end": item["end"],
            "line": item["line"],
            "code": item["code"],
            "attrs": attrs,
            "plain": plain and not extra,
        })
    return {
        "scripts": scripts,
        "styles": styles,
        "links": parser.links,
        "handlers": parser.handlers,
        "ids": parser.ids,
    }


def refusal_reason(doc: dict) -> str | None:
    inline = [script for script in doc["scripts"] if script["inline"]]
    if any(script["module"] for script in inline):
        return "An inline script is type=module. This tool only splits classic scripts."
    inline_lines = 0
    for script in inline:
        inline_lines += sum(1 for line in script["code"].splitlines() if line.strip())
    external = [script for script in doc["scripts"] if script["external"] and script["js"]]
    if inline_lines < 8:
        return (
            "This file has little or no inline JavaScript. "
            "html-digester only splits a monolithic file with the JS written inside it."
        )
    if len(external) >= 2 and inline_lines < 40:
        return (
            "This file looks already split: several <script src> files and only a little inline JS."
        )
    return None


def module_refusal(model: dict) -> str | None:
    for script in model["scripts"]:
        if script.get("sourceType") == "module":
            return (
                f"Inline script {script['index'] + 1} (line {script['line']}) only parses as an ES module "
                "(top-level import, export, or await). This tool only splits classic scripts."
            )
    return None


def run_js_analyzer(scripts: list[dict], handlers: list[dict], harvest: bool = False) -> dict:
    if not JS_ANALYZER.is_file():
        raise SystemExit(f"Missing {JS_ANALYZER}")
    payload = {
        "scripts": [{"id": index, "code": script["code"]} for index, script in enumerate(scripts)],
        "handlers": [
            {"id": f"h{index}", "code": handler["code"]}
            for index, handler in enumerate(handlers)
        ],
    }
    if harvest:
        payload["harvest"] = True
    try:
        proc = subprocess.run(
            ["node", str(JS_ANALYZER)],
            input=json.dumps(payload).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(ROOT),
            check=False,
        )
    except FileNotFoundError:
        raise SystemExit("Node.js is required. The JS parser is a Node script (acorn).")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(f"JS analyzer failed.\n{err}")
    try:
        return json.loads(proc.stdout.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"JS analyzer returned invalid JSON: {exc}")


def build_model(html_path: Path, raw: bytes, html: str, doc: dict) -> dict:
    inline = [script for script in doc["scripts"] if script["inline"]]
    analyzed = run_js_analyzer(inline, doc["handlers"]) if inline or doc["handlers"] else {"scripts": [], "handlers": []}
    by_id = {item["id"]: item for item in analyzed.get("scripts", [])}
    handler_by_id = {item["id"]: item for item in analyzed.get("handlers", [])}

    functions = []
    statements = []
    bindings = []
    parse_errors = []
    script_meta = []
    for index, script in enumerate(inline):
        result = by_id.get(index) or {"ok": False, "error": "no analyzer result", "functions": [], "statements": [], "bindings": []}
        if not result.get("ok"):
            parse_errors.append({"script": index, "line": script["line"], "message": result.get("error") or "parse failed"})
        for fn in result.get("functions") or []:
            item = dict(fn)
            item["script"] = index
            item["line"] = html_line(script, fn["startLine"])
            item["endLineHtml"] = html_line(script, fn["endLine"])
            item["lines"] = max(1, fn["endLine"] - fn["startLine"] + 1)
            item["calls"] = [name for name in fn.get("calls") or [] if name not in BUILTINS]
            item["reads"] = [name for name in fn.get("reads") or [] if name not in BUILTINS]
            item["writes"] = [name for name in fn.get("writes") or [] if name not in BUILTINS]
            functions.append(item)
        for stmt in result.get("statements") or []:
            item = dict(stmt)
            item["script"] = index
            item["line"] = html_line(script, stmt["startLine"])
            item["calls"] = [name for name in stmt.get("calls") or [] if name not in BUILTINS]
            item["reads"] = [name for name in stmt.get("reads") or [] if name not in BUILTINS]
            item["writes"] = [name for name in stmt.get("writes") or [] if name not in BUILTINS]
            statements.append(item)
        for binding in result.get("bindings") or []:
            bindings.append({"script": index, "name": binding["name"], "kind": binding["kind"], "line": script["line"]})
        script_meta.append({
            "index": index,
            "line": script["line"],
            "codeLine": script["codeLine"],
            "strict": bool(result.get("strict")),
            "sourceType": result.get("sourceType") or "script",
            "lines": script["code"].count("\n") + (1 if script["code"] else 0),
            "ok": bool(result.get("ok")),
            "error": result.get("error"),
        })

    defined = {binding["name"] for binding in bindings}
    fn_names = {fn["name"] for fn in functions}
    called_by = defaultdict(list)
    for fn in functions:
        for callee in fn["calls"]:
            called_by[callee].append(fn["name"])
    handlers = []
    for index, handler in enumerate(doc["handlers"]):
        facts = handler_by_id.get(f"h{index}") or {}
        calls = [name for name in (facts.get("calls") or []) if name not in BUILTINS]
        for callee in calls:
            called_by[callee].append(f"{handler['event']}#{handler['id'] or handler['tag']}")
        handlers.append({
            "event": handler["event"],
            "tag": handler["tag"],
            "id": handler["id"],
            "line": handler["line"],
            "code": handler["code"],
            "calls": calls,
            "domIds": facts.get("domIds") or [],
            "dynamic": shift_lines(facts.get("dynamic") or [], handler["line"], 1),
            "parseError": None if facts.get("ok", True) else facts.get("error"),
        })
    for fn in functions:
        fn["calledBy"] = called_by.get(fn["name"], [])

    unresolved = sorted({
        name
        for fn in functions
        for name in list(fn["reads"]) + list(fn["calls"])
        if name not in defined and name not in BUILTINS
    })
    implicit = sorted({
        name
        for fn in functions
        for name in fn["writes"]
        if name not in defined and name not in BUILTINS
    })
    globals_info = build_globals(bindings, functions, statements)
    cycles = find_cycles(functions)
    risks = execution_risks(html, doc, inline, functions, statements, implicit)
    dynamic = collect_dynamic(inline, functions, statements, handlers)
    css = css_summary(doc)
    groups, group_meta = propose_groups(functions)
    external = external_libs(doc)

    return {
        "source": str(html_path),
        "sourceHash": hashlib.sha256(raw).hexdigest(),
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stats": {
            "bytes": len(raw),
            "inlineScripts": len(inline),
            "externalScripts": len([s for s in doc["scripts"] if s["external"]]),
            "inlineJsLines": sum(item["lines"] for item in script_meta),
            "functions": len(functions),
            "topLevelStatements": len(statements),
            "inlineCssBlocks": len(doc["styles"]),
            "domIds": len({item["id"] for item in doc["ids"]}),
        },
        "scripts": script_meta,
        "parseErrors": parse_errors,
        "functions": functions,
        "statements": [
            {key: stmt[key] for key in (
                "script", "index", "type", "line", "start", "end", "startLine", "endLine",
                "hoistable", "functions", "bindings", "calls", "reads", "writes", "domIds",
                "domDynamic", "dynamic", "memberCalls",
            ) if key in stmt}
            for stmt in statements
        ],
        "bindings": bindings,
        "globals": globals_info,
        "handlers": handlers,
        "domIds": doc["ids"],
        "external": external,
        "css": css,
        "unresolved": unresolved,
        "implicitGlobals": implicit,
        "cycles": cycles,
        "executionRisks": risks,
        "dynamic": dynamic,
        "groups": groups,
        "groupMeta": group_meta,
        "refusal": refusal_reason(doc),
    }


def html_line(script: dict, script_line: int) -> int:
    return script["codeLine"] + script_line - 1


def shift_lines(items: list[dict], base: int, origin: int) -> list[dict]:
    shifted = []
    for item in items:
        copy = dict(item)
        if "line" in copy:
            copy["line"] = base
        shifted.append(copy)
    return shifted


def build_globals(bindings: list[dict], functions: list[dict], statements: list[dict]) -> list[dict]:
    readers = defaultdict(set)
    writers = defaultdict(set)
    for fn in functions:
        for name in fn["reads"]:
            readers[name].add(fn["name"])
        for name in fn["writes"]:
            writers[name].add(fn["name"])
    for stmt in statements:
        for name in stmt["reads"]:
            readers[name].add(f"top-level@{stmt['line']}")
        for name in stmt["writes"]:
            writers[name].add(f"top-level@{stmt['line']}")
    seen = set()
    rows = []
    for binding in bindings:
        if binding["name"] in seen:
            continue
        seen.add(binding["name"])
        rows.append({
            "name": binding["name"],
            "kind": binding["kind"],
            "script": binding["script"],
            "readers": sorted(readers.get(binding["name"], ())),
            "writers": sorted(writers.get(binding["name"], ())),
            "shared": len(readers.get(binding["name"], ())) + len(writers.get(binding["name"], ())) > 1,
        })
    for name in sorted(set(writers) - seen):
        rows.append({
            "name": name,
            "kind": "implicit",
            "script": None,
            "readers": sorted(readers.get(name, ())),
            "writers": sorted(writers[name]),
            "shared": True,
        })
    return rows


def find_cycles(functions: list[dict]) -> list[list[str]]:
    names = {fn["name"] for fn in functions}
    graph = {fn["name"]: sorted({c for c in fn["calls"] if c in names and c != fn["name"]}) for fn in functions}
    color = {name: 0 for name in graph}
    stack = []
    cycles = []

    def visit(node: str) -> None:
        color[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt not in color:
                continue
            if color[nxt] == 1:
                start = stack.index(nxt)
                cycles.append(stack[start:] + [nxt])
            elif color[nxt] == 0:
                visit(nxt)
        stack.pop()
        color[node] = 2

    for name in sorted(graph):
        if color[name] == 0:
            visit(name)
    unique = []
    seen = set()
    for cycle in cycles:
        body = cycle[:-1]
        if not body:
            continue
        pivot = min(range(len(body)), key=lambda i: body[i])
        rotated = tuple(body[pivot:] + body[:pivot])
        if rotated in seen:
            continue
        seen.add(rotated)
        unique.append(list(rotated) + [rotated[0]])
        if len(unique) >= 15:
            break
    return unique


def execution_risks(html, doc, inline, functions, statements, implicit) -> list[dict]:
    risks = []
    fn_by_name = {}
    for fn in functions:
        fn_by_name.setdefault(fn["name"], fn)
    by_script = defaultdict(list)
    for stmt in statements:
        by_script[stmt["script"]].append(stmt)

    for script_index, stmts in by_script.items():
        hoisted = {fn["name"] for fn in functions if fn["script"] == script_index and fn["kind"] == "function_declaration"}
        ready = set(hoisted)
        lexical_at = {}
        for stmt in stmts:
            for binding in stmt.get("bindings") or []:
                if binding["kind"] in ("let", "const", "class"):
                    lexical_at[binding["name"]] = stmt["index"]
        for stmt in stmts:
            for binding in stmt.get("bindings") or []:
                if binding["kind"] in ("var", "function") or stmt.get("hoistable"):
                    ready.add(binding["name"])
                if any(fn.get("name") == binding["name"] and fn.get("kind") != "function_declaration" for fn in stmt.get("functions") or []):
                    ready.add(binding["name"])
            for callee in stmt.get("calls") or []:
                info = fn_by_name.get(callee)
                if info and info["kind"] != "function_declaration" and callee not in ready and info["script"] == script_index:
                    risks.append({
                        "severity": "high",
                        "line": stmt["line"],
                        "message": (
                            f"Top-level code calls {callee} before its {info['kind'].replace('_', ' ')} runs. "
                            "Function declarations are hoisted. This one is not."
                        ),
                    })
            for name in stmt.get("reads") or []:
                if name in lexical_at and lexical_at[name] > stmt["index"]:
                    risks.append({
                        "severity": "high",
                        "line": stmt["line"],
                        "message": f"Top-level code reads {name} before its let/const/class line. That is a temporal-dead-zone risk.",
                    })

    id_pos = {}
    for item in doc["ids"]:
        id_pos.setdefault(item["id"], item["pos"])
    graph = {fn["name"]: [c for c in fn["calls"] if c in fn_by_name] for fn in functions}
    for index, script in enumerate(inline):
        seeds = []
        for stmt in by_script.get(index, []):
            seeds.extend(stmt.get("calls") or [])
        reached = []
        seen = set()
        queue = [name for name in seeds if name in fn_by_name]
        while queue:
            name = queue.pop(0)
            if name in seen:
                continue
            seen.add(name)
            reached.append(name)
            queue.extend(graph.get(name, []))
        dom_ids = set()
        for stmt in by_script.get(index, []):
            dom_ids.update(stmt.get("domIds") or [])
        for name in reached:
            dom_ids.update(fn_by_name[name].get("domIds") or [])
        for dom_id in sorted(dom_ids):
            pos = id_pos.get(dom_id)
            if pos is not None and pos > script["end"]:
                risks.append({
                    "severity": "high",
                    "line": script["line"],
                    "message": (
                        f"Script at line {script['line']} reaches #{dom_id} during top-level execution, "
                        f"but that element appears later in the file."
                    ),
                })

    for fn in functions:
        if "document.write" in (fn.get("memberCalls") or []):
            risks.append({
                "severity": "medium",
                "line": fn["line"],
                "message": f"{fn['name']} calls document.write. That writes into the parser stream and depends on when it runs.",
            })
    counts = defaultdict(int)
    for fn in functions:
        counts[fn["name"]] += 1
    for name, count in sorted(counts.items()):
        if count > 1:
            risks.append({
                "severity": "medium",
                "line": fn_by_name[name]["line"],
                "message": f"{name} is defined {count} times. In a classic script the later one wins. Not guessing which you meant.",
            })
    for name in implicit:
        writers = [fn["name"] for fn in functions if name in fn["writes"]]
        risks.append({
            "severity": "medium",
            "line": next(fn["line"] for fn in functions if name in fn["writes"]),
            "message": f"{name} is assigned without a declaration ({', '.join(writers)}). It becomes an implicit global when that line runs.",
        })
    if len(inline) > 1:
        risks.append({
            "severity": "info",
            "line": inline[0]["line"],
            "message": (
                f"{len(inline)} inline scripts run in document order, when the parser reaches each one. "
                "A function in a later script does not exist yet for an earlier script."
            ),
        })
    return risks


def collect_dynamic(inline, functions, statements, handlers) -> list[dict]:
    found = []
    for fn in functions:
        for item in fn.get("dynamic") or []:
            copy = dict(item)
            copy["where"] = fn["name"]
            copy["line"] = html_line(inline[fn["script"]], item.get("line") or fn["startLine"])
            found.append(copy)
    for stmt in statements:
        for item in stmt.get("dynamic") or []:
            copy = dict(item)
            copy["where"] = f"top-level@{stmt['line']}"
            copy["line"] = html_line(inline[stmt["script"]], item.get("line") or stmt["startLine"])
            found.append(copy)
    for handler in handlers:
        for item in handler.get("dynamic") or []:
            copy = dict(item)
            copy["where"] = f"{handler['event']}#{handler['id'] or handler['tag']}"
            copy["line"] = handler["line"]
            found.append(copy)
    return found


def external_libs(doc: dict) -> list[dict]:
    rows = []
    for script in doc["scripts"]:
        if not script["external"]:
            continue
        rows.append({
            "kind": "script",
            "url": script["src"],
            "line": script["line"],
            "name": library_name(script["src"]),
        })
    for link in doc["links"]:
        rows.append({
            "kind": "stylesheet",
            "url": link["href"],
            "line": link["line"],
            "name": library_name(link["href"]),
        })
    return rows


def library_name(url: str) -> str | None:
    tokens = set(re.split(r"[^a-z0-9]+", url.lower()))
    tokens.discard("")
    for hint, label in LIBRARY_HINTS:
        parts = set(re.split(r"[^a-z0-9]+", hint.lower()))
        if parts and parts <= tokens:
            return label
    return None


def css_summary(doc: dict) -> dict:
    chunks = [style["code"] for style in doc["styles"]]
    text = "\n".join(chunks)
    if not text.strip():
        return {"selectors": [], "ids": [], "errors": [], "plainBlocks": 0, "keptBlocks": 0}
    sys.path.insert(0, str(VENDOR))
    import tinycss2

    rules = tinycss2.parse_stylesheet(text, skip_comments=True, skip_whitespace=True)
    selectors = []
    errors = []

    def walk(rule_list) -> None:
        for rule in rule_list:
            if rule.type == "qualified-rule":
                selectors.append(tinycss2.serialize(rule.prelude).strip())
            elif rule.type == "at-rule" and rule.content:
                walk(rule.content)
            elif rule.type == "error":
                errors.append(getattr(rule, "message", "CSS parse error"))

    walk(rules)
    ids = []
    for selector in selectors:
        ids.extend(re.findall(r"(?:^|[^\\])#([A-Za-z_][\w-]*)", selector))
    return {
        "selectors": selectors[:200],
        "ids": sorted(set(ids)),
        "errors": errors[:20],
        "plainBlocks": sum(1 for style in doc["styles"] if style["plain"]),
        "keptBlocks": sum(1 for style in doc["styles"] if not style["plain"]),
    }


STAYS_IN_MAIN = {"function_expression", "arrow_function", "class_declaration", "class_expression"}


def propose_groups(functions: list[dict]) -> tuple[dict, list[dict]]:
    by_script = defaultdict(list)
    pinned = []
    for fn in functions:
        if fn["kind"] in STAYS_IN_MAIN:
            pinned.append(fn)
        else:
            by_script[fn["script"]].append(fn)
    assignments = {}
    meta = []
    used = set()
    for script_index in sorted(by_script):
        group = by_script[script_index]
        clusters = cluster_functions(group)
        for cluster in clusters:
            name = unique_module_name(name_cluster(cluster), used)
            used.add(name)
            for fn in sorted(cluster, key=lambda item: item["line"]):
                assignments[fn["name"]] = name
            meta.append({
                "module": name,
                "script": script_index,
                "functions": [fn["name"] for fn in sorted(cluster, key=lambda item: item["line"])],
                "lines": sum(fn["lines"] for fn in cluster),
                "purpose": purpose_for(cluster),
            })
    if pinned:
        ordered_pinned = sorted(pinned, key=lambda item: (item["script"], item["line"], item["name"]))
        meta.append({
            "module": "main",
            "script": ordered_pinned[0]["script"],
            "functions": [fn["name"] for fn in ordered_pinned],
            "lines": sum(fn["lines"] for fn in ordered_pinned),
            "purpose": "Stays in main.js. Function expressions, arrows, and classes are not moved.",
        })
    ordered = {}
    for fn in sorted(functions, key=lambda item: (item["script"], item["line"], item["name"])):
        if fn["kind"] in STAYS_IN_MAIN:
            ordered[fn["name"]] = "main"
        else:
            ordered[fn["name"]] = assignments.get(fn["name"], "unassigned")
    return ordered, meta


def cluster_functions(functions: list[dict]) -> list[list[dict]]:
    if not functions:
        return []
    if len(functions) <= 3:
        return [list(functions)]
    lines = sum(fn["lines"] for fn in functions)
    size_floor = max(1, math.ceil(lines / 1400))
    if lines < 160:
        natural = 2
    elif lines < 900:
        natural = 3
    else:
        natural = min(8, max(3, math.ceil(lines / 700)))
    target = min(max(natural, size_floor), len(functions))
    target = min(target, max(1, len(functions) // 3))
    target = min(len(functions), max(target, size_floor))
    if target <= 1:
        return [list(functions)]

    ambient = set()
    counts = defaultdict(int)
    for fn in functions:
        for name in set(fn["reads"]) | set(fn["writes"]):
            counts[name] += 1
    for name, count in counts.items():
        if count >= max(4, int(len(functions) * 0.5)):
            ambient.add(name)

    def affinity(a: dict, b: dict) -> float:
        score = 0.0
        a_calls_b = b["name"] in a["calls"]
        b_calls_a = a["name"] in b["calls"]
        if a_calls_b:
            score += 8
        if b_calls_a:
            score += 8
        if a_calls_b and b_calls_a:
            score += 4
        writes = (set(a["writes"]) & set(b["writes"])) - ambient
        shared_names = ((set(a["reads"]) | set(a["writes"])) & (set(b["reads"]) | set(b["writes"]))) - ambient
        score += 6 * len(writes)
        score += 2 * len(shared_names - writes)
        score += 7 * len(set(a["domIds"]) & set(b["domIds"]))
        gap = abs(a["line"] - b["line"])
        if gap < 25:
            score += 3
        elif gap < 70:
            score += 1
        return score

    clusters = {index: [fn] for index, fn in enumerate(functions)}
    active = set(clusters)

    def span(cid: int) -> int:
        return sum(fn["lines"] for fn in clusters[cid])

    def link(a: int, b: int) -> float:
        total = 0.0
        count = 0
        for left in clusters[a]:
            for right in clusters[b]:
                total += affinity(left, right)
                count += 1
        return total / count if count else 0.0

    while len(active) > target:
        best = None
        best_key = None
        ids = sorted(active)
        for i, left in enumerate(ids):
            for right in ids[i + 1:]:
                over = span(left) + span(right) > 1500 and span(left) > 40 and span(right) > 40
                gap = abs(min(fn["line"] for fn in clusters[left]) - min(fn["line"] for fn in clusters[right]))
                key = (1 if over else 0, -link(left, right), gap, span(left) + span(right))
                if best_key is None or key < best_key:
                    best_key = key
                    best = (left, right)
        if not best:
            break
        left, right = best
        clusters[left] = clusters[left] + clusters[right]
        del clusters[right]
        active.remove(right)
    return list(clusters.values())


def name_cluster(functions: list[dict]) -> str:
    scores = defaultdict(float)
    for fn in functions:
        for token in tokens(fn["name"]):
            scores[token] += 1
        for dom_id in fn.get("domIds") or []:
            for token in tokens(dom_id):
                scores[token] += 0.6
    if not scores:
        return "module"
    ranked = sorted(scores.items(), key=lambda item: (-item[1], -len(item[0]), item[0]))
    return sanitize_module(ranked[0][0])


def tokens(name: str) -> list[str]:
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)
    stop = {"get", "set", "update", "handle", "make", "init", "the", "and", "for", "with"}
    return [part.lower() for part in parts if part.lower() not in stop and len(part) > 2]


def unique_module_name(base: str, used: set[str]) -> str:
    name = sanitize_module(base)
    if name not in used:
        return name
    number = 2
    while f"{name}-{number}" in used:
        number += 1
    return f"{name}-{number}"


def sanitize_module(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", (name or "").strip().lower()).strip("-")
    if cleaned in {"", "main", "prelude", "js", "index", "styles", "map"} or cleaned.startswith("prelude"):
        cleaned = (cleaned or "module") + "-mod"
    return cleaned[:40]


def purpose_for(functions: list[dict]) -> str:
    names = [fn["name"] for fn in sorted(functions, key=lambda item: item["line"])]
    shown = ", ".join(names[:8])
    if len(names) > 8:
        shown += f", +{len(names) - 8} more"
    doms = sorted({dom_id for fn in functions for dom_id in fn.get("domIds") or []})
    writes = sorted({name for fn in functions for name in fn.get("writes") or []})
    text = f"Holds {shown}."
    if doms:
        text += " DOM: " + ", ".join(f"#{dom_id}" for dom_id in doms[:8]) + "."
    if writes:
        text += " Writes: " + ", ".join(writes[:8]) + "."
    return text


def render_report(model: dict) -> str:
    lines = [f"# Digest: {Path(model['source']).name}", ""]
    stats = model["stats"]
    lines.append("## Overview")
    lines.append("")
    lines.append(f"- Source: `{model['source']}`")
    lines.append(f"- Inline script blocks: {stats['inlineScripts']}")
    lines.append(f"- Inline JS lines: {stats['inlineJsLines']}")
    lines.append(f"- Functions: {stats['functions']}")
    lines.append(f"- Top-level statements: {stats['topLevelStatements']}")
    lines.append(f"- External scripts: {stats['externalScripts']}")
    lines.append(f"- Inline CSS blocks: {stats['inlineCssBlocks']}")
    lines.append(f"- DOM ids: {stats['domIds']}")
    if model["refusal"]:
        lines.append(f"- Apply: refused. {model['refusal']}")
    if model["parseErrors"]:
        lines.append("- Parse errors:")
        for err in model["parseErrors"]:
            lines.append(f"  - script {err['script']} (line {err['line']}): {err['message']}")
    lines.append("")
    lines.append("## Proposed modules")
    lines.append("")
    if not model["groupMeta"]:
        lines.append("No top-level functions to group.")
    else:
        lines.append("| Module | ~Lines | Functions | Why |")
        lines.append("| --- | --- | --- | --- |")
        for group in model["groupMeta"]:
            lines.append(
                f"| {group['module']} | {group['lines']} | {cell(', '.join(group['functions']))} | {cell(group['purpose'])} |"
            )
        lines.append("")
        lines.append("Edit `groups.json` before apply. `main` keeps a function in main.js. `prelude` is reserved.")
    lines.append("")
    lines.append("## Functions")
    lines.append("")
    if model["functions"]:
        lines.append("| Name | Kind | Line | Lines | Calls | Writes | DOM ids |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for fn in model["functions"]:
            lines.append(
                "| {name} | {kind} | {line} | {lines} | {calls} | {writes} | {dom} |".format(
                    name=fn["name"],
                    kind=fn["kind"],
                    line=fn["line"],
                    lines=fn["lines"],
                    calls=cell(", ".join(fn["calls"]) or "—"),
                    writes=cell(", ".join(fn["writes"]) or "—"),
                    dom=cell(", ".join("#" + item for item in fn["domIds"]) or "—"),
                )
            )
    else:
        lines.append("None.")
    lines.append("")
    lines.append("## Shared globals")
    lines.append("")
    globals_rows = [row for row in model["globals"] if row["kind"] != "function"]
    if globals_rows:
        lines.append("| Name | Kind | Writers | Readers | Used by more than one place |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in globals_rows:
            lines.append(
                f"| {row['name']} | {row['kind']} | {cell(', '.join(row['writers']) or '—')} | "
                f"{cell(', '.join(row['readers']) or '—')} | {'yes' if row['shared'] else 'no'} |"
            )
    else:
        lines.append("No top-level variables.")
    lines.append("")
    lines.append("## Who calls what")
    lines.append("")
    any_calls = False
    for fn in model["functions"]:
        if fn["calls"]:
            any_calls = True
            lines.append(f"- `{fn['name']}` → {', '.join(f'`{name}`' for name in fn['calls'])}")
    for handler in model["handlers"]:
        if handler["calls"]:
            any_calls = True
            label = handler["id"] or handler["tag"]
            lines.append(
                f"- `{handler['event']}` on `{label}` (line {handler['line']}) → "
                + ", ".join(f"`{name}`" for name in handler["calls"])
            )
    if not any_calls:
        lines.append("No calls to other top-level functions were found.")
    lines.append("")
    lines.append("## Functions that change shared state")
    lines.append("")
    writers = [fn for fn in model["functions"] if fn["writes"]]
    if writers:
        for fn in writers:
            lines.append(f"- `{fn['name']}` writes {', '.join(f'`{name}`' for name in fn['writes'])}")
    else:
        lines.append("No function writes a global or a property of a global.")
    lines.append("")
    lines.append("## DOM ids by function")
    lines.append("")
    dom_fns = [fn for fn in model["functions"] if fn["domIds"] or fn.get("domDynamic")]
    if dom_fns:
        for fn in dom_fns:
            ids = ", ".join(f"`#{item}`" for item in fn["domIds"]) or "none static"
            extra = " Also a non-literal DOM lookup (id not inferred)." if fn.get("domDynamic") else ""
            lines.append(f"- `{fn['name']}`: {ids}.{extra}")
    else:
        lines.append("No static getElementById / querySelector ids were found.")
    lines.append("")
    lines.append("## Inline handlers")
    lines.append("")
    if model["handlers"]:
        lines.append("| Line | Event | Tag | Id | Code | Calls |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for handler in model["handlers"]:
            err = f" PARSE ERROR: {handler['parseError']}" if handler.get("parseError") else ""
            lines.append(
                f"| {handler['line']} | {handler['event']} | {handler['tag']} | {cell(handler['id'] or '—')} | "
                f"{cell(handler['code'])}{err} | {cell(', '.join(handler['calls']) or '—')} |"
            )
    else:
        lines.append("None.")
    lines.append("")
    lines.append("## External libraries")
    lines.append("")
    if model["external"]:
        for item in model["external"]:
            label = item["name"] or "not identified from the filename (not guessed)"
            lines.append(f"- line {item['line']} {item['kind']}: `{item['url']}` — {label}")
    else:
        lines.append("None.")
    lines.append("")
    if model["css"]["selectors"] or model["css"]["errors"]:
        lines.append("## Inline CSS")
        lines.append("")
        lines.append(f"- Selectors found: {len(model['css']['selectors'])}")
        if model["css"]["ids"]:
            lines.append("- Id selectors: " + ", ".join(f"`#{item}`" for item in model["css"]["ids"]))
        if model["css"]["keptBlocks"]:
            lines.append(f"- {model['css']['keptBlocks']} style block(s) left inline because they have media or other attributes.")
        for err in model["css"]["errors"]:
            lines.append(f"- CSS parse note: {err}")
        lines.append("")
    lines.append("## Execution-order risks")
    lines.append("")
    if model["executionRisks"]:
        for risk in model["executionRisks"]:
            lines.append(f"- [{risk['severity']}] line {risk['line']}: {risk['message']}")
    else:
        lines.append("None detected from the AST and document order.")
    lines.append("")
    lines.append("## Circular dependencies")
    lines.append("")
    if model["cycles"]:
        for cycle in model["cycles"]:
            lines.append("- " + " → ".join(f"`{name}`" for name in cycle))
    else:
        lines.append("None found in the direct call graph.")
    lines.append("")
    lines.append("## Dynamic code")
    lines.append("")
    lines.append("Flagged from the syntax. The tool does not guess what these call.")
    lines.append("")
    if model["dynamic"]:
        for item in model["dynamic"]:
            known = f" literal name `{item['name']}`" if item.get("name") else ""
            lines.append(
                f"- `{item['kind']}` in `{item['where']}` (line {item['line']}){known}: `{item.get('snippet', '')}`"
            )
    else:
        lines.append("None.")
    lines.append("")
    if model["unresolved"]:
        lines.append("## Unresolved names")
        lines.append("")
        lines.append("Referenced, not defined in this file, and not in the built-in list. They may come from an external script. Not guessed.")
        lines.append("")
        lines.append(", ".join(f"`{name}`" for name in model["unresolved"]))
        lines.append("")
    lines.append("Original file was not modified.")
    lines.append("")
    return "\n".join(lines)


def cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
