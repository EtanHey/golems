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

// Skill instruction files (--routing-scan) get the wider rules below; the canon block keeps
// the base rules. Each rule is [name, anchor, extra clause test]; the anchor's line is reported.
// Letters outside escapes and classes match either case, so the verbs stay case-blind while vendor stays exact.
const anyCase = source => source.replace(/\\.|\[[^\]]*\]|[a-z]/g, part => /^[a-z]$/.test(part) ? `[${part}${part.toUpperCase()}]` : part);
// Case matters: "the cursor targets" or "sol" in prose is not a vendor; role ids stay lowercase.
const vendor = /\b(?:Claude|Codex|Cursor|Gemini|Grok|Neon|Antigravity|Opus|Sonnet|Haiku|Fable|Sol|Astra|Terra|Luna|Hydrogen|Argon|Daybreak|CLAUDE|CODEX|CURSOR|GEMINI|GROK|NEON|claude|codex|gemini|agy|cursor(?=\.[a-z]))\b/;
const count = String.raw`(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)`;
const crew = String.raw`(?:workers?|child(?:ren)?|seats?|leads?|lead tracks?|sub-?agents?|reviewers?|slots?|agents?)`;
const skillRules = [
  ["builder or gatherer", /\b(?:builds|builders?|\w+-built|built by|gather(?:s|ers?|ed|ing)?|recons?(?!-))\b/gi, clause => vendor.test(clause)],
  ["role given work", /\b(?:claude|codex|gemini|cursor)\.[a-z]+(?:\.[a-z]+)*\b/g,
    clause => /\b(?:build\w*|plumbing|record(?:er|ers|ing)|tester|readers?|verifiers?|judges?|gather\w*|taste|recon\w*)\b/i.test(clause)],
  ["work sent to a vendor", new RegExp(anyCase(String.raw`\b(?:delegat\w*|rout(?:e|es|ed|ing)|goes|hand(?:s|ed)?|dispatch(?:es|ed)?)\b(?:\s+[\w/'-]+){0,6}?\s+to\s+(?:(?:a|an|the|one|fresh|new|cheap|visible)\s+)*`) + vendor.source, "g"), () => true],
  ["worker cap", new RegExp(String.raw`(?:\b(?:at most|max(?:imum)?|up to|no more than)\s+|≤\s*|<=\s*)${count}\s+(?:[\w.\`-]+\s+){0,3}${crew}\b|\b${count}[- ](?:worker|seat|lead|child|reviewer)[- ]cap\b|\b${count}\s+(?:[\w.\`-]+\s+){0,2}${crew}\s+(?:at once|at a time|in parallel|concurrently)\b`, "gi"), () => true],
  ["pool use", /\b(?:pools?|quotas?|allowance)\b|usage\.json|\b(?:weekly|5-hour|five-hour) (?:window|meter|room)\b/gi, clause => vendor.test(clause)],
  ["effort per vendor", /\bat (?:low|medium|high|xhigh)\b|\b(?:low|medium|high|xhigh|max)[- ](?:effort|reasoning)\b|\beffort[\s:=]+["'`]?(?:low|medium|high|xhigh|max)\b|\bxhigh\b/gi, clause => vendor.test(clause)],
  ["effort per vendor", /\beffort (?:caps?|ladder)\b/gi, clause => vendor.test(clause), "named"],
];
// A pointer sentence may name a topic ("Codex effort caps: /agent-routing ...") but never a
// concrete cap or effort level: only these rules stay on inside it.
const concreteInPointer = new Set(["worker cap", "effort per vendor"]);
// A line that says it is history, or a quote under such a line, records the past, not a live route.
// Evidence and Why lines count only when they open the line ("Evidence (...):", "Why: ...").
const historical = /\b(?:historical|history|superseded|withdrawn)\b|^\s*(?:[-*>]\s*)?\**(?:evidence\b|why:)/i;
const pointer = /\/agent-routing\b|agent-routing\/SKILL\.md/;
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
    return line.replace(/`([^`\n]*)`/g, (span, inner) =>
      /^[A-Za-z0-9][\w.+-]*$/.test(inner) && !inner.includes("_") && !/\.(?:md|json|jsonl|m?js|ts|py|sh|toml|ya?ml|txt)$/i.test(inner) ? ` ${inner} ` : blank(span));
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
  if (skill && !dataPath.test(normalized)) {
    for (const clause of skillClauses(skillText(text))) {
      // A sentence that points at /agent-routing is the legal pointer, not a restatement,
      // unless it also states a concrete cap or effort level.
      const pointing = pointer.test(text.slice(clause.index, clause.index + clause.text.length));
      const actor = vendor.exec(clause.text);
      // A role id such as codex.implement or gemini.gather.text names a role; its own words
      // (implement, gather, verifier) do not say who does a kind of work. Same length keeps offsets.
      const words = clause.text.replace(/\b(claude|codex|gemini|cursor)(\.[a-z]+(?:\.[a-z]+)*)/g,
        (_, name, rest) => name + " ".repeat(rest.length));
      if (!pointing && actor && /\b(?:implement\w*|review\w*)\b/i.test(words)) add(clause.index + actor.index, "builder or reviewer");
      for (const [rule, anchor, also, named] of skillRules) {
        if (pointing && (named || !concreteInPointer.has(rule))) continue;
        const subject = rule === "role given work" ? clause.text : words;
        for (const match of subject.matchAll(anchor)) if (also(words)) add(clause.index + match.index, rule);
      }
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
    if (!row || typeof row.file !== "string" || !/^skills\/.+\.md$/.test(row.file) ||
        row.file.split("/").some(part => part === ".." || part === "." || !part) || row.file.includes("\\") ||
        typeof row.marker !== "string" || !row.marker.trim() || /[\r\n]/.test(row.marker) ||
        row.marker !== row.marker.trim() || typeof row.reason !== "string" || !row.reason.trim() ||
        !["MOVE", "DATA", "FUNCTIONAL", "FALSE POSITIVE"].includes(row.class) ||
        !Number.isSafeInteger(row.count) || row.count < 1 ||
        (row.class === "MOVE" ? row.tag !== "agent-routing-move" : row.tag !== undefined)) {
      throw new Error("routing allowlist requires a skill file, exact line marker, reason, class, positive count and MOVE tag agent-routing-move only");
    }
    const key = JSON.stringify([row.file, row.marker]);
    if (seen.has(key)) throw new Error(`routing allowlist duplicate: ${row.file}: ${row.marker}`);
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
      const row = allowlist.find(row => row.path === filePath && row.marker === marker && row.used < row.count);
      if (row) {
        row.used += 1;
        exemptions.push({ ...hit, class: row.class, reason: row.reason, ...(row.tag ? { tag: row.tag } : {}) });
      } else hits.push(hit);
    }
  }
  // All rows must still exempt the declared number of actual hits. This also catches
  // deleted files, omitted scan paths, and markers that remain but no longer route.
  const stale = allowlist.filter(row => row.used !== row.count).map(row => ({
    file: row.file, marker: row.marker, expected: row.count, matched: row.used,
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
