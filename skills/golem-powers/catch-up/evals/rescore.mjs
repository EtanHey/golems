#!/usr/bin/env node
// Rescore committed rows (summarize.mjs output) with the current score.mjs and cases.json, without
// a model call. Each row's recorded Skill loads and final reply rebuild the record the scorer reads.
// Used to show what each review round's new checks do to earlier runs, whose scores of record stay put.
//   node rescore.mjs <rows.json>...
//   node rescore.mjs --compare <old-score.mjs> <rows.json>...
// --compare also scores every row with another scorer (e.g. `git show <sha>:.../score.mjs` saved to
// a file) and lists each row where the recorded, compared and current verdicts are not all equal.
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

import { scoreCase } from "./score.mjs";

const args = process.argv.slice(2);
let compare = null;
let compareName = "";
if (args[0] === "--compare") {
  compareName = args[1];
  compare = (await import(pathToFileURL(resolve(compareName)).href)).scoreCase;
  args.splice(0, 2);
}

const suite = JSON.parse(await readFile(new URL("./cases.json", import.meta.url), "utf8"));
const failedChecks = (s) => Object.entries(s.checks).filter(([, v]) => !v).map(([k]) => k);
for (const file of args) {
  const rows = JSON.parse(await readFile(file, "utf8"));
  const tally = {};
  for (const r of rows) {
    const c = suite.cases.find((x) => x.id === r.case);
    const tool_events = r.loads.flatMap((skill, i) => [
      { type: "tool_use", id: `s${i}`, name: "Skill", input: { skill } },
      { type: "tool_result", tool_use_id: `s${i}`, is_error: false },
    ]);
    const record = { tool_events, result: r.result };
    const now = scoreCase(c, record);
    const old = compare ? compare(c, record) : null;
    const key = `${r.arm}@${r.ref.slice(0, 9)}`;
    const t = (tally[key] ??= { was: 0, cmp: 0, now: 0, n: 0, changed: [] });
    t.was += r.pass ? 1 : 0; t.now += now.pass ? 1 : 0; t.n += 1;
    if (old) t.cmp += old.pass ? 1 : 0;
    // Per-check flips against the compared scorer (a check it lacks counts as passing there).
    const flips = old ? Object.keys({ ...old.checks, ...now.checks })
      .filter((k) => (old.checks[k] ?? true) !== (now.checks[k] ?? true))
      .map((k) => `${k} ${old.checks[k] ?? "absent"}->${now.checks[k] ?? "absent"}`) : [];
    if (flips.length) t.changed.push(`${r.case} rep${r.rep}: check flips vs compared: ${flips.join(", ")}`);
    const differs = now.pass !== r.pass || (old && old.pass !== now.pass);
    if (differs) {
      const failed = failedChecks(now);
      const mid = old ? ` / compared ${old.pass}` : "";
      t.changed.push(`${r.case} rep${r.rep}: recorded ${r.pass}${mid} -> now ${now.pass}${failed.length ? ` (now failing: ${failed.join(", ")})` : ""}`);
    }
  }
  for (const [key, t] of Object.entries(tally)) {
    const mid = compare ? `, ${compareName} ${t.cmp}/${t.n}` : "";
    console.log(`${file} ${key}: recorded ${t.was}/${t.n}${mid}, rescored ${t.now}/${t.n}`);
    for (const line of t.changed) console.log(`  ${line}`);
  }
}
