/**
 * MailOps Frontend API Client (Phase 6).
 */

const API_BASE = "/api/v1";

async function request(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });

  const payload = await response.json().catch(() => ({
    ok: false,
    error: { code: "INVALID_JSON", message: `HTTP ${response.status}` },
  }));

  if (!response.ok || !payload.ok) {
    throw new Error(payload?.error?.message || `Request failed (${response.status})`);
  }
  return payload.data;
}

function toQueryString(params = {}) {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && String(v).trim() !== "") {
      qs.set(k, String(v).trim());
    }
  });
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

export const api = {
  getHealth: () => request("/health"),
  getStatus: () => request("/status"),
  getDashboard: () => request("/dashboard"),
  getSettings: () => request("/settings"),
  getMessageFilters: () => request("/messages/filters"),
  getMessages: (params = {}) => request(`/messages${toQueryString(params)}`),
  getMessageDetail: (id) => request(`/messages/${encodeURIComponent(id)}`),
  bulkUpdateMessageStatus: (messageIds, status) =>
    request("/messages/bulk-status", {
      method: "POST",
      body: JSON.stringify({ message_ids: messageIds, status }),
    }),

  // Phase 4: Folder Architect
  getFolders: () => request("/folders"),
  getFolderMessages: (folderId) => request(`/folders/${encodeURIComponent(folderId)}/messages`),
  exportFolders: () => request("/folders/export"),
  createFolder: (displayName, parentFolderId = null) =>
    request("/folders", {
      method: "POST",
      body: JSON.stringify({ display_name: displayName, parent_folder_id: parentFolderId }),
    }),
  renameFolder: (folderId, displayName) =>
    request(`/folders/${encodeURIComponent(folderId)}/rename`, {
      method: "POST",
      body: JSON.stringify({ display_name: displayName }),
    }),
  moveFolder: (folderId, parentFolderId = null) =>
    request(`/folders/${encodeURIComponent(folderId)}/move`, {
      method: "POST",
      body: JSON.stringify({ parent_folder_id: parentFolderId }),
    }),
  deleteFolder: (folderId) =>
    request(`/folders/${encodeURIComponent(folderId)}/delete`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
  assignFolderClassifications: (folderId, categories, applyToMessages = true) =>
    request(`/folders/${encodeURIComponent(folderId)}/classifications`, {
      method: "POST",
      body: JSON.stringify({ categories, apply_to_messages: applyToMessages }),
    }),
  approveFolder: (folderId, isApproved = true) =>
    request(`/folders/${encodeURIComponent(folderId)}/approve`, {
      method: "POST",
      body: JSON.stringify({ is_approved: isApproved }),
    }),
  approveAllFolders: () =>
    request("/folders/approve-all", { method: "POST", body: JSON.stringify({}) }),

  // Phase 5: Classification Studio
  getClassificationSummary: () => request("/classification/summary"),
  getClassificationQueue: (params = {}) =>
    request(`/classification/queue${toQueryString(params)}`),
  getClassificationRules: () => request("/classification/rules"),
  createClassificationRule: (payload) =>
    request("/classification/rules", { method: "POST", body: JSON.stringify(payload) }),
  toggleClassificationRule: (ruleId, isEnabled) =>
    request(`/classification/rules/${encodeURIComponent(ruleId)}/toggle`, {
      method: "POST",
      body: JSON.stringify({ is_enabled: isEnabled }),
    }),
  deleteClassificationRule: (ruleId) =>
    request(`/classification/rules/${encodeURIComponent(ruleId)}/delete`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
  runClassificationAnalysis: (scope = "unclassified", allowBody = false) =>
    request("/classification/analyze", {
      method: "POST",
      body: JSON.stringify({ scope, allow_body: allowBody }),
    }),
  overrideMessageClassification: (messageId, payload) =>
    request(`/classification/messages/${encodeURIComponent(messageId)}/override`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  bulkApproveClassifications: (messageIds, alsoApproveForMigration = false) =>
    request("/classification/bulk-approve", {
      method: "POST",
      body: JSON.stringify({
        message_ids: messageIds,
        also_approve_for_migration: alsoApproveForMigration,
      }),
    }),

  // Phase 6: Work AI Handoff
  getAiHandoffStatus: () => request("/ai/status"),
  exportAiPackage: (payload) =>
    request("/ai/export", { method: "POST", body: JSON.stringify(payload) }),
  validateAiImport: (importData, protectApproved = true) =>
    request("/ai/import/validate", {
      method: "POST",
      body: JSON.stringify({ import_data: importData, protect_approved: protectApproved }),
    }),
  commitAiImport: (importData, protectApproved = true, sourceFilename = "pasted.json") =>
    request("/ai/import/commit", {
      method: "POST",
      body: JSON.stringify({
        import_data: importData,
        protect_approved: protectApproved,
        source_filename: sourceFilename,
      }),
    }),
  generateDemoAiSample: (limit = 15) =>
    request("/ai/demo-sample", { method: "POST", body: JSON.stringify({ limit }) }),

  seedDemo: (messageCount = 500) =>
    request("/demo/seed", {
      method: "POST",
      body: JSON.stringify({ message_count: messageCount }),
    }),
  resetDemo: () => request("/demo/reset", { method: "POST", body: JSON.stringify({}) }),
};
