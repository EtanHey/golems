#!/usr/bin/env node
// Ratchet table: one row file + one results JSON -> a markdown table, ONE sticky PR comment, and
// an exit code. Repo-agnostic on purpose: the contract lives in standards/ratchet.md, and any repo
// calls this script with its own row file. Exit 0 = every selected row within its ceiling, 1 = a
// row FAILED or is MISSING, no row was selected, or a row was loosened without a `ratchet-loosen:`
// ruling, 2 = bad input. Every check fails closed: --head and --base-ref are required, and only a
// base that verifiably has no row file skips the direction check (bootstrap).

import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { basename, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const KINDS = new Set(["real", "unit", "perf"]);
const PERF_METRICS = new Set(["latency_p50_ms", "latency_p95_ms", "startup_ms", "payload_bytes", "rss_mb", "idle_cpu_pct", "throughput_mbps", "db_bytes"]);
const BYTES_METRICS = new Set(["payload_bytes", "db_bytes"]);
// Higher is better only for throughput; every other perf metric is a ceiling, so its direction is fixed.
const MIN_METRICS = new Set(["throughput_mbps"]);
const MAX_REPEATS = 25; // bounds a row's wall time to repeats × timeout_s
export const DEFAULT_TIMEOUT_S = 900;
export const perfRepeats = (row) => row.repeats ?? 7;
// A row that could not start for want of a tool (python-env.mjs): its result is
// {cannot_run: <tool>}. Never a PASS; a row that ran and failed stays FAIL, and a result whose
// tool name is malformed stays MISSING.
export const CANNOT_RUN = "CANNOT RUN HERE";
const TOOL_NAME = /^[A-Za-z0-9._+-]{1,40}(?:,[A-Za-z0-9._+-]{1,40}){0,7}$/;
const cannotRun = (entry) => entry !== null && typeof entry === "object" && Object.hasOwn(entry, "cannot_run")
  ? (typeof entry.cannot_run === "string" && TOOL_NAME.test(entry.cannot_run) ? entry.cannot_run : null) : undefined;
const perfTolerance = (row) => row.tolerance ?? (BYTES_METRICS.has(row.metric) ? 0 : row.metric === "latency_p50_ms" ? 0.05 : 0.10);
const perfReporting = (row) => row.kind === "perf" && (row.status ?? "report-only") === "report-only";

export function median(samples) {
  if (!Array.isArray(samples) || !samples.length || !samples.every(n => Number.isFinite(n) && n >= 0)) return undefined;
  const sorted = [...samples].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : sorted[middle - 1] + (sorted[middle] - sorted[middle - 1]) / 2;
}
const DIRECTIONS = new Set(["max", "min", "pass"]);
const REF_KINDS = new Set(["commit", "fixture-hash"]);
const ROW_ID = /^[A-Za-z0-9_.:-]+$/;
const SHA = /^[0-9a-f]{7,40}$/;
const FIXTURE_HASH = /^[0-9a-f]{8,64}$/;
// Strict schema: a key nobody validates is a key a producer could later read unchecked.
const FILE_KEYS = new Set(["schema", "rows"]);
const ROW_KEYS = new Set(["id", "metric", "kind", "runner", "direction", "ceiling", "command", "timeout_s", "overlap", "bug_sha", "fix_sha", "ref_kind", "bug_fixture", "fix_fixture", "report_only", "report_only_until", "repeats", "tolerance", "status"]);
// Evidence, not measurement: editing these is allowed but always listed in the table.
const METADATA_KEYS = ["bug_sha", "fix_sha", "ref_kind", "bug_fixture", "fix_fixture", "report_only", "report_only_until"];
const short = (sha) => (typeof sha === "string" && sha ? escapeCell(sha.slice(0, 8)) : "none");

export function markerComment(marker) {
  return `<!-- ratchet-table: ${marker} -->`;
}

export const VERDICT_PREFIX = "<!-- ratchet-verdict: ";

export function validRunsMeasurement(m) {
  return !!m && Number.isSafeInteger(m.bytes) && m.bytes >= 0
    && Number.isFinite(m.ceiling_gb) && m.ceiling_gb > 0
    && m.health === (m.bytes <= m.ceiling_gb * 1e9);
}

export function validDiskMeasurement(m) {
  if (!m || ![m.floor, m.merged_worktrees, m.ceiling].every(n => Number.isSafeInteger(n) && n >= 0)) return false;
  const gb = n => typeof n === "number" && Number.isFinite(n) && n >= 0;
  const modern = Object.hasOwn(m, "available_gb");
  if (modern ? !gb(m.free_gb) : !Number.isSafeInteger(m.free_gb) || m.free_gb < 0) return false;
  if (modern && !(m.source === "brainlayer" && gb(m.available_gb) && m.available_gb >= m.free_gb
    || m.source === "free_now_only" && m.available_gb === null)) return false;
  const capacity = modern ? m.available_gb ?? m.free_gb : m.free_gb;
  return typeof m.health === "boolean" && m.health === (capacity >= m.floor && m.merged_worktrees <= m.ceiling);
}

// orc 2026-11-01: report-only until I5 merges and M1 run 2 succeeds; hard backstop below.
export const PARITY_UNTIL = "2026-11-09T00:00:00Z";
// Base rows (a merge's first parent) may still carry a previous, once-valid parity policy.
// Only exact earlier pairs are tolerated, and only when parsing BASE rows; current rows stay strict.
export const PARITY_HISTORY = [["until-m1-run1", "2026-11-02T00:00:00Z"]];
export function isReportOnly(row, now = Date.now()) {
  return Boolean(row.report_only) && (row.report_only_until === undefined || now < Date.parse(row.report_only_until));
}
export function expectedReporting(rows, runner, now = Date.now()) {
  return rows.rows.filter(r => r.runner === runner && isReportOnly(r, now)).map(r =>
    r.id === "installed-skill-parity" ? { id: r.id, until: r.report_only_until } : r.id);
}

export function parseRows(doc, { base = false } = {}) {
  if (!doc || doc.schema !== 1 || !Array.isArray(doc.rows)) throw new Error("row file needs schema: 1 and a rows array");
  for (const key of Object.keys(doc)) if (!FILE_KEYS.has(key)) throw new Error(`row file: unknown key ${key}`);
  const seen = new Set();
  for (const row of doc.rows) {
    const where = `row ${JSON.stringify(row?.id)}`;
    for (const key of Object.keys(row ?? {})) if (!ROW_KEYS.has(key)) throw new Error(`${where}: unknown key ${key}`);
    // The id charset is the ruling line's, so every row can be ruled.
    if (typeof row?.id !== "string" || !ROW_ID.test(row.id)) throw new Error(`${where}: id must match ${ROW_ID}`);
    if (seen.has(row.id)) throw new Error(`duplicate row id ${row.id}`);
    seen.add(row.id);
    if (typeof row.metric !== "string" || !row.metric) throw new Error(`${where}: metric is required`);
    if (!KINDS.has(row.kind)) throw new Error(`${where}: kind must be real, unit or perf`);
    if (row.kind === "perf") {
      if (!PERF_METRICS.has(row.metric)) throw new Error(`${where}: unknown perf metric ${row.metric}`);
      const direction = MIN_METRICS.has(row.metric) ? "min" : "max";
      if (row.direction !== direction || !Number.isFinite(row.ceiling) || row.ceiling < 0) throw new Error(`${where}: ${row.metric} needs direction ${direction} and a finite nonnegative ceiling`);
      if (row.repeats !== undefined && (!Number.isSafeInteger(row.repeats) || row.repeats < 1 || row.repeats > MAX_REPEATS)) throw new Error(`${where}: repeats must be an integer from 1 to ${MAX_REPEATS}`);
      if (row.tolerance !== undefined && (!Number.isFinite(row.tolerance) || row.tolerance < 0 || row.tolerance > 1)) throw new Error(`${where}: tolerance must be between 0 and 1`);
      if (BYTES_METRICS.has(row.metric) && row.tolerance) throw new Error(`${where}: bytes rows are exact (tolerance 0)`);
      if (row.status !== undefined && !["report-only", "enforced"].includes(row.status)) throw new Error(`${where}: status must be report-only or enforced`);
      // AIDEV-NOTE: an unsigned attestation is anyone's JSON. The M1-lane PR that signs attestations lifts this.
      if (row.runner === "m1" && row.status === "enforced") throw new Error(`${where}: m1 rows stay report-only until attestations are signed`);
    } else if (["repeats", "tolerance", "status"].some(key => row[key] !== undefined)) {
      throw new Error(`${where}: repeats, tolerance and status are only for perf rows`);
    } else if (row.runner === "m1") {
      throw new Error(`${where}: runner m1 is measured by attestation, so only perf rows may use it`);
    }
    if (!DIRECTIONS.has(row.direction)) throw new Error(`${where}: direction must be max, min or pass`);
    if (row.direction === "pass" ? row.ceiling !== true : typeof row.ceiling !== "number") {
      throw new Error(`${where}: ceiling must be ${row.direction === "pass" ? "true" : "a number"}`);
    }
    if (typeof row.command !== "string" || !row.command) throw new Error(`${where}: command is required`);
    if (row.overlap !== undefined && typeof row.overlap !== "boolean") throw new Error(`${where}: overlap must be boolean`);
    if (row.overlap && (row.kind === "perf" || row.runner !== "ci" || ["live-tier-freshness", "ruleset-strict"].includes(row.id)))
      throw new Error(`${where}: only independent CI checks may overlap`);
    if (row.kind === "real") {
      // Rule 1: a real row is a failure we hit, shown FAIL on the bug commit and PASS on the fix.
      for (const key of ["bug_sha", "fix_sha"]) {
        if (typeof row[key] !== "string" || !SHA.test(row[key])) throw new Error(`${where}: real rows need ${key} (a commit SHA)`);
      }
    }
    // A failure fixed in a private fixture (not a commit) keeps the commit SHAs and adds both
    // fixture content hashes.
    if (row.ref_kind !== undefined && !REF_KINDS.has(row.ref_kind)) throw new Error(`${where}: ref_kind must be commit or fixture-hash`);
    if (row.ref_kind === "fixture-hash") {
      for (const key of ["bug_fixture", "fix_fixture"]) {
        if (typeof row[key] !== "string" || !FIXTURE_HASH.test(row[key])) throw new Error(`${where}: fixture-hash rows need ${key} (a content hash)`);
      }
    }
    const diskPolicy = row.id === "disk-free-floor" && row.kind === "real" && row.runner === "mac"
      && row.direction === "pass" && row.report_only === "gc-success-on-both-macs" && row.report_only_until === undefined;
    const runsPolicy = row.id === "ratchet-runs-size" && row.kind === "real" && row.runner === "mac"
      && row.direction === "pass" && row.report_only === "retention-success-on-both-macs" && row.report_only_until === undefined;
    const parityShape = row.id === "installed-skill-parity" && row.kind === "real" && row.runner === "live" && row.direction === "pass";
    const parityPolicy = parityShape && ((row.report_only === "until-i5-run2" && row.report_only_until === PARITY_UNTIL)
      || (base && PARITY_HISTORY.some(([token, until]) => row.report_only === token && row.report_only_until === until)));
    if ((row.report_only !== undefined || row.report_only_until !== undefined) && !diskPolicy && !parityPolicy && !runsPolicy)
      throw new Error(`${where}: invalid report-only policy or expiry`);
    if (row.runner !== undefined && typeof row.runner !== "string") throw new Error(`${where}: runner must be a string`);
    if (row.timeout_s !== undefined && !(Number.isInteger(row.timeout_s) && row.timeout_s > 0)) throw new Error(`${where}: timeout_s must be a positive integer`);
  }
  return doc;
}

function resultOf(entry) {
  if (entry === undefined || entry === null) return undefined;
  if (typeof entry === "object") return { value: entry.value, detail: entry.detail, measurement: entry.measurement };
  return { value: entry, detail: undefined };
}

function judge(row, value) {
  if (row.direction === "pass") return value === true;
  if (typeof value !== "number" || Number.isNaN(value)) return false;
  return row.direction === "max" ? value <= row.ceiling : value >= row.ceiling;
}

// Any change to what a row measures is loosening unless it is a pure tightening: a stricter
// ceiling, or promoting unit -> real. A swapped `command` could otherwise pass trivially.
function loosening(before, after) {
  if (!after) return "row removed";
  if (before.kind === "perf") {
    if (after.kind !== "perf") return "perf kind changed";
    if (!perfReporting(before) && perfReporting(after)) return "enforced → report-only";
    if (perfTolerance(after) > perfTolerance(before)) return "tolerance increased";
    if (perfRepeats(after) < perfRepeats(before)) return "repeats decreased";
  }
  if (before.kind === "unit" && after.kind === "perf") return "unit → perf";
  if (!before.report_only && after.report_only) return "health enforcement → temporary report-only";
  if (before.kind === "real" && after.kind !== "real") return `demoted real → ${after.kind}`;
  // Moving a row to another producer drops it from the one that measured it.
  if ((before.runner ?? null) !== (after.runner ?? null)) return `runner ${before.runner ?? "(any)"} → ${after.runner ?? "(any)"}`;
  if (before.direction !== after.direction) return `direction ${before.direction} → ${after.direction}`;
  if (before.direction === "max" && after.ceiling > before.ceiling) return `ceiling ${before.ceiling} → ${after.ceiling}`;
  if (before.direction === "min" && after.ceiling < before.ceiling) return `ceiling ${before.ceiling} → ${after.ceiling}`;
  for (const field of ["command", "metric"]) if (before[field] !== after[field]) return `${field} changed`;
  // More time to pass is a looser row; no timeout means the producer's default.
  if ((after.timeout_s ?? DEFAULT_TIMEOUT_S) > (before.timeout_s ?? DEFAULT_TIMEOUT_S)) return `timeout_s ${before.timeout_s ?? "default"} → ${after.timeout_s ?? "default"}`;
  return null;
}

function rulings(prBody) {
  const ids = new Set();
  for (const line of String(prBody ?? "").split(/\r?\n/)) {
    const match = /^\s*ratchet-loosen:\s*([A-Za-z0-9_.:-]+)\s+\S/.exec(line);
    if (match) ids.add(match[1]);
  }
  return ids;
}

// A perf measurement is exactly `repeats` samples, judged by their median; a producer's `value` is ignored.
const sampled = (row, entry, attestation = false) => {
  const value = entry?.samples?.length === perfRepeats(row) ? median(entry.samples) : undefined;
  return attestation && (entry?.median !== value || typeof entry?.machine !== "string" || !entry.machine) ? undefined : value;
};
// An attestation counts only when it names the repo the caller says this is.
const attested = (doc, repo) => (typeof repo === "string" && repo && doc?.repo === repo ? doc.rows ?? {} : {});

// Fail if median > baseline × (1 + tol) (mirrored for min) or past the ceiling. M1 rows read the
// head's attestation and band against main's; every other perf row reads results and the baseline.
function evaluatePerf(row, { values, base, baseRow, head, attestation, attestationBaseline, attestationRepo }) {
  const m1 = row.runner === "m1";
  const reporting = perfReporting(row);
  const entry = m1 ? (attestation?.head_sha === head ? attested(attestation, attestationRepo)[row.id] : undefined) : values[row.id];
  const value = sampled(row, entry, m1);
  const before = sampled(baseRow ?? row, (m1 ? attested(attestationBaseline, attestationRepo) : base)[row.id], m1);
  const tol = perfTolerance(row);
  let status = "PASS", detail;
  const tool = m1 ? undefined : cannotRun(entry);
  if (tool) {
    [status, detail] = [CANNOT_RUN, entry.detail];
  } else if (tool === null) {
    // A malformed cannot_run is a malformed measurement: MISSING, whatever samples sit beside it.
    [status, detail] = ["MISSING", "malformed cannot_run"];
  } else if (value === undefined) {
    status = m1 ? "FAIL" : "MISSING";
    detail = m1 ? (reporting ? "no attestation" : "missing/stale M1 attestation") : "missing/invalid samples";
  } else if (!reporting && !baseRow) {
    [status, detail] = ["FAIL", "new perf rows start report-only"];
  } else if (before === undefined) {
    // The band is half the gate: an enforced row with nothing to band against fails closed.
    detail = "no baseline";
    if (!reporting || !judge(row, value)) status = "FAIL";
  } else if (!judge(row, value) || (row.direction === "max" ? value > before * (1 + tol) : value < before * (1 - tol))) {
    status = "FAIL";
  }
  const measured = tool === undefined ? value : undefined;
  return { ...row, value: measured, baseline: before, delta: measured !== undefined && before !== undefined ? measured - before : null, status, detail, perfReportOnly: reporting, missingTool: tool || undefined };
}

// `baseRows: null` is accepted only with `bootstrap: true` (the base has no row file yet).
export function evaluate({ rows, results, head, baseRows, bootstrap = false, baseline = null, prBody = "", runner = null, event = null, now: clock = Date.now(), attestation = null, attestationBaseline = null, attestationRepo = null }) {
  if (!head) throw new Error("head is required: results are checked against the SHA under test");
  if (!baseRows && !bootstrap) throw new Error("base rows are required (or bootstrap for a base without a row file)");
  const selected = rows.rows.filter((row) => !runner || row.runner === runner);
  const stale = results?.head_sha !== head;
  const values = stale ? {} : (results?.results ?? {});
  const base = baseline?.results ?? {};
  const basePerf = new Map((baseRows?.rows ?? []).filter((row) => row.kind === "perf").map((row) => [row.id, row]));
  const out = selected.map((row) => {
    if (row.kind === "perf") return evaluatePerf(row, { values, base, baseRow: basePerf.get(row.id), head, attestation, attestationBaseline, attestationRepo });
    const tool = cannotRun(values[row.id]);
    // A malformed cannot_run is a malformed measurement: MISSING, never its value.
    const now = tool === null ? undefined : resultOf(values[row.id]);
    const before = resultOf(base[row.id]);
    const activeReportOnly = isReportOnly(row, clock);
    if (tool) return { ...row, activeReportOnly, pushWarning: false, value: undefined, detail: now.detail, baseline: before?.value, delta: null, status: CANNOT_RUN, missingTool: tool };
    const measured = row.id === "installed-skill-parity" ? typeof now?.value === "boolean"
      : (row.id === "ratchet-runs-size" ? validRunsMeasurement(now?.measurement) : validDiskMeasurement(now?.measurement)) && now.value === now.measurement.health;
    let status = now === undefined ? "MISSING" : activeReportOnly
      ? measured ? now.value ? "PASS" : "WARN" : "FAIL"
      : judge(row, now.value) ? "PASS" : "FAIL";
    // Post-merge receipts are produced after the push run; PRs and schedules enforce freshness.
    const pushWarning = event === "push" && runner === "ci" && row.runner === "ci"
      && row.id === "live-tier-freshness" && status === "FAIL" && now?.value === false;
    if (pushWarning) status = "WARN";
    const numeric = row.direction !== "pass" && typeof now?.value === "number" && typeof before?.value === "number";
    return { ...row, activeReportOnly, pushWarning, value: now?.value, detail: now?.detail, measurement: now?.measurement, baseline: before?.value, delta: numeric ? now.value - before.value : null, status };
  });

  // Direction is checked across EVERY base row, whatever --runner selects.
  const ruled = rulings(prBody);
  const loosened = [];
  const metadata = [];
  if (baseRows) {
    const current = new Map(rows.rows.map((row) => [row.id, row]));
    for (const before of baseRows.rows) {
      const after = current.get(before.id);
      const reason = loosening(before, after);
      if (reason) loosened.push({ id: before.id, reason, ruled: ruled.has(before.id) });
      for (const field of METADATA_KEYS) {
        if (after && before[field] !== after[field]) metadata.push({ id: before.id, field, before: before[field], after: after[field] });
      }
    }
  }

  const real = out.filter((row) => row.kind === "real");
  return {
    rows: out,
    runner,
    head,
    stale,
    bootstrap: !baseRows,
    resultsSha: results?.head_sha ?? null,
    baselineSha: baseline?.head_sha ?? null,
    loosened,
    metadata,
    realPass: real.filter((row) => row.status === "PASS").length,
    realTotal: real.length,
    // No selected row is every row missing (a runner typo, `rows: []`), never a pass. A failing
    // unit row still fails the job (it is a test), but it never counts as ratchet evidence.
    // CANNOT RUN HERE is checked before the report-only perf exemption: a missing tool is never green.
    ok: out.length > 0 && out.every((row) => row.status !== CANNOT_RUN && (row.perfReportOnly || row.status === "PASS" || row.status === "WARN")) && loosened.every((entry) => entry.ruled),
  };
}

// Cells carry producer-controlled text: no pipe, newline or HTML may escape its cell. Every `&`,
// `<` and `>` is entity-escaped, so no comment opener or terminator of any shape survives.
// Backslashes before pipes, so `\|` cannot become an escaped backslash plus a live pipe.
export function escapeCell(value) {
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/\\/g, "\\\\")
    .replace(/\r?\n|\r/g, " ")
    .replace(/\|/g, "\\|");
}

