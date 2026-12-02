# Grok Recommends

Repair prompts for **MailOps** in this folder (`Mail/`).

These bugs were verified against `main` on 2026-12-02. The server imports and the dashboard query layer run. What fails is data actually landing in SQLite, demo seed telling the truth, and a few request paths that never reach the handler the UI thinks they hit.

Run the prompts **in order**. Paste **one** prompt into a fresh coding session that has this repo open. Attach **only the files listed inside that prompt**. Do not upload the rest of `Mail/`. Finish and run that prompt's checks before starting the next.

You never need `css/`, `assets/`, `js/api.js`, `js/app.js`, `js/navigation.js`, `js/classification.js`, `js/explorer.js`, `js/folders.js`, `js/migration.js`, `js/outlook_scanner.js`, or the backend modules that prompt does not name.

## Rules for every prompt

- Repair only what that prompt names. Do not redesign MailOps, do not restyle the UI, and do not implement Migration Center.
- Python stays on the standard library. Do not uncomment or add `msal` or `requests`. Embeddable Windows Python 3.14 must still start via `run_mailops.py`.
- Do not change the SQLite `messages` check constraint. Legal `migration_status` values are only: `unreviewed`, `classified`, `awaiting_review`, `approved`, `queued`, `migrated`, `failed`, `skipped`.
- Do not wipe a real mailbox index to make a test pass. Use a temporary copy of `data/` or a temp database.
- Leave `backend/migration_engine.py`, `backend/mailbox_scanner.py`, `backend/verification.py`, and `js/migration.js` as stubs.

---

## Prompt 1 — Live Outlook scan must store every message

You are repairing MailOps in the `Mail/` directory.

### Files to attach

Only these:

- `backend/outlook_scanner.py`
- `backend/database.py` (schema at the top is the part that matters: `messages`, `mailboxes`, `folders`, `conversations`)

Nothing else. The checks below can be run against a temp database.

### Bug

`backend/outlook_scanner.py` `_insert_batch` writes into `messages` but never sets `source_message_id`. That column is `NOT NULL` with no default. `_fill_required` then stores `""`. The table is `UNIQUE(mailbox_id, source_message_id)` and the insert is `INSERT OR IGNORE`, so only the first message in a mailbox is kept.

The scanner still increments `ins` and still appends `outlook_item_map` rows. A ignored insert leaves SQLite `lastrowid` on the previous row, so later EntryIDs are all linked to message id 1.

Reproduced with three sample items against the real schema:

- scanner result: `inserted=3, skipped=0, error=""`
- `SELECT COUNT(*) FROM messages` = **1**
- that row's `source_message_id` was `""` and `indexed_at` was `""`
- `conversation_id` was an md5 hex string, not a `conversations.id`
- all three `outlook_item_map.message_id` values were `1`

`indexed_at` is also `NOT NULL` with no default, so it is stored as `""`.

`migration_status` fallback in that function is `"not_started"`. That value is illegal if it is ever written. The column's real default is `'unreviewed'`. Do not overwrite a working default with `not_started`.

### Required behavior

In `_insert_batch` only:

1. Set `source_message_id` to the Outlook EntryID (`entry_id`). It must be unique per mailbox. Do not leave it blank.
2. Set `indexed_at` to the same UTC timestamp already used as `now`.
3. Do not write a hash into `conversation_id`. That column is an integer FK to `conversations.id`. Omit it unless you insert a real `conversations` row and use that integer id. Do not add a new conversation schema.
4. Set `source_folder_id` to the real folder id when you have one. Never write `0`.
5. If `sender_email` is empty, still satisfy `sender_address NOT NULL` with the sender name, or `"unknown"` if the name is empty too.
6. Count a message as inserted only when the `messages` insert actually creates a row (`rowcount` / changes, not a bare `lastrowid` check). On `INSERT OR IGNORE` conflict, count it as a duplicate skip and do not point `outlook_item_map.message_id` at some older row unless you looked up that row on purpose.
7. Keep `INSERT OR IGNORE` so a resumed scan does not crash on duplicates.
8. If `migration_status` must be filled because it has no default, use `unreviewed` only.

Do not change the PowerShell scan template unless a field you need is missing. `entry_id`, `subject`, `sender_name`, `sender_email`, `received_time`, `size_bytes`, `unread`, `has_attachments`, `internet_message_id`, and `conversation_topic` are already emitted.

### Verify

