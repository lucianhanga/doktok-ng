import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const typesRoot = path.join(root, ".test-types");
fs.mkdirSync(typesRoot, { recursive: true });

const pnpmDir = path.join(root, "node_modules", ".pnpm");
const nodeTypesEntry = fs
  .readdirSync(pnpmDir)
  .filter((n) => n.startsWith("@types+node@"))
  .sort()
  .pop();
if (!nodeTypesEntry) throw new Error("@types/node not found in node_modules/.pnpm (run pnpm install)");
const nodeTypesDir = path.join(pnpmDir, nodeTypesEntry, "node_modules", "@types", "node");
const linkPath = path.join(typesRoot, "node");
fs.rmSync(linkPath, { recursive: true, force: true });
fs.symlinkSync(nodeTypesDir, linkPath, "dir");

const tsc = path.join(root, "node_modules", ".bin", "tsc");
const build = spawnSync(tsc, ["-p", "tsconfig.test.json"], { cwd: root, stdio: "inherit" });
if (build.status !== 0) process.exit(build.status ?? 1);

const testsDir = path.join(root, ".test-dist", "tests");
const testFiles = fs
  .readdirSync(testsDir)
  .filter((f) => f.endsWith(".test.js"))
  .sort()
  .map((f) => path.join(testsDir, f));

const run = spawnSync(process.execPath, ["--test", "--test-force-exit", ...testFiles], {
  cwd: root,
  stdio: "inherit",
});
process.exit(run.status ?? 1);
