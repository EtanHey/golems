import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

// w91: curated grounding folder, Drive contract, hard admission stop, provenance.
// GROUNDING_ROOT lets the same rows run against master's text (RED proof).
const here = path.dirname(fileURLToPath(import.meta.url));
const root = process.env.GROUNDING_ROOT ?? path.join(here, "..", "..");

// Markdown as one line per block (paragraph, list item, callout, heading), so a
// line wrap changes nothing and a match cannot run on into another block.
const oneLinePerBlock = (markdown) => {
  const blocks = [];
  let open = false;
  for (const raw of markdown.split("\n")) {
    const text = raw.replace(/^>\s?/, "").trim();
    if (!text) {
      open = false;
      continue;
    }
    const closed = /^#|^\|.*\|$|^```/.test(text);
    if (open && !closed && !/^(?:[-*+]|\d+\.)\s/.test(text)) blocks[blocks.length - 1] += ` ${text}`;
    else blocks.push(text);
    open = !closed;
  }
  return blocks.map((b) => b.replace(/\s+/g, " ")).join("\n");
};
const read = (...p) =>
  oneLinePerBlock(readFileSync(path.join(root, "skills", "golem-powers", ...p), "utf8"));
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
// The instruction must be there in full: whole sentences, starting where a block
// or an earlier sentence ends, so a changed subject, verb or negation fails.
const states = (text, instruction) => {
  const found = text.split("\n").some((block) => {
    for (let i = block.indexOf(instruction); i !== -1; i = block.indexOf(instruction, i + 1))
      if (i === 0 || /[.!?]["'`*)]* $/.test(block.slice(0, i))) return true;
    return false;
  });
  assert.ok(found, `instruction missing or changed: ${instruction}`);
};
const prep = () => section(gemini(), "## Grounding prep");
const curation = () => section(gemini(), "## Curated grounding set");
const contract = () => section(drive(), "## Research grounding folder contract");
const preparing = () => section(lifecycle(), "## CURATED GROUNDING FOLDER");
const preflight = () => section(lifecycle(), "## GEMINI RESEARCH PROMPT PREFLIGHT");
const promptGrounding = () => section(template(), "# Grounding");

// The researcher gets supplied files, not a folder it cannot browse.
const SUPPLIED_ONLY =
  "Files supplied with this run; Drive source off. Use ONLY the documents named below for project facts. Do not read the shared project corpus.";

test("rule 1: each research gets its own bounded folder, agents prepare it, ONLY those docs", () => {
  states(
    line(gemini(), "**Grounding default"),
    "**Grounding default: attach `.txt` files, Drive source off, ONE hand-off.** Agents prepare ONE folder holding exactly the curated grounding files as `.txt`, with unique names. The owner gets ONE hand-off block (below) naming that folder and the files; the owner attaches them when he starts the run with Drive source off.",
  );

  states(
    prep(),
    "- **Project-grounded** (the default): a `/research-lifecycle` preparation receipt is back, naming ONE prepared folder and exactly the curated grounding files in it, with unique names.",
  );
  states(
    prep(),
    '1. Right after loading this skill, dispatch ONE sub-agent. Do not search Drive, grep or draft the prompt yourself first. Its brief says: "Run `/research-lifecycle` preparation for <project>: verify local context, refresh the Drive grounding corpus for provenance, prepare ONE folder holding exactly the curated grounding files with unique names, and return that folder, the exact file names to attach with Drive off, and the lifecycle receipt."',
  );
  states(
    prep(),
    "3. Project-grounded: emit the ONE owner hand-off block below, filled in, and nothing else for the owner to choose between; the owner attaches the files when he starts the run with Drive source off. Draft the prompt from the receipt's exact file names.",
  );
  states(prep(), "Preparation is the agent's job; do not emit a prompt that asks Etan to collect files.");
  states(
    prep(),
    "The author converts or copies each grounding file to `.txt` in the prepared folder (`R01-01-<name>.md` → `R01-01-<name>.txt`, same content).",
  );

  states(
    gemini(),
    "4. Still NO-GO: the owner stops and tells you. You investigate (file sizes, names, content) and fix the prepared set yourself; the owner never renames anything.",
  );
  states(
    curation(),
    "- **Curated, bounded set:** agents prepare ONE folder holding exactly the curated grounding files with unique names, name that folder and the files to attach in the hand-off, and keep a provenance copy. The owner attaches the prepared set when starting the run with Drive source off (`/drive-filing` § Research grounding folder contract). The folder organizes the record; it is not a Deep Research access route. The prompt names the exact files and says to use ONLY them.",
  );
  states(
    gemini(),
    "`--attached <prepared folder>` (attach route) also fails unless the folder's files (hidden files and `00-GROUNDING-MANIFEST.md` excluded) are exactly the documents the `# Grounding` list names, so a renamed file can't leave the prompt or key naming the old one.",
  );
  states(
    gemini(),
    "Keep file collection in agent preparation; the owner attaches the named prepared set when starting the run.",
  );
  states(
    gemini(),
    "Prepare one folder and name its files in the hand-off; the owner attaches that set with Drive off by default.",
  );

  states(
    contract(),
    "One folder per research holds only the curated documents that research needs as a provenance record. Agents prepare ONE folder holding exactly the curated grounding files with unique names. The hand-off names that folder and the files to attach; the owner attaches them when he starts the run with Drive source off by default.",
  );
  states(
    contract(),
    "- **Where:** `Brain Drive/03_RESEARCH/Active/<topic>/R{NN}-grounding/` (via `${BRAIN_DRIVE_RESEARCH_ACTIVE_FOLDER_ID}`), beside that research's prompt and results.",
  );
  states(contract(), "The prompt names exactly the manifest's files and says to use ONLY them.");

  // research-lifecycle does the preparing, so it states the same rule.
  states(
    preparing(),
    "Prepare a bounded Drive folder `R{NN}-grounding/` holding only the curated documents the research needs, with a manifest (what and why, sha256, `manifest_sha256`); contract in `/drive-filing` § Research grounding folder contract. Agents prepare ONE folder holding exactly the curated grounding files as `.txt`, with unique names; the owner attaches them when he starts the run with Drive source off.",
  );
  states(
    preflight(),
    "Agents prepare one folder with exactly the curated files and unique names; the hand-off is `/gemini-research`'s owner hand-off block; researcher text must not ask Etan to collect them.",
  );
  states(
    preflight(),
    "For the attach route, emit with `prompt-preflight.mjs --emit --attached <prepared folder>`, which fails unless the folder holds exactly the files the `# Grounding` block names.",
  );

  states(promptGrounding(), SUPPLIED_ONLY);
  states(
    promptGrounding(),
    "If a named document is inaccessible, say so and leave project-specific conclusions unknown; do not substitute similarly named docs.",
  );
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
  const prohibition = "Do not use the shared `<project>/context/` corpus.";
  states(
    section(gemini(), "## Default workflow: Gemini Deep Research"),
    "Keep the curated provenance set in `Brain Drive/03_RESEARCH/Active/<project>/R{NN}-grounding/`; name the prepared folder and its exact file names in the hand-off so the owner attaches that set when starting the run with Drive off. " +
      prohibition,
  );
  // The prohibition is the only place the skill may name the shared corpus path.
  assert.doesNotMatch(gemini().replace(prohibition, ""), /<project>\/context\//);
  assert.doesNotMatch(template(), /<canonical Drive project folder>/);
  states(promptGrounding(), SUPPLIED_ONLY);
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
