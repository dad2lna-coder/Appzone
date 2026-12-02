/** Migration Center Module — Scheduled for Phases 10-12. */
export async function renderMigration(container) {
  container.innerHTML = `
    <div class="card">
      <h2 class="card-title">Migration Center (Scheduled for Phases 10&ndash;12)</h2>
      <p class="kpi-meta">
        Approved batch management, dry-run validation, checkpoint recovery, cross-mailbox transfer,
        and post-migration verification will be built after Graph authorization is verified in Phases 7&ndash;9.
      </p>
    </div>
  `;
}
