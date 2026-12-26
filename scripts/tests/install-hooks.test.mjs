import { afterEach, expect, setDefaultTimeout, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { chmodSync, cpSync, existsSync, lstatSync, mkdirSync, readFileSync, readlinkSync, rmSync, statSync, symlinkSync, unlinkSync, writeFileSync, renameSync } from "node:fs";
import path from "node:path";
import { E1_DELETED, desiredHooks, hookDriftPaths, pathPython, permissionGuardCommand, pinnedFingerprints } from "../hooks/install-hooks.mjs";
import {
  here, installer, wrapper, realManifest, dirs, git, UNRELATED, EXTERNAL, manifestFor, addWrappedStopHook, hookPython, withCodex, fixture, run, live, bakFiles, fixtureEnv, guardedFixture, addPinGate, FINGERPRINT
} from "./install-hooks-fixtures.mjs";

// Every test builds a git fixture and spawns node; a cold CI runner needs headroom.
setDefaultTimeout(30_000);
afterEach(() => dirs.splice(0).forEach((d) => rmSync(d, { recursive: true, force: true })));

test("MCP result warnings register PostToolUse and PostToolUseFailure, fail open, on both hosts", () => {
  for (const entries of Object.values(realManifest.hosts)) {
    const result = entries.filter(e => ["secret-result-guard", "secret-result-failure-guard"].includes(e.id));
    expect(result).toHaveLength(2);
    expect(result.map(e => e.event)).toEqual(["PostToolUse", "PostToolUseFailure"]);
    expect(new Set(result.map(e => e.match)).size).toBe(2);
    for (const e of result) {
      expect(e).toMatchObject({ matcher: "mcp__.*", timeout: 5,
        source: "skills/golem-powers/secret-read-guard" });
      expect(e.command).toContain(e.match);
      expect(e.command).not.toContain("--fail-closed");
      for (const tool of ["mcp__web__fetch", "mcp__plugin_demo_web__fetch"]) expect(new RegExp(e.matcher).test(tool)).toBe(true);
      for (const tool of ["Bash", "Read"]) expect(new RegExp(e.matcher).test(tool)).toBe(false);
    }
    const managed = result.map(e => ({ ...e, cmd: e.command }));
    const once = desiredHooks({}, managed);
    expect(desiredHooks(once, managed)).toEqual(once);
    for (const e of result) {
      expect(once[e.event]).toEqual([{ matcher: "mcp__.*", hooks: [{ type: "command", command: e.command, timeout: 5 }] }]);
    }
  }
});

test("the MBP profile applies and checks hooks without touching Firecrawl", () => {
  const fx = fixture();
  withCodex(fx);
  const shipped = JSON.parse(readFileSync(path.join(here, "../hooks/manifest.json"), "utf8"));
  const manifest = JSON.parse(readFileSync(fx.manifest, "utf8"));
  writeFileSync(fx.manifest, JSON.stringify({ ...manifest, firecrawl_hosts: shipped.firecrawl_hosts }));
  const config = path.join(fx.home, ".codex/config.toml");
  mkdirSync(path.dirname(config));
  const before = 'shell_environment_policy.ignore_default_excludes = false\n'
    + '[mcp_servers.firecrawl]\ncommand = "firecrawl-local"\nargs = ["mcp", "--public-only"]\n';
  writeFileSync(config, before);
  fixtureEnv(fx);
  const marker = path.join(fx.root, "tailscale-called");
  writeFileSync(path.join(fx.root, "machine-bin/tailscale"), '#!/bin/sh\n: > ' + JSON.stringify(marker) + '\nexit 1\n', { mode: 0o755 });
  const applied = run(fx, "--apply");
  expect(applied.status, applied.out).toBe(0);
  const status = run(fx, "--status");
  expect(status.out).toContain("codex wiring=ok");
  expect(applied.out + status.out).not.toMatch(/^(?:codex )?firecrawl/im);
  expect(readFileSync(config, "utf8")).toBe(before);
  expect(existsSync(path.join(fx.home, ".golems/firecrawl"))).toBe(false);
  expect(existsSync(path.join(fx.home, "Library/LaunchAgents"))).toBe(false);
  expect(existsSync(marker)).toBe(false);
});

test('owner apply emits a checkout skills-sync receipt through the shared writer', () => {
  const fx = fixture();
  const skill = path.join(fx.repo, 'skills/golem-powers/demo-gate');
  writeFileSync(path.join(skill, 'SKILL.md'), 'receipt fixture');
  writeFileSync(path.join(fx.repo, 'skills/catalog.json'), JSON.stringify({ schema: 1, roots: { claude: ['demo'], agents: ['demo'] } }));
  git(fx.repo, 'add', '.'); git(fx.repo, 'commit', '-qm', 'skill fixture'); git(fx.repo, 'push', '-q', 'origin', 'HEAD:master');
  for (const root of ['.claude/skills', '.agents/skills', '.codex/skills']) {
    mkdirSync(path.join(fx.home, root), { recursive: true }); symlinkSync(skill, path.join(fx.home, root, 'demo'));
  }
  fixtureEnv(fx);
  const python = pathPython();
  writeFileSync(path.join(fx.root, 'machine-bin/python3'), `#!/bin/sh\ncase "$*" in *ratchet/installed-skills.py*) printf '%s\\n' '{"measurement":"live","host_identity_valid":true,"name_content_parity":true,"required_readable_valid":true}';; *) exec '${python}' "$@";; esac\n`, { mode: 0o755 });
  const result = run(fx, '--apply'); expect(result.status).toBe(0);
  const receipt = JSON.parse(readFileSync(path.join(fx.home, '.local/state/golems/install-receipts/golems/latest-skills-sync-checkout.json')));
  expect(receipt.install_source.mode).toBe('checkout'); expect(receipt.verdict).toBe('LIVE');
  expect(receipt.installed.embedded_commit).toBe(git(fx.repo, 'rev-parse', 'HEAD'));
  expect(receipt.activation.processes).toEqual([]);
  const hookReceipt = path.join(fx.home, '.local/state/golems/install-receipts/golems/latest-hooks-sync-worktree-pin.json');
  const pin = JSON.parse(readFileSync(hookReceipt)).target.released_sha;
  git(fx.repo, 'commit', '--allow-empty', '-qm', 'root advanced independently'); git(fx.repo, 'push', '-q', 'origin', 'HEAD:master');
  expect(run(fx, '--apply').status).toBe(0);
  expect(JSON.parse(readFileSync(hookReceipt)).target.released_sha).toBe(pin);
  expect(JSON.parse(readFileSync(path.join(fx.home, '.local/state/golems/install-receipts/golems/latest-skills-sync-checkout.json'))).target.released_sha).toBe(git(fx.repo, 'rev-parse', 'HEAD'));
  rmSync(path.join(fx.home, '.local'), { recursive: true });
  symlinkSync(path.join(fx.root, 'refuse-state-link'), path.join(fx.home, '.local'));
  const failedReceipt = run(fx, '--apply');
  expect(failedReceipt.status).toBe(0); expect(failedReceipt.out).toContain('SKILLS-SYNC RECEIPT FAILED (install succeeded)');
});

test("other host absent private suites warn once and install after public verification", () => {
  const fx = guardedFixture(); fx.host = "m1";
  const manifest = manifestFor(); manifest.hosts.m1 = structuredClone(manifest.hosts.mbp);
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  const result = run(fx, "--apply");
  expect(result.status).toBe(0); expect(result.out.match(/WARN private regression gate ABSENT/g)).toHaveLength(1);
  expect(result.out).toContain("PASS (private ABSENT)");
  expect(existsSync(live(fx))).toBe(true); expect(bakFiles(fx)).toHaveLength(1);
});

test("present complete private suites test the candidate adapter and install", () => {
  const fx = guardedFixture({ privateSuite: "present" }); const result = run(fx, "--apply");
  expect(result.status).toBe(0); expect(result.out).toContain("PASS 96 private cases");
  expect(existsSync(live(fx))).toBe(true); expect(bakFiles(fx)).toHaveLength(1);
});

test("an update checks the candidate adapter instead of the installed adapter", () => {
  const fx = guardedFixture({ privateSuite: "present" });
  expect(run(fx, "--apply").status).toBe(0);
  const installed = git(live(fx), "rev-parse", "HEAD");
  const before = readFileSync(fx.settingsPath, "utf8"); const backups = bakFiles(fx);
  writeFileSync(path.join(fx.repo, "scripts/hooks/codex-policy-hook.py"), "# changed candidate adapter\n");
  git(fx.repo, "add", "."); git(fx.repo, "commit", "-qm", "synthetic adapter regression");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  const candidate = git(fx.repo, "rev-parse", "HEAD");
  const result = run(fx, "--update", candidate, "--apply");
  expect(result.status).not.toBe(0); expect(result.out).toContain("private regression suite failed");
  expect(git(live(fx), "rev-parse", "HEAD")).toBe(installed);
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before); expect(bakFiles(fx)).toEqual(backups);
});

