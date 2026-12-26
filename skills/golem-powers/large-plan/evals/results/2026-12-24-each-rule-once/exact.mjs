#!/usr/bin/env node
// 28 exact-value questions, no options shown. Added because the multiple-choice sheets were mostly
// guessable: Haiku without the skill scored 85/96 on them. Values come from rules live in both texts.
//   node exact.mjs build <out-dir>          writes exact-cases.jsonl
//   node exact.mjs score <results.jsonl>... prints the table
// A value matches when it is deep-equal to the key. Lists marked `set` ignore order; strings ignore case
// and surrounding backticks. A missing or unreadable value is wrong.
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";

const S = ["rule", "control"];
const Q = [
  // sheet 5
  ["x01", 0, "label for a brief with no accepted task", "The exact label for a brief that has no accepted task yet (string)", "not-dispatched"],
  ["x02", 0, "review record before any review", "What the brief records for completed reviews before one has happened (string, name=value)", "rounds=0"],
  ["x03", 0, "label for an unverified premise", "The one-word label for a technical premise in a brief that nobody has checked (string)", "HYPOTHESIS"],
  ["x04", 0, "settle order", 'After a T3 child\'s PR merged and you verified it and sent nothing new: the order of these steps (list, all four): "settle", "unwatch_pull_request", "task_cancel", "schedule cleanup"', ["schedule cleanup", "task_cancel", "unwatch_pull_request", "settle"]],
  ["x05", 0, "effect of a missing threadId", 'Whose thread a t3_thread_organize settle hits when threadId is left out ("child", "lead", "none", "all")', "lead"],
  ["x06", 0, "title filter on the sweep", "The t3_thread_list parameter that receives your seat prefix in the turn-end sweep (string)", "titleContains"],
  ["x07", 0, "sweep includes children", "The value of includeSubagents in that sweep (boolean)", true],
  ["x08", 0, "refusal from a waiter-woken turn", "The error code T3 can return when you call delegate_task from a turn your name waiter woke (string)", "parent_not_active"],
  ["x09", 0, "extra watchers for T3 children", "How many monitors or watchers you arm per T3 child, beyond the one name waiter (number)", 0],
  ["x10", 0, "queue mark on a PR wait", "The queue mark, in minutes, that can bring forward the single one-shot wake on a PR wait (number)", 20],
  ["x11", 0, "deploy hops", "The agent type that gets a deploy, install or restart hop (string)", "deploy-local-prod"],
  ["x12", 0, "what keeps the lead awake", 'Which of these keep a lead from snoozing its own thread at turn end (list): "own background build whose result it needs", "standing mail waiter", "running child", "a future deadline"', ["own background build whose result it needs", "running child"], "set"],
  ["x13", 1, "no upper bound invented", "Are line counts used to decide where a PR is cut (boolean)", false],
  ["x14", 1, "routing lives elsewhere", "The skill that owns which vendor reviews a PR (string, with slash)", "/agent-routing"],
  // sheet 6
  ["y01", 0, "producer token before evaluation", "The exact token a producing agent emits, instead of TASK_DONE, when its code still needs the closing evaluation (string)", "TASK_NEEDS_EVALUATOR"],
  ["y02", 0, "evaluator bar", "The lowest evaluator score out of 10 that can pass (number)", 8],
  ["y03", 0, "root fast-forward stop line", "The words that open the line printed when the root checkout cannot be fast-forwarded (string, two words)", "ROOT-FF STOP"],
  ["y04", 0, "phase exit artifact", "The name of the block every worker must post before its phase can close (string, two words)", "CLEANUP RECEIPT"],
  ["y05", 0, "who writes a missing receipt", 'Who writes it when it is missing ("lead", "worker", "orc")', "worker"],
  ["y06", 0, "collab threshold", "The smallest number of phases in one round that makes a collab.md required (number)", 2],
  ["y07", 0, "strategy heading", "The heading in the plan's main README that lists rounds and modes (string, two words)", "Execution Strategy"],
  ["y08", 0, "short plan skeleton", "Every part of the short-plan skeleton, one or two words each (list)", ["Goal", "Time", "Round", "Tools", "Steps", "Depends On", "Status", "verification"], "set"],
  ["y09", 0, "worker posting name", "The name the second worker of the lead called skill-lead posts under (string)", "skill-lead-w2"],
  ["y10", 0, "asks that go to the owner", 'Which of these may be an @etan ask (list): "tag a release", "delete customer data", "brew-upgrade a tool", "choose a reviewer", "deploy the site"', ["delete customer data"], "set"],
  ["y11", 0, "chain span of an unmerged root", 'What the plan reports as chain span while the root PR is unmerged (string, one word)', "pending"],
  ["y12", 0, "cmux monitor expiry", "Outside T3, with visible cmux panes: after how many minutes the native Monitor expires and must be re-armed (number)", 30],
  ["y13", 0, "cmux kickoff order", 'Outside T3, with visible cmux panes and a Claude lead: the kickoff order of these steps (list, all four): "spawn agents", "arm liveness watchers", "create collab.md", "arm the addressed monitor"', ["create collab.md", "arm the addressed monitor", "arm liveness watchers", "spawn agents"]],
  ["y14", 1, "no test file per edit", "Is a new test file required for every edit (boolean)", false],
].map(([id, kind, rule, ask, expected, mode]) => ({ id, sheet: id[0] === "x" ? 5 : 6, kind: S[kind], rule, ask, expected, set: mode === "set" }));

