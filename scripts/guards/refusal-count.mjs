#!/usr/bin/env node
// Daily refusal count per golems guard and rule, from the guards' OWN deny
// records (never agent transcripts).
//
//   node scripts/guards/refusal-count.mjs                     # every day in the record dir
//   node scripts/guards/refusal-count.mjs --day 2026-12-22    # one day
//   node scripts/guards/refusal-count.mjs --total             # one number (for a later ratchet row)
//   node scripts/guards/refusal-count.mjs --dir <dir>         # another record dir
//   node scripts/guards/refusal-count.mjs --fixture <file>    # a committed fixture (rows carry `day`)
//
// Record dir: $GOLEMS_GUARD_DECISIONS_DIR, else ~/.local/state/golems/guard-decisions,
// one <YYYY-MM-DD>.jsonl per local day, written by scripts/hooks/fail-open.py
// (Claude) and scripts/hooks/codex-policy-hook.py (Codex). A record holds time,
// host, guard, rule, harness and tool class, each from a fixed vocabulary; this
// script reads only day, guard and rule, and skips any line that is not an object.
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const DAY = /^\d{4}-\d{2}-\d{2}$/;

export function parseArgs(argv) {
  const o = { day: null, total: false, dir: null, fixture: null };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--total") o.total = true;
    else if (a === "--day" || a === "--dir" || a === "--fixture") {
      const v = argv[++i];
      if (!v) throw new Error(`${a} needs a value`);
      o[a.slice(2)] = v;
    } else throw new Error(`unknown argument: ${a}`);
  }
  if (o.day && !DAY.test(o.day)) throw new Error("--day must be YYYY-MM-DD");
  if (o.dir && o.fixture) throw new Error("use --dir or --fixture, not both");
  return o;
}

// rows: [{ day, guard, rule }], plus a count of lines that were not records.
export function readRows({ dir, fixture }) {
  const rows = [];
  let skipped = 0;
  const take = (text, fileDay) => {
    for (const line of text.split("\n")) {
      if (!line.trim()) continue;
      let r;
      try { r = JSON.parse(line); } catch { skipped++; continue; }
      if (!r || typeof r !== "object" || Array.isArray(r)) { skipped++; continue; }
      const day = typeof r?.day === "string" ? r.day : fileDay;
      if (!day || !DAY.test(day) || typeof r.guard !== "string" || typeof r.rule !== "string") { skipped++; continue; }
      rows.push({ day, guard: r.guard, rule: r.rule });
    }
  };
  if (fixture) take(readFileSync(fixture, "utf8"), null);
  else if (existsSync(dir)) {
    for (const name of readdirSync(dir).sort()) {
      const m = name.match(/^(\d{4}-\d{2}-\d{2})\.jsonl$/);
      if (m) take(readFileSync(path.join(dir, name), "utf8"), m[1]);
    }
  }
  return { rows, skipped };
}

// { day: Map("guard\trule" -> count) } sorted by day, then count desc, then guard/rule.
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

export function formatTable(days) {
  if (!days.length) return "no deny records\ntotal 0\n";
  const all = days.flatMap(d => d.rows);
  const gw = Math.max(5, ...all.map(r => r.guard.length));
  const rw = Math.max(4, ...all.map(r => r.rule.length));
  const line = (g, r, c) => `${g.padEnd(gw)}  ${r.padEnd(rw)}  ${String(c).padStart(5)}`;
  const out = [];
  let grand = 0;
  for (const d of days) {
    const total = d.rows.reduce((s, r) => s + r.count, 0);
    grand += total;
    out.push(d.day, line("guard", "rule", "count"));
    for (const r of d.rows) out.push(line(r.guard, r.rule, r.count));
    out.push(line("total", "", total), "");
  }
  if (days.length > 1) out.push(`all days total ${grand}`);
  else out.pop();
  return `${out.join("\n")}\n`;
}

function main() {
  const o = parseArgs(process.argv.slice(2));
  const dir = o.dir || process.env.GOLEMS_GUARD_DECISIONS_DIR || path.join(homedir(), ".local/state/golems/guard-decisions");
  const { rows, skipped } = readRows({ dir, fixture: o.fixture });
  const days = countRows(rows, o.day);
  if (skipped) process.stderr.write(`refusal-count: skipped ${skipped} line(s) that were not deny records\n`);
  if (o.total) process.stdout.write(`${days.reduce((s, d) => s + d.rows.reduce((t, r) => t + r.count, 0), 0)}\n`);
  else process.stdout.write(formatTable(days));
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { main(); } catch (e) { process.stderr.write(`refusal-count: ${e.message}\n`); process.exit(2); }
}