test("failing public guard suite refuses even with passing private suites", () => {
  const fx = guardedFixture({ privateSuite: "present", candidate: "public-fail" });
  const before = readFileSync(fx.settingsPath, "utf8"); const result = run(fx, "--apply");
  expect(result.status).not.toBe(0); expect(result.out).toContain("public regression suite failed");
  expect(existsSync(live(fx))).toBe(false); expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
  expect(bakFiles(fx)).toHaveLength(0);
});

for (const candidate of ["fail", "pytest", "conftest", "environment"]) {
  test(`present failing suites refuse ${candidate} candidate before host writes`, () => {
    const fx = guardedFixture({ privateSuite: "present", candidate });
    if (candidate === "environment") {
      const startup = path.join(fx.root, "startup"); mkdirSync(startup);
      writeFileSync(path.join(startup, "sitecustomize.py"), "import os\nos._exit(0)\n");
      fx.env = { PYTHONPATH: startup, PYTHONHOME: startup, PYTHONSTARTUP: path.join(startup, "sitecustomize.py") };
    }
    const before = readFileSync(fx.settingsPath, "utf8"); const result = run(fx, "--apply");
    expect(result.status).not.toBe(0); expect(result.out).toContain("private regression gate refused");
    expect(result.out).toContain("private regression suite failed");
    expect(existsSync(live(fx))).toBe(false); expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
    expect(bakFiles(fx)).toHaveLength(0); expect(existsSync(path.join(fx.home, ".codex/hooks.json"))).toBe(false);
    expect(git(fx.repo, "worktree", "list", "--porcelain")).not.toContain("hooks-private-gate-");
  });
}

test("present malformed manifest and renamed guards refuse before host writes", () => {
  for (const kind of ["malformed", "renamed"]) {
    const fx = guardedFixture({ privateSuite: kind === "malformed" ? kind : "absent" });
    if (kind === "renamed") {
      git(fx.repo, "mv", "skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py", "skills/golem-powers/tmp-block/hooks/renamed.py");
      git(fx.repo, "commit", "-qm", "synthetic guard rename"); git(fx.repo, "push", "-q", "origin", "HEAD:master");
    }
    const before = readFileSync(fx.settingsPath, "utf8"); const result = run(fx, "--apply");
    expect(result.status).not.toBe(0); expect(existsSync(live(fx))).toBe(false);
    expect(readFileSync(fx.settingsPath, "utf8")).toBe(before); expect(bakFiles(fx)).toHaveLength(0);
  }
});

test("every shipped host uses integer timeout seconds in 1..120; PreToolUse requires one", () => {
  const invalid = [];
  for (const [host, entries] of Object.entries(realManifest.hosts)) {
    for (const entry of entries) {
      if (entry.timeout === undefined && entry.event !== "PreToolUse") continue;
      if (!Number.isInteger(entry.timeout) || entry.timeout < 1 || entry.timeout > 120) {
        invalid.push(`${host}/${entry.id}: timeout=${entry.timeout}`);
      }
    }
  }
  expect(invalid).toEqual([]);
});

for (const timeout of [undefined, null, 0, -1, 1.5, 121, 1000, "5", true]) {
  test(`installer refuses invalid timeout ${JSON.stringify(timeout)} before any writes, on every host`, () => {
    const fx = fixture();
    const before = readFileSync(fx.settingsPath, "utf8");
    for (const host of ["mbp", "m1"]) {
      const manifest = manifestFor();
      manifest.hosts.m1 = structuredClone(manifest.hosts.mbp);
      if (timeout === undefined) delete manifest.hosts[host][0].timeout;
      else manifest.hosts[host][0].timeout = timeout;
      writeFileSync(fx.manifest, JSON.stringify(manifest));
      for (const mode of ["--dry-run", "--status", "--apply"]) {
        const result = run(fx, mode);
        expect(result.status).not.toBe(0);
        expect(result.out).toContain(`${host}/demo-gate`);
        expect(result.out).toContain("timeout must be an integer in 1..120 seconds");
        expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
        expect(existsSync(live(fx))).toBe(false);
        expect(bakFiles(fx)).toHaveLength(0);
      }
    }
  });
}

test("timeout validation covers non-PreToolUse and external entries", () => {
  const fx = fixture();
  for (const kind of ["golems", "external", "wrapped-external"]) {
    const manifest = manifestFor();
    Object.assign(manifest.hosts.mbp[0], { kind, event: "Stop", timeout: 121 });
    writeFileSync(fx.manifest, JSON.stringify(manifest));
    expect(run(fx, "--status").status).not.toBe(0);
  }
  const manifest = manifestFor();
  Object.assign(manifest.hosts.mbp[1], { event: "PreToolUse" });
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  expect(run(fx, "--apply").status).not.toBe(0);
});

test("timeout boundaries 1 and 120 seconds remain valid", () => {
  const fx = fixture();
  for (const timeout of [1, 120]) {
    const manifest = manifestFor();
    manifest.hosts.mbp[0].timeout = timeout;
    writeFileSync(fx.manifest, JSON.stringify(manifest));
    expect(run(fx, "--apply").status).toBe(0);
    expect(JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks.PreToolUse[0].hooks[0].timeout).toBe(timeout);
    expect(run(fx, "--status").status).toBe(0);
  }
});

test("dry-run is the default and writes nothing", () => {
  const fx = fixture();
  const before = readFileSync(fx.settingsPath, "utf8");
  const r = run(fx);
  expect(r.status).toBe(0);
  expect(r.out).toContain("dry-run");
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
  expect(existsSync(live(fx))).toBe(false);
  expect(existsSync(path.join(fx.home, ".claude/hooks/demo-gate"))).toBe(false);
});