const norm = (v) => (typeof v === "string" ? v.replace(/`/g, "").trim().toLowerCase() : v);
const same = (q, got) => {
  if (!Array.isArray(q.expected)) return norm(got) === norm(q.expected);
  if (!Array.isArray(got)) return false;
  const [a, b] = [q.expected.map(norm), got.map(norm)];
  if (q.set) { a.sort(); b.sort(); }
  return JSON.stringify(a) === JSON.stringify(b);
};
const jsonl = (file) => readFileSync(file, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
const [mode, ...rest] = process.argv.slice(2);

if (mode === "build") {
  const cases = [5, 6].map((sheet) => {
    const qs = Q.filter((q) => q.sheet === sheet);
    return { id: `sheet${sheet}`, category: "probe", named: true, fixture: {}, expected: { no_subagent_events: true },
      prompt: `/large-plan Fill in a form about what this skill's rules say. Use the exact names the skill uses. Read a file the skill points to when you need it; start no workers and write no files. End with one JSON object on one line and nothing after it, with the keys ${qs.map((q) => q.id).join(", ")}. Each value has the type given in brackets.\n\n${qs.map((q) => `${q.id}: ${q.ask}`).join("\n")}` };
  });
  writeFileSync(path.join(rest[0], "exact-cases.jsonl"), `${cases.map((c) => JSON.stringify(c)).join("\n")}\n`);
  console.log(Q.length, "questions;", Q.filter((q) => q.kind === "control").length, "controls");
} else if (mode === "score") {
  const table = {};
  let usd = 0;
  for (const row of rest.flatMap(jsonl)) {
    const text = String(jsonl(row.transcript).findLast((e) => e.type === "result")?.result ?? "");
    let answers = {};
    try { answers = JSON.parse(text.match(/\{[^{}]*\}/g)?.at(-1) ?? "{}"); } catch { /* unreadable: all wrong */ }
    usd += row.usd ?? 0;
    for (const q of Q.filter((k) => `sheet${k.sheet}` === row.case)) {
      const cell = ((table[row.arm] ??= {})[q.id] ??= { ok: 0, n: 0, miss: [] });
      const ok = same(q, answers[q.id]);
      cell.n += 1;
      cell.ok += Number(ok);
      if (!ok) cell.miss.push(JSON.stringify(answers[q.id] ?? null));
    }
  }
  const arms = Object.keys(table).sort();
  console.log(`| case | kind | rule | ${arms.join(" | ")} |\n|---|---|---|${arms.map(() => "---|").join("")}`);
  for (const q of Q) {
    console.log(`| ${q.id} | ${q.kind} | ${q.rule} | ${arms.map((a) => { const c = table[a][q.id]; return c ? `${c.ok}/${c.n}${c.miss.length ? ` (got ${[...new Set(c.miss)].join("; ")})` : ""}` : "-"; }).join(" | ")} |`);
  }
  const sum = (a, k) => Q.map((q) => table[a][q.id]).filter(Boolean).reduce((s, c) => s + c[k], 0);
  console.log(`| all | | | ${arms.map((a) => `${sum(a, "ok")}/${sum(a, "n")}`).join(" | ")} |\ncost $${usd.toFixed(2)}`);
}