Using a temp copy of the database (not the operator's live `data/mailops.db`):

1. `Database.initialize()`, then `_ensure_tables()`.
2. Insert one mailbox and one folder through `_ensure_mailbox` / `_ensure_folder`.
3. Call `_insert_batch` with 3 items that have distinct `entry_id`s.
4. Assert `COUNT(*) FROM messages` is 3.
5. Assert the three `source_message_id` values are those EntryIDs, none blank.
6. Assert every `indexed_at` is non-blank.
7. Assert no `conversation_id` is a hex hash.
8. Assert `outlook_item_map` has 3 rows and three different `message_id`s.
9. Call `_insert_batch` again with the same 3 items. Assert message count stays 3, and the second call reports them skipped rather than inserted.

---

## Prompt 2 — Demo seed must not fail silently

You are repairing MailOps in the `Mail/` directory. Prompt 1 is already done. Do not redo it.

### Files to attach

Only these:

- `backend/database.py` (`seed_demo_dataset` and `reset_demo_data`)
- `backend/main.py` (startup seed in `run_server`, and `POST /api/v1/demo/seed`)
- `js/dashboard.js` (the two seed buttons at the bottom)
- `data/config.json`
- `data/.live_mode` if that file is still in the tree

### Bug

`data/.live_mode` is committed. Its contents are a timestamp line `live_mode_enabled=...`.

`backend/database.py` `seed_demo_dataset` returns immediately, with **no value**, when that file exists:

```python
if (... / 'data' / '.live_mode').exists():
    return
```

`data/config.json` still has `mode.operating_mode` = `"demo"`. On startup, `backend/main.py` sees 0 messages, calls `seed_demo_dataset(500)`, and ignores the `None` result. The log line says it seeded. The database stays empty.

`POST /api/v1/demo/seed` does the same and responds `{ok: true, data: null}`. `js/dashboard.js` Seed 500 / Load-Test 5,000 then reload an empty dashboard. The buttons have no `catch`, so a real error leaves the label stuck on "Seeding...".

The live-mode guard itself is intentional: a demo seed must not wipe a real Outlook index. The bugs are the committed flag, the silent `None`, and the UI.

### Required behavior

1. Delete `Mail/data/.live_mode` from the repo so a fresh clone is not stuck in live mode.
2. Add a `Mail/.gitignore` (or repo `.gitignore` entries) so these stay local:
   - `data/.live_mode`
   - `data/.pending_live_purge`
   - `data/*.db`
   - `data/logs/`
   - `data/backups/`
   - `data/exports/`
   Do not ignore `data/config.json`.
3. `seed_demo_dataset` must always return a `dict`.
   - When `.live_mode` exists, do **not** delete or reseed. Return a clear refusal, for example `{ "ok": false, "seeded": false, "reason": "live_mode", "message": "..." }`.
   - When it seeds, return `{ "ok": true, "seeded": true, ...status counts }`. `get_system_status()` can be merged in.
4. `POST /api/v1/demo/seed` in `backend/main.py`: if the result is not seeded, respond **409** with `{ "ok": false, "error": { "code": "LIVE_MODE", "message": "<the refusal message>" } }`. Do not respond 200 with `data: null`.
5. Startup in `run_server`: if operating mode is demo, the message table is empty, and seed refuses, log the refusal. Do not log that a dataset was seeded.
6. `js/dashboard.js` seed buttons: on failure, show `error.message` in the inventory card (a short line is enough), restore the button label, and do not pretend the dashboard refreshed with new data. On success, reload the dashboard as it does now.

Do not remove the live-mode guard. Do not auto-delete `.live_mode` at runtime.

### Verify

1. With `data/.live_mode` present and an empty messages table, `seed_demo_dataset(10)` returns `ok: false` and the message count stays 0.
2. With the flag absent, `seed_demo_dataset(10)` inserts 10 messages and returns `ok: true`.
3. `POST /api/v1/demo/seed` while the flag exists returns HTTP 409 and a message the dashboard can display.
4. `data/.live_mode` is not tracked by git.

---

## Prompt 3 — Read the POST body once, and stop hanging the Outlook connector

You are repairing MailOps in the `Mail/` directory. Prompts 1 and 2 are already done. Do not redo them.

### Files to attach

Only these:

- `backend/main.py` (`do_POST` is the bug)
- `backend/outlook_client.py` (the `handle_api_get` / `handle_api_post` functions at the bottom)
- `backend/outlook_connector.py` (the `handle_api_get` / `handle_api_post` functions at the bottom)
- `backend/outlook_scanner.py` (only `handle_api_get` / `handle_api_post` at the bottom)
- `backend/graph_client.py` (only `handle_api_post`)

Do not attach `js/outlook.js`. Leave its URLs alone. This prompt already lists them.

### Bug

`backend/main.py` `MailOpsRequestHandler.do_POST` reads `rfile` in more than one branch.

`/api/v1/outlook/scanner/...` is handled by `outlook_scanner`, then any `/api/v1/outlook/...` path is handled by `outlook_client`, then the **same** `/api/v1/outlook/...` prefix is handled again by `outlook_connector`. Each branch reads `Content-Length` bytes.

`outlook_client.handle_api_post` returns a response for `connect`, `config`, `folders`, and `preview`. It returns `None` for `probe` and `preview-table`. Those fall through to `outlook_connector`, which reads the body **again**. The client will not send more bytes, so the request blocks.

`js/outlook.js` calls the client routes (`/api/v1/outlook/status`, `connect`, `config`, `folders`, `preview`). Those must keep working and must keep the client's JSON shape.

`outlook_connector` must still receive paths the client does not handle, especially:

- `POST /api/v1/outlook/probe`
- `POST /api/v1/outlook/preview-table`

GET has the same shadowing (`outlook_client.handle_api_get` returns `/api/v1/outlook/status` before the connector) but it does not read a body. Leave GET order as scanner, then client, then connector, then graph, unless a GET path the UI needs is unreachable. Do not swap status to the connector; `js/outlook.js` `loadStatus` reads the client payload.

Also, the graph POST branch does `_p7_res[1]` with no `None` check. If `handle_api_post` returns `None`, that throws.

### Required behavior

1. In `do_POST`, read the JSON body **at most once** for a request.
2. Dispatch in this order, and continue only when the handler returns `None`:
   1. `outlook_scanner.handle_api_post` for scanner paths
   2. `outlook_client.handle_api_post` for `/api/v1/outlook/...`
   3. `outlook_connector.handle_api_post` for `/api/v1/outlook/...`
   4. `graph_client.handle_api_post` for the settings / graph / backups paths it already owns
   5. Existing `_handle_api_post` for every other `/api/v1/` route
3. A handler that returns `None` must not have consumed the only copy of the body out from under the next handler. Pass the same parsed `dict`.
4. If the graph handler returns `None`, do not subscript it. Fall through.
5. Do not change `outlook.js` request URLs in this prompt.
6. You may delete the repeated `import json` lines in `main.py` if you touch those imports. Do not reformat the file.

### Verify

Drive `do_POST` with a small fake handler or by calling the same dispatch helper you extract. Do not bind port 8080 if something else is using it; use the handler method directly.

1. `POST /api/v1/outlook/probe` with a JSON body reaches `outlook_connector.handle_api_post` and returns its tuple. It must not attempt a second socket read.
2. `POST /api/v1/outlook/preview-table` does the same.
3. `POST /api/v1/outlook/connect` with `{}` is still handled by `outlook_client` and does not call the connector.
4. `POST /api/v1/outlook/scanner/pause` with `{}` is still handled by `outlook_scanner`.
5. `POST /api/v1/demo/reset` still reaches `_handle_api_post` (demo-mode rules unchanged).

---

## Prompt 4 — Settings must edit the config the server actually runs

You are repairing MailOps in the `Mail/` directory. Prompts 1–3 are already done. Do not redo them.

### Files to attach

Only these:

- `backend/graph_client.py` (`load_config`, `save_config`, `log_audit_event`)
- `backend/config.py`
- `backend/database.py` (`audit_events` in `SCHEMA_SQL`, and `Database.log_audit`)
- `data/config.json`
- `js/settings.js` (form field ids only; do not restyle it)

### Bug

Two config shapes share `data/config.json`.

`backend/config.py` `load_config` is what `run_server` uses. Demo vs live is `mode.operating_mode` (`"demo"` or anything else). Mailboxes are `mailbox.source_mailbox_upn` and `mailbox.destination_shared_mailbox_upn`.

`backend/graph_client.py` `load_config` / `save_config` use flat keys: `demo_mode`, `tenant_id`, `client_id`, `source_mailbox`, `shared_mailbox`. `GET/POST /api/v1/settings` is intercepted by `graph_client` before the main handler, and `js/settings.js` binds those flat keys.

Unchecking "Disconnected Demo Mode" writes `demo_mode` and does **not** change `mode.operating_mode`. The badge in `js/app.js` keeps saying Demo Mode. Source and shared mailbox boxes do not show `mailbox.source_mailbox_upn` / `mailbox.destination_shared_mailbox_upn`.

`graph_client.log_audit_event` inserts into `audit_events` using column names that do not match the schema. The real NOT NULL columns are `event_time`, `actor`, `category`, `action`. Details belong in `details_json`. The insert throws and is swallowed, so settings saves leave no audit row.

`save_config` must keep nested keys already in the file (`server`, `database`, `logging`, `processing`, `connector_mode`, Outlook store fields). Do not rewrite the file as only the flat graph defaults.

### Required behavior

1. After `graph_client.load_config` merges the file, expose what the settings form needs:
   - `demo_mode` true only when `mode.operating_mode` is `"demo"` (if `mode` is present).
   - `source_mailbox` falls back to `mailbox.source_mailbox_upn` when the flat value is empty.
   - `shared_mailbox` falls back to `mailbox.destination_shared_mailbox_upn` when the flat value is empty.
2. `save_config` still accepts the flat payload from `js/settings.js`. When those keys are present, also update:
   - `mode.operating_mode` = `"demo"` if `demo_mode` is true, otherwise `"live"`.
   - `mailbox.source_mailbox_upn` from `source_mailbox`.
   - `mailbox.destination_shared_mailbox_upn` from `shared_mailbox`.
3. Keep `read_only_enforced` true. Do not store tokens, passwords, or client secrets.
4. Preserve every other existing key in `config.json`.
5. `log_audit_event` must insert a valid `audit_events` row: `event_time` (UTC ISO), `actor` = `local_operator`, `category` (use `settings` or `graph`), `action`, `severity` = `info`, `details_json` = the details string. Match `Database.log_audit` in `backend/database.py`. If the table is missing, return without raising.
6. Do not change the settings form field ids unless the API no longer returns those flat keys. It should still return them.

### Verify

On a temp copy of `data/config.json` that matches the current nested file:

1. `GET` settings config shows `demo_mode: true` while `mode.operating_mode` is `demo`.
2. Saving `{ demo_mode: false, source_mailbox: "a@contoso.com", shared_mailbox: "shared@contoso.com", tenant_id: "tenant", client_id: "client" }` leaves `server`, `database`, and `logging` intact.
3. After that save, `backend.config.load_config()` reports `mode.operating_mode == "live"`, `mailbox.source_mailbox_upn == "a@contoso.com"`, and `mailbox.destination_shared_mailbox_upn == "shared@contoso.com"`.
4. Saving again with `demo_mode: true` sets `operating_mode` back to `demo`.
5. With an initialized database, one `audit_events` row exists for the save and includes `event_time` and `category`.

---

## Prompt 5 — Start this folder, and mount the Outlook panel once

You are repairing MailOps in the `Mail/` directory. Prompts 1–4 are already done. Do not redo them.

### Files to attach

Only these:

- `start_mailops.bat`
- `js/settings.js`
- `js/outlook.js` (only the exports at the bottom: `renderOutlookPanel` is `mountOutlookPanel`)
- `README.md`

### Bug

`start_mailops.bat` currently does:

```bat
cd /d "C:\Users\James.R.Moore\OneDrive - USTSA\Desktop\Dev\Mail"
"C:\Users\James.R.Moore\OneDrive - USTSA\Desktop\Dev\python-3.14.10-embed-amd64\python.exe" run_mailops.py
```

Double-clicking the bat from this repo starts a different directory, or fails `cd` and then runs `run_mailops.py` from the wrong place.

`js/settings.js` renders two `<div id="outlook-com-mount">` nodes and then calls both `renderOutlookPanel` and `mountOutlookPanel`. In `js/outlook.js` those are the same function. The second call replaces the first panel's DOM while the first call is still awaiting `/api/v1/outlook/status`.

### Required behavior

1. `start_mailops.bat` must `cd /d "%~dp0"` so it runs in the folder that contains the bat.
2. Keep the embeddable interpreter as a first choice. Put its path in one variable at the top of the bat. If that exe does not exist, fall back to `py -3`, then `python`. If none exist, print a one-line error and `exit /b 1`. Still `pause` when launched by double-click so the message can be read.
3. Do not hardcode `Desktop\Dev\Mail`.
4. In `js/settings.js`, leave a single `#outlook-com-mount` and call the Outlook panel once. Drop the unused duplicate import if both imports are the same function.
5. Update the python example in `Mail/README.md` so it does not send the reader to `Desktop\Dev\Mail`. Point it at this folder and `start_mailops.bat`. You may keep a note that embeddable Python is the intended Windows runtime.

### Verify

1. From `Mail/`, `start_mailops.bat` would execute `run_mailops.py` in that directory (inspect the bat; do not leave a server running on port 8080 if it is taken).
2. Settings HTML contains one `outlook-com-mount`.
3. `settings.js` calls the panel function once.
4. `node --check js/settings.js js/outlook.js` passes.

---

## Not in scope

Do not build these in the prompts above. They are unfinished on purpose, not crashes:

- `js/migration.js` and `backend/migration_engine.py` (Phase 10 placeholder)
- `backend/mailbox_scanner.py` (Phase 8 placeholder)
- `backend/verification.py` (Phase 11 placeholder)

When the five prompts are done, the demo dashboard seeds when live mode is off, a live scan of N new messages inserts N `messages` rows, Settings changes the mode the server badge reads, and Outlook connector routes that the desktop client does not implement return JSON instead of hanging.
