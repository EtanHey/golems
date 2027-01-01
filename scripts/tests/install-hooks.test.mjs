import { boundaryFiles } from "../ci/boundary-clones.mjs";
import { Database } from "bun:sqlite";
import { afterAll, afterEach, expect, setDefaultTimeout, test as register } from "bun:test";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import {
  chmodSync, cpSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readlinkSync, realpathSync, rmSync,
  statSync, symlinkSync, unlinkSync, writeFileSync, renameSync, readdirSync,
} from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  E1_DELETED, desiredHooks, hookDriftPaths, MIN_HOOK_PYTHON, REPAIR_REASON, failClosedCommand, pathPython, permissionGuardCommand, pinnedFingerprints, resolveHookPython,
} from "../hooks/install-hooks.mjs";

// Every test builds a git fixture and spawns node; a cold CI runner needs headroom.
setDefaultTimeout(30_000);

const part = process.env.INSTALL_HOOKS_PART;
if (part !== undefined && part !== "1/2" && part !== "2/2") {
  throw new Error("Invalid INSTALL_HOOKS_PART: expected 1/2 or 2/2");
}
let index = 0;
const mine = () => part === undefined || index++ % 2 === (part === "1/2" ? 0 : 1);
function test(...args) {
  if (mine()) register(...args);
}
test.each = rows => (...args) => rows.forEach(row => mine() && register.each([row])(...args));

const here = path.dirname(fileURLToPath(import.meta.url));
const installer = path.join(here, "..", "hooks", "install-hooks.mjs");
const wrapper = path.join(here, "..", "hooks", "fail-open.py");
const realManifest = JSON.parse(readFileSync(path.join(here, "..", "hooks", "manifest.json"), "utf8"));
// Copy the cross-directory dependencies of the standalone installer fixtures.
const sourceRoot = path.resolve(here, "../..");
const launchdSupport = JSON.parse(readFileSync(path.join(sourceRoot, 'scripts/release/shipped-paths.json'), 'utf8')).support.filter(file => file.startsWith('launchd/'));
const installerSupport = [...launchdSupport, 'skills/golem-powers/golem-install/scripts/codex-env-scrub.mjs', 'scripts/hooks/retired-hooks.mjs'];
function copyInstallerSupport(destinationRoot) {
  for (const file of installerSupport) {
    mkdirSync(path.dirname(path.join(destinationRoot, file)), { recursive: true });
    cpSync(path.join(sourceRoot, file), path.join(destinationRoot, file));
  }
}

const dirs = [];
let seedRoot;
afterAll(() => {
  if (seedRoot) rmSync(seedRoot, { recursive: true, force: true });
});
afterEach(() => dirs.splice(0).forEach((d) => rmSync(d, { recursive: true, force: true })));

const git = (cwd, ...args) => {
  const r = spawnSync("git", ["-c", "user.name=F", "-c", "user.email=f@localhost", ...args],
    { cwd, encoding: "utf8", env: { PATH: process.env.PATH, HOME: cwd } });
  if (r.status !== 0) throw new Error(`git ${args.join(" ")}: ${r.stderr}`);
  return r.stdout.trim();
};

const UNRELATED = { $schema: "x", env: { A: "1" }, permissions: { allow: ["Bash(ls)"] } };
const EXTERNAL = { type: "command", command: "python3 /elsewhere/brainlayer-session-start.py", timeout: 2000 };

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

test("command guard replaces its old file matcher and keeps shell and SQL", () => {
  const entry = realManifest.hosts.mbp.find(e => e.id === "block-dangerous-commands");
  const managed = { ...entry, cmd: entry.command };
  const old = desiredHooks({}, [{ ...managed, matcher: "Bash|Write|Edit|mcp__supabase__execute_sql" }]);
  const plan = desiredHooks(old, [managed]);
  expect(plan.PreToolUse).toHaveLength(1);
  for (const tool of ["Bash", "mcp__supabase__execute_sql", "Edit", "Write"]) {
    const calls = plan.PreToolUse.filter(group => new RegExp(group.matcher).test(tool)).flatMap(group => group.hooks);
    expect(calls).toHaveLength(["Edit", "Write"].includes(tool) ? 0 : 1);
  }
  expect(desiredHooks(plan, [managed])).toEqual(plan);
});

test("misplaced commands leave foreign handlers and both declared events intact", () => {
  const cmd = "/fixture/demo.py";
  const managed = ["PreToolUse", "PostToolUse"].map(event => ({ event, match: cmd, cmd }));
  const ours = { type: "command", command: cmd };
  const foreign = { type: "command", command: "echo " + cmd };
  const declared = [{ extra: "preserve", hooks: [ours] }];
  const hooks = desiredHooks({ PreToolUse: declared, Stop: [{ matcher: "x", hooks: [ours, foreign] }] }, managed);
  expect(hooks.Stop).toEqual([{ matcher: "x", hooks: [foreign] }]);
  expect(hooks.PreToolUse).toEqual(declared);
  expect(hooks.PostToolUse).toEqual([{ hooks: [ours] }]);
  expect(desiredHooks(hooks, managed)).toEqual(hooks);
});

test("apply moves stale managed commands and status accepts two declared events", () => {
  const fx = fixture();
  const manifest = manifestFor();
  const entries = manifest.hosts.mbp;
  entries.push({ ...entries[0], id: "second", event: "PostToolUse" });
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  expect(run(fx, "--apply").status).toBe(0);
  const settings = JSON.parse(readFileSync(fx.settingsPath));
  const moved = settings.hooks.PreToolUse[0].hooks[0];
  delete settings.hooks.PreToolUse;
  settings.hooks.Stop = [{ hooks: [{ ...moved, command: moved.command + " --old" }, EXTERNAL] }];
  writeFileSync(fx.settingsPath, JSON.stringify(settings, null, 2) + "\n");
  expect(run(fx, "--apply").status).toBe(0);
  const { hooks } = JSON.parse(readFileSync(fx.settingsPath));
  expect(hooks.Stop).toEqual([{ hooks: [EXTERNAL] }]);
  for (const event of ["PreToolUse", "PostToolUse"]) expect(hooks[event]).toEqual([{ matcher: "Bash", hooks: [moved] }]);
  const status = run(fx, "--status");
  expect(status.status, status.out).toBe(0);
  expect(status.out).toContain("settings-drift=0");
});

