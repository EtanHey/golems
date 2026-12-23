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

// A protection is pinned where the rule is stated, so a copy surviving elsewhere
// in the file cannot stand in for one that was removed.
const section = (text, heading) => {
  const start = text.indexOf(`\n${heading}`);
  assert.notEqual(start, -1, `missing section ${heading}`);
  const rest = text.slice(start + 1);
  const next = new RegExp(`\\n#{1,${heading.indexOf(" ")}} `);
  const end = rest.slice(heading.length).search(next);
  return end === -1 ? rest : rest.slice(0, heading.length + end);
};
const line = (text, prefix) => {
  const found = text.split("\n").find((l) => l.startsWith(prefix));
  assert.ok(found, `missing line ${prefix}`);
  return found;
};
const callout = () => line(gemini(), "> **Grounding default");
const curatedBullet = () => line(gemini(), "- **Curated, bounded set:**");
const prep = () => section(gemini(), "## Grounding prep");
const contract = () => section(drive(), "## Research grounding folder contract");
const promptGrounding = () => section(template(), "# Grounding");

test("rule 1: each research gets its own bounded folder, agents prepare it, ONLY those docs", () => {
  // One bounded folder per research, prepared by agents.
  const agentsPrepareOneFolder =
    /[Aa]gents prepare ONE folder holding exactly the curated grounding\s+files(?: as `\.txt`,)?\s+with unique\s+names/;
  for (const t of [callout(), curatedBullet(), contract()]) assert.match(t, agentsPrepareOneFolder);
  assert.match(prep(), /prepare ONE folder holding exactly the curated grounding\s+files with unique names/);
  assert.match(contract(), /One folder per research holds only the curated\s+documents that research needs/);
  // Never the owner's job: they attach the prepared set, nothing more.
  assert.match(prep(), /Preparation is the agent's job; do not emit a prompt that\s+asks Etan to collect files\./);
  assert.match(gemini(), /fix the prepared set yourself; the owner never renames anything\./);
  // Only those documents.
  assert.match(curatedBullet(), /The prompt names the exact files and says to use ONLY them\./);
  assert.match(contract(), /The prompt names exactly the manifest's files and says to use ONLY them\./);
  assert.match(promptGrounding(), /Use ONLY the documents named below\s+for project facts\./);
  // research-lifecycle does the preparing, so it states the same rule.
  const preparing = section(lifecycle(), "## CURATED GROUNDING FOLDER");
  assert.match(preparing, agentsPrepareOneFolder);
  assert.match(preparing, /holding only the curated documents the research needs/);
  assert.match(lifecycle(), /researcher text must not ask Etan to collect them\./);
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

test("r2 B1: no path grounds on the shared corpus; all point at the research's own folder", () => {
  assert.doesNotMatch(gemini(), /exact document names from `Brain Drive\/03_RESEARCH\/Active\/<project>\/context\//);
  const prohibition = /Do not use the shared `<project>\/context\/` corpus\./;
  const workflow = section(gemini(), "## Default workflow: Gemini Deep Research");
  assert.match(workflow, prohibition);
  // The prohibition is the only place the skill may name the shared corpus path.
  assert.doesNotMatch(gemini().replace(prohibition, ""), /<project>\/context\//);
  assert.match(
    workflow,
    /curated provenance set in `Brain Drive\/03_RESEARCH\/Active\/<project>\/R\{NN\}-grounding\/`;\s+name the prepared folder/,
  );
  assert.doesNotMatch(template(), /<canonical Drive project folder>/);
  // The researcher gets supplied files, not a folder it cannot browse.
  assert.match(promptGrounding(), /Files supplied with this run; Drive source off\./);
  assert.match(promptGrounding(), /Do not read the shared project corpus\./);
});

test("r2 B2: stop fires on any non-affirmative row, in template and plan-repair sentence", () => {
  for (const t of [template(), gemini()])
    for (const w of ["readable: no", "blank", "missing", "empty", "truncated", "unreadable"])
      assert.ok(t.includes(w), `missing ${w}`);
  assert.match(gemini(), /not an affirmative verified read/);
  assert.match(template(), /Only an affirmative, verified read passes/);
  // Each place that states the stop lists every failing state itself.
  assert.match(
    template(),
    /Any other row \(readable: no, blank, missing, empty, truncated,\s+unreadable\)\s+means that file failed/,
  );
  assert.match(
    gemini(),
    /If any read-check row is not an affirmative verified read \(readable: no, blank, missing, empty, truncated or unreadable\), output only/,
  );
  assert.match(
    line(gemini(), "- **Admission table with a HARD STOP:**"),
    /not an affirmative verified read \(no, blank, missing, empty, truncated, unreadable\) stops the run/,
  );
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