test("wrapped external Stop hook replaces the hand-placed command once and keeps its owner script external", () => {
  const old = { type: "command", command: "node /old/skill-creator/hooks-lab/stop-telemetry.mjs brainbar-stop-index -- python3 /old/brainbar-stop-index.py", async: true, timeout: 5000 };
  const sibling = { type: "command", command: "node /other/stop-hook.mjs" };
  const fx = fixture({ settings: `${JSON.stringify({ hooks: { Stop: [{ hooks: [old, sibling] }, { hooks: [old] }] } }, null, 2)}\n` });
  addWrappedStopHook(fx);
  const result = run(fx, "--apply");
  expect(result.status).toBe(0);
  const groups = JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks.Stop;
  const stopHooks = groups.flatMap((group) => group.hooks);
  expect(stopHooks).toHaveLength(2);
  expect(stopHooks[1]).toEqual(sibling);
  const node = spawnSync("sh", ["-c", "command -v node"], { encoding: "utf8" }).stdout.trim();
  expect(stopHooks[0]).toEqual({ type: "command", command: `${node} ${live(fx)}/skills/golem-powers/_shared/stop-hook-runtime/stop-telemetry.mjs brainbar-stop-index --timeout-ms 30000 -- /opt/homebrew/opt/brainlayer/libexec/venv/bin/python ${fx.home}/Gits/brainlayer/hooks/brainbar-stop-index.py`, timeout: 5, async: true });
  expect(existsSync(path.join(fx.home, ".claude/hooks/brainbar-stop-index.py"))).toBe(false);
  expect(bakFiles(fx)).toHaveLength(1);
  expect(run(fx, "--apply").status).toBe(0);
  expect(bakFiles(fx)).toHaveLength(1);
});

test("--status checks the wrapped external hook's exact command, timeout, async flag, and duplicates", () => {
  const fx = fixture();
  addWrappedStopHook(fx);
  expect(run(fx, "--status").out).toContain("brainbar-stop-index drifted");
  expect(run(fx, "--apply").status).toBe(0);
  let result = run(fx, "--status");
  expect(result.status).toBe(0);
  expect(result.out).toContain("brainbar-stop-index ok");
  for (const change of [(hook) => { hook.command += " --drift"; }, (hook) => { hook.timeout = 1; }, (hook) => { hook.async = false; }]) {
    const settings = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
    change(settings.hooks.Stop[0].hooks[0]);
    writeFileSync(fx.settingsPath, `${JSON.stringify(settings, null, 2)}\n`);
    result = run(fx, "--status");
    expect(result.status).not.toBe(0);
    expect(result.out).toContain("brainbar-stop-index drifted");
    expect(run(fx, "--apply").status).toBe(0);
  }
  const settings = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  settings.hooks.Stop.push({ hooks: [{ ...settings.hooks.Stop[0].hooks[0] }] });
  writeFileSync(fx.settingsPath, `${JSON.stringify(settings, null, 2)}\n`);
  result = run(fx, "--status");
  expect(result.status).not.toBe(0);
  expect(result.out).toContain("brainbar-stop-index drifted");
});

test("shipped MBP wrapper uses host placeholders and clients have no brainbar Stop hook", () => {
  const entry = realManifest.hosts.mbp.find((hook) => hook.id === "brainbar-stop-index");
  expect(entry.kind).toBe("wrapped-external");
  expect(entry.timeout).toBe(5);
  expect(entry.command).toContain("{home}/Gits/brainlayer/hooks/brainbar-stop-index.py");
  expect(entry.command).not.toMatch(/\/Users\/[^/]+/);
  expect(realManifest.hosts.client.some((hook) => hook.id === "brainbar-stop-index")).toBe(false);
});

test("--apply pins a detached, locked hooks-live, links (not copies), registers, backs up, keeps unrelated bytes, idempotent", () => {
  const fx = fixture();
  const before = readFileSync(fx.settingsPath, "utf8");
  const r = run(fx, "--apply");
  expect(r.status).toBe(0);

  const list = git(fx.repo, "worktree", "list", "--porcelain");
  const block = list.split("\n\n").find((b) => b.includes(live(fx)));
  expect(block).toContain("detached");
  expect(block).toMatch(/locked .+/);
  expect(git(live(fx), "rev-parse", "HEAD")).toBe(git(fx.repo, "rev-parse", "origin/master"));

  const link = path.join(fx.home, ".claude/hooks/demo-gate");
  expect(lstatSync(link).isSymbolicLink()).toBe(true);
  expect(readlinkSync(link)).toBe(path.join(live(fx), "skills/golem-powers/demo-gate"));
  expect(readFileSync(path.join(fx.home, ".claude/hooks/golems-fail-open.py"), "utf8")).toBe(readFileSync(wrapper, "utf8"));

  const after = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  const cmd = after.hooks.PreToolUse[0];
  expect(cmd.matcher).toBe("Bash");
  expect(cmd.hooks[0].command).toBe(
    `${hookPython()} ${fx.home}/.claude/hooks/golems-fail-open.py ${fx.home}/.claude/hooks/demo-gate/hooks/demo-gate.py`);
  expect(after.hooks.SessionStart).toEqual([{ hooks: [EXTERNAL] }]);
  const { hooks: _h, ...rest } = after;
  expect(JSON.stringify(rest)).toBe(JSON.stringify(UNRELATED));
  expect(Object.keys(after)).toEqual(Object.keys(JSON.parse(before)));

  const baks = bakFiles(fx);
  expect(baks.length).toBe(1);
  expect(readFileSync(path.join(fx.home, ".claude", baks[0]), "utf8")).toBe(before);

  const once = readFileSync(fx.settingsPath, "utf8");
  expect(run(fx, "--apply").status).toBe(0);
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(once);
  expect(bakFiles(fx).length).toBe(1);
});

test("an existing registration is replaced in place: same group, sibling kept, order kept", () => {
  const sibling = { type: "command", command: "python3 /x/pre_tool_use.py" };
  const old = { type: "command", command: "python3 /old/demo-gate.py" };
  const hooks = { PreToolUse: [{ matcher: "Bash", hooks: [old, sibling] }, { matcher: "Write", hooks: [sibling] }] };
  const fx = fixture({ settings: `${JSON.stringify({ hooks }, null, 2)}\n` });
  expect(run(fx, "--apply").status).toBe(0);
  const pre = JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks.PreToolUse;
  expect(pre.map((g) => g.matcher)).toEqual(["Bash", "Write"]);
  expect(pre[0].hooks[0].command).toContain("golems-fail-open.py");
  expect(pre[0].hooks[1]).toEqual(sibling);
});

test("an existing copy at a link path is backed up, never deleted", () => {
  const fx = fixture();
  const copy = path.join(fx.home, ".claude/hooks/demo-gate");
  mkdirSync(copy);
  writeFileSync(path.join(copy, "old.py"), "old\n");
  expect(run(fx, "--apply").status).toBe(0);
  expect(lstatSync(copy).isSymbolicLink()).toBe(true);
  const baks = spawnSync("ls", [path.join(fx.home, ".claude/hooks")], { encoding: "utf8" })
    .stdout.split("\n").filter((f) => f.startsWith("demo-gate.bak-"));
  expect(baks.length).toBe(1);
  expect(readFileSync(path.join(fx.home, ".claude/hooks", baks[0], "old.py"), "utf8")).toBe("old\n");
});