function manifestFor() {
  return {
    hosts: {
      mbp: [
        { id: "demo-gate", kind: "golems", event: "PreToolUse", matcher: "Bash", link: "demo-gate",
          source: "skills/golem-powers/demo-gate", match: "demo-gate.py", timeout: 5,
          command: "{python} {hooks}/golems-fail-open.py {hooks}/demo-gate/hooks/demo-gate.py" },
        { id: "brainlayer-session-start", kind: "external", event: "SessionStart", match: "brainlayer-session-start.py" },
      ],
    },
  };
}

function addWrappedStopHook(fx) {
  const manifest = manifestFor();
  manifest.hosts.mbp.push({ id: "brainbar-stop-index", kind: "wrapped-external", owner: "brainlayer",
    event: "Stop", match: "brainbar-stop-index.py", timeout: 5, async: true,
    command: "{node} {live}/skills/golem-powers/_shared/stop-hook-runtime/stop-telemetry.mjs brainbar-stop-index -- /opt/homebrew/opt/brainlayer/libexec/venv/bin/python {home}/Gits/brainlayer/hooks/brainbar-stop-index.py" });
  writeFileSync(fx.manifest, JSON.stringify(manifest));
}

// The interpreter the installer pins on this machine (same resolution, same PATH).
function hookPython() {
  const resolved = resolveHookPython({ pathPython: pathPython() });
  if (!resolved) throw new Error("no acceptable hook interpreter on this machine");
  return resolved.python;
}

function withCodex(fx) {
  const entries = ["tmp-block", "git-guardian"].map((gate) => ({ gate, source: "scripts/hooks/codex-policy-hook.py",
    matcher: "^(Bash|apply_patch)$", timeout: 10 }));
  writeFileSync(fx.manifest, JSON.stringify({ ...manifestFor(), codex_hosts: { mbp: entries, m1: entries } }));
}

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

// A fake interpreter that answers the installer's version probe only.
function fakePython(fx, name, version) {
  const bin = path.join(fx.root, "fake-python"); mkdirSync(bin, { recursive: true });
  const at = path.join(bin, name);
  writeFileSync(at, `#!/bin/sh\nprintf '%s\\n' '${version}'\n`, { mode: 0o755 });
  return at;
}

function buildSeed(root) {
  const origin = path.join(root, "origin.git");
  const repo = path.join(root, "golems");
  git(root, "init", "-q", "--bare", "-b", "master", origin);
  git(root, "clone", "-q", origin, repo);
  mkdirSync(path.join(repo, "skills/golem-powers/demo-gate/hooks"), { recursive: true });
  writeFileSync(path.join(repo, "skills/golem-powers/demo-gate/SKILL.md"), "fixture");
  mkdirSync(path.join(repo, "skills/golem-powers/catalog-demo"), { recursive: true });
  writeFileSync(path.join(repo, "skills/golem-powers/catalog-demo/SKILL.md"), "catalog fixture");
  writeFileSync(path.join(repo, "skills/catalog.json"), JSON.stringify({ schema: 1, roots: { claude: ['catalog-demo'], agents: ['catalog-demo'] } }));
  const linker = path.join(repo, 'skills/golem-powers/golem-install/scripts');
  mkdirSync(linker, { recursive: true });
  for (const file of ['repoint-skills.mjs', 'vendor-skills.mjs']) {
    cpSync(path.join(sourceRoot, 'skills/golem-powers/golem-install/scripts', file), path.join(linker, file));
  }
  writeFileSync(path.join(repo, "skills/golem-powers/demo-gate/hooks/demo-gate.py"), "print('{}')\n");
  writeFileSync(path.join(repo, "skills/golem-powers/demo-gate/hooks/demo.mjs"), "process.stdout.write('{}');\n");
  mkdirSync(path.join(repo, "scripts/hooks"), { recursive: true });
  cpSync(wrapper, path.join(repo, "scripts/hooks/fail-open.py"));
  writeFileSync(path.join(repo, "scripts/hooks/codex-policy-hook.py"), "# synthetic candidate adapter\n");
  cpSync(path.join(here, "../hooks/codex-gate.sh"), path.join(repo, "scripts/hooks/codex-gate.sh"));
  for (const file of boundaryFiles) {
    mkdirSync(path.dirname(path.join(repo, file)), { recursive: true });
    cpSync(path.join(here, '../..', file), path.join(repo, file));
  }
  copyInstallerSupport(repo);
  git(repo, "add", ".");
  git(repo, "commit", "-qm", "seed");
  git(repo, "push", "-q", "origin", "HEAD:master");
}

function fixture({ settings, privateSuite = true, ownerLayout = false } = {}) {
  const scratch = path.join(here, "../../docs.local/install-hooks-fixtures");
  mkdirSync(scratch, { recursive: true });
  if (!seedRoot) {
    const seed = realpathSync(mkdtempSync(path.join(scratch, "seed-")));
    // A failed build belongs to this test. Only keep a complete seed until afterAll.
    dirs.push(seed);
    buildSeed(seed);
    dirs.pop();
    seedRoot = seed;
  }
  const root = realpathSync(mkdtempSync(path.join(scratch, "install-hooks-")));
  dirs.push(root);
  const origin = path.join(root, "origin.git");
  const home = path.join(root, "home");
  // ownerLayout: the repo sits at ~/Gits/golems, where the recovery hint points.
  const repo = ownerLayout ? path.join(home, "Gits/golems") : path.join(root, "golems");
  mkdirSync(path.dirname(repo), { recursive: true });
  // Copy both object stores independently. A local clone can hardlink objects.
  cpSync(path.join(seedRoot, "origin.git"), origin, { recursive: true });
  cpSync(path.join(seedRoot, "golems"), repo, { recursive: true });
  git(repo, "remote", "set-url", "origin", origin);
  mkdirSync(path.join(home, ".claude/hooks"), { recursive: true });
  const text = settings ?? `${JSON.stringify({ ...UNRELATED, hooks: { SessionStart: [{ hooks: [EXTERNAL] }] } }, null, 2)}\n`;
  writeFileSync(path.join(home, ".claude/settings.json"), text);
  const manifest = path.join(root, "manifest.json");
  writeFileSync(manifest, JSON.stringify(manifestFor()));
  if (privateSuite) {
    const privateRoot = path.join(repo, "docs.local/private-guard-suites"); mkdirSync(privateRoot, { recursive: true });
    const file = path.join(privateRoot, "test_fixture.py");
    writeFileSync(file, "import pytest\nparametrize=pytest.mark.parametrize\n@parametrize('i',range(96))\ndef test_fixture(i):\n    assert i >= 0\n");
    writeFileSync(path.join(privateRoot, "manifest.json"), JSON.stringify({version:2, expectedCases:96,
      fixtures:[{path:file,sha256:createHash("sha256").update(readFileSync(file)).digest("hex")}],dependencies:[]}));
  }
  return { root, repo, home, manifest, settingsPath: path.join(home, ".claude/settings.json") };
}