function cell(row, value) {
  if (value === undefined || value === null) return "—";
  if (row.direction === "pass") return value === true ? "PASS" : value === false ? "FAIL" : escapeCell(JSON.stringify(value));
  return escapeCell(value);
}

function ceilingCell(row) {
  if (row.direction === "pass") return "PASS";
  return `${row.direction === "max" ? "≤" : "≥"} ${row.ceiling}`;
}

function deltaCell(delta) {
  if (delta === null) return "—";
  return delta > 0 ? `+${delta}` : String(delta);
}

export function renderTable(evaluation, { marker, title = "Ratchet table", producer, receipt } = {}) {
  // `bootstrap` lets a consumer FAIL a verdict that skipped the direction check on a base with rows.
  const verdict = { head: evaluation.head, ok: evaluation.ok, real_pass: evaluation.realPass, real_total: evaluation.realTotal, bootstrap: evaluation.bootstrap };
  const reporting = evaluation.rows.filter(row => row.activeReportOnly && (row.id === "installed-skill-parity" || validRunsMeasurement(row.measurement) || validDiskMeasurement(row.measurement)));
  if (reporting.length) verdict.report_only = reporting.map(row => (row.id === "installed-skill-parity" ? { id: row.id, until: row.report_only_until } : { id: row.id, measurement: row.measurement }));
  // Which commit's row scripts produced it, and a hash of the producer's run receipt.
  if (producer) verdict.producer = producer;
  if (receipt) verdict.receipt = receipt;
  // Fixed position: the verdict is ALWAYS the line right after the marker; consumers read only it.
  const lines = [
    markerComment(marker),
    `${VERDICT_PREFIX}${JSON.stringify(verdict)} -->`,
    `### ${escapeCell(title)}`,
    "",
    `| row | kind | baseline@${short(evaluation.baselineSha)} | this PR@${short(evaluation.head)} | Δ | ceiling | status |`,
    "|---|---|---|---|---|---|---|",
  ];
  for (const row of evaluation.rows) {
    const m = row.measurement;
    const detail = row.activeReportOnly && validDiskMeasurement(m)
      ? `${Object.hasOwn(m, "available_gb") ? `Available ${m.available_gb ?? "unknown"} GB; ${m.free_gb} GB free now; ` : ""}free_gb=${m.free_gb} floor=${m.floor} merged_worktrees=${m.merged_worktrees} ceiling=${m.ceiling}; measured health ${m.health ? "PASS" : "FAIL"}`
      : row.id === "ratchet-runs-size" && validRunsMeasurement(m) ? `bytes=${m.bytes} ceiling_gb=${m.ceiling_gb}` : row.detail;
    const value = detail ? `${cell(row, row.value)} (${escapeCell(detail)})` : cell(row, row.value);
    lines.push(`| \`${row.id}\` ${escapeCell(row.metric)} | ${row.kind} | ${cell(row, row.baseline)} | ${value} | ${deltaCell(row.delta)} | ${ceilingCell(row)} | ${row.status}${row.missingTool ? ` \`${row.missingTool}\`` : ""}${row.pushWarning ? " (push event)" : ""}${row.activeReportOnly ? (row.report_only_until ? ` (report-only, until ${row.report_only_until.slice(0, 10)})` : " (report-only)") : row.perfReportOnly ? " (report-only)" : ""} |`);
  }
  lines.push("");
  if (evaluation.rows.some(row => row.activeReportOnly && row.id === "disk-free-floor")) lines.push("Temporary disk report-only: health remains visible; enforcement resumes after durable proof of one successful GC on BOTH Macs. Measurement errors still FAIL.", "");
  if (!evaluation.rows.length) lines.push(`**No rows selected${evaluation.runner ? ` for runner \`${escapeCell(evaluation.runner)}\`` : ""}:** every row is missing → FAIL.`, "");
  if (evaluation.stale) lines.push(`**Stale results:** recorded for ${short(evaluation.resultsSha)}, this PR is at ${short(evaluation.head)}. Rows supplied by results are MISSING until re-run on this head; M1 rows use their separate attestation.`, "");
  if (evaluation.bootstrap) lines.push("**Direction unchecked:** the base commit has no row file yet (bootstrap).", "");
  for (const entry of evaluation.loosened) {
    lines.push(`- Loosened \`${entry.id}\` (${escapeCell(entry.reason)}): ${entry.ruled ? "ruled in the PR body" : "**no `ratchet-loosen:` ruling in the PR body → FAIL**"}`);
  }
  if (evaluation.loosened.length) lines.push("");
  for (const entry of evaluation.metadata ?? []) {
    const show = (value) => (typeof value === "string" ? (entry.field === "report_only_until" ? escapeCell(value) : short(value)) : escapeCell(value ?? "none"));
    lines.push(`- Metadata changed: \`${entry.id}\` ${entry.field} ${entry.field === "report_only" ? escapeCell(entry.before ?? "enforced") : show(entry.before)} → ${(entry.field === "report_only" ? escapeCell(entry.after ?? "enforced") : show(entry.after))}`);
  }
  if (evaluation.metadata?.length) lines.push("");
  lines.push(`Real rows: ${evaluation.realPass}/${evaluation.realTotal} PASS. \`unit\` rows are shown but never count as ratchet evidence. Verdict: **${evaluation.ok ? "PASS" : "FAIL"}**.`);
  return lines.join("\n");
}

