#!/usr/bin/env node
// Daily refusal count per golems guard and rule, from the guards' OWN refusal
// ledgers (never agent transcripts).
//
//   node scripts/guards/refusal-count.mjs                     # every day in the ledgers
//   node scripts/guards/refusal-count.mjs --day 2026-12-22    # one day
//   node scripts/guards/refusal-count.mjs --total             # one number (for a later ratchet row)
//   node scripts/guards/refusal-count.mjs --dir <dir>         # ledgers in another folder
//   node scripts/guards/refusal-count.mjs --fixture <file>    # a committed fixture (rows carry `day`)
//
// Six guards keep a ledger, one line per refusal, under ~/.claude/logs (each
// path can be moved by the guard's own variable, which the guard also reads).
// Three write schema 1 (skills/golem-powers/_shared/refusal_ledger.py):
// {v, ts, guard, rule, harness, tool}. Three older ones write {ts, rule,
// <hash>} with no version. The day is the record's own time (local date).
// Blank lines are skipped; any other line that is not a refusal record is
// counted as bad and reported. A missing ledger prints "no record" and the path
// it looked for, never 0. A ledger is opened without following a link and must
// be a regular file; a linked, unreadable or odd one is reported as unavailable
// and the rest is still counted. Whenever a ledger is missing or unavailable,
// the table and --total say "incomplete" on stdout.
import { realpathSync, closeSync, constants, fstatSync, openSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";

const DAY = /^\d{4}-\d{2}-\d{2}/;
const HARNESSES = new Set(["claude", "codex", "other"]);
const TOOLS = new Set(["shell", "write", "read", "mcp", "other"]);

// The rule ids each guard can write. Keep in step with refusal_ledger.py RULES
// and the older guards' deny() calls; an id outside the list counts as "other".
export const LEDGERS = [
  { guard: "git-guardian", file: "git-guardian-ledger.jsonl", env: "GIT_GUARDIAN_LEDGER", schema: 1,
    rules: ["gg.import-failure", "gg.deadline", "gg.size-limit", "gg.unparseable", "gg.git-read-timeout",
      "gg.unchecked-write-target", "gg.worktree-remove-force", "gg.symbolic-ref", "gg.protected-root-move", "gg.local-branch-delete",
      "gg.force-push", "gg.reset-hard", "gg.remote-branch-delete", "gg.clean", "gg.branch-delete",
      "gg.discard-changes", "gg.delete-files", "gg.sql-destructive", "gg.service-stop", "gg.secret-file-write",
      "gg.kill", "gg.destructive"] },
  { guard: "human-confirm-gate", file: "human-confirm-gate-ledger.jsonl", env: "HUMAN_CONFIRM_GATE_LEDGER", schema: 1,
    rules: ["hc.unchecked", "hc.policy-file", "hc.push-config", "hc.policy-write", "hc.push-env-literal",
      "hc.push-env-prefix", "hc.lease-scope", "hc.force", "hc.lease", "hc.rewrite", "hc.settings",
      "hc.delete-remote", "hc.delete-local", "hc.stack-push", "hc.stack-sync", "hc.stack-submit",
      "hc.stack-rebase", "hc.stack-modify", "hc.stack-merge", "hc.stack-feedback"] },
  { guard: "block-dangerous-commands", file: "block-dangerous-commands-ledger.jsonl", env: "BLOCK_DANGEROUS_COMMANDS_LEDGER", schema: 1,
    rules: ["bdc.push-unnamed-branch", "bdc.push-protected", "bdc.commit-protected", "bdc.browser", "bdc.kilo-dir",
      "bdc.supabase-ddl"] },
  { guard: "secret-read-guard", file: "secret-read-guard-ledger.jsonl", env: "SECRET_READ_GUARD_LEDGER", schema: 0,
    rules: ["secret-read", "secret-value", "private-dir", "parse-error"] },
  { guard: "heredoc-guard", file: "heredoc-guard-ledger.jsonl", env: "HEREDOC_GUARD_LEDGER", schema: 0,
    rules: ["command-substitution", "parse-error"] },
  { guard: "antigravity-brief-gate", file: "antigravity-brief-gate-ledger.jsonl", env: "ANTIGRAVITY_BRIEF_GATE_LEDGER", schema: 0,
    rules: ["fail-closed", "error"], pattern: /^checks-[1-6]{1,6}$/ },
];

// Tool-policy hooks golems installs that keep no refusal ledger: their refusals are not in the total.
// (Stop and prompt hooks are not tool refusals and are not listed.)
export const NOT_COUNTED = [
  "tmp-block", "m1-window-gate", "collab-guard", "daemon-gate-precheck", "merge-gate", "thread-group-gate", "thread-settle-gate", "model-pin-gate",
  "reviewer-order-gate", "agent-routing-reload-gate (its ledger records fail-open allows, not refusals)",
  "worker-permission (PermissionRequest)", "the launcher's own denials (hook missing, broken or timed out)",
  "the Codex adapter's own denials (codex-policy-hook.py: check couldn't run, timeout, patch transport, config patch, missing cwd, PermissionRequest)",
];

export function parseArgs(argv) {
  const o = { day: null, total: false, dir: null, fixture: null };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--total") o.total = true;
    else if (["--day", "--dir", "--fixture", "--account", "--rulings"].includes(a)) {
      const v = argv[++i];
      if (!v) throw new Error(`${a} needs a value`);
      o[a.slice(2)] = v;
    } else throw new Error(`unknown argument: ${a}`);
  }
  if (o.day && !/^\d{4}-\d{2}-\d{2}$/.test(o.day)) throw new Error("--day must be YYYY-MM-DD");
  if (o.dir && o.fixture) throw new Error("use --dir or --fixture, not both");
  if (o.account && (!/^[a-zA-Z0-9_-]{1,32}$/.test(o.account) || o.total))
    throw new Error("--account needs a short source label and cannot use --total");
  if (o.rulings && !o.account) throw new Error("--rulings requires --account");
  return o;
}