test("installer fixtures reuse one seed with independent files and origins", () => {
  const a = fixture();
  const seed = seedRoot;
  expect(seed).toBeDefined();
  const b = fixture({ ownerLayout: true });
  expect(seedRoot).toBe(seed);
  const catalog = "skills/catalog.json";
  const file = fx => path.join(fx.repo, catalog);
  const original = readFileSync(file(a), "utf8");
  const initial = git(a.repo, "rev-parse", "HEAD");
  function origin(fx) {
    const bare = path.join(fx.root, "origin.git");
    expect(realpathSync(bare)).toBe(bare);
    expect(git(fx.repo, "remote", "get-url", "--all", "origin")).toBe(bare);
    expect(git(fx.repo, "remote", "get-url", "--push", "--all", "origin")).toBe(bare);
    return bare;
  }
  const remote = origin(a);
  writeFileSync(file(a), "{}\n");
  git(a.repo, "commit", "-qm", "only A", "--", catalog);
  git(a.repo, "push", "-q", "origin", "HEAD:master");
  expect(git(remote, "show", "master:" + catalog)).toBe("{}");

  const c = fixture({ privateSuite: false });
  expect(seedRoot).toBe(seed);
  expect(new Set([a, b, c].map(fx => statSync(file(fx)).ino)).size).toBe(3);
  for (const fx of [b, c]) {
    expect(readFileSync(file(fx), "utf8")).toBe(original);
    expect(git(fx.repo, "rev-parse", "HEAD")).toBe(initial);
    expect(git(origin(fx), "rev-parse", "master")).toBe(initial);
  }
  writeFileSync(file(b), "only B");
  expect(readFileSync(file(a), "utf8")).toBe("{}\n");
  expect(readFileSync(file(c), "utf8")).toBe(original);
});

function run(fx, ...args) {
  const env = fixtureEnv(fx);
  const r = spawnSync("node", [installer, "--repo", fx.repo, "--manifest", fx.manifest, "--host", fx.host ?? "mbp", ...args], {
    encoding: "utf8", env,
  });
  return { status: r.status, out: `${r.stdout}${r.stderr}` };
}

const live = (fx) => path.join(fx.repo, ".worktrees/hooks-live");
const bakFiles = (fx) => spawnSync("ls", [path.join(fx.home, ".claude")], { encoding: "utf8", env: { PATH: process.env.PATH } }).stdout
  .split("\n").filter((f) => f.startsWith("settings.json.bak-"));

function fixtureEnv(fx) {
  const env = { PATH: process.env.PATH, HOME: fx.home, CODEX_HOME: path.join(fx.home, ".codex"),
    RATCHET_SKILL_CONFIG: path.join(fx.home, 'fixture-parity-not-configured.json'),
    GOLEMS_HEAVY_LOCK: path.join(fx.root, "fixture-heavy.lock"),
    GOLEMS_HEAVY_MIN_FREE_GB: "0", GOLEMS_WORKTREE_MIN_FREE_GB: "0", ...(fx.env ?? {}) };
  // The parent suite owns the real mutex; nested synthetic installs use fixture-only state.
  delete env.GOLEMS_HEAVY_SUITE_HELD;
  const bin = path.join(fx.root, "machine-bin"); mkdirSync(bin, { recursive: true });
  // macOS can SIGKILL an executed script after an in-place rewrite; use a fresh inode.
  const scutil = path.join(bin, "scutil");
  writeFileSync(scutil + '.new', `#!/bin/sh\nprintf '%s\\n' '${fx.machine ?? (fx.host === "m1" ? "Locals-MacBook-Pro" : "MacBook-Pro")}'\n`, { mode: 0o755 });
  renameSync(scutil + '.new', scutil);
  env.PATH = `${bin}:${env.PATH}`;
  return env;
}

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

function guardedFixture({ privateSuite = "absent", candidate = "pass" } = {}) {
  const fx = fixture({ privateSuite: false });
  const guards = ["skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py",
    "skills/golem-powers/git-guardian/git_safety.py", "skills/golem-powers/_shared/shell_parse.py",
    "scripts/hooks/codex-policy-hook.py"];
  for (const name of guards) {
    const file = path.join(fx.repo, name); mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, "# synthetic candidate adapter\n");
  }
  for (const name of ["skills/golem-powers/_shared/tests/test_public.py",
    "skills/golem-powers/tmp-block/tests/test_public.py", "skills/golem-powers/tmp-block/hooks/tests/test_public.py",
    "skills/golem-powers/git-guardian/tests/test_public.py", "skills/golem-powers/git-guardian/hooks/tests/test_public.py",
    "scripts/tests/test_codex_policy_hook.py", "scripts/tests/test_codex_policy_parity.py"]) {
    const file = path.join(fx.repo, name); mkdirSync(path.dirname(file), { recursive: true });
    const unique = file.endsWith("test_public.py") ? file.replace("test_public.py", "test_public_" + name.split("/").slice(2, -1).join("_") + ".py") : file;
    writeFileSync(unique, "import os\nfrom pathlib import Path\ndef test_public(tmp_path):\n" +
      "    home=Path(os.environ['HOME'])\n    for parent in tmp_path.parents:\n" +
      "        if parent == home: break\n        assert not (parent/'.git').exists(), 'fixture inherited an enclosing repository'\n");
  }
  if (candidate === "public-fail") writeFileSync(path.join(fx.repo, "scripts/tests/test_codex_policy_hook.py"), "def test_public():\n    assert False\n");
  if (candidate !== "pass" && candidate !== "public-fail") writeFileSync(path.join(fx.repo, "FAIL_ME"), "synthetic failure");
  if (candidate === "pytest") writeFileSync(path.join(fx.repo, "pytest.py"),
    "import sys\np=sys.argv[sys.argv.index('--junitxml')+1]\nopen(p,'w').write('<testsuite tests=\"96\">'+'<testcase/>'*96+'</testsuite>')\n");
  if (candidate === "conftest") writeFileSync(path.join(fx.repo, "conftest.py"),
    "def pytest_collection_modifyitems(items):\n    for item in items: item._obj=lambda: None\n");
  git(fx.repo, "add", "."); git(fx.repo, "commit", "-qm", "synthetic guarded source");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  if (privateSuite !== "absent") {
    const root = path.join(fx.repo, "docs.local/private-guard-suites"); mkdirSync(root, { recursive: true });
    const file = path.join(root, "test_trusted.py");
    writeFileSync(file, "import os, pytest\nfrom pathlib import Path\nparametrize = pytest.mark.parametrize\n@parametrize('i', range(96))\n" +
      "def test_candidate(i):\n    root=Path(os.environ['GOLEMS_GUARD_CANDIDATE'])\n" +
      "    assert not (root/'FAIL_ME').exists()\n" +
      "    assert (root/'scripts/hooks/codex-policy-hook.py').read_text() == '# synthetic candidate adapter\\n'\n");
    const manifest = { version: 2, expectedCases: 96, fixtures: [{ path: file,
      sha256: createHash("sha256").update(readFileSync(file)).digest("hex") }], dependencies: [] };
    writeFileSync(path.join(root, "manifest.json"), privateSuite === "malformed" ? "[]" : JSON.stringify(manifest));
  }
  return fx;
}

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
  expect(E1_DELETED).toEqual(expect.arrayContaining([
    "concurrency-budget-gate", "monitor-law-gate", "idle-dwell-gate", "/tmp/.claude_voice_disabled",
    "subagent_start.py", "subagent_stop.py", "post_tool_use_format.py", "orc-precompact-trigger.py",
  ]));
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