// The verdict a producer posted, read strictly from its fixed line; null when absent or malformed.
export function readVerdict(body, marker) {
  const lines = String(body ?? "").split("\n");
  if (lines[0] !== markerComment(marker) || !lines[1]?.startsWith(VERDICT_PREFIX) || !lines[1].endsWith(" -->")) return null;
  try {
    return JSON.parse(lines[1].slice(VERDICT_PREFIX.length, -4));
  } catch {
    return null;
  }
}

function runGh(args, input) {
  const result = spawnSync("gh", args, { encoding: "utf8", input, maxBuffer: 64 * 1024 * 1024 });
  if (result.status !== 0) throw new Error(`gh ${args.join(" ")} failed: ${(result.stderr || result.error?.message || "").trim()}`);
  return result.stdout;
}

// THE sticky comment: the OLDEST comment by an allowed author whose first line is the marker. The
// producer PATCHes it and CI reads it, so both always agree on one comment (#689 R1 M2).
export function findSticky(comments, marker, authors) {
  const tag = markerComment(marker);
  return comments.find((comment) => authors.includes(comment.user?.login) && typeof comment.body === "string" && comment.body.split("\n")[0] === tag);
}

export function upsertComment({ repo, pr, marker, author, body, gh = runGh }) {
  if (!author) throw new Error("upsert needs the author the producer posts as");
  // `--slurp` turns the paginated pages into one array of pages; flatten it so a PR with more than
  // one page of comments still finds its sticky comment instead of posting a second one.
  const pages = JSON.parse(gh(["api", "--paginate", "--slurp", `repos/${repo}/issues/${pr}/comments`]) || "[]");
  // Only our own comment is ours to PATCH: another author's marker comment is never touched.
  const existing = findSticky(pages.flat(), marker, [author]);
  const payload = JSON.stringify({ body });
  if (existing) gh(["api", "--method", "PATCH", `repos/${repo}/issues/comments/${existing.id}`, "--input", "-"], payload);
  else gh(["api", "--method", "POST", `repos/${repo}/issues/${pr}/comments`, "--input", "-"], payload);
}

