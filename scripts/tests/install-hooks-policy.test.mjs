import { Database } from "bun:sqlite";
import { afterEach, expect, setDefaultTimeout, test } from "bun:test";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { chmodSync, cpSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, statSync, symlinkSync, writeFileSync, renameSync } from "node:fs";
import path from "node:path";
import { MIN_HOOK_PYTHON, REPAIR_REASON, failClosedCommand, pathPython, resolveHookPython } from "../hooks/install-hooks.mjs";
import {
  here, installer, wrapper, realManifest, sourceRoot, copyInstallerSupport, dirs, git, UNRELATED, EXTERNAL, manifestFor, addWrappedStopHook, hookPython, withCodex, fakePython, fixture, run, live, bakFiles, fixtureEnv, guardedFixture, addPinGate, FINGERPRINT
} from "./install-hooks-fixtures.mjs";

// Every test builds a git fixture and spawns node; a cold CI runner needs headroom.
setDefaultTimeout(30_000);
afterEach(() => dirs.splice(0).forEach((d) => rmSync(d, { recursive: true, force: true })));

function pinnedManifestFixture() {
  const fx = fixture();
  const directory = path.join(fx.root, 'invoking-checkout/scripts/hooks');
  mkdirSync(directory, { recursive: true });
  copyInstallerSupport(path.resolve(directory, '../..'));
  cpSync(installer, path.join(directory, 'install-hooks.mjs'));
  const linker = path.resolve(directory, '../../skills/golem-powers/golem-install/scripts');
  mkdirSync(linker, { recursive: true });
  for (const file of ['repoint-skills.mjs', 'vendor-skills.mjs']) {
    cpSync(path.join(sourceRoot, 'skills/golem-powers/golem-install/scripts', file), path.join(linker, file));
  }
  cpSync(path.join(path.dirname(installer), 'machine-host.mjs'), path.join(directory, 'machine-host.mjs'));
  cpSync(path.join(path.dirname(installer), 'hook-paths.mjs'), path.join(directory, 'hook-paths.mjs'));
  cpSync(path.join(path.dirname(installer), 'fleet-jobs.mjs'), path.join(directory, 'fleet-jobs.mjs'));
  cpSync(path.join(path.dirname(installer), 'firecrawl-services.mjs'), path.join(directory, 'firecrawl-services.mjs'));
  cpSync(path.join(path.dirname(installer), "hook-interpreters.mjs"), path.join(directory, "hook-interpreters.mjs"));
  cpSync(path.join(path.dirname(installer), "command-guards.mjs"), path.join(directory, "command-guards.mjs"));
  mkdirSync(path.join(directory, '../repogolem'), { recursive: true });
  cpSync(path.join(here, '../repogolem/worktree-disk-floor.py'), path.join(directory, '../repogolem/worktree-disk-floor.py'));
  cpSync(path.join(here, '../hooks/codex-hooks-install.mjs'), path.join(directory, 'codex-hooks-install.mjs'));
  cpSync(wrapper, path.join(directory, 'fail-open.py'));
  cpSync(path.join(here, '../hooks/private-regression-gate.py'), path.join(directory, 'private-regression-gate.py'));
  cpSync(path.join(here, '../hooks/heavy-suite.py'), path.join(directory, 'heavy-suite.py'));
  cpSync(path.join(here, '../hooks/heavy_queue.py'), path.join(directory, 'heavy_queue.py'));
  cpSync(path.join(here, '../hooks/proc_identity.py'), path.join(directory, 'proc_identity.py'));
  writeFileSync(path.join(directory, 'manifest.json'), JSON.stringify(manifestFor()));
  fx.defaultInstaller = path.join(directory, 'install-hooks.mjs');
  fx.pinnedManifest = path.join(fx.repo, 'scripts/hooks/manifest.json');
  mkdirSync(path.dirname(fx.pinnedManifest), { recursive: true });
  return fx;
}
function commitManifest(fx, timeout = 15, matcher = 'Write') {
  const manifest = manifestFor();
  Object.assign(manifest.hosts.mbp[0], { timeout, matcher });
  writeFileSync(fx.pinnedManifest, JSON.stringify(manifest));
  git(fx.repo, 'add', '.'); git(fx.repo, 'commit', '-qm', 'manifest revision');
  git(fx.repo, 'push', '-q', 'origin', 'HEAD:master');
  return git(fx.repo, 'rev-parse', 'HEAD');
}
function runDefault(fx, ...args) {
  const r = spawnSync('node', [fx.defaultInstaller, '--repo', fx.repo, '--host', 'mbp', ...args],
    { env: fixtureEnv(fx), encoding: 'utf8' });
  return { status: r.status, out: r.stdout + r.stderr };
}
test("tdd-guard retirement: selected manifest removes stale PreToolUse wiring on update and reapply", () => {
  const fx = pinnedManifestFixture();
  const manifest = manifestFor();
  manifest.hosts.mbp.push({ id: "tdd-guard", kind: "golems", event: "PreToolUse", matcher: "Write|Edit",
    link: "tdd-guard", source: "skills/golem-powers/tdd-guard", match: "tdd-guard.py", timeout: 3,
    command: "{python} -I -B {hooks}/golems-fail-open.py {hooks}/tdd-guard/hooks/tdd-guard.py" });
  const source = path.join(fx.repo, "skills/golem-powers/tdd-guard/hooks");
  mkdirSync(source, { recursive: true });
  writeFileSync(path.join(source, "tdd-guard.py"), "print('{}')\n");
  writeFileSync(fx.pinnedManifest, JSON.stringify(manifest));
  git(fx.repo, "add", "."); git(fx.repo, "commit", "-qm", "old hook manifest");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  expect(runDefault(fx, "--apply").status).toBe(0);
  const before = readFileSync(fx.settingsPath, "utf8");
  const stale = JSON.parse(before).hooks.PreToolUse.find((g) => g.matcher === "Write|Edit");
  expect(stale.hooks[0].command).toContain("tdd-guard.py");
  git(fx.repo, "rm", "-r", "skills/golem-powers/tdd-guard");
  commitManifest(fx);
  const dry = runDefault(fx, "--update");
  expect(dry.out).toContain("would remove retired registration: tdd-guard/hooks/tdd-guard.py (PreToolUse)");
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
  const update = runDefault(fx, "--update", "--apply");
  expect(update.status).toBe(0);
  expect(update.out).toContain("removing retired registration: tdd-guard/hooks/tdd-guard.py (PreToolUse)");
  const link = path.join(fx.home, ".claude/hooks/tdd-guard");
  expect(linkExists(link)).toBe(false);
  expect(bakFiles(fx).some((f) => readFileSync(path.join(fx.home, ".claude", f), "utf8") === before)).toBe(true);
  const settings = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  expect(settings.hooks.SessionStart).toEqual([{ hooks: [EXTERNAL] }]);
  settings.hooks.PreToolUse.push(stale);
  writeFileSync(fx.settingsPath, `${JSON.stringify(settings, null, 2)}\n`);
  const status = runDefault(fx, "--status");
  expect(status.status).toBe(1);
  expect(status.out).toContain("retired-registered: tdd-guard/hooks/tdd-guard.py (PreToolUse)");
  expect(runDefault(fx, "--apply").status).toBe(0);
  const clean = readFileSync(fx.settingsPath, "utf8");
  expect(clean).not.toContain("/tdd-guard/hooks/tdd-guard.py");
  expect(runDefault(fx, "--apply").status).toBe(0);
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(clean);
  expect(runDefault(fx, "--status").status).toBe(0);
});
test('default manifest comes from the selected pin despite an older invoking checkout', () => {
  const fx = pinnedManifestFixture(); const first = commitManifest(fx);
  expect(runDefault(fx, '--apply').status).toBe(0);
  let settings = JSON.parse(readFileSync(fx.settingsPath, 'utf8'));
  expect(settings.hooks.PreToolUse[0].matcher).toBe('Write');
  expect(settings.hooks.PreToolUse[0].hooks[0].timeout).toBe(15);
  commitManifest(fx, 25, 'Read');
  expect(runDefault(fx, '--apply').status).toBe(0);
  expect(git(live(fx), 'rev-parse', 'HEAD')).toBe(first);
  settings = JSON.parse(readFileSync(fx.settingsPath, 'utf8'));
  expect(settings.hooks.PreToolUse[0].hooks[0].timeout).toBe(15);
  expect(runDefault(fx, '--apply', '--update').status).toBe(0);
  settings = JSON.parse(readFileSync(fx.settingsPath, 'utf8'));
  expect(settings.hooks.PreToolUse[0].matcher).toBe('Read');
  expect(settings.hooks.PreToolUse[0].hooks[0].timeout).toBe(25);
});
test('update dry-run uses the future pinned manifest without moving the worktree or settings', () => {
  const fx = pinnedManifestFixture(); const first = commitManifest(fx, 5, 'Bash');
  expect(runDefault(fx, '--apply').status).toBe(0);
  const before = readFileSync(fx.settingsPath, 'utf8'); commitManifest(fx, 25);
  const result = runDefault(fx, '--dry-run', '--update');
  expect(result.status).toBe(0); expect(result.out).toContain('settings.json: would change');
  expect(git(live(fx), 'rev-parse', 'HEAD')).toBe(first);
  expect(readFileSync(fx.settingsPath, 'utf8')).toBe(before);
});
test('invalid selected manifest refuses before creating hooks-live or settings backups', () => {
  const fx = pinnedManifestFixture(); commitManifest(fx, 1000);
  const before = readFileSync(fx.settingsPath, 'utf8');
  const result = runDefault(fx, '--apply');
  expect(result.status).not.toBe(0); expect(result.out).toContain('timeout must be an integer');
  expect(existsSync(live(fx))).toBe(false);
  expect(readFileSync(fx.settingsPath, 'utf8')).toBe(before); expect(bakFiles(fx)).toHaveLength(0);
});
test('status reads the pinned manifest and detects managed registration drift at SHA drift zero', () => {
  const fx = pinnedManifestFixture(); commitManifest(fx, 5, 'Bash');
  expect(runDefault(fx, '--apply').status).toBe(0);
  const baseline = readFileSync(fx.settingsPath, 'utf8');
  // A broken invoking manifest must not affect the pinned status contract.
  writeFileSync(path.join(path.dirname(fx.defaultInstaller), 'manifest.json'), 'not JSON');
  expect(runDefault(fx, '--status').status).toBe(0);
  for (const change of [
    (s) => { s.hooks.PreToolUse[0].hooks[0].timeout = 10; },
    (s) => { s.hooks.PreToolUse[0].matcher = 'Write'; },
    (s) => { s.hooks.PreToolUse[0].hooks[0].command += ' --changed'; },
    (s) => { s.hooks.PreToolUse[0].hooks[0].async = true; },
    (s) => { s.hooks.Stop = [{ hooks: [structuredClone(s.hooks.PreToolUse[0].hooks[0])] }]; },
  ]) {
    const settings = JSON.parse(baseline); change(settings);
    const changed = JSON.stringify(settings, null, 2) + '\n'; writeFileSync(fx.settingsPath, changed);
    const result = runDefault(fx, '--status');
    expect(result.out).toContain('drift=0'); expect(result.out).toContain('demo-gate drifted');
    expect(result.status).not.toBe(0); expect(readFileSync(fx.settingsPath, 'utf8')).toBe(changed);
  }
});

test('explicit update SHA selects its manifest rather than the newer branch manifest', () => {
  const fx = pinnedManifestFixture(); const first = commitManifest(fx, 15);
  commitManifest(fx, 25, 'Read');
  expect(runDefault(fx, '--apply', '--update', first).status).toBe(0);
  expect(git(live(fx), 'rev-parse', 'HEAD')).toBe(first);
  expect(JSON.parse(readFileSync(fx.settingsPath, 'utf8')).hooks.PreToolUse[0].hooks[0].timeout).toBe(15);
});
test('missing pinned manifest refuses invoking checkout fallback without writes', () => {
  const fx = pinnedManifestFixture(); const before = readFileSync(fx.settingsPath, 'utf8');
  const result = runDefault(fx, '--apply');
  expect(result.status).not.toBe(0); expect(result.out).toContain('pinned manifest missing');
  expect(existsSync(live(fx))).toBe(false);
  expect(readFileSync(fx.settingsPath, 'utf8')).toBe(before);
});
test('invalid update manifest refuses before moving an existing pin', () => {
  const fx = pinnedManifestFixture(); const first = commitManifest(fx);
  expect(runDefault(fx, '--apply').status).toBe(0);
  const before = readFileSync(fx.settingsPath, 'utf8'); const backups = bakFiles(fx);
  commitManifest(fx, 1000);
  expect(runDefault(fx, '--apply', '--update').status).not.toBe(0);
  expect(git(live(fx), 'rev-parse', 'HEAD')).toBe(first);
  expect(readFileSync(fx.settingsPath, 'utf8')).toBe(before); expect(bakFiles(fx)).toEqual(backups);
});