// Bind owner evidence to an exact source record. Repeated identical lines have
// no distinguishing evidence, even when their positions in the file differ.
function identify(row, source, line) {
  if (source) row.id = createHash("sha256").update(JSON.stringify([source, row.guard, line])).digest("hex");
  return row;
}

const ruleOf = (ledger, rule) =>
  ledger.rules.includes(rule) || ledger.pattern?.test(rule) ? rule : "other";

// One ledger line -> { day, guard, rule }, "skip" (blank, or a secret-read-guard
// PostToolUse advisory, which is not a refusal), or null (bad line).
export function parseLine(ledger, line) {
  if (!line.trim()) return "skip";
  let r;
  try { r = JSON.parse(line); } catch { return null; }
  if (!r || typeof r !== "object" || Array.isArray(r) || typeof r.ts !== "string" || !DAY.test(r.ts)
      || typeof r.rule !== "string") return null;
  if ("v" in r) {
    if (r.v !== 1 || ledger.schema !== 1 || r.guard !== ledger.guard || !HARNESSES.has(r.harness) || !TOOLS.has(r.tool)) return null;
  } else {
    if (ledger.schema !== 0) return null;
    if ("tool" in r) return "skip";
  }
  return { day: r.ts.slice(0, 10), guard: ledger.guard, rule: ruleOf(ledger, r.rule) };
}