// Why the Mac table script of a checkout must not run, or null. pre-push.mjs and post-merge-live.mjs run the script of
// another commit inside their slot of the heavy line. One that does not take a place in the line itself has an installer
// that refuses to start in any slot, and would show that as a failed row.
export const olderThanLine = (checkout) =>
  readFileSync(resolve(checkout, "scripts/ratchet/local-run.sh"), "utf8").includes("take_line mac-table") ? null
    : "NOT RUN: this branch's table script is older than the heavy line. Merge master into it and push again.";

// The row file as committed at the base, read by the script itself (never a caller-supplied copy).
// null means the base commit verifiably has no row file: bootstrap. A bad ref throws.
export function baseRowsAt(rowsPath, baseRef, git = spawnSync) {
  const dir = dirname(resolve(rowsPath));
  const run = (args) => git("git", ["-C", dir, ...args], { encoding: "utf8", maxBuffer: 64 * 1024 * 1024 });
  if (run(["rev-parse", "--verify", "--quiet", `${baseRef}^{commit}`]).status !== 0) throw new Error(`--base-ref ${baseRef} is not a commit in this repository`);
  const spec = `${baseRef}:./${basename(rowsPath)}`;
  if (run(["cat-file", "-e", spec]).status !== 0) {
    // An object read error is not evidence of absence. Check the directory entry.
    const listing = run(["ls-tree", "-z", "--name-only", baseRef, "--", basename(rowsPath)]);
    if (listing.status !== 0 || listing.stdout !== "") throw new Error(`cannot read ${basename(rowsPath)} at base ${baseRef}`);
    // Absent at base is a bootstrap only if the file did not arrive by rename/copy from a base path.
    const prefix = run(["rev-parse", "--show-prefix"]);
    if (prefix.status !== 0) throw new Error("cannot read row file prefix");
    const rel = `${prefix.stdout.trim()}${basename(rowsPath)}`;
    const diff = run(["diff", "--find-renames", "--find-copies", "--name-status", baseRef]);
    if (diff.status !== 0) throw new Error(`cannot read row file changes since ${baseRef}`);
    for (const line of String(diff.stdout ?? "").split("\n")) {
      const [status, from, to] = line.split("\t");
      if (/^[RC]/.test(status ?? "") && to === rel) throw new Error(`${rel} was renamed from ${from} vs base ${baseRef}: a moved row file is FAIL, never a bootstrap`);
    }
    return null;
  }
  const shown = run(["show", spec]);
  if (shown.status !== 0) throw new Error(`cannot read ${basename(rowsPath)} at base ${baseRef}: ${(shown.stderr ?? "").trim()}`);
  return parseRows(JSON.parse(shown.stdout), { base: true });
}

