// Sums recorded runs into one results document. No model calls.
//   node summarize.mjs <runsDir>      runsDir/<case>-r<n>/{pr-loop.without.json,pr-loop.with.json}
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const spec = JSON.parse(readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), "cases.json"), "utf8"));
const runs = process.argv[2];
if (!runs) throw new Error("usage: node summarize.mjs <runsDir>");
const legs = { main: "pr-loop.without.json", checklist: "pr-loop.with.json" };

const out = { schema: "ui-checklist-results/v1", model: null, effort: null, reps: spec.reps, arms: {} };
for (const [arm, file] of Object.entries(legs)) {
  const row = { skill_sha256: null, planted_found: 0, planted_total: 0, false_alarms: 0, false_alarm_checks: 0,
    ten_rows_filled: 0, runs: 0, reviewer_usd: 0, judge_usd: 0, cases: {}, missing: [] };
  for (const c of spec.cases) {
    for (let rep = 1; rep <= spec.reps; rep += 1) {
      const at = path.join(runs, `${c.id}-r${rep}`, file);
      if (!existsSync(at)) { row.missing.push(`${c.id}-r${rep}`); continue; }
      const leg = JSON.parse(readFileSync(at, "utf8"));
      if (leg.is_error || leg.startup_audit?.verdict !== "PASS" || leg.read_fence?.status !== "passed") {
        row.missing.push(`${c.id}-r${rep} (invalid)`); continue;
      }
      row.runs += 1;
      row.reviewer_usd += leg.total_cost_usd;
      row.skill_sha256 = leg.skill_source.sha256;
      out.model = leg.provenance[0].model_effective;
      out.effort = leg.provenance[0].effort_effective;
      const answered = new Set([...leg.result.matchAll(/^\|\s*(\d+)\s*\|\s*[^|\s][^|]*\|/gm)].map((m) => Number(m[1])));
      if ([1, 2, 3, 4, 5, 6, 7, 8, 9, 10].every((n) => answered.has(n))) row.ten_rows_filled += 1;
      for (const a of c.assertions) {
        const judged = leg.semantic_judgments?.[a.id];
        if (!judged) { row.missing.push(`${c.id}-r${rep} ${a.id} unjudged`); continue; }
        for (const used of Object.values(judged.usage.modelUsage)) row.judge_usd += used.costUSD;
        const cell = (row.cases[`${c.id}/${a.id}`] ??= { yes: 0, n: 0 });
        cell.n += 1;
        cell.yes += judged.verdict ? 1 : 0;
        if (a.false_alarm) { row.false_alarm_checks += 1; row.false_alarms += judged.verdict ? 1 : 0; }
        else if (a.id.startsWith("P")) { row.planted_total += 1; row.planted_found += judged.verdict ? 1 : 0; }
      }
    }
  }
  row.reviewer_usd = Number(row.reviewer_usd.toFixed(4));
  row.judge_usd = Number(row.judge_usd.toFixed(4));
  out.arms[arm] = row;
}
console.log(JSON.stringify(out, null, 1));
