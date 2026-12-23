import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

// w91: curated grounding folder, Drive contract, hard admission stop, provenance.
// GROUNDING_ROOT lets the same rows run against master's text (RED proof).
const here = path.dirname(fileURLToPath(import.meta.url));
const root = process.env.GROUNDING_ROOT ?? path.join(here, "..", "..");
const read = (...p) =>
  readFileSync(path.join(root, "skills", "golem-powers", ...p), "utf8");
const gemini = () => read("gemini-research", "SKILL.md");
const template = () => read("gemini-research", "references", "prompt-template.md");
const drive = () => read("drive-filing", "SKILL.md");
const lifecycle = () => read("research-lifecycle", "SKILL.md");

// Since 2026-11-14 the prepared files reach Gemini as attachments, not through the Drive folder:
// Deep Research can only search Drive by title. Agents still prepare the set; the owner attaches it.
test("rule 1: agents prepare one bounded folder per research, the owner attaches it, ONLY those docs", () => {
  const g = gemini();
  assert.match(g, /agents prepare ONE folder holding exactly the curated grounding files/);
  assert.match(g, /Preparation is the agent's job; do not emit a prompt that asks Etan to collect files/);
  assert.match(g, /The owner attaches the prepared set when starting the run with Drive source off/);
  assert.match(g, /use ONLY them/);
  assert.match(template(), /Use ONLY the documents named below/);
});

test("rule 2: drive-filing owns the folder contract; both skills point at it", () => {
  const d = drive();
  for (const t of ["## Research grounding folder contract", "R{NN}-grounding", "00-GROUNDING-MANIFEST.md", "After harvest"])
    assert.ok(d.includes(t), `drive-filing missing ${t}`);
  assert.match(gemini(), /\/drive-filing.*Research grounding folder contract/);
  assert.match(lifecycle(), /\/drive-filing.*Research grounding folder contract/);
});

test("rule 3: admission table with a hard stop, plus the plan-repair sentence", () => {
  const t = template();
  assert.match(t, /readable \(yes\/no\)/);
  assert.match(t, /output only this table and a MISSING FILES\s+list, and stop/);
  assert.match(gemini(), /output only the read-check table and a MISSING FILES list, and stop/);
});

test("r2 B1: no path grounds on the shared corpus; the research's own folder is the record, attached files the route", () => {
  const g = gemini();
  assert.doesNotMatch(g, /exact document names from `Brain Drive\/03_RESEARCH\/Active\/<project>\/context\//);
  assert.match(g, /curated provenance set in `Brain Drive\/03_RESEARCH\/Active\/<project>\/R\{NN\}-grounding\/`/);
  assert.match(g, /Do not use the shared `<project>\/context\/` corpus/);
  assert.match(g, /not a Deep Research access route/);
  const t = template();
  assert.doesNotMatch(t, /<canonical Drive project folder>/);
  assert.match(t, /Files supplied with this run; Drive source off/);
  assert.match(t, /Do not read the shared project corpus/);
});

test("r2 B2: stop fires on any non-affirmative row, in template and plan-repair sentence", () => {
  for (const t of [template(), gemini()])
    for (const w of ["readable: no", "blank", "missing", "empty", "truncated", "unreadable"])
      assert.ok(t.includes(w), `missing ${w}`);
  assert.match(gemini(), /not an affirmative verified read/);
  assert.match(template(), /Only an affirmative, verified read passes/);
});

test("r2 a: admission table is scoped to project-grounded runs", () => {
  assert.match(template(), /project-grounded runs only/);
  assert.match(gemini(), /web-only research keeps its own/);
});

test("r2 b/c: after-harvest is a choice; manifest keyed by file id plus revision id", () => {
  assert.match(drive(), /Keep it as that record, or consolidate/);
  assert.doesNotMatch(drive(), /Never leave a grounding folder in `Active\/`/);
  assert.match(drive(), /drive_file_id \| revision_id/);
  assert.match(drive(), /`title\|drive_file_id\|revision_id`/);
});

test("rule 4: harvest record carries model, settings, prompt hash, manifest hash", () => {
  const g = gemini();
  assert.match(g, /model, the settings/);
  assert.match(g, /prompt sha256/);
  assert.match(g, /manifest_sha256/);
  assert.match(lifecycle(), /model, settings, prompt hash and manifest hash/);
});
