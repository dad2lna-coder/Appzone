import { cpSync, mkdirSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = dirname(fileURLToPath(import.meta.url));
const dist = join(root, "dist");

rmSync(dist, { recursive: true, force: true });
mkdirSync(dist, { recursive: true });
cpSync(join(root, "Staffing_Dashboard.html"), join(dist, "index.html"));
cpSync(join(root, "Staffing_Dashboard.html"), join(dist, "Staffing_Dashboard.html"));
cpSync(join(root, "css"), join(dist, "css"), { recursive: true });
cpSync(join(root, "js"), join(dist, "js"), { recursive: true });
