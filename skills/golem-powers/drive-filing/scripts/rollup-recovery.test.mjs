import { registerFixtureCleanup } from "./rollup-test-parts/common.mjs";
registerFixtureCleanup();
import { expect, test } from "bun:test";
import { readFileSync, writeFileSync, readdirSync, existsSync, unlinkSync } from "node:fs";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { realNode } from "../../../../scripts/tests/lib/node-home.mjs";
import { fixture, ROLLUP, NOW, uploadPaths, listFiles, rollup } from "./rollup-test-parts/common.mjs";
const read = (path) => JSON.parse(readFileSync(path, "utf8"));
const intents = (repo) => {
  const dir = join(repo, "docs.local/_drive-filing");
  return existsSync(dir) ? readdirSync(dir).filter((n) => /^rollup-plan-.*\.json$/.test(n)).map((n) => join(dir, n)) : [];
};
const apply = (repo, ...nodeArgs) => spawnSync("node", [
  ...nodeArgs, ROLLUP, "--repo", repo, "--keep-months", "2", "--now", NOW, "--apply", "--json",
], { encoding: "utf8" });
test("a late monthly destination preserves both files", () => {
  const repo = fixture({ "2026-01-01-a.md": "original" });
  const source = join(repo, "docs.local/2026-01-01-a.md");
  const target = join(repo, "docs.local/2026-01/2026-01-01-a.md");
  const hook = join(repo, "writer.mjs");
  writeFileSync(hook, `
    import fs from 'node:fs';
    import { syncBuiltinESMExports } from 'node:module';
    const rename = fs.renameSync;
    fs.renameSync = (from, to) => {
      rename(from, to);
      if (to.includes("rollup-progress-") && JSON.parse(fs.readFileSync(to)).moves[0].state === "moving") {
        fs.writeFileSync(${JSON.stringify(target)}, "other", { flag: "wx" });
      }
    };
    syncBuiltinESMExports();
  `);
  const result = spawnSync(realNode, ["--import", hook, ROLLUP, "--repo", repo, "--keep-months", "2", "--now", NOW, "--apply"],
    { encoding: "utf8", env: { PATH: process.env.PATH, HOME: repo } });
  expect(result.status).not.toBe(0);
  expect(result.stderr).toMatch(/EEXIST|destination exists/);
  expect(readFileSync(target, "utf8")).toBe("other");
  expect(readFileSync(source, "utf8")).toBe("original");
});

