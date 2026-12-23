#!/usr/bin/env node
import { createHash } from "node:crypto";
import { existsSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const canonicalPath = (candidate) => { try { return realpathSync(candidate); } catch { return path.resolve(candidate); } };
export const CANON_START = "<!-- FLEET_CANON_START -->";
export const CANON_END = "<!-- FLEET_CANON_END -->";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(scriptDir, "../..");
const defaultCanonPath = path.join(repoRoot, "standards", "fleet-canon.md");
const defaultInstalledPath = path.join(homedir(), "Gits", "CLAUDE.md");

function expandHome(input) {
  if (!input || input === "~") return input ? homedir() : input;
  if (input.startsWith("~/")) return path.join(homedir(), input.slice(2));
  return input;
}

function normalizeBlock(block) {
  return `${block.replace(/\r\n/g, "\n").replace(/[ \t]+$/gm, "").trim()}\n`;
}

function sha256(text) {
  return createHash("sha256").update(text).digest("hex");
}

function extractCanonBlockRange(text, options = {}) {
  const { requireEnd = true } = options;
  const start = text.indexOf(CANON_START);
  if (start === -1) {
    const end = text.indexOf(CANON_END);
    if (end !== -1) {
      throw new Error(`canon block ends with ${CANON_END} but is missing ${CANON_START}`);
    }
    return null;
  }

  const end = text.indexOf(CANON_END, start + CANON_START.length);
  if (end === -1) {
    if (!requireEnd) return null;
    throw new Error(`canon block starts with ${CANON_START} but is missing ${CANON_END}`);
  }

  const endPosition = end + CANON_END.length;
  return { start, end: endPosition, block: text.slice(start, endPosition) };
}

export function extractCanonBlock(text) {
  const range = extractCanonBlockRange(text, { requireEnd: true });
  if (range == null) return null;
  return normalizeBlock(range.block);
}

export function extractContractSections(block) {
  const sections = [];
  for (const line of block.split(/\n/)) {
    const match = line.match(/^\s*\d+\.\s+\*\*([^*]+)\*\*/);
    if (match) sections.push(match[1].trim());
  }
  return sections;
}

function readTextIfExists(filePath) {
  if (!existsSync(filePath)) return null;
  return readFileSync(filePath, "utf8");
}

function summarizeBlock(filePath, block) {
  return {
    path: filePath,
    hash: sha256(block),
    sections: extractContractSections(block),
  };
}

function sectionDiff(sourceSections, installedSections) {
  const sourceSet = new Set(sourceSections);
  const installedSet = new Set(installedSections);
  return {
    missingSections: sourceSections.filter((section) => !installedSet.has(section)),
    extraSections: installedSections.filter((section) => !sourceSet.has(section)),
  };
}

function compareCanonDrift(options = {}) {
  const canonPath = path.resolve(expandHome(options.canonPath ?? defaultCanonPath));
  const installedPath = path.resolve(expandHome(options.installedPath ?? defaultInstalledPath));

  const canonText = readTextIfExists(canonPath);
  if (canonText == null) {
    throw new Error(`canon source missing: ${canonPath}`);
  }

  const sourceBlock = extractCanonBlock(canonText);
  if (sourceBlock == null) {
    throw new Error(`canon source missing block markers: ${CANON_START} / ${CANON_END}`);
  }

  const source = summarizeBlock(canonPath, sourceBlock);
  const installedText = readTextIfExists(installedPath);
  const installedBlock = installedText == null ? null : extractCanonBlock(installedText);

  if (installedBlock == null) {
    return {
      status: "not-installed",
      ok: true,
      exitCode: 0,
      source,
      installed: {
        path: installedPath,
        hash: null,
        sections: [],
      },
      drift: {
        hashMismatch: false,
        missingSections: [],
        extraSections: [],
      },
    };
  }

  const installed = summarizeBlock(installedPath, installedBlock);
  const hashMismatch = source.hash !== installed.hash;
  const sectionChanges = sectionDiff(source.sections, installed.sections);
  const hasSectionDrift =
    sectionChanges.missingSections.length > 0 || sectionChanges.extraSections.length > 0;
  const status = hashMismatch || hasSectionDrift ? "drift" : "in-sync";

  return {
    status,
    ok: status === "in-sync",
    exitCode: status === "drift" && options.check ? 1 : 0,
    source,
    installed,
    drift: {
      hashMismatch,
      ...sectionChanges,
    },
  };
}

const routingHome = "routing lives in /agent-routing; models in standards/model-roles.json";

// Skill instruction files (--routing-scan) get the skill rules below; the canon block keeps the
// base rules. A false alarm blocks a PR and a miss costs a review comment, so the skill rules only
// take shapes that are almost never innocent (lead ruling on #1753, round 1):
//   1. a table row or label that pairs a kind of work with a vendor or role id;
//   2. a role id given a job;
//   3. a vendor as the plain present-tense subject of implements/gathers, or starting the clause
//      before builds/reviews plus an object with an article ("Codex builds the fix"), or as the
//      target of assign/send/delegate/route ... to, also across one line break;
//   4. a cap that counts the workers themselves, with the crew noun ending the phrase.
// When in doubt a rule does not fire (lead ruling on #1753, round 2).
// A citation in the same sentence excuses nothing; a line is history only when it opens as history.
// Letters outside escapes and classes match either case, so the verbs stay case-blind while vendor stays exact.
const anyCase = source => source.replace(/\\.|\[[^\]]*\]|[a-z]/g, part => /^[a-z]$/.test(part) ? `[${part}${part.toUpperCase()}]` : part);
// Case matters: "the cursor targets" or "sol" in prose is not a vendor; role ids stay lowercase.
// A name followed by a path or file part (`CLAUDE.md`, `Codex/hooks`) is a file, not a worker.
const vendorName = String.raw`(?:Claude|Codex|Cursor|Gemini|Grok|Neon|Antigravity|Opus|Sonnet|Haiku|Fable|Sol|Astra|Terra|Luna|Daybreak|CLAUDE|CODEX|CURSOR|GEMINI|GROK|NEON)(?![./]\w)`;
const roleId = String.raw`(?:claude|codex|gemini|cursor)\.[a-z]+(?:\.[a-z]+)*`;
const who = String.raw`\b(?:${vendorName}|${roleId})\b`;
const vendor = new RegExp(who);
// Whitespace inside one paragraph: spaces, or one line break.
const gap = String.raw`(?:[ \t]+(?:\n[ \t]*)?|\n[ \t]*)`;
const count = String.raw`(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)`;
const crew = String.raw`(?:workers?|child(?:ren)?|seats?|lead tracks?|leads?|sub-?agents?|reviewers?|panes?|gatherers?|verifiers?|implementers?|builders?)`;
const crewModifier = String.raw`(?:${vendorName}|${roleId}|concurrent|parallel|running|visible|cheap|fresh|brain-worker|worker|verifier|reviewer)`;
// Kinds of work as nouns: a verb such as "verify" or "audit" in a table cell is an instruction, not a role.
const work = String.raw`(?:build|builders?|implementers?|implementation|review|reviewers?|gather|gatherers?|recon|auditors?|judges?|verifiers?)`;
const workLabel = new RegExp(String.raw`^\s*(?:[-*+]|\d+[.)])?\s*\**${anyCase(work)}\**\s*:\**[^\n]*?${who}`);
const workCell = new RegExp(String.raw`\b${anyCase(work)}\b`);
// What "send/assign/delegate/route ... to <vendor>" must carry to be a route: a piece of work.
// Sending a prompt or a file to a product is tool use.
const workObject = String.raw`(?:fix(?:es)?|tasks?|work|QA|chores?|jobs?|PRs?|pull${gap}requests?|reviews?|builds?|implementation|gathers?|recon|slices?|phases?|lanes?|bugs?|issues?|tickets?|it|them|everything)`;
const filler = String.raw`(?:${gap}[\w/'’,-]+){0,3}?`;
const adverb = String.raw`(?:${gap}${anyCase("(?:always|only|also|then|now|still|never)")})?`;
// The start of a clause: a line (after any list, quote, table or bold marker), a sentence end,
// or a clause word such as "then" or "when". A vendor after any other word ("Download Codex
// builds") is a modifier, not a subject.
const clauseStart = String.raw`(?<=(?:^|\n)[ \t]*(?:(?:[-*+>|]|\d+[.)])[ \t]+)?(?:\*\*)?|[.;:!?|][ \t]+(?:\*\*)?|\b${anyCase("(?:then|so|but|while|where|when|once|if)")}${gap})`;
// An object that opens with an article, a quantifier or a possessive.
const determiner = anyCase("(?:the|a|an|this|that|these|those|each|every|all|any|both|its|their|our|your|his|her|my)");
const skillRules = [
  // "implements" and "gathers" are almost never nouns after a vendor; "Codex implements are"
  // still reads as a noun and stays legal.
  ["vendor does work", new RegExp(String.raw`${who}${adverb}${gap}${anyCase("(?:implements|gathers)")}\b(?!${gap}(?:are|were|is|was|have|had|ship(?:ped)?|land(?:ed)?|fail(?:ed)?|of|from|and|or|page|list)\b|[.!?](?:\s|$))`, "g")],
  // "builds" and "reviews" are common nouns after a vendor ("Download Codex builds", "Claude
  // reviews were advisory"), so they count only with the vendor starting the clause and an
  // object with an article or possessive after them: "Codex builds the fix".
  ["vendor does work", new RegExp(String.raw`${clauseStart}${who}${adverb}${gap}${anyCase("(?:builds|reviews)")}${gap}${determiner}\b(?!${gap}${anyCase("same")}\b)${gap}\w`, "g")],
  ["vendor does work", new RegExp(String.raw`\b${anyCase("use")}${gap}${who}${gap}${anyCase("to")}${gap}${anyCase("(?:build|implement|review|gather)")}\b`, "g")],
  ["work sent to a vendor", new RegExp(String.raw`\b${anyCase(String.raw`(?:assign(?:s|ed|ing)?|send(?:s|ing)?|delegat(?:e|es|ed|ing)|rout(?:e|es|ed|ing))`)}\b(?:${filler}${gap}${anyCase(workObject)}\b${filler})?${gap}${anyCase("to")}${gap}(?:${anyCase("(?:a|an|the|one|fresh|new|cheap|visible)")}${gap})*${who}`, "g")],
  // The count must be of the agents themselves: the crew noun ends the phrase (punctuation, an
  // opening parenthesis, a line end, a paragraph end) or is followed by "at once", "at a time",
  // "in parallel", "running", "per <unit>" or "in one message". "two worker retries" and
  // "two worker logs" count something else.
  ["worker cap", new RegExp(String.raw`(?:\b${anyCase("(?:at most|max(?:imum)?|up to|no more than)")}${gap}|≤\s*|<=\s*)${anyCase(count)}${gap}(?:${anyCase(crewModifier)}${gap}){0,2}${anyCase(crew)}\b(?=[ \t]*(?:[.,;:!?()\]|—]|\n[ \t]*\n|\n?[ \t]*$)|${gap}${anyCase(String.raw`(?:(?:run(?:ning)?${gap})?(?:at once|at a time|in parallel)|running|per${gap}\w|in${gap}(?:one|a|each|the same)${gap}(?:message|turn|batch|wave)\b)`)})`, "g")],
];
const roleJob = /\b(?:build\w*|plumbing|record(?:er|ers|ing)|tester|readers?|verifiers?|judges?|gather\w*|taste|recon\w*)\b/i;
// Only a line that opens as history records the past ("Historical ...", "Superseded ...",
// "Evidence (...):", "Why: ..."), and so does a quote under such a line.
const historical = /^\s*(?:[-*>]\s*)?\**(?:historical|history|superseded|withdrawn|evidence|why)\b/i;
// Recorded data (eval results, fixtures, vendored skills) is not a live instruction.
const dataPath = /\/(?:evals|fixtures)\/|\/skills\/vendor\//;