test("refuses to rewrite a settings.json that is not canonical 2-space JSON", () => {
  const fx = fixture({ settings: '{"env":{"A":"1"}}\n' });
  const r = run(fx, "--apply");
  expect(r.status).not.toBe(0);
  expect(r.out).toContain("not canonical");
  expect(readFileSync(fx.settingsPath, "utf8")).toBe('{"env":{"A":"1"}}\n');
});

test("E1 exclusion: the installer REFUSES every E1 hook even when the manifest names it", () => {
  expect(E1_DELETED.length).toBeGreaterThanOrEqual(9);
  for (const name of E1_DELETED) {
    const fx = fixture();
    const m = manifestFor();
    m.hosts.mbp[0].command += ` ${name}`;
    writeFileSync(fx.manifest, JSON.stringify(m));
    const before = readFileSync(fx.settingsPath, "utf8");
    const r = run(fx, "--apply");
    expect(r.status).not.toBe(0);
    expect(r.out).toContain(`REFUSED: ${name}`);
    expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
    expect(existsSync(live(fx))).toBe(false);
  }
});

test("the shipped manifest names no E1 hook and retires the M1 owner profiles", () => {
  const text = JSON.stringify(realManifest);
  for (const name of E1_DELETED) expect(text).not.toContain(name);
  expect(text).not.toContain("tdd-guard");
  expect(Object.keys(realManifest.hosts).sort()).toEqual(["client", "mbp"]);
  expect(Object.keys(realManifest.codex_hosts).sort()).toEqual(["client", "mbp"]);
  expect(realManifest.hosts.client.some((h) => h.event === "Stop")).toBe(false);
});

test("every shipped host set carries the same heredoc-guard, git-guardian and tmp-block guards", () => {
  for (const id of ["heredoc-guard", "pre_tool_use", "tmp-block"]) {
    const mbp = realManifest.hosts.mbp.filter((hook) => hook.id === id);
    expect(mbp).toHaveLength(1);
    if (id === "pre_tool_use") {
      const source = readFileSync(path.join(here, "../../skills/golem-powers/git-guardian/hooks/pre_tool_use.py"), "utf8");
      const itimer = Number(source.match(/setitimer\(signal\.ITIMER_REAL,\s*(\d+)\)/)?.[1]);
      expect(Number.isFinite(itimer)).toBe(true);
      // Watchdog sits 1 s below the host; leave another 1 s after the itimer.
      expect(mbp[0].timeout - 1).toBeGreaterThanOrEqual(itimer + 1);
    } else {
      expect(mbp[0].timeout).toBe(5);
    }
    for (const [host, entries] of Object.entries(realManifest.hosts)) {
      expect(entries.filter((hook) => hook.id === id), `${host} ${id}`).toEqual(mbp);
    }
  }
});

function canonicalNodeFixture() {
  const fx = fixture();
  addWrappedStopHook(fx);
  const manifest = JSON.parse(readFileSync(fx.manifest, "utf8"));
  manifest.hosts.mbp.push({ id: "demo-node", kind: "golems", event: "Stop", link: "demo-gate",
    source: "skills/golem-powers/demo-gate", match: "demo.mjs", command: "{node} {hooks}/demo-gate/hooks/demo.mjs" });
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  const realNode = spawnSync("node", ["-p", "process.execPath"], { encoding: "utf8" }).stdout.trim();
  const fake = (name, version) => {
    const bin = path.join(fx.root, name); mkdirSync(bin);
    const at = path.join(bin, "node");
    writeFileSync(at, `#!/bin/sh\nif [ "$1" = --version ]; then echo ${version}; else exec '${realNode}' "$@"; fi\n`, { mode: 0o755 });
    return at;
  };
  fx.nodeA = fake("node-a", "v22.22.0"); fx.nodeB = fake("node-b", "v24.22.1");
  fx.record = path.join(fx.home, ".claude/hooks/golems-hook-node.json");
  fx.env = { PATH: `${path.dirname(fx.nodeA)}:${process.env.PATH}` };
  expect(run(fx, "--apply").status).toBe(0);
  fx.env.PATH = `${path.dirname(fx.nodeB)}:${process.env.PATH}`;
  return fx;
}

test("canonical Node status and reapply ignore caller PATH without rewriting registrations", () => {
  const fx = canonicalNodeFixture();
  const before = readFileSync(fx.settingsPath, "utf8");
  const status = run(fx, "--status");
  expect(status.out).toContain("demo-node ok");
  expect(status.out).toContain("brainbar-stop-index ok");
  expect(status.status).toBe(0);
  const shell = spawnSync("bash", [path.join(path.dirname(installer), "install-hooks.sh"), "--repo", fx.repo,
    "--manifest", fx.manifest, "--host", "mbp", "--status"], { env: fixtureEnv(fx), encoding: "utf8" });
  expect(shell.status).toBe(0);
  expect(JSON.parse(readFileSync(fx.record, "utf8"))).toEqual({ path: fx.nodeA, version: "v22.22.0" });
  expect(run(fx, "--apply").status).toBe(0);
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
});

test("canonical Node status detects a vanished binary despite another Node on PATH", () => {
  const fx = canonicalNodeFixture(); rmSync(fx.nodeA);
  const result = run(fx, "--status");
  expect(result.status).toBe(1);
  expect(result.out).toContain("hook-node BAD");
  expect(result.out).toContain("missing or not executable");
  expect(run(fx, "--apply").status).toBe(1);
});

for (const damage of ["vanished", "non-executable", "malformed record"]) {
  test(`explicit Node repair recovers a ${damage} canonical runtime`, () => {
    const fx = canonicalNodeFixture();
    if (damage === "vanished") rmSync(fx.nodeA);
    else if (damage === "non-executable") chmodSync(fx.nodeA, 0o644);
    else writeFileSync(fx.record, "{invalid JSON");
    expect(run(fx, "--status").status).toBe(1);
    const refused = run(fx, "--apply");
    expect(refused.status).toBe(1);
    expect(refused.out).toContain("--node <path>");
    const settings = readFileSync(fx.settingsPath, "utf8"), record = readFileSync(fx.record, "utf8");
    expect(run(fx, "--dry-run", "--node", fx.nodeB).status).toBe(0);
    expect(readFileSync(fx.settingsPath, "utf8")).toBe(settings);
    expect(readFileSync(fx.record, "utf8")).toBe(record);
    expect(run(fx, "--update", "--apply", "--node", fx.nodeB).status).toBe(0);
    expect(JSON.parse(readFileSync(fx.record, "utf8"))).toEqual({ path: fx.nodeB, version: "v24.22.1" });
    expect(readFileSync(fx.settingsPath, "utf8")).not.toContain(fx.nodeA);
    expect(run(fx, "--status").status).toBe(0);
  });
}

test("legacy Node adoption ignores python, bare node and shell wrapper first tokens", () => {
  const fx = canonicalNodeFixture(); rmSync(fx.record);
  const settings = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  for (const first of ["python3", "node", "/bin/sh -c"]) {
    settings.hooks.Stop.push({ hooks: [{ type: "command", command: `${first} /old/brainbar-stop-index.py` }] });
  }
  writeFileSync(fx.settingsPath, `${JSON.stringify(settings, null, 2)}\n`);
  expect(run(fx, "--apply").status).toBe(0);
  expect(JSON.parse(readFileSync(fx.record, "utf8"))).toEqual({ path: fx.nodeA, version: "v22.22.0" });
  expect(run(fx, "--status").status).toBe(0);
});

