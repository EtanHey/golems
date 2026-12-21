#!/usr/bin/env node
// Copy a run's rows.json (run.mjs output) into the committed tree without machine paths, and
// print per-arm, per-case pass counts and spend.
//   node summarize.mjs <raw dir>/rows.json <committed rows.json>
// Observation sources keep their field label ("session JSONL model field") and drop the
// per-run temp path after it; results and actions keep their text with the temp root replaced.
import { readFile, writeFile, mkdir } from "node:fs/promises";
import path from "node:path";

const [src, dest] = process.argv.slice(2);
if (!src || !dest) throw new Error("usage: summarize.mjs <raw rows.json> <committed rows.json>");
const rows = JSON.parse(await readFile(src, "utf8"));
const label = (s) => String(s ?? "").replace(/:\s*\/.*$/, ": <cell session jsonl>");
const tmp = (s) => String(s ?? "").replace(/(?:\/private)?\/var\/folders\/[^\s"']+/g, "<tmp>");
const out = rows.map((r) => ({
  ...r,
  result: tmp(r.result),
  actions: (r.actions ?? []).map(tmp),
  model_observation_source: label(r.model_observation_source),
  effort_observation_source: label(r.effort_observation_source),
}));
const leaks = JSON.stringify(out).match(/\/Users\/|\/var\/folders|\/private\/var/g);
if (leaks) throw new Error(`refusing to write: ${leaks.length} machine path(s) remain`);
await mkdir(path.dirname(dest), { recursive: true });
await writeFile(dest, `${JSON.stringify(out, null, 2)}\n`);

const tally = {};
for (const r of out) {
  const a = (tally[r.arm] ??= { pass: 0, n: 0, usd: 0, ref: r.ref, cases: {} });
  a.pass += r.pass ? 1 : 0; a.n += 1; a.usd += r.usd;
  const c = (a.cases[r.case] ??= { pass: 0, n: 0 });
  c.pass += r.pass ? 1 : 0; c.n += 1;
}
for (const [arm, a] of Object.entries(tally)) {
  console.log(`${arm} @ ${a.ref.slice(0, 9)}: ${a.pass}/${a.n}, $${a.usd.toFixed(3)}`);
  for (const [id, c] of Object.entries(a.cases)) console.log(`  ${id}: ${c.pass}/${c.n}`);
}
