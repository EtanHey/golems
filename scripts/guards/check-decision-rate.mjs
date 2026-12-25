import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const cli = fileURLToPath(new URL("./decision-rate.mjs", import.meta.url));
const plan = Array.from({ length: 100 }, (_, i) => ({
  id: String(i), expected: i === 99 ? "refuse" : "allow",
}));
const rows = ["M4", "M1"].flatMap(host =>
  plan.map(({ id, expected }) => ({ host, id, observed: expected })));

function run(cases, observations, status) {
  const result = spawnSync(process.execPath, [cli], {
    input: JSON.stringify({ cases, observations }), encoding: "utf8",
  });
  assert.equal(result.status, status, result.stderr || result.stdout);
  if (status !== 2) return JSON.parse(result.stdout);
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
run([], [], 2);
run(plan, [], 2);
run(plan, rows.slice(100), 2);
run(plan, rows.slice(1), 2);
run(plan, [...rows, block], 2);
run([...plan, plan[0]], rows, 2);
for (const bad of [{ id: "unknown" }, { host: "M2" }, { observed: null }]) {
  run(plan, [{ ...rows[0], ...bad }, ...rows.slice(1)], 2);
}
const scoped = [{ ...plan[0], absent: { M1: "not installed" } }, ...plan.slice(1)];
const partial = run(scoped, rows.filter((_, i) => i !== 100), 0);
assert.equal(partial.M1.total, 99);
assert.deepEqual(partial.M1.omitted, [{ id: "0", reason: "not installed" }]);
run(scoped, rows, 2);
run([{ ...plan[0], absent: { M1: "not installed" } }], [rows[0]], 2);
console.log("Per-Mac decision CLI checks passed");