test('--status reports installed heavy-suite availability without changing settings or the pin', () => {
  const fx = fixture();
  expect(run(fx, '--status').out).toContain('heavy-suite missing (suites run unqueued)');
  // The helper is tracked at the pinned sha: an untracked file in hooks-live is tampering.
  mkdirSync(path.join(fx.repo, 'scripts/hooks'), { recursive: true });
  writeFileSync(path.join(fx.repo, 'scripts/hooks/heavy-suite.py'), 'fixture');
  git(fx.repo, 'add', '-A'); git(fx.repo, 'commit', '-qm', 'helper'); git(fx.repo, 'push', '-q', 'origin', 'HEAD:master');
  expect(run(fx, '--apply').status).toBe(0);
  const sha = git(live(fx), 'rev-parse', 'HEAD');
  const settings = readFileSync(fx.settingsPath, 'utf8');
  const helper = path.join(live(fx), 'scripts/hooks/heavy-suite.py');
  const result = run(fx, '--status');
  expect(result.status).toBe(0);
  expect(result.out).toContain(`heavy-suite available ${helper}`);
  expect(git(live(fx), 'rev-parse', 'HEAD')).toBe(sha);
  expect(readFileSync(fx.settingsPath, 'utf8')).toBe(settings);
  rmSync(helper);
  expect(run(fx, '--status').out).toContain('heavy-suite missing (suites run unqueued)');
});

for (const mode of ["keep", "same-sha"]) {
  for (const drift of ["tracked", "untracked", "ignored", "assume-unchanged", "skip-worktree"]) {
    test(`live integrity refuses ${drift} on ${mode} without host writes`, () => {
      const fx = guardedFixture({ privateSuite: "present" });
      expect(run(fx, "--apply").status).toBe(0);
      const sha = git(live(fx), "rev-parse", "HEAD");
      const source = "scripts/hooks/codex-policy-hook.py";
      if (drift === "untracked") writeFileSync(path.join(live(fx), "scripts/hooks/local.py"), "# local\n");
      else if (drift === "ignored") {
        const exclude = path.resolve(live(fx), git(live(fx), "rev-parse", "--git-path", "info/exclude"));
        mkdirSync(path.dirname(exclude), { recursive: true });
        writeFileSync(exclude, "scripts/hooks/local.py\n");
        writeFileSync(path.join(live(fx), "scripts/hooks/local.py"), "# local\n");
      }
      else {
        if (drift !== "tracked") git(live(fx), "update-index", `--${drift}`, source);
        writeFileSync(path.join(live(fx), source), "# changed live adapter\n");
      }
      const settings = readFileSync(fx.settingsPath), backups = bakFiles(fx);
      const args = mode === "keep" ? ["--apply"] : ["--update", sha, "--apply"];
      const result = run(fx, ...args);
      expect(result.status).not.toBe(0);
      expect(result.out).toContain("live source is dirty");
      expect(readFileSync(fx.settingsPath)).toEqual(settings);
      expect(bakFiles(fx)).toEqual(backups);
      expect(git(live(fx), "rev-parse", "HEAD")).toBe(sha);
    });
  }
}
for (const removed of ["absent", "renamed"]) {
  test(`mbp requires private suites when ${removed}`, () => {
    const fx = guardedFixture({ privateSuite: removed === "renamed" ? "present" : "absent" });
    if (removed === "renamed") renameSync(path.join(fx.repo, "docs.local/private-guard-suites"), path.join(fx.repo, "docs.local/renamed-suites"));
    const before = readFileSync(fx.settingsPath);
    const result = run(fx, "--apply");
    expect(result.status).not.toBe(0);
    expect(result.out).toContain("required private suites unavailable");
    expect(existsSync(live(fx))).toBe(false);
    expect(readFileSync(fx.settingsPath)).toEqual(before);
    expect(bakFiles(fx)).toHaveLength(0);
  });
}

for (const mode of ["keep", "same-sha", "new-sha", "gate-refused"]) {
  test(`derived bytecode is purged before and after concurrent gate write on ${mode}`, () => {
    const fx = guardedFixture({ privateSuite: "present" });
    expect(run(fx, "--apply").status).toBe(0);
    const hook = path.join(live(fx), "skills/golem-powers/demo-gate/hooks/demo-gate.py");
    const cache = path.join(path.dirname(hook), "__pycache__");
    const compile = spawnSync("python3", ["-c", "import py_compile,sys; py_compile.compile(sys.argv[1])", hook]);
    expect(compile.status).toBe(0); expect(existsSync(cache)).toBe(true);
    const testFile = path.join(fx.repo, "scripts/tests/test_codex_policy_hook.py");
    writeFileSync(testFile, `import os, py_compile\nfrom pathlib import Path\ndef test_concurrent_cache():\n    live=Path(os.environ['HOME']).parent/'golems/.worktrees/hooks-live'\n    cache=live/'skills/golem-powers/demo-gate/hooks/__pycache__'\n    assert not cache.exists(), 'pre-gate purge missing'\n    py_compile.compile(str(live/'skills/golem-powers/demo-gate/hooks/demo-gate.py'), doraise=True)\n    assert cache.exists()\n`);
    git(fx.repo, "add", testFile); git(fx.repo, "commit", "-qm", "gate cache writer");
    const next = git(fx.repo, "rev-parse", "HEAD");
    // Keep and same-sha still exercise a concurrent write through the private stage.
    const privateRoot = path.join(fx.repo, "docs.local/private-guard-suites");
    const file = path.join(privateRoot, "test_cache.py");
    writeFileSync(file, readFileSync(testFile));
    const m = JSON.parse(readFileSync(path.join(privateRoot, "manifest.json")));
    m.fixtures.push({path:file,sha256:createHash("sha256").update(readFileSync(file)).digest("hex")}); m.expectedCases++;
    writeFileSync(path.join(privateRoot, "manifest.json"), JSON.stringify(m));
    // Only one stage writes: the private stage for keep/same, public stage for new.
    if (mode === "new-sha") { m.fixtures.pop(); m.expectedCases--; writeFileSync(path.join(privateRoot, "manifest.json"), JSON.stringify(m)); }
    const current = git(live(fx), "rev-parse", "HEAD");
    const result = run(fx, ...(mode === "keep" ? [] : ["--update", mode === "same-sha" ? current : next]), "--apply");
    if (mode === "gate-refused") expect(result.status).not.toBe(0);
    else expect(result.status).toBe(0);
    expect(existsSync(cache)).toBe(false);
    expect(git(live(fx), "rev-parse", "HEAD")).toBe(mode === "new-sha" ? next : current);
  });
}
test("machine identity refuses m1 flag on mbp even with absent private suites", () => {
  const fx = guardedFixture(); fx.host = "m1"; fx.machine = "MacBook-Pro";
  const m = manifestFor(); m.hosts.m1 = structuredClone(m.hosts.mbp); writeFileSync(fx.manifest, JSON.stringify(m));
  const before = readFileSync(fx.settingsPath); const result = run(fx, "--apply");
  expect(result.status).not.toBe(0); expect(result.out).toContain("machine identity");
  expect(existsSync(live(fx))).toBe(false); expect(readFileSync(fx.settingsPath)).toEqual(before);
});
test("machine identity ignores an environment host override and refuses unknown machines", () => {
  const fx = guardedFixture({ privateSuite: "present" }); fx.machine = "unknown-machine"; fx.env = { REPOGOLEM_HOST: "MacBook-Pro" };
  const result = run(fx, "--apply"); expect(result.status).not.toBe(0); expect(result.out).toContain("machine identity");
  expect(existsSync(live(fx))).toBe(false); expect(bakFiles(fx)).toHaveLength(0);
});
for (const mode of ["keep", "same-sha"]) {
  test(`live integrity rejects dirt despite inherited Git environment on ${mode}`, () => {
    const fx = guardedFixture({ privateSuite: "present" }); expect(run(fx, "--apply").status).toBe(0);
    const sha = git(live(fx), "rev-parse", "HEAD"); const source = "scripts/hooks/codex-policy-hook.py";
    const clean = path.join(fx.root, "clean"); git(fx.root, "clone", "-q", fx.repo, clean);
    writeFileSync(path.join(live(fx), source), "# dirty live\n");
    fx.env = { GIT_WORK_TREE: clean };
    const before = readFileSync(fx.settingsPath), backups = bakFiles(fx);
    const result = run(fx, ...(mode === "keep" ? [] : ["--update", sha]), "--apply");
    expect(result.status).not.toBe(0); expect(result.out).toContain("live source is dirty");
    expect(readFileSync(fx.settingsPath)).toEqual(before); expect(bakFiles(fx)).toEqual(backups);
    expect(git(live(fx), "rev-parse", "HEAD")).toBe(sha);
  });
}

test("clean installer ignores inherited Git directory instead of refusing a valid source", () => {
  const fx = guardedFixture({ privateSuite: "present" });
  const foreign = path.join(fx.root, "unrelated.git"); git(fx.root, "init", "-q", "--bare", foreign);
  fx.env = { GIT_DIR: foreign, GIT_INDEX_FILE: path.join(foreign, "index") };
  const result = run(fx, "--apply"); expect(result.status).toBe(0);
  expect(git(live(fx), "rev-parse", "--git-common-dir")).toBe(path.join(fx.repo, ".git"));
});

test("all install and status Git calls scrub inherited Git variables, including pin and tamper checks", () => {
  const fx = fixture(); addPinGate(fx, `${FINGERPRINT} fixture\n`);
  const realGit = spawnSync("sh", ["-c", "command -v git"], { encoding: "utf8" }).stdout.trim();
  const bin = path.join(fx.root, "machine-bin"); mkdirSync(bin, { recursive: true });
  const trace = path.join(fx.root, "git-calls.jsonl");
  writeFileSync(path.join(bin, "git"), "#!/usr/bin/env python3\nimport json, os, sys\n" +
    `with open(${JSON.stringify(trace)}, 'a') as f:\n    f.write(json.dumps({'args':sys.argv[1:],'gitEnv':[k for k in os.environ if k.startswith('GIT_')]})+'\\n')\n` +
    `os.execv(${JSON.stringify(realGit)}, [${JSON.stringify(realGit)}, *sys.argv[1:]])\n`, { mode: 0o755 });
  fx.env = { GIT_GATE_SENTINEL: "synthetic" };
  expect(run(fx, "--apply").status).toBe(0);
  expect(run(fx, "--status").status).toBe(0);
  const calls = readFileSync(trace, "utf8").trim().split("\n").map(JSON.parse);
  for (const command of ["show", "hash-object", "merge-base", "ls-files", "for-each-ref", "unlock"]) {
    expect(calls.some((c) => c.args.includes(command))).toBe(true);
  }
  expect(calls.filter((c) => c.gitEnv.length)).toEqual([]);
});

test("hook commands pin an ABSOLUTE interpreter >= the minimum, never a bare python3; Codex too", () => {
  const fx = fixture();
  withCodex(fx);
  const python = hookPython();
  expect(path.isAbsolute(python)).toBe(true);
  const r = run(fx, "--apply");
  expect(r.status).toBe(0);
  expect(r.out).toContain(`hook python: ${python} (`);
  const commands = Object.values(JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks).flat()
    .flatMap((g) => g.hooks).map((h) => h.command).filter((c) => c.includes("golems-fail-open.py"));
  expect(commands.length).toBeGreaterThan(0);
  for (const c of commands) expect(c.startsWith(`${python} `)).toBe(true);
  const codex = JSON.parse(readFileSync(path.join(fx.home, ".codex/hooks.json"), "utf8")).hooks.PreToolUse
    .flatMap((g) => g.hooks).map((h) => h.command);
  expect(codex.length).toBe(2);
  for (const c of codex) expect(c).toContain(`'${python}' 'codex-policy-hook.py'`);
  // Codex trust stays unreviewed in a fixture, so --status exits nonzero; the pin is still reported.
  expect(run(fx, "--status").out).toContain(`hook-python=${python} (`);
});

test("the resolver prefers candidates in order, skips one below the minimum, and returns null when none qualifies", () => {
  const fx = fixture();
  const old = fakePython(fx, "old", "3.9.6");
  const ok = fakePython(fx, "ok", `${MIN_HOOK_PYTHON[0]}.${MIN_HOOK_PYTHON[1]}.0`);
  const newer = fakePython(fx, "newer", "3.14.7");
  expect(resolveHookPython({ candidates: [old, ok, newer] })).toEqual({ python: ok, version: `${MIN_HOOK_PYTHON.join(".")}.0` });
  expect(resolveHookPython({ candidates: [path.join(fx.root, "absent"), newer] })?.python).toBe(newer);
  expect(resolveHookPython({ candidates: [old], pathPython: old })).toBeNull();
  expect(resolveHookPython({ candidates: ["python3"] })).toBeNull();  // relative is never pinned
  const spaced = path.join(fx.root, "fake python"); mkdirSync(spaced);
  writeFileSync(path.join(spaced, "python3"), readFileSync(newer), { mode: 0o755 });
  expect(resolveHookPython({ candidates: [path.join(spaced, "python3")] })).toBeNull();  // commands are unquoted
});

test("--apply refuses, writing nothing, when the chosen interpreter is below the minimum, missing or relative", () => {
  for (const pick of ["old", "missing", "relative"]) {
    const fx = fixture();
    // With a config.toml the Codex plan runs an interpreter: the refusal must come first.
    withCodex(fx);
    mkdirSync(path.join(fx.home, ".codex"), { recursive: true });
    writeFileSync(path.join(fx.home, ".codex/config.toml"), "model = \"m\"\n");
    const before = readFileSync(fx.settingsPath, "utf8");
    const python = pick === "old" ? fakePython(fx, "old", "3.9.6") : pick === "missing" ? path.join(fx.root, "nope") : "python3";
    const r = run(fx, "--apply", "--python", python);
    expect([pick, r.status]).toEqual([pick, 1]);
    expect(r.out).toContain("no acceptable hook interpreter");
    expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
    expect(existsSync(live(fx))).toBe(false);
    expect(existsSync(path.join(fx.home, ".codex/hooks.json"))).toBe(false);
  }
});

