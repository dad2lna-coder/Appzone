/** Migration Center — Phases 10-12, live Outlook filing. */

function loadPrefs() {
  try {
    return JSON.parse(window.localStorage.getItem("mailops_outlook_prefs_v1") || "{}");
  } catch {
    return {};
  }
}

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = data && data.error;
    throw new Error(typeof msg === "string" ? msg : (msg && msg.message) || ("HTTP " + res.status));
  }
  return data.data !== undefined ? data.data : data;
}

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&")
    .replace(/</g, "<")
    .replace(/>/g, ">");
}

export async function renderMigration(container) {
  const prefs = loadPrefs();
  let status;
  let notice = "";
  try {
    status = await apiJson("/api/v1/migration/status");
  } catch (err) {
    container.innerHTML = `<div class="card"><h2 class="card-title">Migration Center</h2><p>${esc(err.message)}</p></div>`;
    return;
  }
  const latest = status.latest_batch;
  const source = status.source_store || prefs.source_store || "";
  const dest = status.dest_store || prefs.shared_store || "";
  let boxes = [];
  let boxError = "";
  try {
    const listed = await apiJson("/api/v1/outlook/mailboxes");
    if (listed.ok === false) boxError = listed.error || "Outlook did not list mailboxes.";
    boxes = (listed.mailboxes || []).map((row) => row.name).filter(Boolean);
  } catch (err) {
    boxError = err.message;
  }
  const sourcePick = boxes.find((name) => name === source) || boxes[0] || source;
  const destKey = String(dest || "").split("@")[0].toLowerCase().replace(/[^a-z0-9]/g, "");
  const destPick = boxes.find((name) => name === dest)
    || boxes.find((name) => name.toLowerCase().replace(/[^a-z0-9]/g, "") === destKey)
    || "";
  const opts = (selected) => boxes.map((name) => `<option value="${esc(name)}"${name === selected ? " selected" : ""}>${esc(name)}</option>`).join("");

  container.innerHTML = `
    <div class="card" style="margin-bottom:16px;">
      <div class="card-header">
        <h2 class="card-title">Your mailbox</h2>
      </div>
      <p class="kpi-meta">One click moves every message in your mailbox whose subject contains this text to Deleted Items. It does not open the shared mailbox. Empty Deleted Items yourself in Outlook.</p>
      <div class="field" style="margin-top:12px;">
        <label for="trash-subject">Subject contains</label>
        <input id="trash-subject" type="text" placeholder="daily count" maxlength="180" />
      </div>
      <div class="toolbar-actions" style="display:flex;flex-wrap:wrap;gap:8px;">
        <button id="trash-go" class="btn btn--primary" type="button">Trash them</button>
      </div>
      <p id="trash-notice" class="kpi-meta" style="margin-top:12px;"></p>
    </div>
    <div class="card" style="margin-bottom:16px;">
      <div class="card-header">
        <h2 class="card-title">Migration Center</h2>
        <span class="badge ${status.live ? "badge--success" : "badge--warning"}">${status.live ? "Live" : "Demo"}</span>
      </div>
      <p class="kpi-meta">50,000 messages will not fit in one file. This writes separate CSVs, 1,000 messages each, about 50 files. Raise or lower the number before you chop.</p>
      <div class="field" style="margin-top:12px;max-width:220px;">
        <label for="mig-rows">Rows per file</label>
        <input id="mig-rows" type="number" min="100" max="15000" step="100" value="1000" />
      </div>
      <div class="toolbar-actions" style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;">
        <button id="mig-chop" class="btn btn--primary" type="button">Chop into files</button>
        <a class="btn" href="/api/v1/export/work-ai-summary.json">Download counts</a>
      </div>
      <div id="mig-parts"></div>
      <p id="mig-notice" class="kpi-meta">${esc(boxError || (boxes.length ? "Choose the shared mailbox from the Outlook folder list." : "Outlook returned no mailboxes. Open Classic Outlook, then refresh."))}</p>
      <div class="field" style="margin-top:12px;">
        <label for="mig-source">Source mailbox</label>
        <select id="mig-source">${opts(sourcePick)}</select>
      </div>
      <div class="field">
        <label for="mig-dest">Destination mailbox</label>
        <select id="mig-dest">${opts(destPick)}</select>
      </div>
      <div class="field">
        <label for="mig-folder">Folder to create under that mailbox's Inbox</label>
        <input id="mig-folder" type="text" placeholder="Vendors" maxlength="120" />
      </div>
      <div class="toolbar-actions" style="display:flex;flex-wrap:wrap;gap:8px;">
        <button id="mig-create" class="btn btn--primary" type="button">Create in the open Outlook folder</button>
        <button id="mig-move" class="btn btn--primary" type="button">Move 25 from source Inbox</button>
      </div>
      <p class="kpi-meta" style="margin-top:12px;">Classified mail is included even if it was never marked approved. Ready ${status.ready}. Missing an EntryID ${status.missing_entry_id}. Missing a folder ${status.missing_folder}.</p>
      <div class="toolbar-actions" style="display:flex;flex-wrap:wrap;gap:8px;">
        <button id="mig-build" class="btn btn--primary" type="button">Build batch</button>
        <button id="mig-dry" class="btn" type="button" ${latest ? "" : "disabled"}>Dry run</button>
        <button id="mig-run" class="btn btn--primary" type="button" ${latest ? "" : "disabled"}>File next 25</button>
        <button id="mig-verify" class="btn" type="button" ${latest ? "" : "disabled"}>Verify</button>
        <button id="mig-manifest" class="btn" type="button" ${latest ? "" : "disabled"}>Manifest</button>
      </div>
      <p class="kpi-meta" style="margin-top:8px;">${latest ? `Batch ${esc(latest.batch_code)} is ${esc(latest.status)}. Filed ${latest.succeeded_messages}. Failed ${latest.failed_messages}.` : "No batch yet."}</p>
      <div id="mig-preview"></div>
    </div>
  `;

  const noticeEl = container.querySelector("#mig-notice");
  const previewEl = container.querySelector("#mig-preview");
  const partsEl = container.querySelector("#mig-parts");
  const trashNotice = container.querySelector("#trash-notice");
  const batchId = latest ? latest.id : 0;

  container.querySelector("#trash-go").addEventListener("click", async () => {
    const subject = container.querySelector("#trash-subject").value.trim();
    if (subject.length < 4) {
      trashNotice.textContent = "Type at least 4 characters of the subject.";
      return;
    }
    trashNotice.textContent = "Moving matching mail in your mailbox to Deleted Items. Five thousand of them can take a few minutes.";
    try {
      const data = await apiJson("/api/v1/outlook/trash", {
        method: "POST",
        body: JSON.stringify({ subject }),
      });
      if (data.ok === false) throw new Error(data.error || "Outlook did not trash the mail.");
      trashNotice.textContent = "Moved " + data.trashed + " to Deleted Items in " + (data.mailbox || "your mailbox") + ". Failed " + (data.failed || 0) + ".";
    } catch (err) {
      trashNotice.textContent = err.message;
    }
  });

  container.querySelector("#mig-chop").addEventListener("click", async () => {
    const raw = Number(container.querySelector("#mig-rows").value);
    const rows = Math.min(15000, Math.max(100, raw || 1000));
    partsEl.textContent = "Writing files of " + rows + " rows...";
    try {
      const data = await apiJson("/api/v1/export/work-ai-parts?rows=" + rows);
      const parts = data.parts || [];
      if (!parts.length) {
        partsEl.textContent = "No scanned mail to export.";
        return;
      }
      const links = parts.map((part) => `<a href="${esc(part.href)}">${esc(part.file)}</a> (${part.rows})`).join("<br>");
      partsEl.innerHTML = `<p class="kpi-meta">${parts.length} files, ${rows} rows each. Also in data/exports/work-ai-parts.</p>${links}`;
    } catch (err) {
      partsEl.textContent = err.message;
    }
  });

  function stores() {
    return {
      source_store: container.querySelector("#mig-source").value.trim(),
      dest_store: container.querySelector("#mig-dest").value.trim(),
    };
  }

  function mailboxBody() {
    return {
      source_mailbox: container.querySelector("#mig-source").value.trim(),
      dest_mailbox: container.querySelector("#mig-dest").value.trim(),
      mailbox: container.querySelector("#mig-dest").value.trim(),
      folder_name: container.querySelector("#mig-folder").value.trim(),
    };
  }

  container.querySelector("#mig-create").addEventListener("click", async () => {
    const body = mailboxBody();
    if (!body.folder_name) {
      show("Type a folder name. In Outlook, click the shared Inbox first.");
      return;
    }
    show("Creating the folder in the Outlook folder you have open...");
    try {
      const data = await apiJson("/api/v1/outlook/folder/open", {
        method: "POST",
        body: JSON.stringify({ folder_name: body.folder_name }),
      });
      if (data.ok === false) throw new Error(data.error || "Outlook did not create the folder.");
      show("Created in " + (data.store_name || "Outlook") + ": " + (data.folder_path || body.folder_name));
    } catch (err) {
      show(err.message);
    }
  });

  container.querySelector("#mig-move").addEventListener("click", async () => {
    const body = mailboxBody();
    if (!body.source_mailbox || !body.dest_mailbox || !body.folder_name) {
      show("Type the source mailbox, the destination mailbox, and the folder name.");
      return;
    }
    if (!window.confirm("Move up to 25 messages from the Inbox of " + body.source_mailbox + " into " + body.folder_name + " in " + body.dest_mailbox + "?")) return;
    show("Moving mail in Outlook...");
    try {
      const data = await apiJson("/api/v1/outlook/mailbox/move", {
        method: "POST",
        body: JSON.stringify(body),
      });
      if (data.ok === false) throw new Error(data.error || "Outlook did not move the mail.");
      show("Moved " + (data.moved || 0) + " of " + (data.found || 0) + " into " + (data.folder_path || body.folder_name) + ". Failed " + (data.failed || 0) + ".");
    } catch (err) {
      show(err.message);
    }
  });

  function show(text) {
    noticeEl.textContent = text;
  }

  container.querySelector("#mig-build").addEventListener("click", async () => {
    show("Building the batch...");
    try {
      const data = await apiJson("/api/v1/migration/batch", {
        method: "POST",
        body: JSON.stringify(stores()),
      });
      if (data.ok === false) throw new Error(data.error || "Could not build a batch.");
      show(`Queued ${data.queued} message(s) in ${data.batch_code}. Dry-run before filing.`);
      await renderMigration(container);
    } catch (err) {
      show(err.message);
    }
  });

  container.querySelector("#mig-dry")?.addEventListener("click", async () => {
    show("Dry run only. Nothing is moved.");
    try {
      const data = await apiJson("/api/v1/migration/dry-run", {
        method: "POST",
        body: JSON.stringify({ batch_id: batchId }),
      });
      if (data.ok === false) throw new Error(data.error || "Dry run failed.");
      const rows = data.preview || [];
      previewEl.innerHTML = rows.length
        ? `<table style="width:100%;border-collapse:collapse;font-size:13px;"><tbody>${rows.map((row) => `<tr><td style="padding:4px;border-bottom:1px solid var(--line, #ddd);">${esc(row.subject)}</td><td style="padding:4px;border-bottom:1px solid var(--line, #ddd);">${esc(row.folder_path)}</td></tr>`).join("")}</tbody></table>`
        : "<p class='kpi-meta'>This batch has no rows.</p>";
      show(data.note || "Dry run ready.");
    } catch (err) {
      show(err.message);
    }
  });

  container.querySelector("#mig-run")?.addEventListener("click", async () => {
    const chosen = stores();
    if (!window.confirm("File the next 25 queued messages into Outlook?")) return;
    show("Filing into Outlook...");
    try {
      const data = await apiJson("/api/v1/migration/run", {
        method: "POST",
        body: JSON.stringify({ batch_id: batchId, ...chosen }),
      });
      if (data.ok === false && !data.moved) throw new Error((data.errors && data.errors[0]) || data.error || "Filing failed.");
      show(`Filed ${data.moved || 0}. Failed ${data.failed || 0}. ${data.errors && data.errors[0] ? data.errors[0] : ""}`);
      await renderMigration(container);
    } catch (err) {
      show(err.message);
    }
  });

  container.querySelector("#mig-verify")?.addEventListener("click", async () => {
    show("Checking the destination mailbox...");
    try {
      const data = await apiJson("/api/v1/migration/verify", {
        method: "POST",
        body: JSON.stringify({ batch_id: batchId, ...stores() }),
      });
      if (data.ok === false && data.error) throw new Error(data.error);
      show(`Verified ${data.verified || 0}. Mismatched ${data.mismatched || 0}. ${data.note || ""}`);
    } catch (err) {
      show(err.message);
    }
  });

  container.querySelector("#mig-manifest")?.addEventListener("click", async () => {
    try {
      const data = await apiJson(`/api/v1/migration/manifest?batch_id=${batchId}`);
      const blob = new Blob([JSON.stringify(data.payload, null, 2)], { type: "application/json" });
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = data.filename || "migration-manifest.json";
      link.click();
      show(`Manifest ${data.filename} downloaded.`);
    } catch (err) {
      show(err.message);
    }
  });

  if (notice) show(notice);
}
