import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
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

function intentOf(repo) {
  const plans = entries(repo, "plan");
  expect(plans).toHaveLength(1);
  return read(join(repo, journal, plans[0]));
}

const progressBarrier = (when, action) => `
  fs.renameSync = (from, to) => {
    rename(from, to);
    if (!to.includes("/rollup-progress-")) return;
    const progress = read(to);
    const move = progress.moves[0];
    if (${when}) { ${action} }
  };
`;

// Intercept only the native invocation for a specific namespace change.
// The subprocess must actually succeed before an after-barrier can fire.
const moveBarrier = (before, after) => `
  child.spawnSync = (exe, argv, options) => {
    if (argv.at(-3) !== "rename-exclusive") return spawn(exe, argv, options);
    const capture = argv.at(-1).startsWith("_drive-filing/recovery/");
    const restore = argv.at(-2).startsWith("_drive-filing/recovery/");
    const handoff = argv.at(-1).startsWith("_drive-filing/rollup-handoff-");
    ${before}
    const result = spawn(exe, argv, options);
    if (result.status === 0) { ${after} }
    return result;
  };
`;

function retryConflict(repo, intent, expected) {
  for (let retry = 0; retry < 2; retry++) {
    const result = apply(repo);
    expect(result.status).not.toBe(0);
    expect(result.stderr).toContain("recovery conflict");
    expect(result.stderr).toContain(intent.progressFile);
    expect(result.stdout).toBe("");
    const progress = read(intent.progressFile);
    expect(progress.complete).toBe(false);
    const move = progress.moves[0];
    expect(move.state).toBe("conflict");
    expect(move.locations.sort()).toEqual(Object.keys(expected).sort());
    expect(Object.keys(move.observed).sort()).toEqual(move.locations);
    for (const [path, bytes] of Object.entries(expected)) {
      expect(readFileSync(join(repo, path), "utf8")).toBe(bytes);
    }
    expect(entries(repo, "plan")).toHaveLength(1);
    expect(entries(repo, "handoff")).toEqual([]);
    expect(entries(repo, "complete")).toEqual([]);
  }
}

test.each(["capture", "verification", "final progress"])("a crash after %s finishes exactly one handoff", (point) => {
  const repo = fixture({ [name]: "original" });
  const barrier = point === "capture" ? moveBarrier("", "if (capture) process.exit(86);")
    : progressBarrier(point === "verification" ? 'move.state === "verified"' : "progress.complete", "process.exit(86);");
  const crash = apply(repo, barrier);
  expect(crash.status, crash.stderr).toBe(86);
  const intent = intentOf(repo);
  const slot = intent.moves[0].recovery;
  const before = read(intent.progressFile);
  expect(before.moves[0].state).toBe({ capture: "moving", verification: "verified", "final progress": "moved" }[point]);
  expect(before.complete).toBe(point === "final progress");
  expect(entries(repo, "complete")).toEqual([]);
  expect(existsSync(join(repo, source))).toBe(false);
  expect(readFileSync(join(repo, target), "utf8")).toBe("original");
  if (point !== "final progress") {
    expect(before.moves[0].locations).toContain(slot);
    expect(readFileSync(join(repo, slot), "utf8")).toBe("original");
  }
  for (let i = 0; i < 2; i++) {
    const retry = apply(repo);
    expect(retry.status, retry.stderr).toBe(0);
    const plan = JSON.parse(retry.stdout);
    expect(plan.upload[0].files).toEqual([{ path: target, bytes: 8 }]);
    expect(entries(repo, "handoff")).toHaveLength(1);
    expect(entries(repo, "complete")).toHaveLength(1);
    expect(read(join(repo, journal, entries(repo, "complete")[0])).handoffFile).toBe(intent.handoffFile);
    expect(existsSync(join(repo, slot))).toBe(false);
    expect(read(intent.progressFile)).toMatchObject({
      complete: true, moves: [{ state: "moved", captureVerified: true, locations: [target] }],
    });
  }
});

test.each(["both links", "destination only"])("an interruption after linking with %s cannot prove capture", (remaining) => {
  const repo = fixture({ [name]: "original" });
  const crash = apply(repo, moveBarrier('if (capture) process.exit(86);', ""));
  expect(crash.status, crash.stderr).toBe(86);
  const intent = intentOf(repo);
  expect(read(intent.progressFile).moves[0].locations).toEqual([source, target, intent.moves[0].recovery]);
  expect(readFileSync(join(repo, source), "utf8")).toBe("original");
  const expected = { [target]: "original" };
  if (remaining === "destination only") renameSync(join(repo, source), join(repo, "unconfirmed"));
  else expected[source] = "original";
  retryConflict(repo, intent, expected);
});