test("--status flags a registered hook command whose interpreter is bare, missing, or below the minimum", () => {
  const fx = fixture();
  expect(run(fx, "--apply").status).toBe(0);
  const python = hookPython();
  const pinned = readFileSync(fx.settingsPath, "utf8");
  for (const [label, swap] of [["bare", "python3"], ["missing", path.join(fx.root, "gone/python3")],
    ["old", fakePython(fx, "old", "3.9.6")]]) {
    writeFileSync(fx.settingsPath, pinned.replaceAll(`"${python} `, `"${swap} `));
    const st = run(fx, "--status");
    expect([label, st.status]).toEqual([label, 1]);
    expect(st.out).toContain(`demo-gate interpreter BAD: ${swap} (`);
  }
  writeFileSync(fx.settingsPath, pinned);
  expect(run(fx, "--status").status).toBe(0);
});

// ---- #488 policy gates fail closed (#598 integrated) + #488-b recovery ----

const closedDeny = { decision: "block", reason: REPAIR_REASON, hookSpecificOutput: {
  hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason: REPAIR_REASON } };
const callHook = (fx, command, input = "{}") => spawnSync("sh", ["-c", command],
  { input, encoding: "utf8", env: { ...fixtureEnv(fx), HOME: fx.home } });

test("policy gates, including thread-group-gate, opt into fail-closed on every host where they run", () => {
  const closed = ["antigravity-brief-gate", "heredoc-guard", "human-confirm-gate", "merge-gate", "pre_tool_use", "secret-read-guard", "thread-group-gate", "tmp-block"];
  for (const entries of Object.values(realManifest.hosts)) {
    expect(entries.filter((e) => e.command?.includes("--fail-closed")).map((e) => e.id).sort()).toEqual(closed);
    for (const id of closed) {
      expect(entries.find((e) => e.id === id).timeout).toBeGreaterThanOrEqual(2);  // watchdog budget = timeout - 1
      expect(entries.find((e) => e.id === id).command).toContain("golems-fail-open.py --fail-closed ");
    }
    expect(entries.find((e) => e.id === "pre_tool_use").source)
      .toBe("skills/golem-powers/git-guardian/hooks/pre_tool_use.py");
  }
});

const groupTool = "mcp__t3_code__t3_thread_group";
const domain = { id: "domain-id", name: "Infrastructure" };

// groupsFile: undefined runs the hook from this checkout with the real standards file;
// a string runs a copy of the hook beside that file content, null beside no file at all.
function groupingFixture(body, { tool = groupTool, caller = "lead", state = true, groupsFile } = {}) {
  const scratch = path.join(sourceRoot, "docs.local");
  mkdirSync(scratch, { recursive: true });
  const root = mkdtempSync(path.join(scratch, "thread-group-test-"));
  dirs.push(root);
  let hookRoot = sourceRoot;
  if (groupsFile !== undefined) {
    hookRoot = path.join(root, "release");
    const hooks = path.join(hookRoot, "skills/golem-powers/thread-group-gate/hooks");
    mkdirSync(hooks, { recursive: true });
    mkdirSync(path.join(hookRoot, "standards"));
    cpSync(path.join(sourceRoot, "skills/golem-powers/thread-group-gate/hooks/thread-group-gate-pretooluse.py"),
      path.join(hooks, "thread-group-gate-pretooluse.py"));
    if (groupsFile !== null) writeFileSync(path.join(hookRoot, "standards/thread-groups.json"), groupsFile);
  }
  const home = path.join(root, "home");
  const userdata = path.join(home, ".t3/userdata");
  mkdirSync(userdata, { recursive: true });
  const db = state ? new Database(path.join(userdata, "statev2.sqlite")) : null;
  try {
    db?.exec(`
      PRAGMA journal_mode = WAL;
      PRAGMA wal_autocheckpoint = 0;
      CREATE TABLE orchestration_v2_projection_threads (
        thread_id TEXT PRIMARY KEY, project_id TEXT, title TEXT, archived_at TEXT, deleted_at TEXT, payload_json TEXT
      );
      CREATE TABLE orchestration_v2_projection_messages (
        message_id TEXT PRIMARY KEY, thread_id TEXT, role TEXT, payload_json TEXT, updated_at TEXT
      );
      CREATE INDEX messages_latest_user_idx ON orchestration_v2_projection_messages(
        thread_id, updated_at DESC, message_id DESC
      ) WHERE role = 'user';
      CREATE TABLE orchestration_v2_projection_runs (
        thread_id TEXT, status TEXT, completed_at TEXT, ordinal INTEGER
      );
      CREATE UNIQUE INDEX runs_thread_ordinal_idx ON orchestration_v2_projection_runs(thread_id, ordinal);
      CREATE INDEX runs_thread_status_idx ON orchestration_v2_projection_runs(thread_id, status);
      CREATE TABLE projection_projects (project_id TEXT PRIMARY KEY, workspace_root TEXT NOT NULL, deleted_at TEXT);
      INSERT INTO projection_projects VALUES ('project', '/work/project', NULL), ('separate-project', '/work/separate', NULL),
        ('brainlayer', '/work/brainlayer/', NULL), ('brainlayer-tree', '/work/BrainLayer/.worktrees/w-1', NULL),
        ('voicelayer', '/work/voicelayer', NULL), ('gone', '/work/brainlayer', '2026-12-21');
    `);
    function thread(id, title, payload = {}, { archived = null, deleted = null, project = "project" } = {}) {
      db.run("INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?)",
        [id, project, title, archived, deleted, JSON.stringify({
          createdBy: "agent", creationSource: "mcp", settledAt: null, settledOverride: null,
          lineage: { parentThreadId: null, relationshipToParent: null }, ...payload,
        })]);
    }
    function launch(id, sender, status = "running", payload = {}, { archived = null, messageId = id, project } = {}) {
      thread(id, id, payload, { archived, project });
      db.run("INSERT INTO orchestration_v2_projection_messages VALUES (?, ?, 'user', ?, NULL)",
        [messageId, id, JSON.stringify({ senderThreadId: sender, createdBy: "agent", creationSource: "mcp" })]);
      db.run("INSERT INTO orchestration_v2_projection_runs VALUES (?, ?, ?, 1)",
        [id, status, status === "completed" ? "2026-12-21" : null]);
    }
    function invoke(toolInput) {
      const entry = realManifest.hosts.mbp.find(e => e.id === "thread-group-gate"
        && e.event === "PreToolUse" && new RegExp(e.matcher).test(tool));
      if (!entry) return { status: 0, reason: "", ran: false };
      const command = entry.command
        .replace("{python}", '"' + hookPython() + '"')
        .replace("{hooks}/golems-fail-open.py", '"' + wrapper + '"')
        .replace(" --fail-closed ", ` --fail-closed --budget ${entry.timeout - 1} `)
        .replace(`{hooks}/${entry.link}/hooks/${entry.match}`, '"' + path.join(hookRoot, entry.source, "hooks", entry.match) + '"');
      const r = spawnSync("/bin/sh", ["-c", command], { cwd: root, encoding: "utf8",
        env: { HOME: home, PATH: process.env.PATH, T3CODE_THREAD_ID: caller },
        input: JSON.stringify({ session_id: "fixture", hook_event_name: "PreToolUse", tool_name: tool, tool_input: toolInput, cwd: root }),
      });
      const verdict = r.stdout ? JSON.parse(r.stdout) : {};
      if (r.status === 2) {
        expect(verdict.hookSpecificOutput.permissionDecision).toBe("deny");
        expect(verdict.hookSpecificOutput.permissionDecisionReason).toBe(verdict.reason);
      }
      return { status: r.status, reason: verdict.reason ?? "", ran: true };
    }
    body({ thread, launch, invoke, db });
  } finally {
    db?.close();
  }
}

function expectGroupRefusal(invoke, reason, input = { action: "group", group: domain }) {
  const result = invoke(input);
  expect(result.status).toBe(2);
  expect(result.reason).toContain(reason);
}

test("thread-group-gate rejects a case-insensitive, trimmed match against another project's archived title", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Infrastructure Lead");
    launch("worker", "lead");
    thread("elsewhere", "  iNfRaStRuCtUrE ", {}, { archived: "2026-12-21", project: "separate-project" });
    expectGroupRefusal(invoke, "matches a thread title");
  });
});

for (const title of ["  Orc — fleet", "TRIAGE", "coach (5) — long-running seat"]) {
  test(`thread-group-gate protects ${title.trim()} even when it has a running worker`, () => {
    groupingFixture(({ thread, launch, invoke }) => {
      thread("caller", "Caller");
      thread("protected", title);
      launch("worker", "protected");
      expectGroupRefusal(invoke, "orc, triage and coach", { action: "group", threadId: "protected", group: domain });
    }, { caller: "caller", tool: "mcp__t3-code-direct__t3_thread_group" });
  });
}

test("thread-group-gate requires a running top-level worker of this lead", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Infrastructure Lead");
    thread("other-lead", "Other Lead");
    launch("other-worker", "other-lead");
    launch("idle-worker", "lead", "completed");
    launch("queued-worker", "lead", "queued");
    launch("later-send", "lead", "running", {}, { messageId: "not-the-launch" });
    launch("settled-worker", "lead", "running", { settledAt: "2026-12-21" });
    launch("archived-worker", "lead", "running", {}, { archived: "2026-12-21" });
    launch("delegate", "lead", "running", { delegatedFrom: { threadId: "lead" } });
    launch("nested", "lead", "running", { lineage: { parentThreadId: "lead", relationshipToParent: "subagent" } });
    expectGroupRefusal(invoke, "running top-level worker");
  });
});

test("thread-group-gate allows ungroup before looking up state or environment", () => {
  groupingFixture(({ invoke }) => {
    expect(invoke({ action: "ungroup", environmentId: "remote", threadId: "unknown" }))
      .toEqual({ status: 0, reason: "", ran: true });
  }, { state: false, caller: "" });
});

test("thread-group-gate lets a lead with a running worker use a domain name", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Infrastructure Lead");
    launch("worker", "lead");
    thread("old", domain.name, {}, { deleted: "2026-12-21" });
    expect(invoke({ action: "group", group: domain })).toEqual({ status: 0, reason: "", ran: true });
  });
});

test("thread-group-gate lets an active worker join its lead's existing domain group", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Infrastructure Lead", { group: domain });
    launch("worker", "lead");
    expect(invoke({ action: "group", group: domain, threadId: "worker" }))
      .toEqual({ status: 0, reason: "", ran: true });
    expectGroupRefusal(invoke, "running top-level worker",
      { action: "group", group: { ...domain, id: "different-domain" }, threadId: "worker" });
  });
});

test("thread-group-gate looks up launch messages by index without scanning messages", () => {
  const hook = readFileSync(path.join(sourceRoot,
    "skills/golem-powers/thread-group-gate/hooks/thread-group-gate-pretooluse.py"), "utf8");
  const sql = hook.match(/^ACTIVE_WORKERS = """\n([\s\S]+?)^"""/m)?.[1];
  expect(sql).toBeDefined();
  groupingFixture(({ thread, launch, db }) => {
    thread("lead", "Infrastructure Lead");
    launch("worker", "lead");
    db.exec(`
      WITH RECURSIVE numbers(n) AS (
        VALUES (1) UNION ALL SELECT n + 1 FROM numbers WHERE n < 1024
      )
      INSERT INTO orchestration_v2_projection_messages
      SELECT 'history-' || n, 'worker', 'user', '{"createdBy":"user"}', NULL FROM numbers;
    `);
    const plan = db.query("EXPLAIN QUERY PLAN " + sql).all().map(row => row.detail).join("\n");
    expect(plan).not.toMatch(/\bSCAN (?:m\b|orchestration_v2_projection_messages\b)/);
    expect(plan).toMatch(/\bSEARCH m USING (?:COVERING )?INDEX [^\n]+\(message_id=\?\)/);
    expect(db.query(sql).values()).toEqual([["worker", "lead"]]);
  });
});

test("thread-group-gate counts an ended worker with a linked open PR and no review decision or watch", () => {
  groupingFixture(({ thread, launch, invoke, db }) => {
    thread("lead", "Infrastructure Lead");
    launch("worker", "lead", "completed", { pullRequests: [{
      snapshot: { state: "open", reviewDecision: null },
    }] });
    expect(invoke({ action: "group", group: domain })).toEqual({ status: 0, reason: "", ran: true });
    db.run("INSERT INTO orchestration_v2_projection_runs VALUES ('worker', 'queued', NULL, 2)");
    expectGroupRefusal(invoke, "running top-level worker");
    db.run("DELETE FROM orchestration_v2_projection_runs WHERE ordinal = 2");
    db.run(`UPDATE orchestration_v2_projection_threads
      SET payload_json = json_set(payload_json, '$.pullRequests[0].snapshot.state', 'closed')
      WHERE thread_id = 'worker'`);
    expectGroupRefusal(invoke, "running top-level worker");
  });
});

test("thread-group-gate denies a NULL target payload with the skills-lead message", () => {
  groupingFixture(({ thread, invoke, db }) => {
    thread("lead", "Infrastructure Lead");
    db.run("UPDATE orchestration_v2_projection_threads SET payload_json = NULL");
    expectGroupRefusal(invoke, "ask the skills lead");
  });
});

test("thread-group-gate refuses unknown state and has explicit local-only evidence", () => {
  groupingFixture(({ invoke }) => expectGroupRefusal(invoke, "ask the skills lead"), { state: false });
  groupingFixture(({ thread, launch, invoke, db }) => {
    thread("lead", "Infrastructure Lead");
    launch("worker", "lead");
    expectGroupRefusal(invoke, "thread titles", { action: "group", group: domain, environmentId: "remote" });
    expectGroupRefusal(invoke, "ask the skills lead", { action: "group", group: domain, threadId: "missing" });
    db.exec("DROP TABLE orchestration_v2_projection_runs");
    expectGroupRefusal(invoke, "ask the skills lead");
  });
});

