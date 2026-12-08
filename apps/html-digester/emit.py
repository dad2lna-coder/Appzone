"""Write the split classic scripts and check the split is complete."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from collections import defaultdict
from html import unescape
from pathlib import Path

RESERVED = {"main", "prelude", "js", "index", "styles", "map"}
GEN_PREFIX = "html-digester-gen:"
LINE_LIMIT = 1500
MANIFEST = ".digest-manifest.json"
APPLY_OUTPUTS = ("index.html", "styles.css", "MAP.md")
NOT_CHECKED = "not checked: runtime behavior, CSS selector matching. PASS does not mean the app works."
URL_TAGS = {
    "script": {"src"},
    "link": {"href"},
    "img": {"src", "srcset"},
    "source": {"src", "srcset"},
    "video": {"src", "poster"},
    "audio": {"src"},
    "iframe": {"src"},
    "object": {"data"},
    "input": {"src"},
}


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
        body = join_statement_text([piece["text"] for piece in pieces])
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
            body = join_statement_text([piece["text"] for piece in main_pieces])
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
        tags = "\n".join(f'<script src="{GEN_PREFIX}{rel}"></script>' for rel in rels)
        replacements.append((script["start"], script["end"], tags))
    new_html = apply_replacements(html, replacements)
    new_html = ensure_utf8_meta(new_html)
    base_href = find_base_href(html)
    rewrite_urls = base_href is None
    if base_href is not None:
        warnings.append(
            f'page has <base href="{base_href}">. Relative paths were not rewritten and may break.'
        )
    if css_text is not None:
        new_html = insert_css_link(new_html, f'<link rel="stylesheet" href="{GEN_PREFIX}styles.css">')
        if rewrite_urls:
            css_text = rewrite_css_urls(css_text)
    if rewrite_urls:
        new_html = rewrite_html_urls(new_html)
    new_html = new_html.replace(GEN_PREFIX, "")

    for rel, text in files.items():
        count = len(text.splitlines())
        if count > LINE_LIMIT:
            warnings.append(f"{rel} is {count} lines (over about {LINE_LIMIT}).")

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
    write_manifest(out_dir)
    passed, summary = verify(
        scripts, files, file_strict, slice_home, prelude_names, model,
        new_html, html_path, doc, load_plans, css_text, base_href,
    )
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


def join_statement_text(parts: list[str]) -> str:
    if len(parts) < 2:
        return "".join(parts)
    acorn = Path(__file__).resolve().parent / "vendor" / "acorn.js"
    script = r"""