// Exit the real CLI after a move, before its journal write.
function interrupt(repo, after) {
  writeFileSync(join(repo, "interrupt.mjs"), `
    import fs from 'node:fs';
    import childProcess from 'node:child_process';
    import { syncBuiltinESMExports } from 'node:module';
    const rename = fs.renameSync;
    let moves = 0;
    // An exclusive directory move now finishes inside the native helper.
    // Interrupt after the real rename and before the CLI sees it return.
    const spawn = childProcess.spawnSync;
    childProcess.spawnSync = (exe, args, opts) => {
      const result = spawn(exe, args, opts);
      if (args.at(-3) === 'rename-exclusive' && result.status === 0
          && !args.at(-1).startsWith('_drive-filing/') && ++moves === ${after}) process.exit(86);
      return result;
    };
    const unlink = fs.unlinkSync;
    fs.unlinkSync = (from) => {
      unlink(from);
      if (++moves === ${after}) process.exit(86);
    };
    fs.renameSync = (from, to) => {
      rename(from, to);
      if (String(from).includes('/docs.local/') && !String(from).includes('/_drive-filing/') && ++moves === ${after}) process.exit(86);
    };
    syncBuiltinESMExports();
  `);
  return apply(repo, "--import", join(repo, "interrupt.mjs"));
}
test.each([1, 2])("recovers a real interruption after %i moves without duplicating the handoff", (after) => {
  const repo = fixture({ "2026-01-01-a/a.md": "a", "2026-01-02-b.md": "bb", "2026-01/existing.md": "ccc" });
  expect(interrupt(repo, after).status).toBe(86);
  const saved = intents(repo);
  expect(saved).toHaveLength(1);
  const original = readFileSync(saved[0], "utf8");
  const intent = JSON.parse(original);
  const progress = read(intent.progressFile);
  expect(progress.complete).toBe(false);
  expect(existsSync(intent.handoffFile)).toBe(false);
  for (const [i, move] of intent.moves.entries()) {
    const location = i < after ? move.to : move.from;
    expect(readFileSync(join(repo, location + (i === 0 ? "/a.md" : "")), "utf8")).toBe(i === 0 ? "a" : "bb");
    expect(progress.moves[i].locations).toContain(location);
  }
  const resumed = apply(repo);
  expect(resumed.status).toBe(0);
  const handoff = JSON.parse(resumed.stdout);
  expect(read(handoff.planFile)).toEqual(handoff);
  expect(uploadPaths(handoff).sort()).toEqual([
    "docs.local/2026-01/2026-01-01-a/a.md",
    "docs.local/2026-01/2026-01-02-b.md",
    "docs.local/2026-01/existing.md",
  ]);
  expect(read(intent.progressFile)).toMatchObject({
    complete: true,
    moves: intent.moves.map((m) => ({ locations: [m.to], state: "moved" })),
  });
  expect(JSON.parse(apply(repo).stdout).upload).toEqual(handoff.upload);
  expect(readFileSync(saved[0], "utf8")).toBe(original);
  expect(intents(repo)).toHaveLength(after === 1 ? 2 : 1); // no new intent without new moves
});
test("a newly held pending source closes as not moved and allows a correct handoff", () => {
  const repo = fixture({ "2026-01-01-a.md": "a", "2026-01-02-b.md": "b", "2026-02-01-c.md": "c" });
  expect(interrupt(repo, 1).status).toBe(86);
  const intent = read(intents(repo)[0]);
  const credential = join(repo, "docs.local/2026-01/credentials.json");
  writeFileSync(credential, "PRIVATE=fixture");
  const resumed = apply(repo);
  expect(resumed.status).toBe(0);
  const handoff = JSON.parse(resumed.stdout);
  expect(uploadPaths(handoff)).toEqual(["docs.local/2026-02/2026-02-01-c.md"]);
  expect(readFileSync(credential, "utf8")).toBe("PRIVATE=fixture");
  expect(readFileSync(join(repo, "docs.local/2026-01-02-b.md"), "utf8")).toBe("b");
  expect(read(intent.progressFile)).toMatchObject({ complete: true, moves: [
    { state: "moved" },
    { state: "not-moved", locations: ["docs.local/2026-01-02-b.md"], reason: expect.stringContaining("no longer eligible") },
    { state: "moved" },
  ] });
  const before = listFiles(repo);
  expect(JSON.parse(apply(repo).stdout).upload).toEqual(handoff.upload);
  expect(listFiles(repo)).toEqual(before);
});
test("a handoff after two interruptions names every reconciled intent", () => {
  const repo = fixture({ "2026-01-01-a.md": "a", "2026-01-02-b.md": "b" });
  expect(interrupt(repo, 1).status).toBe(86);
  expect(interrupt(repo, 1).status).toBe(86);
  const saved = intents(repo).sort();
  expect(saved).toHaveLength(2);
  const resumed = apply(repo);
  expect(resumed.status).toBe(0);
  const handoff = JSON.parse(resumed.stdout);
  expect(handoff.reconciledIntents.map((p) => p.planFile).sort()).toEqual(saved);
  expect(uploadPaths(handoff)).toHaveLength(2);
  for (const path of saved) expect(read(read(path).progressFile).complete).toBe(true);
});
test("five no-op applies write nothing, including with an existing upload month", () => {
  const repo = fixture({ "2026-01/already-rolled.md": "a" });
  const before = listFiles(repo);
  for (let i = 0; i < 5; i++) expect(apply(repo).status).toBe(0);
  expect(listFiles(repo)).toEqual(before);
});
test.each([false, true])("completed intents are not parsed on later applies (legacy=%s)", (legacy) => {
  const repo = fixture({ "2026-01-01-a.md": "a" });
  expect(apply(repo).status).toBe(0);
  if (legacy) unlinkSync(intents(repo)[0].replace("rollup-plan-", "rollup-complete-"));
  writeFileSync(intents(repo)[0], "truncated completed intent");
  const before = listFiles(repo);
  expect(apply(repo).status).toBe(0);
  expect(listFiles(repo)).toEqual(before);
});
test("malformed open intent errors name the path before moving any file", () => {
  const repo = fixture({ "2026-01-01-a.md": "a", "2026-01-02-b.md": "b" });
  expect(interrupt(repo, 1).status).toBe(86);
  const path = intents(repo)[0];
  writeFileSync(path, '{"phase":');
  const result = apply(repo);
  expect(result.status).not.toBe(0);
  expect(result.stderr).toContain(path);
  expect(existsSync(join(repo, "docs.local/2026-01-02-b.md"))).toBe(true);
});
test("human output names its saved handoff before the final summary", () => {
  const result = rollup(fixture({ "2026-01-01-a.md": "a" }), "--apply");
  expect(result.status).toBe(0);
  expect(result.lines.at(-2)).toMatch(/^handoff: .*rollup-handoff-.*\.json$/);
  expect(result.lines.at(-1)).toMatch(/^drive-filing rollup:/);
});
function interruptPublication(repo, now = NOW) {
  const preload = join(repo, "handoff-interrupt.mjs");
  writeFileSync(preload, `
    import fs from 'node:fs'; import { syncBuiltinESMExports } from 'node:module';
    import childProcess from 'node:child_process';
    const spawn = childProcess.spawnSync;
    childProcess.spawnSync = (exe, args, opts) => {
      const result = spawn(exe, args, opts);
      if (args.at(-3) === 'rename-exclusive' && result.status === 0
          && args.at(-1).includes('/rollup-handoff-')) process.kill(process.pid, "SIGKILL");
      return result;
    };
    const write = fs.writeFileSync;
    fs.writeFileSync = (path, ...args) => {
      write(path, ...args);
      if (String(path).includes('/rollup-handoff-') && String(path).endsWith('.json')) process.kill(process.pid, "SIGKILL");
    };
    syncBuiltinESMExports();
  `);
  const result = spawnSync(realNode, ["--import", preload, ROLLUP, "--repo", repo,
    "--keep-months", "2", "--now", now, "--apply", "--json"], { encoding: "utf8" });
  expect(result.signal, result.stderr).toBe("SIGKILL");
}
const currentFile = (repo) => join(repo, "docs.local/_drive-filing/rollup-current.json");
test("retry reuses an unchanged published handoff", () => {
  const repo = fixture({ "2026-01-01-a.md": "a" });
  interruptPublication(repo);
  const intent = read(intents(repo)[0]);
  const retry = apply(repo);
  expect(retry.status, retry.stderr).toBe(0);
  expect(JSON.parse(retry.stdout)).toEqual(read(intent.handoffFile));
  expect(listFiles(repo).filter((p) => /\/rollup-handoff-.*\.json$/.test(p))).toEqual([intent.handoffFile]);
  expect(read(currentFile(repo)).handoffFile).toBe(intent.handoffFile);
});
test("an edited publication is preserved even with no new notes", () => {
  const repo = fixture({ "2026-01-01-a.md": "a" });
  interruptPublication(repo);
  const first = read(intents(repo)[0]).handoffFile;
  writeFileSync(first, "work in progress");
  const retry = apply(repo);
  expect(retry.status, retry.stderr).toBe(0);
  expect(readFileSync(first, "utf8")).toBe("work in progress");
  const latest = read(read(currentFile(repo)).handoffFile);
  expect(latest).toEqual(JSON.parse(retry.stdout));
  expect(uploadPaths(latest)).toEqual(["docs.local/2026-01/2026-01-01-a.md"]);
});
test("two interrupted publications keep an edited handoff and select the latest inventory", () => {
  const repo = fixture({ "2026-01-01-a.md": "a" });
  interruptPublication(repo);
  const first = read(intents(repo)[0]).handoffFile;
  const edited = { ...read(first), upload: [], annotation: "check this" };
  writeFileSync(first, JSON.stringify(edited));
  writeFileSync(join(repo, "docs.local/2026-01-02-b.md"), "b");
  interruptPublication(repo, "2026-07-15");
  const second = intents(repo).map(read).find((intent) => intent.now === "2026-07-15");
  const retry = spawnSync(realNode, [ROLLUP, "--repo", repo, "--keep-months", "2",
    "--now", "2026-07-15", "--apply", "--json"], { encoding: "utf8" });
  expect(retry.status, retry.stderr).toBe(0);
  const latest = JSON.parse(retry.stdout);
  expect(latest.planFile).toBe(second.handoffFile);
  expect(read(first)).toEqual(edited);
  expect(uploadPaths(latest).sort()).toEqual(["docs.local/2026-01/2026-01-01-a.md", "docs.local/2026-01/2026-01-02-b.md"]);
  expect(read(read(currentFile(repo)).handoffFile)).toEqual(latest);
});
test("an interruption after handoff creation still reconciles progress with new notes next month", () => {
  const repo = fixture({ "2026-01-01-a.md": "a" });
  interruptPublication(repo);
  const intent = read(intents(repo)[0]);
  expect(read(intent.progressFile).complete).toBe(false);
  const published = readFileSync(intent.handoffFile, "utf8");
  const newer = "2026-06-10-new.md";
  writeFileSync(join(repo, "docs.local", newer), "new");
  const retry = apply(repo);
  const next = spawnSync(realNode, [ROLLUP, "--repo", repo, "--keep-months", "2", "--now", "2026-07-15", "--apply", "--json"],
    { encoding: "utf8" });
  expect([retry.status, next.status], retry.stderr + next.stderr).toEqual([0, 0]);
  expect(readFileSync(join(repo, "docs.local/2026-06", newer), "utf8")).toBe("new");
  expect(readFileSync(join(repo, "docs.local/2026-01/2026-01-01-a.md"), "utf8")).toBe("a");
  expect(read(intent.progressFile).complete).toBe(true);
  expect(readFileSync(intent.handoffFile, "utf8")).toBe(published);
  const before = listFiles(repo);
  expect(apply(repo).status).toBe(0);
  expect(listFiles(repo)).toEqual(before);
});
test("a destination appearing during recovery is preserved along with the source", () => {
  const repo = fixture({ "2026-01-01-a.md": "a", "2026-01-02-b.md": "b", "2026-02-01-c.md": "c" });
  expect(interrupt(repo, 1).status).toBe(86);
  const intent = read(intents(repo)[0]);
  const pending = intent.moves[1];
  writeFileSync(join(repo, pending.to), "other content");
  const resumed = apply(repo);
  expect(resumed.status).not.toBe(0);
  expect(resumed.stderr).toContain("recovery conflict");
  expect(readFileSync(join(repo, pending.from), "utf8")).toBe("b");
  expect(readFileSync(join(repo, pending.to), "utf8")).toBe("other content");
  expect(read(intent.progressFile).moves[1].locations).toEqual([pending.from, pending.to]);
  expect(readFileSync(join(repo, "docs.local/2026-02-01-c.md"), "utf8")).toBe("c");
  expect(existsSync(intent.handoffFile)).toBe(false);
});
test("a clash that was already there is reported while the other notes still move", () => {
  const repo = fixture({ "2026-01-01-a.md": "new", "2026-01/2026-01-01-a.md": "old", "2026-01-02-b.md": "b" });
  for (const _ of [1, 2]) {
    const result = apply(repo);
    expect(result.status, result.stderr).toBe(0);
    expect(JSON.parse(result.stdout).conflicts)
      .toEqual([{ from: "docs.local/2026-01-01-a.md", to: "docs.local/2026-01/2026-01-01-a.md" }]);
    expect(readFileSync(join(repo, "docs.local/2026-01-01-a.md"), "utf8")).toBe("new");
    expect(readFileSync(join(repo, "docs.local/2026-01/2026-01-01-a.md"), "utf8")).toBe("old");
    expect(readFileSync(join(repo, "docs.local/2026-01/2026-01-02-b.md"), "utf8")).toBe("b");
  }
});
