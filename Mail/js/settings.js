import { mountOutlookPanel } from "./outlook.js?v=m4";
import { renderOutlookPanel } from "./outlook.js?v=m4";
// MailOps Phase 7: Settings & Microsoft Graph Connection Testing (Vanilla ES Module)

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export async function renderSettings(container) {
  const root = typeof container === "string" ? document.querySelector(container) : container;
  if (!root) return;

  root.innerHTML = `<div class="card"><p>Loading Settings &amp; Microsoft Graph diagnostics...</p></div>`;

  let state;
  try {
    state = await apiJson("/api/v1/settings");
  } catch (err) {
    root.innerHTML = `<div class="card"><h3>Settings</h3><p class="text-danger">Unable to load settings: ${esc(err.message)}</p></div>`;
    return;
  }

  const cfg = state.config || {};
  const auth = state.auth || {};
  const backups = state.backups || [];

  root.innerHTML = `
    <div class="settings-view" style="display:grid;gap:16px;max-width:1040px;">
      <div id="outlook-com-mount"></div>
      <div id="outlook-com-mount"></div>
      <div class="card" style="padding:18px;">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
          <div>
            <h2 style="margin:0 0 4px 0;">Settings &amp; Microsoft Graph Connection</h2>
            <p style="margin:0;opacity:0.8;">Configure delegated least-privilege access, Disconnected Demo Mode, and SQLite backups.</p>
          </div>
          <span style="padding:6px 12px;border-radius:999px;background:#e6f4ea;color:#137333;font-weight:600;font-size:12px;">
            Read-Only Enforced
          </span>
        </div>
      </div>

      <div class="card" style="padding:18px;">
        <h3 style="margin-top:0;">1. Operating Mode &amp; Mailbox Configuration</h3>
        <label style="display:flex;align-items:center;gap:10px;margin-bottom:14px;cursor:pointer;">
          <input type="checkbox" id="cfg-demo-mode" ${cfg.demo_mode ? "checked" : ""} />
          <span><strong>Disconnected Demo Mode</strong> (no live Microsoft Graph network calls; uses local SQLite dataset)</span>
        </label>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;">
          <label style="display:flex;flex-direction:column;gap:4px;">
            <span>Entra Tenant ID (GUID or domain)</span>
            <input id="cfg-tenant-id" type="text" value="${esc(cfg.tenant_id)}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" />
          </label>
          <label style="display:flex;flex-direction:column;gap:4px;">
            <span>App Registration Client ID (Public Client)</span>
            <input id="cfg-client-id" type="text" value="${esc(cfg.client_id)}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" />
          </label>
          <label style="display:flex;flex-direction:column;gap:4px;">
            <span>Source Mailbox (UPN / Email)</span>
            <input id="cfg-source-mb" type="email" value="${esc(cfg.source_mailbox)}" placeholder="operator@company.com" />
          </label>
          <label style="display:flex;flex-direction:column;gap:4px;">
            <span>Shared / Target Mailbox (UPN / Email)</span>
            <input id="cfg-shared-mb" type="email" value="${esc(cfg.shared_mailbox)}" placeholder="shared-inbox@company.com" />
          </label>
        </div>
        <div style="margin-top:14px;display:flex;align-items:center;gap:12px;">
          <button id="btn-save-settings" class="btn btn-primary">Save Configuration</button>
          <span id="settings-save-msg" style="font-size:13px;"></span>
        </div>
        <p style="margin:10px 0 0 0;font-size:12px;opacity:0.75;">
          Security rule: No passwords, client secrets, or OAuth tokens are ever stored in config.json or browser storage.
        </p>
      </div>

      <div class="card" style="padding:18px;">
        <h3 style="margin-top:0;">2. Delegated Sign-In (Device Code Flow) &amp; Connection Test</h3>
        <p style="margin:0 0 12px 0;font-size:13px;">
          Status: <strong>${auth.authenticated ? "Ready" : "Not Signed In"}</strong>
          ${auth.account_hint ? ` (${esc(auth.account_hint)})` : ""}
        </p>
        <div style="display:flex;flex-wrap:wrap;gap:10px;margin-bottom:12px;">
          <button id="btn-start-device" class="btn btn-primary">Start Device Code Sign-In</button>
          <button id="btn-poll-device" class="btn">Check Sign-In Status</button>
          <button id="btn-test-conn" class="btn">Test Graph Connection</button>
          <button id="btn-sign-out" class="btn">Sign Out (Clear Memory)</button>
        </div>
        <div id="device-code-box" style="display:none;padding:12px;border:1px solid #cbd5e1;border-radius:8px;margin-bottom:12px;background:#f8fafc;"></div>
        <div id="diag-output"></div>
      </div>

      <div class="card" style="padding:18px;">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
          <h3 style="margin:0;">3. SQLite Database Backups</h3>
          <button id="btn-create-backup" class="btn btn-primary">Create Backup Now</button>
        </div>
        <div id="backup-list" style="margin-top:12px;">
          ${renderBackupTable(backups)}
        </div>
      </div>
    </div>
  `;

  const olMount = root.querySelector("#outlook-com-mount");
  if (olMount) renderOutlookPanel(olMount);

  mountOutlookPanel(root.querySelector("#outlook-com-mount"));

  root.querySelector("#btn-save-settings").addEventListener("click", async () => {
    const msg = root.querySelector("#settings-save-msg");
    msg.textContent = "Saving...";
    try {
      await apiJson("/api/v1/settings", {
        method: "POST",
        body: JSON.stringify({
          demo_mode: root.querySelector("#cfg-demo-mode").checked,
          tenant_id: root.querySelector("#cfg-tenant-id").value.trim(),
          client_id: root.querySelector("#cfg-client-id").value.trim(),
          source_mailbox: root.querySelector("#cfg-source-mb").value.trim(),
          shared_mailbox: root.querySelector("#cfg-shared-mb").value.trim(),
        }),
      });
      msg.textContent = "Saved.";
      setTimeout(() => renderSettings(root), 400);
    } catch (err) {
      msg.textContent = `Error: ${err.message}`;
    }
  });

  root.querySelector("#btn-start-device").addEventListener("click", async () => {
    const box = root.querySelector("#device-code-box");
    box.style.display = "block";
    box.innerHTML = "Requesting device code from Microsoft Entra ID...";
    try {
      const data = await apiJson("/api/v1/graph/device-code", { method: "POST", body: "{}" });
      if (!data.ok) {
        box.innerHTML = `<span style="color:#b91c1c;">${esc(data.error)}</span>`;
        return;
      }
      if (data.demo_mode) {
        box.innerHTML = `<span>${esc(data.message)}</span>`;
        return;
      }
      box.innerHTML = `
        <div><strong>Step 1:</strong> Open <a href="${esc(data.verification_uri)}" target="_blank" rel="noopener">${esc(data.verification_uri)}</a></div>
        <div style="margin-top:6px;"><strong>Step 2:</strong> Enter code: <code style="font-size:16px;padding:2px 8px;background:#e2e8f0;border-radius:4px;">${esc(data.user_code)}</code></div>
        <div style="margin-top:6px;font-size:12px;opacity:0.8;">After approving in your browser, click <strong>Check Sign-In Status</strong>.</div>
      `;
    } catch (err) {
      box.innerHTML = `<span style="color:#b91c1c;">${esc(err.message)}</span>`;
    }
  });

  root.querySelector("#btn-poll-device").addEventListener("click", async () => {
    const box = root.querySelector("#device-code-box");
    box.style.display = "block";
    try {
      const data = await apiJson("/api/v1/graph/poll", { method: "POST", body: "{}" });
      if (data.status === "authenticated") {
        box.innerHTML = `<strong style="color:#137333;">Signed in! Token held in memory only.</strong>`;
        setTimeout(() => renderSettings(root), 500);
      } else if (data.status === "pending") {
        box.innerHTML = `<span>${esc(data.message)}</span>`;
      } else {
        box.innerHTML = `<span style="color:#b91c1c;">${esc(data.error || data.status)}</span>`;
      }
    } catch (err) {
      box.innerHTML = `<span style="color:#b91c1c;">${esc(err.message)}</span>`;
    }
  });

  root.querySelector("#btn-sign-out").addEventListener("click", async () => {
    await apiJson("/api/v1/graph/sign-out", { method: "POST", body: "{}" });
    renderSettings(root);
  });

  root.querySelector("#btn-test-conn").addEventListener("click", async () => {
    const out = root.querySelector("#diag-output");
    out.innerHTML = "Running diagnostics...";
    try {
      const res = await apiJson("/api/v1/graph/test", { method: "POST", body: "{}" });
      const checksHtml = (res.checks || [])
        .map((c) => `<li><strong>${esc(c.name)}:</strong> ${c.ok ? "PASS" : "FAIL"} — ${esc(c.detail)}</li>`)
        .join("");
      const scopesHtml = (res.scope_matrix || [])
        .map((s) => `<tr><td><code>${esc(s.scope)}</code></td><td>${esc(s.status)}</td><td>${esc(s.purpose)}</td></tr>`)
        .join("");
      out.innerHTML = `
        ${res.error ? `<p style="color:#b91c1c;"><strong>${esc(res.error)}</strong></p>` : ""}
        ${checksHtml ? `<ul style="margin:8px 0 12px 18px;">${checksHtml}</ul>` : ""}
        <table style="width:100%;border-collapse:collapse;font-size:13px;">
          <thead><tr><th style="text-align:left;border-bottom:1px solid #cbd5e1;padding:6px;">Scope</th><th style="text-align:left;border-bottom:1px solid #cbd5e1;padding:6px;">Status</th><th style="text-align:left;border-bottom:1px solid #cbd5e1;padding:6px;">Purpose</th></tr></thead>
          <tbody>${scopesHtml}</tbody>
        </table>
      `;
    } catch (err) {
      out.innerHTML = `<p style="color:#b91c1c;">Diagnostic error: ${esc(err.message)}</p>`;
    }
  });

  root.querySelector("#btn-create-backup").addEventListener("click", async () => {
    const listEl = root.querySelector("#backup-list");
    try {
      const res = await apiJson("/api/v1/backups", { method: "POST", body: "{}" });
      listEl.innerHTML = renderBackupTable(res.backups || []);
    } catch (err) {
      listEl.innerHTML = `<p style="color:#b91c1c;">Backup failed: ${esc(err.message)}</p>`;
    }
  });
}

function renderBackupTable(backups) {
  if (!backups.length) return `<p style="opacity:0.75;margin:0;">No SQLite backups created yet.</p>`;
  const rows = backups
    .map((b) => `<tr><td style="padding:6px 0;"><code>${esc(b.filename)}</code></td><td>${esc(b.size_kb)} KB</td><td>${esc(b.created_at)}</td></tr>`)
    .join("");
  return `<table style="width:100%;border-collapse:collapse;font-size:13px;"><thead><tr><th style="text-align:left;border-bottom:1px solid #cbd5e1;padding:6px 0;">File</th><th style="text-align:left;border-bottom:1px solid #cbd5e1;">Size</th><th style="text-align:left;border-bottom:1px solid #cbd5e1;">Created</th></tr></thead><tbody>${rows}</tbody></table>`;
}

export const initSettings = renderSettings;
export default { renderSettings, initSettings };
