#!/usr/bin/env node
// Claude Code PreToolUse hook wrapper for agent-routing-reload-gate.
//
// Stdout schema:
//   allow / not a dispatch tool: {}
//   deny: {"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"..."}}
//
// Fail-open contract: a reminder gate, not a safety gate. A missing, unreadable
// or non-regular transcript, a scan cap hit, ambiguous evidence, malformed input
// or any internal error allows the dispatch and appends one line to the ledger
// (AGENT_ROUTING_RELOAD_GATE_LEDGER, default ~/.claude/logs/agent-routing-reload-gate-ledger.jsonl).
// Denies are ledgered too, so wrong refusals can be counted. Ledger reasons are
// fixed strings or error codes, never any part of the hook input or transcript.

import { closeSync, constants, fstatSync, mkdirSync, openSync, readSync, writeSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { DENY_REASON, evaluate } from "../src/agent-routing-reload-gate.mjs";

const MAX_INPUT_BYTES = 256 * 1024;

function emit(obj) {
  process.stdout.write(JSON.stringify(obj));
}

function ledger(row) {
  try {
    const raw = process.env.AGENT_ROUTING_RELOAD_GATE_LEDGER || "~/.claude/logs/agent-routing-reload-gate-ledger.jsonl";
    const file = raw.startsWith("~/") ? path.join(homedir(), raw.slice(2)) : raw;
    mkdirSync(path.dirname(file), { recursive: true });
    const fd = openSync(file, constants.O_WRONLY | constants.O_APPEND | constants.O_CREAT | constants.O_NOFOLLOW | constants.O_NONBLOCK, 0o600);
    try {
      if (!fstatSync(fd).isFile()) return;
      writeSync(fd, `${JSON.stringify({ ts: new Date().toISOString(), gate: "agent-routing-reload-gate", ...row })}\n`);
    } finally {
      closeSync(fd);
    }
  } catch {
    // A broken ledger never blocks a dispatch.
  }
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

function main() {
  let payload = null;
  try {
    const raw = readBoundedStdin();
    if (raw === null) {
      ledger({ decision: "fail-open", reason: "hook input over 256 KiB" });
      return emit({});
    }
    if (!raw.trim()) return emit({});
    try {
      payload = JSON.parse(raw);
    } catch {
      // A fixed reason: the parser's message can quote the hook input.
      ledger({ decision: "fail-open", reason: "hook input is not valid JSON" });
      return emit({});
    }
    const result = evaluate(payload);
    const base = { tool: payload?.tool_name ?? null, session_id: payload?.session_id ?? null, ...(result.scope ? { scope: result.scope } : {}) };
    if (result.verdict === "DENY") {
      ledger({ ...base, decision: "deny", reason: result.reason });
      return emit({
        hookSpecificOutput: {
          hookEventName: "PreToolUse",
          permissionDecision: "deny",
          permissionDecisionReason: `AGENT-ROUTING-RELOAD-GATE: ${result.message ?? DENY_REASON}`,
        },
      });
    }
    if (result.verdict === "FAIL_OPEN") ledger({ ...base, decision: "fail-open", reason: result.reason });
    return emit({});
  } catch (err) {
    // Only the error's code or class: a message can quote hook input or transcript text.
    ledger({ tool: typeof payload?.tool_name === "string" ? payload.tool_name : null, decision: "fail-open", reason: `gate error (${err?.code ?? err?.name ?? "Error"})` });
    return emit({});
  }
}

main();