function skillText(text) {
  // Blank out what the wider rules never read: frontmatter, fences, inline code (role ids stay),
  // history lines and quotes under them. Lengths are kept so offsets still map to lines.
  const blank = s => s.replace(/[^\n]/g, " ");
  const lines = text.split("\n");
  let fence = null, quotedHistory = false, front = lines[0] === "---";
  return lines.map((line, index) => {
    if (front) { if (index > 0 && line === "---") front = false; return blank(line); }
    const marker = /^\s*(`{3,}|~{3,})/.exec(line);
    if (fence) { if (marker && marker[1][0] === fence[0] && marker[1].length >= fence.length) fence = null; return blank(line); }
    if (marker) { fence = marker[1]; return blank(line); }
    const quote = /^\s*>/.test(line);
    if (!quote && line.trim()) quotedHistory = historical.test(line); // a blank line keeps the quote's intro
    if (historical.test(line) || (quote && quotedHistory)) return blank(line);
    // A command, path, flag or assignment in backticks is run-time text; a lone word or number
    // (a role id, `4`, `xhigh`) is read as prose so a policy literal cannot hide in backticks.
    // Text in double quotes on one line is somebody's words (a trigger phrase, a log line, a quote),
    // not this skill's instruction.
    return line.replace(/`([^`\n]*)`/g, (span, inner) =>
      /^[A-Za-z0-9][\w.+-]*$/.test(inner) && !inner.includes("_") && !/\.(?:md|json|jsonl|m?js|ts|py|sh|toml|ya?ml|txt)$/i.test(inner) ? ` ${inner} ` : blank(span))
      .replace(/"[^"\n]*"|“[^”\n]*”/g, blank);
  }).join("\n");
}

// Sentences for the wider rules: a block line (table row, heading, list item, quote) or a blank
// line starts a new one; a sentence end needs following space, so `usage.json` stays whole.
function skillClauses(text) {
  const clauses = [];
  let start = 0;
  const lines = text.split("\n");
  let index = 0;
  lines.forEach((line, i) => {
    const next = lines[i + 1];
    const breaks = next === undefined || !next.trim() || !line.trim() || /^\s*(?:\||#|[-*+]\s|\d+[.)]\s|>)/.test(next);
    index += line.length + 1;
    if (breaks) { clauses.push(...splitSentences(text.slice(start, index), start)); start = index; }
  });
  return clauses;
}
function splitSentences(block, base) {
  const out = [];
  let start = 0;
  for (const end of block.matchAll(/[.;!?](?=\s|$)/g)) {
    out.push({ text: block.slice(start, end.index + 1), index: base + start });
    start = end.index + 1;
  }
  if (block.slice(start).trim()) out.push({ text: block.slice(start), index: base + start });
  return out;
}

export function scanRouting(text, filePath, offset = 0, { skill = false } = {}) {
  const normalized = canonicalPath(filePath).replaceAll("\\", "/");
  if (/\/skills\/golem-powers\/agent-routing\//.test(normalized) ||
      /\/standards\/model-roles[^/]*\.json$/.test(normalized)) return [];
  // Recorded data in a skill (eval results, fixtures, vendored skills) is not a live instruction:
  // a model name in a results table or a ballot fixture routes nothing.
  if (skill && dataPath.test(normalized)) return [];
  const hits = new Map();
  const lineOf = index => text.slice(0, index).split("\n").length;
  const add = (index, rule) => {
    const line = lineOf(index) + offset;
    const hit = hits.get(line) ?? { path: filePath, line, message: `${filePath}:${line}: ${routingHome}`, rules: [] };
    if (rule && !hit.rules.includes(rule)) {
      hit.rules.push(rule);
      hit.message = `${filePath}:${line}: restated route (${hit.rules.join(", ")}); ${routingHome}`;
    }
    hits.set(line, hit);
  };
  const models = /\b(?:Opus|Sonnet|Haiku|Fable|Sol|Astra|Luna|Terra|Daybreak)\b|\bgpt-\d|\bclaude-(?:opus|sonnet|haiku|fable)\b|\bBlue\b(?=[^\n.;]*\bmodel\b)|\bmodel\b[^\n.;]*\bBlue\b/gi;
  for (const match of text.matchAll(models)) add(match.index);
  // Semicolons, sentence ends and blank lines bound a clause; line wrapping does not.
  for (const clause of text.matchAll(/[^;.!?\n]+(?:\n(?![ \t]*\n)[^;.!?\n]+)*/g)) {
    const actor = /\b(?:Claude|Codex|Cursor|Gemini|Opus|Daybreak|Blue)\b/i.exec(clause[0]);
    if (actor && /\b(?:implement\w*|review\w*)\b/i.test(clause[0])) {
      add(clause.index + actor.index);
    }
  }
  if (skill) {
    const prose = skillText(text);
    for (const [rule, pattern] of skillRules) for (const match of prose.matchAll(pattern)) add(match.index, rule);
    let index = 0;
    for (const line of prose.split("\n")) {
      if (/^\s*\|/.test(line) && !/^\s*\|[\s|:-]*$/.test(line)) {
        // A table row pairs work and worker when a short cell names a kind of work and another short
        // cell a vendor or role id (`| Build | Codex |`). Long cells are prose: a symptom, a cause, a fix.
        const cells = line.split("|").slice(1, -1);
        const words = cell => cell.replace(/^\s*\d+[.)]/, "").split(/[\s/,]+/).filter(word => /\w/.test(word)).length;
        const workAt = cells.findIndex(cell => words(cell) <= 4 && workCell.test(cell.replace(new RegExp(roleId, "g"), " ")));
        const whoAt = cells.findIndex((cell, at) => at !== workAt && words(cell) <= 6 && vendor.test(cell));
        if (workAt >= 0 && whoAt >= 0) add(index, "work paired with a vendor");
      } else if (workLabel.test(line)) add(index, "work paired with a vendor");
      index += line.length + 1;
    }
    for (const clause of skillClauses(prose)) {
      // A role id such as codex.implement or gemini.gather.text names a role; its own words
      // (implement, gather, verifier) do not give it a job. Same length keeps offsets.
      const words = clause.text.replace(new RegExp(String.raw`\b(claude|codex|gemini|cursor)((?:\.[a-z]+)+)`, "g"),
        (_, name, rest) => name + " ".repeat(rest.length));
      if (!roleJob.test(words)) continue;
      for (const match of clause.text.matchAll(new RegExp(String.raw`\b${roleId}\b`, "g"))) add(clause.index + match.index, "role given work");
    }
  }
  return [...hits.values()].sort((a, b) => a.line - b.line).map(({ rules, ...hit }) => rules.length ? { ...hit, rules } : hit);
}

function routingAllowlist(options) {
  if (!options.routingAllowlistPath) return [];
  const { exclusions } = JSON.parse(readFileSync(path.resolve(expandHome(options.routingAllowlistPath)), "utf8"));
  if (!Array.isArray(exclusions)) throw new Error("routing allowlist requires exclusions array");
  const seen = new Set();
  return exclusions.map((row) => {
    // A row names its line by the exact trimmed text (marker) or by that text's sha256 (digest),
    // so a row never has to republish the line it exempts.
    const marker = row && typeof row.marker === "string" && row.marker.trim() && !/[\r\n]/.test(row.marker) && row.marker === row.marker.trim();
    const digest = row && typeof row.digest === "string" && /^sha256:[0-9a-f]{64}$/.test(row.digest);
    if (!row || typeof row.file !== "string" || !/^skills\/.+\.md$/.test(row.file) ||
        row.file.split("/").some(part => part === ".." || part === "." || !part) || row.file.includes("\\") ||
        marker === digest || ("marker" in row && !marker) || ("digest" in row && !digest) ||
        typeof row.reason !== "string" || !row.reason.trim() ||
        !["MOVE", "DATA", "FUNCTIONAL", "FALSE POSITIVE"].includes(row.class) ||
        !Number.isSafeInteger(row.count) || row.count < 1 ||
        (row.class === "MOVE" ? row.tag !== "agent-routing-move" : row.tag !== undefined)) {
      throw new Error("routing allowlist requires a skill file, exactly one of an exact line marker or a sha256:<hex> digest of it, reason, class, positive count and MOVE tag agent-routing-move only");
    }
    const key = JSON.stringify([row.file, row.marker ?? row.digest]);
    if (seen.has(key)) throw new Error(`routing allowlist duplicate: ${row.file}: ${row.marker ?? row.digest}`);
    seen.add(key);
    return { ...row, path: path.resolve(options.routingRoot ?? repoRoot, row.file), used: 0 };
  });
}

export function lintCanonDrift(options = {}) {
  const result = compareCanonDrift(options);
  const hits = [];
  const exemptions = [];
  const allowlist = routingAllowlist(options);
  if (options.check) {
    for (const filePath of [result.source.path, result.installed.path]) {
      const text = readTextIfExists(filePath);
      if (text == null) continue;
      const range = extractCanonBlockRange(text);
      if (range) hits.push(...scanRouting(range.block, filePath, text.slice(0, range.start).split("\n").length - 1));
    }
  }
  const files = new Set((options.routingScan ?? []).map(input => path.resolve(expandHome(input))));
  for (const filePath of files) {
    const text = readFileSync(filePath, "utf8");
    const lines = text.split("\n");
    for (const hit of scanRouting(text, filePath, 0, { skill: true })) {
      const marker = lines[hit.line - 1].trim();
      const digest = `sha256:${sha256(marker)}`;
      const row = allowlist.find(row => row.path === filePath && (row.marker === marker || row.digest === digest) && row.used < row.count);
      if (row) {
        row.used += 1;
        exemptions.push({ ...hit, class: row.class, reason: row.reason, ...(row.tag ? { tag: row.tag } : {}) });
      } else hits.push(hit);
    }
  }
  // All rows must still exempt the declared number of actual hits. This also catches
  // deleted files, omitted scan paths, and markers that remain but no longer route.
  const stale = allowlist.filter(row => row.used !== row.count).map(row => ({
    file: row.file, ...(row.marker ? { marker: row.marker } : { digest: row.digest }), expected: row.count, matched: row.used,
    message: `${row.file}: stale routing allowlist marker (expected ${row.count}, matched ${row.used})`,
  }));
  result.routing = { hits, count: hits.length, exemptions, stale };
  if (hits.length || stale.length) Object.assign(result, { status: "routing-drift", ok: false, exitCode: 1 });
  return result;
}

function installCanonDrift(options = {}) {
  const canonPath = path.resolve(expandHome(options.canonPath ?? defaultCanonPath));
  const installedPath = path.resolve(expandHome(options.installedPath ?? defaultInstalledPath));

  const canonText = readTextIfExists(canonPath);
  if (canonText == null) {
    throw new Error(`canon source missing: ${canonPath}`);
  }
  const sourceRange = extractCanonBlockRange(canonText);
  if (sourceRange == null) {
    throw new Error(`canon source missing block markers: ${CANON_START} / ${CANON_END}`);
  }
  const sourceBlock = sourceRange.block;

  const installedText = readTextIfExists(installedPath);
  if (installedText == null) {
    throw new Error(`installed file missing: ${installedPath}`);
  }
  const installedRange = extractCanonBlockRange(installedText);
  if (installedRange == null) {
    throw new Error(`installed file missing canon block markers: ${CANON_START} / ${CANON_END}`);
  }

  const nextInstalledText =
    `${installedText.slice(0, installedRange.start)}${sourceBlock}${installedText.slice(installedRange.end)}`;

  if (nextInstalledText !== installedText) {
    writeFileSync(installedPath, nextInstalledText);
  }

  const result = lintCanonDrift({ canonPath, installedPath, check: true });
  if (result.status !== "in-sync") {
    throw new Error(`installed block not in-sync after --install: ${installedPath}`);
  }
  return result;
}

function readOption(args, index) {
  const arg = args[index];
  const equals = arg.indexOf("=");
  if (equals !== -1) {
    return { value: arg.slice(equals + 1), consumed: 1 };
  }
  const value = args[index + 1];
  if (!value || value.startsWith("--")) {
    throw new Error(`${arg} requires a value`);
  }
  return { value, consumed: 2 };
}

function parseArgs(args) {
  const options = { check: false };
  for (let i = 0; i < args.length;) {
    const arg = args[i];
    if (arg === "--check") {
      options.check = true;
      i += 1;
      continue;
    }
    if (arg === "--canon" || arg.startsWith("--canon=")) {
      const parsed = readOption(args, i);
      options.canonPath = parsed.value;
      i += parsed.consumed;
      continue;
    }
    if (arg === "--installed" || arg.startsWith("--installed=")) {
      const parsed = readOption(args, i);
      options.installedPath = parsed.value;
      i += parsed.consumed;
      continue;
    }
    if (arg === "--routing-scan" || arg.startsWith("--routing-scan=")) {
      const parsed = readOption(args, i);
      (options.routingScan ??= []).push(parsed.value);
      i += parsed.consumed;
      continue;
    }
    if (arg === "--routing-allowlist" || arg.startsWith("--routing-allowlist=")) {
      const parsed = readOption(args, i);
      options.routingAllowlistPath = parsed.value;
      i += parsed.consumed;
      continue;
    }
    if (arg === "--install") {
      options.install = true;
      i += 1;
      continue;
    }
    throw new Error(`unknown argument: ${arg}`);
  }
  return options;
}

function main() {
  try {
    const options = parseArgs(process.argv.slice(2));
    const result = options.install
      ? installCanonDrift(options)
      : lintCanonDrift(options);
    console.log(JSON.stringify(result, null, 2));
    process.exitCode = result.exitCode;
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    console.error(`canon-drift-lint: ${message}`);
    process.exitCode = 1;
  }
}

if (process.argv[1] && canonicalPath(process.argv[1]) === canonicalPath(fileURLToPath(import.meta.url))) {
  main();
}
