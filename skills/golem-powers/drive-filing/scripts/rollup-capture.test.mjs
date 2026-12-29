import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { nodePath, realNode } from "../../../../scripts/tests/lib/node-home.mjs";
import { fixture, NOW, registerFixtureCleanup, ROLLUP } from "./rollup-test-parts/common.mjs";

registerFixtureCleanup();

const name = "2026-01-01-note.md";
const source = "docs.local/" + name;
const target = "docs.local/2026-01/" + name;
const journal = "docs.local/_drive-filing";
const read = (path) => JSON.parse(readFileSync(path, "utf8"));
const entries = (repo, type) => readdirSync(join(repo, journal))
  .filter((n) => n.startsWith("rollup-" + type + "-") && n.endsWith(".json"));

// Every barrier acts in the actual CLI, with a fresh process on each retry.
function apply(repo, hook = "", path = nodePath) {
  const args = [ROLLUP, "--repo", repo, "--keep-months", "2", "--now", NOW, "--apply", "--json"];
  if (hook) {
    const file = join(repo, "barrier.mjs");
    writeFileSync(file, `
      import fs from "node:fs";
      import child from "node:child_process";
      import { syncBuiltinESMExports } from "node:module";
      const source = ${JSON.stringify(join(repo, source))};
      const target = ${JSON.stringify(join(repo, target))};
      const spawn = child.spawnSync;
      const rename = fs.renameSync;
      const read = path => JSON.parse(fs.readFileSync(path, "utf8"));
      const args = ${JSON.stringify(args)};
      ${hook}
      syncBuiltinESMExports();
    `);
    args.unshift("--import", pathToFileURL(file).href);
  }
  const result = spawnSync(realNode, args, { cwd: repo, encoding: "utf8", env: { HOME: repo, PATH: path } });
  expect(result.error).toBeUndefined();
  expect(result.signal).toBeNull();
  return result;
}

test("missing exclusive rename support fails before changing the source", () => {
  const repo = fixture({ [name]: "original" });
  const result = apply(repo, "", repo);
  expect(result.status).not.toBe(0);
  expect(result.stderr).toContain("requires Python 3 and exclusive rename");
  expect(readFileSync(join(repo, source), "utf8")).toBe("original");
  expect(existsSync(join(repo, journal))).toBe(false);
  expect(existsSync(join(repo, target))).toBe(false);
});

test("a second organizer cannot reconcile or move while the first is applying", () => {
  const repo = fixture({ [name]: "original" });
  const result = apply(repo, `
    fs.renameSync = (from, to) => {
      rename(from, to);
      if (!to.includes("rollup-progress-") || read(to).moves[0].state !== "moving") return;
      const second = spawn(process.execPath, args, { encoding: "utf8" });
      fs.writeFileSync("second.json", JSON.stringify({ status: second.status, stderr: second.stderr }));
    };
  `);
  const second = read(join(repo, "second.json"));
  expect(second.status).not.toBe(0);
  expect(second.stderr).toMatch(/rollup lock failed.*E(AGAIN|WOULDBLOCK)/);
  expect(result.status, result.stderr).toBe(0);
  expect(entries(repo, "plan")).toHaveLength(1);
  expect(entries(repo, "handoff")).toHaveLength(1);
  expect(apply(repo).status).toBe(0);
});