test("thread-group-gate never groups owner threads or nested delegates", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Infrastructure Lead", { group: domain });
    launch("owner", "lead", "running", { createdBy: "user" });
    launch("delegate", "lead", "running", { delegatedFrom: { threadId: "lead" } });
    for (const threadId of ["owner", "delegate"]) {
      expectGroupRefusal(invoke, "owner threads and nested delegates",
        { action: "group", group: domain, threadId });
    }
  });
});

const repoGroups = JSON.parse(readFileSync(path.join(sourceRoot, "standards/thread-groups.json"), "utf8")).groups;
const brainGroup = repoGroups.find(g => g.repo === "brainlayer");
const voiceGroup = repoGroups.find(g => g.repo === "voicelayer");
const asGroup = ({ id, name, icon }) => ({ id, name, icon });
const allowed = { status: 0, reason: "", ran: true };

test("thread-group repo list names the BrainLayer and VoiceLayer groups and ships with the release", () => {
  expect(asGroup(brainGroup)).toEqual({ id: "efd7e364-3c09-408d-a1f3-82cd124ad21c", name: "BrainLayer",
    icon: { kind: "lucide", name: "brain", color: "violet" } });
  expect(voiceGroup).toMatchObject({ id: "365e9b37-2d21-494e-8fee-145f5914df22", name: "VoiceLayer" });
  const shipped = JSON.parse(readFileSync(path.join(sourceRoot, "scripts/release/shipped-paths.json"), "utf8"));
  expect(shipped.support).toContain("standards/thread-groups.json");
  expect(shipped.roots).toContain("skills/golem-powers/");
});

function crossRepoWorker(body) {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "VoiceLayer Lead", { group: asGroup(voiceGroup) }, { project: "voicelayer" });
    launch("worker", "lead", "running", {}, { project: "brainlayer" });
    launch("tree-worker", "lead", "running", {}, { project: "brainlayer-tree" });
    for (const threadId of ["worker", "tree-worker"]) body(invoke, threadId);
  });
}

test("thread-group-gate puts a worker in its repo's group", () => {
  crossRepoWorker((invoke, threadId) =>
    expect(invoke({ action: "group", group: asGroup(brainGroup), threadId })).toEqual(allowed));
});

test("thread-group-gate keeps a worker out of its lead's group when its repo has its own", () => {
  crossRepoWorker((invoke, threadId) =>
    expectGroupRefusal(invoke, "repo has its own group", { action: "group", group: asGroup(voiceGroup), threadId }));
});

test("thread-group-gate lets a worker of any lead, even orc, join its repo's group", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("orc", "orc — fleet");
    launch("worker", "orc", "running", {}, { project: "brainlayer" });
    expect(invoke({ action: "group", group: asGroup(brainGroup), threadId: "worker" })).toEqual(allowed);
    expectGroupRefusal(invoke, "orc, triage and coach", { action: "group", group: asGroup(brainGroup), threadId: "orc" });
  }, { caller: "orc" });
});

test("thread-group-gate puts a lead with a repo entry in that repo's group only", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Memory Lead", {}, { project: "brainlayer" });
    launch("worker", "lead", "running", {}, { project: "brainlayer" });
    expect(invoke({ action: "group", group: asGroup(brainGroup) })).toEqual(allowed);
    expectGroupRefusal(invoke, "repo has its own group", { action: "group", group: domain });
  });
});

test("thread-group-gate refuses a worker or lead whose project cannot be read", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Memory Lead", { group: asGroup(brainGroup) }, { project: "gone" });
    launch("worker", "lead", "running", {}, { project: "missing-project" });
    expectGroupRefusal(invoke, "ask the skills lead", { action: "group", group: asGroup(brainGroup), threadId: "worker" });
    expectGroupRefusal(invoke, "ask the skills lead", { action: "group", group: asGroup(brainGroup) });
  });
});

test("thread-group-gate refuses a listed worker whose launching thread cannot be read", () => {
  groupingFixture(({ thread, launch, invoke, db }) => {
    thread("caller", "Caller");
    launch("orphan", "missing-lead", "running", {}, { project: "brainlayer" });
    thread("blank", "Blank Lead");
    db.run("UPDATE orchestration_v2_projection_threads SET payload_json = NULL WHERE thread_id = 'blank'");
    launch("blank-worker", "blank", "running", {}, { project: "brainlayer" });
    thread("listy", "List Lead");
    db.run("UPDATE orchestration_v2_projection_threads SET payload_json = '[]' WHERE thread_id = 'listy'");
    launch("listy-worker", "listy", "running", {}, { project: "brainlayer" });
    for (const threadId of ["orphan", "blank-worker", "listy-worker"]) {
      expectGroupRefusal(invoke, "ask the skills lead", { action: "group", group: asGroup(brainGroup), threadId });
    }
  }, { caller: "caller" });
});

test("thread-group-gate groups a worker that leads a running worker even when its own launcher cannot be read", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("gone", "Gone Lead", {}, { archived: "2026-12-21" });
    launch("listed-mid", "gone", "running", {}, { project: "brainlayer" });
    launch("listed-leaf", "listed-mid", "running", {}, { project: "brainlayer" });
    launch("plain-mid", "gone", "running", {});
    launch("plain-leaf", "plain-mid", "running", {});
    launch("lone", "gone", "running", {}, { project: "brainlayer" });
    expect(invoke({ action: "group", group: asGroup(brainGroup), threadId: "listed-mid" })).toEqual(allowed);
    expect(invoke({ action: "group", group: domain, threadId: "plain-mid" })).toEqual(allowed);
    expectGroupRefusal(invoke, "ask the skills lead", { action: "group", group: asGroup(brainGroup), threadId: "lone" });
  }, { caller: "listed-mid" });
});

test("thread-group-gate lets a worker of a readable owner-made or settled lead join its repo's group", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("caller", "Caller");
    thread("owner", "Owner Lead", { createdBy: "user" });
    thread("settled", "Settled Lead", { settledAt: "2026-12-21" });
    launch("owner-worker", "owner", "running", {}, { project: "brainlayer" });
    launch("settled-worker", "settled", "running", {}, { project: "brainlayer" });
    for (const threadId of ["owner-worker", "settled-worker"]) {
      expect(invoke({ action: "group", group: asGroup(brainGroup), threadId })).toEqual(allowed);
    }
  }, { caller: "caller" });
});

test("thread-group-gate takes only a non-blank string environmentId as the other Mac", () => {
  groupingFixture(({ thread, invoke }) => {
    thread("lead", "Infrastructure Lead");
    thread("coach", "coach (5)", {}, { project: "brainlayer" });
    for (const environmentId of ["", "  ", null, 0, 1, true, false, ["remote"], { id: "remote" }]) {
      const result = invoke({ action: "group", group: asGroup(brainGroup), environmentId, threadId: "coach" });
      expect({ environmentId, status: result.status }).toEqual({ environmentId, status: 2 });
    }
  });
});

test("thread-group-gate allows a repo group named like a thread only as an exact entry", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Voice Lead", {}, { project: "voicelayer" });
    launch("worker", "lead", "running", {}, { project: "voicelayer" });
    thread("old", "VoiceLayer", {}, { archived: "2026-12-21" });
    expect(invoke({ action: "group", group: asGroup(voiceGroup), threadId: "worker" })).toEqual(allowed);
    expectGroupRefusal(invoke, "matches a thread title",
      { action: "group", group: { id: "another-id", name: "VoiceLayer" }, threadId: "worker" });
  });
});

test("thread-group-gate lets the other Mac use only an exact repo group, and says what it could not check", () => {
  groupingFixture(({ invoke }) => {
    expect(invoke({ action: "group", group: asGroup(brainGroup), environmentId: "remote", threadId: "w" })).toEqual(allowed);
    for (const group of [{ ...asGroup(brainGroup), name: "Brainlayer" }, { ...asGroup(brainGroup), id: voiceGroup.id },
      domain, { name: brainGroup.name }]) {
      expectGroupRefusal(invoke, "worker state, repo and thread titles were not checked",
        { action: "group", group, environmentId: "remote", threadId: "w" });
    }
  }, { state: false, caller: "" });
});

test("thread-group-gate never puts owner threads, delegates or protected seats in a repo group", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Memory Lead", {}, { project: "brainlayer" });
    thread("coach", "coach (5)", {}, { project: "brainlayer" });
    launch("worker", "coach", "running", {}, { project: "brainlayer" });
    launch("owner", "lead", "running", { createdBy: "user" }, { project: "brainlayer" });
    launch("delegate", "lead", "running", { delegatedFrom: { threadId: "lead" } }, { project: "brainlayer" });
    for (const threadId of ["owner", "delegate"]) {
      expectGroupRefusal(invoke, "owner threads and nested delegates", { action: "group", group: asGroup(brainGroup), threadId });
    }
    expectGroupRefusal(invoke, "orc, triage and coach", { action: "group", group: asGroup(brainGroup), threadId: "coach" });
  });
});

const groupsJson = groups => JSON.stringify({ schema: 1, groups });
for (const [label, content] of [
  ["missing", null],
  ["broken", "{ not json"],
  ["oversized", groupsJson(repoGroups) + " ".repeat(64 * 1024)],
  ["deeply nested", "[".repeat(50_000)],
  ["without schema 1", JSON.stringify({ groups: repoGroups })],
  ["with schema true", JSON.stringify({ schema: true, groups: repoGroups })],
  ["with schema 1.0", '{"schema": 1.0, "groups": ' + JSON.stringify(repoGroups) + "}"],
  ["with schema \"1\"", JSON.stringify({ schema: "1", groups: repoGroups })],
  ["with a numeric id", groupsJson([{ ...brainGroup, id: 7 }])],
  ["with a duplicate repo", groupsJson([brainGroup, { ...brainGroup, id: "other" }])],
  ["with an entry missing its icon", groupsJson([{ repo: "brainlayer", id: brainGroup.id, name: brainGroup.name }])],
]) {
  test(`thread-group-gate refuses, without crashing, when the repo group list is ${label}`, () => {
    groupingFixture(({ thread, launch, invoke }) => {
      thread("lead", "Infrastructure Lead");
      launch("worker", "lead");
      expectGroupRefusal(invoke, "repo group list (standards/thread-groups.json) cannot be read");
      expectGroupRefusal(invoke, "repo group list (standards/thread-groups.json) cannot be read",
        { action: "group", group: asGroup(brainGroup), environmentId: "remote" });
      expect(invoke({ action: "ungroup", threadId: "worker" })).toEqual(allowed);
    }, { groupsFile: content });
  });
}

test("thread-group-gate run from a copied release tree reads the list beside it", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Voice Lead", { group: asGroup(voiceGroup) }, { project: "voicelayer" });
    launch("worker", "lead", "running", {}, { project: "brainlayer" });
    expect(invoke({ action: "group", group: asGroup(brainGroup), threadId: "worker" })).toEqual(allowed);
  }, { groupsFile: readFileSync(path.join(sourceRoot, "standards/thread-groups.json"), "utf8") });
});

const legacyLauncher = "import os,sys\nif not os.path.isfile(sys.argv[1]):\n print('legacy missing target (allowing)', file=sys.stderr)\n sys.exit(0)\n";
function closedFixture() {
  const fx = fixture();
  const manifest = manifestFor();
  manifest.hosts.mbp[0].id = "tmp-block";
  manifest.hosts.mbp[0].command = manifest.hosts.mbp[0].command.replace("golems-fail-open.py ", "golems-fail-open.py --fail-closed ");
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  return fx;
}
const closedCommand = (fx) => JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks.PreToolUse[0].hooks[0].command;

test("retired fail-closed hook: dry-run and status detect the guard; apply removes it and preserves foreign commands", () => {
  const fx = closedFixture();
  expect(run(fx, "--apply").status).toBe(0);
  const command = closedCommand(fx);
  const launcher = `${fx.home}/.claude/hooks/golems-fail-open.py`;
  const foreign = [
    hookCmd(failClosedCommand(`python3 /elsewhere/tool.py ${launcher}`)),
    hookCmd(`/bin/sh -c 'echo ${launcher}'`),
    hookCmd(`${command}; echo foreign`),
  ];
  const settings = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  settings.hooks.PreToolUse[0].hooks.push(...foreign);
  const before = `${JSON.stringify(settings, null, 2)}\n`;
  writeFileSync(fx.settingsPath, before);
  const manifest = JSON.parse(readFileSync(fx.manifest, "utf8"));
  manifest.hosts.mbp.shift();
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  rmSync(path.join(fx.repo, "skills/golem-powers/demo-gate"), { recursive: true });
  git(fx.repo, "add", "-A"); git(fx.repo, "commit", "-qm", "retire gate"); git(fx.repo, "push", "-q", "origin", "HEAD:master");
  const dry = run(fx, "--update");
  expect(dry.status).toBe(0);
  expect(dry.out).toContain("would remove retired registration: demo-gate/hooks/demo-gate.py (PreToolUse)");
  const status = run(fx, "--status");
  expect(status.status).toBe(1);
  expect(status.out).toContain("retired-registered: demo-gate/hooks/demo-gate.py (PreToolUse)");
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
  expect(run(fx, "--update", "--apply").status).toBe(0);
  expect(callHook(fx, command).status).toBe(2); // the stale command would still deny
  const after = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  expect(after.hooks.PreToolUse[0].hooks).toEqual(foreign);
  expect(after.hooks.SessionStart).toEqual(settings.hooks.SessionStart);
  const once = readFileSync(fx.settingsPath, "utf8");
  expect(run(fx, "--apply").out).not.toContain("retired registration");
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(once);
});

