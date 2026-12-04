// MailOps Outlook Read-Only Inventory Scanner UI (Milestone 2 - Live Data Edition)

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
  return data;
}

function fmt(v) {
  return Number(v ?? 0).toLocaleString();
}

function esc(v) {
  return String(v ?? "")
    .replace(/&/g, "&")
    .replace(/</g, "<")
    .replace(/>/g, ">");
}

export function mountOutlookScanner(container, getSelectedStoreFn) {
  if (!container) return;

  container.innerHTML = [
    '<div style="margin-top:16px;padding-top:14px;border-top:1px solid #cbd5e1;">',
    '  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">',
    '    <div>',
    '      <h4 style="margin:0 0 2px 0;">Milestone 2: Live Read-Only Outlook Inventory Scanner (50,000+ Scale)</h4>',
    '      <p style="margin:0;font-size:12px;opacity:0.85;">Streams MAPI GetTable() headers directly into SQLite (no bodies/attachments downloaded). Checkpointed &amp; resumable.</p>',
    '    </div>',
    '    <div style="display:flex;gap:6px;align-items:center;">',
    '      <span id="ol-live-badge" style="padding:4px 10px;border-radius:999px;background:#dcfce7;color:#166534;font-size:12px;font-weight:600;">LIVE DATA</span>',
    '      <span id="ol-scan-badge" style="padding:4px 10px;border-radius:999px;background:#e2e8f0;font-size:12px;font-weight:600;">IDLE</span>',
    '    </div>',
    '  </div>',
    '  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;margin-bottom:12px;">',
    '    <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">',
    '      <span><strong>Sync Mode</strong></span>',
    '      <select id="ol-scan-mode">',
    '        <option value="incremental" selected>Incremental (Skip Completed Folders)</option>',
    '        <option value="full">Full Rescan (All Folders)</option>',
    '      </select>',
    '    </label>',
    '    <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">',
    '      <span><strong>Safety Cap (Messages)</strong></span>',
    '      <select id="ol-scan-cap">',
    '        <option value="250">250 (Quick Smoke Test)</option>',
    '        <option value="1000">1,000 (Initial Validation)</option>',
    '        <option value="5000" selected>5,000 (Fast Live Batch)</option>',
    '        <option value="25000">25,000 (Large Mailbox)</option>',
    '        <option value="60000">60,000 (Whole Mailbox)</option>',
    '        <option value="0">Unlimited (50,000+ Full Inventory)</option>',
    '      </select>',
    '    </label>',
    '    <label style="display:flex;align-items:center;gap:8px;font-size:13px;padding-top:18px;">',
    '      <input id="ol-scan-bodies" type="checkbox" />',
    '      <span>Read sender and body (about 40 per second)</span>',
    '    </label>',
    '    <label style="display:flex;align-items:center;gap:8px;font-size:13px;padding-top:18px;">',
    '      <input id="ol-scan-exclude" type="checkbox" checked />',
    '      <span>Skip Deleted/Junk/System folders</span>',
    '    </label>',
    '  </div>',
    '  <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;">',
    '    <button id="ol-scan-start" class="btn btn-primary">Start Read-Only Inventory Scan</button>',
    '    <button id="ol-scan-structure" class="btn">Email columns</button>',
    '    <button id="ol-scan-pause" class="btn">Pause &amp; Save Checkpoint</button>',
    '    <button id="ol-scan-reset" class="btn">Reset Checkpoints</button>',
    '    <button id="ol-scan-purge" class="btn" style="border-color:#dc2626;color:#991b1b;">Clear Demo Data (Live Mode)</button>',
    '  </div>',
    '  <div style="background:#e2e8f0;border-radius:6px;height:10px;overflow:hidden;margin-bottom:10px;">',
    '    <div id="ol-scan-bar" style="height:100%;width:0%;background:#102746;transition:width 0.3s;"></div>',
    '  </div>',
    '  <div id="ol-scan-stats" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:8px;font-size:12px;margin-bottom:8px;"></div>',
    '  <div id="ol-scan-msg" style="font-size:12px;opacity:0.9;"></div>',
    '  <div id="ol-scan-err" style="font-size:12px;color:#991b1b;font-weight:600;margin-top:4px;"></div>',
    '  <div id="ol-structure" style="margin-top:12px;font-size:12px;"></div>',
    '</div>'
  ].join("\n");

  const liveBadge = container.querySelector("#ol-live-badge");
  const badge = container.querySelector("#ol-scan-badge");
  const bar = container.querySelector("#ol-scan-bar");
  const stats = container.querySelector("#ol-scan-stats");
  const msg = container.querySelector("#ol-scan-msg");
  const errEl = container.querySelector("#ol-scan-err");
  const modeSel = container.querySelector("#ol-scan-mode");
  const capSel = container.querySelector("#ol-scan-cap");
  const exclChk = container.querySelector("#ol-scan-exclude");
  const bodyChk = container.querySelector("#ol-scan-bodies");
  const structureEl = container.querySelector("#ol-structure");
  let pollTimer = null;
  let inFlight = false;

  function stopPolling() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function schedulePoll() {
    stopPolling();
    if (!container.isConnected) return;
    pollTimer = setTimeout(refresh, 2000);
  }

  function statBox(label, val) {
    return '<div style="background:#f8fafc;padding:8px;border-radius:6px;border:1px solid #e2e8f0;"><div style="opacity:0.7;">' + label + '</div><strong>' + val + '</strong></div>';
  }

  function renderState(s) {
    if (!container.isConnected) {
      stopPolling();
      return;
    }
    const st = String(s.status || "idle").toUpperCase();
    badge.textContent = st;
    badge.style.background = st === "RUNNING" ? "#dbeafe" : st === "COMPLETED" ? "#dcfce7" : st === "ERROR" ? "#fee2e2" : "#e2e8f0";
    badge.style.color = st === "RUNNING" ? "#1d4ed8" : st === "COMPLETED" ? "#166534" : st === "ERROR" ? "#991b1b" : "#334155";

    const cp = s.checkpoints || {};
    liveBadge.textContent = cp.live_mode ? "LIVE MODE" : "DEMO + LIVE";
    liveBadge.style.background = cp.live_mode ? "#dcfce7" : "#fef3c7";
    liveBadge.style.color = cp.live_mode ? "#166534" : "#92400e";

    const fDisc = Number(s.folders_discovered || 0);
    const fDone = Number(s.folders_completed || 0);
    const pct = st === "COMPLETED" ? 100 : fDisc > 0 ? Math.min(99, Math.round((fDone / fDisc) * 100)) : 0;
    bar.style.width = pct + "%";

    stats.innerHTML = [
      statBox("Scanned", fmt(s.messages_scanned)),
      statBox("Indexed (SQLite)", fmt(s.messages_inserted)),
      statBox("Messages in DB", fmt(cp.live_messages_in_db)),
      statBox("Dupes Skipped", fmt(s.duplicates_skipped)),
      statBox("Folders", fmt(fDone) + " / " + fmt(fDisc)),
      statBox("Errors", fmt(s.errors)),
      statBox("Speed", fmt(s.rate_per_sec) + " msg/s")
    ].join("");

    msg.textContent = (s.current_folder ? "[" + s.current_folder + "] " : "") + (s.last_message || "");
    errEl.textContent = s.last_error ? ("Last error: " + s.last_error) : "";

    if (st === "RUNNING") {
      schedulePoll();
    } else {
      stopPolling();
    }
  }

  async function refresh() {
    if (inFlight || !container.isConnected) return;
    inFlight = true;
    try {
      const data = await apiJson("/api/v1/outlook/scanner/status");
      renderState(data);
    } catch (e) {
      errEl.textContent = "Scanner status error: " + e.message;
      stopPolling();
    } finally {
      inFlight = false;
    }
  }

  container.querySelector("#ol-scan-structure").addEventListener("click", async () => {
    const storeName = typeof getSelectedStoreFn === "function" ? getSelectedStoreFn() : "";
    if (!storeName) {
      errEl.textContent = "Select a Source Mailbox Store above first.";
      return;
    }
    errEl.textContent = "";
    structureEl.textContent = "Reading the columns on one email in " + storeName + "...";
    try {
      const res = await apiJson("/api/v1/outlook/columns", {
        method: "POST",
        body: JSON.stringify({ store_name: storeName })
      });
      if (res.ok === false) throw new Error(res.error || "Outlook did not return columns");
      const fields = res.fields || [];
      const tableCols = res.table_columns || [];
      const fieldRows = fields.map((field) => "<tr><td>" + esc(field.access) + "</td><td>" + esc(field.outlook) + "</td><td>" + esc(field.sample || "") + "</td></tr>").join("");
      const tableRows = tableCols.map((col) => "<tr><td>" + esc(col.column || col) + "</td><td>" + esc(col.sample || "") + "</td></tr>").join("");
      structureEl.innerHTML = "<p>One email: " + esc(res.sample_subject || "") + ". Saved as data/exports/email-columns.json.</p>"
        + "<h4>Opened message</h4><table style=\"width:100%;border-collapse:collapse;\"><thead><tr><th>Access column</th><th>Outlook field</th><th>Value</th></tr></thead><tbody>" + fieldRows + "</tbody></table>"
        + "<h4>Fast table columns</h4><table style=\"width:100%;border-collapse:collapse;\"><thead><tr><th>Column</th><th>Value</th></tr></thead><tbody>" + tableRows + "</tbody></table>";
    } catch (e) {
      structureEl.textContent = e.message;
    }
  });

  container.querySelector("#ol-scan-start").addEventListener("click", async () => {
    const storeName = typeof getSelectedStoreFn === "function" ? getSelectedStoreFn() : "";
    if (!storeName) {
      errEl.textContent = "Select a Source Mailbox Store above first (or click 1. Connect & Enumerate Outlook Stores).";
      return;
    }
    errEl.textContent = "";
    msg.textContent = "Starting read-only scan on " + storeName + "...";
    try {
      const res = await apiJson("/api/v1/outlook/scanner/start", {
        method: "POST",
        body: JSON.stringify({
          store_name: storeName,
          sync_mode: modeSel.value,
          max_messages: Number(capSel.value),
          exclude_system: exclChk.checked,
          read_item: bodyChk.checked
        })
      });
      if (res.ok === false) throw new Error(res.error || "Unable to start scan");
      renderState(res.state);
    } catch (e) {
      errEl.textContent = "Start failed: " + e.message;
    }
  });

  container.querySelector("#ol-scan-pause").addEventListener("click", async () => {
    try {
      const res = await apiJson("/api/v1/outlook/scanner/pause", { method: "POST", body: "{}" });
      renderState(res.state);
    } catch (e) {
      errEl.textContent = "Pause failed: " + e.message;
    }
  });

  container.querySelector("#ol-scan-reset").addEventListener("click", async () => {
    const storeName = typeof getSelectedStoreFn === "function" ? getSelectedStoreFn() : "";
    try {
      const res = await apiJson("/api/v1/outlook/scanner/reset", {
        method: "POST",
        body: JSON.stringify({ store_name: storeName })
      });
      errEl.textContent = "";
      msg.textContent = "Checkpoints reset. Ready to scan.";
      renderState(res.state);
    } catch (e) {
      errEl.textContent = "Reset failed: " + e.message;
    }
  });

  container.querySelector("#ol-scan-purge").addEventListener("click", async () => {
    if (!window.confirm("Clear all demo/cached messages and switch MailOps to 100% live Outlook data?")) return;
    try {
      const res = await apiJson("/api/v1/outlook/scanner/purge-demo", { method: "POST", body: "{}" });
      renderState(res.state);
    } catch (e) {
      errEl.textContent = "Purge failed: " + e.message;
    }
  });

  refresh();
}
