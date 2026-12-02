import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const TEXT_EXT = new Set([".json", ".js", ".mjs", ".svelte", ".css", ".html", ".md", ".svg", ".txt"]);
const ACCENTS = ["#7c3aed", "#3b82f6", "#06b6d4", "#10b981", "#f59e0b", "#ef4444"];

function repoRoot() {
  const cwd = process.cwd();
  if (existsSync(path.join(cwd, "templates", "svelte-starter", "package.json"))) return cwd;
  return path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
}

function usage() {
  console.error("usage: node tools/scaffold-app.mjs <idea.md> [--dry-run]");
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

function headingsIn(markdown) {
  const lines = markdown.split(/\r?\n/);
  const headings = [];
  lines.forEach((line, index) => {
    const match = /^(#{1,6})\s+(.*?)\s*$/.exec(line);
    if (match) headings.push({ level: match[1].length, text: match[2].trim(), index });
  });
  return { lines, headings };
}

function appName(markdown, ideaPath) {
  const { headings } = headingsIn(markdown);
  const first = headings.find((heading) => heading.level === 1) || headings[0];
  if (first && first.text.startsWith("Application:")) {
    const name = first.text.slice("Application:".length).trim();
    if (name) return name;
  }
  if (first) return first.text;
  return titleCase(path.basename(ideaPath, path.extname(ideaPath)));
}

function sectionLines(markdown, title) {
  const { lines, headings } = headingsIn(markdown);
  const section = headings.find(
    (heading) => heading.level === 2 && heading.text.toLowerCase() === title.toLowerCase(),
  );
  if (!section) return null;
  const next = headings.find((heading) => heading.index > section.index);
  return lines.slice(section.index + 1, next ? next.index : lines.length);
}

function isParagraphLine(line) {
  const trimmed = line.trim();
  if (!trimmed) return false;
  if (/^#{1,6}\s/.test(trimmed)) return false;
  if (/^[-*+]\s+/.test(trimmed)) return false;
  if (/^\d+[.)]\s+/.test(trimmed)) return false;
  if (trimmed.startsWith("```")) return false;
  return true;
}

function firstParagraph(lines) {
  const paragraphs = [];
  let current = [];
  const flush = () => {
    if (current.length) paragraphs.push(current.join(" ").trim());
    current = [];
  };
  for (const line of lines) {
    if (!line.trim()) {
      flush();
      continue;
    }
    if (!isParagraphLine(line)) {
      flush();
      continue;
    }
    current.push(line.trim());
  }
  flush();
  return paragraphs.find(Boolean) || "";
}

function descriptionFor(markdown) {
  const section = sectionLines(markdown, "Description");
  const paragraph = section ? firstParagraph(section) : firstParagraph(markdown.split(/\r?\n/));
  return paragraph.trim().slice(0, 200);
}

function categoriesFor(markdown) {
  const section = sectionLines(markdown, "Categories");
  if (!section) return ["Tools"];
  const items = section
    .map((line) => /^\s*[-*+]\s+(.+?)\s*$/.exec(line))
    .filter(Boolean)
    .map((match) => match[1].trim())
    .filter(Boolean);
  return items.length ? items : ["Tools"];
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

function replaceTokens(text, tokens, json) {
  const fields = [
    ["__SLUG__", tokens.slug, "string"],
    ["__NAME__", tokens.name, "string"],
    ["__DESCRIPTION__", tokens.description, "string"],
    ["__CREATED__", tokens.created, "string"],
    ["__ICON__", tokens.icon, "string"],
    ["__ACCENT__", tokens.accent, "string"],
    ["__CATEGORIES__", tokens.categories, "json"],
    ["__IDEA__", tokens.idea, "raw"],
  ];
  let out = text;
  for (const [token, value, kind] of fields) {
    if (!out.includes(token)) continue;
    let replacement;
    if (kind === "json") replacement = JSON.stringify(value);
    else if (kind === "raw" || !json) replacement = String(value);
    else replacement = JSON.stringify(String(value)).slice(1, -1);
    out = out.split(token).join(replacement);
  }
  return out;
}

function copyTemplate(src, dest, tokens) {
  mkdirSync(dest, { recursive: true });
  for (const entry of readdirSync(src, { withFileTypes: true })) {
    const from = path.join(src, entry.name);
    const to = path.join(dest, entry.name);
    if (entry.isDirectory()) {
      copyTemplate(from, to, tokens);
      continue;
    }
    const ext = path.extname(entry.name);
    if (TEXT_EXT.has(ext)) {
      const raw = readFileSync(from, "utf8");
      writeFileSync(to, replaceTokens(raw, tokens, ext === ".json"));
    } else {
      writeFileSync(to, readFileSync(from));
    }
  }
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

const root = repoRoot();
const args = process.argv.slice(2);
const dryRun = args.includes("--dry-run");
const ideaArg = args.find((arg) => arg !== "--dry-run");

if (!ideaArg || args.some((arg) => arg.startsWith("--") && arg !== "--dry-run")) {
  usage();
  process.exit(1);
}

const ideaPath = path.isAbsolute(ideaArg) ? ideaArg : path.resolve(process.cwd(), ideaArg);
if (!existsSync(ideaPath)) {
  console.error(`error: idea file not found: ${ideaArg}`);
  process.exit(1);
}

const idea = readFileSync(ideaPath, "utf8");
const name = appName(idea, ideaPath).trim();
const slug = slugify(name);
if (!slug) {
  console.error("error: could not derive a slug from the idea name");
  process.exit(1);
}

const description = descriptionFor(idea);
const categories = categoriesFor(idea);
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

const tokens = {
  slug,
  name,
  description,
  created: today(),
  categories,
  icon: "🧩",
  accent: accentFor(slug),
  idea,
};

if (dryRun) {
  console.log(`dry-run: would create apps/${slug} from templates/svelte-starter`);
  console.log(`name: ${name}`);
  console.log(`description: ${description}`);
  console.log(`categories: ${JSON.stringify(categories)}`);
  console.log(`accent: ${tokens.accent}`);
  console.log(`created: ${tokens.created}`);
  console.log(`slug=${slug}`);
  process.exit(0);
}

const template = path.join(root, "templates", "svelte-starter");
if (!existsSync(path.join(template, "package.json"))) {
  console.error("error: templates/svelte-starter is missing");
  process.exit(1);
}

copyTemplate(template, dest, tokens);

try {
  execFileSync("npm", ["install", "--no-audit", "--no-fund"], {
    cwd: dest,
    stdio: "inherit",
  });
} catch {
  console.error(`error: npm install failed in apps/${slug}`);
  process.exit(1);
}

console.log(`created apps/${slug}`);
console.log(`slug=${slug}`);