test("a fail-closed gate registers inside the /bin/sh guard; its copied launcher denies a vanished hooks-live target", () => {
  const fx = closedFixture();
  expect(run(fx, "--apply").status).toBe(0);
  const command = closedCommand(fx);
  // Watchdog budget = the 5 s manifest timeout - 1 s, so the deny lands before the harness kill (which allows).
  expect(command).toBe(failClosedCommand(`${hookPython()} ${fx.home}/.claude/hooks/golems-fail-open.py --fail-closed --budget 4 ${fx.home}/.claude/hooks/demo-gate/hooks/demo-gate.py`));
  expect(callHook(fx, command).status).toBe(0);
  rmSync(path.join(live(fx), "skills/golem-powers/demo-gate/hooks/demo-gate.py"));
  const r = callHook(fx, command);
  expect([r.status, r.stderr, JSON.parse(r.stdout)]).toEqual([2, "", closedDeny]);
});

test("MEDIUM: a vanished pinned interpreter denies a fail-closed gate (exit 2, static), while a fail-open hook stays open", () => {
  const fx = closedFixture();
  const manifest = JSON.parse(readFileSync(fx.manifest, "utf8"));
  manifest.hosts.mbp.push({ ...manifestFor().hosts.mbp[0], id: "open-gate", link: "open-gate", match: "open-gate.py",
    command: "{python} -I -B {hooks}/golems-fail-open.py {hooks}/open-gate/hooks/open-gate.py",
    source: "skills/golem-powers/demo-gate", matcher: "Write" });
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  const pinned = path.join(fx.root, "pinned-bin/python3");
  mkdirSync(path.dirname(pinned)); symlinkSync(hookPython(), pinned);
  expect(run(fx, "--apply", "--python", pinned).status).toBe(0);
  const hooks = JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks.PreToolUse;
  const [closed, open] = ["demo-gate.py", "open-gate.py"].map((m) => hooks.flatMap((g) => g.hooks).find((h) => h.command.includes(m)).command);
  expect(callHook(fx, closed).status).toBe(0);
  rmSync(pinned);
  const denied = callHook(fx, closed);
  expect([denied.status, JSON.parse(denied.stdout)]).toEqual([2, closedDeny]);
  expect(callHook(fx, open).status).toBe(127);  // non-policy hooks keep fail-open (Claude: non-blocking)
  const st = run(fx, "--status", "--python", hookPython());
  expect(st.status).toBe(1);
  expect(st.out).toContain(`tmp-block interpreter BAD: ${pinned} (missing)`);
});

test("a fail-closed launcher copy that cannot even start denies through the guard", () => {
  const fx = closedFixture();
  expect(run(fx, "--apply").status).toBe(0);
  writeFileSync(path.join(fx.home, ".claude/hooks/golems-fail-open.py"), "def broken(:\n");
  const r = callHook(fx, closedCommand(fx));
  expect([r.status, JSON.parse(r.stdout)]).toEqual([2, closedDeny]);
});

test("policy status rejects missing fail-closed registration and stale launcher; apply repairs the pair", () => {
  const fx = closedFixture();
  expect(run(fx, "--apply").status).toBe(0);
  const original = readFileSync(fx.settingsPath, "utf8");
  writeFileSync(fx.settingsPath, original.replace("--fail-closed ", ""));
  let result = run(fx, "--status");
  expect(result.status).not.toBe(0);
  expect(result.out).toContain("fail-closed=no");
  writeFileSync(fx.settingsPath, original);
  const copy = path.join(fx.home, ".claude/hooks/golems-fail-open.py");
  writeFileSync(copy, legacyLauncher);
  result = run(fx, "--status");
  expect(result.status).not.toBe(0); expect(result.out).toContain("golems-fail-open stale");
  expect(result.out).toContain("fail-closed=no");
  expect(run(fx, "--apply").status).toBe(0);
  expect(readFileSync(copy).equals(readFileSync(wrapper))).toBe(true);
  result = run(fx, "--status");
  expect([result.status, result.out]).toEqual([0, expect.stringContaining("tmp-block ok fail-closed=yes")]);
  const denied = spawnSync("python3", [copy, "--fail-closed", path.join(fx.root, "missing.py")], { encoding: "utf8" });
  expect(denied.status).toBe(2);
  const open = fixture();
  expect(run(open, "--apply").status).toBe(0);
  writeFileSync(path.join(open.home, ".claude/hooks/golems-fail-open.py"), legacyLauncher);
  expect(run(open, "--status").status).not.toBe(0);
});

test("installer refuses a legacy source launcher paired with fail-closed before pin or settings writes", () => {
  const fx = closedFixture();
  const source = path.join(fx.root, "installer/scripts/hooks"); mkdirSync(source, { recursive: true });
  copyInstallerSupport(path.resolve(source, "../.."));
  for (const name of ["install-hooks.mjs", "fleet-jobs.mjs", "firecrawl-services.mjs", "hook-paths.mjs", "machine-host.mjs", "hook-interpreters.mjs", "command-guards.mjs", "codex-hooks-install.mjs"]) cpSync(path.join(path.dirname(installer), name), path.join(source, name));
  writeFileSync(path.join(source, "fail-open.py"), legacyLauncher);
  const before = readFileSync(fx.settingsPath, "utf8");
  const result = spawnSync("node", [path.join(source, "install-hooks.mjs"), "--repo", fx.repo,
    "--manifest", fx.manifest, "--host", "mbp", "--apply"], { encoding: "utf8", env: fixtureEnv(fx) });
  expect(result.status).not.toBe(0); expect(result.stderr).toContain("fail-closed protocol");
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before); expect(existsSync(live(fx))).toBe(false);
});

test("LOW-1: --status with no acceptable interpreter and a real config.toml prints hook-python=NONE, never a stack trace", () => {
  const fx = fixture();
  withCodex(fx);
  mkdirSync(path.join(fx.home, ".codex"), { recursive: true });
  writeFileSync(path.join(fx.home, ".codex/config.toml"), "model = \"m\"\n");
  const st = run(fx, "--status", "--python", fakePython(fx, "old", "3.9.6"));
  expect(st.status).toBe(1);
  expect(st.out).toContain("hook-python=NONE: no acceptable hook interpreter");
  expect(st.out).toContain("codex wiring=unchecked");
  expect(st.out).not.toMatch(/\n\s+at |Cannot validate Codex config/);
});

// A repo at ~/Gits/golems holding the REAL policy gates (synthetic public suites,
// so the private regression gate stays fixture-sized).
function policyFixture() {
  const fx = fixture({ ownerLayout: true });
  const sourceRepo = path.resolve(here, "../..");
  for (const name of ["git-guardian", "tmp-block", "_shared"]) {
    cpSync(path.join(sourceRepo, "skills/golem-powers", name), path.join(fx.repo, "skills/golem-powers", name), { recursive: true,
      filter: (s) => !/\/(tests|evals|__pycache__)(\/|$)|\.pyc$/.test(s.slice(sourceRepo.length)) });
  }
  for (const name of ["install-hooks.mjs", "fleet-jobs.mjs", "firecrawl-services.mjs", "hook-paths.mjs", "machine-host.mjs", "install-hooks.sh", "hook-interpreters.mjs", "command-guards.mjs", "codex-hooks-install.mjs", "fail-open.py",
    "private-regression-gate.py", "heavy-suite.py", "heavy_queue.py", "proc_identity.py", "codex-policy-hook.py", "codex-gate.sh"]) {
    cpSync(path.join(sourceRepo, "scripts/hooks", name), path.join(fx.repo, "scripts/hooks", name));
  }
  mkdirSync(path.join(fx.repo, "scripts/repogolem"), { recursive: true });
  cpSync(path.join(sourceRepo, "scripts/repogolem/worktree-disk-floor.py"), path.join(fx.repo, "scripts/repogolem/worktree-disk-floor.py"));
  for (const suite of ["skills/golem-powers/_shared/tests", "skills/golem-powers/tmp-block/tests",
    "skills/golem-powers/tmp-block/hooks/tests", "skills/golem-powers/git-guardian/tests", "skills/golem-powers/git-guardian/hooks/tests"]) {
    mkdirSync(path.join(fx.repo, suite), { recursive: true });
    writeFileSync(path.join(fx.repo, suite, `test_public_${suite.split("/").slice(2).join("_")}.py`), "def test_public():\n    pass\n");
  }
  mkdirSync(path.join(fx.repo, "scripts/tests"), { recursive: true });
  writeFileSync(path.join(fx.repo, "scripts/tests/test_codex_policy_hook.py"), "def test_public():\n    pass\n");
  const manifest = { hosts: { mbp: realManifest.hosts.mbp.filter((e) => ["tmp-block", "pre_tool_use"].includes(e.id)) } };
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  writeFileSync(path.join(fx.repo, "scripts/hooks/manifest.json"), JSON.stringify(manifest));
  writeFileSync(path.join(fx.repo, ".gitignore"), "__pycache__/\n*.pyc\ndocs.local/\n");
  git(fx.repo, "add", "."); git(fx.repo, "commit", "-qm", "policies"); git(fx.repo, "push", "-q", "origin", "HEAD:master");
  return fx;
}
const policyCommands = (fx) => JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks.PreToolUse.flatMap((g) => g.hooks).map((h) => h.command);
const echoRequest = (fx) => JSON.stringify({ tool_name: "Bash", tool_input: { command: "echo fixture" }, cwd: fx.repo, session_id: "synthetic-recovery" });
// Simulates a human terminal / ! prompt command; the live Claude ! bypass is not claimed.
const runHint = (fx, hint) => spawnSync("bash", ["-c", hint], { cwd: fx.home, encoding: "utf8", env: { ...fixtureEnv(fx), HOME: fx.home } });

test("missing locked hooks-live recovers through the actual owner hint from an unrelated cwd; other trees untouched", () => {
  const fx = policyFixture();
  expect(run(fx, "--apply").status).toBe(0);
  for (const command of policyCommands(fx)) expect(callHook(fx, command, echoRequest(fx)).status).toBe(0);
  expect(git(fx.repo, "worktree", "list", "--porcelain")).toContain("locked ");
  rmSync(live(fx), { recursive: true });
  for (const command of policyCommands(fx)) expect(callHook(fx, command, echoRequest(fx)).status).toBe(2);
  const other = path.join(fx.repo, ".worktrees/other-locked");
  git(fx.repo, "worktree", "add", "-q", "--detach", other, "HEAD");
  git(fx.repo, "worktree", "lock", "--reason", "foreign pin", other);
  rmSync(other, { recursive: true });
  const unlocked = path.join(fx.repo, ".worktrees/other-unlocked");  // N4: no repo-wide prune
  git(fx.repo, "worktree", "add", "-q", "--detach", unlocked, "HEAD");
  rmSync(unlocked, { recursive: true });
  const metadata = git(fx.repo, "worktree", "list", "--porcelain");
  expect(run(fx, "--update").status).toBe(0);
  expect(git(fx.repo, "worktree", "list", "--porcelain")).toBe(metadata);
  const reason = JSON.parse(callHook(fx, policyCommands(fx)[0], echoRequest(fx)).stdout).reason;
  expect(reason).toBe("Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks.");
  const hint = "bash ~/Gits/golems/scripts/hooks/install-hooks.sh --host mbp --update --apply";
  const result = runHint(fx, hint);
  expect(result.status, result.stderr).toBe(0);
  expect(git(live(fx), "rev-parse", "HEAD")).toBe(git(fx.repo, "rev-parse", "origin/master"));
  const after = git(fx.repo, "worktree", "list", "--porcelain");
  expect(after).toContain(`worktree ${other}\nHEAD`);
  expect(after).toContain("locked foreign pin");
  expect(after).toContain(`worktree ${unlocked}\nHEAD`);
  for (const command of policyCommands(fx)) expect(callHook(fx, command, echoRequest(fx)).status).toBe(0);
  // A broken but existing pin moves to a healthy successor via the same hint.
  const policy = "skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py";
  const healthy = readFileSync(path.join(fx.repo, policy));
  writeFileSync(path.join(fx.repo, policy), "def broken(:\n");
  git(fx.repo, "add", policy); git(fx.repo, "commit", "-qm", "broken synthetic pin");
  const brokenSha = git(fx.repo, "rev-parse", "HEAD");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  const brokenInstall = run(fx, "--update", brokenSha, "--apply");
  expect(brokenInstall.status, brokenInstall.out).toBe(0);
  expect(callHook(fx, policyCommands(fx).find((c) => c.includes("tmp-block")), echoRequest(fx)).status).toBe(2);
  writeFileSync(path.join(fx.repo, policy), healthy);
  git(fx.repo, "add", policy); git(fx.repo, "commit", "-qm", "healthy synthetic successor");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  expect(runHint(fx, hint).status).toBe(0);
  expect(git(live(fx), "rev-parse", "HEAD")).not.toBe(brokenSha);
  for (const command of policyCommands(fx)) expect(callHook(fx, command, echoRequest(fx)).status).toBe(0);
});

