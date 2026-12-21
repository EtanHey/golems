import { afterEach, describe, expect, test } from "bun:test";
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, unlinkSync, utimesSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

import { INDIRECT_PYTHON_ROWS, INVOKES_PYTHON, isPythonRow, readPins, resolvePython } from "../ratchet/python-env.mjs";
import { pythonFor, runRows } from "../ratchet/run-rows.mjs";
import { evaluate, renderTable } from "../ratchet/table.mjs";

const HEAD = "c".repeat(40);
const scratch = [];
afterEach(() => {
  for (const path of scratch.splice(0)) rmSync(path, { recursive: true, force: true });
});

function dir() {
  mkdirSync(resolve("docs.local/ratchet-python-tests"), { recursive: true });
  const path = mkdtempSync(resolve("docs.local/ratchet-python-tests/case-"));
  scratch.push(path);
  return path;
}

const systemPython = spawnSync("sh", ["-c", "command -v python3"], { encoding: "utf8" }).stdout.trim();
// Fixture pins: `json` is stdlib, so the real interpreter imports it; the made-up module is never installed.
function pins(root, modules = ["json"]) {
  const path = join(root, "pins");
  mkdirSync(path, { recursive: true });
  writeFileSync(join(path, ".python-version"), "3.11\n");
  writeFileSync(join(path, "requirements.txt"), modules.map((name) => `${name}==1.0`).join("\n") + "\n");
  return path;
}

// A bin directory holding exactly the named fakes, so PATH never reaches a real uv or python3.
function bin(root, files) {
  const path = join(root, "bin");
  mkdirSync(path, { recursive: true });
  for (const [name, body] of Object.entries(files)) writeFileSync(join(path, name), body, { mode: 0o755 });
  return path;
}

// A fake uv: `venv <dir>` makes a "venv" whose python execs the real interpreter; `pip install`
// exits UV_PIP_EXIT. Every call is logged.
const fakeUv = (log) => `#!/bin/sh
echo "uv $*" >> '${log}'
if [ "$1" = venv ]; then
  for last; do :; done
  /bin/mkdir -p "$last/bin" || exit 1
  if [ -n "$FAKE_BROKEN_PY" ]; then printf '#!/bin/sh\\nexit 3\\n' > "$last/bin/python"
  else printf '#!/bin/sh\\nexec "${systemPython}" "$@"\\n' > "$last/bin/python"; fi
  /bin/chmod +x "$last/bin/python"
  exit $?
fi
echo "error: fixture network is down" >&2
exit "\${UV_PIP_EXIT:-0}"
`;

