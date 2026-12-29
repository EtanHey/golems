import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { chmodSync, existsSync, lstatSync, readdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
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
function apply(repo, hook = "", path = nodePath, now = NOW) {
  const args = [ROLLUP, "--repo", repo, "--keep-months", "2", "--now", now, "--apply", "--json"];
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
  expect(second.stderr.trim()).toMatch(/^Another rollup is running\. Wait .*retry --apply\.$/);
  expect(second.stderr).not.toContain("Python");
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

test.each(["capture", "verification"])("a crash after %s finishes exactly one handoff", (point) => {
  const repo = fixture({ [name]: "original" });
  const barrier = point === "capture" ? moveBarrier("", "if (capture) process.exit(86);")
    : progressBarrier('move.state === "verified"', "process.exit(86);");
  const crash = apply(repo, barrier);
  expect(crash.status, crash.stderr).toBe(86);
  const intent = intentOf(repo);
  const slot = intent.moves[0].recovery;
  const before = read(intent.progressFile);
  expect(before.moves[0].state).toBe({ capture: "moving", verification: "verified" }[point]);
  expect(before.complete).toBe(false);
  expect(entries(repo, "complete")).toEqual([]);
  expect(existsSync(join(repo, source))).toBe(false);
  expect(readFileSync(join(repo, target), "utf8")).toBe("original");
  expect(before.moves[0].locations).toContain(slot);
  expect(readFileSync(join(repo, slot), "utf8")).toBe("original");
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

function interruptedLink() {
  const repo = fixture({ [name]: "original" });
  const crash = apply(repo, moveBarrier('if (capture) process.exit(86);', ""));
  expect(crash.status, crash.stderr).toBe(86);
  const intent = intentOf(repo);
  expect(read(intent.progressFile).moves[0].locations).toEqual([source, target, intent.moves[0].recovery]);
  for (const path of [source, target]) {
    const stat = lstatSync(join(repo, path), { bigint: true });
    expect(stat.dev + ":" + stat.ino).toBe(intent.moves[0].identity);
    expect(readFileSync(join(repo, path), "utf8")).toBe("original");
  }
  return { repo, intent };
}

test("an interruption with both recorded links resumes capture", () => {
  const { repo, intent } = interruptedLink();
  const retry = apply(repo);
  expect(retry.status, retry.stderr).toBe(0);
  expect(existsSync(join(repo, source))).toBe(false);
  expect(existsSync(join(repo, intent.moves[0].recovery))).toBe(false);
  expect(readFileSync(join(repo, target), "utf8")).toBe("original");
  expect(read(intent.progressFile)).toMatchObject({ complete: true, moves: [{ state: "moved", captureVerified: true }] });
  expect(entries(repo, "handoff")).toHaveLength(1);
});

test("an interruption with the destination only cannot prove capture", () => {
  const { repo, intent } = interruptedLink();
  renameSync(join(repo, source), join(repo, "unconfirmed"));
  retryConflict(repo, intent, { [target]: "original" });
});

test("an editor save between linking and recovery keeps both versions", () => {
  const { repo, intent } = interruptedLink();
  writeFileSync(join(repo, "revision"), "revision");
  renameSync(join(repo, "revision"), join(repo, source));
  retryConflict(repo, intent, { [source]: "revision", [target]: "original" });
});

test("interrupted links stay in place while the month is held", () => {
  const { repo, intent } = interruptedLink();
  const hold = join(repo, "docs.local/2026-01/credentials.json");
  writeFileSync(hold, "fixture");
  const result = apply(repo);
  expect(result.status).toBe(1);
  expect(result.stderr).toContain("dry run");
  expect(read(intent.progressFile).moves[0].state).toBe("moving");
  expect(readFileSync(join(repo, source), "utf8")).toBe("original");
  expect(readFileSync(join(repo, target), "utf8")).toBe("original");
  expect(entries(repo, "handoff")).toEqual([]);
  renameSync(hold, join(repo, "aside"));
  expect(apply(repo).status).toBe(0);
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

test("cross-device capture failure keeps both links and never falls back", () => {
  const repo = fixture({ [name]: "original" });
  for (let attempt = 0; attempt < 2; attempt++) {
    const result = apply(repo, moveBarrier('if (capture) return { status: 1, stderr: "EXDEV" };', ""));
    expect(result.status).toBe(1);
    expect(result.stderr).toContain("EXDEV");
    expect(readFileSync(join(repo, source), "utf8")).toBe("original");
    expect(readFileSync(join(repo, target), "utf8")).toBe("original");
    expect(entries(repo, "handoff")).toEqual([]);
  }
  const retry = apply(repo);
  expect(retry.status, retry.stderr).toBe(0);
  expect(readFileSync(join(repo, target), "utf8")).toBe("original");
  expect(existsSync(join(repo, source))).toBe(false);
});

test.each([true, false])("a legacy destination must match the recorded file (same=%s)", (same) => {
  const repo = fixture({ [name]: "original" });
  const crash = apply(repo, moveBarrier("if (capture) process.exit(86);", ""));
  expect(crash.status, crash.stderr).toBe(86);
  const intent = intentOf(repo);
  const progress = read(intent.progressFile);
  const move = { from: source, to: target, identity: intent.moves[0].identity };
  delete intent.moveVersion;
  intent.moves = [move];
  progress.moves = [{ ...move, state: "moving", locations: [source, target] }];
  writeFileSync(intent.planFile, JSON.stringify(intent));
  writeFileSync(intent.progressFile, JSON.stringify(progress));
  renameSync(join(repo, source), join(repo, "aside"));
  if (!same) {
    renameSync(join(repo, target), join(repo, "original"));
    writeFileSync(join(repo, target), "replacement");
    return retryConflict(repo, intent, { [target]: "replacement" });
  }
  const result = apply(repo);
  expect(result.status, result.stderr).toBe(0);
  expect(read(intent.progressFile)).toMatchObject({ complete: true, moves: [{ state: "moved" }] });
  expect(readFileSync(join(repo, target), "utf8")).toBe("original");
});

test.each(["read-only month", "hard-link refusal"])("an unchanged failure retries after %s", (cause) => {
  const later = "2026-06-10-new.md";
  const repo = fixture({ [name]: "original", "2026-01/other.md": "existing", [later]: "new" });
  const month = join(repo, "docs.local/2026-01");
  const readonly = cause === "read-only month";
  if (readonly) chmodSync(month, 0o555);
  const stopped = apply(repo, readonly ? "" : `
    child.spawnSync = (exe, argv, options) => argv.at(-3) === "link-exclusive"
      ? { status: 1, stderr: "EOPNOTSUPP" } : spawn(exe, argv, options);
  `);
  chmodSync(month, 0o755);
  expect(stopped.status).not.toBe(0);
  expect(stopped.stderr).toMatch(readonly ? /EACCES|EPERM/ : /EOPNOTSUPP/);
  expect(readFileSync(join(repo, source), "utf8")).toBe("original");
  expect(existsSync(join(repo, target))).toBe(false);
  expect(entries(repo, "handoff")).toEqual([]);
  const intent = intentOf(repo);
  const before = read(intent.progressFile);
  const retry = apply(repo);
  const next = apply(repo, "", nodePath, "2026-07-15");
  expect([retry.status, next.status], retry.stderr + next.stderr).toEqual([0, 0]);
  expect(before.moves[0].state).not.toBe("conflict");
  expect(read(intent.progressFile).complete).toBe(true);
  expect(readFileSync(join(repo, target), "utf8")).toBe("original");
  expect(readFileSync(join(month, "other.md"), "utf8")).toBe("existing");
  expect(readFileSync(join(repo, "docs.local/2026-06", later), "utf8")).toBe("new");
});

test("a conflict names every version and the records to set aside before retrying", () => {
  const repo = fixture({ [name]: "original" });
  writeFileSync(join(repo, "revision"), "revision");
  const result = apply(repo, moveBarrier(`
    if (capture) rename("revision", source);
    if (restore) fs.writeFileSync(source, "later", { flag: "wx" });
  `, ""));
  expect(result.status).toBe(1);
  const intent = intentOf(repo);
  const versions = { [source]: "later", [target]: "original", [intent.moves[0].recovery]: "revision" };
  const records = [intent.planFile, intent.progressFile];
  expect(result.stderr.trim()).not.toContain("\n");
  for (const path of [...Object.keys(versions), ...records]) expect(result.stderr).toContain(path);
  expect(result.stderr).toMatch(/move each version.*outside docs\.local.*retry --apply/i);
  for (const [path, version] of Object.entries(versions)) {
    renameSync(join(repo, path), join(repo, version));
  }
  for (const [i, path] of records.entries()) renameSync(path, join(repo, "record-" + i));
  writeFileSync(join(repo, source), readFileSync(join(repo, "later")));
  const retry = apply(repo);
  expect(retry.status, retry.stderr).toBe(0);
  expect(readFileSync(join(repo, target), "utf8")).toBe("later");
  for (const version of Object.values(versions)) expect(readFileSync(join(repo, version), "utf8")).toBe(version);
});
