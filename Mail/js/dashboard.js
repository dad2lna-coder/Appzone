/**
 * MailOps Dashboard Module (Phase 3).
 * All metrics, progress bars, charts, and activity logs derive directly from SQLite.
 */

import { api } from "./api.js";

const CHART_PALETTE = ["#2563EB", "#16845B", "#38BDF8", "#D97706", "#6366F1", "#64748B", "#DC4444"];

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtDate(iso) {
  return iso ? iso.slice(0, 10) : "—";
}

function fmtDateTime(iso) {
  return iso ? iso.replace("T", " ").replace("Z", " UTC") : "—";
}

function buildDonutSvg(items, totalLabel, totalValue) {
  const total = items.reduce((acc, item) => acc + item.count, 0) || 1;
  const radius = 56;
  const circumference = 2 * Math.PI * radius;
  let offset = 0;

  const segments = items
    .map((item, idx) => {
      const dash = (item.count / total) * circumference;
      const color = CHART_PALETTE[idx % CHART_PALETTE.length];
      const seg = `<circle cx="75" cy="75" r="${radius}" fill="transparent"
        stroke="${color}" stroke-width="18"
        stroke-dasharray="${dash.toFixed(2)} ${(circumference - dash).toFixed(2)}"
        stroke-dashoffset="${(-offset).toFixed(2)}"
        transform="rotate(-90 75 75)" />`;
      offset += dash;
      return seg;
    })
    .join("");

  return `
    <svg class="donut-svg" viewBox="0 0 150 150" width="150" height="150" role="img" aria-label="${esc(totalLabel)}">
      <circle cx="75" cy="75" r="${radius}" fill="transparent" stroke="#E2E8F0" stroke-width="18" />
      ${segments}
      <text x="75" y="72" text-anchor="middle" class="donut-total">${esc(totalValue)}</text>
      <text x="75" y="89" text-anchor="middle" class="donut-sub">${esc(totalLabel)}</text>
    </svg>
  `;
}

function buildMonthlyBarChart(series) {
  if (!series || series.length === 0) {
    return `<div class="empty-state">No dated messages indexed yet.</div>`;
  }
  const maxCount = Math.max(...series.map((s) => s.count), 1);
  const bars = series
    .map((item) => {
      const pct = Math.max(4, Math.round((item.count / maxCount) * 100));
      return `
        <div class="bar-col" title="${esc(item.month)}: ${item.count.toLocaleString()} messages">
          <span class="bar-val">${item.count}</span>
          <div class="bar-track"><div class="bar-fill" style="height:${pct}%"></div></div>
          <span class="bar-label">${esc(item.month.slice(2))}</span>
        </div>
      `;
    })
    .join("");
  return `<div class="bar-chart">${bars}</div>`;
}

function mailboxBadgeClass(status) {
  if (status === "connected") return "badge--success";
  if (status === "demo") return "badge--warning";
  if (status === "error") return "badge--danger";
  return "badge--neutral";
}

