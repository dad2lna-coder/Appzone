import { execFileSync } from "node:child_process";
import { mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import path from "node:path";

const root = process.cwd();
const appsDir = path.join(root, "apps");
const outPath = path.resolve(root, process.argv[2] || "_site/apps.json");

const DEFAULTS = {
  description: "",
  version: "1.0.0",
  status: "Live",
  framework: "html",
  entry: "index.html",
  build: "static",
  categories: ["Tools"],
  icon: "🧩",
  accent: "#7c3aed",
};

const STATUSES = new Set(["Live", "Beta", "New", "Draft"]);
const FRAMEWORKS = new Set(["svelte", "vite", "html"]);
const BUILDS = new Set(["npm", "static"]);

function git(args) {
  return execFileSync("git", args, { cwd: root, encoding: "utf8" }).trim();
}

function updatedFor(folder) {
  try {
    const iso = git(["log", "-1", "--format=%cI", "--", `apps/${folder}`]);
    if (iso) return iso;
  } catch {
    // A brand-new untracked folder has no history yet.
  }
  return new Date().toISOString();
}

function text(value, fallback) {
  return typeof value === "string" && value.trim() ? value.trim() : fallback;
}

function defaultsFor(folder) {
  const app = {
    folder,
    id: folder,
    name: folder,
    description: DEFAULTS.description,
    version: DEFAULTS.version,
    status: DEFAULTS.status,
    framework: DEFAULTS.framework,
    entry: DEFAULTS.entry,
    build: DEFAULTS.build,
    created: "",
    categories: [...DEFAULTS.categories],
    icon: DEFAULTS.icon,
    accent: DEFAULTS.accent,
  };
  if (folder === "memorandum-builder") app.downloads = "downloads/";
  app.updated = updatedFor(folder);
  return app;
}

function fromManifest(folder, data) {
  const categories =
    Array.isArray(data.categories) &&
    data.categories.length > 0 &&
    data.categories.every((item) => typeof item === "string" && item.trim())
      ? data.categories.map((item) => item.trim())
      : [...DEFAULTS.categories];

  const app = {
    folder,
    id: text(data.id, folder),
    name: text(data.name, folder),
    description: typeof data.description === "string" ? data.description : DEFAULTS.description,
    version: text(data.version, DEFAULTS.version),
    status: STATUSES.has(data.status) ? data.status : DEFAULTS.status,
    framework: FRAMEWORKS.has(data.framework) ? data.framework : DEFAULTS.framework,
    entry: text(data.entry, DEFAULTS.entry),
    build: BUILDS.has(data.build) ? data.build : DEFAULTS.build,
    created: typeof data.created === "string" && /^\d{4}-\d{2}-\d{2}$/.test(data.created) ? data.created : "",
    categories,
    icon: text(data.icon, DEFAULTS.icon),
    accent: typeof data.accent === "string" && /^#[0-9a-fA-F]{6}$/.test(data.accent) ? data.accent : DEFAULTS.accent,
  };
  if (folder === "memorandum-builder") app.downloads = "downloads/";
  app.updated = updatedFor(folder);
  return app;
}

function readApp(folder) {
  const file = path.join(appsDir, folder, "app.json");
  let raw;
  try {
    raw = readFileSync(file, "utf8");
  } catch {
    console.warn(`warning: ${folder} is missing app.json; using defaults`);
    return defaultsFor(folder);
  }

  let data;
  try {
    data = JSON.parse(raw);
  } catch {
    console.warn(`warning: ${folder} has an invalid app.json; using defaults`);
    return defaultsFor(folder);
  }

  if (!data || typeof data !== "object" || Array.isArray(data)) {
    console.warn(`warning: ${folder} has an invalid app.json; using defaults`);
    return defaultsFor(folder);
  }

  return fromManifest(folder, data);
}

function appFolders() {
  let names;
  try {
    names = readdirSync(appsDir);
  } catch (error) {
    console.error(`error: cannot read ${appsDir}: ${error.message}`);
    process.exit(1);
  }
  return names
    .filter((name) => !name.startsWith("."))
    .filter((name) => {
      try {
        return statSync(path.join(appsDir, name)).isDirectory();
      } catch {
        return false;
      }
    })
    .sort();
}

const apps = appFolders().map(readApp);

const seen = new Map();
for (const app of apps) {
  if (seen.has(app.id)) {
    console.error(
      `error: two apps share the id "${app.id}" (${seen.get(app.id)} and ${app.folder})`,
    );
    process.exit(1);
  }
  seen.set(app.id, app.folder);
}

apps.sort((a, b) => a.name.localeCompare(b.name));

const catalog = {
  commit: git(["rev-parse", "--short=7", "HEAD"]),
  generated: new Date().toISOString(),
  apps,
};

mkdirSync(path.dirname(outPath), { recursive: true });
writeFileSync(outPath, `${JSON.stringify(catalog, null, 2)}\n`);
console.log(`wrote ${apps.length} apps to ${outPath}`);
