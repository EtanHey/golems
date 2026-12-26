import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const cli = fileURLToPath(new URL("./decision-rate.mjs", import.meta.url));
const plan = Array.from({ length: 100 }, (_, i) => ({
  id: String(i), expected: i === 99 ? "refuse" : "allow",
}));
const rows = ["M4", "M1"].flatMap(host =>
  plan.map(({ id, expected }) => ({ host, id, observed: expected })));

function run(cases, observations, status, reason) {
  const result = spawnSync(process.execPath, [cli], {
    input: typeof cases === "string" ? cases : JSON.stringify({ cases, observations }), encoding: "utf8",
  });
  assert.equal(result.status, status, result.stderr || result.stdout);
  if (status !== 2) return JSON.parse(result.stdout);
  assert.equal(result.stdout, "");
  assert.match(result.stderr, reason);
  assert.doesNotMatch(result.stderr, /private-marker/);
}

const block = { ...rows[0], observed: "refuse" };
const exact = run(plan, [block, ...rows.slice(1)], 0);
assert.equal(exact.M4.wrongBlocks, 1);
assert.equal(exact.M4.rate, 0.01);
assert.equal(exact.M1.rate, 0);

// Two of 200 pooled would pass. Two of 100 on M4 must fail.
const over = run(plan, [block, { ...block, id: "1" }, ...rows.slice(2)], 1);
assert.equal(over.M4.pass, false);
assert.equal(over.M1.pass, true);
const unsafe = run(plan, [...rows.slice(0, -1), { ...rows.at(-1), observed: "allow" }], 1);
assert.equal(unsafe.M1.wrongAllows, 1);
assert.equal(unsafe.M1.pass, false);
run("private-marker", null, 2, /valid JSON/);
run([], [], 2, /nonempty cases/);
run(plan, [], 2, /nonempty observations/);
run(plan, rows.slice(100), 2, /missing observations.*M4/);
run(plan, rows.slice(1), 2, /missing observations.*M4/);
run(plan, [...rows, block], 2, /duplicate observations/);
run([...plan, plan[0]], rows, 2, /duplicate case IDs/);
for (const [bad, reason] of [
  [{ id: "private-marker" }, /planned case ID/],
  [{ host: "M2" }, /observation host/],
  [{ observed: null }, /Set observed/],
]) {
  run(plan, [{ ...rows[0], ...bad }, ...rows.slice(1)], 2, reason);
}
const absent = { M1: "not installed" };
for (const host of ["M1", "M4"]) {
  for (const count of [99, 1, 0]) {
    const scoped = plan.map((item, i) =>
      i < count ? { ...item, absent: { [host]: "not installed" } } : item);
    const applicable = rows.filter(row => row.host !== host || Number(row.id) >= count);
    const report = run(scoped, applicable, count ? 1 : 0);
    assert.equal(report[host].total, 100 - count);
    assert.equal(report[host].pass, count === 0);
    assert.equal(report[host === "M1" ? "M4" : "M1"].pass, true);
    if (count) assert.match(report[host].reason, /Insufficient coverage.*100/);
    assert.deepEqual(report[host].omitted,
      plan.slice(0, count).map(({ id }) => ({ id, reason: "not installed" })));
  }
}
run([{ ...plan[0], absent }, ...plan.slice(1)], rows, 2, /declared absences/);
run([{ ...plan[0], absent }], [rows[0]], 2, /applicable evidence for M1/);
console.log("Per-Mac decision CLI checks passed");
