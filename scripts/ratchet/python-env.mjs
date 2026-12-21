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
import { accessSync, constants, existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const PINS_DIR = join(dirname(fileURLToPath(import.meta.url)), "python");
const READY = ".ratchet-ready";
const FIX = "install uv so the ratchet can build its pinned environment from scripts/ratchet/python/, or set PYTHON_BIN to a Python that has scripts/ratchet/python/requirements.txt installed";

export const isPythonRow = (row) => /\bpython3?\b|\bPYTHON_BIN\b/.test(row.command ?? "");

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

// { missing: [] } when every module imports, { missing: [names] } when some do not,
// { error } when the interpreter did not start or answer.
export function probe(python, modules, env) {
  const code = "import importlib.util, sys\nmissing = [n for n in sys.argv[1:] if importlib.util.find_spec(n) is None]\nprint('ratchet-missing=' + ','.join(missing))\nsys.exit(1 if missing else 0)";
  // Same flags and environment the rows get, so a user-site or PYTHONPATH install counts here too.
  const run = spawnSync(python, ["-c", code, ...modules], { encoding: "utf8", env, timeout: 60_000 });
  if (run.error || run.status === null) return { error: run.error?.message ?? `killed by ${run.signal}` };
  const answer = /^ratchet-missing=(.*)$/m.exec(run.stdout ?? "");
  if (!answer || run.status > 1) return { error: `exit ${run.status}: ${lastLine(run.stderr)}` };
  return { missing: answer[1] ? answer[1].split(",") : [] };
}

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
  if (found.missing.length) return cannot(found.missing.join(","), `PYTHON_BIN=${named} cannot import ${found.missing.join(", ")}`);
  return { python, source: "PYTHON_BIN" };
}

function managed(pins, stateRoot, env) {
  const key = createHash("sha256").update(`${pins.version}\n${pins.requirements}`).digest("hex").slice(0, 16);
  const venv = join(stateRoot, `py${pins.version}-${key}`);
  const python = join(venv, "bin", "python");
  const usable = () => existsSync(join(venv, READY)) && probe(python, pins.modules, env).missing?.length === 0;
  if (usable()) return { python, source: venv };
  const uv = which("uv", env);
  if (!uv) return cannot("uv", `no PYTHON_BIN and no uv on PATH to build the pinned Python ${pins.version} environment`);
  // Build beside the final path, then rename: a reader never sees a half-built environment, and of
  // two concurrent builders the second simply finds the first one's result.
  const build = `${venv}.build-${process.pid}-${Date.now()}`;
  const steps = [
    ["venv", "--no-config", "--quiet", "--relocatable", "--python", pins.version, build],
    ["pip", "install", "--no-config", "--quiet", "--python", join(build, "bin", "python"), "-r", join(pins.dir, "requirements.txt")],
  ];
  try {
    for (const args of steps) {
      const run = spawnSync(uv, args, { cwd: stateRoot, encoding: "utf8", env, timeout: 600_000 });
      if (run.status !== 0) {
        const why = run.error?.message ?? (lastLine(run.stderr) || `exit ${run.status ?? run.signal}`);
        return cannot(pins.modules.join(","), `uv ${args[0]} for the pinned Python ${pins.version} environment failed: ${why}`);
      }
    }
    writeFileSync(join(build, READY), `${pins.version}\n${pins.requirements}`);
    if (existsSync(venv) && !existsSync(join(venv, READY))) rmSync(venv, { recursive: true, force: true });
    try { renameSync(build, venv); } catch {}
  } catch (error) {
    return cannot(pins.modules.join(","), `building the pinned Python ${pins.version} environment failed: ${error.message}`);
  } finally {
    rmSync(build, { recursive: true, force: true });
  }
  const found = existsSync(join(venv, READY)) ? probe(python, pins.modules, env) : { error: "no environment after the build" };
  if (found.error) return cannot("python", `the pinned Python ${pins.version} environment did not start: ${found.error}`);
  if (found.missing.length) return cannot(found.missing.join(","), `the pinned Python ${pins.version} environment cannot import ${found.missing.join(", ")}`);
  return { python, source: venv };
}

// Returns { python, source, shim } or { cannot_run: <tool>, detail }.
export function resolvePython({ env = process.env, stateRoot, pinsDir } = {}) {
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
  const found = env.PYTHON_BIN ? explicit(pins, env) : managed(pins, root, env);
  if (!found.python) return found;
  return { ...found, shim: shim(root, found.python) };
}

// The environment a Python row runs with: the resolved interpreter first on PATH and in PYTHON_BIN.
export const pythonRowEnv = (resolved, env = process.env) => ({ ...env, PATH: `${resolved.shim}:${env.PATH ?? ""}`, PYTHON_BIN: resolved.python });