const acorn = require(process.env.ACORN_PATH);
const parts = JSON.parse(require("fs").readFileSync(0, "utf8"));
const PARSE = {
  ecmaVersion: "latest",
  ranges: true,
  allowReturnOutsideFunction: true,
  allowAwaitOutsideFunction: true,
  allowHashBang: true,
};
function spans(code) {
  try {
    return acorn.parse(code, PARSE).body.map((stmt) => [stmt.start, stmt.end]);
  } catch (err) {
    return null;
  }
}
function needsSemicolon(left, right) {
  if (!String(left).trim() || !String(right).trim()) return false;
  const leftSpans = spans(left);
  const rightSpans = spans(right);
  const bothSpans = spans(left + right);
  if (!leftSpans || !rightSpans) return false;
  if (!bothSpans) return true;
  const shift = left.length;
  const expected = leftSpans.concat(rightSpans.map(([start, end]) => [start + shift, end + shift]));
  if (expected.length !== bothSpans.length) return true;
  for (let i = 0; i < expected.length; i++) {
    if (expected[i][0] !== bothSpans[i][0] || expected[i][1] !== bothSpans[i][1]) return true;
  }
  return false;
}
let out = parts.length ? parts[0] : "";
for (let i = 1; i < parts.length; i++) {
  if (needsSemicolon(out, parts[i])) {
    const newline = out.indexOf("\r\n") >= 0 ? "\r\n" : "\n";
    out += newline + ";" + newline;
  }
  out += parts[i];
}
process.stdout.write(out);
"""
    env = os.environ.copy()
    env["ACORN_PATH"] = str(acorn)
    proc = subprocess.run(
        ["node", "-e", script],
        input=json.dumps(parts).encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(f"Could not check statement joins with acorn.\n{err}")
    return proc.stdout.decode("utf-8")


def module_for(piece: dict, assignments: dict, warnings: list[str]) -> str:
    stmt = piece["stmt"]
    if not stmt:
        return "main"
    functions = stmt.get("functions") or []
    declarations = [fn for fn in functions if fn.get("kind") == "function_declaration"]
    if piece["hoistable"] and declarations and len(declarations) == len(functions):
        name = declarations[0]["name"]
        if name not in assignments:
            warnings.append(f"{name} is not in groups.json. Placed in unassigned.js.")
            return "unassigned"
        raw = str(assignments[name]).strip().lower()
        if raw == "main":
            return "main"
        return sanitize_module(raw)
    for fn in functions:
        if fn.get("kind") == "function_declaration":
            continue
        wanted = assignments.get(fn["name"])
        if wanted is None:
            continue
        raw = str(wanted).strip().lower()
        if raw in {"", "main"}:
            continue
        kind = fn.get("kind", "function").replace("_", " ")
        warnings.append(
            f"{fn['name']} is a {kind}, so its statement stayed in main.js to keep execution order. "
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


def ensure_utf8_meta(html: str) -> str:
    head = re.search(r"<head\b[^>]*>", html, flags=re.IGNORECASE)
    if not head:
        snippet = '<head>\n<meta charset="utf-8">\n</head>'
        html_tag = re.search(r"<html\b[^>]*>", html, flags=re.IGNORECASE)
        if html_tag:
            return html[:html_tag.end()] + "\n" + snippet + html[html_tag.end():]
        return snippet + "\n" + html
    close = re.search(r"</head\s*>", html[head.end():], flags=re.IGNORECASE)
    if not close:
        return html[:head.end()] + rewrite_meta_region(html[head.end():])
    region_end = head.end() + close.start()
    return html[:head.end()] + rewrite_meta_region(html[head.end():region_end]) + html[region_end:]


def rewrite_meta_region(region: str) -> str:
    kept_utf8 = False

    def repl(match: re.Match) -> str:
        nonlocal kept_utf8
        tag = match.group(0)
        attrs = meta_attrs(tag)
        if attrs.get("http-equiv", "").strip().lower() == "content-type":
            return ""
        if "charset" in attrs:
            if is_utf8_charset(attrs["charset"]) and not kept_utf8:
                kept_utf8 = True
                return tag
            return ""
        return tag

    updated = re.sub(r"<meta\b[^>]*>", repl, region, flags=re.IGNORECASE)
    if not kept_utf8:
        updated = '\n<meta charset="utf-8">' + updated
    return updated


def meta_attrs(tag: str) -> dict[str, str]:
    attrs = {}
    for match in re.finditer(
        r"""([A-Za-z_:][\w:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""",
        tag,
    ):
        value = next(group for group in match.groups()[1:] if group is not None)
        attrs[match.group(1).lower()] = value
    return attrs


def is_utf8_charset(value: str) -> bool:
    return value.strip().lower().replace("_", "-") in {"utf-8", "utf8"}


def is_local_relative(url: str) -> bool:
    text = url.strip()
    if not text or text.startswith("#") or text.startswith("//") or text.startswith("/"):
        return False
    if ":" in text.split("/", 1)[0]:
        return False
    return True


def adjust_url(url: str) -> str:
    if not is_local_relative(url):
        return url
    leading = url[:len(url) - len(url.lstrip())]
    trailing = url[len(url.rstrip()):]
    return leading + "../" + url.strip() + trailing


def rewrite_srcset(value: str) -> str:
    out = []
    i = 0
    n = len(value)
    while i < n:
        start = i
        while i < n and value[i] in " \t\r\n":
            i += 1
        if i >= n:
            out.append(value[start:])
            break
        url_start = i
        if value[i:].lower().startswith("data:"):
            while i < n and value[i] not in " \t\r\n":
                i += 1
            out.append(value[start:i])
        else:
            while i < n and value[i] not in " \t\r\n,":
                i += 1
            out.append(value[start:url_start] + adjust_url(value[url_start:i]))
        desc = i
        while i < n and value[i] != ",":
            i += 1
        out.append(value[desc:i])
        if i < n and value[i] == ",":
            out.append(",")
            i += 1
    return "".join(out)


def rewrite_css_urls(css: str) -> str:
    out = []
    i = 0
    lower = css.lower()
    while True:
        found = lower.find("url(", i)
        if found < 0:
            out.append(css[i:])
            break
        out.append(css[i:found])
        k = found + 4
        while k < len(css) and css[k] in " \t\r\n":
            k += 1
        quote = css[k] if k < len(css) and css[k] in "\"'" else ""
        if quote:
            k += 1
        url_start = k
        if quote:
            while k < len(css) and css[k] != quote:
                k += 1
            url = css[url_start:k]
            if k < len(css):
                k += 1
        else:
            while k < len(css) and css[k] not in ") \t\r\n":
                k += 1
            url = css[url_start:k]
        while k < len(css) and css[k] in " \t\r\n":
            k += 1
        if k < len(css) and css[k] == ")":
            k += 1
        new_url = adjust_url(url.strip())
        if quote:
            out.append(f"url({quote}{new_url}{quote})")
        else:
            out.append(f"url({new_url})")
        i = k
    return rewrite_css_imports("".join(out))


def rewrite_css_imports(css: str) -> str:
    def repl(match: re.Match) -> str:
        quote = match.group(1)
        return "@import " + quote + adjust_url(match.group(2).strip()) + quote

    return re.sub(r"""@import\s+(['"])(.*?)\1""", repl, css, flags=re.IGNORECASE)


def attribute_value(attrs: str, name: str) -> str | None:
    match = re.search(
        rf"""(?i)\b{re.escape(name)}\b\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""",
        attrs,
    )
    if not match:
        return None
    return next(group for group in match.groups() if group is not None)


def attrs_to_rewrite(tag: str, attrs: str) -> set[str]:
    names = set(URL_TAGS.get(tag, ()))
    if tag == "input":
        kind = attribute_value(attrs, "type")
        if not kind or kind.strip().lower() != "image":
            names.discard("src")
    if attribute_value(attrs, "style") is not None:
        names.add("style")
    return names


def find_base_href(html: str) -> str | None:
    match = re.search(r"<base\b[^>]*>", html, flags=re.IGNORECASE)
    if not match:
        return None
    href = attribute_value(match.group(0), "href")
    if href is None:
        return None
    return unescape(href).strip()


TAG_OPEN = re.compile(r"<(?P<tag>[A-Za-z][\w:-]*)\b")


def tag_close(html: str, i: int) -> int:
    """Index of the ">" that ends a start tag, skipping quoted attribute values."""
    first = html.find(">", i)
    if first < 0:
        return -1
    after_eq = False
    n = len(html)
    while i < n:
        ch = html[i]
        if ch == ">":
            return i
        if ch == "=":
            after_eq = True
        elif after_eq and ch in "\"'":
            close = html.find(ch, i + 1)
            if close < 0:
                return first
            i = close
            after_eq = False
        elif ch not in " \t\r\n\f":
            after_eq = False
        i += 1
    return first


def iter_tags(html: str):
    """Yield (start, end, tag, attrs) for each start tag. A ">" inside quotes does not end the tag."""
    pos = 0
    while True:
        match = TAG_OPEN.search(html, pos)
        if not match:
            return
        close = tag_close(html, match.end())
        if close < 0:
            return
        yield match.start(), close + 1, match.group("tag"), html[match.end():close]
        pos = close + 1


def rewrite_html_urls(html: str) -> str:
    def rewrite_tag(tag_name: str, tag_attrs: str, original: str) -> str:
        tag = tag_name.lower()
        interesting = attrs_to_rewrite(tag, tag_attrs)
        if not interesting:
            return original

        def rewrite_attr(attr: re.Match) -> str:
            name = attr.group("name").lower()
            if name not in interesting:
                return attr.group(0)
            raw = attr.group("value")
            quote = raw[0] if raw[:1] in "\"'" else ""
            value = raw[1:-1] if quote else raw
            if name == "srcset":
                new = rewrite_srcset(value)
            elif name == "style":
                new = rewrite_css_urls(value)
            else:
                new = adjust_url(value)
            if quote:
                return f"{attr.group('name')}={quote}{new}{quote}"
            return f"{attr.group('name')}={new}"

        attrs = re.sub(
            r"""(?P<name>[A-Za-z_:][\w:.-]*)\s*=\s*(?P<value>"[^"]*"|'[^']*'|[^\s"'>]+)""",
            rewrite_attr,
            tag_attrs,
        )
        return "<" + tag_name + attrs + ">"

    parts = []
    last = 0
    for start, end, tag_name, tag_attrs in iter_tags(html):
        parts.append(html[last:start])
        parts.append(rewrite_tag(tag_name, tag_attrs, html[start:end]))
        last = end
    parts.append(html[last:])
    html = "".join(parts)

    def rewrite_style(match: re.Match) -> str:
        return match.group(1) + rewrite_css_urls(match.group(2)) + match.group(3)

    return re.sub(
        r"(<style\b[^>]*>)(.*?)(</style\s*>)",
        rewrite_style,
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )


def url_path(url: str) -> str:
    return unescape(url).strip().split("#", 1)[0].split("?", 1)[0]


def iter_local_urls(text: str, kind: str):
    if kind == "css":
        for url in css_local_urls(text):
            yield url
        return
    for _start, _end, tag_name, tag_attrs in iter_tags(text):
        tag = tag_name.lower()
        interesting = attrs_to_rewrite(tag, tag_attrs)
        for attr in re.finditer(
            r"""(?P<name>[A-Za-z_:][\w:.-]*)\s*=\s*(?P<value>"[^"]*"|'[^']*'|[^\s"'>]+)""",
            tag_attrs,
        ):
            name = attr.group("name").lower()
            if name not in interesting:
                continue
            raw = attr.group("value")
            value = raw[1:-1] if raw[:1] in "\"'" else raw
            if name == "style":
                for url in css_local_urls(value):
                    yield url
                continue
            values = srcset_urls(value) if name == "srcset" else [value]
            for url in values:
                if is_local_relative(unescape(url)):
                    yield unescape(url)
    for match in re.finditer(r"<style\b[^>]*>(.*?)</style\s*>", text, flags=re.IGNORECASE | re.DOTALL):
        for url in css_local_urls(match.group(1)):
            yield url


def srcset_urls(value: str) -> list[str]:
    urls = []
    i = 0
    n = len(value)
    while i < n:
        while i < n and value[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
        start = i
        if value[i:].lower().startswith("data:"):
            while i < n and value[i] not in " \t\r\n":
                i += 1
        else:
            while i < n and value[i] not in " \t\r\n,":
                i += 1
        urls.append(value[start:i])
        while i < n and value[i] != ",":
            i += 1
    return urls


def css_local_urls(css: str) -> list[str]:
    urls = []
    i = 0
    lower = css.lower()
    while True:
        found = lower.find("url(", i)
        if found < 0:
            break
        k = found + 4
        while k < len(css) and css[k] in " \t\r\n":
            k += 1
        quote = css[k] if k < len(css) and css[k] in "\"'" else ""
        if quote:
            k += 1
        start = k
        if quote:
            while k < len(css) and css[k] != quote:
                k += 1
        else:
            while k < len(css) and css[k] not in ") \t\r\n":
                k += 1
        url = css[start:k].strip()
        if is_local_relative(unescape(url)):
            urls.append(unescape(url))
        i = k + 1
    for match in re.finditer(r"""@import\s+(['"])(.*?)\1""", css, flags=re.IGNORECASE):
        url = unescape(match.group(2).strip())
        if is_local_relative(url):
            urls.append(url)
    return urls


def emitted_files(out_dir: Path) -> list[str]:
    rels = [name for name in APPLY_OUTPUTS if (out_dir / name).is_file()]
    js_dir = out_dir / "js"
    if js_dir.is_dir():
        rels.extend(sorted(f"js/{path.name}" for path in js_dir.iterdir() if path.is_file()))
    return rels


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_manifest(out_dir: Path) -> None:
    files = {rel: file_hash(out_dir / rel) for rel in emitted_files(out_dir)}
    data = {
        "note": "Written by apply. apply refuses to overwrite this folder if these files change. Use --force.",
        "files": files,
    }
    write_exact(out_dir / MANIFEST, json.dumps(data, indent=2) + "\n")


def edited_outputs(out_dir: Path) -> list[str]:
    """Split files changed since the last apply. Empty means apply may overwrite."""
    present = emitted_files(out_dir)
    manifest_path = out_dir / MANIFEST
    if not manifest_path.is_file():
        return [f"{rel} (no {MANIFEST})" for rel in present]
    try:
        recorded = json.loads(manifest_path.read_text(encoding="utf-8")).get("files")
    except (json.JSONDecodeError, OSError, AttributeError):
        recorded = None
    if not isinstance(recorded, dict):
        return [f"{MANIFEST} is unreadable"]
    edited = []
    for rel, digest_hash in sorted(recorded.items()):
        path = out_dir / rel
        if not path.is_file():
            edited.append(f"{rel} (deleted)")
        elif file_hash(path) != digest_hash:
            edited.append(rel)
    edited.extend(f"{rel} (added)" for rel in present if rel not in recorded)
    return edited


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


def verify(
    scripts, files, file_strict, slice_home, prelude_names, model,
    new_html, html_path, doc, load_plans, css_text, base_href,
) -> tuple[bool, str]:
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
            home = slice_home.get(id(piece))
            if not piece["stmt"]:
                if home:
                    expected_parts[home].append(piece["text"])
                continue
            statement_count += 1
            if not home:
                failures.append(f"a top-level statement from script {script['index'] + 1} was not written")
                continue
            placed += 1
            expected_parts[home].append(piece["text"])
    for rel, parts in expected_parts.items():
        if bodies.get(rel) != join_statement_text(parts):
            failures.append(f"{rel} does not contain the original statements exactly once")

    from digest import parse_html, run_js_analyzer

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
    outside = set(model.get("unresolved") or []) | set(model.get("implicitGlobals") or [])
    checked = 0
    name_missing = 0
    for fn in model["functions"]:
        for name in fn["calls"]:
            checked += 1
            if name in original_defined and name not in defined:
                name_missing += 1
                failures.append(f"missing after split: {fn['name']} calls {name}")
        for name in list(fn["reads"]) + list(fn["writes"]):
            if name in original_defined:
                checked += 1
                if name not in defined:
                    name_missing += 1
                    failures.append(f"missing after split: {fn['name']} uses {name}")
    for stmt in model["statements"]:
        for name in stmt.get("calls") or []:
            checked += 1
            if name in original_defined and name not in defined:
                name_missing += 1
                failures.append(f"missing after split: top-level line {stmt['line']} calls {name}")

    handler_checked = 0
    for handler in model["handlers"]:
        for name in handler.get("calls") or []:
            checked += 1
            handler_checked += 1
            if name in defined or name in outside:
                continue
            name_missing += 1
            failures.append(
                f"inline {handler['event']} handler calls {name}, which is not a global after the split"
            )

    used_ids = []
    seen_ids = set()
    for source in (model["functions"], model["statements"], model["handlers"]):
        for item in source:
            for dom_id in item.get("domIds") or []:
                if not dom_id or dom_id in seen_ids:
                    continue
                seen_ids.add(dom_id)
                used_ids.append(dom_id)
    out_ids = {item["id"] for item in parse_html(new_html)["ids"]}
    missing_dom = 0
    for dom_id in used_ids:
        if dom_id not in out_ids:
            missing_dom += 1
            failures.append(f"DOM id #{dom_id} is used but not in index.html")

    expected_srcs = []
    inline_index = 0
    for script in doc["scripts"]:
        if script["inline"]:
            if inline_index < len(load_plans):
                expected_srcs.extend(load_plans[inline_index])
            inline_index += 1
        elif script.get("src"):
            expected_srcs.append(script["src"] if base_href is not None else adjust_url(script["src"]))
    actual_srcs = [item["src"] for item in parse_html(new_html)["scripts"] if item.get("src")]
    order_ok = actual_srcs == expected_srcs
    if not order_ok:
        failures.append("script order does not match the original document order")
        failures.append("expected: " + " | ".join(expected_srcs))
        failures.append("actual: " + " | ".join(actual_srcs))

    generated = set(files)
    if css_text is not None:
        generated.add("styles.css")
    out_dir = html_path.parent / f"{html_path.stem}.digest"
    original_dir = html_path.parent.resolve()
    url_count = 0
    if base_href is not None:
        failures.append(
            f'page has <base href="{base_href}">. Relative paths were not rewritten and may break.'
        )
    else:
        url_sources = [(out_dir / "index.html", new_html, "html")]
        if css_text is not None:
            url_sources.append((out_dir / "styles.css", css_text, "css"))
        for container, text, kind in url_sources:
            for url in iter_local_urls(text, kind):
                path_only = url_path(url)
                if not path_only:
                    continue
                if container.name == "index.html" and path_only in generated:
                    if not (out_dir / path_only).is_file():
                        failures.append(f"generated URL does not exist yet: {url}")
                    continue
                url_count += 1
                if not path_only.startswith("../"):
                    failures.append(f"local URL was not adjusted for the digest folder: {url}")
                    continue
                from_output = (container.parent / path_only).resolve()
                from_original = (original_dir / path_only[3:]).resolve()
                if from_output != from_original or not from_original.is_file():
                    failures.append(
                        f"local URL {url} does not resolve to a file that existed next to the original"
                    )

    lines = [
        "verify: PASS" if not failures else "verify: FAIL",
        f"  functions: {function_ok}/{function_total} placed once",
        f"  top-level statements: {placed}/{statement_count} placed once",
        f"  referenced names: {checked} checked, {name_missing} missing",
        f"  dom ids: {len(used_ids)} checked, {missing_dom} missing",
        f"  inline handlers: {handler_checked} function name(s) checked",
        f"  script order: {'matches' if order_ok else 'does not match'}",
        f"  local urls: {url_count} checked",
        NOT_CHECKED,
    ]
    if failures:
        for failure in failures:
            lines.append(f"  - {failure}")
        return False, "\n".join(lines)
    return True, "\n".join(lines)
