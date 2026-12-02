/**
 * MailOps Client-Side Router, Sidebar Controller & Inline SVG Icon Loader.
 * Loads supplied currentColor SVGs from assets/icons/ so CSS controls icon tinting.
 */

const iconCache = new Map();

export async function loadIcons(root = document) {
  const placeholders = root.querySelectorAll("[data-icon]");
  await Promise.all(
    Array.from(placeholders).map(async (el) => {
      const name = el.getAttribute("data-icon");
      if (!name) return;
      if (!iconCache.has(name)) {
        try {
          const resp = await fetch(`assets/icons/${name}.svg`);
          iconCache.set(name, resp.ok ? await resp.text() : "");
        } catch {
          iconCache.set(name, "");
        }
      }
      const svg = iconCache.get(name);
      if (svg) el.innerHTML = svg;
    })
  );
}

export function createRouter(routes, containerEl, titleEl, subtitleEl) {
  let currentRoute = null;

  async function navigate(routeKey) {
    const key = routes[routeKey] ? routeKey : "dashboard";
    if (window.location.hash !== `#${key}`) {
      window.location.hash = `#${key}`;
    }

    currentRoute = key;
    const route = routes[key];

    titleEl.textContent = route.title;
    subtitleEl.textContent = route.subtitle;

    document.querySelectorAll(".nav-item").forEach((link) => {
      link.classList.toggle("active", link.dataset.route === key);
    });

    containerEl.innerHTML = `<div class="loading-state">Loading ${route.title}...</div>`;
    try {
      await route.render(containerEl);
      await loadIcons(containerEl);
    } catch (err) {
      containerEl.innerHTML = `
        <div class="card">
          <h2 class="card-title">Unable to load ${route.title}</h2>
          <p class="kpi-meta">${err.message}</p>
        </div>
      `;
    }
  }

  window.addEventListener("hashchange", () => {
    const hashKey = window.location.hash.replace(/^#/, "") || "dashboard";
    if (hashKey !== currentRoute) navigate(hashKey);
  });

  document.querySelectorAll("[data-route]").forEach((el) => {
    el.addEventListener("click", (ev) => {
      ev.preventDefault();
      navigate(el.dataset.route);
    });
  });

  return { navigate };
}

export function initSidebarToggle() {
  const shell = document.getElementById("app-shell");
  const toggleBtn = document.getElementById("sidebar-toggle");
  const saved = localStorage.getItem("mailops.sidebarCollapsed") === "true";
  if (saved) shell.classList.add("sidebar-collapsed");

  toggleBtn?.addEventListener("click", () => {
    shell.classList.toggle("sidebar-collapsed");
    localStorage.setItem(
      "mailops.sidebarCollapsed",
      String(shell.classList.contains("sidebar-collapsed"))
    );
  });
}