function parseArgs(argv) {
  const options = { marker: "ratchet" };
  const keys = { "--event": "event", "--attestation": "attestation", "--attestation-baseline": "attestationBaseline", "--attestation-repo": "attestationRepo", "--rows": "rows", "--results": "results", "--baseline": "baseline", "--base-ref": "baseRef", "--pr-body-file": "prBodyFile", "--head": "head", "--runner": "runner", "--marker": "marker", "--title": "title", "--repo": "repo", "--pr": "pr", "--author": "author", "--out": "out", "--producer": "producer", "--receipt": "receipt" };
  for (let index = 0; index < argv.length; index += 1) {
    const key = keys[argv[index]];
    const value = argv[index + 1];
    if (!key || value === undefined || value.startsWith("--")) throw new Error(`unknown or incomplete argument ${argv[index]}`);
    options[key] = value;
    index += 1;
  }
  for (const key of ["rows", "results", "head", "baseRef"]) if (!options[key]) throw new Error(`--${key === "baseRef" ? "base-ref" : key} is required`);
  if (Boolean(options.repo) !== Boolean(options.pr)) throw new Error("--repo and --pr go together");
  if (options.repo && !options.author) throw new Error("--author is required to post (the login the producer posts as)");
  // Separate from --repo, which posts the comment: consuming an attestation must never require posting.
  if ((options.attestation || options.attestationBaseline) && !/^[\w.-]+\/[\w.-]+$/.test(options.attestationRepo ?? "")) throw new Error("--attestation-repo <owner/name> is required with --attestation");
  if (options.producer && !/^[0-9a-f]{40}$/.test(options.producer)) throw new Error("--producer must be a full commit SHA");
  if (options.receipt && !/^[0-9a-f]{64}$/.test(options.receipt)) throw new Error("--receipt must be a sha256");
  return options;
}

