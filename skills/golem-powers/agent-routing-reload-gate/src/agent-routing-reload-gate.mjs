// agent-routing-reload-gate: a T3 dispatch (delegate_task, t3_thread_launch,
// create_threads) is allowed only when /agent-routing was loaded in the current
// context: once per session, and again after every compaction.
//
// Why: after a compaction a lead dispatched a child with no agent-routing load,
// and the brief broke routing law (orc, 19 Dec). Skill wording alone misses after
// compaction; a hook does not.
//
// The file at transcript_path (Claude Code JSONL) is streamed from its end:
//   - a Skill tool_use with skill "agent-routing" (or "<plugin>:agent-routing")
//     whose tool_result succeeded, or a typed /agent-routing command envelope at
//     the start of a user message, before any compact boundary -> ALLOW;
//     a Skill call whose result is an error (refused, unknown skill) is no load;
//   - a compact boundary reached first -> DENY, unless the load sits in that
//     boundary's preserved segment (messages the compaction kept verbatim);
//   - the start of the file reached with no load (never compacted) -> DENY.
//
// Whose context: the main thread counts only its own lines (sidechains are other
// agents). A payload with agent_id is a sub-agent: Claude Code 2.1.353 hands it the
// PARENT's transcript_path, so its own file (<session>/subagents/agent-<id>.jsonl)
// is read instead, or, failing that, only the parent-file lines tagged with its
// agentId. If neither holds any of its lines, the gate cannot tell and fails open.
//
// This is a reminder gate, not a safety gate. A missing, unreadable or non-regular
// transcript, a malformed payload, a hit on the byte or time cap, or ambiguous
// evidence (an unreadable or over-cap candidate row, a load with no result yet)
// fails OPEN with a ledger reason; nothing is decided silently.
//
// A T3 captain has no Skill tool and no file tools, so it can never load the skill.
// The gate takes a thread for a possible captain when both variables of CAPTAIN_ENV
// equal the string "false". That is a sign, not proof of identity: a lead whose owner
// turned both off reads the same. Either way the only thing it opens is delegate_task, and only when
// CAPTAIN_LINE stands in the dispatched task, so the rules travel with the work. A
// captain that reaches the hook without both variables is denied as before.
//
// evaluate() returns { verdict, reason, scope, detail }:
//   SKIP      - not a dispatch tool; the hook prints {}.
//   ALLOW     - a load was found in the current context, or a possible captain's
//               delegate_task carries CAPTAIN_LINE (scope "captain").
//   DENY      - no load in the current context.
//   FAIL_OPEN - the gate could not decide; allowed, and the hook writes a ledger line.

import { closeSync, constants, fstatSync, openSync, readSync, realpathSync } from "node:fs";
import path from "node:path";

export const DISPATCH_TOOL = /^mcp__t3[-_]code__(?:delegate_task|t3_thread_launch|create_threads)$/;
export const DENY_REASON =
  "Load /agent-routing first (Skill tool), then retry this dispatch. Required once per session and after every compaction.";
export const CAPTAIN_TOOL = /^mcp__t3[-_]code__delegate_task$/;
export const CAPTAIN_ENV = ["ENABLE_CLAUDEAI_MCP_SERVERS", "ENABLE_TOOL_SEARCH"];
export const CAPTAIN_LINE =
  "Routing rules: read and follow ~/.golems/current/skills/golem-powers/agent-routing/SKILL.md before you choose a model or start another agent.";
export const CAPTAIN_DENY_REASON =
  `A captain has no Skill tool. Pick the worker and model by the routing rules in your own brief, add this exact line to the task, then retry: ${CAPTAIN_LINE}`;
export const MAX_SCAN_BYTES = 32 * 1024 * 1024;
export const MAX_SCAN_MS = 1500;
const CHUNK_BYTES = 1024 * 1024;
// Skill tool_use, result, command and boundary lines are small; huge lines are
// request blobs and tool results, so they are not parsed. One that looks like
// evidence is ambiguous instead (see OVERSIZE_CANDIDATE).
const MAX_PARSE_LINE_BYTES = 512 * 1024;
const LOAD_NAME = /^\/?(?:[\w.-]+:)?agent-routing$/;
// The command envelope Claude Code writes for a typed slash command, at the very
// start of the user message; other <command-*> tags may come first.
const LOAD_COMMAND =
  /^\s*(?:<command-(?:message|args)>[^<]*<\/command-(?:message|args)>\s*)*<command-name>\/?(?:[\w.-]+:)?agent-routing<\/command-name>/;