describe("resolvePython", () => {
  test("the repo pins name an interpreter version and the packages the rows import", () => {
    const repo = readPins();
    expect(repo.version).toBe("3.11");
    expect(repo.modules).toEqual(["pytest", "pyflakes"]);
  });

  test("an explicit PYTHON_BIN that imports the pins wins, behind a PATH shim", () => {
    const root = dir();
    const out = resolvePython({ env: { PATH: bin(root, {}), PYTHON_BIN: systemPython, HOME: root }, pinsDir: pins(root) });
    expect(out).toMatchObject({ python: systemPython, source: "PYTHON_BIN" });
    const shimmed = spawnSync("/bin/sh", ["-c", "python3 -c 'import sys; print(sys.version_info[0])'"], { encoding: "utf8", env: { PATH: out.shim } });
    expect(shimmed.stdout.trim()).toBe("3");
    expect(readFileSync(join(out.shim, "python3"), "utf8")).toContain(`exec '${systemPython}'`);
  });

  test("an explicit PYTHON_BIN without a pin is CANNOT RUN HERE naming it, with no fallback to uv", () => {
    const root = dir();
    const log = join(root, "uv.log");
    writeFileSync(log, "");
    const env = { PATH: bin(root, { uv: fakeUv(log) }), PYTHON_BIN: systemPython, HOME: root };
    const out = resolvePython({ env, pinsDir: pins(root, ["json", "ratchet_fixture_never_installed"]) });
    expect(out.python).toBeUndefined();
    expect(out.cannot_run).toBe("ratchet_fixture_never_installed");
    expect(out.detail).toContain(`PYTHON_BIN=${systemPython} cannot import ratchet_fixture_never_installed`);
    expect(out.detail).toContain("fix: install uv");
    expect(readFileSync(log, "utf8")).toBe("");
  });

  test("a PYTHON_BIN that is not found or does not start names python", () => {
    const root = dir();
    const missing = resolvePython({ env: { PATH: bin(root, {}), PYTHON_BIN: "python-not-here", HOME: root }, pinsDir: pins(root) });
    expect(missing).toMatchObject({ cannot_run: "python" });
    const broken = resolvePython({ env: { PATH: bin(root, {}), PYTHON_BIN: "/bin/false", HOME: root }, pinsDir: pins(root) });
    expect(broken).toMatchObject({ cannot_run: "python" });
  });

  test("without PYTHON_BIN or uv it is CANNOT RUN HERE uv, never the python3 on PATH", () => {
    const root = dir();
    // A python3 that has everything is first on PATH; using it would be the old bare-python3 bug.
    const path = bin(root, { python3: `#!/bin/sh\nexec "${systemPython}" "$@"\n` });
    const out = resolvePython({ env: { PATH: path, HOME: root }, pinsDir: pins(root) });
    expect(out).toMatchObject({ cannot_run: "uv" });
    expect(out.detail).toContain("no uv on PATH");
  });

  test("uv builds the pinned environment once, then reuses it", () => {
    const root = dir();
    const log = join(root, "uv.log");
    writeFileSync(log, "");
    const env = { PATH: bin(root, { uv: fakeUv(log) }), HOME: root };
    const first = resolvePython({ env, pinsDir: pins(root) });
    expect(first.source).toMatch(/\.local\/state\/golems\/ratchet-python\/py3\.11-[0-9a-f]{16}$/);
    expect(first.python).toBe(join(first.source, "bin", "python"));
    const calls = readFileSync(log, "utf8");
    expect(calls).toMatch(/^uv venv --no-config --quiet --relocatable --python 3\.11 /m);
    expect(calls).toMatch(/^uv pip install --no-config --quiet --python .* -r .*requirements\.txt$/m);
    expect(resolvePython({ env, pinsDir: pins(root) })).toEqual(first);
    expect(readFileSync(log, "utf8")).toBe(calls);
    expect(readdirSync(dirname(first.source)).filter((name) => name.includes(".build-"))).toEqual([]);
  });

  test("a failed build is CANNOT RUN HERE naming the pinned packages and leaves no environment", () => {
    const root = dir();
    const log = join(root, "uv.log");
    const env = { PATH: bin(root, { uv: fakeUv(log) }), HOME: root, UV_PIP_EXIT: "2" };
    const out = resolvePython({ env, pinsDir: pins(root, ["pytest", "pyflakes"]) });
    expect(out.cannot_run).toBe("pytest,pyflakes");
    expect(out.detail).toContain("uv pip for the pinned Python 3.11 environment failed: error: fixture network is down");
    expect(readdirSync(join(root, ".local/state/golems/ratchet-python")).filter((name) => name.startsWith("py"))).toEqual([]);
  });

  test("Python rows are the ones whose command names python3, python or PYTHON_BIN", () => {
    expect(isPythonRow({ command: "python3 -m pytest -q x.py" })).toBe(true);
    expect(isPythonRow({ command: 'cd t && HOME="$H" python3 -B a.py' })).toBe(true);
    expect(isPythonRow({ command: '"${PYTHON_BIN:-python3}" -m pytest' })).toBe(true);
    expect(isPythonRow({ command: "node --test a.test.mjs" })).toBe(false);
    expect(isPythonRow({ command: "bats scripts/tests/x.bats" })).toBe(false);
  });
});

const row = (id, command, extra = {}) => ({ id, metric: id, kind: "unit", runner: "ci", direction: "pass", ceiling: true, command, ...extra });

