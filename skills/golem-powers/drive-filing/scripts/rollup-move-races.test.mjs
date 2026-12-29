import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { existsSync, lstatSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { nodePath, realNode } from "../../../../scripts/tests/lib/node-home.mjs";
import { fixture, listFiles, NOW, registerFixtureCleanup, ROLLUP } from "./rollup-test-parts/common.mjs";

registerFixtureCleanup();

// The other writer publishes a prepared entry from outside docs.local. Its
// disappearance proves the interleaving ran, even if the CLI exits early.
function applyWithWriter(repo, name, writer) {
  const incoming = join(repo, "incoming");
  const preload = join(repo, "writer.mjs");
  writeFileSync(preload, `
    import fs from "node:fs";
    import { syncBuiltinESMExports } from "node:module";
    import { basename } from "node:path";
    const source = ${JSON.stringify(join(repo, "docs.local", name))};
    const target = ${JSON.stringify(join(repo, "docs.local/2026-01", name))};
    const incoming = ${JSON.stringify(incoming)};
    ${writer}
    syncBuiltinESMExports();
  `);
  const result = spawnSync(realNode, [
    "--import", pathToFileURL(preload).href, ROLLUP, "--repo", repo,
    "--keep-months", "2", "--now", NOW, "--apply", "--json",
  ], { cwd: repo, encoding: "utf8", env: { HOME: repo, PATH: nodePath } });
  expect(result.error).toBeUndefined();
  expect(result.signal).toBeNull();
  expect(existsSync(incoming), "writer did not run\n" + result.stderr).toBe(false);

  const journal = join(repo, "docs.local/_drive-filing");
  const entries = readdirSync(journal);
  const progressFiles = entries.filter((n) => /^rollup-progress-.*\.json$/.test(n));
  expect(progressFiles).toHaveLength(1);
  const progress = JSON.parse(readFileSync(join(journal, progressFiles[0]), "utf8"));
  return {
    move: progress.moves[0],
    outcome: {
      failed: result.status !== 0,
      reportedConflict: /conflict|EEXIST|destination exists/i.test(result.stderr),
      complete: progress.complete,
      published: entries.filter((n) => /^rollup-(handoff|complete)-/.test(n)),
      returnedHandoff: /"phase":\s*"handoff"/.test(result.stdout),
    },
  };
}

const blocked = { failed: true, reportedConflict: true, complete: false, published: [], returnedHandoff: false };

test("an editor save after both identity reads survives alongside the original without a clean handoff", () => {
  const name = "2026-01-01-note.md";
  const repo = fixture({ [name]: "original" });
  writeFileSync(join(repo, "incoming"), "revision");
  const { move, outcome } = applyWithWriter(repo, name, `
    // Take the real snapshots. Save after the second read, before rollup
    // can act on it. This also works if the unsafe unlink is replaced.
    const stat = fs.lstatSync;
    let linkedSource;
    fs.lstatSync = (path, ...args) => {
      const snapshot = stat(path, ...args);
      if (path === source && fs.existsSync(target)) linkedSource = snapshot;
      if (path === target && linkedSource && fs.existsSync(incoming)) {
        if (snapshot.dev !== linkedSource.dev || snapshot.ino !== linkedSource.ino)
          throw new Error("expected the two names to link to the same file");
        fs.renameSync(incoming, source);
      }
      return snapshot;
    };
  `);
  // Distinguish a lost version from one still on disk but absent from the
  // recovery record. A journaled private recovery path is acceptable too.
  const listed = new Set(move.locations.map((path) => join(repo, path)));
  const files = listFiles(join(repo, "docs.local"));
  function recoveryOf(bytes) {
    const copies = files.filter((path) => readFileSync(path, "utf8") === bytes);
    if (!copies.length) return "missing";
    return copies.some((path) => listed.has(path)) ? "journaled" : "unlisted";
  }
  expect({ original: recoveryOf("original"), revision: recoveryOf("revision"), outcome })
    .toEqual({ original: "journaled", revision: "journaled", outcome: blocked });
});

function directory(path) {
  if (!existsSync(path)) return null;
  const { dev, ino, mode } = lstatSync(path, { bigint: true });
  return { dev, ino, mode, entries: readdirSync(path) };
}

test("a late empty destination keeps its identity and permissions and the dated folder stays in place", () => {
  const name = "2026-01-01-notes";
  const repo = fixture({ [`${name}/note.md`]: "original" });
  const source = join(repo, "docs.local", name);
  const target = join(repo, "docs.local/2026-01", name);
  const incoming = join(repo, "incoming");
  mkdirSync(incoming, { mode: 0o700 });
  const before = { source: directory(source), target: directory(incoming) };
  const { outcome } = applyWithWriter(repo, name, `
    const rename = fs.renameSync;
    fs.renameSync = (from, to) => {
      rename(from, to);
      if (basename(to).startsWith("rollup-progress-") && fs.existsSync(incoming)
          && JSON.parse(fs.readFileSync(to, "utf8")).moves[0].state === "moving") {
        if (fs.existsSync(target)) throw new Error("expected an unclaimed destination");
        rename(incoming, target);
      }
    };
  `);
  expect({ source: directory(source), target: directory(target), outcome }).toEqual({ ...before, outcome: blocked });
  expect(readFileSync(join(source, "note.md"), "utf8")).toBe("original");
});
