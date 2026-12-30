#!/usr/bin/env node
// Claude Code PreToolUse hook wrapper for model-pin-gate and dispatch-check.
//
// Stdout schema:
//   allow: {}
//   block: {"decision":"block","reason":"..."}
//   advisory: {"systemMessage":"..."}
//   dispatch note: {"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":"..."}}
//     (additionalContext reaches the calling agent; systemMessage only the user)
//   A block carries notes and a failed model check in its reason, plus the failure in systemMessage.
//
// Hang-safety contract: no network, no BrainLayer, no subprocesses, bounded
// stdin/transcript reads. Errors allow with a {"systemMessage":"..."} failure advisory.

import { closeSync, openSync, readSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { checkDispatch } from "../src/dispatch-check.mjs";
import { detectModelPin } from "../src/model-pin-gate.mjs";
import { recentAssistantModel } from "../lib/transcript.mjs";

const MAX_INPUT_BYTES = 256 * 1024;
const MAX_TRANSCRIPT_TAIL_BYTES = 256 * 1024;
const MAX_JSONL_LINES = 240;
const PIN_CHECK_FAILED = "MODEL-PIN-GATE advisory: the model safety check could not run; allowing this action. Ask the lead to check the hook installation and transcript input.";
const PIN_CHECK_FAILED_BLOCKED = "MODEL-PIN-GATE advisory: the model safety check could not run either, so this call's model was not checked. Ask the lead to check the hook installation and transcript input.";
const SEAT_UNREAD = "MODEL-PIN-GATE advisory: the transcript could not be read, so the model safety check could not run its Fable-seat rules; the other rules ran and passed, allowing this action. Ask the lead to check the hook installation and transcript input.";
const SEAT_UNREAD_BLOCKED = "MODEL-PIN-GATE advisory: the transcript could not be read, so the model safety check could not run its Fable-seat rules; the other rules ran. Ask the lead to check the hook installation and transcript input.";

function emit(output) {
  process.stdout.write(JSON.stringify(output));
}

// Missing-pin rules name the fields to add and no model; the Fable rules keep their text.
const PIN_FIELD_CODES = new Set(["MODELPIN_AGENT_UNPINNED", "MODELPIN_DELEGATE_UNPINNED", "MODELPIN_SPAWN_UNPINNED"]);

function pinBlockReason(result) {
  const codes = result.violations.map((v) => v.code).join(", ");
  const details = result.violations
    .map((v) => `${v.code}: ${v.evidence}. Fix: ${v.action}.`)
    .join(" ");
  if (result.violations.every((v) => PIN_FIELD_CODES.has(v.code))) {
    return `MODEL-PIN-GATE caught ${codes}: every spawn names its model, and every T3 spawn also names its provider instance and effort. ${details}`;
  }
  // Sources:
  // docs.local/sprint/2026-07-05-fleet-sprint-plan.md:322
  // docs.local/sprint/weave-2026-07-06-drift/sources/etan-dashboard-answers.md:5
  return [
    `MODEL-PIN-GATE (the gate that stops Fable being picked by accident) caught ${codes}.`,
    "Pin this spawn to the model it should run on: model:'sonnet' for bulk/mechanical work, model:'opus' for reasoning/review, or ask an apex lead to start it as a T3 delegate_task child (providerInstanceId claudeAgent, model claude-fable-5-2) when Etan asked for it.",
    "Fable leaves the subscription window around Jul-7; an accidental Fable spawn spends usage credits. See the agent-routing table for what needs which model.",
    details,
  ].join(" ");
}

function pinAdvisory(result) {
  const details = result.advisories
    .map((v) => `${v.code}: ${v.evidence}. Fix: ${v.action}.`)
    .join(" ");
  return `MODEL-PIN-GATE advisory: ${details}`;
}

function readBoundedStdin() {
  const chunks = [];
  let total = 0;
  const buf = Buffer.allocUnsafe(64 * 1024);
  for (;;) {
    const n = readSync(0, buf, 0, buf.length, null);
    if (n === 0) break;
    total += n;
    if (total > MAX_INPUT_BYTES) return null;
    chunks.push(Buffer.from(buf.subarray(0, n)));
  }
  return Buffer.concat(chunks, total).toString("utf8");
}

function parseJsonOrJsonl(raw, path = "") {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const lines = trimmed.split(/\r?\n/).filter((line) => line.trim());
  const looksJsonl =
    path.endsWith(".jsonl") ||
    (lines.length > 1 && lines.slice(-MAX_JSONL_LINES).every((line) => {
      try { JSON.parse(line); return true; } catch { return false; }
    }));
  if (looksJsonl) return lines.slice(-MAX_JSONL_LINES).map((line) => JSON.parse(line));
  return JSON.parse(trimmed);
}

function readTranscriptTail(path) {
  if (typeof path !== "string" || !path) return null;
  const st = statSync(path);
  if (!st.isFile()) return null;
  const bytesToRead = Math.min(st.size, MAX_TRANSCRIPT_TAIL_BYTES);
  const start = Math.max(0, st.size - bytesToRead);
  const fd = openSync(path, "r");
  try {
    const buf = Buffer.allocUnsafe(bytesToRead);
    const n = readSync(fd, buf, 0, bytesToRead, start);
    const tail = buf.subarray(0, n).toString("utf8");
    const newline = tail.indexOf("\n");
    const aligned = start > 0 && newline >= 0 ? tail.slice(newline + 1) : tail;
    return parseJsonOrJsonl(aligned, path);
  } finally {
    closeSync(fd);
  }
}

function enrichPayload(payload) {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return null;
  if (payload.transcript != null) return payload;
  const transcriptPath = payload.transcript_path ?? payload.transcriptPath;
  if (!transcriptPath) return payload;
  const transcript = readTranscriptTail(transcriptPath);
  if (transcript == null) return payload;
  return { ...payload, transcript };
}

// Each check stands alone: one failing to run never hides the other's refusal.
function runDispatchCheck(parsed) {
  try {
    return checkDispatch(parsed);
  } catch {
    return { refusals: [], notes: ["the dispatch check could not read this call, so its rules were not checked"] };
  }
}

// A transcript that cannot be read, or whose events cannot be decoded, hides only the seat's
// model. The advisory stays for the Fable-seat rules; the rules that do not need the seat still
// run on the payload without its transcript.
function runPinCheck(parsed) {
  try {
    let payload;
    let seatUnread = false;
    try {
      payload = enrichPayload(parsed);
      recentAssistantModel(payload?.transcript);
    } catch {
      payload = { ...parsed, transcript: undefined };
      seatUnread = true;
    }
    if (payload == null) return {};
    const result = detectModelPin(payload, { threadId: process.env.T3CODE_THREAD_ID ?? "", cwd: process.cwd(), home: homedir() });
    const unread = seatUnread ? { failed: true, failedNote: SEAT_UNREAD_BLOCKED } : {};
    if (result.verdict === "FLAG") return { reason: pinBlockReason(result), ...unread };
    if (seatUnread) return { failed: true, message: SEAT_UNREAD, failedNote: SEAT_UNREAD_BLOCKED };
    if (result.verdict === "ADVISORY") return { message: pinAdvisory(result) };
    return {};
  } catch {
    return { failed: true, message: PIN_CHECK_FAILED };
  }
}

function main() {
  try {
    const raw = readBoundedStdin();
    if (raw === null || !raw.trim()) return emit({});
    const parsed = JSON.parse(raw);
    const dispatch = runDispatchCheck(parsed);
    const pin = runPinCheck(parsed);
    const reasons = pin.reason ? [pin.reason] : [];
    if (dispatch.refusals.length) reasons.push(`DISPATCH-CHECK refused this delegate_task: ${dispatch.refusals.join(" ")}`);
    const note = dispatch.notes.length ? `DISPATCH-CHECK note, not a refusal: ${dispatch.notes.join("; ")}.` : "";
    if (reasons.length) {
      // On a blocked call only the reason is documented to reach the agent, so
      // everything it needs goes there. systemMessage still reaches the user.
      const failedNote = pin.failedNote ?? PIN_CHECK_FAILED_BLOCKED;
      if (pin.failed) reasons.push(failedNote);
      if (note) reasons.push(note);
      const message = pin.failed ? failedNote : pin.message;
      return emit({ decision: "block", reason: reasons.join(" "), ...(message ? { systemMessage: message } : {}) });
    }
    const output = {};
    if (pin.message) output.systemMessage = pin.message;
    if (note) output.hookSpecificOutput = { hookEventName: "PreToolUse", additionalContext: note };
    return emit(output);
  } catch {
    return emit({ systemMessage: PIN_CHECK_FAILED });
  }
}

main();