test.each(["capture", "conflict", "restore", "second save"])("editor recovery preserves all versions across %s", (point) => {
  const repo = fixture({ [name]: "original" });
  writeFileSync(join(repo, "revision"), "revision");
  const hook = moveBarrier(`
    if (capture) rename("revision", source);
    if (restore && ${point === "second save"}) fs.writeFileSync(source, "later", { flag: "wx" });
  `, `
    if (capture && ${point === "capture"}) process.exit(86);
    if (restore && ${point === "restore"}) process.exit(86);
  `) + (point === "conflict" ? progressBarrier('move.state === "conflict"', "process.exit(86);") : "");
  const result = apply(repo, hook);
  if (point === "second save") expect(result.stderr).toContain("EEXIST");
  else expect(result.status, result.stderr).toBe(86);
  expect(existsSync(join(repo, "revision"))).toBe(false);
  const intent = intentOf(repo);
  const slot = intent.moves[0].recovery;
  const expected = { [target]: "original", [point === "restore" ? source : slot]: "revision" };
  if (point === "second save") expected[source] = "later";
  retryConflict(repo, intent, expected);
});

test("an occupied recovery slot keeps its contents and both public links", () => {
  const repo = fixture({ [name]: "original" });
  const result = apply(repo, progressBarrier('move.state === "moving"',
    'fs.writeFileSync(move.recovery, "occupied", { flag: "wx" });'));
  expect(result.stderr).toContain("EEXIST");
  const intent = intentOf(repo);
  retryConflict(repo, intent, { [target]: "original", [source]: "original", [intent.moves[0].recovery]: "occupied" });
});

test("a source recreated during verification blocks retirement and publication", () => {
  const repo = fixture({ [name]: "original" });
  const result = apply(repo, progressBarrier('move.state === "verified"',
    'fs.writeFileSync(source, "revision", { flag: "wx" });'));
  expect(result.stderr).toContain("capture changed");
  const intent = intentOf(repo);
  retryConflict(repo, intent, { [target]: "original", [source]: "revision", [intent.moves[0].recovery]: "original" });
});

test.each(["handoff", "inventory"])("a changed %s stops replay of an interrupted publication", (change) => {
  const repo = fixture({ [name]: "original" });
  const crash = apply(repo, moveBarrier("", "if (handoff) process.exit(86);"));
  expect(crash.status, crash.stderr).toBe(86);
  const intent = intentOf(repo);
  if (change === "handoff") {
    const handoff = read(intent.handoffFile);
    handoff.moves = [];
    writeFileSync(intent.handoffFile, JSON.stringify(handoff));
  } else {
    writeFileSync(join(repo, target), "modified"); // same byte count
  }
  const before = readFileSync(intent.handoffFile, "utf8");
  for (let i = 0; i < 2; i++) {
    const result = apply(repo);
    expect(result.status).not.toBe(0);
    expect(result.stderr).toContain("changed handoff or inventory");
    expect(result.stdout).toBe("");
    expect(entries(repo, "handoff")).toHaveLength(1);
    expect(entries(repo, "complete")).toEqual([]);
    expect(read(intent.progressFile).complete).toBe(false);
    expect(readFileSync(intent.handoffFile, "utf8")).toBe(before);
  }
});

test.each(["progress", "private capture"])("an orphaned %s stops a new batch", (left) => {
  const repo = fixture({ [name]: "original" });
  const crash = apply(repo, moveBarrier("", "if (capture) process.exit(86);"));
  expect(crash.status, crash.stderr).toBe(86);
  const intent = intentOf(repo);
  renameSync(intent.planFile, join(repo, "displaced-plan"));
  if (left === "private capture") renameSync(intent.progressFile, join(repo, "displaced-progress"));
  const fresh = join(repo, "docs.local/2026-02-01-new.md");
  writeFileSync(fresh, "next");
  const result = apply(repo);
  expect(result.status).not.toBe(0);
  expect(result.stderr).toContain("rollup recovery conflict");
  expect(readFileSync(fresh, "utf8")).toBe("next");
  expect(readFileSync(join(repo, intent.moves[0].recovery), "utf8")).toBe("original");
  expect(entries(repo, "handoff")).toEqual([]);
  expect(entries(repo, "complete")).toEqual([]);
});