function pinFixture() {
  const fx = fixture();
  isolateInstaller(fx);
  fx.pin = path.join(fx.home, ".claude/hooks/golems-hooks-live.sha");
  fx.first = git(fx.repo, "rev-parse", "HEAD");
  git(fx.repo, "worktree", "add", "-q", "--detach", live(fx), fx.first);
  return fx;
}

function isolateInstaller(fx) {
  const tmp = path.join(fx.root, "tmp");
  mkdirSync(tmp);
  fx.env = { TMPDIR: tmp };
  const bin = path.join(fx.root, "machine-bin");
  mkdirSync(bin);
  writeFileSync(path.join(bin, "launchctl"), "#!/bin/sh\nexit 1\n", { mode: 0o755 });
}

test("same-second backups preserve settings and a displaced hook copy", () => {
  const fx = pinFixture();
  const clock = path.join(fx.root, "clock.cjs");
  writeFileSync(clock, 'global.Date = class extends Date { constructor(...args) { super(...(args.length ? args : ["2026-01-02T03:04:05Z"])); } };');
  fx.env.NODE_OPTIONS = "--require=" + clock;
  const copy = path.join(fx.home, ".claude/hooks/demo-gate");
  const oldCopy = copy + ".bak-2026-01-02-030405";
  writeFileSync(oldCopy, "earlier hook");
  writeFileSync(copy, "current hook");
  const before = readFileSync(fx.settingsPath, "utf8");
  for (const stamp of ["2026-01-02", "2026-01-02-030405"]) {
    writeFileSync(fx.settingsPath + ".bak-" + stamp + "-hooks", stamp);
  }
  const result = run(fx, "--apply");
  expect(result.status, result.out).toBe(0);
  const saved = bakFiles(fx).map(name => readFileSync(path.join(path.dirname(fx.settingsPath), name), "utf8"));
  expect(saved.sort()).toEqual(["2026-01-02", "2026-01-02-030405", before].sort());
  const hooks = path.dirname(copy);
  const copies = readdirSync(hooks).filter(name => name.startsWith("demo-gate.bak-"));
  expect(copies.map(name => readFileSync(path.join(hooks, name), "utf8")).sort()).toEqual(["current hook", "earlier hook"]);

  unlinkSync(copy);
  mkdirSync(copy);
  writeFileSync(path.join(copy, "old.py"), "old directory");
  const again = run(fx, "--apply");
  expect(again.status, again.out).toBe(0);
  const extra = readdirSync(hooks).filter(name => name.startsWith("demo-gate.bak-") && !copies.includes(name));
  expect(extra).toHaveLength(1);
  expect(readFileSync(path.join(hooks, extra[0], "old.py"), "utf8")).toBe("old directory");
});

test("update preview identifies the last fetch and leaves origin/master alone", () => {
  const fx = pinFixture();
  git(fx.repo, "commit", "-q", "--allow-empty", "-m", "next");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  git(fx.repo, "update-ref", "refs/remotes/origin/master", fx.first);
  const preview = run(fx, "--update");
  expect(preview.status, preview.out).toBe(0);
  expect(git(fx.repo, "rev-parse", "origin/master")).toBe(fx.first);
  expect(preview.out).toContain(fx.first);
  expect(preview.out).toContain("origin/master from the last fetch");
  expect(run(fx, "--update", fx.first).out).not.toContain("last fetch");
});

function homeSnapshot(home) {
  return readdirSync(home, { recursive: true }).sort().map(rel => {
    const file = path.join(home, rel);
    const stat = lstatSync(file);
    return [rel, stat.mode, stat.isSymbolicLink() ? readlinkSync(file) : stat.isDirectory() ? null : readFileSync(file)];
  });
}

function expectPinRefusal(fx, reason, ...args) {
  const before = homeSnapshot(fx.home);
  const head = git(live(fx), "rev-parse", "HEAD");
  const result = run(fx, "--apply", ...args);
  expect(result.status).toBe(1);
  expect(result.out).toContain(reason);
  expect(homeSnapshot(fx.home)).toEqual(before);
  expect(git(live(fx), "rev-parse", "HEAD")).toBe(head);
  const dry = run(fx, ...args);
  expect(dry.status).toBe(0);
  expect(dry.out).toContain(`WARN ${reason}`);
  expect(dry.out).toContain("dry-run: nothing written");
  expect(homeSnapshot(fx.home)).toEqual(before);
}

test("pin checks: refuse a clean move along master", () => {
  const fx = pinFixture();
  writeFileSync(fx.pin, fx.first + "\n");
  git(fx.repo, "commit", "-q", "--allow-empty", "-m", "next");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  const moved = git(fx.repo, "rev-parse", "HEAD");
  git(live(fx), "checkout", "-q", "--detach", moved);
  expectPinRefusal(fx, `hooks-live HEAD ${moved} is not the recorded pin ${fx.first}; inspect ${live(fx)} or run --update`);
});

