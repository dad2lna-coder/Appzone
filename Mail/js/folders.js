/**
 * MailOps Folder Architect Module (Phase 4).
 * Design, nest, rename, rearrange, assign classifications, preview counts,
 * review unclassified messages, approve proposals, and export JSON.
 */

import { api } from "./api.js";

const state = {
  selectedView: "folder", // "folder" | "unclassified"
  selectedFolderId: null,
  filterText: "",
  notice: null, // { type: "success"|"error", text: string }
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

function collectDescendantIds(folders, rootId) {
  const result = new Set([rootId]);
  let added = true;
  while (added) {
    added = false;
    for (const f of folders) {
      if (f.parent_folder_id !== null && result.has(f.parent_folder_id) && !result.has(f.id)) {
        result.add(f.id);
        added = true;
      }
    }
  }
  return result;
}

function renderTreeNodes(nodes, depth = 0, filterLower = "") {
  return nodes
    .map((node) => {
      const childHtml = renderTreeNodes(node.children || [], depth + 1, filterLower);
      const matchesSelf =
        !filterLower ||
        node.display_name.toLowerCase().includes(filterLower) ||
        node.full_path.toLowerCase().includes(filterLower) ||
        (node.assigned_categories || []).some((c) => c.toLowerCase().includes(filterLower));

      if (!matchesSelf && !childHtml) return "";

      const isActive = state.selectedView === "folder" && state.selectedFolderId === node.id;
      const statusPill = node.is_approved
        ? `<span class="badge badge--success">Approved</span>`
        : `<span class="badge badge--warning">Proposal</span>`;

      const catPills = (node.assigned_categories || [])
        .map((c) => `<span class="cat-chip">${esc(c)}</span>`)
        .join("");

      return `
        <div class="tree-branch">
          <div class="tree-row ${isActive ? "tree-row--active" : ""}" style="padding-left:${12 + depth * 20}px" data-folder-id="${node.id}">
            <div class="tree-row-main">
              <span class="tree-icon" aria-hidden="true">&#128193;</span>
              <span class="tree-name">${esc(node.display_name)}</span>
              ${statusPill}
            </div>
            <div class="tree-row-meta">
              <span class="count-pill" title="Direct: ${node.direct_message_count} | Including subfolders: ${node.subtree_message_count}">
                ${node.subtree_message_count.toLocaleString()}
              </span>
            </div>
          </div>
          ${catPills ? `<div class="tree-cats" style="padding-left:${36 + depth * 20}px">${catPills}</div>` : ""}
          ${childHtml}
        </div>
      `;
    })
    .join("");
}

function triggerJsonDownload(filename, dataObj) {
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

export async function renderFolders(container) {
  const data = await api.getFolders();
  const s = data.summary;

  if (
    state.selectedView === "folder" &&
    (!state.selectedFolderId || !data.folders.some((f) => f.id === state.selectedFolderId))
  ) {
    state.selectedFolderId = data.folders.length ? data.folders[0].id : null;
  }

  const selectedFolder =
    state.selectedView === "folder"
      ? data.folders.find((f) => f.id === state.selectedFolderId) || null
      : null;

  let folderMessages = [];
  if (selectedFolder) {
    const msgRes = await api.getFolderMessages(selectedFolder.id);
    folderMessages = msgRes.items || [];
  }

  const noticeHtml = state.notice
    ? `<div class="notice-banner notice-banner--${state.notice.type}">
         <span>${esc(state.notice.text)}</span>
         <button type="button" class="icon-close" id="btn-dismiss-notice">&times;</button>
       </div>`
    : "";

  const treeHtml = renderTreeNodes(data.tree, 0, state.filterText.trim().toLowerCase());

  let rightPaneHtml = "";
  if (state.selectedView === "unclassified") {
    const rows = data.unclassified_preview
      .map(
        (m) => `
          <tr>
            <td class="col-subject"><div class="subject-text">${esc(m.subject || "(No Subject)")}</div></td>
            <td>${esc(m.sender_name || m.sender_address)}</td>
            <td>${esc(m.source_folder_name || "—")}</td>
            <td class="mono nowrap">${fmtDate(m.received_datetime)}</td>
          </tr>
        `
      )
      .join("");

    rightPaneHtml = `
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Unclassified Messages Queue</h2>
            <div class="kpi-meta">${s.unclassified_messages.toLocaleString()} message(s) have no classification yet.</div>
          </div>
          <a href="#explorer" class="btn btn--primary">Open in Explorer</a>
        </div>
        <p class="kpi-meta" style="margin-top:0;">
          Unclassified messages are never auto-assigned to migration folders. Review them in Classification Studio (Phase 5) or export them for Work AI analysis (Phase 6).
        </p>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr><th>Subject</th><th>Sender</th><th>Source Folder</th><th>Received (UTC)</th></tr>
            </thead>
            <tbody>
              ${rows || '<tr><td colspan="4" class="empty-state">All indexed messages are classified.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;
  } else if (selectedFolder) {
    const excludedIds = collectDescendantIds(data.folders, selectedFolder.id);
    const parentOptions = [
      `<option value="" ${selectedFolder.parent_folder_id === null ? "selected" : ""}>(Top-Level Root)</option>`,
      ...data.folders
        .filter((f) => !excludedIds.has(f.id))
        .map(
          (f) =>
            `<option value="${f.id}" ${f.id === selectedFolder.parent_folder_id ? "selected" : ""}>${esc(f.full_path)}</option>`
        ),
    ].join("");

    const assignedSet = new Set(selectedFolder.assigned_categories || []);
    const folderLookup = new Map(data.folders.map((f) => [f.id, f.full_path]));

    const catCheckboxes = data.available_categories
      .map((c) => {
        const checked = assignedSet.has(c.category) ? "checked" : "";
        const mappedElsewhere =
          c.assigned_folder_id && c.assigned_folder_id !== selectedFolder.id
            ? `<span class="kpi-meta">(currently &rarr; ${esc(folderLookup.get(c.assigned_folder_id) || "other")})</span>`
            : "";
        return `
          <label class="checkbox-row">
            <input type="checkbox" name="category" value="${esc(c.category)}" ${checked} />
            <span><strong>${esc(c.category)}</strong> <small class="kpi-meta">(${c.message_count.toLocaleString()} msgs)</small> ${mappedElsewhere}</span>
          </label>
        `;
      })
      .join("");

    const previewRows = folderMessages
      .map(
        (m) => `
          <tr>
            <td class="col-subject"><div class="subject-text">${esc(m.subject || "(No Subject)")}</div></td>
            <td>${esc(m.sender_name || m.sender_address)}</td>
            <td>${esc(m.classification_category || "—")}</td>
            <td class="mono nowrap">${fmtDate(m.received_datetime)}</td>
          </tr>
        `
      )
      .join("");

    rightPaneHtml = `
      <div class="card">
        <div class="card-header">
          <div>
            <div class="kpi-label">Proposed Shared Mailbox Path</div>
            <h2 class="card-title mono" style="font-size:16px;margin-top:4px;">${esc(selectedFolder.full_path)}</h2>
          </div>
          <div class="toolbar-actions">
            ${
              selectedFolder.is_approved
                ? `<span class="badge badge--success">Approved</span>
                   <button id="btn-toggle-approve" class="btn" type="button" data-next="0">Revert to Proposal</button>`
                : `<span class="badge badge--warning">Proposal Only</span>
                   <button id="btn-toggle-approve" class="btn btn--primary" type="button" data-next="1">Approve Folder</button>`
            }
          </div>
        </div>

        <div class="grid-2" style="margin-bottom:14px;">
          <div class="mini-stat">
            <span class="kpi-label">Direct Messages Mapped</span>
            <strong class="mini-stat-val">${selectedFolder.direct_message_count.toLocaleString()}</strong>
          </div>
          <div class="mini-stat">
            <span class="kpi-label">Assigned Classifications</span>
            <strong class="mini-stat-val">${(selectedFolder.assigned_categories || []).length}</strong>
          </div>
        </div>

        <div class="architect-forms">
          <form id="form-rename-folder" class="inline-form">
            <div class="field" style="flex:1;">
              <label for="input-rename">Rename Folder</label>
              <input id="input-rename" type="text" value="${esc(selectedFolder.display_name)}" required maxlength="120" />
            </div>
            <button type="submit" class="btn">Rename</button>
          </form>

          <form id="form-move-folder" class="inline-form">
            <div class="field" style="flex:1;">
              <label for="select-parent">Parent Folder (Rearrange Hierarchy)</label>
              <select id="select-parent">${parentOptions}</select>
            </div>
            <button type="submit" class="btn">Move</button>
          </form>

          <form id="form-create-subfolder" class="inline-form">
            <div class="field" style="flex:1;">
              <label for="input-subfolder">Create Nested Subfolder Inside "${esc(selectedFolder.display_name)}"</label>
              <input id="input-subfolder" type="text" placeholder="e.g., 2026 Q1, Escalations, Vendor Audits" required maxlength="120" />
            </div>
            <button type="submit" class="btn btn--primary">Create in mailbox</button>
          </form>
        </div>
      </div>

      <div class="card" style="margin-top:16px;">
        <div class="card-header">
          <div>
            <h3 class="card-title">Assign Classifications to This Folder</h3>
            <div class="kpi-meta">Matching classified messages will be routed to this proposed folder (migration approval remains separate).</div>
          </div>
        </div>
        <form id="form-assign-cats">
          <div class="checkbox-grid">
            ${catCheckboxes || '<div class="kpi-meta">No classifications found in database yet.</div>'}
          </div>
          <div class="toolbar-actions" style="margin-top:12px;">
            <button type="submit" class="btn btn--primary">Save Classification Mapping</button>
          </div>
        </form>
      </div>

      <div class="card" style="margin-top:16px;">
        <div class="card-header">
          <h3 class="card-title">Mapped Messages Preview (Latest ${folderMessages.length})</h3>
          <span class="kpi-meta">${selectedFolder.direct_message_count.toLocaleString()} total mapped</span>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr><th>Subject</th><th>Sender</th><th>Classification</th><th>Received (UTC)</th></tr>
            </thead>
            <tbody>
              ${previewRows || '<tr><td colspan="4" class="empty-state">No messages currently mapped to this proposed folder.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card danger-zone" style="margin-top:16px;">
        <div class="card-header" style="margin-bottom:0;">
          <div>
            <h3 class="card-title">Delete Proposed Folder</h3>
            <div class="kpi-meta">Removes this proposed folder and any nested proposed subfolders. Source messages are never deleted.</div>
          </div>
          <button id="btn-delete-folder" class="btn btn--danger" type="button">Delete Proposal</button>
        </div>
      </div>
    `;
  } else {
    rightPaneHtml = `
      <div class="card empty-state">
        No proposed folders exist yet. Create a root folder on the left to begin designing your target shared-mailbox hierarchy.
      </div>
    `;
  }

  container.innerHTML = `
    ${noticeHtml}

    <div class="grid-4">
      <div class="card">
        <div class="kpi-label">Proposed Folders</div>
        <div class="kpi-value">${s.total_proposed_folders.toLocaleString()}</div>
        <div class="kpi-meta">${s.approved_folders} approved &bull; ${s.pending_proposals} pending</div>
      </div>
      <div class="card">
        <div class="kpi-label">Messages Mapped</div>
        <div class="kpi-value kpi-value--primary">${s.total_assigned_messages.toLocaleString()}</div>
        <div class="kpi-meta">Assigned to proposed folders</div>
      </div>
      <div class="card">
        <div class="kpi-label">Classified but Unmapped</div>
        <div class="kpi-value">${s.unassigned_classified_messages.toLocaleString()}</div>
        <div class="kpi-meta">Need a folder mapping</div>
      </div>
      <div class="card">
        <div class="kpi-label">Unclassified Messages</div>
        <div class="kpi-value kpi-value--warning">${s.unclassified_messages.toLocaleString()}</div>
        <div class="kpi-meta">Awaiting classification</div>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px;">
      <div class="card-header" style="margin-bottom:0;flex-wrap:wrap;">
        <form id="form-create-root" class="inline-form" style="flex:1;min-width:260px;">
          <input id="input-root-folder" type="text" placeholder="New folder under Inbox..." required maxlength="120" style="flex:1;max-width:340px;" />
          <button type="submit" class="btn btn--primary">Create in mailbox</button>
        </form>
        <div class="toolbar-actions">
          <button id="btn-approve-all" class="btn" type="button" ${s.pending_proposals === 0 ? "disabled" : ""}>
            Approve All Proposals (${s.pending_proposals})
          </button>
          <button id="btn-export-folders" class="btn" type="button">Export JSON</button>
        </div>
      </div>
    </div>

    <div class="architect-layout">
      <div class="card architect-tree-pane">
        <div class="card-header">
          <h2 class="card-title">Proposed Hierarchy</h2>
          <span class="badge badge--neutral">Draft Blueprint</span>
        </div>
        <div class="field" style="margin-bottom:12px;">
          <input id="input-tree-filter" type="text" placeholder="Filter folders or categories..." value="${esc(state.filterText)}" />
        </div>
        <div class="tree-container">
          ${treeHtml || '<div class="empty-state">No folders match filter.</div>'}
        </div>
        <div class="tree-divider"></div>
        <div class="tree-row ${state.selectedView === "unclassified" ? "tree-row--active" : ""}" id="row-unclassified">
          <div class="tree-row-main">
            <span class="tree-icon" aria-hidden="true">&#9888;</span>
            <span class="tree-name">Unclassified Messages</span>
          </div>
          <span class="badge badge--warning">${s.unclassified_messages.toLocaleString()}</span>
        </div>
      </div>

      <div class="architect-detail-pane">
        ${rightPaneHtml}
      </div>
    </div>
  `;

  async function runAction(fn, successMsg) {
    try {
      const text = await fn();
      state.notice = { type: "success", text: text || successMsg };
    } catch (err) {
      state.notice = { type: "error", text: err.message };
    }
    await renderFolders(container);
  }

  container.querySelector("#btn-dismiss-notice")?.addEventListener("click", () => {
    state.notice = null;
    renderFolders(container);
  });

  container.querySelector("#input-tree-filter")?.addEventListener("input", (ev) => {
    state.filterText = ev.target.value;
    renderFolders(container);
  });

  container.querySelectorAll("[data-folder-id]").forEach((el) => {
    el.addEventListener("click", () => {
      state.selectedView = "folder";
      state.selectedFolderId = Number(el.dataset.folderId);
      renderFolders(container);
    });
  });

  container.querySelector("#row-unclassified")?.addEventListener("click", () => {
    state.selectedView = "unclassified";
    renderFolders(container);
  });

  async function createInMailbox(folderPath) {
    let store = "";
    try {
      const prefs = JSON.parse(window.localStorage.getItem("mailops_outlook_prefs_v1") || "{}");
      store = String(prefs.shared_store || prefs.source_store || "");
    } catch {
      store = "";
    }
    if (!store) {
      throw new Error("No Outlook mailbox is selected. Open Settings, connect, choose the source store, then create the folder again.");
    }
    const res = await fetch("/api/v1/outlook/mailbox/folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mailbox: store, folder_path: folderPath }),
    });
    const data = await res.json().catch(() => ({}));
    const err = data && data.error;
    const message = typeof err === "string" ? err : (err && err.message) || "";
    if (!res.ok || data.ok === false) {
      throw new Error(message || ("Outlook returned HTTP " + res.status));
    }
    if (!data.folder_path) {
      throw new Error("Outlook did not confirm the folder path.");
    }
    return data;
  }

  container.querySelector("#form-create-root")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const name = container.querySelector("#input-root-folder").value.trim();
    if (!name) return;
    await runAction(async () => {
      const created = await api.createFolder(name, null);
      state.selectedView = "folder";
      state.selectedFolderId = created.id;
      const live = await createInMailbox(name);
      return (live.already_existed ? "Already in the mailbox: " : "Created in the mailbox: ") + live.folder_path;
    }, "");
  });

  container.querySelector("#btn-approve-all")?.addEventListener("click", async () => {
    await runAction(
      () => api.approveAllFolders(),
      "All pending folder proposals have been approved."
    );
  });

  container.querySelector("#btn-export-folders")?.addEventListener("click", async () => {
    await runAction(async () => {
      const exported = await api.exportFolders();
      triggerJsonDownload(exported.filename, exported.payload);
    }, "Exported folder structure JSON (downloaded and saved to data/exports/).");
  });

  if (selectedFolder) {
    container.querySelector("#btn-toggle-approve")?.addEventListener("click", async (ev) => {
      const nextApproved = ev.target.dataset.next === "1";
      await runAction(
        () => api.approveFolder(selectedFolder.id, nextApproved),
        nextApproved
          ? `Approved folder "${selectedFolder.full_path}".`
          : `Reverted "${selectedFolder.full_path}" back to Proposal status.`
      );
    });

    container.querySelector("#form-rename-folder")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const newName = container.querySelector("#input-rename").value.trim();
      await runAction(
        () => api.renameFolder(selectedFolder.id, newName),
        `Renamed folder to "${newName}" (marked as Proposal pending approval).`
      );
    });

    container.querySelector("#form-move-folder")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const val = container.querySelector("#select-parent").value;
      const newParentId = val === "" ? null : Number(val);
      await runAction(
        () => api.moveFolder(selectedFolder.id, newParentId),
        "Updated folder hierarchy (marked as Proposal pending approval)."
      );
    });

    container.querySelector("#form-create-subfolder")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const subName = container.querySelector("#input-subfolder").value.trim();
      if (!subName) return;
      await runAction(async () => {
        const created = await api.createFolder(subName, selectedFolder.id);
        state.selectedFolderId = created.id;
        const livePath = `${selectedFolder.full_path}/${subName}`;
        const live = await createInMailbox(livePath);
        return (live.already_existed ? "Already in the mailbox: " : "Created in the mailbox: ") + live.folder_path;
      }, "");
    });

    container.querySelector("#form-assign-cats")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const checked = Array.from(
        container.querySelectorAll('#form-assign-cats input[name="category"]:checked')
      ).map((cb) => cb.value);
      await runAction(
        () => api.assignFolderClassifications(selectedFolder.id, checked, true),
        `Saved ${checked.length} classification mapping(s) for "${selectedFolder.display_name}".`
      );
    });

    container.querySelector("#btn-delete-folder")?.addEventListener("click", async () => {
      const ok = window.confirm(
        `Delete proposed folder "${selectedFolder.full_path}" and any nested proposed subfolders?\n\nSource messages will NOT be deleted.`
      );
      if (!ok) return;
      await runAction(async () => {
        await api.deleteFolder(selectedFolder.id);
        state.selectedFolderId = null;
      }, `Deleted proposed folder "${selectedFolder.full_path}".`);
    });
  }
}
