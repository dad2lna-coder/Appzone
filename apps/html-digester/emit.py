"""Write the split classic scripts and check the split is complete."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

RESERVED = {"main", "prelude", "js", "index", "styles", "map"}


def apply_split(html_path: Path, html: str, doc: dict, model: dict, groups_path: Path) -> int:
    try:
        groups = json.loads(groups_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"{groups_path} is not valid JSON: {exc}")
        return 2
    assignments = groups.get("assignments") if isinstance(groups, dict) else None
    if not isinstance(assignments, dict):
        print('groups.json needs an "assignments" object of function name -> module name.')
        return 2

    if groups.get("sourceHash") and groups.get("sourceHash") != model.get("sourceHash"):
        print("Warning: the HTML changed since analyze. Re-run analyze if the function list changed.")

    warnings = []
    known = {fn["name"] for fn in model["functions"]}
    for name in assignments:
        if name not in known:
            warnings.append(f"{name} is in groups.json but it is not a top-level function in this file.")

    inline = [script for script in doc["scripts"] if script["inline"]]
    strict_by_script = {item["index"]: bool(item.get("strict")) for item in model["scripts"]}
    scripts = []
    for index, script in enumerate(inline):
        stmts = sorted(
            [stmt for stmt in model["statements"] if stmt["script"] == index],
            key=lambda stmt: stmt["start"],
        )
        slices = build_slices(script["code"], stmts)
        for piece in slices:
            piece["module"] = module_for(piece, assignments, warnings)
            piece["script"] = index
        scripts.append({
            "index": index,
            "meta": script,
            "slices": slices,
            "strict": strict_by_script.get(index, False),
        })

    module_scripts = defaultdict(set)
    for script in scripts:
        for piece in script["slices"]:
            if piece["hoistable"] and piece["module"] != "main":
                module_scripts[piece["module"]].add(script["index"])
    for module, indexes in sorted(module_scripts.items()):
        if len(indexes) > 1:
            warnings.append(
                f"Module {module} has function declarations from inline scripts "
                f"{', '.join(str(i + 1) for i in sorted(indexes))}. "
                "The file loads at the earlier script, so the later functions exist sooner than in the original page."
            )
    anchor = {module: min(indexes) for module, indexes in module_scripts.items()}

    out_dir = html_path.parent / f"{html_path.stem}.digest"
    js_dir = out_dir / "js"
    js_dir.mkdir(parents=True, exist_ok=True)
    for stale in js_dir.glob("*.js"):
        stale.unlink()

    files = {}
    file_strict = {}
    slice_home = {}
    for module in sorted(anchor, key=lambda name: (anchor[name], name)):
        pieces = [
            piece
            for script in scripts
            for piece in script["slices"]
            if piece["hoistable"] and piece["module"] == module
        ]
        flags = {piece["script"] for piece in pieces}
        strict = bool(flags) and all(strict_by_script.get(index, False) for index in flags)
        if any(strict_by_script.get(index, False) for index in flags) and not strict:
            warnings.append(
                f'Module {module} mixes strict and non-strict scripts. No extra "use strict" was added.'
            )
        rel = f"js/{module}.js"
        body = "".join(piece["text"] for piece in pieces)
        text, added = emit_file(rel, body, strict and not directive_present(body), False)
        files[rel] = text
        file_strict[rel] = added
        for piece in pieces:
            slice_home[id(piece)] = rel

    load_plans = []
    prelude_names = {}
    for script in scripts:
        rels = []
        var_names = []
        for piece in script["slices"]:
            stmt = piece["stmt"]
            if not stmt:
                continue
            for binding in stmt.get("bindings") or []:
                if binding.get("kind") == "var" and binding.get("name") not in var_names:
                    var_names.append(binding["name"])
        early = [module for module, at in anchor.items() if at == script["index"]]
        early.sort(key=lambda module: first_line(script, module))
        if early and var_names:
            rel = "js/prelude.js" if len(scripts) == 1 else f"js/prelude-{script['index'] + 1}.js"
            body = "var " + ", ".join(var_names) + ";\n"
            text, added = emit_file(rel, body, script["strict"], True)
            files[rel] = text
            file_strict[rel] = added
            prelude_names[rel] = list(var_names)
            rels.append(rel)
        for module in early:
            rels.append(f"js/{module}.js")
        main_pieces = [
            piece for piece in script["slices"]
            if not (piece["hoistable"] and piece["module"] != "main")
        ]
        if main_pieces:
            rel = "js/main.js" if len(scripts) == 1 else f"js/main-{script['index'] + 1}.js"
            body = "".join(piece["text"] for piece in main_pieces)
            text, added = emit_file(rel, body, script["strict"] and not directive_present(body), False)
            files[rel] = text
            file_strict[rel] = added
            for piece in main_pieces:
                slice_home[id(piece)] = rel
            rels.append(rel)
        load_plans.append(rels)

    css_text, style_spans, css_warnings = collect_css(doc)
    warnings.extend(css_warnings)
    replacements = [(start, end, "") for start, end in style_spans]
    for script, rels in zip(inline, load_plans):
        tags = "\n".join(f'<script src="{rel}"></script>' for rel in rels)
        replacements.append((script["start"], script["end"], tags))
    new_html = apply_replacements(html, replacements)
    if css_text is not None:
        new_html = insert_css_link(new_html, '<link rel="stylesheet" href="styles.css">')

    write_exact(out_dir / "index.html", new_html)
    css_path = out_dir / "styles.css"
    if css_text is None:
        if css_path.exists():
            css_path.unlink()
    else:
        write_exact(css_path, css_text)
    for rel, text in files.items():
        write_exact(out_dir / rel, text)

    write_map(out_dir / "MAP.md", html_path, scripts, load_plans, model, warnings)
    passed, summary = verify(scripts, files, file_strict, slice_home, prelude_names, model, new_html)
    for warning in warnings:
        print(f"warning: {warning}")
    print(summary)
    print(f"output: {out_dir}")
    return 0 if passed else 1


def build_slices(code: str, statements: list[dict]) -> list[dict]:
    if not statements:
        return [{"text": code, "stmt": None, "hoistable": False, "start": 0, "end": len(code)}]
    slices = []
    prev = 0
    for stmt in statements:
        end = max(stmt["end"], prev)
        slices.append({
            "text": code[prev:end],
            "stmt": stmt,
            "hoistable": bool(stmt.get("hoistable")),
            "start": prev,
            "end": end,
        })
        prev = end
    if slices and prev < len(code):
        slices[-1]["text"] += code[prev:]
        slices[-1]["end"] = len(code)
    return slices


def module_for(piece: dict, assignments: dict, warnings: list[str]) -> str:
    stmt = piece["stmt"]
    if not stmt:
        return "main"
    functions = stmt.get("functions") or []
    if piece["hoistable"] and functions:
        name = functions[0]["name"]
        if name not in assignments:
            warnings.append(f"{name} is not in groups.json. Placed in unassigned.js.")
            return "unassigned"
        raw = str(assignments[name]).strip().lower()
        if raw == "main":
            return "main"
        return sanitize_module(raw)
    if functions:
        name = functions[0]["name"]
        wanted = assignments.get(name)
        if wanted and sanitize_module(str(wanted)) not in {"main", "unassigned"}:
            kind = functions[0].get("kind", "function").replace("_", " ")
            warnings.append(
                f"{name} is a {kind}, so its statement stayed in main.js to keep execution order. "
                f"groups.json says {wanted}."
            )
    return "main"


def first_line(script: dict, module: str) -> int:
    for piece in script["slices"]:
        if piece["module"] == module and piece["stmt"]:
            return piece["stmt"].get("line") or 0
    return 0


def sanitize_module(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", name.strip().lower()).strip("-")
    if not cleaned or cleaned in RESERVED or cleaned.startswith("prelude"):
        cleaned = (cleaned or "module") + "-mod"
    return cleaned[:40]


def emit_file(rel: str, body: str, strict: bool, prelude: bool) -> tuple[str, bool]:
    return banner(rel, strict, prelude) + body, strict


def banner(rel: str, strict: bool, prelude: bool) -> str:
    if prelude:
        note = "var bindings for this script block. Initializers stay in the original statements."
    else:
        note = "Classic script, not an ES module."
    text = f"/* html-digester: {rel}. {note} */\n"
    if strict:
        text += '"use strict";\n'
    return text


def directive_present(body: str) -> bool:
    i = 0
    n = len(body)
    while i < n:
        while i < n and body[i] in " \t\r\n":
            i += 1
        if body.startswith("/*", i):
            end = body.find("*/", i + 2)
            if end < 0:
                return False
            i = end + 2
            continue
        if body.startswith("//", i):
            end = body.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        break
    return body.startswith('"use strict"', i) or body.startswith("'use strict'", i)


def file_body(text: str, strict: bool) -> str:
    lines = text.splitlines(keepends=True)
    index = 0
    if index < len(lines) and lines[index].startswith("/* html-digester:"):
        index += 1
    if strict and index < len(lines) and lines[index].strip() in ('"use strict";', "'use strict';"):
        index += 1
    return "".join(lines[index:])


def collect_css(doc: dict) -> tuple[str | None, list[tuple[int, int]], list[str]]:
    parts = []
    spans = []
    warnings = []
    for style in doc["styles"]:
        if style["plain"]:
            parts.append(style["code"])
            spans.append((style["start"], style["end"]))
        else:
            warnings.append(
                f"Left the <style> at line {style['line']} inline because it has media or other attributes."
            )
    if not parts:
        return None, spans, warnings
    text = "".join(part if part.endswith("\n") else part + "\n" for part in parts)
    return text, spans, warnings


def apply_replacements(html: str, replacements: list[tuple[int, int, str]]) -> str:
    forward = sorted(replacements)
    for index in range(len(forward) - 1):
        if forward[index][1] > forward[index + 1][0]:
            raise SystemExit("Internal error: overlapping HTML replacements.")
    out = html
    for start, end, text in sorted(replacements, key=lambda item: item[0], reverse=True):
        if not (0 <= start <= end <= len(out)):
            raise SystemExit(f"Internal error: bad HTML span {start}:{end}")
        out = out[:start] + text + out[end:]
    return out


def insert_css_link(html: str, link: str) -> str:
    head = re.search(r"<head\b[^>]*>", html, flags=re.IGNORECASE)
    if not head:
        match = re.search(r"<body\b", html, flags=re.IGNORECASE)
        if match:
            return html[:match.start()] + link + "\n" + html[match.start():]
        return link + "\n" + html
    head_close = re.search(r"</head\s*>", html[head.end():], flags=re.IGNORECASE)
    region_end = head.end() + head_close.start() if head_close else len(html)
    region = html[head.end():region_end]
    charset = re.search(r"<meta\b[^>]*\bcharset\b[^>]*>", region, flags=re.IGNORECASE)
    if charset:
        at = head.end() + charset.end()
        return html[:at] + "\n" + link + html[at:]
    return html[:head.end()] + "\n" + link + html[head.end():]


def write_exact(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def write_map(path, html_path, scripts, load_plans, model, warnings) -> None:
    home = {}
    for script in scripts:
        for piece in script["slices"]:
            for fn in (piece["stmt"] or {}).get("functions") or []:
                if piece["hoistable"] and piece["module"] != "main":
                    home[(fn["name"], script["index"])] = piece["module"]
                else:
                    home[(fn["name"], script["index"])] = "main"

    lines = [
        "# Map",
        "",
        "Read this first. It is the index for the split files. The original HTML was not modified.",
        "",
        f"Source: `{html_path}`",
        "",
        "Scripts are classic scripts (not ES modules). Function declarations load before the",
        "main file for their script block. Other statements, including function expressions,",
        "stay in main in their original order.",
        "",
        "## Load order",
        "",
    ]
    for script, rels in zip(scripts, load_plans):
        lines.append(f"Original inline script {script['index'] + 1} (line {script['meta']['line']}):")
        if not rels:
            lines.append("- (empty)")
        for rel in rels:
            lines.append(f"- `{rel}`")
        lines.append("")
    if any(rel.startswith("js/prelude") for rels in load_plans for rel in rels):
        lines.append("`prelude` re-declares `var` names so functions in an earlier script see the same binding. Assignments stay where they were.")
        lines.append("")

    lines.append("## Files")
    lines.append("")
    seen = []
    for rels in load_plans:
        for rel in rels:
            if rel not in seen:
                seen.append(rel)
    for rel in seen:
        stem = Path(rel).stem
        lines.append(f"### {rel}")
        lines.append("")
        if stem.startswith("prelude"):
            lines.append("Hoisted `var` bindings for this script block. No functions.")
            lines.append("")
            continue
        if stem.startswith("main"):
            script_index = 0 if stem == "main" else int(stem.split("-")[1]) - 1
            own = [fn for fn in model["functions"] if home.get((fn["name"], fn["script"])) == "main" and fn["script"] == script_index]
            lines.append("Top-level statements from this script block, in the original order.")
        else:
            own = [fn for fn in model["functions"] if home.get((fn["name"], fn["script"])) == stem]
            if own:
                names = [fn["name"] for fn in own]
                shown = ", ".join(names[:8])
                if len(names) > 8:
                    shown += f", +{len(names) - 8} more"
                lines.append(f"Holds {shown}.")
        if own:
            lines.append("")
            lines.append("Functions: " + ", ".join(f"`{fn['name']}`" for fn in own))
            writes = sorted({name for fn in own for name in fn["writes"]})
            reads = sorted({name for fn in own for name in fn["reads"]})
            doms = sorted({dom_id for fn in own for dom_id in fn["domIds"]})
            if writes:
                lines.append("Shared variables written: " + ", ".join(f"`{name}`" for name in writes))
            if reads:
                lines.append("Shared variables read: " + ", ".join(f"`{name}`" for name in reads))
            if doms:
                lines.append("DOM ids: " + ", ".join(f"`#{dom_id}`" for dom_id in doms))
        elif not stem.startswith("prelude"):
            lines.append("")
            lines.append("No top-level functions in this file.")
        lines.append("")
    if warnings:
        lines.append("## Apply notes")
        lines.append("")
        for warning in warnings:
            lines.append(f"- {warning}")
        lines.append("")
    write_exact(path, "\n".join(lines).rstrip() + "\n")


def verify(scripts, files, file_strict, slice_home, prelude_names, model, new_html) -> tuple[bool, str]:
    failures = []
    for script in scripts:
        joined = "".join(piece["text"] for piece in script["slices"])
        if joined != script["meta"]["code"]:
            failures.append(f"script {script['index'] + 1} slices do not cover the original script exactly")

    bodies = {}
    output_scripts = []
    for rel, text in sorted(files.items()):
        body = file_body(text, file_strict.get(rel, False))
        bodies[rel] = body
        output_scripts.append({"code": body, "rel": rel})
        if rel not in new_html:
            failures.append(f"index.html does not load {rel}")
        if rel in prelude_names:
            expected = "var " + ", ".join(prelude_names[rel]) + ";\n"
            if body != expected:
                failures.append(f"{rel} is not the var prelude that was generated")
            for name in prelude_names[rel]:
                kinds = [binding["kind"] for binding in model["bindings"] if binding["name"] == name]
                if "var" not in kinds:
                    failures.append(f"prelude declares {name}, which is not a var in the original")

    expected_parts = defaultdict(list)
    statement_count = 0
    placed = 0
    for script in scripts:
        for piece in script["slices"]:
            if not piece["stmt"]:
                continue
            statement_count += 1
            home = slice_home.get(id(piece))
            if not home:
                failures.append(f"a top-level statement from script {script['index'] + 1} was not written")
                continue
            placed += 1
            expected_parts[home].append(piece["text"])
    for rel, parts in expected_parts.items():
        if bodies.get(rel) != "".join(parts):
            failures.append(f"{rel} does not contain the original statements exactly once")

    from digest import run_js_analyzer

    analyses = run_js_analyzer([{"code": item["code"]} for item in output_scripts], [])
    out_counts = defaultdict(int)
    defined = {name for names in prelude_names.values() for name in names}
    for result, item in zip(analyses.get("scripts") or [], output_scripts):
        if not result.get("ok"):
            failures.append(f"{item['rel']} failed to parse: {result.get('error')}")
            continue
        for fn in result.get("functions") or []:
            out_counts[fn["name"]] += 1
            defined.add(fn["name"])
        for binding in result.get("bindings") or []:
            defined.add(binding["name"])

    original_counts = defaultdict(int)
    for fn in model["functions"]:
        original_counts[fn["name"]] += 1
    function_ok = 0
    function_total = sum(original_counts.values())
    for name, count in sorted(original_counts.items()):
        if out_counts[name] != count:
            failures.append(f"function {name} appears {out_counts[name]} time(s) in the output, expected {count}")
        else:
            function_ok += count

    original_defined = {binding["name"] for binding in model["bindings"]}
    checked = 0
    for fn in model["functions"]:
        for name in fn["calls"]:
            checked += 1
            if name in original_defined and name not in defined:
                failures.append(f"missing after split: {fn['name']} calls {name}")
        for name in list(fn["reads"]) + list(fn["writes"]):
            if name in original_defined:
                checked += 1
                if name not in defined:
                    failures.append(f"missing after split: {fn['name']} uses {name}")
    for stmt in model["statements"]:
        for name in stmt.get("calls") or []:
            checked += 1
            if name in original_defined and name not in defined:
                failures.append(f"missing after split: top-level line {stmt['line']} calls {name}")
    for handler in model["handlers"]:
        for name in handler.get("calls") or []:
            checked += 1
            if name in original_defined and name not in defined:
                failures.append(f"missing after split: {handler['event']} handler calls {name}")

    if failures:
        lines = [
            "verify: FAIL",
            f"  functions placed once: {function_ok}/{function_total}",
            f"  top-level statements placed: {placed}/{statement_count}",
        ]
        for failure in failures:
            lines.append(f"  - {failure}")
        return False, "\n".join(lines)
    return True, "\n".join([
        "verify: PASS",
        f"  functions: {function_total}/{function_total} placed once",
        f"  top-level statements: {placed}/{placed} placed once",
        f"  referenced names: {checked} checked, 0 missing",
    ])
