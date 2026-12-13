import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

// This fallback also removes this regression's own fixtures when run on old code.
function removeOwnedTree(path) {
  if (!existsSync(path)) return;
  if (!lstatSync(path).isSymbolicLink()) {
    chmodSync(path, 0o700);
    if (lstatSync(path).isDirectory()) {
      for (const name of readdirSync(path)) removeOwnedTree(join(path, name));
    }
  }
  rmSync(path, { recursive: true, force: true });
}

test("each importing test file removes fixtures, including mode-000 trees, without following symlinks", () => {
  const parent = new URL("../../../../docs.local/", import.meta.url).pathname;
  mkdirSync(parent, { recursive: true });
  const scratch = mkdtempSync(join(parent, "drive-filing-cleanup-"));
  const common = new URL("./rollup-test-parts/common.mjs", import.meta.url).href;
  const owned = [];
  try {
    const outside = join(scratch, "outside");
    mkdirSync(outside);
    writeFileSync(join(outside, "sentinel.txt"), "keep");
    chmodSync(join(outside, "sentinel.txt"), 0o400);
    chmodSync(outside, 0o500);
    for (const id of [1, 2]) {
      writeFileSync(join(scratch, `${id}.test.mjs`), `
        import { test, expect } from "bun:test";
        import { chmodSync, existsSync, symlinkSync, writeFileSync } from "node:fs";
        import * as common from ${JSON.stringify(common)};
        common.registerFixtureCleanup?.();
        let repo;
        test("create locked fixture ${id}", () => {
          repo = common.fixture({ "locked/deep/file.txt": "owned" });
          writeFileSync(${JSON.stringify(join(scratch, `${id}.json`))}, JSON.stringify(repo));
          symlinkSync(${JSON.stringify(outside)}, common.join(repo, "outside"));
          symlinkSync(${JSON.stringify(join(scratch, "missing"))}, common.join(repo, "dangling"));
          chmodSync(common.join(repo, "docs.local/locked/deep/file.txt"), 0);
          chmodSync(common.join(repo, "docs.local/locked/deep"), 0);
          chmodSync(common.join(repo, "docs.local/locked"), 0);
          chmodSync(repo, 0);
        });
        test("previous fixture was removed ${id}", () => {
          expect(existsSync(repo)).toBe(false);
        });
      `);
    }
    const result = spawnSync(process.execPath, ["test", join(scratch, "1.test.mjs"), join(scratch, "2.test.mjs")], { encoding: "utf8", timeout: 10_000 });
    for (const id of [1, 2]) {
      const record = join(scratch, `${id}.json`);
      if (existsSync(record)) owned.push(JSON.parse(readFileSync(record, "utf8")));
    }
    expect(result.status, result.stdout + result.stderr).toBe(0);
    expect(owned).toHaveLength(2);
    expect(owned.filter(existsSync)).toEqual([]);
    expect(lstatSync(outside).mode & 0o777).toBe(0o500);
    expect(lstatSync(join(outside, "sentinel.txt")).mode & 0o777).toBe(0o400);
    expect(readFileSync(join(outside, "sentinel.txt"), "utf8")).toBe("keep");
  } finally {
    for (const root of owned) removeOwnedTree(root);
    removeOwnedTree(scratch);
  }
}, 15_000);