test("N1: a damaged pin at the current sha: status is red, apply and the hint refuse naming --restore-live, which restores it", () => {
  const fx = policyFixture();
  expect(run(fx, "--apply").status).toBe(0);
  const policy = path.join(live(fx), "skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py");
  rmSync(policy);
  const tmpBlock = policyCommands(fx).find((c) => c.includes("tmp-block"));
  expect(callHook(fx, tmpBlock, echoRequest(fx)).status).toBe(2);
  const st = run(fx, "--status");
  expect([st.status, st.out]).toEqual([1, expect.stringContaining("hooks-live DIRTY")]);
  for (const args of [["--apply"], ["--update", "--apply"]]) {
    const refused = run(fx, ...args);
    expect([refused.status, refused.out]).toEqual([1, expect.stringContaining("re-run with --restore-live")]);
  }
  expect(existsSync(policy)).toBe(false);  // refusing never erases the evidence
  expect(run(fx, "--restore-live").out).toContain("would restore local damage");
  const r = run(fx, "--update", "--apply", "--restore-live");
  expect(r.status, r.out).toBe(0);
  expect(r.out).toContain("restored local damage");
  expect(existsSync(policy)).toBe(true);
  expect(callHook(fx, tmpBlock, echoRequest(fx)).status).toBe(0);
  expect(run(fx, "--status").status).toBe(0);
});

test("N2: a non-worktree hooks-live dir is moved aside; the main checkout's branch and HEAD never move", () => {
  const fx = fixture();
  expect(run(fx, "--apply").status).toBe(0);
  rmSync(live(fx), { recursive: true });
  mkdirSync(live(fx));
  git(fx.repo, "checkout", "-q", "-b", "my-feature");
  git(fx.repo, "commit", "-q", "--allow-empty", "-m", "feature work");
  const head = git(fx.repo, "rev-parse", "HEAD");
  const st = run(fx, "--status");
  expect([st.status, st.out]).toEqual([1, expect.stringContaining("hooks-live=NOT-A-WORKTREE")]);
  const r = run(fx, "--update", "--apply");
  expect(r.status, r.out).toBe(0);
  expect(r.out).toContain("not a worktree; moved aside");
  expect([git(fx.repo, "branch", "--show-current"), git(fx.repo, "rev-parse", "HEAD")]).toEqual(["my-feature", head]);
  expect(git(live(fx), "rev-parse", "--show-toplevel")).toBe(live(fx));
  expect(git(live(fx), "rev-parse", "HEAD")).toBe(git(fx.repo, "rev-parse", "origin/master"));
});

test("N3: recovery and the CLI itself work through a symlinked repo/installer path", () => {
  const fx = fixture();
  expect(run(fx, "--apply").status).toBe(0);
  rmSync(live(fx), { recursive: true });
  const linked = path.join(fx.root, "linked-golems");
  symlinkSync(fx.repo, linked);
  const r = spawnSync("node", [installer, "--repo", linked, "--manifest", fx.manifest, "--host", "mbp", "--update", "--apply"],
    { encoding: "utf8", env: fixtureEnv(fx) });
  expect(r.status, `${r.stdout}${r.stderr}`).toBe(0);
  expect(git(path.join(fx.repo, ".worktrees/hooks-live"), "rev-parse", "HEAD")).toBe(git(fx.repo, "rev-parse", "origin/master"));
  const linkedInstaller = path.join(fx.root, "installer-link.mjs");
  symlinkSync(installer, linkedInstaller);
  const st = spawnSync("node", [linkedInstaller, "--repo", fx.repo, "--manifest", fx.manifest, "--host", "mbp", "--status"],
    { encoding: "utf8", env: fixtureEnv(fx) });
  expect(st.stdout).toContain("hooks-live=");  // never a silent exit-0 no-op
});


// ---- #656 R1 fixes ----

test("R1 F2: a hanging fail-closed gate denies (exit 2, static) before its 5 s harness timeout and its process group is killed", () => {
  const fx = closedFixture();
  const hook = path.join(fx.repo, "skills/golem-powers/demo-gate/hooks/demo-gate.py");
  const pidFile = path.join(fx.root, "grandchild.pid");
  writeFileSync(hook, "import subprocess, sys, time\nsys.stdin.read()\n" +
    `p = subprocess.Popen(['sleep', '30'])\nopen(${JSON.stringify(pidFile)}, 'w').write(str(p.pid))\nprint('{"partial": ')\ntime.sleep(30)\n`);
  git(fx.repo, "add", "."); git(fx.repo, "commit", "-qm", "hanging gate"); git(fx.repo, "push", "-q", "origin", "HEAD:master");
  expect(run(fx, "--apply").status).toBe(0);
  const started = Date.now();
  const r = callHook(fx, closedCommand(fx));
  const elapsed = Date.now() - started;
  const slow = "Blocked: a golems safety check took too long and was stopped (often a busy machine). Retry the command in a minute.";
  expect([r.status, JSON.parse(r.stdout)]).toEqual([2, { decision: "block", reason: slow, hookSpecificOutput: {
    hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason: slow } }]);
  expect(elapsed).toBeGreaterThan(3_500);
  expect(elapsed).toBeLessThan(5_000);
  const grandchild = Number(readFileSync(pidFile, "utf8"));
  expect(spawnSync("kill", ["-0", String(grandchild)]).status).not.toBe(0);  // the hook's own child is gone too
});

test("R1 F1: --restore-live refuses when hooks-live HEAD is not the recorded pin, never adopting a moved HEAD", () => {
  const fx = fixture();
  expect(run(fx, "--apply").status).toBe(0);
  const recorded = readFileSync(path.join(fx.home, ".claude/hooks/golems-hooks-live.sha"), "utf8").trim();
  git(live(fx), "commit", "-q", "--allow-empty", "-m", "local-only tamper");
  const moved = git(live(fx), "rev-parse", "HEAD");
  rmSync(path.join(live(fx), "skills/golem-powers/demo-gate/hooks/demo-gate.py"));
  const r = run(fx, "--apply", "--restore-live");
  expect(r.status).toBe(1);
  expect(r.out).toContain(`hooks-live HEAD ${moved} is not the recorded pin ${recorded}`);
  expect(git(live(fx), "rev-parse", "HEAD")).toBe(moved);
  expect(readFileSync(path.join(fx.home, ".claude/hooks/golems-hooks-live.sha"), "utf8").trim()).toBe(recorded);
  expect(existsSync(path.join(live(fx), "skills/golem-powers/demo-gate/hooks/demo-gate.py"))).toBe(false);  // evidence kept
});

test("R1 F2: a fail-closed entry whose timeout leaves no watchdog budget is refused", () => {
  const fx = closedFixture();
  const manifest = JSON.parse(readFileSync(fx.manifest, "utf8"));
  manifest.hosts.mbp[0].timeout = 1;
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  const r = run(fx);
  expect([r.status, r.out]).toEqual([1, expect.stringContaining("needs a timeout >= 2 seconds for its watchdog budget")]);
});

// A golems hook dropped from the manifest (#579 retired precompact-checkpoint):
// its registration and its dangling hooks-live link must not outlive it.
function retiredFixture() {
  const fx = fixture();
  const hooksDir = path.join(fx.home, ".claude/hooks");
  const retired = { type: "command", command: `python3 ${hooksDir}/golems-fail-open.py ${hooksDir}/precompact-checkpoint.py`, timeout: 30 };
  // Not golems: a regular file in the hooks dir, a link that points elsewhere, an old backup.
  const foreign = { type: "command", command: `python3 ${hooksDir}/cmux-self-register.py` };
  writeFileSync(path.join(hooksDir, "cmux-self-register.py"), "print('{}')\n");
  symlinkSync(path.join(fx.root, "elsewhere/gone.py"), path.join(hooksDir, "foreign-dangling.py"));
  writeFileSync(path.join(hooksDir, "pre_tool_use.py.bak-20260101"), "# old\n");
  const settings = { ...UNRELATED, hooks: { SessionStart: [{ hooks: [EXTERNAL, foreign] }], PreCompact: [{ hooks: [retired] }] } };
  writeFileSync(fx.settingsPath, `${JSON.stringify(settings, null, 2)}\n`);
  symlinkSync(path.join(live(fx), "hooks/precompact-checkpoint.py"), path.join(hooksDir, "precompact-checkpoint.py"));
  return { fx, hooksDir, retired, foreign };
}

test("retired golems hooks: dry-run and --status name them; --apply removes the registration and dangling link only; idempotent", () => {
  const { fx, hooksDir, foreign } = retiredFixture();
  const link = path.join(hooksDir, "precompact-checkpoint.py");
  const before = readFileSync(fx.settingsPath, "utf8");
  const dry = run(fx);
  expect(dry.status).toBe(0);
  expect(dry.out).toContain("would remove retired registration: precompact-checkpoint.py (PreCompact)");
  expect(dry.out).toContain("would remove dangling golems link: precompact-checkpoint.py");
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
  expect(lstatSync(link).isSymbolicLink()).toBe(true);

  expect(run(fx, "--apply").status).toBe(0);
  const after = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  expect(after.hooks.PreCompact).toBeUndefined();
  expect(after.hooks.SessionStart).toEqual([{ hooks: [EXTERNAL, foreign] }]);  // external + foreign byte-identical
  const { hooks: _h, ...rest } = after;
  expect(JSON.stringify(rest)).toBe(JSON.stringify(UNRELATED));
  expect(existsSync(link) || (() => { try { lstatSync(link); return true; } catch { return false; } })()).toBe(false);
  expect(lstatSync(path.join(hooksDir, "foreign-dangling.py")).isSymbolicLink()).toBe(true);
  expect(readFileSync(path.join(hooksDir, "cmux-self-register.py"), "utf8")).toBe("print('{}')\n");
  expect(readFileSync(path.join(hooksDir, "pre_tool_use.py.bak-20260101"), "utf8")).toBe("# old\n");
  expect(readFileSync(path.join(fx.home, ".claude", bakFiles(fx)[0]), "utf8")).toBe(before);

  const once = readFileSync(fx.settingsPath, "utf8");
  const again = run(fx, "--apply");
  expect(again.status).toBe(0);
  expect(again.out).not.toMatch(/retired registration|dangling golems link/);
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(once);
  expect(run(fx, "--status").status).toBe(0);
});

test("--status exits nonzero on a retired golems registration and on a dangling golems link, each named", () => {
  const { fx, hooksDir, retired } = retiredFixture();
  expect(run(fx, "--apply").status).toBe(0);
  // Re-plant the residue after a clean install.
  const s = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  s.hooks.PreCompact = [{ hooks: [retired] }];
  writeFileSync(fx.settingsPath, `${JSON.stringify(s, null, 2)}\n`);
  let st = run(fx, "--status");
  expect([st.status, st.out]).toEqual([1, expect.stringContaining("retired-registered: precompact-checkpoint.py (PreCompact)")]);
  writeFileSync(fx.settingsPath, readFileSync(fx.settingsPath, "utf8").replace(/,\n {4}"PreCompact"[\s\S]*?\n {4}\]/, ""));
  expect(JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks.PreCompact).toBeUndefined();
  symlinkSync(path.join(live(fx), "hooks/precompact-checkpoint.py"), path.join(hooksDir, "precompact-checkpoint.py"));
  st = run(fx, "--status");
  expect([st.status, st.out]).toEqual([1, expect.stringContaining("dangling golems link: precompact-checkpoint.py")]);
  expect(st.out).not.toContain("foreign-dangling");
});

// #661 review follow-up (F1-F3): ownership from the executed path, scoped
// empty-group cleanup, lexical link resolution. Built from the reviewer's probes.
const hookCmd = (command) => ({ type: "command", command });
function settingsFixture(hooksFor, setup) {
  const fx = fixture();
  const hooksDir = path.join(fx.home, ".claude/hooks");
  const L = live(fx);
  writeFileSync(fx.settingsPath, `${JSON.stringify({ ...UNRELATED, hooks: hooksFor({ fx, hooksDir, L }) }, null, 2)}\n`);
  if (setup) setup({ fx, hooksDir, L });
  return { fx, hooksDir, L };
}
const linkExists = (p) => { try { return lstatSync(p).isSymbolicLink(); } catch { return false; } };

test("F1: only the executed program/script decides golems ownership; a hooks-live path as data or a near-miss launcher survives", () => {
  const { fx, hooksDir, L } = settingsFixture(({ fx, hooksDir, L }) => ({
    SessionStart: [{ hooks: [EXTERNAL] }],
    Stop: [{ hooks: [
      hookCmd(`node /elsewhere/my-tool.js --root ${L}/`),
      hookCmd(`python3 ${hooksDir}/golems-fail-open.pyx /elsewhere/x.py`),
      hookCmd(`python3 /elsewhere/tool.py ${hooksDir}/golems-fail-open.py`),
      hookCmd(`python3 ${fx.home}/.claude/hooks-golems/x.py`),
      hookCmd(`python3 ${L}-old/scripts/x.py`),
      hookCmd(`python3 ${hooksDir}/near-link.py`),
    ] }],
    PreCompact: [{ hooks: [hookCmd(`python3 ${hooksDir}/golems-fail-open.py ${hooksDir}/precompact-checkpoint.py`)] }],
    Notification: [{ hooks: [hookCmd(`node ${L}/skills/retired-gate/hook.mjs`)] }],
  }), ({ hooksDir, L }) => symlinkSync(`${L}-old/x.py`, path.join(hooksDir, "near-link.py")));
  const before = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  const dry = run(fx);
  expect(dry.status).toBe(0);
  expect(dry.out.split("\n").filter((l) => l.includes("retired registration")).sort()).toEqual([
    "would remove retired registration: precompact-checkpoint.py (PreCompact)",
    "would remove retired registration: skills/retired-gate/hook.mjs (Notification)",
  ]);
  expect(run(fx, "--apply").status).toBe(0);
  const after = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  expect(after.hooks.Stop).toEqual(before.hooks.Stop);
  expect(after.hooks.PreCompact).toBeUndefined();
  expect(after.hooks.Notification).toBeUndefined();
});