describe("runRows with the resolver", () => {
  test("a Python row that cannot run is not started and names the tool; other rows still run", () => {
    const cwd = dir();
    const python = { cannot_run: "pytest", detail: "fixture: no pytest; fix: install uv" };
    const rows = { schema: 1, rows: [row("py", "touch ran-py; python3 -m pytest -q"), row("node", "touch ran-node")] };
    const lines = [];
    const out = runRows({ rows, head: HEAD, cwd, python, log: (line) => lines.push(line) });
    expect(out.results.py).toEqual({ cannot_run: "pytest", detail: "fixture: no pytest; fix: install uv" });
    expect(out.results.node).toEqual({ value: true, detail: "exit 0" });
    expect(existsSync(join(cwd, "ran-py"))).toBe(false);
    expect(lines).toHaveLength(2);
    expect(lines[0]).toContain("ratchet row py: CANNOT RUN HERE pytest");
  });

  test("every row, Python or not, runs with the resolved interpreter first on PATH and in PYTHON_BIN", () => {
    const cwd = dir();
    const python = resolvePython({ env: { PATH: bin(cwd, {}), PYTHON_BIN: systemPython, HOME: cwd }, pinsDir: pins(cwd) });
    const check = `test "$(command -v python3)" = '${join(python.shim, "python3")}' && test "$PYTHON_BIN" = '${systemPython}'`;
    // `indirect` stands for a node row whose test shells out to python3 (prepush-selection).
    const rows = { schema: 1, rows: [row("py", `${check} # python3 row`), row("indirect", check)] };
    expect(runRows({ rows, head: HEAD, cwd, python }).results).toEqual({ py: { value: true, detail: "exit 0" }, indirect: { value: true, detail: "exit 0" } });
  });

  test("a non-Python row still runs, on the unchanged PATH, when no interpreter resolves", () => {
    const cwd = dir();
    const python = { cannot_run: "uv", detail: "fixture: no uv" };
    expect(runRows({ rows: { schema: 1, rows: [row("node", "true")] }, head: HEAD, cwd, python }).results.node).toEqual({ value: true, detail: "exit 0" });
  });
});

describe("table status", () => {
  const real = { id: "py-real", metric: "python real row", kind: "real", runner: "ci", direction: "pass", ceiling: true, bug_sha: "a".repeat(40), fix_sha: "b".repeat(40), command: "python3 -m pytest" };
  const count = { id: "py-count", metric: "python count", kind: "unit", runner: "ci", direction: "max", ceiling: 5, command: "python3 count.py" };
  const rows = { schema: 1, rows: [real, count] };
  const judge = (values) => evaluate({ rows, baseRows: rows, results: { head_sha: HEAD, results: values }, head: HEAD });

  test("CANNOT RUN HERE is never a PASS, even beside a passing value", () => {
    const evaluation = judge({ "py-real": { cannot_run: "pytest", detail: "no pytest; fix: install uv", value: true }, "py-count": { cannot_run: "uv", detail: "no uv" } });
    expect(evaluation.rows.map((r) => r.status)).toEqual(["CANNOT RUN HERE", "CANNOT RUN HERE"]);
    expect(evaluation.ok).toBe(false);
    expect(evaluation.realPass).toBe(0);
    const table = renderTable(evaluation, { marker: "fixture" });
    expect(table).toContain("| CANNOT RUN HERE `pytest` |");
    expect(table).toContain("no pytest; fix: install uv");
    expect(table).toContain("Verdict: **FAIL**");
  });

  test("a row that ran and failed stays FAIL; a malformed tool name stays MISSING", () => {
    const evaluation = judge({ "py-real": { value: false, detail: "exit 1" }, "py-count": { cannot_run: "py`test | <b>", value: 1 } });
    expect(evaluation.rows.map((r) => r.status)).toEqual(["FAIL", "MISSING"]);
    expect(judge({ "py-real": { cannot_run: 5, value: true }, "py-count": 1 }).rows.map((r) => r.status)).toEqual(["MISSING", "PASS"]);
  });

  test("a perf row that could not start reads CANNOT RUN HERE, not a guessed number", () => {
    const perf = { id: "py-perf", kind: "perf", runner: "ci", metric: "startup_ms", direction: "max", ceiling: 100, status: "enforced", command: "python3 -c pass" };
    const perfRows = { schema: 1, rows: [perf] };
    const evaluation = evaluate({ rows: perfRows, baseRows: perfRows, results: { head_sha: HEAD, results: { "py-perf": { cannot_run: "uv", detail: "no uv" } } }, head: HEAD });
    expect(evaluation.rows[0].status).toBe("CANNOT RUN HERE");
    expect(evaluation.ok).toBe(false);
  });
});