test("an editor save during the publication checkpoint stops the handoff", () => {
  const repo = fixture({ [name]: "original" });
  const result = apply(repo, progressBarrier('progress.handoffHash && !fs.existsSync(source)',
    'fs.writeFileSync(source, "revision", { flag: "wx" });'));
  expect(readFileSync(join(repo, source), "utf8")).toBe("revision");
  expect(result.status).not.toBe(0);
  retryConflict(repo, intentOf(repo), { [source]: "revision", [target]: "original" });
});

test("a redirected month parent cannot receive a file link", () => {
  const repo = fixture({ [name]: "original" });
  const result = apply(repo, progressBarrier('move.state === "moving"', `
    rename("docs.local/2026-01", "old-month");
    fs.mkdirSync("neighbor");
    fs.symlinkSync("../neighbor", "docs.local/2026-01");
  `));
  expect(result.status).not.toBe(0);
  expect(readdirSync(join(repo, "neighbor"))).toEqual([]);
  expect(readFileSync(join(repo, source), "utf8")).toBe("original");
  expect(entries(repo, "handoff")).toEqual([]);
});

test("a changed inventory after final progress leaves the interrupted run incomplete", () => {
  const repo = fixture({ [name]: "original" });
  const crash = apply(repo, progressBarrier("progress.complete", "process.exit(86);"));
  expect(crash.status, crash.stderr).toBe(86);
  const intent = intentOf(repo);
  writeFileSync(join(repo, target), "modified");
  const retry = apply(repo);
  expect(retry.status).not.toBe(0);
  expect(retry.stderr).toContain("changed handoff or inventory");
  expect(read(intent.progressFile).complete).toBe(false);
  expect(entries(repo, "complete")).toEqual([]);
});

test("cross-device capture failure keeps both links and never falls back", () => {
  const repo = fixture({ [name]: "original" });
  const result = apply(repo, moveBarrier('if (capture) return { status: 1, stderr: "EXDEV" };', ""));
  expect(result.stderr).toContain("EXDEV");
  retryConflict(repo, intentOf(repo), { [source]: "original", [target]: "original" });
});

test("a legacy destination without capture evidence remains unresolved", () => {
  const repo = fixture({ [name]: "original" });
  const crash = apply(repo, moveBarrier("if (capture) process.exit(86);", ""));
  expect(crash.status, crash.stderr).toBe(86);
  const intent = intentOf(repo);
  const progress = read(intent.progressFile);
  const move = { from: source, to: target, identity: intent.moves[0].identity };
  delete intent.moveVersion;
  delete intent.recoveryIdentity;
  intent.moves = [move];
  progress.moves = [{ ...move, state: "moving", locations: [source, target] }];
  writeFileSync(intent.planFile, JSON.stringify(intent));
  writeFileSync(intent.progressFile, JSON.stringify(progress));
  renameSync(join(repo, source), join(repo, "unconfirmed"));
  retryConflict(repo, intent, { [target]: "original" });
});

test("a completion marker without its handoff cannot hide an unfinished capture", () => {
  const repo = fixture({ [name]: "original" });
  const crash = apply(repo, moveBarrier("if (capture) process.exit(86);", ""));
  expect(crash.status, crash.stderr).toBe(86);
  const intent = intentOf(repo);
  renameSync(join(repo, source), join(repo, "unconfirmed"));
  writeFileSync(intent.planFile.replace("/rollup-plan-", "/rollup-complete-"),
    JSON.stringify({ handoffFile: intent.handoffFile }));
  const fresh = join(repo, "docs.local/2026-02-01-new.md");
  writeFileSync(fresh, "next");
  const result = apply(repo);
  expect(result.status).not.toBe(0);
  expect(result.stderr).toContain(intent.progressFile);
  expect(readFileSync(fresh, "utf8")).toBe("next");
  expect(entries(repo, "handoff")).toEqual([]);
});

test.each(["intent", "progress"])("a changed %s record cannot authorize publication", (which) => {
  const repo = fixture({ [name]: "original" });
  const result = apply(repo, progressBarrier('progress.handoffHash && !fs.existsSync("displaced")', `
    const path = ${which === "progress" ? "to" : "progress.planFile"};
    rename(path, "displaced");
    fs.writeFileSync(path, "{}");
  `));
  expect(existsSync(join(repo, "displaced"))).toBe(true);
  expect(result.status).not.toBe(0);
  expect(result.stderr).toContain("rollup recovery conflict");
  expect(readFileSync(join(repo, target), "utf8")).toBe("original");
  expect(entries(repo, "handoff")).toEqual([]);
  expect(entries(repo, "complete")).toEqual([]);
});