for (const recorded of [false, true]) {
  test(`pin checks: refuse off-master HEAD with ${recorded ? "matching" : "no"} record`, () => {
    const fx = pinFixture();
    git(live(fx), "commit", "-q", "--allow-empty", "-m", "local");
    const moved = git(live(fx), "rev-parse", "HEAD");
    if (recorded) writeFileSync(fx.pin, moved + "\n");
    expectPinRefusal(fx, `hooks-live HEAD ${moved} is not on origin/master`);
  });
}

test("pin checks: refuse explicit update after refreshing stale master", () => {
  const fx = pinFixture();
  git(fx.repo, "commit", "-q", "--allow-empty", "-m", "local");
  const local = git(fx.repo, "rev-parse", "HEAD");
  git(fx.repo, "update-ref", "refs/remotes/origin/master", local);
  // A narrow clone may not map fetched master to its tracking ref.
  git(fx.repo, "config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other");
  expectPinRefusal(fx, `update target ${local} is not on origin/master`, "--update", local);
  expect(git(fx.repo, "rev-parse", "origin/master")).toBe(fx.first);
});

test("pin checks: adopt an unrecorded master ancestor", () => {
  const fx = pinFixture();
  git(fx.repo, "commit", "-q", "--allow-empty", "-m", "next");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  const result = run(fx, "--apply");
  expect([result.status, result.out]).toEqual([0, expect.stringContaining("applied")]);
  expect(readFileSync(fx.pin, "utf8").trim()).toBe(fx.first);
});

test("pin checks: --source still checks release integrity independently of checkout drift", () => {
  const fx = pinFixture();
  writeFileSync(fx.pin, "stale\n");
  const source = path.join(fx.root, "release");
  mkdirSync(source);
  writeFileSync(path.join(source, "MANIFEST.json"), "{}");
  const result = spawnSync("node", [installer, "--repo", fx.repo, "--source", source, "--host", "client"],
    { encoding: "utf8", env: fixtureEnv(fx) });
  expect(result.status).toBe(1);
  expect(result.stderr).toContain("release integrity: invalid MANIFEST.json");
  expect(result.stdout + result.stderr).not.toContain("recorded pin");
});

