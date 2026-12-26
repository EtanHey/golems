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
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { isMainThread, parentPort, Worker, workerData } from "node:worker_threads";

import { isPythonRow, pythonRowEnv, resolvePython } from "./python-env.mjs";
import { CANNOT_RUN, median, parseRows, perfRepeats, validDiskMeasurement, validRunsMeasurement } from "./table.mjs";

const DEFAULT_TIMEOUT_S = 900;

function runCommand(row, cwd, log, env) {
  const started = Date.now();
  const run = spawnSync("bash", ["-c", row.command], {
    cwd, env, encoding: "utf8", timeout: (row.timeout_s ?? DEFAULT_TIMEOUT_S) * 1000, maxBuffer: 256 * 1024 * 1024,
  });
  const code = run.status ?? (run.signal ? `killed by ${run.signal}` : "spawn error");
  log(`ratchet row ${row.id}: exit ${code} in ${((Date.now() - started) / 1000).toFixed(1)}s`, run);
  return { run, code };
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
  for (const row of selected) {
    if (isPythonRow(row) && !resolved.python) {
      results[row.id] = { cannot_run: resolved.cannot_run, detail: resolved.detail };
      // One log line per row, like a run: pre-push pairs log lines with rows in order.
      log(`ratchet row ${row.id}: ${CANNOT_RUN} ${resolved.cannot_run}: ${resolved.detail}`, { status: null, stdout: "", stderr: "" });
      continue;
    }
    if (row.kind === "perf") {
      const measured = runPerfRow(row, cwd, log, env);
      if (measured) results[row.id] = measured;
      continue;
    }
    const { run, code } = runCommand(row, cwd, log, env);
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
  for (const row of selected) {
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
} else if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  process.exitCode = await main(process.argv.slice(2));
}
