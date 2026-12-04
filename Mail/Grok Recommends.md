# Grok Recommends

Repair prompts for **MailOps** in this folder (`Mail/`).

Reviewed again on 2026-12-02 after `aefbab8`, `c34cc50`, `752df83`, and `a4cfc11`. Paste **one open prompt** plus **only the files it lists**. Do not upload the rest of `Mail/`. Do not redo the closed work.

You never need `css/`, `assets/`, `js/api.js`, `js/app.js`, `js/navigation.js`, `js/classification.js`, `js/explorer.js`, `js/folders.js`, `js/migration.js`, or `js/outlook_scanner.js`.

## Rules for every open prompt

- Repair only what that prompt names. Do not redesign MailOps, do not restyle the UI, and do not implement Migration Center.
- Python stays on the standard library. Do not uncomment or add `msal` or `requests`. Embeddable Windows Python 3.14 must still start via `run_mailops.py`.
- Do not change the SQLite `messages` check constraint. Legal `migration_status` values are only: `unreviewed`, `classified`, `awaiting_review`, `approved`, `queued`, `migrated`, `failed`, `skipped`.
- Do not wipe a real mailbox index to make a test pass. Use a temporary copy of `data/` or a temp database.
- Leave `backend/migration_engine.py`, `backend/mailbox_scanner.py`, `backend/verification.py`, and `js/migration.js` as stubs.
- Do not edit `backend/main.py` `do_POST` / `_dispatch_plugin_post`, `backend/graph_client.py` `load_config` / `save_config` / `log_audit_event`, or the `cd /d "%~dp0"` fallback in `start_mailops.bat`. Those are already fixed.

## Closed — do not redo

**Outlook filing** (`backend/outlook_client.py`, `js/outlook.js`). Settings → Outlook panel can create a mail folder and move checked messages into a folder. Endpoints: `POST /api/v1/outlook/folders/create` and `POST /api/v1/outlook/messages/move`. Do not remove them. Do not put `read_only_enforced` back on `mode` inside `graph_client.save_config`. Delete and send are still not implemented.

**POST routing** (`backend/main.py`). `do_POST` reads the JSON body once and passes that dict through `_dispatch_plugin_post`: scanner, then Outlook client, then Outlook connector, then Graph. `/api/v1/outlook/probe` and `/api/v1/outlook/preview-table` reach the connector. `/api/v1/outlook/connect` stays on the client. `/api/v1/outlook/scanner/pause` stays on the scanner. `/api/v1/demo/reset` still falls through to `_handle_api_post`.

**Settings config** (`backend/graph_client.py`). `demo_mode` follows `mode.operating_mode`. Saving `demo_mode: false` sets `operating_mode` to `live`; saving `true` sets it back to `demo`. `source_mailbox` / `shared_mailbox` also write `mailbox.source_mailbox_upn` and `mailbox.destination_shared_mailbox_upn`. Nested `server`, `database`, and `logging` are kept. `log_audit_event` inserts `event_time`, `actor`, `category`, `action`, `severity`, and `details_json`.

**Launcher, mostly** (`start_mailops.bat`). It `cd /d "%~dp0"` and tries embeddable Python, then `py -3`, then `python`. One path mistake is still open in Prompt 3 below. `js/settings.js` and `README.md` were not updated. The “Update README.md” commit `a4cfc11` is empty.

---

## Prompt 1 — Live Outlook scan must store every message

You are repairing MailOps in the `Mail/` directory. This was not fixed. `backend/outlook_scanner.py` on `main` still has the bug below.

### Files to attach

Only these:

- `backend/outlook_scanner.py`
- `backend/database.py` (schema at the top: `messages`, `mailboxes`, `folders`, `conversations`)

### Bug

`_insert_batch` writes into `messages` but never sets `source_message_id`. That column is `NOT NULL` with no default. `_fill_required` then stores `""`. The table is `UNIQUE(mailbox_id, source_message_id)` and the insert is `INSERT OR IGNORE`, so only the first message in a mailbox is kept.

The scanner still increments `ins` and still appends `outlook_item_map` rows. An ignored insert leaves SQLite `lastrowid` on the previous row, so later EntryIDs are all linked to message id 1.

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

You are repairing MailOps in the `Mail/` directory. Prompt 1 can already be done. Do not redo Prompt 1. This seed bug was not fixed.

### Files to attach

Only these:

- `backend/database.py` (`seed_demo_dataset` and `reset_demo_data`)
- `backend/main.py` (startup seed in `run_server`, and `POST /api/v1/demo/seed` only — do not change `_dispatch_plugin_post` or `do_POST`)
- `js/dashboard.js` (the two seed buttons at the bottom)
- `data/config.json`
- `data/.live_mode` if that file is still in the tree

