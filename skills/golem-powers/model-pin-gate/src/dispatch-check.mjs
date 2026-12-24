// dispatch-check: rules about one T3 delegate_task call that its input can prove.
//
// Refused: elevated service, a Codex target with no service tier, and a brief
// that is not on this Mac. Noted, never refused: no report line, no seat prefix.
// Decisions use structured fields. The only text parsed is the path after a
// sentence-initial "Read and follow"; anything unclear is allowed.
// Contract: ../SKILL.md § Dispatch check.

import { closeSync, constants, fstatSync, openSync, readSync, statSync } from "node:fs";

export const DELEGATE_TOOL = /^mcp__t3[-_]code__delegate_task$/;
const MAX_BRIEF_BYTES = 256 * 1024;
const CODEX = /^codex(?:[-_].*)?$/;
const SEAT_PREFIX = /^[A-Za-z][A-Za-z0-9_]*-[A-Za-z0-9]/;
const FOLLOW = new RegExp(
  "(?:^[ \\t]*(?:(?:[-*+]|\\d+[.)])[ \\t]+)?|[.!?][ \\t]+)" + // line, list item or sentence start
  "(?:Read|First,? read) and follow[ \\t]+" +
  "(?:([`\"'])(/[^`\"'\\n]+\\.md)\\1|(/[^\\s`\"']+?\\.md))" + // a quoted path whole, else one word
  // The sentence must end right here: a full stop, or a line end the next line
  // does not continue. "<path>, if it exists" is unclear.
  "(?=\\.(?:\\s|$)|[ \\t\\r]*$(?!\\r?\\n[ \\t]*[a-z(]))",
  "gm",
);
const PLACEHOLDER = /[<>{}$*?\\|]|\.\.\./;
// Only ever turns a refusal into an allow: the worker may make the file first.
const MAKES_A_FILE = /\b(?:creat|writ|wrote|sav(?:e|ing)|generat)/i;

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

// T3 also accepts the whole target as JSON text, and options as [{id, value}].
function targetOf(input) {
  const target = typeof input.target === "string" ? JSON.parse(input.target) : input.target;
  return isObject(target) ? target : {};
}

function optionEntries(options) {
  if (Array.isArray(options)) return options.filter(isObject).map(({ id, value }) => [id, value]);
  return isObject(options) ? Object.entries(options) : [];
}

// [{ path, mustExist }]. mustExist: named once, and nothing before it tells the
// worker to make a file.
export function followedBriefs(task) {
  const text = task.split(/```|~~~/, 1)[0]; // a fenced block may be an example
  const briefs = [];
  for (const match of text.matchAll(FOLLOW)) {
    const path = match[2] ?? match[3];
    if (PLACEHOLDER.test(path) || briefs.some((brief) => brief.path === path)) continue;
    const once = task.split(path).length === 2;
    briefs.push({ path, mustExist: once && !MAKES_A_FILE.test(text.slice(0, match.index)) });
  }
  return briefs;
}

// Only a definite "no such file" counts; a permission or other error does not.
function isMissing(path) {
  try {
    statSync(path);
    return false;
  } catch (err) {
    return err?.code === "ENOENT" || err?.code === "ENOTDIR";
  }
}

// The brief's text, or null when it cannot be read whole.
function readBrief(path) {
  let fd;
  try {
    fd = openSync(path, constants.O_RDONLY | constants.O_NONBLOCK);
    const st = fstatSync(fd);
    if (!st.isFile() || st.size > MAX_BRIEF_BYTES) return null;
    const buf = Buffer.alloc(st.size);
    return buf.subarray(0, readSync(fd, buf, 0, st.size, 0)).toString("utf8");
  } catch {
    return null;
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

function saysWhereToReport(text) {
  return text.split("\n").some((line) => /\breport/i.test(line) && /\bto\b|\//i.test(line));
}

// { refusals: [...], notes: [...] }. Throws on input it cannot read; the hook
// then allows the call with a note.
export function checkDispatch(payload) {
  const result = { refusals: [], notes: [] };
  if (!DELEGATE_TOOL.test(payload?.tool_name ?? "") || !isObject(payload.tool_input)) return result;
  const input = payload.tool_input;
  const target = targetOf(input);
  const entries = optionEntries(target.options);
  const codex = target.driverKind === "codex" || CODEX.test(target.providerInstanceId ?? "");
  const tiers = entries.filter(([id, value]) => id === "serviceTier" && value != null).map(([, value]) => value);

  if (tiers.some((tier) => tier !== "default")) {
    result.refusals.push(codex
      ? 'target.options.serviceTier asks for elevated service. Pass target.options.serviceTier: "default".'
      : "target.options.serviceTier asks for elevated service. Remove target.options.serviceTier: only Codex models take it, as \"default\".");
  } else if (codex && tiers.length === 0) {
    result.refusals.push(
      'target.options.serviceTier is missing for a Codex child, which inherits no tier from a Claude parent. Pass target.options.serviceTier: "default".',
    );
  }
  if (entries.some(([id, value]) => id === "fastMode" && value === true)) {
    result.refusals.push(codex
      ? 'target.options.fastMode asks for elevated service. Remove target.options.fastMode and pass target.options.serviceTier: "default".'
      : "target.options.fastMode asks for elevated service. Pass target.options.fastMode: false, or remove it when the model does not list fastMode.");
  }

  const task = typeof input.task === "string" ? input.task : "";
  const local = target.environmentId == null;
  const briefs = followedBriefs(task);
  if (local) {
    for (const { path } of briefs.filter((brief) => brief.mustExist && isMissing(brief.path))) {
      result.refusals.push(
        `task names a brief that does not exist on this Mac: ${path}. Write that file first or correct the path in task; for a brief on the other Mac, pass its id as target.environmentId.`,
      );
    }
  }

  if (!SEAT_PREFIX.test(typeof input.title === "string" ? input.title.trim() : "")) {
    result.notes.push("title has no seat prefix (such as skillcreator-w93)");
  }
  if (!saysWhereToReport(task)) {
    // Any .md file this check does not read may hold the report line, so it stays quiet.
    const texts = local ? briefs.map(({ path }) => readBrief(path)) : [];
    const rest = local ? briefs.reduce((text, { path }) => text.replaceAll(path, ""), task) : task;
    if (!texts.includes(null) && !/\.md\b/.test(rest) && !texts.some(saysWhereToReport)) {
      result.notes.push("neither the task nor its brief says where to report");
    }
  }
  return result;
}