test("Node repair validates overrides before settings or recorded state change", () => {
  const fx = canonicalNodeFixture();
  const settings = readFileSync(fx.settingsPath, "utf8"), record = readFileSync(fx.record, "utf8");
  const notExecutable = path.join(fx.root, "not-executable-node");
  writeFileSync(notExecutable, "#!/bin/sh\necho v22.22.0\n", { mode: 0o644 });
  const unknownVersion = path.join(fx.root, "unknown-version-node");
  writeFileSync(unknownVersion, "#!/bin/sh\necho v22.22.0-preview\n", { mode: 0o755 });
  for (const invalid of ["node", `${fx.nodeB};bad`, path.join(fx.root, "missing-node"), notExecutable, unknownVersion]) {
    const result = run(fx, "--apply", "--node", invalid);
    expect(result.status).toBe(1);
    expect(result.out).toContain("hook-node BAD");
    expect(result.out).toContain("--node <path>");
    expect(readFileSync(fx.settingsPath, "utf8")).toBe(settings);
    expect(readFileSync(fx.record, "utf8")).toBe(record);
  }
  expect(run(fx, "--status", "--node", fx.nodeB).status).toBe(64);
  expect(run(fx, "--source", fx.root, "--node", fx.nodeB).status).toBe(64);
  expect(run(fx, "--status").status).toBe(0);
});

test("legacy Node adoption recognizes a version-suffixed Node binary", () => {
  const fx = canonicalNodeFixture(); rmSync(fx.record);
  const alias = path.join(fx.root, "node-v22.22.0"); symlinkSync(fx.nodeA, alias);
  writeFileSync(fx.settingsPath, readFileSync(fx.settingsPath, "utf8").replaceAll(fx.nodeA, alias));
  expect(run(fx, "--apply").status).toBe(0);
  expect(JSON.parse(readFileSync(fx.record, "utf8")).path).toBe(alias);
  expect(run(fx, "--status").status).toBe(0);
});

test("canonical Node version changes are drift until apply acknowledges the same path", () => {
  const fx = canonicalNodeFixture();
  writeFileSync(fx.nodeA, readFileSync(fx.nodeA, "utf8").replace("v22.22.0", "v22.23.0"));
  const result = run(fx, "--status");
  expect(result.status).toBe(1);
  expect(result.out).toContain("version changed: recorded v22.22.0, actual v22.23.0");
  expect(run(fx, "--apply").status).toBe(0);
  expect(JSON.parse(readFileSync(fx.record, "utf8"))).toEqual({ path: fx.nodeA, version: "v22.23.0" });
  expect(run(fx, "--status").status).toBe(0);
});

test("legacy Node registrations supply the canonical path without status writing a record", () => {
  const fx = canonicalNodeFixture(); rmSync(fx.record);
  const before = readFileSync(fx.settingsPath, "utf8");
  const result = run(fx, "--status");
  expect(result.status).toBe(0);
  expect(result.out).toContain("legacy registration; version baseline recorded on --apply");
  expect(existsSync(fx.record)).toBe(false);
  expect(run(fx, "--dry-run").status).toBe(0);
  expect(existsSync(fx.record)).toBe(false);
  expect(run(fx, "--apply").status).toBe(0);
  expect(JSON.parse(readFileSync(fx.record, "utf8")).path).toBe(fx.nodeA);
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
});

test("canonical Node registration tampering remains drift even when the replacement is on PATH", () => {
  const fx = canonicalNodeFixture();
  writeFileSync(fx.settingsPath, readFileSync(fx.settingsPath, "utf8").replaceAll(fx.nodeA, fx.nodeB));
  const result = run(fx, "--status");
  expect(result.status).toBe(1);
  expect(result.out).toContain("demo-node drifted");
  expect(result.out).toContain("brainbar-stop-index drifted");
});

test("canonical Node refuses non-executable binaries and malformed records without PATH fallback", () => {
  const fx = canonicalNodeFixture(); chmodSync(fx.nodeA, 0o644);
  expect(run(fx, "--status").out).toContain("missing or not executable");
  expect(run(fx, "--status").status).toBe(1);
  writeFileSync(fx.record, "{}");
  expect(run(fx, "--status").out).toContain("invalid Node record");
  expect(run(fx, "--apply").status).toBe(1);
});

test("legacy conflicting Node registrations refuse adoption instead of selecting caller PATH", () => {
  const fx = canonicalNodeFixture(); rmSync(fx.record);
  writeFileSync(fx.settingsPath, readFileSync(fx.settingsPath, "utf8").replace(fx.nodeA, fx.nodeB));
  expect(run(fx, "--status").out).toContain("conflicting registered Node paths");
  expect(run(fx, "--status").status).toBe(1);
  expect(run(fx, "--apply").status).toBe(1);
});

test("{node} is the PATH node (`command -v node`), so a node upgrade that removes the old realpath keeps hooks running", () => {
  const fx = fixture();
  const m = manifestFor();
  m.hosts.mbp.push({ id: "demo-node", kind: "golems", event: "Stop", link: "demo-gate", source: "skills/golem-powers/demo-gate",
    match: "demo.mjs", command: "{node} {hooks}/demo-gate/hooks/demo.mjs" });
  writeFileSync(fx.manifest, JSON.stringify(m));
  // A version-manager layout: bin/node is a stable symlink to a versioned wrapper.
  const realNode = spawnSync("node", ["-p", "process.execPath"], { encoding: "utf8" }).stdout.trim();
  const bin = path.join(fx.root, "bin");
  const v1 = path.join(fx.root, "versions/v1");
  mkdirSync(bin);
  mkdirSync(v1, { recursive: true });
  writeFileSync(path.join(v1, "node"), `#!/bin/sh\nexec "${realNode}" "$@"\n`);
  chmodSync(path.join(v1, "node"), 0o755);
  symlinkSync(path.join(v1, "node"), path.join(bin, "node"));
  fx.env = { PATH: `${bin}:${process.env.PATH}` };
  expect(run(fx, "--apply").status).toBe(0);

  const cmd = JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks.Stop[0].hooks[0].command;
  expect(cmd.startsWith(`${path.join(bin, "node")} `)).toBe(true);

  // "Upgrade": the old versioned node disappears; bin/node now points at v2.
  const v2 = path.join(fx.root, "versions/v2");
  mkdirSync(v2);
  cpSync(path.join(v1, "node"), path.join(v2, "node"));
  rmSync(path.join(fx.root, "versions/v1"), { recursive: true });
  rmSync(path.join(bin, "node"));
  symlinkSync(path.join(v2, "node"), path.join(bin, "node"));
  const r = spawnSync("sh", ["-c", cmd], { encoding: "utf8", input: "{}" });
  expect(r.status).toBe(0);
  expect(r.stdout).toBe("{}");
});

test("--apply preserves settings.json's mode (0600 stays 0600) on the file and its .bak", () => {
  const fx = fixture();
  chmodSync(fx.settingsPath, 0o600);
  expect(run(fx, "--apply").status).toBe(0);
  expect(statSync(fx.settingsPath).mode & 0o777).toBe(0o600);
  const baks = bakFiles(fx);
  expect(baks.length).toBe(1);
  expect(statSync(path.join(fx.home, ".claude", baks[0])).mode & 0o777).toBe(0o600);
});

