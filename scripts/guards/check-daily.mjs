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
const runIn = (folder, ...args) => execFileSync(process.execPath, [cli, "--dir", folder, "--day", day, ...args],
  { encoding: "utf8" }).trim();
const run = (...args) => runIn(dir, ...args);
const report = (...args) => JSON.parse(run("--account", "replay", ...args));
const check = result => {
  assert.equal(result.incomplete, true);
  assert.deepEqual(result.missing, ["block-dangerous-commands"]);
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

function checkAmbiguity() {
  const folder = join(dir, "separate");
  mkdirSync(folder);
  const ledger = join(folder, "heredoc-guard-ledger.jsonl");
  const line = JSON.stringify({ ts: day + "T15:30:00", rule: "parse-error" });
  writeFileSync(ledger, line);
  const read = (...args) => JSON.parse(runIn(folder, "--account", "controls", ...args));
  const [{ id }] = read().decisions;
  const score = (...expectations) => {
    const file = join(folder, "controls.json");
    writeFileSync(file, JSON.stringify(expectations.map(expected => ({ id, expected }))));
    const result = read("--rulings", file);
    assert.equal(result.missing.length, 5);
    assert.equal(result.incomplete, true);
    assert.deepEqual(result.unmatched, []);
    return result;
  };
  // Even a fully scored selection cannot cover the five missing ledgers.
  assert.deepEqual(score("allow").totals, { count: 1, right: 0, wrong: 1, unresolved: 0 });
  const ambiguous = (result, count) => {
    const totals = { count, right: 0, wrong: 0, unresolved: count };
    assert.deepEqual(result.totals, totals);
    assert.deepEqual(result.groups, [{ day, guard: "heredoc-guard", rule: "parse-error", ...totals }]);
    assert.equal(result.decisions.length, count);
    for (const row of result.decisions) {
      assert.equal(row.id, id);
      assert.equal(row.verdict, "unresolved");
      assert.equal(row.reason, "ambiguous");
    }
  };
  ambiguous(score("allow", "refuse"), 1);
  writeFileSync(ledger, line + "\n" + line);
  ambiguous(score("refuse"), 2);
}

function checkCoverage(guards) {
  const folder = join(dir, "coverage");
  mkdirSync(folder);
  for (const guard of guards) writeFileSync(join(folder, guard + "-ledger.jsonl"), "");
  const ledger = join(folder, "heredoc-guard-ledger.jsonl");
  const file = join(folder, "rulings.json");
  const read = (...args) => JSON.parse(runIn(folder, "--account", "coverage", ...args));
  const verify = (name, result, incomplete, { bad = 0, unmatched = [], right = 1, unresolved = 0 } = {}) => {
    assert.deepEqual(result.missing, []);
    assert.equal(result.bad, bad);
    assert.deepEqual(result.unmatched, unmatched);
    assert.deepEqual(result.totals, { count: right + unresolved, right, wrong: 0, unresolved });
    assert.equal(result.incomplete, incomplete, name);
  };
  assert.equal(runIn(folder, "--total"), "0");
  verify("empty day", read(), true, { right: 0 });
  const line = JSON.stringify({ ts: day + "T09:00:00", rule: "parse-error" });
  writeFileSync(ledger, line);
  const pending = read();
  verify("unresolved alone", pending, true, { right: 0, unresolved: 1 });
  const ruling = { id: pending.decisions[0].id, expected: "refuse" };
  const scored = () => read("--rulings", file);
  writeFileSync(file, JSON.stringify([ruling]));
  verify("complete day", scored(), false);
  writeFileSync(ledger, line + "\nbroken");
  verify("bad line alone", scored(), true, { bad: 1 });
  writeFileSync(ledger, line);
  const outside = "0".repeat(64);
  writeFileSync(file, JSON.stringify([ruling, { id: outside, expected: "allow" }]));
  verify("unmatched ruling alone", scored(), true, { unmatched: [outside] });
}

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
  console.log("Daily total verified: 92 incomplete.");
  const first = report();
  check(first);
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
  checkAmbiguity();
  checkCoverage([...lines.keys(), "block-dangerous-commands"]);
  console.log("Replayed 92 decisions. Rejected a 91-decision undercount.");
} finally {
  rmSync(dir, { recursive: true });
}
