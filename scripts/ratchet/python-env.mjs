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
import { createHash } from "node:crypto";
import { accessSync, constants, existsSync, mkdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const PINS_DIR = join(dirname(fileURLToPath(import.meta.url)), "python");
const READY = ".ratchet-ready";
const FIX = "install uv so the ratchet can build its pinned environment from scripts/ratchet/python/, or set PYTHON_BIN to a Python that has scripts/ratchet/python/requirements.txt installed";

// Rows whose command does not name Python but whose script runs python3 (rows.json stays a pure
// measurement contract, so the marking lives here). scripts/tests/ratchet-python-env.test.mjs
// fails when a row's referenced script invokes Python and the row is not marked.
export const INDIRECT_PYTHON_ROWS = new Set([
  "worktree-close-scope-and-owner", // test-worktree-close.bats runs python3 fixtures
  "prepush-selection", // runs python3 -m pytest --collect-only
  "private-gate-count", // mac/count.sh reads the manifest with python3
  "disk-free-floor", // mac/disk-free-floor.sh runs worktree-disk-floor.py
  "owner-catalog-skill-links", // catalog-skill-links.test.mjs spawns python3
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
    const path = join(dir, name);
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

const LOCK_STALE_MS = 30 * 60_000; // longer than both uv steps' timeouts together
const sleep = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);

// An atomic mkdir lock. Waits up to waitMs; a lock older than LOCK_STALE_MS belongs to a run that
// died and is taken over. Returns false when the wait ran out.
function lock(path, waitMs) {
  const deadline = Date.now() + waitMs;
  for (;;) {
    try {
      mkdirSync(path);
      return true;
    } catch (error) {
      if (error.code !== "EEXIST") throw error;
    }
    let age;
    try { age = Date.now() - statSync(path).mtimeMs; } catch { continue; } // released meanwhile
    if (age > LOCK_STALE_MS) {
      rmSync(path, { recursive: true, force: true });
      continue;
    }
    if (Date.now() >= deadline) return false;
    sleep(Math.min(500, Math.max(1, deadline - Date.now())));
  }
}

function managed(pins, stateRoot, env, lockWaitMs) {
  const key = createHash("sha256").update(`${pins.version}\n${pins.requirements}`).digest("hex").slice(0, 16);
  const venv = join(stateRoot, `py${pins.version}-${key}`);
  const python = join(venv, "bin", "python");
  const check = () => (existsSync(join(venv, READY)) ? probe(python, pins.modules, env) : { error: "not built" });
  const usable = (found) => found.missing?.length === 0;
  if (usable(check())) return { python, source: venv };
  const uv = which("uv", env);
  if (!uv) return cannot("uv", `no PYTHON_BIN and no uv on PATH to build the pinned Python ${pins.version} environment`);
  // Building and publishing happen under one lock, so exactly one run replaces a missing or broken
  // environment (even one marked ready) and the others wait for its result.
  const lockPath = `${venv}.lock`;
  try {
    if (!lock(lockPath, lockWaitMs)) return cannot("python", `another ratchet run holds ${lockPath}; remove it if no build is running`);
  } catch (error) {
    return cannot("python", `cannot lock ${lockPath}: ${error.message}`);
  }
  // Built beside the final path and renamed in, so a reader never sees a half-built environment.
  const build = `${venv}.build-${process.pid}-${Date.now()}`;
  const steps = [
    ["venv", "--no-config", "--quiet", "--relocatable", "--python", pins.version, build],
    ["pip", "install", "--no-config", "--quiet", "--python", join(build, "bin", "python"), "-r", join(pins.dir, "requirements.txt")],
  ];
  try {
    // Another run may have repaired it while this one waited for the lock.
    if (usable(check())) return { python, source: venv };
    for (const args of steps) {
      const run = spawnSync(uv, args, { cwd: stateRoot, encoding: "utf8", env, timeout: 600_000 });
      if (run.status !== 0) {
        const why = run.error?.message ?? (lastLine(run.stderr) || `exit ${run.status ?? run.signal}`);
        return cannot(pins.modules.join(","), `uv ${args[0]} for the pinned Python ${pins.version} environment failed: ${why}`);
      }
    }
    writeFileSync(join(build, READY), `${pins.version}\n${pins.requirements}`);
    // What is there failed its check, and this run holds the lock: replace it. Any error here is
    // unexpected and is reported below, never swallowed.
    rmSync(venv, { recursive: true, force: true });
    renameSync(build, venv);
  } catch (error) {
    return cannot(pins.modules.join(","), `building or publishing the pinned Python ${pins.version} environment failed: ${error.message}`);
  } finally {
    rmSync(build, { recursive: true, force: true });
    rmSync(lockPath, { recursive: true, force: true });
  }
  // Revalidate what was published before any row uses it.
  const found = check();
  if (found.error) return cannot("python", `the pinned Python ${pins.version} environment did not start: ${found.error}`);
  if (found.missing.length) return cannot(found.missing.join(","), `the pinned Python ${pins.version} environment cannot import ${describe(found)}`);
  return { python, source: venv };
}

// Returns { python, source, shim } or { cannot_run: <tool>, detail }.
export function resolvePython({ env = process.env, stateRoot, pinsDir, lockWaitMs = LOCK_STALE_MS } = {}) {
  let pins;
  try {
    pins = readPins(pinsDir);
  } catch (error) {
    return cannot("ratchet-python-pins", error.message);
  }
  const home = env.HOME || homedir();
  const root = stateRoot ?? join(home, ".local/state/golems/ratchet-python");
  if (!isAbsolute(root)) return cannot("ratchet-python-state", `state directory ${root} is not absolute`);
  mkdirSync(root, { recursive: true });
  const found = env.PYTHON_BIN ? explicit(pins, env) : managed(pins, root, env, lockWaitMs);
  if (!found.python) return found;
  return { ...found, shim: shim(root, found.python) };
}

// The environment a Python row runs with: the resolved interpreter first on PATH and in PYTHON_BIN.
export const pythonRowEnv = (resolved, env = process.env) => ({ ...env, PATH: `${resolved.shim}:${env.PATH ?? ""}`, PYTHON_BIN: resolved.python });