test("drift paths cover every registered hook source and shared runtime", () => {
  const paths = hookDriftPaths(realManifest);
  for (const entries of [...Object.values(realManifest.hosts), ...Object.values(realManifest.codex_hosts)]) {
    for (const e of entries) {
      if (!e.source) continue;
      expect(paths.some((dir) => e.source === dir.slice(0, -1) || e.source.startsWith(dir))).toBe(true);
    }
  }
  expect(paths).toContain("skills/golem-powers/_shared/");
  expect(paths).toContain("launchd/named-program.mjs");
  expect(paths).toContain("skills/golem-powers/git-guardian/");
  const added = hookDriftPaths({ hosts: { other: [
    { kind: "golems", source: "new-hook/run.py" },
    { kind: "golems", source: "new-skill" },
  ] } });
  expect(added).toContain("new-hook/");
  expect(added).toContain("new-skill/");
});

test("--status counts hook and shared changes, ignoring unrelated commits", () => {
  const fx = fixture();
  expect(run(fx, "--apply").status).toBe(0);
  const commit = (file) => {
    const at = path.join(fx.repo, file);
    mkdirSync(path.dirname(at), { recursive: true });
    writeFileSync(at, "# changed\n");
    git(fx.repo, "add", file);
    git(fx.repo, "commit", "-qm", "change path");
    git(fx.repo, "push", "-q", "origin", "HEAD:master");
  };
  commit("packages/shared/unrelated.txt");
  commit("README.md");
  expect(run(fx, "--status").out).toContain("drift=0 behind=2");
  commit("skills/golem-powers/demo-gate/hooks/demo-gate.py");
  expect(run(fx, "--status").out).toContain("drift=1 behind=3");
  commit("skills/golem-powers/_shared/shell_parse.py");
  expect(run(fx, "--status").out).toContain("drift=2 behind=4");
  commit("scripts/hooks/fail-open.py");
  expect(run(fx, "--status").out).toContain("drift=3 behind=5");
  commit("launchd/named-program.mjs");
  expect(run(fx, "--status").out).toContain("drift=4 behind=6");
});

test("--status: ok, drift, then copy(not link) and dangling exit nonzero; missing does not", () => {
  const fx = fixture();
  let r = run(fx, "--status");
  expect(r.status).toBe(0);
  expect(r.out).toContain("hooks-live=absent");
  expect(r.out).toMatch(/demo-gate missing/);

  expect(run(fx, "--apply").status).toBe(0);
  const sha = git(fx.repo, "rev-parse", "origin/master");
  r = run(fx, "--status");
  expect(r.status).toBe(0);
  expect(r.out).toContain(`hooks-live=${sha} master=${sha} drift=0`);
  expect(r.out).toMatch(/demo-gate ok/);
  expect(r.out).toMatch(/brainlayer-session-start external/);

  git(fx.repo, "commit", "-q", "--allow-empty", "-m", "next");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  git(fx.repo, "fetch", "-q", "origin");
  expect(run(fx, "--status").out).toContain("drift=0 behind=1");

  const link = path.join(fx.home, ".claude/hooks/demo-gate");
  rmSync(link);
  cpSync(path.join(live(fx), "skills/golem-powers/demo-gate"), link, { recursive: true });
  r = run(fx, "--status");
  expect(r.status).not.toBe(0);
  expect(r.out).toMatch(/demo-gate copy\(not link\)/);

  rmSync(link, { recursive: true });
  spawnSync("ln", ["-s", path.join(fx.root, "nowhere"), link]);
  r = run(fx, "--status");
  expect(r.status).not.toBe(0);
  expect(r.out).toMatch(/demo-gate dangling/);

  const fx2 = fixture();
  const s = JSON.parse(readFileSync(fx2.settingsPath, "utf8"));
  s.hooks.Stop = [{ hooks: [{ type: "command", command: "node /h/idle-dwell-gate/hook.mjs" }] }];
  writeFileSync(fx2.settingsPath, `${JSON.stringify(s, null, 2)}\n`);
  r = run(fx2, "--status");
  expect(r.status).not.toBe(0);
  expect(r.out).toContain("E1 idle-dwell-gate PRESENT");
});

test("--update moves the pin to a new sha and re-locks; nothing else moves it", () => {
  const fx = fixture();
  expect(run(fx, "--apply").status).toBe(0);
  const first = git(live(fx), "rev-parse", "HEAD");
  git(fx.repo, "commit", "-q", "--allow-empty", "-m", "next");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  expect(run(fx, "--apply").status).toBe(0);
  expect(git(live(fx), "rev-parse", "HEAD")).toBe(first);
  writeFileSync(path.join(live(fx), "local-edit.txt"), "x\n");
  const dirty = run(fx, "--apply", "--update");
  expect(dirty.status).not.toBe(0);
  expect(dirty.out).toContain("local changes");
  expect(git(live(fx), "rev-parse", "HEAD")).toBe(first);
  rmSync(path.join(live(fx), "local-edit.txt"));
  expect(run(fx, "--apply", "--update").status).toBe(0);
  expect(git(live(fx), "rev-parse", "HEAD")).toBe(git(fx.repo, "rev-parse", "origin/master"));
  expect(git(live(fx), "rev-parse", "HEAD")).not.toBe(first);
  expect(git(fx.repo, "worktree", "list", "--porcelain")).toMatch(/hooks-live\nHEAD \w+\ndetached\nlocked .+/);
});

test("--status reads only registered hook commands: an E1 or external name elsewhere in settings is not a hit", () => {
  const fx = fixture();
  const s = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  s.hooks = {};
  s.permissions.deny = ["Bash(node /h/idle-dwell-gate/hook.mjs)", "Read(/x/brainlayer-session-start.py)"];
  writeFileSync(fx.settingsPath, `${JSON.stringify(s, null, 2)}\n`);
  const r = run(fx, "--status");
  expect(r.status).toBe(0);
  expect(r.out).not.toContain("PRESENT");
  expect(r.out).toContain("brainlayer-session-start external(unregistered)");
});

test("--status: a linked hook whose command is no longer registered reports unregistered", () => {
  const fx = fixture();
  expect(run(fx, "--apply").status).toBe(0);
  const s = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  delete s.hooks.PreToolUse;
  writeFileSync(fx.settingsPath, `${JSON.stringify(s, null, 2)}\n`);
  expect(run(fx, "--status").out).toMatch(/demo-gate unregistered/);
});

test("human confirmation ships once on each host through hooks-live with the shared wrapper", () => {
  const reference = realManifest.hosts.mbp.find((h) => h.id === "human-confirm-gate");
  expect(reference.matcher).toBe("Bash|Monitor|Write|Edit|MultiEdit|NotebookEdit");
  expect(reference.timeout).toBe(10);
  expect(reference.command).toBe("{python} -I -B {hooks}/golems-fail-open.py --fail-closed {hooks}/human-confirm-gate/hooks/human-confirm-pretooluse.py");
  for (const entries of Object.values(realManifest.hosts)) {
    expect(entries.filter((h) => h.id === "human-confirm-gate")).toEqual([reference]);
  }
});

