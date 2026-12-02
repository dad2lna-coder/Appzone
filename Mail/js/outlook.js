// MailOps Classic Outlook COM Integration Panel (Milestones 1 & 2 - Persistent Stores)
import { mountOutlookScanner } from "./outlook_scanner.js?v=m4";

const PREFS_KEY = "mailops_outlook_prefs_v1";

function loadPrefs() {
  try {
    const raw = window.localStorage.getItem(PREFS_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function savePrefs(patch) {
  try {
    const cur = loadPrefs();
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ ...cur, ...patch }));
  } catch {
    // Ignore storage quota errors
  }
}

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
  return data;
}

function esc(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmt(v) {
  return Number(v ?? 0).toLocaleString();
}

export async function mountOutlookPanel(container) {
  if (!container) return;

  container.innerHTML = [
    '<div class="card" style="padding:18px;border:2px solid #102746;margin-bottom:16px;">',
    '  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px;">',
    '    <div>',
    '      <h3 style="margin:0 0 4px 0;">Classic Outlook Desktop Connector (Primary - COM)</h3>',
    '      <p style="margin:0;font-size:13px;opacity:0.85;">Uses your authenticated Classic Outlook profile directly. No Graph credentials required. Read-only mode enforced.</p>',
    '    </div>',
    '    <span style="padding:4px 10px;border-radius:999px;background:#dbeafe;color:#1d4ed8;font-size:12px;font-weight:600;">READ-ONLY COM</span>',
    '  </div>',
    '  <div id="ol-env" style="font-size:12px;opacity:0.85;margin-bottom:12px;">Checking portable Python COM bridge...</div>',
    '  <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;">',
    '    <button id="ol-btn-connect" class="btn btn-primary">1. Connect &amp; Enumerate Outlook Stores</button>',
    '    <button id="ol-btn-folders" class="btn">2. Inspect Source Folders (Read-Only)</button>',
    '  </div>',
    '  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px;margin-bottom:12px;">',
    '    <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">',
    '      <span><strong>Source Mailbox Store</strong></span>',
    '      <select id="ol-source-store"><option value="">-- Click Connect to load stores --</option></select>',
    '    </label>',
    '    <label style="display:flex;flex-direction:column;gap:4px;font-size:13px;">',
    '      <span><strong>Authorized Shared Mailbox Store</strong></span>',
    '      <select id="ol-shared-store"><option value="">-- Click Connect to load stores --</option></select>',
    '    </label>',
    '  </div>',
    '  <div style="margin-bottom:12px;">',
    '    <button id="ol-btn-save" class="btn">Save Selected Stores</button>',
    '  </div>',
    '  <div id="ol-status" style="font-size:13px;margin-bottom:10px;"></div>',
    '  <div id="ol-folders-box" style="max-height:240px;overflow:auto;"></div>',
    '  <div id="ol-preview-box" style="margin-top:12px;max-height:240px;overflow:auto;"></div>',
    '  <div id="ol-scanner-slot"></div>',
    '</div>'
  ].join("\n");

  const envEl = container.querySelector("#ol-env");
  const statusEl = container.querySelector("#ol-status");
  const srcSel = container.querySelector("#ol-source-store");
  const shrSel = container.querySelector("#ol-shared-store");
  const foldersBox = container.querySelector("#ol-folders-box");
  const previewBox = container.querySelector("#ol-preview-box");
  const scannerSlot = container.querySelector("#ol-scanner-slot");

  const prefs = loadPrefs();
  let cachedStores = Array.isArray(prefs.stores) ? prefs.stores : [];
  let savedSource = String(prefs.source_store || "");
  let savedShared = String(prefs.shared_store || "");

  function populateSelect(sel, stores, preferred) {
    sel.innerHTML = '<option value="">-- Select Store --</option>';
    const seen = new Set();
    for (const s of stores) {
      const name = typeof s === "string" ? s : String(s.display_name || s.name || s.DisplayName || "");
      if (!name || seen.has(name)) continue;
      seen.add(name);
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      if (preferred && name === preferred) opt.selected = true;
      sel.appendChild(opt);
    }
    if (preferred && !seen.has(preferred)) {
      const opt = document.createElement("option");
      opt.value = preferred;
      opt.textContent = preferred;
      opt.selected = true;
      sel.appendChild(opt);
    }
  }

  if (cachedStores.length > 0 || savedSource || savedShared) {
    populateSelect(srcSel, cachedStores, savedSource);
    populateSelect(shrSel, cachedStores, savedShared);
  }

  srcSel.addEventListener("change", () => {
    savedSource = srcSel.value;
    savePrefs({ source_store: savedSource });
  });

  shrSel.addEventListener("change", () => {
    savedShared = shrSel.value;
    savePrefs({ shared_store: savedShared });
  });

  async function loadStatus() {
    try {
      const st = await apiJson("/api/v1/outlook/status");
      const cfg = st.config || st;
      const srvSource = cfg.source_store || cfg.source_store_name || cfg.source_mailbox || "";
      const srvShared = cfg.shared_store || cfg.shared_store_name || cfg.target_store || "";
      if (srvSource) savedSource = srvSource;
      if (srvShared) savedShared = srvShared;
      if (Array.isArray(st.stores) && st.stores.length > 0) {
        cachedStores = st.stores.map((s) => (typeof s === "string" ? s : String(s.display_name || s.name || s.DisplayName || ""))).filter(Boolean);
      }
      savePrefs({ stores: cachedStores, source_store: savedSource, shared_store: savedShared });
      if (cachedStores.length > 0 || savedSource || savedShared) {
        populateSelect(srcSel, cachedStores, savedSource);
        populateSelect(shrSel, cachedStores, savedShared);
      }
      const drv = st.driver || (st.pywin32_available ? "pywin32" : "PowerShell STA COM");
      envEl.textContent = "COM Driver: " + drv + (savedSource ? " | Source: " + savedSource : "") + (savedShared ? " | Shared: " + savedShared : "");
    } catch (e) {
      envEl.textContent = "Status check: " + e.message;
    }
  }

  container.querySelector("#ol-btn-connect").addEventListener("click", async () => {
    statusEl.textContent = "Connecting to Classic Outlook profile...";
    try {
      const res = await apiJson("/api/v1/outlook/connect", { method: "POST", body: "{}" });
      if (res.ok === false || res.error) throw new Error(res.error || "Failed to connect to Outlook");
      const stores = res.stores || (res.data && res.data.stores) || [];
      cachedStores = stores.map((s) => (typeof s === "string" ? s : String(s.display_name || s.name || s.DisplayName || ""))).filter(Boolean);
      const preferredSrc = savedSource || srcSel.value;
      const preferredShr = savedShared || shrSel.value;
      populateSelect(srcSel, cachedStores, preferredSrc);
      populateSelect(shrSel, cachedStores, preferredShr);
      savePrefs({ stores: cachedStores, source_store: srcSel.value, shared_store: shrSel.value });
      const profile = res.profile || res.profile_name || "Outlook";
      statusEl.textContent = "Connected! Found " + cachedStores.length + " Outlook stores (Profile: " + profile + ").";
    } catch (e) {
      statusEl.textContent = "Connection error: " + e.message;
    }
  });

  container.querySelector("#ol-btn-save").addEventListener("click", async () => {
    savedSource = srcSel.value;
    savedShared = shrSel.value;
    savePrefs({ stores: cachedStores, source_store: savedSource, shared_store: savedShared });
    try {
      const res = await apiJson("/api/v1/outlook/config", {
        method: "POST",
        body: JSON.stringify({
          source_store: savedSource,
          source_store_name: savedSource,
          shared_store: savedShared,
          shared_store_name: savedShared,
        })
      });
      if (res.ok === false || res.error) throw new Error(res.error || "Save failed");
      statusEl.textContent = "Saved Outlook store selection (persisted across reloads).";
    } catch (e) {
      statusEl.textContent = "Saved locally; backend config note: " + e.message;
    }
  });

  container.querySelector("#ol-btn-folders").addEventListener("click", async () => {
    const store = srcSel.value || savedSource;
    if (!store) { statusEl.textContent = "Select a Source Mailbox Store first."; return; }
    statusEl.textContent = "Enumerating folders in " + store + "...";
    foldersBox.innerHTML = "";
    try {
      const res = await apiJson("/api/v1/outlook/folders", {
        method: "POST",
        body: JSON.stringify({ store_name: store })
      });
      if (res.ok === false || res.error) throw new Error(res.error || "Folder enumeration failed");
      const folders = res.folders || (res.data && res.data.folders) || [];
      statusEl.textContent = "Found " + folders.length + " folders in " + store + ".";
      let html = '<table style="width:100%;border-collapse:collapse;font-size:12px;"><thead><tr><th style="text-align:left;padding:6px;border-bottom:1px solid #cbd5e1;">Folder Path</th><th style="text-align:right;padding:6px;border-bottom:1px solid #cbd5e1;">Items</th><th style="padding:6px;border-bottom:1px solid #cbd5e1;">Action</th></tr></thead><tbody>';
      for (const f of folders.slice(0, 80)) {
        html += '<tr><td style="padding:5px;border-bottom:1px solid #e2e8f0;">' + esc(f.path || f.name) + '</td><td style="padding:5px;text-align:right;border-bottom:1px solid #e2e8f0;">' + fmt(f.item_count) + '</td><td style="padding:5px;text-align:center;border-bottom:1px solid #e2e8f0;"><button class="btn ol-prev-btn" data-eid="' + esc(f.entry_id) + '" style="font-size:11px;padding:2px 8px;">Preview (25)</button></td></tr>';
      }
      html += '</tbody></table>';
      foldersBox.innerHTML = html;
      foldersBox.querySelectorAll(".ol-prev-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          previewBox.textContent = "Loading 25 MAPI GetTable() headers...";
          try {
            const p = await apiJson("/api/v1/outlook/preview", {
              method: "POST",
              body: JSON.stringify({ store_name: store, folder_entry_id: btn.dataset.eid, limit: 25 })
            });
            if (p.ok === false || p.error) throw new Error(p.error || "Preview failed");
            const items = p.items || (p.data && p.data.items) || [];
            let ph = '<div style="font-size:12px;font-weight:600;margin-bottom:6px;">Metadata Preview (' + items.length + ' items, no bodies downloaded)</div><table style="width:100%;border-collapse:collapse;font-size:12px;"><thead><tr><th style="text-align:left;padding:4px;border-bottom:1px solid #cbd5e1;">Received</th><th style="text-align:left;padding:4px;border-bottom:1px solid #cbd5e1;">Sender</th><th style="text-align:left;padding:4px;border-bottom:1px solid #cbd5e1;">Subject</th></tr></thead><tbody>';
            for (const it of items) {
              ph += '<tr><td style="padding:4px;border-bottom:1px solid #e2e8f0;white-space:nowrap;">' + esc(it.received_time) + '</td><td style="padding:4px;border-bottom:1px solid #e2e8f0;">' + esc(it.sender_name || it.sender_email) + '</td><td style="padding:4px;border-bottom:1px solid #e2e8f0;">' + esc(it.subject) + '</td></tr>';
            }
            ph += '</tbody></table>';
            previewBox.innerHTML = ph;
          } catch (err) {
            previewBox.textContent = "Preview error: " + err.message;
          }
        });
      });
    } catch (e) {
      statusEl.textContent = "Folder error: " + e.message;
    }
  });

  await loadStatus();
  mountOutlookScanner(scannerSlot, () => srcSel.value || savedSource);
}

export const renderOutlookPanel = mountOutlookPanel;
export default mountOutlookPanel;