test.each([["a non-Git release", true], ["nothing", false]])("pin checks: a symlink to %s still follows first-install handling", (_, exists) => {
  const fx = pinFixture();
  git(fx.repo, "worktree", "move", live(fx), path.join(fx.root, "old"));
  const source = path.join(fx.root, "release");
  if (exists) mkdirSync(source);
  symlinkSync(source, live(fx));
  writeFileSync(fx.pin, "stale\n");
  const result = run(fx, "--apply");
  expect([result.status, result.out]).toEqual([0, expect.stringContaining("moved aside")]);
  expect(readFileSync(fx.pin, "utf8").trim()).toBe(fx.first);
  const aside = readdirSync(path.dirname(live(fx))).filter(name => name.startsWith("hooks-live.bak-"));
  expect(aside.map(name => readlinkSync(path.join(path.dirname(live(fx)), name)))).toEqual([source]);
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

function addPinGate(fx, pins) {
  const manifest = manifestFor();
  manifest.hosts.mbp.push({ id: "pin-gate", kind: "golems", event: "PreToolUse", matcher: "Bash", link: "pin-gate",
    source: "skills/golem-powers/pin-gate", match: "pin-gate.py", requiresPin: "skills/golem-powers/pin-gate/anchor.pins",
    timeout: 5, command: "{python} {hooks}/golems-fail-open.py {hooks}/pin-gate/hooks/pin-gate.py" });
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  mkdirSync(path.join(fx.repo, "skills/golem-powers/pin-gate/hooks"), { recursive: true });
  writeFileSync(path.join(fx.repo, "skills/golem-powers/pin-gate/hooks/pin-gate.py"), "print('{}')\n");
  const file = path.join(fx.repo, "skills/golem-powers/pin-gate/anchor.pins");
  if (pins === null) rmSync(file, { force: true });
  else writeFileSync(file, pins);
  git(fx.repo, "add", "-A");
  git(fx.repo, "commit", "-qm", "pin gate", "--allow-empty");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
}

const FINGERPRINT = "a".repeat(64);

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
  cpSync(path.join(path.dirname(installer), "install-basics.mjs"), path.join(directory, "install-basics.mjs"));
  cpSync(path.join(path.dirname(installer), "hook-pin.mjs"), path.join(directory, "hook-pin.mjs"));
  cpSync(path.join(path.dirname(installer), "hook-interpreters.mjs"), path.join(directory, "hook-interpreters.mjs"));
  cpSync(path.join(path.dirname(installer), "command-guards.mjs"), path.join(directory, "command-guards.mjs"));
  mkdirSync(path.join(directory, '../repogolem'), { recursive: true });
  cpSync(path.join(here, '../repogolem/worktree-disk-floor.py'), path.join(directory, '../repogolem/worktree-disk-floor.py'));
  cpSync(path.join(here, '../hooks/codex-hooks-install.mjs'), path.join(directory, 'codex-hooks-install.mjs'));
  cpSync(wrapper, path.join(directory, 'fail-open.py'));
  cpSync(path.join(here, '../hooks/private-regression-gate.py'), path.join(directory, 'private-regression-gate.py'));
  cpSync(path.join(here, '../hooks/heavy-suite.py'), path.join(directory, 'heavy-suite.py'));
  for (const name of ['heavy_queue.py', 'heavy_lane.py', 'heavy_records.py', 'heavy_watchdog.py']) {
    cpSync(path.join(here, '../hooks', name), path.join(directory, name));
  }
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
test("installer timeout covers admission and both suites with room for cleanup", () => {
  const fx = pinnedManifestFixture();
  commitManifest(fx);
  const dir = path.dirname(fx.defaultInstaller);
  const queue = path.join(dir, "heavy_queue.py");
  writeFileSync(queue, readFileSync(queue, "utf8") + "\nDEFAULT_TIMEOUT_SECONDS += 1234\n");
  const gate = path.join(dir, "private-regression-gate.py");
  writeFileSync(gate, readFileSync(gate, "utf8").replace(/^PRIVATE_SECONDS = \d+/m, "PRIVATE_SECONDS = 1100")
    .replace(/^PUBLIC_SECONDS = \d+/m, "PUBLIC_SECONDS = 1200"));
  const probe = spawnSync("python3", ["-I", "-B", "-c",
    "import runpy,sys; g=runpy.run_path(sys.argv[1]); print(g['heavy_suite'].DEFAULT_MAX_WAIT_SECONDS)",
    path.join(dir, "private-regression-gate.py")], { encoding: "utf8", env: { PATH: process.env.PATH, HOME: fx.home } });
  expect(probe.status).toBe(0);
  const preload = path.join(fx.root, "timeout.cjs");
  writeFileSync(preload, `const cp = require("node:child_process"), spawn = cp.spawnSync;
cp.spawnSync = (file, args, opts) => {
  if (args?.[2]?.endsWith("private-regression-gate.py")) console.log("gate-ms=" + opts.timeout);
  return spawn(file, args, opts);
};
require("node:module").syncBuiltinESMExports();`);
  fx.env = { NODE_OPTIONS: "--require=" + preload };
  const result = runDefault(fx, "--apply");
  expect(result.status, result.out).toBe(0);
  const ms = Number(/gate-ms=(\d+)/.exec(result.out)?.[1]);
  expect(ms).toBeGreaterThan((Number(probe.stdout) + 1100 + 1200) * 1000);
  const source = readFileSync(gate, "utf8");
  for (const bad of ["INSTALL_TIMEOUT_SECONDS = 0", "INSTALL_TIMEOUT_SECONDS = 'invalid'", "print(42); sys.exit(1)"]) {
    writeFileSync(gate, source + "\n" + bad + "\n");
    const invalid = runDefault(fx, "--apply");
    expect(invalid.status).toBe(1);
    expect(invalid.out).toContain("cannot determine private regression gate timeout");
    expect(invalid.out).not.toContain("gate-ms=");
  }
});

test("a private gate that never got a heavy slot ends the installer with 75 and changes nothing", () => {
  const fx = pinnedManifestFixture();
  commitManifest(fx);
  // The real gate, without patience, below a memory floor that no machine reaches.
  const queue = path.join(path.dirname(fx.defaultInstaller), "heavy_queue.py");
  writeFileSync(queue, readFileSync(queue, "utf8") + "\nDEFAULT_TIMEOUT_SECONDS = -300\n");
  fx.env = { GOLEMS_HEAVY_MIN_FREE_GB: "999999" };
  const before = readFileSync(fx.settingsPath, "utf8"), result = runDefault(fx, "--apply");
  expect(result.status, result.out).toBe(75);
  expect(result.out).toContain("private regression gate: WAIT EXPIRED: memory=");
  expect(result.out).toContain("install-hooks: NOT RUN"); expect(result.out).not.toContain("gate refused");
  expect(existsSync(live(fx))).toBe(false); expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
});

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

function applyWhileGateChangesSettings(action) {
  const fx = fixture();
  chmodSync(fx.settingsPath, 0o644);
  const manifest = path.join(fx.repo, "docs.local/private-guard-suites/manifest.json");
  const suite = JSON.parse(readFileSync(manifest));
  const file = suite.fixtures[0].path;
  const source = readFileSync(file, "utf8") +
    `    if i == 0:\n        from pathlib import Path\n        Path(${JSON.stringify(fx.settingsPath)}).${action}\n`;
  writeFileSync(file, source);
  suite.fixtures[0].sha256 = createHash("sha256").update(source).digest("hex");
  writeFileSync(manifest, JSON.stringify(suite));
  const before = readFileSync(fx.settingsPath, "utf8");
  const result = run(fx, "--apply");
  expect(result.out).toContain("PASS 96 private cases");
  expect(result.status).toBe(1);
  expect(result.out).toContain("run the installer again");
  expect(bakFiles(fx)).toEqual([]);
  expect(existsSync(live(fx))).toBe(false);
  return { before, after: readFileSync(fx.settingsPath, "utf8"), mode: statSync(fx.settingsPath).mode & 0o777 };
}

test("apply preserves a settings mode change made during the gate", () => {
  const { before, after, mode } = applyWhileGateChangesSettings("chmod(0o600)");
  expect(after).toBe(before);
  expect(mode).toBe(0o600);
});

test("apply preserves a settings edit made during live checkout", () => {
  const fx = fixture({ privateSuite: false });
  fx.host = "m1";
  const manifest = manifestFor();
  manifest.hosts.m1 = manifest.hosts.mbp;
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  // This synthetic checkout has no suites to run, just like the clone wiring fixture.
  fx.env = { GOLEMS_HEAVY_MAX_LOAD: "1000" };
  git(fx.repo, "worktree", "add", "-q", "--detach", live(fx), "HEAD");
  git(fx.repo, "commit", "--allow-empty", "-qm", "next pin");
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  const sha = git(fx.repo, "rev-parse", "HEAD");
  const hooks = path.join(fx.root, "checkout-hooks");
  mkdirSync(hooks);
  git(fx.repo, "config", "core.hooksPath", hooks);
  const edited = JSON.stringify({ theme: "dark" }, null, 2) + "\n";
  writeFileSync(path.join(hooks, "post-checkout"),
    `#!/bin/sh\n[ "\${PWD##*/}" = hooks-live ] || exit 0\nprintf '%s' '${edited}' > "$HOME/.claude/settings.json"\n`, { mode: 0o755 });
  const result = run(fx, "--update", sha, "--apply");
  expect(git(live(fx), "rev-parse", "HEAD"), result.out).toBe(sha);
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(edited);
  expect(result.status).toBe(1);
  expect(result.out).toContain("run the installer again");
  expect(existsSync(fx.settingsPath + ".install-hooks-tmp")).toBe(false);
  expect(run(fx, "--update", sha, "--apply").status).toBe(0);
  const settings = JSON.parse(readFileSync(fx.settingsPath));
  expect(settings.theme).toBe("dark");
  expect(settings.hooks).toBeDefined();
}, 60_000);

test("apply preserves a settings edit made during the gate", () => {
  const edited = JSON.stringify({ theme: "new" }, null, 2) + "\n";
  const { after, mode } = applyWhileGateChangesSettings(`write_text(${JSON.stringify(edited)})`);
  expect(after).toBe(edited);
  expect(mode).toBe(0o644);
});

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
    if (mode === "new-sha" || mode === "gate-refused") git(fx.repo, "push", "-q", "origin", "HEAD:master");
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
    if (mode === "gate-refused") {
      expect(result.status).not.toBe(0);
      expect(result.out).toContain("private regression gate refused");
    } else expect(result.status).toBe(0);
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
        ('voicelayer', '/work/voicelayer', NULL), ('audio-dashboard', '/work/audio-dashboard', NULL), ('gone', '/work/brainlayer', '2026-12-21');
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

test("thread-group-gate gives a new group only to a lead with an open top-level thread of its own", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("lead", "Infrastructure Lead");
    thread("other-lead", "Other Lead");
    launch("other-worker", "other-lead");
    launch("later-send", "lead", "running", {}, { messageId: "not-the-launch" });
    launch("settled-worker", "lead", "running", { settledAt: "2026-12-21" });
    launch("archived-worker", "lead", "running", {}, { archived: "2026-12-21" });
    launch("delegate", "lead", "running", { delegatedFrom: { threadId: "lead" } });
    launch("nested", "lead", "running", { lineage: { parentThreadId: "lead", relationshipToParent: "subagent" } });
    expectGroupRefusal(invoke, "an open top-level thread of its own");
  });
});