export async function renderDashboard(container) {
  const data = await api.getDashboard();
  const k = data.kpis;
  const prog = data.inventory_progress;

  const sourceMb = data.mailboxes.find((m) => m.role === "source");
  const destMb = data.mailboxes.find((m) => m.role === "destination");

  const classifiedPct = k.total_messages ? Math.round((k.classified / k.total_messages) * 100) : 0;
  const approvedPct = k.total_messages ? Math.round((k.approved / k.total_messages) * 100) : 0;

  const categoryLegend = data.category_breakdown
    .map((item, idx) => {
      const pct = k.total_messages ? Math.round((item.count / k.total_messages) * 100) : 0;
      const color = CHART_PALETTE[idx % CHART_PALETTE.length];
      return `
        <li class="legend-item">
          <span class="legend-swatch" style="background:${color}"></span>
          <span class="legend-name">${esc(item.category)}</span>
          <span class="legend-val">${item.count.toLocaleString()} <small>(${pct}%)</small></span>
        </li>
      `;
    })
    .join("");

  const maxFolderCount = Math.max(...data.folder_breakdown.map((f) => f.count), 1);
  const folderBars = data.folder_breakdown
    .map((f) => {
      const pct = Math.round((f.count / maxFolderCount) * 100);
      return `
        <div class="hbar-row">
          <div class="hbar-meta">
            <span class="hbar-name" title="${esc(f.full_path)}">${esc(f.name)}</span>
            <span class="hbar-count">${f.count.toLocaleString()}</span>
          </div>
          <div class="progress-track progress-track--sm">
            <div class="progress-fill" style="width:${pct}%"></div>
          </div>
        </div>
      `;
    })
    .join("");

  const auditRows = data.recent_audit
    .map((ev) => {
      const sevCls =
        ev.severity === "error"
          ? "badge--danger"
          : ev.severity === "warning"
            ? "badge--warning"
            : "badge--success";
      return `
        <tr>
          <td class="mono">${esc(fmtDateTime(ev.event_time))}</td>
          <td>${esc(ev.actor)}</td>
          <td><span class="badge badge--neutral">${esc(ev.category)}</span></td>
          <td>${esc(ev.action)}</td>
          <td><span class="badge ${sevCls}">${esc(ev.severity)}</span></td>
        </tr>`;
    })
    .join("");

  const progBadgeCls =
    prog.status === "completed"
      ? "badge--success"
      : prog.status === "error"
        ? "badge--danger"
        : "badge--warning";

  container.innerHTML = `
    <div class="mailbox-strip">
      <div class="card mailbox-card">
        <div class="card-header" style="margin-bottom:8px;">
          <span class="kpi-label">Source Mailbox</span>
          <span class="badge ${mailboxBadgeClass(sourceMb?.connection_status)}">
            ${esc(sourceMb ? sourceMb.connection_status : "Not Configured")}
          </span>
        </div>
        <div class="mailbox-name">${esc(sourceMb?.display_name || "No source mailbox configured")}</div>
        <div class="mono kpi-meta">${esc(sourceMb?.email_address || "—")}</div>
        <div class="kpi-meta" style="margin-top:6px;">
          Access: <strong>${sourceMb?.is_read_only ? "Read-Only" : "Read/Write"}</strong>
          &bull; Last sync: ${esc(fmtDateTime(sourceMb?.last_synced_at))}
        </div>
      </div>

      <div class="card mailbox-card">
        <div class="card-header" style="margin-bottom:8px;">
          <span class="kpi-label">Destination Shared Mailbox</span>
          <span class="badge ${mailboxBadgeClass(destMb?.connection_status)}">
            ${esc(destMb ? destMb.connection_status : "Not Configured")}
          </span>
        </div>
        <div class="mailbox-name">${esc(destMb?.display_name || "No shared mailbox configured")}</div>
        <div class="mono kpi-meta">${esc(destMb?.email_address || "—")}</div>
        <div class="kpi-meta" style="margin-top:6px;">
          Access: <strong>${destMb?.is_read_only ? "Read-Only" : "Read/Write"}</strong>
          &bull; Target folders: ${k.proposed_folders} proposed
        </div>
      </div>
    </div>

    <div class="card inventory-card">
      <div class="card-header" style="margin-bottom:8px;">
        <div>
          <h2 class="card-title">Mailbox Inventory Progress</h2>
          <div class="kpi-meta">
            Sync type: <strong>${esc(prog.sync_type)}</strong> &bull;
            ${prog.items_processed.toLocaleString()} items indexed across ${prog.pages_processed.toLocaleString()} page(s)
            &bull; Updated ${esc(fmtDateTime(prog.updated_at))}
          </div>
        </div>
        <div class="toolbar-actions">
          <span class="badge ${progBadgeCls}">${esc(prog.status)} (${prog.percent_complete}%)</span>
          <button id="btn-seed-500" class="btn" type="button">Seed 500</button>
          <button id="btn-seed-5000" class="btn btn--primary" type="button">Load-Test 5,000</button>
        </div>
      </div>
      <div class="progress-track">
        <div class="progress-fill progress-fill--accent" style="width:${prog.percent_complete}%"></div>
      </div>
    </div>

    <div class="grid-4">
      <div class="card">
        <div class="kpi-label">Total Indexed Messages</div>
        <div class="kpi-value">${k.total_messages.toLocaleString()}</div>
        <div class="kpi-meta">${fmtDate(k.date_range.earliest)} &rarr; ${fmtDate(k.date_range.latest)}</div>
      </div>
      <div class="card">
        <div class="kpi-label">Folders &amp; Senders</div>
        <div class="kpi-value">${k.total_folders.toLocaleString()}</div>
        <div class="kpi-meta">${k.total_senders.toLocaleString()} senders &bull; ${k.total_conversations.toLocaleString()} threads</div>
      </div>
      <div class="card">
        <div class="kpi-label">Messages Classified</div>
        <div class="kpi-value">${k.classified.toLocaleString()}</div>
        <div class="kpi-meta">${classifiedPct}% of inventory &bull; ${k.unclassified.toLocaleString()} unclassified</div>
      </div>
      <div class="card">
        <div class="kpi-label">Awaiting Review</div>
        <div class="kpi-value kpi-value--warning">${k.awaiting_review.toLocaleString()}</div>
        <div class="kpi-meta">${k.unreviewed.toLocaleString()} unreviewed in queue</div>
      </div>
    </div>

    <div class="grid-4">
      <div class="card">
        <div class="kpi-label">Approved for Migration</div>
        <div class="kpi-value kpi-value--primary">${k.approved.toLocaleString()}</div>
        <div class="kpi-meta">${approvedPct}% of total inventory</div>
      </div>
      <div class="card">
        <div class="kpi-label">Successfully Migrated</div>
        <div class="kpi-value kpi-value--success">${k.migrated.toLocaleString()}</div>
        <div class="kpi-meta">Verified destination copies</div>
      </div>
      <div class="card">
        <div class="kpi-label">Failed Operations</div>
        <div class="kpi-value ${k.failed > 0 ? "kpi-value--danger" : ""}">${k.failed.toLocaleString()}</div>
        <div class="kpi-meta">Requires retry or inspection</div>
      </div>
      <div class="card">
        <div class="kpi-label">With Attachments</div>
        <div class="kpi-value">${k.messages_with_attachments.toLocaleString()}</div>
        <div class="kpi-meta">${k.skipped.toLocaleString()} marked skipped</div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Classification Distribution</h2>
          <a href="#explorer" class="text-link">Explore Inventory &rarr;</a>
        </div>
        <div class="donut-layout">
          ${buildDonutSvg(data.category_breakdown, "Messages", k.total_messages.toLocaleString())}
          <ul class="legend-list">${categoryLegend}</ul>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Indexed Volume by Month</h2>
          <span class="kpi-meta">Last 12 active months</span>
        </div>
        ${buildMonthlyBarChart(data.monthly_volume)}
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Top Source Folders</h2>
          <span class="kpi-meta">${k.source_folders} source folders</span>
        </div>
        <div class="hbar-list">
          ${folderBars || '<div class="empty-state">No source folders indexed.</div>'}
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Recent Application Activity</h2>
          <span class="kpi-meta">Latest audit events</span>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr><th>Timestamp</th><th>Actor</th><th>Category</th><th>Action</th><th>Severity</th></tr>
            </thead>
            <tbody>
              ${auditRows || '<tr><td colspan="5">No audit events recorded yet.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  `;

  container.querySelector("#btn-seed-500")?.addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    ev.target.textContent = "Seeding...";
    await api.seedDemo(500);
    await renderDashboard(container);
  });

  container.querySelector("#btn-seed-5000")?.addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    ev.target.textContent = "Seeding 5,000...";
    await api.seedDemo(5000);
    await renderDashboard(container);
  });
}
