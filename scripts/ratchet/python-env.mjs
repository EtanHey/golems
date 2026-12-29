// The one place a ratchet Python row gets its interpreter. A row whose command names python3,
// python or PYTHON_BIN never runs on whichever python3 happens to be first on PATH:
//   1. PYTHON_BIN, when set, is an explicit choice (CI sets it to the setup-python interpreter it
//      installed python/requirements.txt into). It must import every pinned package. No fallback.
//   2. Otherwise a uv-managed environment built from python/.python-version and
//      python/requirements.txt, kept under ~/.local/state/golems/ratchet-python/ and reused.
// Row commands stay as written: their PATH starts with a shim directory whose python3 and python
// exec the resolved interpreter, and PYTHON_BIN names it. When neither route gives an interpreter
// that imports the pins, the rows read CANNOT RUN HERE <tool>, which is never a PASS.

import { spawnSync } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { accessSync, constants, existsSync, mkdirSync, readFileSync, renameSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const PINS_DIR = join(dirname(fileURLToPath(import.meta.url)), "python");
const READY = ".ratchet-ready";
const FIX = "install uv so the ratchet can build its pinned environment from scripts/ratchet/python/, or set PYTHON_BIN to a Python that has scripts/ratchet/python/requirements.txt installed";

// Rows whose command does not name Python but which reach python3 through the files it runs
// (rows.json stays a pure measurement contract, so the marking lives here).
// scripts/ratchet/python-reach.mjs follows each row's command through local imports and script
// paths, transitively, and scripts/tests/ratchet-python-env.test.mjs fails when a row reaches
// Python and is neither listed here nor names Python in its command.
export const INDIRECT_PYTHON_ROWS = new Set([
  "worktree-close-scope-and-owner", // test-worktree-close.bats runs python3 fixtures
  "prepush-selection", // runs python3 -m pytest --collect-only
  "private-gate-count", // mac/count.sh reads the manifest with python3
  "disk-free-floor", // mac/disk-free-floor.sh runs worktree-disk-floor.py
  "owner-catalog-skill-links", // catalog-skill-links.test.mjs spawns python3
  "stalker-completion", // stalker-complete-run.test.mjs -> stalker-complete-run.mjs: its run lock is a python3 flock
  "explicit-top-level-settle", // thread-settle.test.mjs spawns python3
]);

// Files that execute host interpreters only to INSPECT them, never a workload that needs the
// pinned packages, so the rows reaching them (hooks-status, live-hooks-status) are not Python rows
// and stay off the list above. python-reach.mjs stops at these files; the test checks each entry
// still exists and is still reached. Reviewed against the code, not assumed:
export const HOST_INTERPRETER_INSPECTION = new Map([
  // Picks the hook interpreter from fixed host candidates, then the PATH python3 (`command -v`), by
  // running each candidate with `-I -c` to read sys.version_info. No pinned package is imported.
  ["scripts/hooks/hook-interpreters.mjs", "runs host candidates only to read their version"],
  // --status resolves the hook interpreter through hook-interpreters.mjs (:147), reports it (:732)
  // and checks each registered hook's interpreter path (pythonProblem). The only Python it runs
  // under --status is that host interpreter, with -I and stdlib only, through
  // codex-hooks-install.mjs: the Codex config read (tomllib) and, where the host manages
  // Firecrawl, `sync-m1.py --plan-firecrawl-config`. Both inspect the host's installation, which is
  // what those rows measure. Python workloads (the private regression gate, the disk-floor check)
  // run only under --apply, which no ratchet row passes.
  ["scripts/hooks/install-hooks.mjs", "--status inspects the host hook interpreter; workloads run only under --apply"],
  ["scripts/hooks/codex-hooks-install.mjs", "reads the host's Codex config with the host hook interpreter (-I, stdlib only)"],
]);
// How a command or script invokes Python: python3/python as a word that starts a command or a
// quoted argv entry, or PYTHON_BIN.
export const INVOKES_PYTHON = /(?:^|[\s"'`(;&|])python3?(?=$|[\s"'`,;)])|\bPYTHON_BIN\b/m;
export const isPythonRow = (row) => INVOKES_PYTHON.test(row.command ?? "") || INDIRECT_PYTHON_ROWS.has(row.id);

export function readPins(dir = PINS_DIR) {
  const version = readFileSync(join(dir, ".python-version"), "utf8").split("\n").map((line) => line.trim()).find((line) => line && !line.startsWith("#"));
  const requirements = readFileSync(join(dir, "requirements.txt"), "utf8");
  const modules = requirements.split("\n").map((line) => line.replace(/#.*/, "").trim()).filter(Boolean)
    .map((line) => line.split(/[=<>!~[;\s]/)[0].toLowerCase().replaceAll("-", "_"));
  if (!version || !modules.length) throw new Error(`${dir}: needs a Python version and at least one requirement`);
  return { dir, version, requirements, modules };
}

const cannot = (tool, why) => ({ cannot_run: tool, detail: `${why}; fix: ${FIX}` });
const lastLine = (text) => String(text ?? "").trim().split("\n").pop() ?? "";

function which(name, env) {
  for (const dir of String(env.PATH ?? "").split(":").filter(Boolean)) {
    const path = resolve(dir, name);
    try { accessSync(path, constants.X_OK); return path; } catch {}
  }
  return null;
}

// Imports every pinned module for real, one at a time, in the interpreter the rows will use (being
// findable is not being importable). { missing: [names], failures: {name: "Error: why"} } lists the
// modules that failed; { error } means the interpreter did not start or answer. The probe reads
// only its own marker line, never a row's output.
const PROBE = [
  "import importlib, json, sys",
  "failures = {}",
  "for name in sys.argv[1:]:",
  "    try:",
  "        importlib.import_module(name)",
  "    except BaseException as error:",
  "        failures[name] = (type(error).__name__ + ': ' + str(error))[:200]",
  "print('ratchet-probe=' + json.dumps(failures))",
].join("\n");
export function probe(python, modules, env) {
  // Same flags and environment the rows get, so a user-site or PYTHONPATH install counts here too.
  const run = spawnSync(python, ["-c", PROBE, ...modules], { encoding: "utf8", env, timeout: 60_000 });
  if (run.error || run.status === null) return { error: run.error?.message ?? `killed by ${run.signal}` };
  const answer = /^ratchet-probe=(\{.*\})$/m.exec(run.stdout ?? "");
  if (!answer || run.status !== 0) return { error: `import probe exit ${run.status}: ${lastLine(run.stderr)}` };
  let failures;
  try { failures = JSON.parse(answer[1]); } catch { return { error: "unreadable import probe answer" }; }
  const missing = modules.filter((name) => Object.hasOwn(failures, name));
  return { missing, failures };
}
const describe = (found) => found.missing.map((name) => `${name} (${found.failures[name]})`).join(", ");

function shim(stateRoot, python) {
  const dir = join(stateRoot, "shims", createHash("sha256").update(python).digest("hex").slice(0, 16));
  const body = `#!/bin/sh\nexec '${python.replaceAll("'", "'\\''")}' "$@"\n`;
  mkdirSync(dir, { recursive: true });
  for (const name of ["python3", "python"]) {
    const path = join(dir, name);
    if (existsSync(path) && readFileSync(path, "utf8") === body) continue;
    const temp = `${path}.${process.pid}.tmp`;
    writeFileSync(temp, body, { mode: 0o755 });
    renameSync(temp, path);
  }
  return dir;
}

function explicit(pins, env) {
  const named = env.PYTHON_BIN;
  // A bare name is looked up now: the shim must exec an absolute path, never itself.
  const python = named.includes("/") ? resolve(named) : which(named, env);
  if (!python) return cannot("python", `PYTHON_BIN=${named} is not on PATH`);
  const found = probe(python, pins.modules, env);
  if (found.error) return cannot("python", `PYTHON_BIN=${named} did not start: ${found.error}`);
  if (found.missing.length) return cannot(found.missing.join(","), `PYTHON_BIN=${named} cannot import ${describe(found)}`);
  return { python, source: "PYTHON_BIN" };
}

const LOCK_WAIT_MS = 30 * 60_000; // longer than both uv steps' timeouts together
const sleep = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
const TOKEN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const PS = ["/bin/ps", "/usr/bin/ps"].find((path) => existsSync(path));

// A process's start time as ps prints it, in a fixed locale and zone, so the same process always
// reads the same and a recycled pid reads differently. null when it cannot be read.
export function processStart(pid) {
  if (!PS) return null;
  const run = spawnSync(PS, ["-o", "lstart=", "-p", String(pid)], { encoding: "utf8", env: { LC_ALL: "C", TZ: "UTC", PATH: "/bin:/usr/bin" }, timeout: 10_000 });
  const start = run.status === 0 ? run.stdout.trim() : "";
  return start || null;
}

// A lock's owner is provably gone only when its pid no longer exists, or exists with a different
// start time (the pid was reused). A live pid, EPERM, an unreadable start time or a malformed
// record never count: age alone never revokes a lock.
export function ownerGone(owner) {
  if (!owner || !Number.isInteger(owner.pid) || owner.pid <= 0 || typeof owner.start !== "string" || !TOKEN.test(owner.token ?? "")) return false;
  try {
    process.kill(owner.pid, 0);
  } catch (error) {
    return error.code === "ESRCH";
  }
  const start = processStart(owner.pid);
  return start !== null && start !== owner.start;
}

// The owner record of the lock at path; null when the lock itself is gone (released meanwhile).
// Only disappearance is expected: every other error is thrown. A lock without a readable record is
// {} and is never provably gone.
function readOwner(path) {
  let text;
  try {
    text = readFileSync(join(path, "owner"), "utf8");
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
    try {
      statSync(path);
    } catch (gone) {
      if (gone.code === "ENOENT") return null;
      throw gone;
    }
    return {};
  }
  try {
    const owner = JSON.parse(text);
    return owner && typeof owner === "object" ? owner : {};
  } catch {
    return {};
  }
}

// Moves a dead owner's lock aside to a tombstone named for that owner's token. Tombstones are never
// removed, so the name stays taken: of two observers that saw the same dead owner, the second's
// rename fails instead of moving the next owner's lock. The record is re-read after the liveness
// check, so a lock that changed hands meanwhile is left alone.
function takeOver(path, owner) {
  const now = readOwner(path);
  if (!now || now.token !== owner.token) return false;
  try {
    renameSync(path, `${path}.dead-${owner.token}`);
    return true;
  } catch (error) {
    if (["ENOENT", "EEXIST", "ENOTEMPTY"].includes(error.code)) return false;
    throw error;
  }
}

// An owned directory lock. It appears atomically WITH its owner record (built beside it, renamed
// in), waits up to waitMs, and is taken over only from a provably gone owner. Returns this run's
// owner record, or null when the wait ran out.
export function acquireLock(path, waitMs) {
  const me = { pid: process.pid, start: processStart(process.pid), token: randomUUID() };
  if (!me.start) throw new Error("cannot read this process's start time, so it cannot own a lock");
  const deadline = Date.now() + waitMs;
  for (let retryNow = true; ; ) {
    if (!retryNow && Date.now() >= deadline) return null;
    const fresh = `${path}.new-${me.token}`;
    mkdirSync(fresh);
    writeFileSync(join(fresh, "owner"), JSON.stringify(me));
    try {
      renameSync(fresh, path);
      return me;
    } catch (error) {
      rmSync(fresh, { recursive: true, force: true });
      if (!["EEXIST", "ENOTEMPTY"].includes(error.code)) throw error;
    }
    const owner = readOwner(path);
    // Released meanwhile, or a dead owner's lock moved aside: try again at once.
    retryNow = owner === null || (ownerGone(owner) && takeOver(path, owner));
    if (!retryNow) sleep(Math.min(250, Math.max(1, deadline - Date.now())));
  }
}

// Releases the lock only while it is still this run's; returns whether it did.
export function releaseLock(path, me) {
  const owner = readOwner(path);
  if (!owner || owner.token !== me.token) return false;
  const aside = `${path}.released-${me.token}`;
  renameSync(path, aside);
  rmSync(aside, { recursive: true, force: true });
  return true;
}

function managed(pins, stateRoot, env, lockWaitMs) {
  const key = createHash("sha256").update(`${pins.version}\n${pins.requirements}`).digest("hex").slice(0, 16);
  const name = `py${pins.version}-${key}`;
  // The rows' environment is a symlink to one tree under trees/. A tree is never changed or deleted
  // once published: a repair builds a new tree and switches the link with one rename, so a run
  // still reading the old tree is never cut off.
  const current = join(stateRoot, `${name}.current`);
  const python = join(current, "bin", "python");
  const check = () => (existsSync(join(current, READY)) ? probe(python, pins.modules, env) : { error: "not built" });
  const usable = (found) => found.missing?.length === 0;
  if (usable(check())) return { python, source: current };
  const uv = which("uv", env);
  if (!uv) return cannot("uv", `no PYTHON_BIN and no uv on PATH to build the pinned Python ${pins.version} environment`);
  // Building, publishing and revalidating happen under one lock, so exactly one run replaces a
  // missing or broken environment (even one marked ready) and the others wait for its result.
  const lockPath = `${current}.lock`;
  let me;
  try {
    me = acquireLock(lockPath, lockWaitMs);
  } catch (error) {
    return cannot("python", `cannot lock ${lockPath}: ${error.message}`);
  }
  if (!me) return cannot("python", `another ratchet run is building at ${lockPath}; its lock is released when that run ends`);
  const tree = join(stateRoot, "trees", `${name}-${me.token}`);
  const next = `${current}.next-${me.token}`;
  let staged = false;
  let published = false;
  let result;
  try {
    result = (() => {
      // Another run may have repaired it while this one waited for the lock.
      if (usable(check())) return { python, source: current };
      mkdirSync(join(stateRoot, "trees"), { recursive: true });
      const steps = [
        ["venv", "--no-config", "--quiet", "--relocatable", "--python", pins.version, tree],
        ["pip", "install", "--no-config", "--quiet", "--python", join(tree, "bin", "python"), "-r", join(pins.dir, "requirements.txt")],
      ];
      for (const args of steps) {
        const run = spawnSync(uv, args, { cwd: stateRoot, encoding: "utf8", env, timeout: 600_000 });
        if (run.status !== 0) {
          const why = run.error?.message ?? (lastLine(run.stderr) || `exit ${run.status ?? run.signal}`);
          return cannot(pins.modules.join(","), `uv ${args[0]} for the pinned Python ${pins.version} environment failed: ${why}`);
        }
      }
      writeFileSync(join(tree, READY), `${pins.version}\n${pins.requirements}`);
      symlinkSync(tree, next);
      staged = true;
      renameSync(next, current);
      published = true;
      // Revalidated before the lock is released, so no other run starts a build on top of it.
      const found = check();
      if (found.error) return cannot("python", `the pinned Python ${pins.version} environment did not start: ${found.error}`);
      if (found.missing.length) return cannot(found.missing.join(","), `the pinned Python ${pins.version} environment cannot import ${describe(found)}`);
      return { python, source: current };
    })();
  } catch (error) {
    result = cannot(pins.modules.join(","), `building or publishing the pinned Python ${pins.version} environment failed: ${error.message}`);
  }
  // Cleanup never skips the unlock, and neither failure is swallowed.
  const problems = [];
  try {
    if (staged && !published) rmSync(next, { force: true });
  } catch (error) {
    problems.push(`removing the staging link ${next} failed: ${error.message}`);
  }
  try {
    if (!published) rmSync(tree, { recursive: true, force: true }); // never published: nothing reads it
  } catch (error) {
    problems.push(`removing the unpublished build ${tree} failed: ${error.message}`);
  }
  try {
    if (!releaseLock(lockPath, me)) problems.push(`${lockPath} was no longer this run's lock`);
  } catch (error) {
    problems.push(`releasing ${lockPath} failed: ${error.message}`);
  }
  if (!problems.length) return result;
  return result.python ? cannot("python", problems.join("; ")) : { ...result, detail: `${result.detail}; also ${problems.join("; ")}` };
}

// Returns { python, source, shim } or { cannot_run: <tool>, detail }.
export function resolvePython({ env = process.env, stateRoot, pinsDir, lockWaitMs = LOCK_WAIT_MS } = {}) {
  let pins;
  try {
    pins = readPins(pinsDir);
  } catch (error) {
    return cannot("ratchet-python-pins", error.message);
  }
  const home = env.HOME || homedir();
  const root = stateRoot ?? join(home, ".local/state/golems/ratchet-python");
  if (!isAbsolute(root)) return cannot("ratchet-python-state", `state directory ${root} is not absolute`);
  try {
    mkdirSync(root, { recursive: true });
  } catch (error) {
    return cannot("ratchet-python-state", `cannot create state directory ${root}: ${error.message}`);
  }
  const found = env.PYTHON_BIN ? explicit(pins, env) : managed(pins, root, env, lockWaitMs);
  if (!found.python) return found;
  return { ...found, shim: shim(root, found.python) };
}

// The environment a Python row runs with: the resolved interpreter first on PATH and in PYTHON_BIN.
export const pythonRowEnv = (resolved, env = process.env) => ({ ...env, PATH: `${resolved.shim}:${env.PATH ?? ""}`, PYTHON_BIN: resolved.python });
