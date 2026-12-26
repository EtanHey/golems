import { boundaryFiles } from "../ci/boundary-clones.mjs";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync, renameSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { pathPython, resolveHookPython } from "../hooks/install-hooks.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const installer = path.join(here, "..", "hooks", "install-hooks.mjs");
const wrapper = path.join(here, "..", "hooks", "fail-open.py");
const realManifest = JSON.parse(readFileSync(path.join(here, "..", "hooks", "manifest.json"), "utf8"));
// Copy the cross-directory dependencies of the standalone installer fixtures.
const sourceRoot = path.resolve(here, "../..");
const launchdSupport = JSON.parse(readFileSync(path.join(sourceRoot, 'scripts/release/shipped-paths.json'), 'utf8')).support.filter(file => file.startsWith('launchd/'));
const installerSupport = [...launchdSupport, 'skills/golem-powers/golem-install/scripts/codex-env-scrub.mjs'];
function copyInstallerSupport(destinationRoot) {
  for (const file of installerSupport) {
    mkdirSync(path.dirname(path.join(destinationRoot, file)), { recursive: true });
    cpSync(path.join(sourceRoot, file), path.join(destinationRoot, file));
  }
}

const dirs = [];

const git = (cwd, ...args) => {
  const r = spawnSync("git", ["-c", "user.name=F", "-c", "user.email=f@localhost", ...args], { cwd, encoding: "utf8" });
  if (r.status !== 0) throw new Error(`git ${args.join(" ")}: ${r.stderr}`);
  return r.stdout.trim();
};

const UNRELATED = { $schema: "x", env: { A: "1" }, permissions: { allow: ["Bash(ls)"] } };
const EXTERNAL = { type: "command", command: "python3 /elsewhere/brainlayer-session-start.py", timeout: 2000 };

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

// A fake interpreter that answers the installer's version probe only.
function fakePython(fx, name, version) {
  const bin = path.join(fx.root, "fake-python"); mkdirSync(bin, { recursive: true });
  const at = path.join(bin, name);
  writeFileSync(at, `#!/bin/sh\nprintf '%s\\n' '${version}'\n`, { mode: 0o755 });
  return at;
}

function fixture({ settings, privateSuite = true, ownerLayout = false } = {}) {
  const scratch = path.join(here, "../../docs.local/install-hooks-fixtures");
  mkdirSync(scratch, { recursive: true });
  const root = realpathSync(mkdtempSync(path.join(scratch, "install-hooks-")));
  dirs.push(root);
  const origin = path.join(root, "origin.git");
  const home = path.join(root, "home");
  // ownerLayout: the repo sits at ~/Gits/golems, where the recovery hint points.
  const repo = ownerLayout ? path.join(home, "Gits/golems") : path.join(root, "golems");
  mkdirSync(path.dirname(repo), { recursive: true });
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

function run(fx, ...args) {
  const env = fixtureEnv(fx);
  const r = spawnSync("node", [installer, "--repo", fx.repo, "--manifest", fx.manifest, "--host", fx.host ?? "mbp", ...args], {
    encoding: "utf8", env,
  });
  return { status: r.status, out: `${r.stdout}${r.stderr}` };
}

const live = (fx) => path.join(fx.repo, ".worktrees/hooks-live");
const bakFiles = (fx) => spawnSync("ls", [path.join(fx.home, ".claude")], { encoding: "utf8" }).stdout
  .split("\n").filter((f) => f.startsWith("settings.json.bak-"));

function fixtureEnv(fx) {
  const env = { ...process.env, HOME: fx.home, CODEX_HOME: path.join(fx.home, ".codex"),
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
    "scripts/tests/test_codex_policy_hook.py"]) {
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

function closedFixture() {
  const fx = fixture();
  const manifest = manifestFor();
  manifest.hosts.mbp[0].id = "tmp-block";
  manifest.hosts.mbp[0].command = manifest.hosts.mbp[0].command.replace("golems-fail-open.py ", "golems-fail-open.py --fail-closed ");
  writeFileSync(fx.manifest, JSON.stringify(manifest));
  return fx;
}
const closedCommand = (fx) => JSON.parse(readFileSync(fx.settingsPath, "utf8")).hooks.PreToolUse[0].hooks[0].command;

const callHook = (fx, command, input = "{}") => spawnSync("sh", ["-c", command],
  { input, encoding: "utf8", env: { ...fixtureEnv(fx), HOME: fx.home } });

export {
  callHook, closedCommand, closedFixture,
  here, installer, wrapper, realManifest, sourceRoot, copyInstallerSupport, dirs, git, UNRELATED, EXTERNAL, manifestFor, addWrappedStopHook, hookPython, withCodex, fakePython, fixture, run, live, bakFiles, fixtureEnv, guardedFixture, addPinGate, FINGERPRINT
};
