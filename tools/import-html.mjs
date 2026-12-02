import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ACCENTS = ["#7c3aed", "#3b82f6", "#06b6d4", "#10b981", "#f59e0b", "#ef4444"];

function repoRoot() {
  return path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
}

function usage() {
  console.error("usage: node tools/import-html.mjs <uploads/file.html> [--dry-run]");
}

function today() {
  const now = new Date();
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function titleCase(stem) {
  const words = stem.split(/[^A-Za-z0-9]+/).filter(Boolean);
  return words.map((word) => word.charAt(0).toUpperCase() + word.slice(1).toLowerCase()).join(" ");
}

function slugify(name) {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 40)
    .replace(/-+$/g, "");
}

function accentFor(slug) {
  let hash = 0;
  for (let i = 0; i < slug.length; i += 1) hash = (hash * 33 + slug.charCodeAt(i)) >>> 0;
  return ACCENTS[hash % ACCENTS.length];
}

function existingId(appsDir, slug) {
  if (!existsSync(appsDir)) return null;
  for (const name of readdirSync(appsDir)) {
    if (name.startsWith(".")) continue;
    const folder = path.join(appsDir, name);
    try {
      if (!statSync(folder).isDirectory()) continue;
    } catch {
      continue;
    }
    const manifestPath = path.join(folder, "app.json");
    if (!existsSync(manifestPath)) continue;
    try {
      const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
      if (manifest && manifest.id === slug) return name;
    } catch {
      // Invalid manifests are not an id collision.
    }
  }
  return null;
}

function appName(html, filePath) {
  const match = /<title\b[^>]*>([\s\S]*?)<\/title>/i.exec(html);
  if (match) {
    const text = match[1].replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
    if (text) return text;
  }
  return titleCase(path.basename(filePath, path.extname(filePath)));
}

const root = repoRoot();
const args = process.argv.slice(2);
const dryRun = args.includes("--dry-run");
const fileArg = args.find((arg) => arg !== "--dry-run");

if (!fileArg || args.some((arg) => arg.startsWith("--") && arg !== "--dry-run")) {
  usage();
  process.exit(1);
}

if (fileArg.includes("..")) {
  console.error("error: path must not contain ..");
  process.exit(1);
}

const uploadsDir = path.join(root, "uploads");
const resolved = path.resolve(process.cwd(), fileArg);
const relToUploads = path.relative(uploadsDir, resolved);
if (!relToUploads || relToUploads.startsWith("..") || path.isAbsolute(relToUploads)) {
  console.error("error: path must be inside uploads/");
  process.exit(1);
}

const baseName = path.basename(resolved);
const extension = path.extname(baseName).toLowerCase();
if (extension !== ".html" && extension !== ".htm") {
  console.error("error: file must end in .html or .htm");
  process.exit(1);
}

if (!existsSync(resolved) || !statSync(resolved).isFile()) {
  console.error(`error: file not found: ${fileArg}`);
  process.exit(1);
}

const html = readFileSync(resolved).toString("utf8");
const name = appName(html, resolved);
let slug = slugify(name);
if (!slug) slug = slugify(baseName);
if (!slug) {
  console.error("error: could not derive a slug from the file name");
  process.exit(1);
}

const dest = path.join(root, "apps", slug);
const appsDir = path.join(root, "apps");
if (existsSync(dest)) {
  console.error(`error: duplicate app apps/${slug} already exists; refusing to overwrite`);
  process.exit(1);
}

const idOwner = existingId(appsDir, slug);
if (idOwner) {
  console.error(`error: duplicate id "${slug}" already used by apps/${idOwner}; refusing to overwrite`);
  process.exit(1);
}

const relUpload = path.relative(root, resolved).split(path.sep).join("/");
if (dryRun) {
  console.log(`dry-run: would create apps/${slug}/original/${baseName}`);
  console.log(`dry-run: would create apps/${slug}/index.html`);
  console.log(`dry-run: would create apps/${slug}/css/ apps/${slug}/js/ apps/${slug}/assets/`);
  console.log(`dry-run: would create apps/${slug}/app.json`);
  console.log(`dry-run: would create apps/${slug}/README.md`);
  console.log(`dry-run: would delete ${relUpload}`);
  console.log(`name: ${name}`);
  console.log(`slug=${slug}`);
  process.exit(0);
}

mkdirSync(path.join(dest, "original"), { recursive: true });
mkdirSync(path.join(dest, "css"), { recursive: true });
mkdirSync(path.join(dest, "js"), { recursive: true });
mkdirSync(path.join(dest, "assets"), { recursive: true });
copyFileSync(resolved, path.join(dest, "original", baseName));
copyFileSync(resolved, path.join(dest, "index.html"));
writeFileSync(path.join(dest, "css", ".gitkeep"), "");
writeFileSync(path.join(dest, "js", ".gitkeep"), "");
writeFileSync(path.join(dest, "assets", ".gitkeep"), "");

const manifest = {
  id: slug,
  name,
  description: `Imported from ${baseName}`,
  version: "0.1.0",
  status: "Draft",
  framework: "html",
  entry: "index.html",
  build: "static",
  created: today(),
  categories: ["Imported"],
  icon: "🧩",
  accent: accentFor(slug),
};
writeFileSync(path.join(dest, "app.json"), `${JSON.stringify(manifest, null, 2)}\n`);
writeFileSync(
  path.join(dest, "README.md"),
  `# ${name}\n\nImported from uploads/${baseName}.\n\noriginal/ holds the untouched upload. Split index.html into css/ and js/ one slice at a time.\n`,
);

rmSync(resolved);
console.log(`created apps/${slug}`);
console.log(`slug=${slug}`);