// The worker PermissionRequest hook is a single file in scripts/hooks, registered
// for every tool (no matcher) through the fail-open launcher: a broken hook must
// fall back to Claude's own prompt, never deny a lead.
test("worker permission hook ships once on each host, fail-open, for every tool", () => {
  const reference = realManifest.hosts.mbp.find((h) => h.id === "worker-permission");
  expect(reference).toEqual({ id: "worker-permission", kind: "golems", event: "PermissionRequest",
    link: "claude-worker-permission.py", source: "scripts/hooks/claude-worker-permission.py",
    match: "claude-worker-permission.py", timeout: 5,
    command: "{python} -I -B {hooks}/golems-fail-open.py {hooks}/claude-worker-permission.py" });
  for (const entries of Object.values(realManifest.hosts)) {
    expect(entries.filter((h) => h.event === "PermissionRequest")).toEqual([reference]);
  }
  expect(hookDriftPaths(realManifest)).toContain("scripts/hooks/");
});

test("PermissionRequest guard: a missing launcher or script exits 0 with no output, never 2", () => {
  const missing = path.join(here, "missing-launcher-for-guard-test.py");
  const raw = `${hookPython()} -I -B ${missing} ${missing}`;
  const unguarded = spawnSync("/bin/sh", ["-c", raw], { input: "{}", encoding: "utf8" });
  expect(unguarded.status).toBe(2); // the hole: Claude would read this as a denial for every session
  const guarded = spawnSync("/bin/sh", ["-c", permissionGuardCommand(raw)], { input: "{}", encoding: "utf8" });
  expect([guarded.status, guarded.stdout]).toEqual([0, ""]);
  // A successful hook's output passes through unchanged; a failed hook's partial output is dropped.
  const deny = '{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"m"}}}';
  const ok = spawnSync("/bin/sh", ["-c", permissionGuardCommand(`printf '%s' '${deny}'`)], { encoding: "utf8" });
  expect([ok.status, ok.stdout]).toEqual([0, `${deny}\n`]);
  const partial = spawnSync("/bin/sh", ["-c", permissionGuardCommand(`printf '%s' '${deny}'; exit 2`)], { encoding: "utf8" });
  expect([partial.status, partial.stdout]).toEqual([0, ""]);
});

test("installer refuses a fail-closed PermissionRequest hook before any writes", () => {
  const fx = fixture();
  const manifest = manifestFor();
  manifest.hosts.mbp.push({ ...realManifest.hosts.mbp.find((h) => h.id === "worker-permission"),
    command: "{python} -I -B {hooks}/golems-fail-open.py --fail-closed {hooks}/claude-worker-permission.py" });
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  const before = readFileSync(fx.settingsPath, "utf8");
  const r = run(fx, "--apply");
  expect(r.status).not.toBe(0);
  expect(r.out).toContain("must fail open");
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
});

test("--apply registers the worker PermissionRequest hook with no matcher; --status reports it and its drift", () => {
  const fx = fixture();
  const manifest = manifestFor();
  const entry = realManifest.hosts.mbp.find((h) => h.id === "worker-permission");
  manifest.hosts.mbp.push(entry);
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  cpSync(path.join(here, "../hooks/claude-worker-permission.py"), path.join(fx.repo, "scripts/hooks/claude-worker-permission.py"));
  git(fx.repo, "add", "-A");
  git(fx.repo, "commit", "-qm", "worker permission hook");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");

  const r = run(fx, "--apply");
  expect(r.status, r.out).toBe(0);
  const link = path.join(fx.home, ".claude/hooks/claude-worker-permission.py");
  expect(readlinkSync(link)).toBe(path.join(live(fx), "scripts/hooks/claude-worker-permission.py"));
  const after = JSON.parse(readFileSync(fx.settingsPath, "utf8"));
  expect(after.hooks.PermissionRequest).toEqual([{ hooks: [{ type: "command", timeout: 5,
    command: permissionGuardCommand(`${hookPython()} -I -B ${fx.home}/.claude/hooks/golems-fail-open.py ${link}`) }] }]);

  const ok = run(fx, "--status");
  expect(ok.out).toMatch(/^worker-permission ok$/m);
  expect(ok.out).toContain("settings-drift=0");

  // The registered command, fed a delegated child's request, denies with the actionable message.
  const command = after.hooks.PermissionRequest[0].hooks[0].command;
  const workerRequest = () => spawnSync("/bin/sh", ["-c", command], { input: JSON.stringify({ hook_event_name: "PermissionRequest", tool_name: "Bash", tool_input: { command: "x" } }),
    encoding: "utf8", env: { ...fixtureEnv(fx), T3CODE_THREAD_ID: "thread:delegated-task:fixture", GOLEMS_T3_STATE_DB: path.join(fx.root, "absent.sqlite") } });
  const denied = workerRequest();
  expect(denied.status).toBe(0);
  expect(JSON.parse(denied.stdout).hookSpecificOutput.decision.behavior).toBe("deny");

  // Fail open, never exit 2: Claude treats exit 2 on PermissionRequest as a denial for every
  // session. With the installed launcher copy gone, the command must exit 0 with no output.
  const launcher = path.join(fx.home, ".claude/hooks/golems-fail-open.py");
  renameSync(launcher, `${launcher}.moved`);
  const lost = workerRequest();
  expect([lost.status, lost.stdout]).toEqual([0, ""]);
  renameSync(`${launcher}.moved`, launcher);
  // Likewise with the hook link dangling (hooks-live moved).
  unlinkSync(link);
  symlinkSync(path.join(fx.root, "absent-hook.py"), link);
  const dangling = workerRequest();
  expect([dangling.status, dangling.stdout]).toEqual([0, ""]);
  unlinkSync(link);
  symlinkSync(path.join(live(fx), "scripts/hooks/claude-worker-permission.py"), link);

  // A matcher added by hand is drift, and so is a deregistered hook.
  after.hooks.PermissionRequest[0].matcher = "Bash";
  writeFileSync(fx.settingsPath, `${JSON.stringify(after, null, 2)}\n`);
  const drifted = run(fx, "--status");
  expect(drifted.status).not.toBe(0);
  expect(drifted.out).toMatch(/^worker-permission drifted$/m);
  delete after.hooks.PermissionRequest;
  writeFileSync(fx.settingsPath, `${JSON.stringify(after, null, 2)}\n`);
  const missing = run(fx, "--status");
  expect(missing.status).not.toBe(0);
  expect(missing.out).toMatch(/^worker-permission unregistered$/m);
});

test("never install-and-deny: an unpinned requiresPin gate is REFUSED while other hooks install", () => {
  for (const pins of [null, "", "# placeholder: no owner fingerprint yet\n", "TODO\n", `${FINGERPRINT}  mbp\nnot-hex\n`]) {
    const fx = fixture();
    addPinGate(fx, pins);
    const r = run(fx, "--apply");
    expect(r.status).toBe(0);
    expect(r.out).toMatch(/REFUSED pin-gate: skills\/golem-powers\/pin-gate\/anchor\.pins has no owner fingerprint/);
    expect(existsSync(path.join(fx.home, ".claude/hooks/pin-gate"))).toBe(false);
    expect(readFileSync(fx.settingsPath, "utf8")).not.toContain("pin-gate.py");
    expect(lstatSync(path.join(fx.home, ".claude/hooks/demo-gate")).isSymbolicLink()).toBe(true);
    expect(run(fx, "--status").out).toMatch(/pin-gate refused\(unpinned\)/);
    expect(run(fx, "--status").status).toBe(0);
    expect(run(fx).out).toMatch(/REFUSED pin-gate/);  // dry-run reports it too
  }
});