// The ledger's text, or { missing } / { unavailable: why }. Never follows a final link.
export function openLedger(file) {
  let fd;
  try {
    fd = openSync(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  } catch (e) {
    if (e.code === "ENOENT") return { missing: true };
    return { unavailable: e.code === "ELOOP" ? "a link" : e.code || "unreadable" };
  }
  try {
    if (!fstatSync(fd).isFile()) return { unavailable: "not a regular file" };
    return { text: readFileSync(fd, "utf8") };
  } catch (e) {
    return { unavailable: e.code || "unreadable" };
  } finally {
    closeSync(fd);
  }
}

export function readLedgers({ dir, env = process.env, account }) {
  const rows = [];
  const status = [];
  let bad = 0;
  for (const ledger of LEDGERS) {
    let file = dir ? path.join(dir, ledger.file) : env[ledger.env];
    // Match the shared writer's ~/ expansion without normalizing .. across symlinks.
    if (!dir && ledger.schema === 1 && file?.startsWith("~/")) {
      file = (env.HOME ?? homedir()).replace(/\/+$/, "") + file.slice(1);
    }
    file ||= path.join(homedir(), ".claude/logs", ledger.file);
    const opened = openLedger(file);
    if (opened.missing) { status.push({ guard: ledger.guard, count: null, note: `no record (looked for ${file})` }); continue; }
    if (opened.unavailable) { status.push({ guard: ledger.guard, count: null, note: `unavailable: ${opened.unavailable} (${file})` }); continue; }
    let count = 0;
    for (const line of opened.text.split("\n")) {
      const row = parseLine(ledger, line);
      if (row === "skip") continue;
      if (!row) { bad++; continue; }
      rows.push(identify(row, account && "ledger:" + account, line));
      count++;
    }
    status.push({ guard: ledger.guard, count });
  }
  return { rows, bad, status };
}

export function readFixture(file, account) {
  const rows = [];
  let bad = 0;
  for (const line of readFileSync(file, "utf8").split("\n")) {
    if (!line.trim()) continue;
    let r;
    try { r = JSON.parse(line); } catch { bad++; continue; }
    const ledger = LEDGERS.find(l => l.guard === r?.guard);
    if (!ledger || typeof r.day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(r.day) || typeof r.rule !== "string") { bad++; continue; }
    rows.push(identify({ day: r.day, guard: r.guard, rule: ruleOf(ledger, r.rule) },
      account && "fixture:" + account, line));
  }
  return { rows, bad, status: null };
}

// [{ day, rows: [{ guard, rule, count }] }] sorted by day, then count desc, then guard/rule.
export function countRows(rows, day = null) {
  const days = new Map();
  for (const r of rows) {
    if (day && r.day !== day) continue;
    if (!days.has(r.day)) days.set(r.day, new Map());
    const key = `${r.guard}\t${r.rule}`;
    days.get(r.day).set(key, (days.get(r.day).get(key) ?? 0) + 1);
  }
  return [...days.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([d, counts]) => ({
    day: d,
    rows: [...counts.entries()]
      .map(([k, count]) => { const [guard, rule] = k.split("\t"); return { guard, rule, count }; })
      .sort((a, b) => b.count - a.count || a.guard.localeCompare(b.guard) || a.rule.localeCompare(b.rule)),
  }));
}

export function formatTable(days, status) {
  const out = [];
  if (!days.length) out.push("no refusals in the ledgers that exist", "");
  const all = days.flatMap(d => d.rows);
  const gw = Math.max(24, ...all.map(r => r.guard.length));
  const rw = Math.max(4, ...all.map(r => r.rule.length));
  const line = (g, r, c) => `${g.padEnd(gw)}  ${r.padEnd(rw)}  ${String(c).padStart(5)}`;
  let grand = 0;
  for (const d of days) {
    const total = d.rows.reduce((s, r) => s + r.count, 0);
    grand += total;
    out.push(d.day, line("guard", "rule", "count"));
    for (const r of d.rows) out.push(line(r.guard, r.rule, r.count));
    out.push(line("total", "", total), "");
  }
  if (days.length > 1) out.push(`all days total ${grand}`, "");
  const gaps = status?.filter(s => s.count === null).length ?? 0;
  if (gaps) out.push(`incomplete: ${gaps} of ${status.length} ledgers missing or unavailable (listed below)`, "");
  out.push("One tool call can be refused by more than one guard: these count refusals, not calls.", "");
  if (status) {
    out.push("ledgers (refusal lines, all days)");
    for (const s of status) out.push(`${s.guard.padEnd(gw)}  ${s.count === null ? s.note : s.count}`);
    out.push("");
  }
  out.push("not counted (tool-policy guards that keep no refusal record):");
  for (const name of NOT_COUNTED) out.push(`  ${name}`);
  return `${out.join("\n")}\n`;
}

function readRulings(file) {
  if (!file) return [];
  const opened = openLedger(file);
  let entries;
  try { entries = JSON.parse(opened.text); } catch { throw new Error("unreadable or invalid rulings"); }
  if (!Array.isArray(entries) || entries.some(r => typeof r?.id !== "string"
      || !/^[a-f0-9]{64}$/.test(r.id) || !["allow", "refuse"].includes(r.expected)
      || Object.keys(r).length !== 2)) throw new Error("invalid ruling, expected {id, expected: allow|refuse}");
  return entries;
}

function accountRows({ rows, status, bad }, options) {
  const decisions = rows.filter(r => !options.day || r.day === options.day);
  const occurrences = new Map();
  for (const { id } of decisions) occurrences.set(id, (occurrences.get(id) ?? 0) + 1);
  const rulings = new Map();
  for (const { id, expected } of readRulings(options.rulings)) {
    rulings.set(id, rulings.has(id) ? "ambiguous" : expected);
  }
  const unmatched = [...rulings.keys()].filter(id => !occurrences.has(id));
  const empty = () => ({ count: 0, right: 0, wrong: 0, unresolved: 0 });
  const totals = empty();
  const groups = new Map();
  for (const row of decisions) {
    const { day, guard, rule, id } = row;
    const expected = rulings.get(id);
    if (occurrences.get(id) > 1 || expected === "ambiguous") row.reason = "ambiguous";
    else if (!expected) row.reason = "unmatched";
    row.verdict = row.reason ? "unresolved" : expected === "allow" ? "wrong" : "right";
    const key = [day, guard, rule].join("\t");
    if (!groups.has(key)) groups.set(key, { day, guard, rule, ...empty() });
    for (const bucket of [groups.get(key), totals]) {
      bucket.count++;
      bucket[row.verdict]++;
    }
  }
  const missing = status?.filter(s => s.count === null).map(s => s.guard) ?? [];
  return {
    source: status ? "ledger" : "fixture", label: options.account, day: options.day,
    missing, bad, excluded: NOT_COUNTED, unmatched,
    incomplete: !status || !!(missing.length || bad || unmatched.length || totals.unresolved || !totals.count),
    totals, groups: [...groups.values()], decisions,
  };
}

function main() {
  const o = parseArgs(process.argv.slice(2));
  const input = o.fixture ? readFixture(o.fixture, o.account) : readLedgers(o);
  if (o.account) {
    process.stdout.write(JSON.stringify(accountRows(input, o)) + "\n");
    return;
  }
  const { rows, bad, status } = input;
  const days = countRows(rows, o.day);
  if (bad) process.stderr.write(`refusal-count: skipped ${bad} bad line(s)\n`);
  const gaps = status?.filter(s => s.count === null) ?? [];
  if (o.total) {
    const total = status && gaps.length === status.length ? "no record"
      : `${days.reduce((s, d) => s + d.rows.reduce((t, r) => t + r.count, 0), 0)}`;
    process.stdout.write(gaps.length ? `${total} incomplete\n` : `${total}\n`);
    for (const g of gaps) process.stderr.write(`refusal-count: ${g.guard} ${g.note}\n`);
  } else process.stdout.write(formatTable(days, status));
}

function isMain() {
  if (!process.argv[1]) return false;
  try { return realpathSync(process.argv[1]) === fileURLToPath(import.meta.url); }
  catch { return false; }
}

if (isMain()) {
  try { main(); } catch (e) { process.stderr.write(`refusal-count: ${e.message}\n`); process.exit(2); }
}
