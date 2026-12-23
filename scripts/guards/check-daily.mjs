// Replay the measured day through the public CLI with synthetic ledger lines.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const cli = fileURLToPath(new URL("./refusal-count.mjs", import.meta.url));
const day = "2026-12-21";
const baseline = [
  ["secret-read-guard", "secret-read", 73],
  ["secret-read-guard", "private-dir", 11],
  ["secret-read-guard", "parse-error", 1],
  ["heredoc-guard", "command-substitution", 3],
  ["heredoc-guard", "parse-error", 1],
  ["antigravity-brief-gate", "checks-5", 3],
];
const root = "docs.local/refusal-replay";
mkdirSync(root, { recursive: true });
const dir = mkdtempSync(join(root, "day-"));
const run = (...args) => execFileSync(process.execPath, [cli, "--dir", dir, "--day", day, ...args],
  { encoding: "utf8" }).trim();
const report = (...args) => JSON.parse(run("--account", "replay", ...args));
const check = result => {
  assert.equal(result.totals.count, 92);
  assert.equal(result.decisions.length, 92);
  assert.equal(result.groups.length, baseline.length);
  for (const [guard, rule, count] of baseline) {
    const group = result.groups.find(g => g.guard === guard && g.rule === rule && g.day === day);
    assert.equal(group.count, count);
    assert.equal(group.right + group.wrong + group.unresolved, count);
    const rows = result.decisions.filter(d => d.guard === guard && d.rule === rule && d.day === day);
    for (const verdict of ["right", "wrong", "unresolved"]) {
      assert.equal(group[verdict], rows.filter(d => d.verdict === verdict).length);
    }
  }
};
try {
  const lines = new Map([["git-guardian", []], ["human-confirm-gate", []]]);
  for (const [guard, rule, count] of baseline) {
    if (!lines.has(guard)) lines.set(guard, []);
    for (let i = 0; i < count; i++) {
      lines.get(guard).push(JSON.stringify({ ts: day + "T12:00:00." + String(i).padStart(3, "0"), rule }));
    }
  }
  lines.get("heredoc-guard").push(JSON.stringify({ ts: "2026-12-22", rule: "parse-error" }));
  const write = () => {
    for (const [guard, records] of lines) writeFileSync(join(dir, guard + "-ledger.jsonl"), records.join("\n"));
  };
  write();
  assert.equal(run("--total"), "92 incomplete");
  const first = report();
  check(first);
  assert.deepEqual(first.missing, ["block-dangerous-commands"]);
  assert.equal(first.totals.unresolved, 92);
  const file = join(dir, "rulings.json");
  const a = first.decisions[0];
  const b = first.decisions.find(d => d.guard !== a.guard);
  writeFileSync(file, JSON.stringify([{ id: a.id, expected: "allow" }, { id: b.id, expected: "refuse" }]));
  const scored = report("--rulings", file);
  check(scored);
  assert.deepEqual(scored.totals, { count: 92, right: 1, wrong: 1, unresolved: 90 });
  assert.equal(scored.decisions.find(d => d.id === a.id).verdict, "wrong");
  assert.equal(scored.decisions.find(d => d.id === b.id).verdict, "right");
  lines.get("secret-read-guard").pop();
  write();
  const short = report();
  assert.equal(short.totals.count, 91);
  assert.throws(() => check(short), assert.AssertionError);
  console.log("Replayed 92 decisions. Rejected a 91-decision undercount.");
} finally {
  rmSync(dir, { recursive: true });
}
