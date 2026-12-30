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

// Prose wraps, so compare with whitespace folded to single spaces.
const flat = (text) => text.replace(/\s+/g, " ");

// Today's rule: agents prepare one curated folder; the owner attaches its files with the
// Drive source off. A connected Drive cannot list a folder, so the folder is the record only.
// The rule is restated in several places; each is checked on its own so one stale copy fails.
const place = (text, start) => {
  const i = text.indexOf(start);
  assert.ok(i >= 0, `missing place: ${start}`);
  // A place ends at a blank line, a heading, or the next list item.
  const end = text.slice(i + 1).search(/\n(\n|#|- |\s*\d+\. )/);
  return flat(text.slice(i, end < 0 ? text.length : i + 1 + end));
};
const ATTACH_DRIVE_OFF = /\battach\w*\b[^.]*?\bDrive (source )?off\b/i;
const places = () => [
  ["gemini-research", gemini(), "> **Grounding default:"],
  ["gemini-research", gemini(), "1. Right after loading this skill"],
  ["gemini-research", gemini(), "3. Project-grounded:"],
  ["gemini-research", gemini(), "- **Curated, bounded set:**"],
  ["gemini-research", gemini(), "Keep the curated provenance set"],
  ["gemini-research", gemini(), "Run `prompt-preflight.mjs --emit` above", /owner attaches the named prepared set/],
  ["gemini-research", gemini(), "- Assuming a connected Drive source"],
  ["drive-filing", drive(), "One folder per research holds"],
  ["research-lifecycle", lifecycle(), "Research context files live at", /receives prepared files directly[^.]*Drive source off/],
  ["research-lifecycle", lifecycle(), "Prepare a bounded Drive folder"],
  ["research-lifecycle", lifecycle(), "Before emitting any Gemini research prompt"],
];

test("rule 1: agents prepare one curated folder, the owner attaches it with Drive off, ONLY those docs", () => {
  for (const [name, text] of [["gemini-research", gemini()], ["drive-filing", drive()], ["research-lifecycle", lifecycle()]])
    assert.match(flat(text), /Agents prepare ONE folder holding exactly the curated grounding files/, name);
  for (const [name, text, start, rule = ATTACH_DRIVE_OFF] of places())
    assert.match(place(text, start), rule, `${name}: ${start}`);
  const g = flat(gemini());
  assert.match(g, /not a Deep Research access route/);
  assert.match(g, /use ONLY them/);
  assert.match(g, /do not emit a prompt that asks \w+ to collect files/);
});

// The retired rule: the researcher grounds by reading a folder through Drive. Only the
// agent-only Drive route note may describe a Drive read; sentences saying Drive can NOT do it pass.
function retiredRead(sentence) {
  const action = /\b(reads?|lists?|browses?|pulls?|opens?)\b[^.]*\b(through|via|from)\b[^.]*\bDrive\b/i;
  let researcher = false;
  for (const clause of sentence.split(/[;:,]|\b(?:and|but|while|so)\b/i)) {
    const verb = clause.search(action);
    const before = (verb < 0 ? clause : clause.slice(0, verb)).trim();
    // A bare verb after a conjunction shares the preceding subject.
    if (before) researcher = /\b(Gemini|researcher|Deep Research|the run)\b/i.test(before);
    if (researcher && verb >= 0 && !/\b(cannot|not|never|no|nothing|without)\b/i.test(clause)) return true;
  }
  return false;
}

test("retired: no skill grounds by having the researcher read a folder through Drive", () => {
  const withoutNote = gemini().replace(/### Drive route[\s\S]*?(?=\n## )/, "");
  for (const [name, text] of [["gemini-research", withoutNote], ["drive-filing", drive()], ["research-lifecycle", lifecycle()]])
    for (const sentence of flat(text).split(/(?<=[.!?])\s+/))
      if (retiredRead(sentence)) assert.fail(`${name}: ${sentence} Name the reader and state any denial in the same clause as the Drive read.`);
});

test("a negative in another clause leaves a positive folder read visible", () => {
  assert.ok(retiredRead("The researcher reads the folder through Drive and no upload is needed."));
  assert.ok(retiredRead("No upload is needed, so the researcher opens the folder via Drive."));
  assert.ok(retiredRead("The researcher cannot list files but reads the folder from Drive."));
  assert.equal(retiredRead("The researcher cannot read the folder through Drive."), false);
  assert.equal(retiredRead("The researcher never opens the folder via Drive."), false);
});

test("clause boundaries separate denials and changes of reader", () => {
  for (const clause of ["is not able to read a folder", "does not itself read a folder",
    "never directly opens a folder", "reads no folder", "pulls nothing", "works without a need to read files"])
    assert.equal(retiredRead(`The researcher ${clause} from Drive.`), false, clause);
  for (const join of [";", ":", ",", " and", " but", " while", " so"]) {
    assert.equal(retiredRead(`Deep Research cannot browse folders${join} the owner opens the folder from Drive.`), false);
    assert.ok(retiredRead(`The researcher reads the folder through Drive${join} no upload is needed.`));
  }
});

test("one hand-off: the owner gets a single attach block, the Drive route stays agent-only", () => {
  const g = gemini();
  const blocks = [...g.matchAll(/```text\n([\s\S]*?)```/g)]
    .map((m) => m[1])
    .filter((b) => /Drive source (ON|OFF)/i.test(b));
  assert.equal(blocks.length, 1, "exactly one owner hand-off block");
  assert.match(blocks[0], /Turn the Drive source OFF/);
  assert.match(blocks[0], /Attach the <N> files above FIRST/);
  assert.match(g, /Never offer the owner a second route/);
  assert.match(g, /^### Drive route — agent-only note, never offered to the owner$/m);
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
  assert.match(gemini(), /`Brain Drive\/03_RESEARCH\/Active\/<project>\/R\{NN\}-grounding\/`/);
  assert.match(gemini(), /Do not use the shared `<project>\/context\/` corpus/);
  // The researcher sees only attached files, so the template names them, not a Drive folder.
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
