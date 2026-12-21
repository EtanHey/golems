#!/usr/bin/env node
// Rescore committed rows (summarize.mjs output) with the current score.mjs and cases.json, without
// a model call. Each row's recorded Skill loads and final reply rebuild the record the scorer reads.
// Used to show what review round 1's new checks do to runs 1 and 2, whose scores of record stay put.
//   node rescore.mjs <rows.json>...
import { readFile } from "node:fs/promises";

import { scoreCase } from "./score.mjs";

const suite = JSON.parse(await readFile(new URL("./cases.json", import.meta.url), "utf8"));
for (const file of process.argv.slice(2)) {
  const rows = JSON.parse(await readFile(file, "utf8"));
  const tally = {};
  for (const r of rows) {
    const c = suite.cases.find((x) => x.id === r.case);
    const tool_events = r.loads.flatMap((skill, i) => [
      { type: "tool_use", id: `s${i}`, name: "Skill", input: { skill } },
      { type: "tool_result", tool_use_id: `s${i}`, is_error: false },
    ]);
    const now = scoreCase(c, { tool_events, result: r.result });
    const key = `${r.arm}@${r.ref.slice(0, 9)}`;
    const t = (tally[key] ??= { was: 0, now: 0, n: 0, changed: [] });
    t.was += r.pass ? 1 : 0; t.now += now.pass ? 1 : 0; t.n += 1;
    if (now.pass !== r.pass) {
      const failed = Object.entries(now.checks).filter(([, v]) => !v).map(([k]) => k);
      t.changed.push(`${r.case} rep${r.rep}: ${r.pass} -> ${now.pass}${failed.length ? ` (${failed.join(", ")})` : ""}`);
    }
  }
  for (const [key, t] of Object.entries(tally)) {
    console.log(`${file} ${key}: recorded ${t.was}/${t.n}, rescored ${t.now}/${t.n}`);
    for (const line of t.changed) console.log(`  ${line}`);
  }
}