// Review r1 (#1672) findings B1-B5. Each test failed at d95ddec6.
describe("review r1 guards", () => {
  const perfRow = (status) => ({ id: "py", kind: "perf", runner: "ci", metric: "startup_ms", direction: "max", ceiling: 100, status, command: "python3 -c pass" });
  const samples = () => Array(7).fill(1);
  const judgePerf = (status, entry) => {
    const rows = { schema: 1, rows: [perfRow(status)] };
    return evaluate({ rows, baseRows: rows, head: HEAD, results: { head_sha: HEAD, results: { py: entry } }, baseline: { results: { py: { samples: samples() } } } });
  };
  // The real table CLI in a throwaway git repo whose base commit already has the row file.
  function tableCli(rows, values) {
    const cwd = dir();
    const git = (...args) => execFileSync("git", ["-C", cwd, ...args], { encoding: "utf8", stdio: "pipe" });
    git("init", "-q");
    writeFileSync(join(cwd, "rows.json"), JSON.stringify(rows));
    git("add", "-A");
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base");
    writeFileSync(join(cwd, "results.json"), JSON.stringify({ head_sha: HEAD, results: values }));
    return spawnSync(process.execPath, [resolve(import.meta.dir, "../ratchet/table.mjs"), "--rows", join(cwd, "rows.json"),
      "--results", join(cwd, "results.json"), "--head", HEAD, "--base-ref", git("rev-parse", "HEAD").trim()], { encoding: "utf8" });
  }

  test("B1: a report-only perf row that CANNOT RUN HERE publishes ok:false, Verdict FAIL and exit 1", () => {
    const evaluation = judgePerf("report-only", { cannot_run: "uv", detail: "no uv" });
    expect(evaluation.rows[0].status).toBe("CANNOT RUN HERE");
    expect(evaluation.ok).toBe(false);
    const table = renderTable(evaluation, { marker: "fixture" });
    expect(table).toContain('"ok":false');
    expect(table).toContain("Verdict: **FAIL**");
    const run = tableCli({ schema: 1, rows: [perfRow("report-only")] }, { py: { cannot_run: "uv", detail: "no uv" } });
    expect(run.status).toBe(1);
    expect(run.stdout).toContain('"ok":false');
    expect(run.stdout).toContain("::error::py: CANNOT RUN HERE uv");
    // Control: the same report-only row with valid samples stays report-only green.
    expect(tableCli({ schema: 1, rows: [perfRow("report-only")] }, { py: { samples: samples() } }).status).toBe(0);
  });

  test("B2: an enforced perf row whose tool name is malformed is MISSING, whatever samples sit beside it", () => {
    for (const bad of ["bad tool", "", null, 5, "py`test"]) {
      const evaluation = judgePerf("enforced", { cannot_run: bad, samples: samples() });
      expect(evaluation.rows[0].status).toBe("MISSING");
      expect(evaluation.rows[0].value).toBeUndefined();
      expect(evaluation.ok).toBe(false);
    }
    expect(judgePerf("enforced", { samples: samples() }).rows[0].status).toBe("PASS");
  });

  test("B3: rows that reach python3 through their script are Python rows, and the list stays complete", () => {
    const rows = JSON.parse(readFileSync(resolve(import.meta.dir, "../ratchet/rows.json"), "utf8")).rows;
    const ids = new Set(rows.map((row) => row.id));
    for (const id of INDIRECT_PYTHON_ROWS) expect(ids.has(id)).toBe(true);
    const unmarked = rows.filter((row) => !isPythonRow(row)).filter((row) => {
      const files = (row.command.match(/(?:scripts|skills)\/[\w./-]+/g) ?? []).map((path) => resolve(import.meta.dir, "../..", path));
      return files.some((path) => existsSync(path) && INVOKES_PYTHON.test(readFileSync(path, "utf8")));
    });
    expect(unmarked.map((row) => row.id)).toEqual([]);
    expect(isPythonRow({ id: "prepush-selection", command: "node --test scripts/tests/prepush-selection.test.mjs" })).toBe(true);
    expect(isPythonRow({ id: "hooks-status", command: "scripts/ratchet/mac/status.sh" })).toBe(false);
  });

  test("B3: an indirect Python row alone triggers resolution, and a failed one makes it CANNOT RUN HERE", () => {
    const cwd = dir();
    const only = { schema: 1, rows: [row("prepush-selection", "touch ran")] };
    const failed = { cannot_run: "uv", detail: "fixture: no uv" };
    expect(pythonFor(only)).toBeDefined();
    expect(runRows({ rows: only, head: HEAD, cwd, python: failed }).results["prepush-selection"]).toEqual(failed);
    expect(existsSync(join(cwd, "ran"))).toBe(false);
    expect(pythonFor({ schema: 1, rows: [row("node", "true")] })).toBeUndefined();
  });

  test("B4: a pin that is found but cannot import is CANNOT RUN HERE with its import error", () => {
    const root = dir();
    const broken = join(root, "broken");
    mkdirSync(broken);
    writeFileSync(join(broken, "ratchet_broken_fixture.py"), 'raise ImportError("fixture")\n');
    const out = resolvePython({ env: { PATH: bin(root, {}), PYTHON_BIN: systemPython, PYTHONPATH: broken, HOME: root }, pinsDir: pins(root, ["json", "ratchet_broken_fixture"]) });
    expect(out.python).toBeUndefined();
    expect(out.cannot_run).toBe("ratchet_broken_fixture");
    expect(out.detail).toContain("cannot import ratchet_broken_fixture (ImportError: fixture)");
  });

  test("B5: a ready environment that broke is rebuilt and revalidated", () => {
    const root = dir();
    const log = join(root, "uv.log");
    writeFileSync(log, "");
    const env = { PATH: bin(root, { uv: fakeUv(log) }), HOME: root };
    const first = resolvePython({ env, pinsDir: pins(root) });
    expect(first.python).toBeDefined();
    unlinkSync(first.python);
    const repaired = resolvePython({ env, pinsDir: pins(root) });
    expect(repaired).toMatchObject({ python: first.python, source: first.source });
    expect(spawnSync(repaired.python, ["-c", "import json"]).status).toBe(0);
    expect(readFileSync(log, "utf8").match(/^uv venv /gm)).toHaveLength(2);
    expect(readdirSync(dirname(first.source)).filter((name) => /\.(build-|lock)/.test(name))).toEqual([]);
  });

  test("B5: a published environment that fails its probe is never handed to rows", () => {
    const root = dir();
    const env = { PATH: bin(root, { uv: fakeUv(join(root, "uv.log")) }), HOME: root, FAKE_BROKEN_PY: "1" };
    expect(resolvePython({ env, pinsDir: pins(root) })).toMatchObject({ cannot_run: "python" });
  });

  test("B5: builds wait for a live lock and take over a stale one", () => {
    const root = dir();
    const env = { PATH: bin(root, { uv: fakeUv(join(root, "uv.log")) }), HOME: root };
    const probeRun = resolvePython({ env, pinsDir: pins(root) });
    rmSync(probeRun.source, { recursive: true, force: true });
    const lockPath = `${probeRun.source}.lock`;
    mkdirSync(lockPath);
    expect(resolvePython({ env, pinsDir: pins(root), lockWaitMs: 50 })).toMatchObject({ cannot_run: "python" });
    const old = new Date(Date.now() - 31 * 60_000);
    utimesSync(lockPath, old, old);
    expect(resolvePython({ env, pinsDir: pins(root), lockWaitMs: 50 }).python).toBe(probeRun.python);
    expect(existsSync(lockPath)).toBe(false);
  });
});
