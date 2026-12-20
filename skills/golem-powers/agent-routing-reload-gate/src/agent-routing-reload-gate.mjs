// agent-routing-reload-gate: a T3 dispatch (delegate_task, t3_thread_launch,
// create_threads) is allowed only when /agent-routing was loaded in the current
// context: once per session, and again after every compaction.
//
// Why: after a compaction a lead dispatched a child with no agent-routing load,
// and the brief broke routing law (orc, 19 Dec). Skill wording alone misses after
// compaction; a hook does not.
//
// The file at transcript_path (Claude Code JSONL) is streamed from its end:
//   - a Skill tool_use with skill "agent-routing" (or "<plugin>:agent-routing"),
//     or a typed /agent-routing command, before any compact boundary -> ALLOW;
//   - a compact boundary reached first -> DENY, unless the load sits in that
//     boundary's preserved segment (messages the compaction kept verbatim);
//   - the start of the file reached with no load (never compacted) -> DENY.
// This is a reminder gate, not a safety gate: a missing or unreadable transcript,
// a malformed payload, or a hit on the byte or time cap fails OPEN.
//
// evaluate() returns { verdict, reason, detail }:
//   SKIP      - not a dispatch tool; the hook prints {}.
//   ALLOW     - a load was found in the current context.
//   DENY      - no load in the current context.
//   FAIL_OPEN - the gate could not decide; allowed, and the hook writes a ledger line.

import { closeSync, fstatSync, openSync, readSync } from "node:fs";

export const DISPATCH_TOOL = /^mcp__t3[-_]code__(?:delegate_task|t3_thread_launch|create_threads)$/;
export const DENY_REASON =
  "Load /agent-routing first (Skill tool), then retry this dispatch. Required once per session and after every compaction.";
export const MAX_SCAN_BYTES = 32 * 1024 * 1024;
export const MAX_SCAN_MS = 1500;
const CHUNK_BYTES = 1024 * 1024;
// Skill tool_use, command and boundary lines are small; huge lines are request
// blobs and tool results, never evidence, so they are not parsed.
const MAX_PARSE_LINE_BYTES = 512 * 1024;
const LOAD_NAME = /^\/?(?:[\w.-]+:)?agent-routing$/;
const LOAD_COMMAND = /<command-name>\/?(?:[\w.-]+:)?agent-routing<\/command-name>/;
const NEEDLES = [Buffer.from("compact_boundary"), Buffer.from("agent-routing")];

function textOf(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content.map((c) => (c && c.type === "text" && typeof c.text === "string" ? c.text : "")).join("\n");
}

// "boundary" | "load" | null for one parsed transcript line.
export function classifyLine(obj) {
  if (!obj || typeof obj !== "object") return null;
  if (obj.type === "system" && obj.subtype === "compact_boundary") return "boundary";
  // A sidechain (sub-agent) load never reached this context.
  if (obj.isSidechain === true) return null;
  const content = obj.message?.content;
  if (obj.type === "assistant" && Array.isArray(content)) {
    const hit = content.some((c) => c && c.type === "tool_use" && c.name === "Skill" &&
      LOAD_NAME.test(String(c.input?.skill ?? "").trim()));
    return hit ? "load" : null;
  }
  // A typed /agent-routing loads the skill too. The compact summary is model
  // prose about the old context, never a load.
  if (obj.type === "user" && obj.isCompactSummary !== true && LOAD_COMMAND.test(textOf(content))) return "load";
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

// Streams `file` backwards line by line. Returns one of:
//   { status: "loaded", compacted }           - a load in the current context;
//   { status: "missing", compacted }          - no load since the last boundary (or ever);
//   { status: "capped", scannedBytes, ms }    - the byte or time cap hit first.
// Throws on an unreadable file; the caller fails open.
export function scanTranscript(file, opts = {}) {
  const maxBytes = opts.maxBytes ?? MAX_SCAN_BYTES;
  const maxMs = opts.maxMs ?? MAX_SCAN_MS;
  const now = opts.now ?? Date.now;
  const chunkBytes = opts.chunkBytes ?? CHUNK_BYTES;
  const started = now();
  const fd = openSync(file, "r");
  try {
    const st = fstatSync(fd);
    if (!st.isFile()) throw new Error("transcript is not a regular file");
    let pos = st.size;
    let carry = Buffer.alloc(0);
    let scanned = 0;
    let preserved = null; // set once the last boundary is passed
    let compacted = false;

    const handle = (line) => {
      if (!line.length) return null;
      if (preserved?.headNeedle && line.includes(preserved.headNeedle)) preserved.passedHead = true;
      if (line.length > MAX_PARSE_LINE_BYTES || !NEEDLES.some((n) => line.includes(n))) {
        return preserved?.passedHead ? { status: "missing", compacted } : null;
      }
      let obj;
      try {
        obj = JSON.parse(line.toString("utf8"));
      } catch {
        return preserved?.passedHead ? { status: "missing", compacted } : null;
      }
      const kind = classifyLine(obj);
      if (preserved) {
        if (kind === "load" && preserved.set.has(obj.uuid)) return { status: "loaded", compacted };
        if (kind === "boundary" || preserved.passedHead) return { status: "missing", compacted };
        return null;
      }
      if (kind === "load") return { status: "loaded", compacted };
      if (kind === "boundary") {
        compacted = true;
        preserved = preservedOf(obj);
        if (!preserved) return { status: "missing", compacted };
      }
      return null;
    };

    for (;;) {
      if (pos === 0) return handle(carry) ?? { status: "missing", compacted };
      if (scanned >= maxBytes || now() - started > maxMs) {
        return { status: "capped", scannedBytes: scanned, ms: now() - started };
      }
      const n = Math.min(chunkBytes, pos);
      pos -= n;
      const buf = Buffer.allocUnsafe(n);
      const got = readSync(fd, buf, 0, n, pos);
      if (got !== n) throw new Error("short read on transcript");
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
  let result;
  try {
    result = scanTranscript(transcript, opts);
  } catch (err) {
    return { verdict: "FAIL_OPEN", reason: `transcript unreadable (${err?.code ?? String(err?.message ?? err).slice(0, 120)})` };
  }
  if (result.status === "capped") {
    return { verdict: "FAIL_OPEN", reason: `scan cap hit after ${result.scannedBytes} bytes in ${result.ms} ms`, detail: result };
  }
  if (result.status === "loaded") return { verdict: "ALLOW", detail: result };
  return {
    verdict: "DENY",
    reason: result.compacted ? "no agent-routing load since the last compaction" : "no agent-routing load in this session",
    detail: result,
  };
}
