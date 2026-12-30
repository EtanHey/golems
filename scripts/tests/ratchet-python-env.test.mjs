import { afterEach, describe, expect, test } from "bun:test";
import { execFileSync, spawn, spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, readlinkSync, rmSync, symlinkSync, unlinkSync, utimesSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

import { acquireLock, HOST_INTERPRETER_INSPECTION, INDIRECT_PYTHON_ROWS, INVOKES_PYTHON, isPythonRow, processStart, readPins, releaseLock, resolvePython } from "../ratchet/python-env.mjs";
import { NOT_EXECUTED_EDGES, pythonReach, unlistedPythonRows } from "../ratchet/python-reach.mjs";
import { pythonFor, runRows } from "../ratchet/run-rows.mjs";
import { evaluate, renderTable } from "../ratchet/table.mjs";
import { realNode } from "./lib/node-home.mjs";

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
// exits UV_PIP_EXIT. Every call is logged. With UV_GATE, `venv` marks $UV_GATE.started and waits
// for $UV_GATE.go (a builder paused mid-build). With FAKE_FREEZE_TREES, it makes the build's parent
// directory read-only, so removing the unpublished build fails.
const fakeUv = (log) => `#!/bin/sh
echo "uv $*" >> '${log}'
if [ "$1" = venv ]; then
  for last; do :; done
  if [ -n "$UV_GATE" ]; then
    : > "$UV_GATE.started"
    while [ ! -e "$UV_GATE.go" ]; do /bin/sleep 0.05; done
  fi
  /bin/mkdir -p "$last/bin" || exit 1
  if [ -n "$FAKE_FREEZE_TREES" ]; then /bin/chmod 555 "$(/usr/bin/dirname "$last")"; fi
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
    expect(first.source).toMatch(/\.local\/state\/golems\/ratchet-python\/py3\.11-[0-9a-f]{16}\.current$/);
    expect(first.python).toBe(join(first.source, "bin", "python"));
    const calls = readFileSync(log, "utf8");
    expect(calls).toMatch(/^uv venv --no-config --quiet --relocatable --python 3\.11 /m);
    expect(calls).toMatch(/^uv pip install --no-config --quiet --python .* -r .*requirements\.txt$/m);
    expect(resolvePython({ env, pinsDir: pins(root) })).toEqual(first);
    expect(readFileSync(log, "utf8")).toBe(calls);
    expect(readdirSync(dirname(first.source)).filter((name) => name.includes(".build-"))).toEqual([]);
  });

  test("failed publication removes only the staging link on every retry", () => {
    const root = dir();
    const stateRoot = join(root, "state");
    const env = { PATH: bin(root, { uv: fakeUv(join(root, "uv.log")) }), HOME: root };
    const options = { env, stateRoot, pinsDir: pins(root) };
    const { source } = resolvePython(options);
    const published = readlinkSync(source);
    unlinkSync(source);
    mkdirSync(source);
    for (let attempt = 0; attempt < 2; attempt++) {
      const result = resolvePython(options);
      expect(result.cannot_run).toBe("json");
      expect(result.detail).toContain("publishing");
      expect(lstatSync(source).isDirectory()).toBe(true);
      expect(readdirSync(stateRoot).filter(name => name.includes(".next-") || name.endsWith(".lock"))).toEqual([]);
      expect(existsSync(join(published, "bin", "python"))).toBe(true);
      expect(readdirSync(join(stateRoot, "trees"))).toHaveLength(1);
    }
  });

  test("a failed build is CANNOT RUN HERE naming the pinned packages and leaves no environment", () => {
    const root = dir();
    const log = join(root, "uv.log");
    const env = { PATH: bin(root, { uv: fakeUv(log) }), HOME: root, UV_PIP_EXIT: "2" };
    const out = resolvePython({ env, pinsDir: pins(root, ["pytest", "pyflakes"]) });
    expect(out.cannot_run).toBe("pytest,pyflakes");
    expect(out.detail).toContain("uv pip for the pinned Python 3.11 environment failed: error: fixture network is down");
    expect(readdirSync(join(root, ".local/state/golems/ratchet-python")).filter((name) => name.startsWith("py"))).toEqual([]);
    expect(readdirSync(join(root, ".local/state/golems/ratchet-python/trees"))).toEqual([]);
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
  function mixedRows(home, cwd) {
    const rows = join(home, "rows.json"), out = join(home, "out.json");
    writeFileSync(rows, JSON.stringify({ schema: 1, rows: [row("py", "python3 run"), row("plain", "true")] }));
    const run = spawnSync(realNode, [resolve(import.meta.dir, "../ratchet/run-rows.mjs"),
      "--rows", rows, "--head", HEAD, "--cwd", cwd, "--out", out], {
      cwd: home, encoding: "utf8", env: { HOME: home, PATH: "bin:/bin", PYTHON_BIN: "python3" },
    });
    expect(run.status, run.stderr).toBe(0);
    return JSON.parse(readFileSync(out, "utf8")).results;
  }

  test("relative PATH keeps the probed interpreter across row directories", () => {
    const home = dir(), cwd = dir();
    bin(home, { python3: '#!/bin/sh\nif [ "$1" = -c ]; then echo "ratchet-probe={}"; else echo A > ran; fi\n' });
    bin(cwd, { python3: "#!/bin/sh\necho B > ran\n" });
    expect(mixedRows(home, cwd).py.value).toBe(true);
    expect(readFileSync(join(cwd, "ran"), "utf8")).toBe("A\n");
  });

  test("a file at the Python state directory leaves ordinary rows runnable", () => {
    const home = dir(), state = join(home, ".local/state/golems/ratchet-python");
    mkdirSync(dirname(state), { recursive: true });
    writeFileSync(state, "keep");
    const results = mixedRows(home, home);
    expect(results.py.cannot_run).toBe("ratchet-python-state");
    expect(results.py.detail).toContain(state);
    expect(results.plain.value).toBe(true);
    expect(readFileSync(state, "utf8")).toBe("keep");
  });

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

  test("module body reads happen once per traversal", () => {
    const root = dir();
    writeFileSync(join(root, "start.mjs"), 'import "./child.mjs";');
    writeFileSync(join(root, "child.mjs"), 'run("python3");');
    const output = execFileSync("node", ["--input-type=module", "-e", `
      import fs from "node:fs";
      import { syncBuiltinESMExports } from "node:module";
      import { pythonReach } from "./scripts/ratchet/python-reach.mjs";
      const read = fs.readFileSync, files = [];
      fs.readFileSync = (path, ...args) => {
        files.push(path.split("/").pop());
        return read(path, ...args);
      };
      syncBuiltinESMExports();
      const result = pythonReach("node start.mjs", { root: process.argv[1] });
      console.log(JSON.stringify({ files, hits: result.python }));
    `, root], { encoding: "utf8", env: { PATH: process.env.PATH } });
    expect(JSON.parse(output)).toEqual({ files: ["start.mjs", "child.mjs"],
      hits: [{ file: "child.mjs", via: ["start.mjs", "child.mjs"] }] });
  });

  test("B3: rows that reach python3 through their script are Python rows, and the list stays complete", () => {
    const rows = JSON.parse(readFileSync(resolve(import.meta.dir, "../ratchet/rows.json"), "utf8")).rows;
    const ids = new Set(rows.map((row) => row.id));
    for (const id of INDIRECT_PYTHON_ROWS) expect(ids.has(id)).toBe(true);
    // Followed transitively through imports and script paths, not just the command's own files.
    const byCommand = new Map();
    const reach = command => {
      if (!byCommand.has(command)) byCommand.set(command, pythonReach(command));
      return byCommand.get(command);
    };
    expect(rows.filter(row => !isPythonRow(row) && reach(row.command).python.length).map(row => row.id)).toEqual([]);
    // No stale listing: every listed row really reaches Python.
    for (const id of INDIRECT_PYTHON_ROWS) {
      const row = rows.find((entry) => entry.id === id);
      expect({ id, reaches: reach(row.command).python.length > 0 }).toEqual({ id, reaches: true });
    }
    // The reviewed inventories are live: each host-inspection file and each not-executed edge is
    // still reached by some row, so neither can hide a path that no longer exists.
    const reaches = rows.filter((row) => !INVOKES_PYTHON.test(row.command)).map((row) => reach(row.command));
    const inspected = new Set(reaches.flatMap((reach) => reach.hostInspection));
    const skipped = new Set(reaches.flatMap((reach) => reach.skippedEdges));
    for (const path of HOST_INTERPRETER_INSPECTION.keys()) expect({ path, reached: inspected.has(path) }).toEqual({ path, reached: true });
    for (const edge of NOT_EXECUTED_EDGES.keys()) expect({ edge, live: skipped.has(edge) }).toEqual({ edge, live: true });
    expect(isPythonRow({ id: "stalker-completion", command: "node --test scripts/tests/stalker-complete-run.test.mjs" })).toBe(true);
    expect(isPythonRow({ id: "prepush-selection", command: "node --test scripts/tests/prepush-selection.test.mjs" })).toBe(true);
    expect(isPythonRow({ id: "hooks-status", command: "scripts/ratchet/mac/status.sh" })).toBe(false);
  });

  test("B3: a new row reaching Python through a symlinked test is caught (the reviewer's two mutations)", () => {
    const root = dir();
    const repo = resolve(import.meta.dir, "../..");
    const rel = (path) => path.slice(repo.length + 1);
    // Mutation 1: a symlinked tests directory, through which a row runs the prepush-selection test.
    symlinkSync(resolve(import.meta.dir), join(root, "tests-link"));
    // Mutation 2: a symlinked file to the stalker completion test, whose python3 sits two imports away.
    symlinkSync(resolve(import.meta.dir, "stalker-complete-run.test.mjs"), join(root, "stalker-link.test.mjs"));
    const rows = JSON.parse(readFileSync(resolve(import.meta.dir, "../ratchet/rows.json"), "utf8")).rows;
    const mutants = [
      { id: "mutant-prepush", command: `node --test ${rel(join(root, "tests-link/prepush-selection.test.mjs"))}` },
      { id: "mutant-stalker", command: `node --test ${rel(join(root, "stalker-link.test.mjs"))}` },
    ];
    expect(unlistedPythonRows([...rows, ...mutants], isPythonRow).map((row) => row.id)).toEqual(["mutant-prepush", "mutant-stalker"]);
    const stalker = pythonReach(mutants[1].command).python.map((hit) => hit.via.join(" -> "));
    expect(stalker).toContain("scripts/tests/stalker-complete-run.test.mjs -> scripts/stalker/stalker-complete-run.mjs");
    // Any depth: python3 three imports and a script path away from the command's own file.
    writeFileSync(join(root, "deep.test.mjs"), 'import "./one.mjs";\n');
    writeFileSync(join(root, "one.mjs"), 'import "./two.mjs";\n');
    writeFileSync(join(root, "two.mjs"), 'import { spawnSync } from "node:child_process";\nspawnSync("sh", [new URL("./three.sh", import.meta.url).pathname]);\n');
    writeFileSync(join(root, "three.sh"), "exec python3 -c 'print(1)'\n");
    const deep = { id: "mutant-deep", command: `node --test ${rel(join(root, "deep.test.mjs"))}` };
    expect(unlistedPythonRows([deep], isPythonRow).map((row) => row.id)).toEqual(["mutant-deep"]);
    expect(pythonReach(deep.command).python.map((hit) => hit.via.length)).toEqual([4]);
  });

  test("B3: the stalker completion row with a failed resolution is CANNOT RUN HERE and never runs", () => {
    const rows = JSON.parse(readFileSync(resolve(import.meta.dir, "../ratchet/rows.json"), "utf8"));
    rows.rows = rows.rows.filter((entry) => entry.id === "stalker-completion");
    expect(rows.rows).toHaveLength(1);
    expect(pythonFor(rows)).toBeDefined();
    const failed = { cannot_run: "uv", detail: "fixture: no uv" };
    const cwd = dir();
    rows.rows[0].command = "touch ran; " + rows.rows[0].command;
    expect(runRows({ rows, head: HEAD, cwd, python: failed }).results).toEqual({ "stalker-completion": failed });
    expect(existsSync(join(cwd, "ran"))).toBe(false);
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
    expect(readdirSync(dirname(first.source)).filter((name) => /\.(build-|lock|next-|new-|released-)/.test(name))).toEqual([]);
    // Repaired by switching to a new tree: the tree a reader may still hold was never deleted.
    expect(readdirSync(join(dirname(first.source), "trees"))).toHaveLength(2);
    expect(lstatSync(first.source).isSymbolicLink()).toBe(true);
  });

  test("B5: a published environment that fails its probe is never handed to rows", () => {
    const root = dir();
    const env = { PATH: bin(root, { uv: fakeUv(join(root, "uv.log")) }), HOME: root, FAKE_BROKEN_PY: "1" };
    expect(resolvePython({ env, pinsDir: pins(root) })).toMatchObject({ cannot_run: "python" });
  });
});

// Review r2 B5: a lock is revoked only from a provably gone owner, released only by its owner, and
// a build is exclusive from the lock through publication and revalidation.
describe("review r2 lock guards", () => {
  const ownedLock = (path, owner) => {
    mkdirSync(path, { recursive: true });
    writeFileSync(join(path, "owner"), typeof owner === "string" ? owner : JSON.stringify(owner));
    const epoch = new Date(0);
    utimesSync(path, epoch, epoch); // ancient: age must not matter
  };
  const deadPid = () => {
    const run = spawnSync("/bin/sh", ["-c", "echo $$"], { encoding: "utf8" });
    return Number(run.stdout.trim());
  };
  // A resolver in its own process, so a lock owner can be paused, killed or raced.
  function child(root, env, pinsDir, waitMs) {
    const script = join(root, "resolve-child.mjs");
    if (!existsSync(script)) {
      writeFileSync(script, `import { resolvePython } from ${JSON.stringify(resolve(import.meta.dir, "../ratchet/python-env.mjs"))};
const [env, pinsDir, wait] = process.argv.slice(2);
console.log(JSON.stringify(resolvePython({ env: JSON.parse(env), pinsDir, lockWaitMs: Number(wait) })));
`);
    }
    const proc = spawn(process.execPath, [script, JSON.stringify(env), pinsDir, String(waitMs)], { stdio: ["ignore", "pipe", "pipe"] });
    let out = "";
    proc.stdout.on("data", (chunk) => { out += chunk; });
    const done = new Promise((resolveDone) => proc.on("exit", (code, signal) => resolveDone({ code, signal, result: out.trim() ? JSON.parse(out.trim().split("\n").pop()) : null })));
    return { proc, done };
  }
  const until = async (predicate, ms = 15_000) => {
    const deadline = Date.now() + ms;
    while (!predicate()) {
      if (Date.now() > deadline) throw new Error("timed out waiting");
      await Bun.sleep(20);
    }
  };
  const setup = () => {
    const root = dir();
    const log = join(root, "uv.log");
    writeFileSync(log, "");
    const env = { PATH: bin(root, { uv: fakeUv(log) }), HOME: root };
    const state = join(root, ".local/state/golems/ratchet-python");
    const venvCalls = () => (readFileSync(log, "utf8").match(/^uv venv /gm) ?? []).length;
    const ready = () => (existsSync(join(state, "trees")) ? readdirSync(join(state, "trees")).filter((name) => existsSync(join(state, "trees", name, ".ratchet-ready"))) : []);
    return { root, log, env, state, pinsDir: pins(root), venvCalls, ready };
  };

  test("B5: the reviewer's live-owner lock stays, whatever its age, and nothing is published", () => {
    const { env, pinsDir, venvCalls } = setup();
    const a = resolvePython({ env, pinsDir, lockWaitMs: 0 });
    const lock = `${a.source}.lock`;
    unlinkSync(a.python);
    ownedLock(lock, String(process.pid)); // the reviewer's record: a bare live pid
    const b = resolvePython({ env, pinsDir, lockWaitMs: 0 });
    process.kill(process.pid, 0);
    expect(existsSync(lock)).toBe(true);
    expect(b.python).toBeUndefined();
    expect(b.cannot_run).toBe("python");
    expect(venvCalls()).toBe(1);
    // A well-formed record of a live process is not revoked by age either.
    rmSync(lock, { recursive: true, force: true });
    ownedLock(lock, { pid: process.pid, start: processStart(process.pid), token: randomUUID() });
    expect(resolvePython({ env, pinsDir, lockWaitMs: 0 }).cannot_run).toBe("python");
    expect(existsSync(lock)).toBe(true);
    expect(venvCalls()).toBe(1);
  });

  test("B5: a dead owner's lock, or a recycled pid's, is taken over once and moved to a tombstone", () => {
    const { env, pinsDir, venvCalls, state } = setup();
    const a = resolvePython({ env, pinsDir });
    const lock = `${a.source}.lock`;
    unlinkSync(a.python);
    const dead = { pid: deadPid(), start: "Thu Jan  1 00:00:00 1970", token: randomUUID() };
    ownedLock(lock, dead);
    expect(resolvePython({ env, pinsDir, lockWaitMs: 5_000 })).toMatchObject({ python: a.python, source: a.source });
    expect(existsSync(`${lock}.dead-${dead.token}`)).toBe(true);
    expect(existsSync(lock)).toBe(false);
    expect(venvCalls()).toBe(2);
    // This very process's pid, recorded with another start time: the pid was reused, so the owner is gone.
    unlinkSync(a.python);
    const recycled = { pid: process.pid, start: "Thu Jan  1 00:00:00 1970", token: randomUUID() };
    ownedLock(lock, recycled);
    expect(resolvePython({ env, pinsDir, lockWaitMs: 5_000 }).python).toBe(a.python);
    expect(existsSync(`${lock}.dead-${recycled.token}`)).toBe(true);
    expect(readdirSync(state).filter((name) => name.includes(".dead-"))).toHaveLength(2);
  });

  test("B5: only disappearance is retried; any other lock read error surfaces at once", () => {
    const { env, pinsDir } = setup();
    const a = resolvePython({ env, pinsDir });
    const lock = `${a.source}.lock`;
    unlinkSync(a.python);
    mkdirSync(join(lock, "owner"), { recursive: true }); // reading the record fails with EISDIR
    const started = Date.now();
    // Allow 10s for setup and reporting. Retrying until lock expiry takes 25s.
    const out = resolvePython({ env, pinsDir, lockWaitMs: 25_000 });
    expect(Date.now() - started).toBeLessThan(10_000);
    expect(out.cannot_run).toBe("python");
    expect(out.detail).toContain("EISDIR");
  }, 35_000);

  test("B5: a lock is released only while it is still this run's", () => {
    const root = dir();
    const lock = join(root, "env.lock");
    const me = acquireLock(lock, 0);
    expect(JSON.parse(readFileSync(join(lock, "owner"), "utf8"))).toEqual(me);
    expect(acquireLock(lock, 0)).toBeNull();
    // Another owner's record now sits at the path (a successor): this run must not remove it.
    writeFileSync(join(lock, "owner"), JSON.stringify({ ...me, token: randomUUID() }));
    expect(releaseLock(lock, me)).toBe(false);
    expect(existsSync(lock)).toBe(true);
    writeFileSync(join(lock, "owner"), JSON.stringify(me));
    expect(releaseLock(lock, me)).toBe(true);
    expect(existsSync(lock)).toBe(false);
  });

  test("B5: a cleanup failure cannot skip the unlock, and is reported", () => {
    const { env, pinsDir, state } = setup();
    const out = resolvePython({ env: { ...env, UV_PIP_EXIT: "1", FAKE_FREEZE_TREES: "1" }, pinsDir });
    chmodSync(join(state, "trees"), 0o755);
    expect(out.cannot_run).toBe("json");
    expect(out.detail).toContain("uv pip for the pinned Python 3.11 environment failed");
    expect(out.detail).toContain("removing the unpublished build");
    expect(readdirSync(state).filter((name) => name.includes(".lock"))).toEqual([]);
  });

  test("B5 race: a paused builder keeps its lock; two contenders neither take over nor publish", async () => {
    const { root, env, state, pinsDir, venvCalls, ready } = setup();
    const gate = join(root, "gate");
    const builder = child(root, { ...env, UV_GATE: gate }, pinsDir, 60_000);
    await until(() => existsSync(`${gate}.started`));
    process.kill(builder.proc.pid, "SIGSTOP");
    try {
      const contenders = await Promise.all([child(root, env, pinsDir, 600).done, child(root, env, pinsDir, 600).done]);
      for (const contender of contenders) expect(contender.result).toMatchObject({ cannot_run: "python" });
      const lock = readdirSync(state).find((name) => name.endsWith(".current.lock"));
      expect(lock).toBeDefined();
      expect(JSON.parse(readFileSync(join(state, lock, "owner"), "utf8")).pid).toBe(builder.proc.pid);
      expect(readdirSync(state).filter((name) => name.includes(".dead-"))).toEqual([]);
      expect(ready()).toEqual([]);
    } finally {
      process.kill(builder.proc.pid, "SIGCONT");
      writeFileSync(`${gate}.go`, "");
    }
    const built = await builder.done;
    expect(built.result.python).toBeDefined();
    // Exactly one publication, by the builder, and the link points at it.
    expect(venvCalls()).toBe(1);
    expect(ready()).toHaveLength(1);
    expect(readlinkSync(built.result.source)).toBe(join(state, "trees", ready()[0]));
    expect(readdirSync(state).filter((name) => name.includes(".lock"))).toEqual([]);
  }, 60_000);

  test("B5 race: a killed builder's lock is taken over by exactly one of two contenders", async () => {
    const { root, env, state, pinsDir, venvCalls, ready } = setup();
    const gate = join(root, "gate");
    const builder = child(root, { ...env, UV_GATE: gate }, pinsDir, 60_000);
    await until(() => existsSync(`${gate}.started`));
    builder.proc.kill("SIGKILL");
    await builder.done; // reaped: the pid is gone, not a zombie
    writeFileSync(`${gate}.go`, ""); // let the orphaned fake uv finish its unpublished tree
    const [first, second] = await Promise.all([child(root, env, pinsDir, 20_000).done, child(root, env, pinsDir, 20_000).done]);
    expect(first.result.python).toBeDefined();
    expect(second.result).toEqual(first.result);
    // One takeover, one rebuild, one published tree.
    expect(readdirSync(state).filter((name) => name.includes(".dead-"))).toHaveLength(1);
    expect(venvCalls()).toBe(2);
    expect(ready()).toHaveLength(1);
    expect(readlinkSync(first.result.source)).toBe(join(state, "trees", ready()[0]));
    expect(readdirSync(state).filter((name) => /\.lock$|\.new-|\.next-|\.released-/.test(name))).toEqual([]);
  }, 60_000);
});
