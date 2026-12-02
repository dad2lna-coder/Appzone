(function () {
  const search = document.querySelector("#search");
  const stats = document.querySelector("#stats");
  const chips = document.querySelector("#chips");
  const grid = document.querySelector("#grid");
  const empty = document.querySelector("#empty");
  const recent = document.querySelector("#recent");
  const recentList = document.querySelector("#recent-list");
  const loadError = document.querySelector("#load-error");

  let apps = [];
  let activeCategory = "All";

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function formatDate(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return new Intl.DateTimeFormat("en-US", {
      month: "short",
      day: "numeric",
      year: "numeric",
      timeZone: "UTC",
    }).format(date);
  }

  function safeAccent(value) {
    return typeof value === "string" && /^#[0-9a-fA-F]{6}$/.test(value) ? value : "#7c3aed";
  }

  function showLoadError() {
    loadError.hidden = false;
    stats.replaceChildren();
    chips.replaceChildren();
    grid.replaceChildren();
    empty.hidden = true;
    recent.hidden = true;
  }

  function renderStats(catalog) {
    const newest = apps.reduce((best, app) => {
      if (!best) return app;
      return new Date(app.updated) > new Date(best.updated) ? app : best;
    }, null);

    const items = [
      ["Apps", String(apps.length)],
      ["Last update", newest ? formatDate(newest.updated) : ""],
      ["Build", catalog.commit || ""],
    ];

    stats.replaceChildren(
      ...items.map(([label, value]) => {
        const panel = el("article", "stat glass");
        panel.append(el("strong", null, value));
        panel.append(el("span", null, label));
        return panel;
      }),
    );
  }

  function categories() {
    const names = new Set();
    apps.forEach((app) => {
      (app.categories || []).forEach((name) => names.add(name));
    });
    return ["All", ...Array.from(names).sort((a, b) => a.localeCompare(b))];
  }

  function renderChips() {
    chips.replaceChildren(
      ...categories().map((name) => {
        const button = el("button", "chip", name);
        button.type = "button";
        const pressed = name === activeCategory;
        button.setAttribute("aria-pressed", pressed ? "true" : "false");
        button.addEventListener("click", () => {
          activeCategory = name;
          renderChips();
          renderGrid();
        });
        return button;
      }),
    );
  }

  function matches(app, query) {
    if (activeCategory !== "All" && !(app.categories || []).includes(activeCategory)) return false;
    if (!query) return true;
    const haystack = [app.name, app.description, ...(app.categories || [])].join("\n").toLowerCase();
    return haystack.includes(query);
  }

  function card(app) {
    const article = el("article", "card");

    const strip = el("div", "strip");
    strip.style.background = safeAccent(app.accent);
    const icon = el("span", "icon-tile", app.icon || "");
    icon.setAttribute("aria-hidden", "true");
    strip.append(icon);

    const body = el("div", "card-body");
    const meta = el("div", "card-meta");
    const status = String(app.status || "");
    const badge = el("span", `badge badge-${status.toLowerCase()}`);
    if (status === "Live") badge.append(el("span", "dot"));
    badge.append(document.createTextNode(status));
    meta.append(badge);
    if (app.framework) meta.append(el("span", "framework", app.framework));

    const actions = el("div", "actions");
    const launch = el("a", "btn btn-launch", "Launch");
    launch.href = `${app.folder}/`;
    actions.append(launch);
    if (app.downloads) {
      const desktop = el("a", "btn btn-desktop", "Desktop app");
      desktop.href = app.downloads;
      actions.append(desktop);
    }

    body.append(meta, el("h2", null, app.name || app.folder), el("p", "description", app.description || ""));
    body.append(el("p", "meta-line", [app.version, formatDate(app.updated)].filter(Boolean).join(" · ")));
    body.append(actions);
    article.append(strip, body);
    return article;
  }

  function renderGrid() {
    const query = search.value.trim().toLowerCase();
    const matched = apps.filter((app) => matches(app, query));
    grid.replaceChildren(...matched.map(card));
    const none = matched.length === 0;
    empty.hidden = !none;
    grid.hidden = none;
  }

  function renderRecent() {
    const top = apps
      .slice()
      .sort((a, b) => {
        const delta = new Date(b.updated) - new Date(a.updated);
        if (delta) return delta;
        return String(a.name).localeCompare(String(b.name));
      })
      .slice(0, 3);

    recentList.replaceChildren(
      ...top.map((app) => {
        const item = el("li", "recent-item");
        item.append(el("span", "recent-name", app.name || app.folder));
        item.append(el("span", "recent-date", formatDate(app.updated)));
        item.append(el("span", "recent-version", app.version || ""));
        return item;
      }),
    );
    recent.hidden = top.length === 0;
  }

  search.addEventListener("input", renderGrid);
  search.addEventListener("search", renderGrid);

  fetch("apps.json")
    .then((response) => {
      if (!response.ok) throw new Error(String(response.status));
      return response.json();
    })
    .then((catalog) => {
      apps = Array.isArray(catalog.apps) ? catalog.apps : [];
      renderStats(catalog);
      renderChips();
      renderRecent();
      renderGrid();
    })
    .catch(() => {
      showLoadError();
    });
})();
