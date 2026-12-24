// dispatch-check: rules about one T3 delegate_task call that its input can prove.
//
// Refused: elevated service, a Codex target with no service tier, and a brief
// that is not on this Mac, and a speed or defect brief with no Step 0 or Equal
// output line. Noted, never refused: no report line, no seat prefix, an
// implementation brief with no Kind line. Decisions use structured fields, the
// path after the task's first "Read and follow", and those labelled lines;
// anything unclear is allowed.
// Contract: ../SKILL.md § Dispatch check.

import { closeSync, constants, fstatSync, openSync, readSync, statSync } from "node:fs";

export const DELEGATE_TOOL = /^mcp__t3[-_]code__delegate_task$/;
const MAX_BRIEF_BYTES = 256 * 1024;
const CODEX = /^codex(?:[-_].*)?$/;
const SEAT_PREFIX = /^[A-Za-z][A-Za-z0-9_]*-[A-Za-z0-9]/;
const FOLLOW = /\bread and follow[ \t]+/i;
// What stands before it on its line: nothing, a list mark, or a finished sentence.
const STARTS_LINE = /^[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?(?:Read|First,? read)$/;
const STARTS_SENTENCE = /[.!?][ \t]+(?:Read|First,? read)$/;
// A quoted path whole, else one word, and then the text must end for certain: a
// full stop, a blank line or the end of the task. A next line may go on with
// "ONLY if it exists".
const PATH_THEN_END =
  /(?:([`"'])(\/[^`"'\n]+\.md)\1|(\/[^\s`"']+?\.md))(?=\.(?:\s|$)|[ \t\r]*(?:$|\n[ \t\r]*(?:\n|$)))/y;
// Words up to a full stop, a blank line or the end, with nothing that could
// name a file: "the checklist.", not "the plan in /a/b.md" or "brief.md".
const PLAIN_WORDS = /^[^\n/\\.<>{}$`"']*(?:\.(?=\s|$)|\n[ \t\r]*(?:\n|$)|$)/;
const UNCLEAR_PATH = /[<>{}$*?\\|,]|\.\.\./; // a placeholder, or a list of paths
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

// The brief named by the task's first "Read and follow", or null when unclear.
// Only the first is looked at, so the work never outgrows the text's length.
// mustExist: named once, and nothing before it tells the worker to make a file.
export function followedBrief(task) {
  const phrase = FOLLOW.exec(task);
  if (!phrase) return null;
  const before = task.slice(0, phrase.index);
  if (/```|~~~/.test(before)) return null; // a fenced block may be an example
  const line = task.slice(before.lastIndexOf("\n") + 1, phrase.index + "read".length);
  if (!STARTS_LINE.test(line) && !STARTS_SENTENCE.test(line)) return null;
  PATH_THEN_END.lastIndex = phrase.index + phrase[0].length;
  const match = PATH_THEN_END.exec(task);
  const path = match?.[2] ?? match?.[3];
  if (!path || UNCLEAR_PATH.test(path)) return null;
  const once = task.indexOf(path) === task.lastIndexOf(path);
  return { path, mustExist: once && !MAKES_A_FILE.test(before) };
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

// Lines are read by hand, one pass each, so no run of spaces or marks is scanned twice.
const LABELS = ["kind", "step 0", "equal output"];
const KINDS = new Set(["speed", "defect", "other"]);
const PLACEHOLDER = /^(?:<[^>]*>|tbd|todo|\.\.\.|…)[.!]*$/i;
const REAL_TEXT = /[\p{L}\p{N}]/u;
const ASKS_FOR = {
  "step 0": "Step 0: (what the worker measures or reproduces on the unmodified code before the first edit)",
  "equal output": "Equal output: (how the worker shows that what should not change did not)",
};

const isBlank = (c) => c === " " || c === "\t";
const isMark = (c) => isBlank(c) || c === "*" || c === "_" || c === "`";

function skipBlanks(line, at) {
  while (at < line.length && isBlank(line[at])) at += 1;
  return at;
}

// Where the text after a list mark (-, *, +, 1. or 1)) and its blank starts, or `at`.
function afterListMark(line, at) {
  let end = at;
  if ("-*+".includes(line[end] ?? "x")) end += 1;
  else {
    while (end < line.length && line[end] >= "0" && line[end] <= "9") end += 1;
    if (end === at || (line[end] !== "." && line[end] !== ")")) return at;
    end += 1;
  }
  return end < line.length && isBlank(line[end]) ? skipBlanks(line, end) : at;
}

// The run of ``` or ~~~ at `at`, as { char, length, rest }, or null.
function fenceAt(line, at) {
  const char = line[at];
  if (char !== "`" && char !== "~") return null;
  let end = at;
  while (line[end] === char) end += 1;
  return end - at >= 3 ? { char, length: end - at, rest: line.slice(end) } : null;
}

// Spaces, bold and code marks off both ends, one pass each.
function stripMarks(value) {
  let start = 0;
  let end = value.length;
  while (start < end && isMark(value[start])) start += 1;
  while (end > start && isMark(value[end - 1])) end -= 1;
  return value.slice(start, end);
}

// [label, value] when the line, from `at`, is `Label:`, `**Label:**` or
// `**Label**:` (or with __), else null.
function labelled(line, at) {
  const bold = line.startsWith("**", at) || line.startsWith("__", at) ? line.slice(at, at + 2) : "";
  at += bold.length;
  const label = LABELS.find((name) => line.slice(at, at + name.length).toLowerCase() === name);
  if (!label) return null;
  at = skipBlanks(line, at + label.length);
  if (bold && line.startsWith(bold, at)) at = skipBlanks(line, at + bold.length);
  if (line[at] !== ":") return null;
  at += 1;
  if (bold && line.startsWith(bold, skipBlanks(line, at))) at = skipBlanks(line, at) + bold.length;
  return [label, line.slice(at)];
}

// { kind, "step 0", "equal output" } from the lines of each text. A label counts
// only at the very start of a line, after at most one list mark, and outside a
// code fence. An indented line never counts, so a fence inside a list needs no
// tracking: its text is indented, and an unindented line ends the list. Two valid
// kinds: speed or defect beats other. A Step 0 or Equal output line counts once
// one of them has real text.
function measureLines(texts) {
  const found = { kind: null, "step 0": false, "equal output": false };
  for (const text of texts) {
    let fence = null;
    let inList = false;
    for (const line of text.replace(/^\uFEFF/, "").split(/\r\n|\r|\n/)) {
      const indent = skipBlanks(line, 0);
      // A fence mark stands at most three columns in; a tab is four.
      const near = indent <= 3 && !line.slice(0, indent).includes("\t");
      if (fence) {
        // Closes only on the same mark, at least as long, with nothing after it.
        const close = near ? fenceAt(line, indent) : null;
        if (close && close.char === fence.char && close.length >= fence.length && skipBlanks(close.rest, 0) === close.rest.length) fence = null;
        continue;
      }
      if (indent === line.length) continue;
      const start = near ? afterListMark(line, indent) : indent;
      if (start !== indent) inList = true;
      else if (indent === 0) inList = false;
      const open = near && !inList ? fenceAt(line, indent) : null;
      if (open && !(open.char === "`" && open.rest.includes("`"))) {
        fence = open;
        continue;
      }
      const match = indent === 0 ? labelled(line, start) : null;
      if (!match) continue;
      const [label, raw] = match;
      if (label === "kind") {
        let value = stripMarks(raw);
        if (value.endsWith(".")) value = stripMarks(value.slice(0, -1));
        const kind = value.toLowerCase();
        if (KINDS.has(kind) && (found.kind === null || found.kind === "other")) found.kind = kind;
      } else {
        const bare = stripMarks(raw);
        if (REAL_TEXT.test(bare) && !PLACEHOLDER.test(bare)) found[label] = true;
      }
    }
  }
  return found;
}

// True when "Read and follow" may name a file this hook could not settle.
function mayNameAFile(task) {
  const phrase = FOLLOW.exec(task);
  if (!phrase) return false;
  const rest = task.slice(phrase.index + phrase[0].length);
  return FOLLOW.test(rest) || !PLAIN_WORDS.test(rest);
}

// A speed or defect brief asks for its measurement first and for the check that
// the output stays the same. Lines from the task and a brief read here count
// together; when a named brief can't be read, only a task that states its kind
// is judged. A review is never asked.
function checkMeasureFirst(input, task, brief, briefText, result) {
  if (input.role === "review") return;
  const readAll = briefText != null || !mayNameAFile(task);
  const found = measureLines(briefText != null ? [task, briefText] : [task]);
  if (found.kind === "speed" || found.kind === "defect") {
    const missing = ["step 0", "equal output"].filter((label) => !found[label]);
    if (!missing.length) return;
    const where = briefText != null ? `the brief ${brief.path}` : "the task";
    const hint = readAll ? "" : " (its brief can't be read here, so put them in the task)";
    result.refusals.push(
      `${where} says Kind: ${found.kind} but has no ${missing.map((l) => ASKS_FOR[l]).join(" and no ")}, or only a placeholder. Add ${missing.length === 2 ? "these lines, each at the start of a line," : "it at the start of a line"} to ${where}${hint}.`,
    );
  } else if (found.kind === null && readAll && input.role === "implementation") {
    result.notes.push("neither the task nor its brief has a Kind: line (speed, defect or other); a speed or defect brief also carries Step 0: and Equal output:");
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
  const brief = target.environmentId == null ? followedBrief(task) : null; // the other Mac's files are not here
  if (brief?.mustExist && isMissing(brief.path)) {
    result.refusals.push(
      `task names a brief that does not exist on this Mac: ${brief.path}. Write that file first or correct the path in task; for a brief on the other Mac, pass its id as target.environmentId.`,
    );
  }

  if (!SEAT_PREFIX.test(typeof input.title === "string" ? input.title.trim() : "")) {
    result.notes.push("title has no seat prefix (such as skillcreator-w93)");
  }
  let briefText; // read at most once
  const readOnce = () => (briefText === undefined ? (briefText = brief ? readBrief(brief.path) : null) : briefText);
  if (!saysWhereToReport(task)) {
    // Any .md file this check does not read may hold the report line, so it stays quiet.
    const text = brief ? readOnce() : "";
    const rest = brief ? task.replaceAll(brief.path, "") : task;
    if (text !== null && !/\.md\b/.test(rest) && !saysWhereToReport(text)) {
      result.notes.push("neither the task nor its brief says where to report");
    }
  }
  // An error in this rule never hides a refusal or note above.
  try {
    if (typeof input.task === "string") checkMeasureFirst(input, task, brief, readOnce(), result);
  } catch {}
  return result;
}
