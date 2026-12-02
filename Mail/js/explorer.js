/**
 * MailOps Email Explorer Module (Phase 3).
 * Server-side paginated inventory (50,000+ ready) with FTS5 keyword search,
 * multi-facet filtering, sorting, bulk selection, and message detail drawer.
 */

import { api } from "./api.js";

const state = {
  page: 1,
  page_size: 50,
  sort_by: "received_datetime",
  sort_dir: "desc",
  keyword: "",
  subject: "",
  sender: "",
  recipient: "",
  folder_id: "",
  has_attachments: "",
  classification: "",
  migration_status: "",
  date_from: "",
  date_to: "",
  selectedIds: new Set(),
  activeMessageId: null,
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

function fmtBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function statusBadge(status) {
  const map = {
    migrated: "badge--success",
    approved: "badge--primary",
    classified: "badge--info",
    awaiting_review: "badge--warning",
    failed: "badge--danger",
    skipped: "badge--neutral",
    unreviewed: "badge--neutral",
    queued: "badge--info",
  };
  const cls = map[status] || "badge--neutral";
  return `<span class="badge ${cls}">${esc(String(status || "unreviewed").replaceAll("_", " "))}</span>`;
}

function sortIndicator(col) {
  if (state.sort_by !== col) return `<span class="sort-arrow">&#8597;</span>`;
  return state.sort_dir === "asc"
    ? `<span class="sort-arrow sort-arrow--active">&#9650;</span>`
    : `<span class="sort-arrow sort-arrow--active">&#9660;</span>`;
}

export async function renderExplorer(container) {
  const filterOptions = await api.getMessageFilters();

  const folderOpts = filterOptions.folders
    .map(
      (f) =>
        `<option value="${f.id}" ${String(f.id) === state.folder_id ? "selected" : ""}>${esc(f.full_path)} (${f.total_item_count})</option>`
    )
    .join("");

  const classOpts = [
    `<option value="__unclassified__" ${state.classification === "__unclassified__" ? "selected" : ""}>Unclassified Only</option>`,
    ...filterOptions.classifications.map(
      (cat) =>
        `<option value="${esc(cat)}" ${cat === state.classification ? "selected" : ""}>${esc(cat)}</option>`
    ),
  ].join("");

  const statusOpts = filterOptions.statuses
    .map(
      (st) =>
        `<option value="${esc(st)}" ${st === state.migration_status ? "selected" : ""}>${esc(st.replaceAll("_", " "))}</option>`
    )
    .join("");

  container.innerHTML = `
    <div class="explorer-layout">
      <div class="explorer-main">
        <form id="explorer-filters" class="card filter-card">
          <div class="filter-grid">
            <div class="field field--wide">
              <label for="f-keyword">Keyword (Full-Text Search)</label>
              <input id="f-keyword" name="keyword" type="text" placeholder="Search subject, sender, or preview..." value="${esc(state.keyword)}" />
            </div>
            <div class="field">
              <label for="f-sender">Sender</label>
              <input id="f-sender" name="sender" type="text" placeholder="Name or email" value="${esc(state.sender)}" />
            </div>
            <div class="field">
              <label for="f-recipient">Recipient</label>
              <input id="f-recipient" name="recipient" type="text" placeholder="To / Cc address" value="${esc(state.recipient)}" />
            </div>
            <div class="field">
              <label for="f-subject">Subject Contains</label>
              <input id="f-subject" name="subject" type="text" placeholder="Invoice, Audit..." value="${esc(state.subject)}" />
            </div>
            <div class="field">
              <label for="f-folder">Source Folder</label>
              <select id="f-folder" name="folder_id">
                <option value="">All Folders</option>
                ${folderOpts}
              </select>
            </div>
            <div class="field">
              <label for="f-classification">Classification</label>
              <select id="f-classification" name="classification">
                <option value="">All Classifications</option>
                ${classOpts}
              </select>
            </div>
            <div class="field">
              <label for="f-status">Migration Status</label>
              <select id="f-status" name="migration_status">
                <option value="">All Statuses</option>
                ${statusOpts}
              </select>
            </div>
            <div class="field">
              <label for="f-attachments">Attachments</label>
              <select id="f-attachments" name="has_attachments">
                <option value="" ${state.has_attachments === "" ? "selected" : ""}>Any</option>
                <option value="true" ${state.has_attachments === "true" ? "selected" : ""}>Has Attachments</option>
                <option value="false" ${state.has_attachments === "false" ? "selected" : ""}>No Attachments</option>
              </select>
            </div>
            <div class="field">
              <label for="f-date-from">Date From</label>
              <input id="f-date-from" name="date_from" type="date" value="${esc(state.date_from)}" />
            </div>
            <div class="field">
              <label for="f-date-to">Date To</label>
              <input id="f-date-to" name="date_to" type="date" value="${esc(state.date_to)}" />
            </div>
            <div class="filter-actions">
              <button type="submit" class="btn btn--primary">Apply Filters</button>
              <button type="button" id="btn-reset-filters" class="btn">Reset</button>
            </div>
          </div>
        </form>

        <div id="bulk-bar" class="bulk-bar" hidden>
          <div><strong id="bulk-count">0</strong> message(s) selected</div>
          <div class="toolbar-actions">
            <button type="button" class="btn" data-bulk-status="awaiting_review">Queue for Review</button>
            <button type="button" class="btn" data-bulk-status="skipped">Mark Skipped</button>
            <button type="button" class="btn" data-bulk-status="unreviewed">Reset Unreviewed</button>
            <button type="button" id="btn-clear-selection" class="btn">Clear Selection</button>
          </div>
        </div>

        <div class="card table-card">
          <div id="explorer-table-wrap" class="table-wrap">
            <div class="loading-state">Loading indexed messages...</div>
          </div>
          <div id="explorer-pagination" class="pagination-bar"></div>
        </div>
      </div>

      <aside id="message-drawer" class="card detail-drawer" hidden>
        <div class="drawer-header">
          <h2 class="card-title">Message Inspector</h2>
          <button id="btn-close-drawer" class="icon-close" type="button" aria-label="Close inspector">&times;</button>
        </div>
        <div id="drawer-body" class="drawer-body"></div>
      </aside>
    </div>
  `;

  const form = container.querySelector("#explorer-filters");
  const bulkBar = container.querySelector("#bulk-bar");
  const bulkCountEl = container.querySelector("#bulk-count");
  const tableWrap = container.querySelector("#explorer-table-wrap");
  const paginationEl = container.querySelector("#explorer-pagination");
  const drawerEl = container.querySelector("#message-drawer");
  const drawerBody = container.querySelector("#drawer-body");

  function updateBulkBar() {
    bulkBar.hidden = state.selectedIds.size === 0;
    bulkCountEl.textContent = state.selectedIds.size.toLocaleString();
  }

  async function openDrawer(messageId) {
    state.activeMessageId = messageId;
    drawerEl.hidden = false;
    drawerBody.innerHTML = `<div class="loading-state">Loading message metadata...</div>`;
    try {
      const m = await api.getMessageDetail(messageId);
      const recipsHtml = m.recipients.length
        ? m.recipients
            .map(
              (r) =>
                `<li><span class="badge badge--neutral">${esc(r.recipient_type.toUpperCase())}</span> ${esc(r.display_name || "")} <span class="mono">&lt;${esc(r.email_address)}&gt;</span></li>`
            )
            .join("")
        : `<li class="kpi-meta">No recipients recorded.</li>`;

      const attHtml = m.attachments.length
        ? m.attachments
            .map(
              (a) =>
                `<li><strong>${esc(a.name)}</strong> <span class="kpi-meta">(${esc(a.content_type || "binary")}, ${fmtBytes(a.size_bytes)})</span></li>`
            )
            .join("")
        : `<li class="kpi-meta">No attachments.</li>`;

      const threadHtml = m.thread_messages.length
        ? m.thread_messages
            .map(
              (t) => `
              <li class="thread-item ${t.id === m.id ? "thread-item--active" : ""}" data-thread-id="${t.id}">
                <div class="thread-subj">${esc(t.subject)}</div>
                <div class="kpi-meta">${esc(t.sender_address)} &bull; ${fmtDate(t.received_datetime)}</div>
              </li>`
            )
            .join("")
        : `<li class="kpi-meta">Single-message thread.</li>`;

      drawerBody.innerHTML = `
        <div class="drawer-section">
          <div class="drawer-subject">${esc(m.subject || "(No Subject)")}</div>
          <div class="drawer-badges">
            ${statusBadge(m.migration_status)}
            ${m.classification_category ? `<span class="badge badge--info">${esc(m.classification_category)} (${Math.round((m.classification_confidence || 0) * 100)}%)</span>` : `<span class="badge badge--neutral">Unclassified</span>`}
          </div>
        </div>

        <div class="drawer-section">
          <div class="drawer-label">Metadata</div>
          <dl class="meta-list">
            <dt>Sender</dt><dd>${esc(m.sender_name || "")} <span class="mono">&lt;${esc(m.sender_address)}&gt;</span></dd>
            <dt>Received</dt><dd class="mono">${fmtDate(m.received_datetime)} UTC</dd>
            <dt>Source Folder</dt><dd>${esc(m.source_folder_path || "—")}</dd>
            <dt>Proposed Dest</dt><dd>${esc(m.proposed_folder_path || "Not assigned")}</dd>
            <dt>Source ID</dt><dd class="mono">${esc(m.source_message_id)}</dd>
            <dt>Conversation</dt><dd class="mono">${esc(m.conversation_key || "—")} (${m.conversation_count} msg)</dd>
            <dt>Size</dt><dd>${fmtBytes(m.size_bytes)}</dd>
          </dl>
        </div>

        <div class="drawer-section">
          <div class="drawer-label">Body Preview</div>
          <div class="preview-box">${esc(m.body_preview || "No body preview indexed.")}</div>
        </div>

        ${
          m.classification_rationale
            ? `<div class="drawer-section">
                 <div class="drawer-label">Classification Rationale (${esc(m.classification_source_type || "rule")})</div>
                 <div class="preview-box">${esc(m.classification_rationale)}</div>
               </div>`
            : ""
        }

        <div class="drawer-section">
          <div class="drawer-label">Recipients (${m.recipients.length})</div>
          <ul class="compact-list">${recipsHtml}</ul>
        </div>

        <div class="drawer-section">
          <div class="drawer-label">Attachments (${m.attachments.length})</div>
          <ul class="compact-list">${attHtml}</ul>
        </div>

        <div class="drawer-section">
          <div class="drawer-label">Conversation Thread (${m.thread_messages.length})</div>
          <ul class="thread-list">${threadHtml}</ul>
        </div>
      `;

      drawerBody.querySelectorAll("[data-thread-id]").forEach((el) => {
        el.addEventListener("click", () => openDrawer(Number(el.dataset.threadId)));
      });
    } catch (err) {
      drawerBody.innerHTML = `<div class="empty-state">Error loading details: ${esc(err.message)}</div>`;
    }
  }

  async function loadPage() {
    tableWrap.innerHTML = `<div class="loading-state">Querying SQLite inventory...</div>`;
    const result = await api.getMessages({
      page: state.page,
      page_size: state.page_size,
      sort_by: state.sort_by,
      sort_dir: state.sort_dir,
      keyword: state.keyword,
      subject: state.subject,
      sender: state.sender,
      recipient: state.recipient,
      folder_id: state.folder_id,
      has_attachments: state.has_attachments,
      classification: state.classification,
      migration_status: state.migration_status,
      date_from: state.date_from,
      date_to: state.date_to,
    });

    const { items, pagination } = result;
    const allOnPageSelected = items.length > 0 && items.every((item) => state.selectedIds.has(item.id));

    const rowsHtml = items
      .map((m) => {
        const checked = state.selectedIds.has(m.id) ? "checked" : "";
        const activeCls = state.activeMessageId === m.id ? "row-active" : "";
        const attTag = m.has_attachments
          ? `<span class="att-pill" title="${m.attachment_count} attachment(s)">&#128206; ${m.attachment_count}</span>`
          : "—";
        const confText =
          m.classification_confidence != null
            ? ` <small class="kpi-meta">${Math.round(m.classification_confidence * 100)}%</small>`
            : "";

        return `
          <tr class="clickable-row ${activeCls}" data-msg-id="${m.id}">
            <td class="col-check">
              <input type="checkbox" class="row-check" data-id="${m.id}" ${checked} aria-label="Select message ${m.id}" />
            </td>
            <td class="col-subject">
              <div class="subject-text ${m.is_read ? "" : "subject-unread"}" title="${esc(m.subject)}">${esc(m.subject || "(No Subject)")}</div>
              <div class="kpi-meta mono">${esc(m.conversation_key || "—")} (${m.conversation_count})</div>
            </td>
            <td>
              <div>${esc(m.sender_name || m.sender_address)}</div>
              <div class="kpi-meta mono">${esc(m.sender_address)}</div>
            </td>
            <td class="col-recip" title="${esc(m.recipients_summary || "")}">${esc(m.recipients_summary || "—")}</td>
            <td class="mono nowrap">${fmtDate(m.received_datetime)}</td>
            <td>${esc(m.source_folder_name || "—")}</td>
            <td class="nowrap">${attTag}</td>
            <td>${m.classification_category ? esc(m.classification_category) + confText : '<span class="kpi-meta">Unclassified</span>'}</td>
            <td>${esc(m.proposed_folder_name || "—")}</td>
            <td class="nowrap">${statusBadge(m.migration_status)}</td>
          </tr>
        `;
      })
      .join("");

    tableWrap.innerHTML = `
      <table class="data-table explorer-table">
        <thead>
          <tr>
            <th class="col-check">
              <input type="checkbox" id="check-all-page" ${allOnPageSelected ? "checked" : ""} aria-label="Select all messages on page" />
            </th>
            <th class="sortable" data-sort="subject">Subject / Thread ${sortIndicator("subject")}</th>
            <th class="sortable" data-sort="sender_address">Sender ${sortIndicator("sender_address")}</th>
            <th>Recipients</th>
            <th class="sortable" data-sort="received_datetime">Received (UTC) ${sortIndicator("received_datetime")}</th>
            <th class="sortable" data-sort="source_folder">Folder ${sortIndicator("source_folder")}</th>
            <th class="sortable" data-sort="attachment_count">Att. ${sortIndicator("attachment_count")}</th>
            <th class="sortable" data-sort="classification">Classification ${sortIndicator("classification")}</th>
            <th>Proposed Dest.</th>
            <th class="sortable" data-sort="migration_status">Status ${sortIndicator("migration_status")}</th>
          </tr>
        </thead>
        <tbody>
          ${rowsHtml || '<tr><td colspan="10" class="empty-state">No messages match the current filters.</td></tr>'}
        </tbody>
      </table>
    `;

    const startIdx = pagination.total_items === 0 ? 0 : (pagination.page - 1) * pagination.page_size + 1;
    const endIdx = Math.min(pagination.page * pagination.page_size, pagination.total_items);

    paginationEl.innerHTML = `
      <div class="kpi-meta">
        Showing <strong>${startIdx.toLocaleString()}&ndash;${endIdx.toLocaleString()}</strong>
        of <strong>${pagination.total_items.toLocaleString()}</strong> messages
      </div>
      <div class="pagination-controls">
        <label class="kpi-meta" for="page-size-select">Rows:</label>
        <select id="page-size-select" class="page-size-select">
          ${[25, 50, 100, 200]
            .map((sz) => `<option value="${sz}" ${sz === state.page_size ? "selected" : ""}>${sz}</option>`)
            .join("")}
        </select>
        <button type="button" class="btn" id="pg-first" ${pagination.page <= 1 ? "disabled" : ""}>&laquo; First</button>
        <button type="button" class="btn" id="pg-prev" ${pagination.page <= 1 ? "disabled" : ""}>&lsaquo; Prev</button>
        <span class="kpi-meta">Page <strong>${pagination.page}</strong> of <strong>${pagination.total_pages}</strong></span>
        <button type="button" class="btn" id="pg-next" ${pagination.page >= pagination.total_pages ? "disabled" : ""}>Next &rsaquo;</button>
        <button type="button" class="btn" id="pg-last" ${pagination.page >= pagination.total_pages ? "disabled" : ""}>Last &raquo;</button>
      </div>
    `;

    tableWrap.querySelectorAll("th.sortable").forEach((th) => {
      th.addEventListener("click", () => {
        const col = th.dataset.sort;
        if (state.sort_by === col) {
          state.sort_dir = state.sort_dir === "asc" ? "desc" : "asc";
        } else {
          state.sort_by = col;
          state.sort_dir = col === "received_datetime" ? "desc" : "asc";
        }
        state.page = 1;
        loadPage();
      });
    });

    tableWrap.querySelector("#check-all-page")?.addEventListener("change", (ev) => {
      items.forEach((item) => {
        if (ev.target.checked) state.selectedIds.add(item.id);
        else state.selectedIds.delete(item.id);
      });
      tableWrap.querySelectorAll(".row-check").forEach((cb) => {
        cb.checked = ev.target.checked;
      });
      updateBulkBar();
    });

    tableWrap.querySelectorAll(".row-check").forEach((cb) => {
      cb.addEventListener("click", (ev) => ev.stopPropagation());
      cb.addEventListener("change", (ev) => {
        const id = Number(ev.target.dataset.id);
        if (ev.target.checked) state.selectedIds.add(id);
        else state.selectedIds.delete(id);
        updateBulkBar();
      });
    });

    tableWrap.querySelectorAll("tr.clickable-row").forEach((tr) => {
      tr.addEventListener("click", () => {
        tableWrap.querySelectorAll("tr.row-active").forEach((el) => el.classList.remove("row-active"));
        tr.classList.add("row-active");
        openDrawer(Number(tr.dataset.msgId));
      });
    });

    paginationEl.querySelector("#page-size-select")?.addEventListener("change", (ev) => {
      state.page_size = Number(ev.target.value);
      state.page = 1;
      loadPage();
    });
    paginationEl.querySelector("#pg-first")?.addEventListener("click", () => {
      state.page = 1;
      loadPage();
    });
    paginationEl.querySelector("#pg-prev")?.addEventListener("click", () => {
      state.page = Math.max(1, state.page - 1);
      loadPage();
    });
    paginationEl.querySelector("#pg-next")?.addEventListener("click", () => {
      state.page = Math.min(pagination.total_pages, state.page + 1);
      loadPage();
    });
    paginationEl.querySelector("#pg-last")?.addEventListener("click", () => {
      state.page = pagination.total_pages;
      loadPage();
    });

    updateBulkBar();
  }

  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(form);
    for (const key of [
      "keyword", "subject", "sender", "recipient", "folder_id",
      "has_attachments", "classification", "migration_status", "date_from", "date_to",
    ]) {
      state[key] = String(fd.get(key) || "").trim();
    }
    state.page = 1;
    loadPage();
  });

  container.querySelector("#btn-reset-filters")?.addEventListener("click", () => {
    Object.assign(state, {
      page: 1, keyword: "", subject: "", sender: "", recipient: "",
      folder_id: "", has_attachments: "", classification: "",
      migration_status: "", date_from: "", date_to: "",
    });
    renderExplorer(container);
  });

  container.querySelector("#btn-clear-selection")?.addEventListener("click", () => {
    state.selectedIds.clear();
    loadPage();
  });

  container.querySelectorAll("[data-bulk-status]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (state.selectedIds.size === 0) return;
      btn.disabled = true;
      try {
        await api.bulkUpdateMessageStatus(Array.from(state.selectedIds), btn.dataset.bulkStatus);
        state.selectedIds.clear();
        await loadPage();
      } finally {
        btn.disabled = false;
      }
    });
  });

  container.querySelector("#btn-close-drawer")?.addEventListener("click", () => {
    drawerEl.hidden = true;
    state.activeMessageId = null;
  });

  await loadPage();
}
