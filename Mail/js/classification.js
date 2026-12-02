const _fmtNum = (v) => Number(v ?? 0).toLocaleString();
/**
 * MailOps Classification Studio Module (Phase 6).
 * Multi-signal analysis, confidence & rationale review, manual overrides,
 * bulk approval, unclassified queue, rules management, and Work AI JSON Handoff.
 */

import { api } from "./api.js";

const state = {
  activeTab: "queue", // "queue" | "unclassified" | "rules" | "ai_handoff"
  queueMode: "pending_review",
  categoryFilter: "",
  search: "",
  page: 1,
  pageSize: 25,
  allowBody: false,
  selectedIds: new Set(),
  overrideItem: null,
  notice: null,
  // Phase 6: AI Handoff
  aiExportScope: "unclassified",
  aiExportLimit: 250,
  aiRedactAddresses: true,
  aiIncludeBody: false,
  aiLastExport: null,
  aiImportText: "",
  aiImportFilename: "pasted.json",
  aiProtectApproved: true,
  aiValidationReport: null,
};

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtDate(iso) {
  return iso ? iso.replace("T", " ").slice(0, 16) : "—";
}

function downloadJsonFile(filename, dataObj) {
  const blob = new Blob([JSON.stringify(dataObj, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function renderConfidenceBadge(confidence) {
  if (confidence === null || confidence === undefined) {
    return `<span class="badge badge--neutral">Unclassified</span>`;
  }
  const pct = Math.round(Number(confidence) * 100);
  let cls = "conf-fill--high";
  let badge = "badge--success";
  if (pct < 70) {
    cls = "conf-fill--low";
    badge = "badge--warning";
  } else if (pct < 85) {
    cls = "conf-fill--med";
    badge = "badge--info";
  }
  return `
    <div class="conf-cell">
      <span class="badge ${badge}">${pct}%</span>
      <div class="conf-bar"><div class="conf-fill ${cls}" style="width:${pct}%"></div></div>
    </div>
  `;
}

function renderReviewStatusBadge(status) {
  const map = {
    pending_review: ["Pending Review", "badge--info"],
    needs_review: ["Low Confidence", "badge--warning"],
    approved: ["Approved", "badge--success"],
    overridden: ["Overridden", "badge--success"],
  };
  const [label, cls] = map[status] || ["Unclassified", "badge--neutral"];
  return `<span class="badge ${cls}">${label}</span>`;
}

function renderOverridePanel(item, summary) {
  if (!item) return "";
  const folderOptions = [
    `<option value="">(No destination folder yet)</option>`,
    ...summary.proposed_folders.map(
      (f) =>
        `<option value="${f.id}" ${Number(item.proposed_folder_id) === Number(f.id) ? "selected" : ""}>${esc(f.full_path)}</option>`
    ),
  ].join("");

  const catSuggestions = summary.categories
    .map((c) => `<option value="${esc(c)}"></option>`)
    .join("");

  return `
    <div class="card override-card" style="margin-bottom:16px;">
      <div class="card-header">
        <div>
          <span class="badge badge--info">Manual Override</span>
          <h3 class="card-title" style="margin-top:6px;">${esc(item.subject || "(No Subject)")}</h3>
          <div class="kpi-meta">From: ${esc(item.sender_name || item.sender_address)} &bull; Received: ${fmtDate(item.received_datetime)}</div>
        </div>
        <button type="button" class="icon-close" id="btn-close-override">&times;</button>
      </div>
      <form id="form-override" class="override-grid">
        <div class="field">
          <label for="ov-category">Classification Category</label>
          <input id="ov-category" type="text" list="ov-category-list" value="${esc(item.category || "")}" required placeholder="e.g., Compliance & Audit" />
          <datalist id="ov-category-list">${catSuggestions}</datalist>
        </div>
        <div class="field">
          <label for="ov-folder">Proposed Destination Folder</label>
          <select id="ov-folder">${folderOptions}</select>
        </div>
        <div class="field" style="grid-column: 1 / -1;">
          <label for="ov-rationale">Classification Rationale / Operator Note</label>
          <input id="ov-rationale" type="text" value="${esc(item.rationale || "")}" placeholder="Explain why this classification & destination were chosen..." />
        </div>
        <div class="toolbar-actions" style="grid-column: 1 / -1; justify-content: space-between;">
          <label class="checkbox-inline">
            <input type="checkbox" id="ov-approve-mig" ${item.migration_status === "approved" ? "checked" : ""} />
            <span>Also explicitly approve this message for migration (requires destination folder)</span>
          </label>
          <div class="toolbar-actions">
            <button type="button" class="btn" id="btn-cancel-override">Cancel</button>
            <button type="submit" class="btn btn--primary">Save Override</button>
          </div>
        </div>
      </form>
    </div>
  `;
}

function renderRulesTab(rules, summary) {
  const folderOptions = [
    `<option value="">(Use Folder Architect Category Mapping)</option>`,
    ...summary.proposed_folders.map((f) => `<option value="${f.id}">${esc(f.full_path)}</option>`),
  ].join("");

  const ruleRows = rules
    .map((r) => {
      const c = r.conditions || {};
      const signals = [];
      if (c.sender_patterns?.length) signals.push(`Sender: ${c.sender_patterns.join(", ")}`);
      if (c.recipient_patterns?.length) signals.push(`Recipient: ${c.recipient_patterns.join(", ")}`);
      if (c.subject_keywords?.length) signals.push(`Keywords: ${c.subject_keywords.join(", ")}`);
      if (c.source_folders?.length) signals.push(`Folders: ${c.source_folders.join(", ")}`);
      if (c.date_from || c.date_to) signals.push(`Dates: ${c.date_from || "*"}..${c.date_to || "*"}`);
      if (c.include_body) signals.push("Body scan enabled");

      return `
        <tr>
          <td class="mono">${r.priority}</td>
          <td><strong>${esc(r.name)}</strong></td>
          <td><span class="cat-chip">${esc(r.target_category)}</span></td>
          <td class="mono">${esc(r.target_folder_path || "(Mapped by category)")}</td>
          <td class="rationale-cell">${esc(signals.join(" | ") || "—")}</td>
          <td>
            <span class="badge ${r.is_enabled ? "badge--success" : "badge--neutral"}">
              ${r.is_enabled ? "Enabled" : "Disabled"}
            </span>
          </td>
          <td class="nowrap">
            <button type="button" class="btn btn--sm btn-toggle-rule" data-id="${r.id}" data-next="${r.is_enabled ? "0" : "1"}">
              ${r.is_enabled ? "Disable" : "Enable"}
            </button>
            <button type="button" class="btn btn--sm btn--danger btn-delete-rule" data-id="${r.id}">Delete</button>
          </td>
        </tr>
      `;
    })
    .join("");

  return `
    <div class="card" style="margin-bottom:16px;">
      <div class="card-header">
        <h2 class="card-title">Create Multi-Signal Classification Rule</h2>
        <span class="kpi-meta">Comma-separate multiple patterns or keywords</span>
      </div>
      <form id="form-create-rule" class="rule-form-grid">
        <div class="field"><label for="r-name">Rule Name</label><input id="r-name" type="text" required placeholder="e.g., Legal Discovery & Holds" /></div>
        <div class="field"><label for="r-category">Target Classification</label><input id="r-category" type="text" required placeholder="e.g., Compliance & Audit" /></div>
        <div class="field"><label for="r-priority">Priority (1 = highest)</label><input id="r-priority" type="number" value="50" min="1" max="999" /></div>
        <div class="field"><label for="r-folder">Target Proposed Folder (Optional)</label><select id="r-folder">${folderOptions}</select></div>
        <div class="field"><label for="r-senders">Sender Patterns</label><input id="r-senders" type="text" placeholder="e.g., legal@, counsel@, @lawfirm.com" /></div>
        <div class="field"><label for="r-recipients">Recipient Patterns</label><input id="r-recipients" type="text" placeholder="e.g., records@, compliance@" /></div>
        <div class="field"><label for="r-keywords">Subject Keywords</label><input id="r-keywords" type="text" placeholder="e.g., subpoena, legal hold, preservation" /></div>
        <div class="field"><label for="r-folders">Existing Source Folders</label><input id="r-folders" type="text" placeholder="e.g., Legal, Compliance" /></div>
        <div class="field"><label for="r-date-from">Received From (Optional)</label><input id="r-date-from" type="date" /></div>
        <div class="field"><label for="r-date-to">Received To (Optional)</label><input id="r-date-to" type="date" /></div>
        <div class="toolbar-actions" style="grid-column: 1 / -1; justify-content: space-between;">
          <label class="checkbox-inline"><input type="checkbox" id="r-body" /><span>Allow body preview matching when authorized during analysis</span></label>
          <button type="submit" class="btn btn--primary">+ Add Classification Rule</button>
        </div>
      </form>
    </div>

    <div class="card">
      <div class="card-header">
        <h2 class="card-title">Configured Rules (${rules.length})</h2>
        <span class="kpi-meta">Evaluated alongside conversation-thread consensus</span>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr><th>Pri</th><th>Rule Name</th><th>Target Category</th><th>Destination</th><th>Signals</th><th>Status</th><th>Actions</th></tr>
          </thead>
          <tbody>
            ${ruleRows || '<tr><td colspan="7" class="empty-state">No rules configured yet.</td></tr>'}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

function renderAiHandoffTab(handoff) {
  const c = handoff.counts || {};
  const rep = state.aiValidationReport;

  let validationHtml = "";
  if (rep) {
    const warningsHtml = (rep.warnings || [])
      .map((w) => `<div class="notice-banner notice-banner--warning" style="margin-bottom:8px;"><span>${esc(w)}</span></div>`)
      .join("");

    const validRows = (rep.preview_valid || [])
      .map(
        (v) => `
        <tr>
          <td class="mono">${esc(v.source_message_id)}</td>
          <td>${esc(v.subject)}</td>
          <td><span class="cat-chip">${esc(v.suggested_classification)}</span></td>
          <td class="mono">${esc(v.proposed_destination_folder || "Unassigned")}</td>
          <td>${renderConfidenceBadge(v.confidence)}</td>
          <td>${renderReviewStatusBadge(v.review_status)}</td>
          <td class="rationale-cell">${esc(v.reasoning)}</td>
        </tr>
      `
      )
      .join("");

    const errorRows = (rep.preview_errors || [])
      .map(
        (e) => `
        <tr>
          <td class="mono">#${e.row}</td>
          <td class="mono">${esc(e.source_message_id || "(missing)")}</td>
          <td><span class="badge badge--danger">${esc(e.reason)}</span></td>
        </tr>
      `
      )
      .join("");

    validationHtml = `
      <div class="card ai-report-card" style="margin-top:16px;">
        <div class="card-header">
          <div>
            <h2 class="card-title">Dry-Run Validation Report</h2>
            <div class="kpi-meta">Every source_message_id verified against local SQLite &bull; AI imports never approve migration</div>
          </div>
          <div class="toolbar-actions">
            <span class="badge badge--success">${rep.valid_count} Valid</span>
            <span class="badge badge--neutral">${rep.skipped_count} Skipped</span>
            <span class="badge ${rep.error_count > 0 ? "badge--danger" : "badge--neutral"}">${rep.error_count} Errors</span>
          </div>
        </div>
        ${warningsHtml}
        ${
          validRows
            ? `<h3 class="section-subhead">Validated Preview (up to 25 of ${rep.valid_count})</h3>
               <div class="table-wrap" style="margin-bottom:12px;">
                 <table class="data-table">
                   <thead><tr><th>Source Message ID</th><th>Subject</th><th>Suggested Category</th><th>Destination</th><th>Confidence</th><th>Enforced Status</th><th>Reasoning</th></tr></thead>
                   <tbody>${validRows}</tbody>
                 </table>
               </div>`
            : ""
        }
        ${
          errorRows
            ? `<h3 class="section-subhead">Validation Errors (${rep.error_count})</h3>
               <div class="table-wrap">
                 <table class="data-table">
                   <thead><tr><th>Row</th><th>Source Message ID</th><th>Error Reason</th></tr></thead>
                   <tbody>${errorRows}</tbody>
                 </table>
               </div>`
            : ""
        }
      </div>
    `;
  }

  const eventRows = (handoff.recent_events || [])
    .map((ev) => {
      const d = ev.details || {};
      const detailSummary =
        ev.action === "export_ai_package"
          ? `Scope: ${d.scope || "—"}, Messages: ${d.message_count ?? 0}, Redacted: ${d.addresses_redacted ? "Yes" : "No"}`
          : `Imported: ${(d.inserted || 0) + (d.updated || 0)} (new ${d.inserted || 0}, upd ${d.updated || 0}), Skipped: ${d.skipped || 0}, Errors: ${d.errors || 0}`;
      return `
        <tr>
          <td class="mono nowrap">${fmtDate(ev.created_at)}</td>
          <td><span class="badge ${ev.action === "export_ai_package" ? "badge--info" : "badge--success"}">${esc(ev.action)}</span></td>
          <td class="mono">${esc(ev.entity_id || "—")}</td>
          <td>${esc(detailSummary)}</td>
        </tr>
      `;
    })
    .join("");

  return `
    <div class="ai-grid">
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">1. Export Sanitized Package for Work AI</h2>
            <div class="kpi-meta">Saved to <span class="mono">${esc(handoff.exports_dir)}</span> and downloaded locally</div>
          </div>
          <span class="badge badge--info">No Credentials Exported</span>
        </div>

        <div class="rule-form-grid" style="margin-bottom:12px;">
          <div class="field">
            <label for="ai-exp-scope">Message Scope</label>
            <select id="ai-exp-scope">
              <option value="unclassified" ${state.aiExportScope === "unclassified" ? "selected" : ""}>Unclassified Messages (${c.unclassified ?? 0})</option>
              <option value="pending_review" ${state.aiExportScope === "pending_review" ? "selected" : ""}>Pending Review (${c.pending_review ?? 0})</option>
              <option value="low_confidence" ${state.aiExportScope === "low_confidence" ? "selected" : ""}>Low Confidence &lt; 70% (${c.low_confidence ?? 0})</option>
              <option value="all_non_migrated" ${state.aiExportScope === "all_non_migrated" ? "selected" : ""}>All Non-Migrated (${c.all_non_migrated ?? 0})</option>
            </select>
          </div>
          <div class="field">
            <label for="ai-exp-limit">Max Messages per Package</label>
            <select id="ai-exp-limit">
              ${[50, 100, 250, 500, 1000]
                .map((n) => `<option value="${n}" ${Number(state.aiExportLimit) === n ? "selected" : ""}>${n} messages</option>`)
                .join("")}
            </select>
          </div>
        </div>

        <div class="ai-checks">
          <label class="checkbox-inline">
            <input type="checkbox" id="ai-exp-redact" ${state.aiRedactAddresses ? "checked" : ""} />
            <span>Redact email local-parts (export <code>redacted@domain</code> — Recommended)</span>
          </label>
          <label class="checkbox-inline">
            <input type="checkbox" id="ai-exp-body" ${state.aiIncludeBody ? "checked" : ""} />
            <span>Include sanitized body preview (max 200 chars; only enable if authorized)</span>
          </label>
        </div>

        <div class="toolbar-actions" style="margin-top:14px;">
          <button type="button" class="btn btn--primary" id="btn-ai-export">Export &amp; Download JSON Package</button>
        </div>

        ${
          state.aiLastExport
            ? `<div class="ai-export-meta">
                 <strong>Last Export:</strong> <span class="mono">${esc(state.aiLastExport.filename)}</span> (${state.aiLastExport.message_count} messages)<br />
                 <span class="kpi-meta">Saved on disk: ${esc(state.aiLastExport.saved_path)}</span>
               </div>`
            : ""
        }
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">2. Validate &amp; Import Work AI Results</h2>
            <div class="kpi-meta">Upload or paste the JSON returned by your Work AI</div>
          </div>
          <span class="badge badge--warning">Never Auto-Migrates</span>
        </div>

        <div class="toolbar-actions" style="margin-bottom:10px;flex-wrap:wrap;">
          <input type="file" id="ai-import-file" accept=".json,application/json" class="file-input" />
          ${
            handoff.operating_mode === "demo"
              ? `<button type="button" class="btn btn--sm" id="btn-ai-load-sample">Load Demo AI Sample JSON</button>`
              : ""
          }
        </div>

        <div class="field" style="margin-bottom:10px;">
          <label for="ai-import-json">AI Classification Results JSON (<span class="mono">${esc(state.aiImportFilename)}</span>)</label>
          <textarea id="ai-import-json" class="json-textarea" rows="8" placeholder='{"results": [{"source_message_id": "...", "suggested_classification": "...", "proposed_destination_folder": "...", "confidence": 0.85, "reasoning": "...", "review_status": "pending_review"}]}'>${esc(state.aiImportText)}</textarea>
        </div>

        <label class="checkbox-inline" style="margin-bottom:12px;">
          <input type="checkbox" id="ai-protect-approved" ${state.aiProtectApproved ? "checked" : ""} />
          <span>Protect already-approved &amp; manually overridden classifications (Recommended)</span>
        </label>

        <div class="toolbar-actions">
          <button type="button" class="btn" id="btn-ai-validate">1. Validate (Dry-Run)</button>
          <button type="button" class="btn btn--primary" id="btn-ai-commit" ${!rep || rep.valid_count === 0 ? "disabled" : ""}>
            2. Commit ${rep && rep.valid_count > 0 ? rep.valid_count : ""} Validated Record(s)
          </button>
        </div>
      </div>
    </div>

    ${validationHtml}

    <div class="card" style="margin-top:16px;">
      <div class="card-header">
        <h2 class="card-title">Recent Work AI Handoff Audit Trail</h2>
        <span class="kpi-meta">Logged in SQLite audit_events</span>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>Timestamp (UTC)</th><th>Action</th><th>File / Package</th><th>Summary</th></tr></thead>
          <tbody>
            ${eventRows || '<tr><td colspan="4" class="empty-state">No Work AI exports or imports recorded yet.</td></tr>'}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

export async function renderClassification(container) {
  const effectiveQueueMode =
    state.activeTab === "unclassified" ? "unclassified" : state.queueMode;

  const [summary, queueRes, rulesRes, handoffRes] = await Promise.all([
    api.getClassificationSummary(),
    state.activeTab === "queue" || state.activeTab === "unclassified"
      ? api.getClassificationQueue({
          queue_mode: effectiveQueueMode,
          category: state.activeTab === "unclassified" ? "" : state.categoryFilter,
          search: state.search,
          page: state.page,
          page_size: state.pageSize,
        })
      : Promise.resolve({ items: [], pagination: { page: 1, total_pages: 1, total_items: 0 } }),
    state.activeTab === "rules" ? api.getClassificationRules() : Promise.resolve({ items: [] }),
    state.activeTab === "ai_handoff" ? api.getAiHandoffStatus() : Promise.resolve(null),
  ]);

  const items = queueRes.items || [];
  const pag = queueRes.pagination;

  const noticeHtml = state.notice
    ? `<div class="notice-banner notice-banner--${state.notice.type}">
         <span>${esc(state.notice.text)}</span>
         <button type="button" class="icon-close" id="btn-dismiss-notice">&times;</button>
       </div>`
    : "";

  let mainBodyHtml = "";
  if (state.activeTab === "rules") {
    mainBodyHtml = renderRulesTab(rulesRes.items || [], summary);
  } else if (state.activeTab === "ai_handoff") {
    mainBodyHtml = renderAiHandoffTab(handoffRes);
  } else {
    const catOpts = [
      `<option value="">All Categories</option>`,
      ...summary.categories.map(
        (c) => `<option value="${esc(c)}" ${c === state.categoryFilter ? "selected" : ""}>${esc(c)}</option>`
      ),
    ].join("");

    const rowsHtml = items
      .map((m) => {
        const checked = state.selectedIds.has(m.id) ? "checked" : "";
        const sourceTag =
          m.source === "ai_import"
            ? `<span class="badge badge--info" style="margin-left:4px;">AI</span>`
            : "";
        return `
          <tr>
            <td><input type="checkbox" class="cls-row-check" data-id="${m.id}" ${checked} /></td>
            <td class="col-subject">
              <div class="subject-text">${esc(m.subject || "(No Subject)")}</div>
              <div class="kpi-meta">${esc(m.sender_name || m.sender_address)} &bull; ${esc(m.source_folder_name || "—")} &bull; ${fmtDate(m.received_datetime)}</div>
            </td>
            <td>${m.category ? `<span class="cat-chip">${esc(m.category)}</span>${sourceTag}` : '<span class="kpi-meta">—</span>'}</td>
            <td>${renderConfidenceBadge(m.confidence)}</td>
            <td class="mono">${esc(m.proposed_folder_path || "Unassigned")}</td>
            <td class="rationale-cell">${esc(m.rationale || "No heuristic match yet.")}</td>
            <td>${renderReviewStatusBadge(m.review_status)}</td>
            <td class="nowrap">
              <button type="button" class="btn btn--sm btn-override-row" data-id="${m.id}">Override</button>
            </td>
          </tr>
        `;
      })
      .join("");

    mainBodyHtml = `
      ${renderOverridePanel(state.overrideItem, summary)}

      <div class="card">
        <div class="card-header" style="flex-wrap:wrap;gap:10px;">
          <div class="toolbar-actions" style="flex-wrap:wrap;">
            ${
              state.activeTab === "queue"
                ? `<select id="cls-queue-mode" class="compact-select">
                     <option value="pending_review" ${state.queueMode === "pending_review" ? "selected" : ""}>Pending Review (${summary.pending_review + summary.low_confidence})</option>
                     <option value="low_confidence" ${state.queueMode === "low_confidence" ? "selected" : ""}>Low Confidence &lt; 70% (${summary.low_confidence})</option>
                     <option value="approved" ${state.queueMode === "approved" ? "selected" : ""}>Approved / Overridden (${summary.approved_classifications})</option>
                     <option value="all" ${state.queueMode === "all" ? "selected" : ""}>All Messages (${summary.total_messages})</option>
                   </select>
                   <select id="cls-cat-filter" class="compact-select">${catOpts}</select>`
                : `<span class="badge badge--warning">Unclassified Queue (${summary.unclassified})</span>`
            }
            <input id="cls-search" type="search" class="compact-input" placeholder="Search subject, sender, rationale..." value="${esc(state.search)}" />
            <button type="button" class="btn btn--sm" id="btn-cls-search">Filter</button>
          </div>
          <div class="toolbar-actions">
            <span class="kpi-meta">Selected: <strong>${state.selectedIds.size}</strong></span>
            <button type="button" class="btn btn--sm" id="btn-bulk-approve-cls" ${state.selectedIds.size === 0 ? "disabled" : ""}>Approve Classification</button>
            <button type="button" class="btn btn--sm btn--primary" id="btn-bulk-approve-mig" ${state.selectedIds.size === 0 ? "disabled" : ""}>Approve for Migration</button>
          </div>
        </div>

        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th style="width:32px;"><input type="checkbox" id="cls-select-all" /></th>
                <th>Message &amp; Sender</th>
                <th>Classification</th>
                <th>Confidence</th>
                <th>Proposed Destination</th>
                <th>Classification Rationale</th>
                <th>Review Status</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              ${rowsHtml || '<tr><td colspan="8" class="empty-state">No messages match this queue filter.</td></tr>'}
            </tbody>
          </table>
        </div>

        <div class="pagination-bar">
          <div class="kpi-meta">Showing page <strong>${pag.page}</strong> of <strong>${pag.total_pages}</strong> (${_fmtNum(pag?.total_items)} messages)</div>
          <div class="toolbar-actions">
            <button type="button" class="btn btn--sm" id="btn-cls-prev" ${pag.page <= 1 ? "disabled" : ""}>&larr; Previous</button>
            <button type="button" class="btn btn--sm" id="btn-cls-next" ${pag.page >= pag.total_pages ? "disabled" : ""}>Next &rarr;</button>
          </div>
        </div>
      </div>
    `;
  }

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1 class="page-title">Classification Studio</h1>
        <p class="page-subtitle">Multi-signal classification, human review, manual overrides, and sanitized Work AI JSON handoff.</p>
      </div>
      <div class="toolbar-actions" style="flex-wrap:wrap;">
        <label class="checkbox-inline" title="Only enable when body inspection is authorized">
          <input type="checkbox" id="cls-allow-body" ${state.allowBody ? "checked" : ""} />
          <span>Allow body preview</span>
        </label>
        <button type="button" class="btn" id="btn-analyze-unclassified">Analyze Unclassified</button>
        <button type="button" class="btn btn--primary" id="btn-analyze-reanalyze">Re-Analyze Pending</button>
      </div>
    </div>

    ${noticeHtml}

    <div class="kpi-grid">
      <div class="card"><div class="kpi-label">Classified</div><div class="kpi-value">${_fmtNum(summary?.classified)}</div><div class="kpi-meta">of ${_fmtNum(summary?.total_messages)} indexed</div></div>
      <div class="card"><div class="kpi-label">Unclassified Queue</div><div class="kpi-value">${_fmtNum(summary?.unclassified)}</div><div class="kpi-meta">Awaiting rules or Work AI</div></div>
      <div class="card"><div class="kpi-label">Low Confidence (&lt;70%)</div><div class="kpi-value">${_fmtNum(summary?.low_confidence)}</div><div class="kpi-meta">Never auto-approved</div></div>
      <div class="card"><div class="kpi-label">Approved Classifications</div><div class="kpi-value">${_fmtNum(summary?.approved_classifications)}</div><div class="kpi-meta">${_fmtNum(summary?.approved_for_migration)} approved for migration</div></div>
      <div class="card"><div class="kpi-label">Active Rules</div><div class="kpi-value">${_fmtNum(summary?.enabled_rules)}</div><div class="kpi-meta">of ${_fmtNum(summary?.total_rules)} configured</div></div>
    </div>

    <div class="studio-tabs">
      <button type="button" class="tab-btn ${state.activeTab === "queue" ? "is-active" : ""}" data-tab="queue">Review Queue (${summary.pending_review + summary.low_confidence})</button>
      <button type="button" class="tab-btn ${state.activeTab === "unclassified" ? "is-active" : ""}" data-tab="unclassified">Unclassified Queue (${summary.unclassified})</button>
      <button type="button" class="tab-btn ${state.activeTab === "rules" ? "is-active" : ""}" data-tab="rules">Classification Rules (${summary.total_rules})</button>
      <button type="button" class="tab-btn ${state.activeTab === "ai_handoff" ? "is-active" : ""}" data-tab="ai_handoff">Work AI Handoff (JSON)</button>
    </div>

    ${mainBodyHtml}
  `;

  // Wire global header actions
  container.querySelector("#btn-dismiss-notice")?.addEventListener("click", () => {
    state.notice = null;
    renderClassification(container);
  });

  container.querySelector("#cls-allow-body")?.addEventListener("change", (e) => {
    state.allowBody = e.target.checked;
  });

  const runAnalysis = async (scope) => {
    try {
      const res = await api.runClassificationAnalysis(scope, state.allowBody);
      state.notice = {
        type: "success",
        text: `Analyzed ${res.evaluated} messages: ${res.classified} classified (${res.low_confidence} flagged low-confidence < 70%, ${res.still_unclassified} remain unclassified).`,
      };
      state.selectedIds.clear();
      await renderClassification(container);
    } catch (err) {
      state.notice = { type: "danger", text: err.message };
      await renderClassification(container);
    }
  };

  container.querySelector("#btn-analyze-unclassified")?.addEventListener("click", () => runAnalysis("unclassified"));
  container.querySelector("#btn-analyze-reanalyze")?.addEventListener("click", () => runAnalysis("reanalyze_pending"));

  container.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeTab = btn.dataset.tab;
      state.page = 1;
      state.selectedIds.clear();
      state.overrideItem = null;
      renderClassification(container);
    });
  });

  // Wire Review / Unclassified Queue controls
  container.querySelector("#cls-queue-mode")?.addEventListener("change", (e) => {
    state.queueMode = e.target.value;
    state.page = 1;
    state.selectedIds.clear();
    renderClassification(container);
  });

  container.querySelector("#cls-cat-filter")?.addEventListener("change", (e) => {
    state.categoryFilter = e.target.value;
    state.page = 1;
    renderClassification(container);
  });

  const applySearch = () => {
    state.search = container.querySelector("#cls-search")?.value.trim() || "";
    state.page = 1;
    renderClassification(container);
  };
  container.querySelector("#btn-cls-search")?.addEventListener("click", applySearch);
  container.querySelector("#cls-search")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") applySearch();
  });

  container.querySelector("#cls-select-all")?.addEventListener("change", (e) => {
    items.forEach((m) => {
      if (e.target.checked) state.selectedIds.add(m.id);
      else state.selectedIds.delete(m.id);
    });
    renderClassification(container);
  });

  container.querySelectorAll(".cls-row-check").forEach((chk) => {
    chk.addEventListener("change", (e) => {
      const id = Number(e.target.dataset.id);
      if (e.target.checked) state.selectedIds.add(id);
      else state.selectedIds.delete(id);
      renderClassification(container);
    });
  });

  const runBulkApprove = async (alsoMigration) => {
    try {
      const res = await api.bulkApproveClassifications([...state.selectedIds], alsoMigration);
      state.notice = {
        type: "success",
        text: `Approved ${res.approved_classifications} classification(s)${
          alsoMigration ? ` and ${res.approved_for_migration} message(s) for migration` : ""
        }.${res.skipped_without_folder ? ` (${res.skipped_without_folder} skipped for migration due to missing destination folder.)` : ""}`,
      };
      state.selectedIds.clear();
      await renderClassification(container);
    } catch (err) {
      state.notice = { type: "danger", text: err.message };
      await renderClassification(container);
    }
  };

  container.querySelector("#btn-bulk-approve-cls")?.addEventListener("click", () => runBulkApprove(false));
  container.querySelector("#btn-bulk-approve-mig")?.addEventListener("click", () => runBulkApprove(true));

  container.querySelectorAll(".btn-override-row").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.dataset.id);
      state.overrideItem = items.find((m) => m.id === id) || null;
      renderClassification(container);
    });
  });

  const closeOverride = () => {
    state.overrideItem = null;
    renderClassification(container);
  };
  container.querySelector("#btn-close-override")?.addEventListener("click", closeOverride);
  container.querySelector("#btn-cancel-override")?.addEventListener("click", closeOverride);

  container.querySelector("#form-override")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.overrideItem) return;
    try {
      await api.overrideMessageClassification(state.overrideItem.id, {
        category: container.querySelector("#ov-category").value.trim(),
        proposed_folder_id: container.querySelector("#ov-folder").value || null,
        rationale: container.querySelector("#ov-rationale").value.trim(),
        approve_for_migration: container.querySelector("#ov-approve-mig").checked,
      });
      state.notice = { type: "success", text: "Manual classification override saved." };
      state.overrideItem = null;
      await renderClassification(container);
    } catch (err) {
      state.notice = { type: "danger", text: err.message };
      await renderClassification(container);
    }
  });

  container.querySelector("#btn-cls-prev")?.addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      renderClassification(container);
    }
  });
  container.querySelector("#btn-cls-next")?.addEventListener("click", () => {
    if (state.page < pag.total_pages) {
      state.page += 1;
      renderClassification(container);
    }
  });

  // Wire Rules tab
  container.querySelector("#form-create-rule")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const splitCsv = (id) =>
      (container.querySelector(id)?.value || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
    try {
      await api.createClassificationRule({
        name: container.querySelector("#r-name").value.trim(),
        target_category: container.querySelector("#r-category").value.trim(),
        priority: Number(container.querySelector("#r-priority").value || 50),
        target_folder_id: container.querySelector("#r-folder").value || null,
        sender_patterns: splitCsv("#r-senders"),
        recipient_patterns: splitCsv("#r-recipients"),
        subject_keywords: splitCsv("#r-keywords"),
        source_folders: splitCsv("#r-folders"),
        date_from: container.querySelector("#r-date-from").value || null,
        date_to: container.querySelector("#r-date-to").value || null,
        include_body: container.querySelector("#r-body").checked,
      });
      state.notice = { type: "success", text: "Classification rule created." };
      await renderClassification(container);
    } catch (err) {
      state.notice = { type: "danger", text: err.message };
      await renderClassification(container);
    }
  });

  container.querySelectorAll(".btn-toggle-rule").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api.toggleClassificationRule(Number(btn.dataset.id), btn.dataset.next === "1");
        await renderClassification(container);
      } catch (err) {
        state.notice = { type: "danger", text: err.message };
        await renderClassification(container);
      }
    });
  });

  container.querySelectorAll(".btn-delete-rule").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api.deleteClassificationRule(Number(btn.dataset.id));
        state.notice = { type: "success", text: "Classification rule deleted." };
        await renderClassification(container);
      } catch (err) {
        state.notice = { type: "danger", text: err.message };
        await renderClassification(container);
      }
    });
  });

  // Wire Work AI Handoff tab
  container.querySelector("#ai-exp-scope")?.addEventListener("change", (e) => {
    state.aiExportScope = e.target.value;
  });
  container.querySelector("#ai-exp-limit")?.addEventListener("change", (e) => {
    state.aiExportLimit = Number(e.target.value);
  });
  container.querySelector("#ai-exp-redact")?.addEventListener("change", (e) => {
    state.aiRedactAddresses = e.target.checked;
  });
  container.querySelector("#ai-exp-body")?.addEventListener("change", (e) => {
    state.aiIncludeBody = e.target.checked;
  });

  container.querySelector("#btn-ai-export")?.addEventListener("click", async () => {
    try {
      const res = await api.exportAiPackage({
        scope: state.aiExportScope,
        limit: state.aiExportLimit,
        redact_addresses: state.aiRedactAddresses,
        include_body_preview: state.aiIncludeBody,
      });
      state.aiLastExport = {
        filename: res.filename,
        saved_path: res.saved_path,
        message_count: res.message_count,
      };
      downloadJsonFile(res.filename, res.package);
      state.notice = {
        type: "success",
        text: `Exported ${res.message_count} sanitized message(s) to ${res.filename}.`,
      };
      await renderClassification(container);
    } catch (err) {
      state.notice = { type: "danger", text: err.message };
      await renderClassification(container);
    }
  });

  container.querySelector("#ai-import-file")?.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      state.aiImportText = String(reader.result || "");
      state.aiImportFilename = file.name;
      state.aiValidationReport = null;
      renderClassification(container);
    };
    reader.readAsText(file);
  });

  container.querySelector("#ai-import-json")?.addEventListener("input", (e) => {
    state.aiImportText = e.target.value;
    state.aiValidationReport = null;
  });

  container.querySelector("#ai-protect-approved")?.addEventListener("change", (e) => {
    state.aiProtectApproved = e.target.checked;
    state.aiValidationReport = null;
  });

  container.querySelector("#btn-ai-load-sample")?.addEventListener("click", async () => {
    try {
      const sample = await api.generateDemoAiSample(15);
      state.aiImportText = JSON.stringify(sample, null, 2);
      state.aiImportFilename = "demo-work-ai-sample.json";
      state.aiValidationReport = null;
      state.notice = {
        type: "success",
        text: `Loaded ${sample.results.length} demo Work AI classification records. Click "1. Validate (Dry-Run)" next.`,
      };
      await renderClassification(container);
    } catch (err) {
      state.notice = { type: "danger", text: err.message };
      await renderClassification(container);
    }
  });

  container.querySelector("#btn-ai-validate")?.addEventListener("click", async () => {
    try {
      const parsed = JSON.parse(state.aiImportText || "");
      const report = await api.validateAiImport(parsed, state.aiProtectApproved);
      state.aiValidationReport = report;
      state.notice = {
        type: report.error_count > 0 ? "warning" : "success",
        text: `Dry-run validation complete: ${report.valid_count} valid, ${report.skipped_count} skipped, ${report.error_count} error(s).`,
      };
      await renderClassification(container);
    } catch (err) {
      state.aiValidationReport = null;
      state.notice = { type: "danger", text: `JSON validation failed: ${err.message}` };
      await renderClassification(container);
    }
  });

  container.querySelector("#btn-ai-commit")?.addEventListener("click", async () => {
    try {
      const parsed = JSON.parse(state.aiImportText || "");
      const res = await api.commitAiImport(parsed, state.aiProtectApproved, state.aiImportFilename);
      state.aiValidationReport = null;
      state.notice = {
        type: "success",
        text: `Imported ${res.imported_count} Work AI suggestion(s) (${res.inserted} new, ${res.updated} updated) into Review Queue. No messages were auto-approved for migration.`,
      };
      await renderClassification(container);
    } catch (err) {
      state.notice = { type: "danger", text: `Import commit failed: ${err.message}` };
      await renderClassification(container);
    }
  });
}