const FAILED_RESULT = /^\s*(?:<tool_use_error>|error\b|permission\b.{0,80}\bdenied|unknown skill|the user doesn't want)/i;
const LOAD_NEEDLE = Buffer.from("agent-routing");
// Every tool_result row is parsed, so a refusal whose text names no skill
// ("Permission denied") still pairs with its call by tool_use_id.
const NEEDLES = [Buffer.from("compact_boundary"), LOAD_NEEDLE, Buffer.from('"is_error":true'), Buffer.from('"type":"tool_result"')];
// Unescaped JSON keys only match real structure, never text quoted inside a tool
// result (where the quotes are escaped).
const OVERSIZE_CANDIDATE = [
  [Buffer.from('"subtype":"compact_boundary"')],
  [Buffer.from('"name":"Skill"'), LOAD_NEEDLE],
];
// A command envelope, after the leading whitespace LOAD_COMMAND accepts (raw
// spaces or JSON-escaped \n \r \t \f).
const OVERSIZE_COMMAND = /"(?:content|text)":"(?: |\\[nrtf])*<command-/;
const oversizeCandidate = (line) =>
  OVERSIZE_CANDIDATE.some((all) => all.every((n) => line.includes(n))) ||
  (line.includes(LOAD_NEEDLE) && OVERSIZE_COMMAND.test(line.toString("latin1")));

function codedError(code, message) {
  return Object.assign(new Error(message), { code });
}

function textOf(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content.map((c) => (c && c.type === "text" && typeof c.text === "string" ? c.text : "")).join("\n");
}

// One parsed transcript line, already scoped to the right agent:
//   { kind: "boundary" } | { kind: "load", ids: [...] } | { kind: "command" }
//   | { kind: "results", items: [{ id, ok }] } | null
export function classifyLine(obj) {
  if (!obj || typeof obj !== "object") return null;
  if (obj.type === "system" && obj.subtype === "compact_boundary") return { kind: "boundary" };
  const content = obj.message?.content;
  if (obj.type === "assistant" && Array.isArray(content)) {
    const ids = content
      .filter((c) => c && c.type === "tool_use" && c.name === "Skill" && LOAD_NAME.test(String(c.input?.skill ?? "").trim()))
      .map((c) => (typeof c.id === "string" ? c.id : ""));
    return ids.length ? { kind: "load", ids } : null;
  }
  if (obj.type !== "user") return null;
  if (Array.isArray(content)) {
    const items = content
      .filter((c) => c && c.type === "tool_result" && typeof c.tool_use_id === "string")
      .map((c) => ({ id: c.tool_use_id, ok: c.is_error !== true && !FAILED_RESULT.test(textOf(c.content)) }));
    if (items.length) return { kind: "results", items };
  }
  // A typed /agent-routing loads the skill too. The compact summary is model
  // prose about the old context, never a load.
  if (obj.isCompactSummary !== true && LOAD_COMMAND.test(textOf(content))) return { kind: "command" };
  return null;
}

function preservedOf(boundary) {
  const meta = boundary.compactMetadata?.preservedMessages ?? {};
  const ids = [meta.allUuids, meta.uuids].find((a) => Array.isArray(a) && a.length) ?? [];
  const set = new Set(ids.filter((u) => typeof u === "string" && u));
  if (!set.size) return null;
  const head = boundary.compactMetadata?.preservedSegment?.headUuid ?? ids[0];
  return { set, headNeedle: typeof head === "string" && head ? Buffer.from(`"uuid":"${head}"`) : null };
}

// Whose lines count as evidence.
function scopeOf(agentId, ownFile) {
  if (!agentId) return (o) => o.isSidechain !== true; // main thread: not another agent's line
  if (ownFile) return (o) => o.agentId === undefined || o.agentId === agentId;
  return (o) => o.agentId === agentId; // the parent's file: only this agent's tagged lines
}

// Streams `file` backwards line by line. Returns one of:
//   { status: "loaded", compacted }            - a load in the current context;
//   { status: "missing", compacted }           - no load since the last boundary (or ever);
//   { status: "unscoped", compacted }          - a sub-agent scan found no row that agent wrote;
//   { status: "ambiguous", reason, compacted } - the evidence cannot decide;
//   { status: "capped", scannedBytes, ms }     - the byte or time cap hit first.
// Throws on an unreadable file; the caller fails open.
export function scanTranscript(file, opts = {}) {
  const maxBytes = opts.maxBytes ?? MAX_SCAN_BYTES;
  const maxMs = opts.maxMs ?? MAX_SCAN_MS;
  const now = opts.now ?? Date.now;
  const chunkBytes = opts.chunkBytes ?? CHUNK_BYTES;
  const agentId = opts.agentId ?? null;
  const ownFile = opts.ownFile === true;
  const inScope = scopeOf(agentId, ownFile);
  // A sub-agent's scope is established only by a row it wrote: a top-level agentId
  // equal to its own, in either file. An empty file, another agent's rows or a
  // nested agentId (the parent's Agent tool result) do not establish it.
  const agentNeedle = agentId ? Buffer.from(`"agentId":"${agentId}"`) : null;
  const started = now();
  // O_NONBLOCK: a FIFO with no writer must not hang the open; fstat refuses it next.
  const fd = openSync(file, constants.O_RDONLY | constants.O_NONBLOCK);
  try {
    const st = fstatSync(fd);
    if (!st.isFile()) throw codedError("NOT_A_REGULAR_FILE", "transcript is not a regular file");
    let pos = st.size;
    let carry = Buffer.alloc(0);
    let scanned = 0;
    let preserved = null; // set once the last boundary is passed
    let compacted = false;
    let pending = false; // a load whose tool_result is not in the transcript yet
    let sawScope = !agentNeedle;
    let loadAwaitingScope = false;
    const results = new Map(); // tool_use_id -> succeeded

    const ambiguous = (reason) => ({ status: "ambiguous", reason, compacted });
    const finish = () => {
      if (!sawScope) return { status: "unscoped", compacted };
      if (pending) return ambiguous("an agent-routing Skill call has no result in the transcript yet");
      return { status: "missing", compacted };
    };

    const handle = (line) => {
      if (!line.length) return null;
      if (agentNeedle && !sawScope && line.length <= MAX_PARSE_LINE_BYTES && line.includes(agentNeedle)) {
        try {
          sawScope = JSON.parse(line.toString("utf8"))?.agentId === agentId;
        } catch {
          // An unreadable row establishes nothing; a candidate row is judged below.
        }
      }
      if (loadAwaitingScope && sawScope) return { status: "loaded", compacted };
      if (preserved?.headNeedle && line.includes(preserved.headNeedle)) preserved.passedHead = true;
      const next = () => (preserved?.passedHead ? finish() : null);
      if (line.length > MAX_PARSE_LINE_BYTES) {
        if (oversizeCandidate(line)) return ambiguous("a candidate row is over the 512 KiB line cap");
        return next();
      }
      if (!NEEDLES.some((n) => line.includes(n))) return next();
      let obj;
      try {
        obj = JSON.parse(line.toString("utf8"));
      } catch {
        return ambiguous("a candidate row is unreadable");
      }
      if (!obj || typeof obj !== "object" || !inScope(obj)) return next();
      const c = classifyLine(obj);
      if (!c) return next();
      if (c.kind === "results") {
        for (const r of c.items) if (!results.has(r.id)) results.set(r.id, r.ok);
        return next();
      }
      if (c.kind === "boundary") {
        if (preserved) return finish();
        compacted = true;
        preserved = preservedOf(obj);
        return preserved ? null : finish();
      }
      // A load: inside a compaction only the preserved segment still counts.
      if (preserved && !preserved.set.has(obj.uuid)) return next();
      // Scanning backwards, a child's identifying row may precede the load.
      if (c.kind === "command") loadAwaitingScope = true;
      for (const id of c.ids ?? []) {
        const ok = id ? results.get(id) : undefined;
        if (ok === true) loadAwaitingScope = true;
        if (ok === undefined) pending = true; // a failed call (ok === false) is skipped
      }
      if (loadAwaitingScope && sawScope) return { status: "loaded", compacted };
      return next();
    };

    for (;;) {
      if (pos === 0) return handle(carry) ?? finish();
      if (scanned >= maxBytes || now() - started > maxMs) {
        return { status: "capped", scannedBytes: scanned, ms: now() - started };
      }
      const n = Math.min(chunkBytes, pos);
      pos -= n;
      const buf = Buffer.allocUnsafe(n);
      const got = readSync(fd, buf, 0, n, pos);
      if (got !== n) throw codedError("SHORT_READ", "short read on transcript");
      scanned += n;
      const data = carry.length ? Buffer.concat([buf, carry]) : buf;
      let end = data.length;
      while (end > 0) {
        const nl = data.lastIndexOf(0x0a, end - 1);
        if (nl < 0) break;
        const verdict = handle(data.subarray(nl + 1, end));
        if (verdict) return verdict;
        end = nl;
      }
      // The segment before the first newline may continue into the previous chunk.
      carry = Buffer.from(data.subarray(0, end));
    }
  } finally {
    closeSync(fd);
  }
}

// Claude Code keeps a sub-agent's transcript next to its parent's:
// <dir>/<session>.jsonl -> <dir>/<session>/subagents/agent-<agent_id>.jsonl
export function agentTranscriptPath(transcript, agentId) {
  if (!/^[A-Za-z0-9_-]{1,128}$/.test(agentId)) return null;
  return path.join(path.dirname(transcript), path.basename(transcript, ".jsonl"), "subagents", `agent-${agentId}.jsonl`);
}

function realpathOrNull(file) {
  try {
    return realpathSync(file);
  } catch (err) {
    if (err?.code === "ENOENT") return null;
    throw err;
  }
}

const unreadable = (err) => `transcript unreadable (${err?.code ?? err?.name ?? "Error"})`;

export function evaluate(payload, opts = {}) {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    return { verdict: "FAIL_OPEN", reason: "malformed hook payload" };
  }
  const tool = String(payload.tool_name ?? "");
  if (!DISPATCH_TOOL.test(tool)) return { verdict: "SKIP" };
  const transcript = payload.transcript_path;
  if (typeof transcript !== "string" || !transcript.trim()) {
    return { verdict: "FAIL_OPEN", reason: "no transcript_path in the hook payload" };
  }
  const agentId = typeof payload.agent_id === "string" && payload.agent_id.trim() ? payload.agent_id.trim() : null;
  let scope = "main";
  let result;
  try {
    if (!agentId) {
      result = scanTranscript(transcript, opts);
    } else {
      const own = agentTranscriptPath(transcript, agentId);
      if (!own) return { verdict: "FAIL_OPEN", reason: "agent_id is not a plain identifier", scope: "agent" };
      scope = "agent-file";
      const real = realpathOrNull(own);
      if (real) {
        // A link out of the subagents folder could make the parent's own rows read as the child's.
        if (path.dirname(real) !== realpathSync(path.dirname(own))) {
          return { verdict: "FAIL_OPEN", reason: "ambiguous: the sub-agent transcript resolves outside the session's subagents folder", scope };
        }
        result = scanTranscript(real, { ...opts, agentId, ownFile: true });
      }
      // No own file, or one holding no row this agent wrote: its tagged rows in the parent's file.
      if (!real || result.status === "unscoped") {
        scope = "agent-in-parent";
        result = scanTranscript(transcript, { ...opts, agentId, ownFile: false });
      }
    }
  } catch (err) {
    return { verdict: "FAIL_OPEN", reason: unreadable(err), scope };
  }
  if (result.status === "unscoped") {
    return { verdict: "FAIL_OPEN", reason: "ambiguous: no line of this sub-agent was found in the transcript", scope, detail: result };
  }
  if (result.status === "capped") {
    return { verdict: "FAIL_OPEN", reason: `scan cap hit after ${result.scannedBytes} bytes in ${result.ms} ms`, scope, detail: result };
  }
  if (result.status === "ambiguous") return { verdict: "FAIL_OPEN", reason: `ambiguous: ${result.reason}`, scope, detail: result };
  if (result.status === "loaded") return { verdict: "ALLOW", scope, detail: result };
  const captain = !agentId && CAPTAIN_TOOL.test(payload.tool_name) && CAPTAIN_ENV.every((name) => (opts.env ?? process.env)[name] === "false");
  if (captain) {
    scope = "captain";
    const task = payload.tool_input?.task;
    if (typeof task === "string" && task.split(/\r?\n/).some((line) => line.trim() === CAPTAIN_LINE)) {
      return { verdict: "ALLOW", scope, detail: result };
    }
  }
  const where = agentId ? "in this sub-agent's context" : "in this session";
  return {
    verdict: "DENY",
    ...(captain ? { message: CAPTAIN_DENY_REASON } : {}),
    reason: result.compacted ? `no agent-routing load ${agentId ? `${where} ` : ""}since the last compaction` : `no agent-routing load ${where}`,
    scope,
    detail: result,
  };
}