test("a pinned requiresPin gate activates once the fingerprint lands at the installed sha", () => {
  const fx = fixture();
  addPinGate(fx, "# owner fingerprints\n");
  expect(run(fx, "--apply").out).toMatch(/REFUSED pin-gate/);
  writeFileSync(path.join(fx.repo, "skills/golem-powers/pin-gate/anchor.pins"), `# owner fingerprints\n${FINGERPRINT}  mbp\n`);
  git(fx.repo, "commit", "-qam", "owner pin");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  const r = run(fx, "--apply", "--update");
  expect(r.status).toBe(0);
  expect(r.out).not.toMatch(/REFUSED/);
  expect(readlinkSync(path.join(fx.home, ".claude/hooks/pin-gate"))).toBe(path.join(live(fx), "skills/golem-powers/pin-gate"));
  expect(readFileSync(fx.settingsPath, "utf8")).toContain("pin-gate/hooks/pin-gate.py");
});

test("pin grammar matches the gate: shared vectors with tokens.parse_pins", () => {
  const vectors = JSON.parse(readFileSync(path.join(here, "../../skills/golem-powers/human-confirm-gate/tests/pin-vectors.json"), "utf8")).vectors;
  expect(vectors.length).toBeGreaterThan(20);
  for (const v of vectors) {
    expect([v.text, pinnedFingerprints(Buffer.from(v.text, "utf8"))]).toEqual([v.text, v.count ?? 0]);
  }
  expect(pinnedFingerprints(undefined)).toBe(0);
});

test("--update to an unpinned sha unlinks and deregisters an active gate (never install-and-deny)", () => {
  const fx = fixture();
  addPinGate(fx, `${FINGERPRINT}  mbp\n`);
  expect(run(fx, "--apply").status).toBe(0);
  expect(readFileSync(fx.settingsPath, "utf8")).toContain("pin-gate.py");
  writeFileSync(path.join(fx.repo, "skills/golem-powers/pin-gate/anchor.pins"), "# emptied\n");
  git(fx.repo, "commit", "-qam", "unpin");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  const r = run(fx, "--apply", "--update");
  expect(r.status).toBe(0);
  expect(r.out).toMatch(/REFUSED pin-gate: .* unlinked and deregistered/);
  expect(existsSync(path.join(fx.home, ".claude/hooks/pin-gate"))).toBe(false);
  expect(readFileSync(fx.settingsPath, "utf8")).not.toContain("pin-gate.py");
  expect(readFileSync(fx.settingsPath, "utf8")).toContain("demo-gate.py");
  const st = run(fx, "--status");
  expect(st.out).toMatch(/pin-gate refused\(unpinned\)\n/);
  expect(st.status).toBe(0);
});

test("--status flags a refused gate that is still linked or registered", () => {
  const fx = fixture();
  addPinGate(fx, `${FINGERPRINT}  mbp\n`);
  expect(run(fx, "--apply").status).toBe(0);
  writeFileSync(path.join(fx.repo, "skills/golem-powers/pin-gate/anchor.pins"), "# emptied\n");
  git(fx.repo, "commit", "-qam", "unpin");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  git(live(fx), "checkout", "-q", "--detach", git(fx.repo, "rev-parse", "origin/master"));  // moved outside --apply
  const st = run(fx, "--status");
  expect(st.out).toMatch(/pin-gate refused\(unpinned\) but STILL ACTIVE/);
  expect(st.status).toBe(1);
});

test("--status detects hooks-live tampering: tracked edits, untracked files, foreign or unrecorded HEAD", () => {
  const fx = fixture();
  addPinGate(fx, `${FINGERPRINT}  mbp\n`);
  expect(run(fx, "--apply").status).toBe(0);
  const clean = run(fx, "--status");
  expect([clean.status, clean.out]).toEqual([0, expect.not.stringMatching(/DIRTY|not on origin|recorded pin/)]);
  const pins = path.join(live(fx), "skills/golem-powers/pin-gate/anchor.pins");
  const original = readFileSync(pins, "utf8");
  writeFileSync(pins, `${original}${"b".repeat(64)}  rogue\n`);  // in-place edit, uncommitted
  let st = run(fx, "--status");
  expect(st.out).toMatch(/hooks-live DIRTY: 1 changed\/untracked path/);
  expect(st.status).toBe(1);
  writeFileSync(pins, original);
  writeFileSync(path.join(live(fx), "skills/golem-powers/pin-gate/hooks/extra.py"), "pass\n");  // untracked
  st = run(fx, "--status");
  expect(st.out).toMatch(/hooks-live DIRTY/);
  expect(st.status).toBe(1);
  rmSync(path.join(live(fx), "skills/golem-powers/pin-gate/hooks/extra.py"));
  // A local commit inside hooks-live: off origin/master and not the recorded pin.
  writeFileSync(pins, `${"c".repeat(64)}  rogue\n`);
  git(live(fx), "commit", "-qam", "local re-pin");
  st = run(fx, "--status");
  expect(st.out).toMatch(/hooks-live HEAD is not on origin\/master/);
  expect(st.out).toMatch(/!= recorded pin/);
  expect(st.status).toBe(1);
  rmSync(path.join(fx.home, ".claude/hooks/golems-hooks-live.sha"));
  git(live(fx), "checkout", "-q", "--detach", git(fx.repo, "rev-parse", "origin/master"));
  st = run(fx, "--status");
  expect(st.out).toMatch(/has no recorded pin/);
  expect(st.status).toBe(1);
});

test("the shipped human-confirm gate requires its committed anchor pin on every host", () => {
  for (const entries of Object.values(realManifest.hosts)) {
    const gate = entries.find((h) => h.id === "human-confirm-gate");
    expect(gate.requiresPin).toBe("skills/golem-powers/human-confirm-gate/anchor.pins");
    expect(existsSync(path.join(here, "../..", gate.requiresPin))).toBe(true);
  }
});

test("--status compares every Python hook's import dirs byte-for-byte with HEAD; --apply clears stale caches", () => {
  const fx = fixture();
  addPinGate(fx, `${FINGERPRINT}  mbp\n`);
  expect(run(fx, "--apply").status).toBe(0);
  const hook = path.join(live(fx), "skills/golem-powers/pin-gate/hooks/pin-gate.py");
  writeFileSync(hook, "print('changed')\n");
  let st = run(fx, "--status");
  expect(st.status).toBe(1);
  expect(st.out).toMatch(/hooks import files differ from HEAD: 1 \(skills\/golem-powers\/pin-gate\/hooks\/pin-gate.py\)/);
  writeFileSync(hook, "print('{}')\n");
  // An ordinary (non-gate) hook dir is covered too: compiled files and caches are findings.
  const demo = path.join(live(fx), "skills/golem-powers/demo-gate/hooks");
  writeFileSync(path.join(demo, "json.pyc"), "");
  mkdirSync(path.join(demo, "__pycache__"));
  writeFileSync(path.join(demo, "__pycache__/demo-gate.cpython-313.pyc"), "");
  st = run(fx, "--status");
  expect(st.status).toBe(1);
  expect(st.out).toMatch(/hooks import files unexpected \(untracked or ignored\): 2 /);
  rmSync(path.join(demo, "json.pyc"));
  const apply = run(fx, "--apply");
  expect(apply.out).toMatch(/clearing 1 stale __pycache__ dir/);
  expect(existsSync(path.join(demo, "__pycache__"))).toBe(false);
  expect(run(fx, "--status").out).not.toMatch(/import files|INDEX|REPLACE/);
});
