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

function compareCanonDrift(options, texts) {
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
  const installedText = installedPath === canonPath ? canonText : readTextIfExists(installedPath);
  texts.set(canonPath, canonText);
  texts.set(installedPath, installedText);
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

// Skill files also fail on an exact role id or model id from standards/model-roles.json
// (owner ruling, 23 Dec 2026: routing lives only in /agent-routing). Both lists are read from
// that file, so nothing is typed twice. An exact token cannot be mistaken for prose; prose about
// who does what is the reviewer's to judge (pr-loop review checklist), not a regex's.
const modelRolesPath = path.join(repoRoot, "standards", "model-roles.json");
export const EXACT_RULES = ["role id", "model id"];
let exactTokens;
function exactTokenPatterns() {
  if (!exactTokens) {
    const { roles } = JSON.parse(readFileSync(modelRolesPath, "utf8"));
    const escape = token => token.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    // Longest first, and not part of a longer id or word: `claude.judgment` but not `claude.judgment.x`.
    const pattern = tokens => new RegExp(String.raw`(?<![\w.-])(?:${[...new Set(tokens)].sort((a, b) => b.length - a.length).map(escape).join("|")})(?![\w-]|\.\w)`, "g");
    const models = Object.values(roles).map(role => role?.model).filter(model => typeof model === "string" && model.trim());
    exactTokens = [["role id", pattern(Object.keys(roles))], ["model id", pattern(models)]];
  }
  return exactTokens;
}
// Recorded data in a skill (eval results, fixtures, vendored skills) is not a live instruction.
const dataPath = /\/(?:evals|fixtures)\/|\/skills\/vendor\//;

export function scanRouting(text, filePath, offset = 0, { skill = false, routingRoot = repoRoot } = {}) {
  const normalized = canonicalPath(filePath).replaceAll("\\", "/");
  if (/\/skills\/golem-powers\/agent-routing\//.test(normalized) ||
      /\/standards\/model-roles[^/]*\.json$/.test(normalized)) return [];
  // Checkout ancestors are not skill data. Standalone scans can also name
  // a skills tree outside this checkout.
  if (skill) {
    const root = routingRoot.replaceAll("\\", "/");
    const start = normalized.startsWith(root + "/skills/") ? root.length : normalized.lastIndexOf("/skills/");
    if (start >= 0 && dataPath.test(normalized.slice(start))) return [];
  }
  const hits = new Map();
  const add = (index, rule) => {
    const line = text.slice(0, index).split("\n").length + offset;
    const hit = hits.get(line) ?? { path: filePath, line, message: `${filePath}:${line}: ${routingHome}`, rules: [] };
    if (rule && !hit.rules.includes(rule)) hit.rules.push(rule);
    hit.base ||= !rule;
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
  if (skill) for (const [rule, pattern] of exactTokenPatterns()) for (const match of text.matchAll(pattern)) add(match.index, rule);
  // A hit from the exact rule names it (and says when the base rules hit the same line); a hit
  // from the base rules alone looks as it always has.
  return [...hits.values()].sort((a, b) => a.line - b.line).map(({ rules, base, ...hit }) => rules.length
    ? { ...hit, message: `${hit.path}:${hit.line}: exact ${rules.join(" and ")}; ${routingHome}`, rules, ...(base ? { base } : {}) }
    : hit);
}

function routingAllowlist(options) {
  if (!options.routingAllowlistPath) return [];
  const { exclusions } = JSON.parse(readFileSync(path.resolve(expandHome(options.routingAllowlistPath)), "utf8"));
  if (!Array.isArray(exclusions)) throw new Error("routing allowlist requires exclusions array");
  const seen = new Set();
  return exclusions.map((row) => {
    // A line row names its line by the exact trimmed text (marker) or by that text's sha256
    // (digest), so a row never has to republish the line it exempts. A file row (scope "file")
    // exempts every exact role id or model id in a file that needs them to do its job, such as
    // one that resolves a model with the script; it never exempts a base-rule hit.
    const fileRow = row?.scope === "file";
    const marker = row && typeof row.marker === "string" && row.marker.trim() && !/[\r\n]/.test(row.marker) && row.marker === row.marker.trim();
    const digest = row && typeof row.digest === "string" && /^sha256:[0-9a-f]{64}$/.test(row.digest);
    if (!row || typeof row.file !== "string" || !/^skills\/.+\.md$/.test(row.file) ||
        row.file.split("/").some(part => part === ".." || part === "." || !part) || row.file.includes("\\") ||
        ("scope" in row && !fileRow) ||
        (fileRow ? "marker" in row || "digest" in row || "count" in row
          : marker === digest || ("marker" in row && !marker) || ("digest" in row && !digest) ||
            !Number.isSafeInteger(row.count) || row.count < 1) ||
        typeof row.reason !== "string" || !row.reason.trim() ||
        !["MOVE", "DATA", "FUNCTIONAL", "FALSE POSITIVE"].includes(row.class) ||
        (row.class === "MOVE" ? row.tag !== "agent-routing-move" : row.tag !== undefined)) {
      throw new Error("routing allowlist requires a skill file, a reason, a class, a MOVE tag agent-routing-move only, and either scope \"file\" alone or exactly one of an exact line marker or a sha256:<hex> digest of it with a positive count");
    }
    const key = JSON.stringify([row.file, fileRow ? "scope:file" : row.marker ?? row.digest]);
    if (seen.has(key)) throw new Error(`routing allowlist duplicate: ${row.file}: ${fileRow ? "scope file" : row.marker ?? row.digest}`);
    seen.add(key);
    return { ...row, path: path.resolve(options.routingRoot ?? repoRoot, row.file), used: 0 };
  });
}

export function lintCanonDrift(options = {}) {
  const texts = new Map();
  const result = compareCanonDrift(options, texts);
  const hits = [];
  const exemptions = [];
  const allowlist = routingAllowlist(options);
  if (options.check) {
    for (const [filePath, text] of texts) {
      if (text == null) continue;
      const range = extractCanonBlockRange(text);
      if (range) hits.push(...scanRouting(range.block, filePath, text.slice(0, range.start).split("\n").length - 1));
    }
  }
  const files = new Set((options.routingScan ?? []).map(input => path.resolve(expandHome(input))));
  const routingRoot = canonicalPath(options.routingRoot ?? repoRoot);
  for (const filePath of files) {
    const text = texts.get(filePath) ?? readFileSync(filePath, "utf8");
    const lines = text.split("\n");
    for (const hit of scanRouting(text, filePath, 0, { skill: true, routingRoot })) {
      const marker = lines[hit.line - 1].trim();
      const digest = `sha256:${sha256(marker)}`;
      const exactOnly = hit.rules && !hit.base;
      const row = allowlist.find(row => row.path === filePath && row.scope !== "file" && (row.marker === marker || row.digest === digest) && row.used < row.count) ??
        (exactOnly ? allowlist.find(row => row.path === filePath && row.scope === "file") : undefined);
      if (row) {
        row.used += 1;
        exemptions.push({ ...hit, class: row.class, reason: row.reason, ...(row.tag ? { tag: row.tag } : {}) });
      } else hits.push(hit);
    }
  }
  // Every line row must still exempt the declared number of actual hits, and every file row at
  // least one. This also catches deleted files, omitted scan paths, and lines that no longer hit.
  const stale = allowlist.filter(row => row.scope === "file" ? row.used === 0 : row.used !== row.count).map(row => ({
    file: row.file, ...(row.scope === "file" ? { scope: "file" } : row.marker ? { marker: row.marker } : { digest: row.digest }),
    ...(row.scope === "file" ? {} : { expected: row.count }), matched: row.used,
    message: row.scope === "file"
      ? `${row.file}: stale routing allowlist file row (no exact role id or model id left)`
      : `${row.file}: stale routing allowlist marker (expected ${row.count}, matched ${row.used})`,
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