const readJson = (path) => JSON.parse(readFileSync(path, "utf8"));

// A results file that is absent or unreadable is not bad input: every row is then MISSING (FAIL).
// One that names its SHA as anything but a string is malformed: exit 2.
function readResults(path) {
  let doc;
  try {
    doc = readJson(path);
  } catch (error) {
    process.stderr.write(`ratchet: results unreadable (${error.message}); every row is MISSING\n`);
    return { head_sha: null, results: {} };
  }
  if (doc?.head_sha !== undefined && doc?.head_sha !== null && typeof doc.head_sha !== "string") throw new Error(`${path}: head_sha must be a string`);
  return doc;
}

export function main(argv) {
  if (argv.length === 1 && argv[0] === "--help") {
    process.stdout.write("Usage: table.mjs --rows <file> --results <file> --head <sha> --base-ref <sha> [--baseline <file>] [--runner <name>] [--attestation <file> --attestation-repo <owner/name> [--attestation-baseline <file>]]\n--attestation: M1 perf JSON {repo, head_sha, rows: {id: {samples, median, machine}}} for this head; --attestation-baseline: main's. Both must name --attestation-repo. Unsigned, so m1 rows stay report-only.\n");
    return 0;
  }
  let options;
  let rows;
  let baseRows = null;
  let prBody = "";
  let results;
  let baseline = null;
  let attestation = null;
  let attestationBaseline = null;
  try {
    options = parseArgs(argv);
    rows = parseRows(readJson(options.rows));
    baseRows = baseRowsAt(options.rows, options.baseRef);
    if (options.prBodyFile) prBody = readFileSync(options.prBodyFile, "utf8");
    results = readResults(options.results);
    if (options.baseline) baseline = readResults(options.baseline);
    if (options.attestation) attestation = readResults(options.attestation);
    if (options.attestationBaseline) attestationBaseline = readResults(options.attestationBaseline);
  } catch (error) {
    process.stderr.write(`ratchet: ${error.message}\n`);
    return 2;
  }
  const evaluation = evaluate({
    rows,
    baseRows,
    bootstrap: baseRows === null,
    results,
    baseline,
    prBody,
    head: options.head,
    runner: options.runner ?? null,
    attestation,
    attestationBaseline,
    attestationRepo: options.attestationRepo ?? null,
    event: options.event ?? null,
  });
  const body = renderTable(evaluation, { marker: options.marker, title: options.title, producer: options.producer, receipt: options.receipt });
  for (const row of evaluation.rows.filter(row => row.pushWarning)) {
    const detail = String(row.detail ?? "freshness failed; post-merge live receipt pending")
      .replace(/%/g, "%25").replace(/\r/g, "%0D").replace(/\n/g, "%0A");
    process.stdout.write(`::warning::live-tier-freshness: ${detail} (report-only on push)\n`);
  }
  // Loud in CI as well as in the table: a missing tool is red there, never a silent skip.
  for (const row of evaluation.rows.filter(row => row.missingTool)) {
    const detail = String(row.detail ?? "").replace(/%/g, "%25").replace(/\r/g, "%0D").replace(/\n/g, "%0A");
    process.stdout.write(`::error::${row.id}: ${CANNOT_RUN} ${row.missingTool}: ${detail}\n`);
  }
  process.stdout.write(`${body}\n`);
  if (options.out) writeFileSync(options.out, `${body}\n`);
  if (options.repo) upsertComment({ repo: options.repo, pr: options.pr, marker: options.marker, author: options.author, body });
  return evaluation.ok ? 0 : 1;
}

if (process.argv[1] && existsSync(process.argv[1]) && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) process.exitCode = main(process.argv.slice(2));
