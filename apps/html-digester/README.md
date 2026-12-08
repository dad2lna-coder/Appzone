# html-digester

Local command-line tool. It reads one monolithic `.html` file (inline JS and CSS) and proposes how to split the JavaScript into a few classic scripts so an assistant can work on one part without reading the whole file.

It reorganizes the code. It does not rewrite it, and it never modifies the input file. Not a web app: do not add it to the Appzone site.

Download: [html-digester.zip](https://github.com/dad2lna-coder/Appzone/releases/download/html-digester-latest/html-digester.zip)

Needs portable Python and Node.js on `PATH`. No install step. `acorn`, `acorn-walk`, and `tinycss2` are already in `vendor/`.

## Quick start

1. Copy this folder onto the laptop.
2. Analyze, then edit the suggested groups:

```bat
python digest.py analyze C:\apps\my-app\app.html
notepad C:\apps\my-app\app.digest\groups.json
```

3. Apply the groups:

```bat
python digest.py apply C:\apps\my-app\app.html
```

After the first apply, the `app.digest` folder is the source of truth: edit those files, and keep the original HTML as a backup. apply writes `.digest-manifest.json` (a hash of each file it wrote) and refuses to run again once any split file is edited, added, or deleted, or if split files exist without a manifest. `python digest.py apply C:\apps\my-app\app.html --force` overwrites them from the original.

Output is a sibling folder named `app.digest`. `groups.json` maps each function name to a module name. Use a few modules, not one file per function. Function declarations move into those files. Function expressions and other top-level statements stay in `main.js` so they still run in the original order.

## Output

| File | What it is |
| --- | --- |
| `report.md` | Inventory: functions, globals, calls, shared writes, DOM ids, inline handlers, libraries, order risks, cycles, dynamic code (`eval`, `new Function`, `window[name]`, string timers). |
| `analysis.json` | The same facts for a script. |
| `groups.json` | Function name to module name. Edit this before apply. |
| `index.html` | The page with external classic `<script src>` tags and inline CSS extracted. |
| `js/*.js` | Module files, plus `prelude.js` (`var` bindings) and `main.js` (original top-level order). |
| `styles.css` | Inline CSS, when the page had any. |
| `MAP.md` | Short index: each file, its functions, the globals it uses, the DOM ids it touches. |
| `.digest-manifest.json` | Hashes of the files apply wrote. Used to detect edits. |

`apply` checks that every original function and top-level statement landed in exactly one file, and that referenced functions and globals still exist. It prints `verify: PASS` or `verify: FAIL`. A file that already loads most of its code from `<script src>` is refused, and so is an inline script that only works as an ES module (top-level `import`/`export`).

## Harvest

```bat
python digest.py harvest C:\apps\my-app --out snippets
```

Writes one unchanged function per file under `snippets/<category>/`, plus `snippets/INDEX.md`, so you can copy a function into another app. Nothing is imported. `vendor` and `tests` folders are skipped unless you add `--include-vendor` or `--include-tests`. A re-run only replaces snippet files it wrote earlier.

## Tests

```bat
python tests\run_all.py
```

Runs analyze and apply on every fixture in `tests\`, the apply edit guard, and `tests\check_harvest.py`. Prints `all checks passed` or lists each failure.