test("F2: a mixed group keeps its foreign hooks, matcher and extra keys; pre-existing empty foreign entries stay; null events are skipped", () => {
  const { fx, hooksDir } = settingsFixture(({ hooksDir }) => ({
    SessionStart: [{ hooks: [EXTERNAL] }],
    PreCompact: [{ matcher: "auto", extra: 1, hooks: [
      hookCmd("python3 /elsewhere/mine-before.py"),
      { type: "command", command: `python3 ${hooksDir}/golems-fail-open.py ${hooksDir}/precompact-checkpoint.py`, timeout: 30 },
      hookCmd("python3 /elsewhere/mine-after.py"),
    ] }],
    Notification: [],
    UserPromptSubmit: [{ matcher: "", hooks: [] }],
    SubagentStop: [{ matcher: "x" }],
    Elicitation: null,
  }));
  for (const mode of [[], ["--status"]]) expect(run(fx, ...mode).out).not.toMatch(/TypeError|Cannot read/);
  expect(run(fx, "--apply").status).toBe(0);
  const after = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  expect(after.hooks.PreCompact).toEqual([{ matcher: "auto", extra: 1, hooks: [
    hookCmd("python3 /elsewhere/mine-before.py"), hookCmd("python3 /elsewhere/mine-after.py")] }]);
  expect(after.hooks.Notification).toEqual([]);
  expect(after.hooks.UserPromptSubmit).toEqual([{ matcher: "", hooks: [] }]);
  expect(after.hooks.SubagentStop).toEqual([{ matcher: "x" }]);
  expect(after.hooks.Elicitation).toBeNull();
  const { hooks: _h, ...rest } = after;
  expect(rest).toEqual(UNRELATED);
});

test("F3: link targets resolve lexically before the hooks-live check, and *.bak* links are never removed", () => {
  const { fx, hooksDir, L } = settingsFixture(() => ({ SessionStart: [{ hooks: [EXTERNAL] }] }), ({ hooksDir, L }) => {
    symlinkSync(`${L}/gone/a.py`, path.join(hooksDir, "dangling-into-live.py"));
    symlinkSync(`${L}/gone/b.py`, path.join(hooksDir, "old.py.bak-20260101"));
    symlinkSync(`${L}/../../escape/f.py`, path.join(hooksDir, "dotdot.py"));
    symlinkSync(path.relative(hooksDir, path.join(L, "gone/rel.py")), path.join(hooksDir, "relative-into-live.py"));
    symlinkSync(`${L}-old/c.py`, path.join(hooksDir, "near-miss.py"));
  });
  const dry = run(fx);
  expect(dry.out.split("\n").filter((l) => l.includes("dangling golems link")).sort()).toEqual([
    "would remove dangling golems link: dangling-into-live.py",
    "would remove dangling golems link: relative-into-live.py",
  ]);
  expect(run(fx, "--apply").status).toBe(0);
  expect(["dangling-into-live.py", "relative-into-live.py", "old.py.bak-20260101", "dotdot.py", "near-miss.py"]
    .map((n) => [n, linkExists(path.join(hooksDir, n))]))
    .toEqual([["dangling-into-live.py", false], ["relative-into-live.py", false], ["old.py.bak-20260101", true],
      ["dotdot.py", true], ["near-miss.py", true]]);
});

test("Codex human-confirm: owner and client register it with the Claude gate's pin; the installer refuses it while unpinned", () => {
  for (const host of ["mbp", "client"]) {
    const claude = realManifest.hosts[host].find((e) => e.id === "human-confirm-gate");
    const codex = realManifest.codex_hosts[host].find((e) => e.gate === "human-confirm");
    expect([host, codex?.requiresPin]).toEqual([host, claude.requiresPin]);
  }
  for (const pinned of [false, true]) {
    const fx = fixture();
    const entries = ["tmp-block", "git-guardian"].map((gate) => ({ gate, source: "scripts/hooks/codex-policy-hook.py",
      matcher: "^(Bash|apply_patch)$", timeout: 10 }));
    entries.push({ ...entries[0], gate: "human-confirm", requiresPin: "skills/golem-powers/human-confirm-gate/anchor.pins" });
    writeFileSync(fx.manifest, JSON.stringify({ ...manifestFor(), codex_hosts: { mbp: entries, m1: entries } }));
    const pins = path.join(fx.repo, "skills/golem-powers/human-confirm-gate/anchor.pins");
    mkdirSync(path.dirname(pins), { recursive: true });
    writeFileSync(pins, pinned ? `${FINGERPRINT}  mbp\n` : "# no owner fingerprint yet\n");
    git(fx.repo, "add", "-A"); git(fx.repo, "commit", "-qm", "pins"); git(fx.repo, "push", "-q", "origin", "HEAD:master");
    const r = run(fx, "--apply");
    expect([pinned, r.status]).toEqual([pinned, 0]);
    expect(r.out.includes("REFUSED codex human-confirm")).toBe(!pinned);
    const gates = JSON.parse(readFileSync(path.join(fx.home, ".codex/hooks.json"), "utf8")).hooks.PreToolUse
      .flatMap((g) => g.hooks).map((h) => /codex-gate\.sh' '([a-z-]+)/.exec(h.command)?.[1]).sort();
    expect([pinned, gates]).toEqual([pinned, pinned ? ["git-guardian", "human-confirm", "tmp-block"] : ["git-guardian", "tmp-block"]]);
    expect(run(fx, "--status").out).toContain(pinned ? "codex wiring=ok" : "codex human-confirm refused(unpinned)");
  }
});


test("creation floor refuses before any fixture worktree is added", () => {
  const fx = fixture(); fx.env = { GOLEMS_WORKTREE_MIN_FREE_GB: "99999999" };
  const before = git(fx.repo, "worktree", "list", "--porcelain");
  const result = run(fx, "--apply");
  expect(result.status).not.toBe(0);
  expect(result.out).toContain("worktree creation refused");
  expect(git(fx.repo, "worktree", "list", "--porcelain")).toBe(before);
  expect(existsSync(live(fx))).toBe(false);
});

test("M1 window gate registers both T3 spellings and status reports absent config without writes", () => {
  const e = realManifest.hosts.mbp.find((e) => e.id === "m1-window-gate");
  expect(e.command).not.toContain("--fail-closed");
  for (const name of ["Bash", "mcp__t3-code__delegate_task", "mcp__t3_code__delegate_task"]) expect(new RegExp(e.matcher).test(name)).toBe(true);
  const seat = realManifest.hosts.client.find((e) => e.id === "m1-window-gate");
  expect(seat.command).toEndWith(" --mode seat");
  for (const name of ["Bash", "Write", "Edit", "MultiEdit", "NotebookEdit"]) expect(new RegExp(seat.matcher).test(name)).toBe(true);
  expect(realManifest.codex_hosts.client.find((e) => e.gate === "m1-window-gate")).toMatchObject({ matcher: "^Bash$", mode: "seat" });
  expect(realManifest.codex_hosts.mbp.find((e) => e.gate === "m1-window-gate").matcher).toBe("^Bash$");
  const fx = fixture();
  const manifest = manifestFor(); manifest.hosts.mbp.push(e);
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  const before = readFileSync(fx.settingsPath, "utf8");
  expect(run(fx, "--status").out).toContain("m1-window-gate unconfigured");
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
  expect(existsSync(path.join(fx.home, ".golems/m1-window-gate.json"))).toBe(false);
  manifest.hosts.mbp[manifest.hosts.mbp.length - 1] = seat;
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  expect(run(fx, "--status").out).toContain("m1-window-gate seat (procedure lock checked per call)");
});

// Two real Node copies (symlinks or shims would share one process.execPath) and
// a CLI runner that hands the child a small explicit environment.
function twoNodeCli(fx) {
  const runtime = spawnSync('node', ['-p', 'process.execPath'], { encoding: 'utf8' }).stdout.trim();
  const nodeA = path.join(fx.root, 'a/node');
  const nodeB = path.join(fx.root, 'b/node');
  for (const node of [nodeA, nodeB]) {
    mkdirSync(path.dirname(node));
    cpSync(runtime, node);
  }
  const cli = path.join(path.dirname(installer), 'install-hooks.sh');
  function invoke(node, ...args) {
    fx.env = { PATH: `${path.dirname(node)}:${process.env.PATH}` };
    const full = fixtureEnv(fx);
    const env = { GOLEMS_HEAVY_MAX_LOAD: '1000' };
    for (const key of ['HOME', 'PATH', 'CODEX_HOME', 'RATCHET_SKILL_CONFIG', 'GOLEMS_HEAVY_LOCK',
      'GOLEMS_HEAVY_MIN_FREE_GB', 'GOLEMS_WORKTREE_MIN_FREE_GB']) env[key] = full[key];
    const r = spawnSync('bash', [cli, '--repo', fx.repo, '--manifest', fx.manifest, '--host', fx.host ?? 'mbp', ...args],
      { env, encoding: 'utf8' });
    return { status: r.status, out: r.stdout + r.stderr };
  }
  return { nodeA, nodeB, invoke };
}

test('clone status with no clones in the home is unchanged whichever Node runs it', () => {
  const fx = fixture();
  const { nodeA, nodeB, invoke } = twoNodeCli(fx);
  const applied = invoke(nodeA, '--apply');
  expect(applied.status, applied.out).toBe(0);
  for (const node of [nodeA, nodeB]) {
    const status = invoke(node, '--status');
    expect(status.status, status.out).toBe(0);
    expect(status.out).toContain('boundary-prepush-drift=0 clones=0');
    expect(status.out).not.toContain('hook-node');
  }
  expect(existsSync(path.join(fx.home, '.claude/hooks/golems-hook-node.json'))).toBe(false);
});

test('clone status without any registered Node says so instead of crashing', () => {
  const fx = fixture({ ownerLayout: true, privateSuite: false });
  const { nodeA, nodeB, invoke } = twoNodeCli(fx);
  for (const node of [nodeA, nodeB]) {
    const status = invoke(node, '--status');
    expect(status.status, status.out).toBe(1);
    expect(status.out).toContain('hook-node BAD: no absolute shell-safe registered Node path');
    // Never falls back to checking the clones against the caller's Node.
    expect(status.out).toContain('boundary-prepush drift: invalid hook Node pin');
    expect(status.out).not.toMatch(/^\s+at /m);
  }
  expect(existsSync(path.join(fx.repo, '.git/golems-boundary-hooks'))).toBe(false);
});

test('clone status uses the registered Node across different CLI executables', () => {
  const fx = fixture({ ownerLayout: true, privateSuite: false });
  addWrappedStopHook(fx);
  const manifest = JSON.parse(readFileSync(fx.manifest, 'utf8'));
  manifest.hosts.m1 = manifest.hosts.mbp;
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  const { nodeA, nodeB, invoke } = twoNodeCli(fx);
  const registered = path.join(fx.root, 'bin/node');
  mkdirSync(path.dirname(registered));
  symlinkSync(nodeA, registered);
  fx.host = 'm1';
  const applied = invoke(registered, '--update', '--apply');
  expect(applied.status, applied.out).toBe(0);
  const hooks = path.join(fx.repo, '.git/golems-boundary-hooks');
  const push = path.join(hooks, 'pre-push');
  const commit = path.join(hooks, 'pre-commit');
  const record = path.join(fx.home, '.claude/hooks/golems-hook-node.json');
  expect(JSON.parse(readFileSync(record, 'utf8')).path).toBe(registered);
  const original = readFileSync(push, 'utf8');
  expect(original).toContain(`'${nodeA}'`);
  function check(exit, message) {
    const snapshot = () => [push, commit, record, fx.settingsPath].map(file =>
      existsSync(file) ? [readFileSync(file, 'utf8'), statSync(file).mtimeMs] : null);
    const before = snapshot();
    for (const node of [nodeA, nodeB]) {
      const status = invoke(node, '--status');
      expect(status.status, status.out).toBe(exit);
      expect(status.out).toContain(message);
      expect(snapshot()).toEqual(before);
    }
  }
  check(0, 'boundary-prepush-drift=0 clones=1');
  const reapplied = invoke(nodeB, '--apply');
  expect(reapplied.status, reapplied.out).toBe(0);
  expect(readFileSync(push, 'utf8')).toBe(original);
  const marker = path.join(fx.root, 'ran-wrapper');
  writeFileSync(push, `touch '${marker}'\n` + original);
  check(1, 'boundary-prepush-drift=1 clones=1');
  expect(existsSync(marker)).toBe(false);
  writeFileSync(push, original.replaceAll(nodeA, nodeB));
  const originalCommit = readFileSync(commit, 'utf8');
  writeFileSync(commit, originalCommit.replaceAll(nodeA, nodeB));
  check(1, 'boundary-prepush-drift=1 clones=1');
  writeFileSync(push, original);
  writeFileSync(commit, originalCommit);
  renameSync(commit, commit + '.saved');
  check(1, 'boundary-prepush-drift=1 clones=1');
  renameSync(commit + '.saved', commit);
  chmodSync(push, 0o644);
  check(1, 'boundary-prepush-drift=1 clones=1');
  chmodSync(push, 0o755);
  renameSync(registered, registered + '.saved');
  check(1, 'missing or not executable');
  renameSync(registered + '.saved', registered);
  renameSync(record, record + '.saved');
  check(0, 'boundary-prepush-drift=0 clones=1'); // Legacy absolute registration.
  writeFileSync(record, 'invalid');
  check(1, 'hook-node BAD: invalid Node record');
  renameSync(record + '.saved', record);
  const saved = JSON.parse(readFileSync(record, 'utf8'));
  expect(saved.executable).toBe(nodeA);
  // An older record without the executable, through the symlink.
  writeFileSync(record, JSON.stringify({ path: saved.path, version: saved.version }));
  check(0, 'boundary-prepush-drift=0 clones=1');
  writeFileSync(record, JSON.stringify({ ...saved, executable: path.join(fx.root, 'gone/node') }));
  check(1, 'missing or unusable; re-run --apply');
  // A damaged registration pointing at a managed wrapper is never run.
  const ran = path.join(fx.root, 'ran-commit-wrapper');
  const [shebang, ...rest] = originalCommit.split('\n');
  writeFileSync(commit, [shebang, `touch '${ran}'`, ...rest].join('\n'));
  const alias = path.join(fx.root, 'bin/commit-alias');
  symlinkSync(commit, alias);
  for (const target of [commit, alias]) {
    writeFileSync(record, JSON.stringify({ ...saved, path: target }));
    check(1, 'resolves into Git hook storage');
    writeFileSync(record, JSON.stringify({ ...saved, executable: target }));
    check(1, 'missing or unusable; re-run --apply');
  }
  expect(existsSync(ran)).toBe(false);
}, 120_000);