### Bug

`data/.live_mode` is still committed. Its contents are a timestamp line `live_mode_enabled=...`.

`seed_demo_dataset` still returns immediately, with **no value**, when that file exists:

```python
if (... / 'data' / '.live_mode').exists():
    return
```

`data/config.json` still has `mode.operating_mode` = `"demo"`. On startup, `run_server` sees 0 messages, calls `seed_demo_dataset(500)`, and ignores the `None` result. The log line says it seeded. The database stays empty.

`POST /api/v1/demo/seed` still does this and responds `{ok: true, data: null}`:

```python
self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.db.seed_demo_dataset(count)})
```

`js/dashboard.js` Seed 500 / Load-Test 5,000 then reload an empty dashboard. The buttons have no `catch`, so a real error leaves the label stuck on "Seeding...".

The live-mode guard itself is intentional: a demo seed must not wipe a real Outlook index. The bugs are the committed flag, the silent `None`, and the UI.

`_handle_api_post` now receives the already-parsed payload from `do_POST`. When you change the seed response, keep that signature. Do not read `rfile` again.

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
4. `POST /api/v1/demo/seed`: if the result is not seeded, respond **409** with `{ "ok": false, "error": { "code": "LIVE_MODE", "message": "<the refusal message>" } }`. Do not respond 200 with `data: null`.
5. Startup in `run_server`: if operating mode is demo, the message table is empty, and seed refuses, log the refusal. Do not log that a dataset was seeded.
6. `js/dashboard.js` seed buttons: on failure, show `error.message` in the inventory card (a short line is enough), restore the button label, and do not pretend the dashboard refreshed with new data. On success, reload the dashboard as it does now.

Do not remove the live-mode guard. Do not auto-delete `.live_mode` at runtime.

### Verify

1. With `data/.live_mode` present and an empty messages table, `seed_demo_dataset(10)` returns `ok: false` and the message count stays 0.
2. With the flag absent, `seed_demo_dataset(10)` inserts 10 messages and returns `ok: true`.
3. `POST /api/v1/demo/seed` while the flag exists returns HTTP 409 and a message the dashboard can display.
4. `data/.live_mode` is not tracked by git.
5. `do_POST` still reads the body once. Do not bring back the old per-branch `rfile.read`.

---

## Prompt 3 — Finish the launcher notes and mount the Outlook panel once

You are repairing MailOps in the `Mail/` directory. Prompts 1 and 2 can already be done. Do not redo them. Do not rewrite the POST router or Graph config code.

### Files to attach

Only these:

- `start_mailops.bat`
- `js/settings.js`
- `js/outlook.js` (only the exports at the bottom: `renderOutlookPanel` is `mountOutlookPanel`)
- `README.md`

### Bug

Two settings bugs are unchanged.

`js/settings.js` still renders two `<div id="outlook-com-mount">` nodes and then calls both `renderOutlookPanel` and `mountOutlookPanel`. Those are the same function. The second call replaces the first panel's DOM while the first call is still awaiting `/api/v1/outlook/status`.

`README.md` still says to run:

```text
& "C:\Users\James.R.Moore\OneDrive - USTSA\Desktop\Dev\python-3.14.10-embed-amd64\python.exe" run_mailops.py
```

Commit `a4cfc11` ("Update README.md") did not change the file.

`start_mailops.bat` already `cd /d "%~dp0"` and falls back to `py -3` and `python`. Leave that structure. One path is wrong for this repo: `EMBED_PYTHON` is `%~dp0..\python-3.14.10-embed-amd64\python.exe`. This copy of Mail lives in `Appzone\Mail`, so that looks next to `Appzone`, not at `Desktop\Dev\python-3.14.10-embed-amd64`. The old absolute path was `C:\Users\James.R.Moore\OneDrive - USTSA\Desktop\Dev\python-3.14.10-embed-amd64\python.exe`.

### Required behavior

1. In `js/settings.js`, leave a single `#outlook-com-mount` and call the Outlook panel once. Drop the unused duplicate import if both imports are the same function.
2. Point `README.md` at this folder and `start_mailops.bat`. Remove the instruction to `cd` into `Desktop\Dev\Mail`. You may keep a note that embeddable Python is the intended Windows runtime.
3. In `start_mailops.bat`, try interpreters in this order, and stop at the first one that exists:
   1. `C:\Users\James.R.Moore\OneDrive - USTSA\Desktop\Dev\python-3.14.10-embed-amd64\python.exe`
   2. `%~dp0..\python-3.14.10-embed-amd64\python.exe`
   3. `py -3`
   4. `python`
   Keep `cd /d "%~dp0"`. If none exist, print a one-line error, `pause`, and `exit /b 1`. Still `pause` after a successful start so a double-click window stays open.
