/**
 * MailOps Application Bootstrap (Phase 1).
 */

import { api } from "./api.js";
import { createRouter, initSidebarToggle, loadIcons } from "./navigation.js";
import { renderDashboard } from "./dashboard.js";
import { renderExplorer } from "./explorer.js";
import { renderFolders } from "./folders.js";
import { renderClassification } from "./classification.js";
import { renderMigration } from "./migration.js?v=live12";
import { renderSettings } from "./settings.js";

const ROUTES = {
  dashboard: {
    title: "Dashboard",
    subtitle: "Operational Overview & Mailbox Inventory",
    render: renderDashboard,
  },
  explorer: {
    title: "Email Explorer",
    subtitle: "Searchable & Filterable Mailbox Inventory",
    render: renderExplorer,
  },
  folders: {
    title: "Folder Architect",
    subtitle: "Proposed Shared Mailbox Hierarchy",
    render: renderFolders,
  },
  classification: {
    title: "Classification Studio",
    subtitle: "Rules, Confidence Review & Work AI Handoff",
    render: renderClassification,
  },
  migration: {
    title: "Migration Center",
    subtitle: "Live batches, dry-run, filing, and verification",
    render: renderMigration,
  },
  settings: {
    title: "Settings",
    subtitle: "Mailbox Configuration, Database & Safety Controls",
    render: renderSettings,
  },
};

async function updateHealthBadges() {
  const healthBadge = document.getElementById("health-badge");
  const modeBadge = document.getElementById("mode-badge");
  const sidebarMode = document.getElementById("sidebar-mode-label");
  const sidebarRo = document.getElementById("sidebar-ro-label");

  try {
    const health = await api.getHealth();
    healthBadge.className = "badge badge--success";
    healthBadge.textContent = `Backend Online • Python ${health.python_version}`;

    const modeText = health.operating_mode === "demo" ? "Demo Mode" : "Live Tenant";
    const roText = health.read_only_enforced ? "Read-Only" : "Filing Enabled";
    modeBadge.className = health.operating_mode === "demo" ? "badge badge--warning" : "badge badge--success";
    modeBadge.textContent = `${modeText} • ${roText}`;
    sidebarMode.textContent = modeText;
    sidebarRo.textContent = health.read_only_enforced ? "Read-Only Enforced" : "Create folders and move mail";
  } catch {
    healthBadge.className = "badge badge--danger";
    healthBadge.textContent = "Backend Unreachable";
  }
}

async function init() {
  initSidebarToggle();
  await loadIcons(document);
  await updateHealthBadges();

  const router = createRouter(
    ROUTES,
    document.getElementById("view-container"),
    document.getElementById("view-title"),
    document.getElementById("view-subtitle")
  );

  const initialRoute = window.location.hash.replace(/^#/, "") || "dashboard";
  await router.navigate(initialRoute);
}

document.addEventListener("DOMContentLoaded", init);