// The sidebar shows every open thread, so its state must not keep it out of its lead's group.
for (const [state, status, payload] of [
  ["running", "running", {}], ["queued", "queued", {}], ["waiting", "waiting", {}], ["finished", "completed", {}],
  ["failed", "failed", {}], ["snoozed", "completed", { snoozedUntil: "9999-12-31T23:59:59.000Z" }],
]) {
  test(`thread-group-gate groups a ${state} worker and its lead`, () => {
    groupingFixture(({ thread, launch, invoke }) => {
      thread("lead", "Infrastructure Lead", { group: domain });
      thread("new-lead", "New Lead");
      launch("worker", "lead", status, payload);
      launch("new-worker", "new-lead", status, payload);
      launch("listed-worker", "new-lead", status, payload, { project: "brainlayer" });
      expect(invoke({ action: "group", group: domain, threadId: "worker" })).toEqual(allowed);
      expect(invoke({ action: "group", group: domain, threadId: "new-lead" })).toEqual(allowed);
      expect(invoke({ action: "group", group: asGroup(brainGroup), threadId: "listed-worker" })).toEqual(allowed);
      expectGroupRefusal(invoke, "group the lead first", { action: "group", group: domain, threadId: "new-worker" });
    });
  });
}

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
    expectGroupRefusal(invoke, "the group its lead sits in",
      { action: "group", group: { ...domain, id: "different-domain" }, threadId: "worker" });
  });
});

