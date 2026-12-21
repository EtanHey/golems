import { afterEach, describe, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

import { isPythonRow, readPins, resolvePython } from "../ratchet/python-env.mjs";
import { runRows } from "../ratchet/run-rows.mjs";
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
  /bin/mkdir -p "$last/bin" && printf '#!/bin/sh\\nexec "${systemPython}" "$@"\\n' > "$last/bin/python" && /bin/chmod +x "$last/bin/python"
  exit $?
fi
echo "error: fixture network is down" >&2
exit "\${UV_PIP_EXIT:-0}"
`;
const noPytest = "#!/bin/sh\necho ratchet-missing=pytest\nexit 1\n";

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