test('a registered shim that picks Node from PATH gives one clone answer', () => {
  const fx = fixture({ ownerLayout: true, privateSuite: false });
  const manifest = JSON.parse(readFileSync(fx.manifest, 'utf8'));
  manifest.hosts.m1 = manifest.hosts.mbp;
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  fx.host = 'm1';
  const { nodeA, nodeB, invoke } = twoNodeCli(fx);
  const shim = path.join(fx.root, 'shim/node');
  mkdirSync(path.dirname(shim));
  writeFileSync(shim, '#!/bin/sh\nexec node "$@"\n', { mode: 0o755 });
  const applied = invoke(nodeA, '--apply', '--node', shim);
  expect(applied.status, applied.out).toBe(0);
  const record = path.join(fx.home, '.claude/hooks/golems-hook-node.json');
  const saved = JSON.parse(readFileSync(record, 'utf8'));
  expect(saved).toEqual({ path: shim, version: saved.version, executable: nodeA });
  const hooks = path.join(fx.repo, '.git/golems-boundary-hooks');
  const wrappers = () => ['pre-push', 'pre-commit'].map(name => readFileSync(path.join(hooks, name), 'utf8'));
  const original = wrappers();
  const statusFromBoth = (exit, message) => {
    for (const node of [nodeA, nodeB]) {
      const status = invoke(node, '--status');
      expect(status.status, status.out).toBe(exit);
      expect(status.out).toContain(message);
    }
  };
  statusFromBoth(0, 'boundary-prepush-drift=0 clones=1');
  const reapplied = invoke(nodeB, '--apply');
  expect(reapplied.status, reapplied.out).toBe(0);
  expect(wrappers()).toEqual(original);
  expect(JSON.parse(readFileSync(record, 'utf8'))).toEqual(saved);
  statusFromBoth(0, 'boundary-prepush-drift=0 clones=1');
  // Without the recorded executable a script registration is never guessed at.
  writeFileSync(record, JSON.stringify({ path: shim, version: saved.version }));
  statusFromBoth(1, `${shim} is a script; re-run --apply`);
  // A recorded executable that is gone is resolved again by --apply.
  writeFileSync(record, JSON.stringify({ ...saved, executable: path.join(fx.root, 'gone/node') }));
  const repaired = invoke(nodeB, '--apply');
  expect(repaired.status, repaired.out).toBe(0);
  expect(JSON.parse(readFileSync(record, 'utf8')).executable).toBe(nodeB);
}, 120_000);

for (const hookName of ['pre-commit', 'pre-push']) {
test(`${hookName} clone installer status is red after removal and green after repair`, () => {
  const fx = fixture({ ownerLayout: true, privateSuite: false });
  fx.host = 'm1';
  const manifest = JSON.parse(readFileSync(fx.manifest, 'utf8'));
  manifest.hosts.m1 = manifest.hosts.mbp;
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  // No public/private suites exist in this synthetic clone; test wiring only.
  fx.env = { GOLEMS_HEAVY_MAX_LOAD: '1000' };
  const beforeInstall = run(fx, '--status');
  expect(beforeInstall.status).toBe(1);
  expect(beforeInstall.out).toContain('boundary-prepush drift:');
  const applied = run(fx, '--apply');
  expect(applied.status, applied.out).toBe(0);
  const hook = path.join(fx.repo, '.git/golems-boundary-hooks', hookName);
  expect(existsSync(hook)).toBe(true);
  const green = run(fx, '--status');
  expect(green.status, green.out).toBe(0);
  expect(green.out).toContain('boundary-prepush-drift=0');
  rmSync(hook);
  const red = run(fx, '--status');
  expect(red.status).not.toBe(0); expect(red.out).toContain('boundary-prepush-drift=1');
  const repairApply = run(fx, '--apply');
  expect(repairApply.status, repairApply.out).toBe(0);
  const repaired = run(fx, '--status');
  expect(repaired.out).toContain('boundary-prepush-drift=0');
  expect(repaired.status, repaired.out).toBe(0);
  // A newer checkout/master policy does not change this selected live pin.
  const policy = path.join(fx.repo, 'scripts/publish-boundary-policy.yaml');
  writeFileSync(policy, readFileSync(policy, 'utf8') + '\n# newer checkout policy revision\n');
  git(fx.repo, 'add', '.'); git(fx.repo, 'commit', '-qm', 'advance checkout policy');
  git(fx.repo, 'push', '-q', 'origin', 'HEAD:master');
  const selected = run(fx, '--status');
  expect(selected.status, selected.out).toBe(0);
  expect(selected.out).toContain('boundary-prepush-drift=0');
  // The clone wrapper itself must still match the selected policy version.
  writeFileSync(hook, readFileSync(hook, 'utf8') + '# actual clone drift\n');
  const changed = run(fx, '--status');
  expect(changed.status).toBe(1);
  expect(changed.out).toContain('boundary-prepush-drift=1');
}, 180_000);
}

test('custom clone hooks stay registered and an unresolved worktree disablement fails installer apply', () => {
  const fx = fixture({ ownerLayout: true, privateSuite: false });
  fx.host = 'm1';
  fx.env = { GOLEMS_HEAVY_MAX_LOAD: '1000' };
  const manifest = JSON.parse(readFileSync(fx.manifest, 'utf8'));
  manifest.hosts.m1 = manifest.hosts.mbp;
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  git(fx.repo, 'config', 'core.hooksPath', '.husky/_');
  const applied = run(fx, '--apply');
  expect(applied.status, applied.out).toBe(0);
  expect(git(fx.repo, 'config', '--get', 'core.hooksPath')).toBe('.husky/_');
  const green = run(fx, '--status');
  expect(green.status, green.out).toBe(0);
  expect(green.out).toContain('ok config-hooks');

  git(fx.repo, 'config', 'extensions.worktreeConfig', 'true');
  const wt = path.join(fx.root, 'linked');
  git(fx.repo, 'worktree', 'add', '--detach', '-q', wt);
  git(wt, 'config', '--worktree', 'hook.golems-boundary.enabled', 'false');
  const drift = run(fx, '--apply');
  expect(drift.status, drift.out).not.toBe(0);
  expect(drift.out).toContain('clone hook drift remains after apply');
}, 180_000);

test('scratch HOME fleet install never calls launchctl in the real user domain', () => {
  const fx = fixture();
  const manifest = manifestFor(); manifest.fleet_hosts = ['mbp'];
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  const fleet = path.join(fx.repo, 'scripts/fleet'); mkdirSync(fleet, { recursive: true });
  for (const name of ['worktree-sweeper']) {
    cpSync(path.join(here, `../fleet/com.golems.${name}.plist.template`), path.join(fleet, `com.golems.${name}.plist.template`));
  }
  git(fx.repo, 'add', '.'); git(fx.repo, 'commit', '-qm', 'fleet fixture'); git(fx.repo, 'push', '-q', 'origin', 'HEAD:master');
  const bin = path.join(fx.root, 'launchctl-bin'); mkdirSync(bin);
  const log = path.join(fx.root, 'launchctl.log');
  writeFileSync(path.join(bin, 'launchctl'), `#!/bin/sh\nprintf '%s\\n' "$*" >> '${log}'\n[ "$1" != print ]\n`, { mode: 0o755 });
  fx.env = { PATH: `${bin}:${process.env.PATH}` };
  const stableNode = path.join(bin, 'node');
  symlinkSync(spawnSync('node', ['-p', 'process.execPath'], { encoding: 'utf8' }).stdout.trim(), stableNode);
  const result = run(fx, '--apply', '--node', stableNode);
  expect(result.status, result.out).toBe(0);
  const calls = existsSync(log) ? readFileSync(log, 'utf8').trim().split('\n') : [];
  expect(calls.filter(call => call.startsWith('bootstrap '))).toEqual([]);
  expect(calls).toEqual([]);
  expect(result.out).toContain('fleet launchd: skipped');
  for (const name of ['worktree-sweeper']) {
    const wrapper = path.join(fx.home, '.local/lib/golems', 'Golems Worktree Sweeper');
    expect(readFileSync(path.join(fx.home, `Library/LaunchAgents/com.golems.${name}.plist`), 'utf8')).toContain(`<string>${wrapper}</string>`);
    expect(readFileSync(wrapper, 'utf8')).toContain(`exec '${stableNode}' "$@"`);
  }
  const status = run(fx, '--status', '--node', stableNode);
  expect(status.out).not.toContain('fleet job drift:');
}, 180_000);

test('fleet opt-in never aliases the retired M1 owner profile', () => {
  const fx = fixture(); fx.host = 'm1';
  const manifest = manifestFor(); manifest.fleet_hosts = ['m1'];
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  const result = run(fx);
  expect(result.status).not.toBe(0);
  expect(result.out).toContain('has no host "m1"');
});

test('shipped fleet hosts stay disabled pending a separate rollout', () => {
  expect(realManifest.fleet_hosts).toEqual([]);
});


test('owner update links the checkout catalog before receipt emission; dry-run does not write', () => {
  const fx = fixture();
  const dry = run(fx, '--update'); expect(dry.status).toBe(0); expect(dry.out).toContain('catalog skills: missing=3');
  expect(existsSync(path.join(fx.home, '.agents/skills/catalog-demo'))).toBe(false);
  const result = run(fx, '--update', '--apply'); expect(result.status).toBe(0);
  expect(result.out).toContain('catalog skills: linked=3');
  for (const root of ['.claude/skills', '.agents/skills', '.codex/skills']) {
    expect(realpathSync(path.join(fx.home, root, 'catalog-demo'))).toBe(path.join(fx.repo, 'skills/golem-powers/catalog-demo'));
  }
  expect(run(fx, '--update', '--apply').out).toContain('catalog skills: linked=0');
});
test('owner update refuses a foreign catalog entry before hook writes', () => {
  const fx = fixture();
  mkdirSync(path.join(fx.home, '.agents/skills/catalog-demo'), { recursive: true });
  const before = readFileSync(fx.settingsPath, 'utf8');
  const result = run(fx, '--update', '--apply');
  expect(result.status).not.toBe(0); expect(result.out).toContain('catalog-demo: existing entry');
  expect(result.out).not.toMatch(/\n\s+at |Error: .*existing entry/);
  expect(readFileSync(fx.settingsPath, 'utf8')).toBe(before);
  expect(existsSync(live(fx))).toBe(false);
});

test('owner catalog warning names checkout HEAD and selected hooks-live pin when they differ', () => {
  const fx = fixture();
  const pin = git(fx.repo, 'rev-parse', 'HEAD');
  git(fx.repo, 'commit', '--allow-empty', '-qm', 'checkout ahead of selected pin');
  const checkout = git(fx.repo, 'rev-parse', 'HEAD');
  const result = run(fx, '--update');
  expect(result.status).toBe(0);
  expect(result.out).toContain(`checkout HEAD=${checkout} hooks-live pin=${pin}; WARNING new skills link from the checkout`);
  expect(existsSync(path.join(fx.home, '.agents/skills/catalog-demo'))).toBe(false);
});

test('owner catalog apply failure is one named refusal and remains retryable', () => {
  const fx = fixture();
  const preload = path.join(fx.root, 'fail-catalog-link.cjs');
  writeFileSync(preload, `const fs = require('node:fs'); const original = fs.symlinkSync;
fs.symlinkSync = (target, at, ...args) => {
  if (at === ${JSON.stringify(path.join(fx.home, '.agents/skills/catalog-demo'))}) throw Error('catalog-demo: injected EACCES');
  return original(target, at, ...args);
}; require('node:module').syncBuiltinESMExports();`);
  fx.env = { NODE_OPTIONS: '--require=' + preload };
  const result = run(fx, '--update', '--apply');
  expect(result.status).toBe(1);
  expect(result.out.match(/^install-hooks: catalog-demo: injected EACCES$/gm)).toHaveLength(1);
  expect(result.out).not.toMatch(/\n\s+at |Error: catalog-demo/);
  expect(realpathSync(path.join(fx.home, '.claude/skills/catalog-demo'))).toBe(path.join(fx.repo, 'skills/golem-powers/catalog-demo'));
  fx.env = {};
  expect(run(fx, '--update', '--apply').status).toBe(0);
});
