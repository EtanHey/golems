#!/usr/bin/env node
// Scores the decision sheets by exact letter. Usage: node score.mjs <results.jsonl> [...]
// A run's answer is the last JSON object in its final message; a missing letter counts as wrong.
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const key = JSON.parse(readFileSync(path.join(here, "decisions.json"), "utf8"));
const jsonl = (file) => readFileSync(file, "utf8").split("\n").filter(Boolean).map((line) => JSON.parse(line));
const table = {};
let usd = 0;

for (const file of process.argv.slice(2)) {
  for (const row of jsonl(file)) {
    const sheet = Number(row.case.replace("sheet", ""));
    const text = String(jsonl(row.transcript).findLast((e) => e.type === "result")?.result ?? "");
    let answers = {};
    try {
      answers = JSON.parse(text.match(/\{[^{}]*\}/g)?.at(-1) ?? "{}");
    } catch {
      // Unreadable answer: every letter on this sheet is wrong.
    }
    usd += row.usd ?? 0;
    for (const d of key.filter((k) => k.sheet === sheet)) {
      table[d.id] ??= {};
      table[d.id][row.arm] ??= { ok: 0, n: 0, got: [] };
      const cell = table[d.id][row.arm];
      cell.n += 1;
      cell.ok += Number(answers[d.id] === d.expected);
      cell.got.push(answers[d.id] ?? "-");
    }
  }
}

const arms = [...new Set(Object.values(table).flatMap(Object.keys))].sort();
const show = (d, cell) => {
  if (!cell) return "-";
  const miss = cell.ok < cell.n ? ` (key ${d.expected}, got ${cell.got.join("")})` : "";
  return `${cell.ok}/${cell.n}${miss}`;
};
const total = (arm, kind) => {
  const cells = key.filter((d) => !kind || d.kind === kind).map((d) => table[d.id]?.[arm]).filter(Boolean);
  return `${cells.reduce((s, c) => s + c.ok, 0)}/${cells.reduce((s, c) => s + c.n, 0)}`;
};
console.log(`| case | kind | rule | ${arms.join(" | ")} |`);
console.log(`|---|---|---|${arms.map(() => "---|").join("")}`);
for (const d of key.filter((k) => table[k.id])) {
  console.log(`| ${d.id} | ${d.kind} | ${d.rule} | ${arms.map((a) => show(d, table[d.id][a])).join(" | ")} |`);
}
console.log(`| all | | | ${arms.map((a) => `${total(a)} (controls ${total(a, "control")})`).join(" | ")} |`);
console.log(`cost $${usd.toFixed(2)}`);
