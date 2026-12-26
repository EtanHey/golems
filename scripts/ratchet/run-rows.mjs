#!/usr/bin/env node
// Ratchet row producer: runs each selected row's `command` and writes the results JSON that
// table.mjs reads. Repo-agnostic. A `pass` row is true on exit 0. A `max`/`min` row must exit 0
// and print its number on the last stdout line; otherwise it is left out, so the table shows
// MISSING (FAIL), never a guessed value. The bounded disk report-only row also requires a
// valid structured measurement and a matching exit status; unhealthy health remains false. This script never decides PASS/FAIL itself.
// A Python row runs on the interpreter python-env.mjs resolves; when none can run it, the row is
// not started and its result names the missing tool ({cannot_run}), which the table shows as
// CANNOT RUN HERE.

import { spawnSync } from "node:child_process";
import { readFileSync, realpathSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { isMainThread, parentPort, Worker, workerData } from "node:worker_threads";

import { isPythonRow, pythonRowEnv, resolvePython } from "./python-env.mjs";
import { CANNOT_RUN, median, parseRows, perfRepeats, validDiskMeasurement, validRunsMeasurement } from "./table.mjs";

const DEFAULT_TIMEOUT_S = 900;

// Only this exact pair shares results. A retry, a failed full run or a changed
// command must run the subset normally. Collection still fails for no matches.
const writes = "python3 -B -m pytest -q -p no:cacheprovider skills/golem-powers/secret-read-guard/tests/test_data_writes.py";
const subset = writes + ' -k "test_temporary_home_path or test_executed_reads_stay_refused"';

function runCommand(row, cwd, log, env) {
  const started = Date.now();
  const run = spawnSync("bash", ["-c", row.command], {
    cwd, env, encoding: "utf8", timeout: (row.timeout_s ?? DEFAULT_TIMEOUT_S) * 1000, maxBuffer: 256 * 1024 * 1024,
  });
  const code = run.status ?? (run.signal ? `killed by ${run.signal}` : "spawn error");
  log(`ratchet row ${row.id}: exit ${code} in ${((Date.now() - started) / 1000).toFixed(1)}s`, run);
  return { run, code };
}

// Batch adjacent simple size commands only. Shell expressions, custom timeouts
// and other measurements still run separately in their original order.
function sizeRequest(row) {
  if (row?.kind !== "unit" || row.direction !== "max" || row.timeout_s !== undefined) return;
  const match = /^python3 scripts\/ratchet\/measure-code\.py --(bytes|lines) ([a-zA-Z0-9_][a-zA-Z0-9_./-]*)$/.exec(row.command);
  if (match) return match[1] + ":" + match[2];
}

function measureSizes(rows, index, cwd, env, log, results) {
  const requests = [];
  for (let next = index; sizeRequest(rows[next]); next++) requests.push(sizeRequest(rows[next]));
  if (requests.length < 2) return 0;
  const batch = spawnSync("python3", ["scripts/ratchet/measure-code.py", "--sizes", ...requests], {
    cwd, env, encoding: "utf8", timeout: DEFAULT_TIMEOUT_S * 1000,
  });
  // Fall back to the individual commands on a broken or older worker.
  if (batch.status !== 0 || batch.stderr) return 0;
  let values;
  try { values = JSON.parse(batch.stdout); } catch { return 0; }
  if (!Array.isArray(values) || values.length !== requests.length ||
      !values.every(v => typeof v === "string" || (Number.isSafeInteger(v) && v >= 0))) return 0;
  values.forEach((value, i) => {
    const { id } = rows[index + i];
    const ok = typeof value === "number";
    if (ok) results[id] = { value, detail: undefined };
    log(`ratchet row ${id}: exit ${ok ? 0 : 1} (size batch)`, {
      status: ok ? 0 : 1, stdout: ok ? value + "\n" : "", stderr: ok ? "" : `ratchet measure-code: ${value}\n`,
    });
  });
  return values.length;
}

export function runPerfRow(row, cwd, log = () => {}, env = undefined) {
  const samples = [];
  for (let i = 0; i < perfRepeats(row); i++) {
    const { run } = runCommand(row, cwd, log, env);
    const last = String(run.stdout ?? "").trim().split("\n").pop()?.trim() ?? "";
    if (run.status !== 0 || !/^\d+(\.\d+)?$/.test(last) || !Number.isFinite(Number(last))) return undefined;
    samples.push(Number(last));
  }
  return { samples, value: median(samples) };
}

const selectRows = (rows, runner) => parseRows(rows).rows.filter(row => row.runner !== "m1" && (!runner || row.runner === runner));

// The interpreter for a run: resolved when a selected row is a Python row (python-env.mjs, which
// also marks rows that reach python3 indirectly), else undefined. A caller that runs rows twice
// (pre-push's retry) resolves once and passes the same result, failed or not, to both runs, so a
// retry can never land on a different python3.
export const pythonFor = (rows, runner = null) => (selectRows(rows, runner).some(isPythonRow) ? resolvePython() : undefined);

function selection({ rows, runner, only, exclude }) {
  const available = selectRows(rows, runner);
  if (only && exclude) throw new Error("choose either --only or --exclude");
  for (const id of only ?? exclude ?? []) {
    if (!available.some(row => row.id === id)) throw new Error(`unknown row for this runner: ${id}`);
  }
  return available.filter(row => only ? only.includes(row.id) : !exclude?.includes(row.id));
}

// The resolved interpreter is first on PATH for every row, including non-Python checks.
export function runRows({ rows, head, cwd = process.cwd(), runner = null, log = () => {}, python = undefined, only, exclude }) {
  const results = {};
  const selected = selection({ rows, runner, only, exclude });
  const resolved = python ?? (selected.some(isPythonRow) ? resolvePython() : undefined);
  const env = resolved?.python ? pythonRowEnv(resolved) : undefined;
  let passedWrites;
  for (let index = 0; index < selected.length; index++) {
    const row = selected[index];
    if (isPythonRow(row) && !resolved.python) {
      results[row.id] = { cannot_run: resolved.cannot_run, detail: resolved.detail };
      // One log line per row, like a run: pre-push pairs log lines with rows in order.
      log(`ratchet row ${row.id}: ${CANNOT_RUN} ${resolved.cannot_run}: ${resolved.detail}`, { status: null, stdout: "", stderr: "" });
      continue;
    }
    if (sizeRequest(row)) {
      const count = measureSizes(selected, index, cwd, env, log, results);
      if (count) { index += count - 1; continue; }
    }
    if (row.kind === "perf") {
      const measured = runPerfRow(row, cwd, log, env);
      if (measured) results[row.id] = measured;
      continue;
    }
    const full = row.id === "secret-read-literal-data" && row.direction === "pass" && row.command === writes;
    if (passedWrites && row.id === "secret-read-temp-home" && row.direction === "pass" && row.command === subset) {
      const probe = runCommand({ ...row, command: subset + " --collect-only" }, cwd, () => {}, env);
      const ids = String(probe.run.stdout).split("\n").filter(line => line.includes("test_data_writes.py::"));
      if (probe.run.status === 0 && ids.length && ids.every(id => passedWrites.has("PASSED " + id))) {
        log(`ratchet row ${row.id}: ${ids.length} cases passed in secret-read-literal-data`, probe.run);
        results[row.id] = { value: true, detail: "exit 0" };
        continue;
      }
    }
    const { run, code } = runCommand(full ? { ...row, command: writes + " -rp" } : row, cwd, log, env);
    if (full && run.status === 0) passedWrites = new Set(run.stdout.split("\n"));
    if (["disk-free-floor", "ratchet-runs-size"].includes(row.id) && row.report_only) {
      try {
        const measurement = JSON.parse(String(run.stdout ?? "").trim().split("\n").pop());
        if ((row.id === "ratchet-runs-size" ? validRunsMeasurement(measurement) : validDiskMeasurement(measurement)) && run.status === (measurement.health ? 0 : 1))
          results[row.id] = { value: measurement.health, measurement };
      } catch {} // Malformed/missing measurement stays MISSING (FAIL), never WARN.
      continue;
    }
    if (row.direction === "pass") {
      results[row.id] = { value: run.status === 0, detail: `exit ${code}` };
      continue;
    }
    const last = String(run.stdout ?? "").trim().split("\n").pop()?.trim() ?? "";
    if (run.status === 0 && /^-?\d+(\.\d+)?$/.test(last)) results[row.id] = { value: Number(last), detail: undefined };
  }
  return { head_sha: head, runner, results };
}

// Keep the synchronous producer (including its timeout and signal handling) in both
// lanes. Only the measuring CLI schedules pairs. Pre-push still calls runRows directly.
function partnerRun(options) {
  return new Promise((resolve, reject) => {
    const worker = new Worker(new URL(import.meta.url), { workerData: { ratchetPartner: options } });
    worker.once("message", resolve);
    worker.once("error", reject);
    worker.once("exit", code => reject(new Error(`row worker exited without a result (${code})`)));
  });
}

async function measure(options, log) {
  const selected = selection(options);
  const python = selected.some(isPythonRow) ? resolvePython() : undefined;
  const single = row => ({ ...options, rows: { schema: 1, rows: [row] }, only: undefined, exclude: undefined, python });
  const eligible = selected.filter(row => row.overlap);
  let pending;
  const results = {};
  for (let i = 0; i < selected.length; i++) {
    const row = selected[i];
    // Keep consecutive solo rows together for size batches and write-test reuse.
    if (!row.overlap) {
      const start = i;
      while (i + 1 < selected.length && !selected[i + 1].overlap) i++;
      const rows = { schema: 1, rows: selected.slice(start, i + 1) };
      Object.assign(results, runRows({ ...single(row), rows, log }).results);
      continue;
    }
    // A partner can be several rows ahead. Wait for both before starting any
    // other row, then replay the partner only at its original position.
    if (pending?.id === row.id) {
      for (const args of pending.lines) log(...args);
      Object.assign(results, pending.values);
      pending = undefined;
      continue;
    }
    const partner = row.overlap && eligible.splice(0, 2)[1];
    const running = partner && partnerRun(single(partner));
    Object.assign(results, runRows({ ...single(row), log }).results);
    if (partner) pending = { id: partner.id, ...await running };
  }
  return { head_sha: options.head, runner: options.runner, results };
}

function parseArgs(argv) {
  const options = {};
  const keys = { "--rows": "rows", "--head": "head", "--runner": "runner", "--out": "out", "--cwd": "cwd", "--only": "only", "--exclude": "exclude" };
  for (let index = 0; index < argv.length; index += 2) {
    const key = keys[argv[index]];
    const value = argv[index + 1];
    if (!key || value === undefined || value.startsWith("--")) throw new Error(`unknown or incomplete argument ${argv[index]}`);
    options[key] = value;
  }
  if (!options.rows || !options.head || !options.out) throw new Error("--rows, --head and --out are required");
  return options;
}

export async function main(argv) {
  let options;
  let rows;
  try {
    options = parseArgs(argv);
    rows = parseRows(JSON.parse(readFileSync(options.rows, "utf8")));
  } catch (error) {
    process.stderr.write(`ratchet: ${error.message}\n`);
    return 2;
  }
  // Each row's output goes to stderr so a CI log shows why a row failed.
  const log = (line, run) => process.stderr.write(`${run.stdout ?? ""}${run.stderr ?? ""}${line}\n`);
  const out = await measure({ rows, head: options.head, cwd: options.cwd ?? process.cwd(), runner: options.runner ?? null,
    only: options.only?.split(","), exclude: options.exclude?.split(",") }, log);
  writeFileSync(options.out, `${JSON.stringify(out, null, 2)}\n`);
  return 0;
}

if (!isMainThread && workerData?.ratchetPartner) {
  const lines = [];
  const { results } = runRows({ ...workerData.ratchetPartner, log: (line, { stdout, stderr }) => lines.push([line, { stdout, stderr }]) });
  parentPort.postMessage({ lines, values: results });
} else if (process.argv[1] && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) {
  process.exitCode = await main(process.argv.slice(2));
}
