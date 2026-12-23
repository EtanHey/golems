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

// Prose wraps, so compare sentences with line breaks folded to spaces.
const flat = (text) => text.replace(/\s+/g, " ");
const lineWith = (text, start) => {
  const line = text.split("\n").find((l) => l.startsWith(start));
  assert.ok(line, `missing line: ${start}`);
  return line;
};

// The folder is the record; attaching its files is how Deep Research reads them. The skill's
// measured Drive-connected runs read none, so "Gemini pulls the folder itself" is retired.
test("rule 1: agents prepare one curated folder, the owner attaches it with Drive off, ONLY those docs", () => {
  for (const [name, text] of [["gemini-research", gemini()], ["drive-filing", drive()], ["research-lifecycle", lifecycle()]]) {
    assert.match(flat(text), /Agents prepare ONE folder holding exactly the curated grounding files/, name);
    assert.match(flat(text), /owner attaches them when he starts the run with Drive source off/, name);
  }
  const rule = lineWith(gemini(), "- **Curated, bounded set:**");
  assert.match(rule, /agents prepare ONE folder holding exactly the curated grounding files/);
  assert.match(rule, /owner attaches the prepared set when starting the run with Drive source off/);
  assert.match(rule, /not a Deep Research access route/);
  assert.match(rule, /names the exact files and says to use ONLY them/);
  assert.match(gemini(), /do not emit a prompt that asks Etan to collect files/);
});

test("one hand-off: the owner gets a single attach block, Drive stays an agent-only note", () => {
  const g = gemini();
  const blocks = [...g.matchAll(/```text\n([\s\S]*?)```/g)]
    .map((m) => m[1])
    .filter((b) => /Drive source (ON|OFF)/i.test(b));
  assert.equal(blocks.length, 1, "exactly one owner hand-off block");
  assert.match(blocks[0], /^Prepared folder: .*\nFiles to attach \(<N>\): /);
  assert.match(blocks[0], /Turn the Drive source OFF/);
  assert.match(g, /Never offer the owner a second route/);
  assert.match(g, /^### Drive route — agent-only note, never offered to the owner$/m);
  assert.match(flat(lifecycle()), /the ONE hand-off the owner gets \(its Drive route is an agent-only note/);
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
  assert.match(gemini(), /curated provenance set in `Brain Drive\/03_RESEARCH\/Active\/<project>\/R\{NN\}-grounding\/`/);
  assert.match(gemini(), /Do not use the shared `<project>\/context\/` corpus/);
  // The researcher only sees attached files, so the template names them, not a Drive folder.
  const t = flat(template());
  assert.doesNotMatch(t, /<canonical Drive project folder>|via the connected Drive workspace/);
  assert.match(t, /Files supplied with this run; Drive source off\. Use ONLY the documents named below/);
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