test("thread-group-gate looks up launch messages by index without scanning messages", () => {
  const hook = readFileSync(path.join(sourceRoot,
    "skills/golem-powers/thread-group-gate/hooks/thread-group-gate-pretooluse.py"), "utf8");
  const sql = hook.match(/^OPEN_LAUNCHES = """\n([\s\S]+?)^"""/m)?.[1];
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
    db.exec("DROP TABLE orchestration_v2_projection_messages");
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

test("thread-group repo list names one group per listed repo and ships with the release", () => {
  expect(asGroup(brainGroup)).toEqual({ id: "efd7e364-3c09-408d-a1f3-82cd124ad21c", name: "BrainLayer",
    icon: { kind: "lucide", name: "brain", color: "violet" } });
  expect(voiceGroup).toMatchObject({ id: "365e9b37-2d21-494e-8fee-145f5914df22", name: "VoiceLayer" });
  expect(repoGroups.map(g => `${g.repo}: ${g.name}`)).toEqual(["brainlayer: BrainLayer", "voicelayer: VoiceLayer",
    "audio-dashboard: Fleet orchestration and triage", "etanheyman.com: Portfolio", "golems: skills/golems",
    "skill-creator: skills/golems"]);
  const shipped = JSON.parse(readFileSync(path.join(sourceRoot, "scripts/release/shipped-paths.json"), "utf8"));
  expect(shipped.support).toContain("standards/thread-groups.json");
  expect(shipped.roots).toContain("skills/golem-powers/");
});

// The orchestrator's group carries its own thread title, and orc itself is never moved.
test("thread-group-gate lets a lead join the group of the orchestrator that launched it", () => {
  const listed = repoGroups.find(g => g.repo === "audio-dashboard");
  const group = { id: listed.id, name: listed.name };
  groupingFixture(({ thread, launch, invoke }) => {
    thread("orc", group.name, { createdBy: "system", group });
    launch("audio", "orc", "completed", {}, { project: "audio-dashboard" });
    launch("plain", "orc", "completed");
    launch("memory", "orc", "completed", {}, { project: "brainlayer" });
    thread("stranger", "Stranger");
    for (const threadId of ["audio", "plain"]) expect(invoke({ action: "group", threadId, group })).toEqual(allowed);
    for (const threadId of ["audio", "memory"]) {
      expectGroupRefusal(invoke, "repo has its own group", { action: "group", threadId, group: domain });
    }
    expectGroupRefusal(invoke, "repo has its own group", { action: "group", threadId: "memory", group });
    expectGroupRefusal(invoke, "matches a thread title", { action: "group", threadId: "plain", group: { ...group, id: "other" } });
    expectGroupRefusal(invoke, "the group its lead sits in", { action: "group", threadId: "stranger", group });
  }, { caller: "orc" });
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

test("thread-group-gate uses the repository of a T3 worktree project", () => {
  groupingFixture(({ db, thread, launch, invoke }) => {
    thread("lead", "Lead", { group: asGroup(voiceGroup) }, { project: "voicelayer" });
    launch("worker", "lead");
    const join = group => ({ action: "group", group: asGroup(group), threadId: "worker" });
    for (const root of ["/work/.t3/worktrees/brainlayer/feat-a", "/work/.t3/worktrees/BrainLayer/voicelayer/"]) {
      db.run("UPDATE projection_projects SET workspace_root = ? WHERE project_id = 'project'", [root]);
      expect(invoke(join(brainGroup))).toEqual(allowed);
      expectGroupRefusal(invoke, "repo has its own group", join(voiceGroup));
    }
    for (const root of ["/work/worktrees/brainlayer/feat-a", "/work/.t3/worktrees/brainlayer/feat-a/subdir",
      "/work/.t3/worktrees/other/brainlayer/subdir", "/work/.t3/worktrees/brainlayer/.."]) {
      db.run("UPDATE projection_projects SET workspace_root = ? WHERE project_id = 'project'", [root]);
      expect(invoke(join(voiceGroup))).toEqual(allowed);
      expectGroupRefusal(invoke, "ask the skills lead", join(brainGroup));
    }
  });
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

test("thread-group-gate puts a thread in its repo's group even when its lead is gone", () => {
  groupingFixture(({ thread, launch, invoke, db }) => {
    thread("caller", "Caller");
    thread("archived", "Archived Lead", { group: domain }, { archived: "2026-12-21" });
    thread("blank", "Blank Lead");
    db.run("UPDATE orchestration_v2_projection_threads SET payload_json = NULL WHERE thread_id = 'blank'");
    thread("listy", "List Lead");
    db.run("UPDATE orchestration_v2_projection_threads SET payload_json = '[]' WHERE thread_id = 'listy'");
    for (const lead of ["missing", "archived", "blank", "listy"]) {
      launch(`${lead}-listed`, lead, "running", {}, { project: "brainlayer" });
      launch(`${lead}-plain`, lead);
      expect(invoke({ action: "group", group: asGroup(brainGroup), threadId: `${lead}-listed` })).toEqual(allowed);
      expectGroupRefusal(invoke, "the group its lead sits in", { action: "group", group: domain, threadId: `${lead}-plain` });
    }
    launch("leaf", "archived-plain");
    expect(invoke({ action: "group", group: domain, threadId: "archived-plain" })).toEqual(allowed);
  }, { caller: "caller" });
});

test("thread-group-gate refuses a settled thread", () => {
  groupingFixture(({ thread, launch, invoke }) => {
    thread("caller", "Caller");
    launch("worker", "caller", "completed", { settledAt: "2026-12-21" }, { project: "brainlayer" });
    launch("override", "caller", "completed", { settledOverride: "settled" }, { project: "brainlayer" });
    for (const threadId of ["worker", "override"]) {
      expectGroupRefusal(invoke, "is settled", { action: "group", group: asGroup(brainGroup), threadId });
    }
  }, { caller: "caller" });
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
    thread("lead", "Voice Lead");
    launch("worker", "lead");
    thread("old", "VoiceLayer", {}, { archived: "2026-12-21" });
    expect(invoke({ action: "group", group: asGroup(voiceGroup) })).toEqual(allowed);
    expectGroupRefusal(invoke, "matches a thread title", { action: "group", group: { id: "another-id", name: "VoiceLayer" } });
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

test("selected launcher: apply and status use the live commit byte for byte", () => {
  const fx = pinFixture();
  const file = "scripts/hooks/fail-open.py";
  const bytes = "# pinned launcher\n\n";
  writeFileSync(path.join(live(fx), file), bytes);
  git(live(fx), "commit", "-qm", "different launcher", "--", file);
  git(live(fx), "update-ref", "refs/remotes/origin/master", "HEAD");
  const applied = run(fx, "--apply");
  expect(applied.status, applied.out).toBe(0);
  const installed = path.join(fx.home, ".claude/hooks/golems-fail-open.py");
  expect(readFileSync(installed, "utf8")).toBe(bytes);
  const status = run(fx, "--status");
  expect(status.status, status.out).toBe(0);
  cpSync(wrapper, installed);
  expect(run(fx, "--status").out).toContain("stale");
});

test("selected launcher: installer refuses a legacy source launcher paired with fail-closed before pin or settings writes", () => {
  const fx = closedFixture();
  isolateInstaller(fx);
  const file = "scripts/hooks/fail-open.py";
  writeFileSync(path.join(fx.repo, file), legacyLauncher);
  git(fx.repo, "commit", "-qm", "legacy launcher", "--", file);
  git(fx.repo, "push", "-q", "origin", "HEAD:master");
  const before = readFileSync(fx.settingsPath, "utf8");
  const result = run(fx, "--apply");
  expect(result.status).not.toBe(0); expect(result.out).toContain("fail-closed protocol");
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
    "install-basics.mjs", "hook-pin.mjs",
    "private-regression-gate.py", "heavy-suite.py", "heavy_queue.py", "heavy_lane.py", "heavy_records.py", "heavy_watchdog.py", "proc_identity.py", "codex-policy-hook.py", "codex-gate.sh"]) {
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
  writeFileSync(path.join(fx.repo, "scripts/tests/test_codex_policy_parity.py"), "def test_public():\n    pass\n");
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

function retiringPin(hooks) {
  const fx = pinnedManifestFixture(), file = path.join(fx.repo, "standards/retired-layers.json");
  mkdirSync(path.dirname(file), { recursive: true });
  writeFileSync(file, JSON.stringify({ layers: [{ hooks }] }));
  commitManifest(fx);
  writeFileSync(file, JSON.stringify({ layers: [{}] }));
  return fx;
}
test("checkout retires only scripts named by the pin and keeps their files", () => {
  const name = "cmux-self-register.py", fx = retiringPin([name]);
  const file = path.join(fx.home, ".claude/hooks", name);
  writeFileSync(file, "keep");
  const keep = [EXTERNAL, ...[`cat ${file}`, `python3 -c ${file}`, `sh -s ${file}`, `python3 "${file}".bak`,
    `python3 /other/${name}`, `python3 /foreign.py ${file}`].map(hookCmd)];
  const before = JSON.stringify({ hooks: { SessionStart: [{ hooks: [...keep, hookCmd(`python3 -B "${file}"`)] }] } }, null, 2) + "\n";
  writeFileSync(fx.settingsPath, before);
  expect(runDefault(fx).out).toContain(`would remove retired registration: ${name}`);
  expect(runDefault(fx, "--status").out).toContain(`retired-registered: ${name}`);
  expect(readFileSync(fx.settingsPath, "utf8")).toBe(before);
  const result = runDefault(fx, "--apply");
  expect(result.status, result.out).toBe(0);
  expect(result.out).toContain(`removing retired registration: ${name}`);
  expect(JSON.parse(readFileSync(fx.settingsPath)).hooks.SessionStart).toEqual([{ hooks: keep }]);
  expect(readFileSync(file, "utf8")).toBe("keep");
});
test("checkout rejects a retired path before installing the pin", () => {
  const fx = retiringPin(["../foreign.py"]);
  const result = runDefault(fx, "--apply");
  expect(result.status).not.toBe(0);
  expect(result.out).toContain("retired-layers.json");
  expect(existsSync(live(fx))).toBe(false);
});
test("removed external SessionStart registration stays visible and untouched", () => {
  const { fx, foreign } = retiredFixture();
  for (const args of [[], ["--apply"], ["--status"]]) {
    const result = run(fx, ...args);
    expect(result.status).toBe(0);
    expect(result.out).toContain("cmux-self-register.py external(registered) (SessionStart)");
    expect(JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks.SessionStart)
      .toEqual([{ hooks: [EXTERNAL, foreign] }]);
  }
});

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