4. Do not hardcode `Desktop\Dev\Mail` as the working directory.

### Verify

1. Settings HTML contains one `outlook-com-mount`.
2. `settings.js` calls the panel function once.
3. `node --check js/settings.js js/outlook.js` passes.
4. The bat `cd`s to `%~dp0` and checks the absolute embeddable path before the relative one.
5. `README.md` no longer tells the reader to launch from `Desktop\Dev\Mail`.

---

## Not in scope

Do not build these. They are unfinished on purpose, not crashes:

- `js/migration.js` and `backend/migration_engine.py` (Phase 10 placeholder)
- `backend/mailbox_scanner.py` (Phase 8 placeholder)
- `backend/verification.py` (Phase 11 placeholder)

When these three prompts are done, a live scan of N new messages inserts N `messages` rows, demo seed either fills an empty demo database or returns a visible error, Settings mounts one Outlook panel, and the README matches `start_mailops.bat`.

Importance	Icon	Priority	Subject	From	Message To Me	Message CC to Me	Sender Name	CC	To	Received	Message Size	Contents	Created	Modified	Subject Prefix	Has Attachments	Normalized Subject	Object Type	Content Unread
2	IPM.Note	1	Zone A & Zone B OLC cleanup	McBride, David	0	-1	McBride, David	Morris, Kellen; Moore, James	Brown, Wade; LOCKRIDGE, Jill; Peles, Madison; Tuttle, Gary E; Wagner, Heather J; Walker, Christina; Williams, Kevin B2	2/27/2026 1:44:14 PM	93665	"All,

 

Today we are cleaning up all the qual codes and OLC so that only the Officers that did DFO lines on Zone B will continue to go to baggage. This does not apply to STSO’s, who if certified, will remain DFO regardless of their bid line. This is so that we have baggage alarm resolution capabilities every day.

 

Over the last 4 months, there have been several Officers continuing to go down to baggage to maintain their certs, or, as in the case of TSO Shasta Harmon, where her STSO, Eric Moeller, missed her as PAX only code, and was sending her to baggage. 

 

Also, we will not answer to STSO’s who want Officers trained at their request and ALL requests of this nature will come to me so I can vet them with James and Kellen, as it is a CBA issue and I will not step out on a limb for anyone outside of the scope of my or their or duties.

 

The cleanup mentioned above consists of taking out all Checked Baggage curriculums and updating qual codes to only PAX curriculum. This will finally right this ship from the tilt it has been in since October.

 

I want everyone to understand the importance and thoroughness of your OLC entries as this will create a little more work for us each bid but in the long run, it will benefit the operation here at DAL.

 

I also want to reestablish the test protocols listed below:

 

*	Certification tests should not be started and palter than 10:00 am and 18:00 pm 

*	This will ensure that when testing someone, you have time to enter all OLC information on the day of testing. There will be no more next day entries.

*	Spoke training or testing completion reports must be sent before leaving that airport, so that the report is timely and not delayed for updating senior leadership.
*	All remediation letters must be issued and signed on the date of a failure. This cannot be a day after process.
*	All letters of failure must be from the appropriate training guide where it states verbatim what is expected.

*	It is incumbent on you as the test proctor to get this information on test day.

 

This is the year of accountability and should be on everyone’s mind, from me on down to each of you.

 

If you have any questions, please let me know.

 

.

David McBride

 

SUPERVISORY TRAINING SPECIALIST

TSA ASSOCIATES PROGRAM - EDUCATION COORDINATOR

U.S. DEPARTMENT OF HOMELAND SECURITY

TRANSPORTATION SECURITY ADMINISTRATION

Dallas Love Field

ABI/GGG/TYR/SPS

Desk:  214-459-3905

BB:  214-399-5023

 

 

CONFIDENTIALITY NOTICE: This email and any transmitted documents contain private, privileged and confidential information which is solely for the use of the addressee.  If you receive this transmission in error, please immediately notify me so I can arrange for the return of attached documents.  In such circumstances, you are advised that you may not disclose copy, distribute or take any other action in reliance on the information transmitted.

 

"	2/27/2026 1:44:13 PM	2/27/2026 1:44:15 PM		0	Zone A & Zone B OLC cleanup	5	
