// agent-routing-reload-gate: synthetic Claude Code transcripts, built here in the
// real JSONL shapes (a `system`/`compact_boundary` line with compactMetadata, an
// assistant `tool_use` named Skill, the isCompactSummary user line), are fed to the
// real hook wrapper on stdin.
//
// Behavioural baseline: with the hook file absent (master before this gate, or
// AGENT_ROUTING_RELOAD_GATE_HOOK pointing nowhere) a dispatch meets no PreToolUse
// hook and is allowed ungated. The harness then reports `{}` and no ledger line,
// so every DENY case and every ledger assertion fails.

import { afterAll, expect, test } from "bun:test";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync, openSync, writeSync, closeSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const HOOK = process.env.AGENT_ROUTING_RELOAD_GATE_HOOK ?? path.join(here, "..", "scripts", "agent-routing-reload-gate-hook.mjs");
const NODE = Bun.which("node") ?? "node";
const DENY_TEXT =
  "Load /agent-routing first (Skill tool), then retry this dispatch. Required once per session and after every compaction.";
const root = mkdtempSync(path.join(tmpdir(), "agent-routing-reload-gate-"));
afterAll(() => rmSync(root, { recursive: true, force: true }));

// ---- real-shape transcript lines -------------------------------------------
const SESSION = "03a2c9d3-0000-4000-8000-000000000000";
const common = () => ({ isSidechain: false, userType: "external", entrypoint: "t3-code", cwd: "/repo", sessionId: SESSION, version: "2.1.353", uuid: randomUUID(), timestamp: "2026-12-20T13:34:36.208Z" });
const userText = (text, extra = {}) => ({ parentUuid: null, ...common(), type: "user", message: { role: "user", content: text }, ...extra });
const assistantText = (text) => ({ parentUuid: null, ...common(), type: "assistant", message: { role: "assistant", type: "message", content: [{ type: "text", text }] } });
const skillUse = (skill, extra = {}) => ({
  parentUuid: null, ...common(), type: "assistant",
  message: { role: "assistant", type: "message", content: [{ type: "tool_use", id: `toolu_${randomUUID().slice(0, 8)}`, name: "Skill", input: { skill }, caller: { type: "direct" } }] },
  ...extra,
});
const skillResult = () => userText([{ type: "tool_result", tool_use_id: "toolu_x", content: "Launching skill: agent-routing" }]);
const attachment = (type) => ({ parentUuid: null, ...common(), type: "attachment", attachment: { type } });
const boundary = (preservedUuids = []) => ({
  parentUuid: null, logicalParentUuid: randomUUID(), ...common(), type: "system", subtype: "compact_boundary",
  content: "Conversation compacted", isMeta: false, level: "info",
  compactMetadata: {
    trigger: "auto", preTokens: 76623, durationMs: 12073, postTokens: 10590,
    ...(preservedUuids.length ? {
      preservedSegment: { headUuid: preservedUuids[0], anchorUuid: randomUUID(), tailUuid: preservedUuids.at(-1) },
      preservedMessages: { anchorUuid: randomUUID(), uuids: preservedUuids, allUuids: preservedUuids },
    } : {}),
  },
});
const compactSummary = (text = "This session is being continued from a previous conversation that ran out of context.") =>
  userText(text, { isCompactSummary: true, isVisibleInTranscriptOnly: true });
const typedCommand = (name) => userText(`<command-message>${name}</command-message>\n<command-name>/${name}</command-name>`);

function transcript(lines) {
  const file = path.join(root, `${randomUUID()}.jsonl`);
  writeFileSync(file, lines.map((l) => JSON.stringify(l)).join("\n") + "\n");
  return file;
}

function runHook({ tool = "mcp__t3-code__delegate_task", transcriptPath, payload, stdin } = {}) {
  const ledger = path.join(root, `${randomUUID()}.ledger.jsonl`);
  const body = stdin ?? JSON.stringify(payload ?? {
    session_id: SESSION, transcript_path: transcriptPath, cwd: "/repo", hook_event_name: "PreToolUse",
    tool_name: tool, tool_input: { task: "Read and follow /repo/brief.md" },
  });
  const started = performance.now();
  const proc = existsSync(HOOK)
    ? spawnSync(NODE, [HOOK], { input: body, encoding: "utf8", timeout: 10_000, env: { PATH: process.env.PATH, HOME: root, AGENT_ROUTING_RELOAD_GATE_LEDGER: ledger } })
    : { stdout: "{}", status: 0 }; // no hook registered: the ungated baseline
  const elapsedMs = performance.now() - started;
  const ledgerRows = existsSync(ledger) ? readFileSync(ledger, "utf8").trim().split("\n").filter(Boolean).map((l) => JSON.parse(l)) : [];
  return { out: JSON.parse(proc.stdout || "null"), status: proc.status, ledgerRows, elapsedMs };
}

const isDeny = (out) => out?.hookSpecificOutput?.permissionDecision === "deny";
function expectDeny(r) {
  expect(r.status).toBe(0);
  expect(isDeny(r.out)).toBe(true);
  const reason = r.out.hookSpecificOutput.permissionDecisionReason;
  expect(reason).toContain(DENY_TEXT);
  expect(reason).not.toContain("\n");
}
function expectAllow(r) {
  expect(r.status).toBe(0);
  expect(r.out).toEqual({});
}

const preamble = () => [attachment("hook_success"), userText("Reply with the single word OK."), attachment("skill_listing"), assistantText("OK")];

// ---- the brief's six cases ---------------------------------------------------
test("never compacted, no load: deny", () => {
  const r = runHook({ transcriptPath: transcript(preamble()) });
  expectDeny(r);
  expect(r.ledgerRows.map((x) => x.decision)).toEqual(["deny"]);
});

test("loaded, then compacted, no load since: deny", () => {
  const f = transcript([...preamble(), skillUse("agent-routing"), skillResult(), assistantText("LOADED"), boundary(), compactSummary(), attachment("skill_listing")]);
  expectDeny(runHook({ transcriptPath: f }));
});

test("loaded after the last compaction: allow", () => {
  const f = transcript([...preamble(), boundary(), compactSummary(), skillUse("agent-routing"), skillResult(), assistantText("ok")]);
  const r = runHook({ transcriptPath: f });
  expectAllow(r);
  expect(r.ledgerRows).toEqual([]);
});

test("plugin-namespaced load after the last compaction: allow", () => {
  const f = transcript([...preamble(), boundary(), compactSummary(), skillUse("golems:agent-routing"), skillResult()]);
  expectAllow(runHook({ transcriptPath: f }));
});

test("missing transcript: allow plus one ledger line", () => {
  const r = runHook({ transcriptPath: path.join(root, "nope", "gone.jsonl") });
  expectAllow(r);
  expect(r.ledgerRows).toHaveLength(1);
  expect(r.ledgerRows[0]).toMatchObject({ decision: "fail-open", tool: "mcp__t3-code__delegate_task" });
  expect(r.ledgerRows[0].reason).toContain("ENOENT");
});

// 50 MB of real-shaped tool_result lines with no needle in them.
function bigTranscript({ head = [], tail = [] }) {
  const file = path.join(root, `${randomUUID()}-big.jsonl`);
  const fd = openSync(file, "w");
  try {
    for (const l of head) writeSync(fd, JSON.stringify(l) + "\n");
    const filler = Buffer.from(JSON.stringify(userText([{ type: "tool_result", tool_use_id: "toolu_f", content: "x".repeat(16 * 1024) }])) + "\n");
    const block = Buffer.concat(Array(64).fill(filler));
    for (let written = 0; written < 50 * 1024 * 1024; written += block.length) writeSync(fd, block);
    for (const l of tail) writeSync(fd, JSON.stringify(l) + "\n");
  } finally {
    closeSync(fd);
  }
  return file;
}

test("a 50 MB transcript stays under the cap: a load beyond it fails open with a ledger line, fast", () => {
  const r = runHook({ transcriptPath: bigTranscript({ head: [skillUse("agent-routing")] }) });
  expectAllow(r);
  expect(r.ledgerRows).toHaveLength(1);
  expect(r.ledgerRows[0].decision).toBe("fail-open");
  expect(r.ledgerRows[0].reason).toMatch(/^scan cap hit after \d+ bytes/);
  expect(r.elapsedMs).toBeLessThan(4000); // manifest timeout is 5 s
});

test("a 50 MB transcript with a recent boundary decides inside the cap", () => {
  const deny = runHook({ transcriptPath: bigTranscript({ head: [skillUse("agent-routing")], tail: [boundary(), compactSummary()] }) });
  expectDeny(deny);
  expect(deny.elapsedMs).toBeLessThan(4000);
  const allow = runHook({ transcriptPath: bigTranscript({ tail: [boundary(), compactSummary(), skillUse("agent-routing")] }) });
  expectAllow(allow);
  expect(allow.ledgerRows).toEqual([]);
});

// ---- near misses and edges ---------------------------------------------------
test("never compacted, one load at any point: allow", () => {
  const f = transcript([...preamble(), skillUse("agent-routing"), skillResult(), ...Array(50).fill(0).map(() => assistantText("work"))]);
  expectAllow(runHook({ transcriptPath: f }));
});

test("a load kept verbatim by a partial compaction (preserved segment) counts", () => {
  const load = skillUse("agent-routing");
  const kept = [load, skillResult(), assistantText("LOADED")];
  const f = transcript([...preamble(), ...kept, attachment("hook_success"), boundary(kept.map((l) => l.uuid)), compactSummary()]);
  expectAllow(runHook({ transcriptPath: f }));
});

test("a load just before the preserved segment does not count", () => {
  const kept = [assistantText("after"), assistantText("tail")];
  const f = transcript([...preamble(), skillUse("agent-routing"), skillResult(), ...kept, boundary(kept.map((l) => l.uuid)), compactSummary()]);
  expectDeny(runHook({ transcriptPath: f }));
});

test("a load between two compactions does not count after the second", () => {
  const f = transcript([...preamble(), boundary(), compactSummary(), skillUse("agent-routing"), boundary(), compactSummary()]);
  expectDeny(runHook({ transcriptPath: f }));
});

test("another skill, a lookalike name, or a sidechain load is not a load", () => {
  for (const line of [skillUse("large-plan"), skillUse("agent-routing-notes"), skillUse("agent-routing", { isSidechain: true })]) {
    expectDeny(runHook({ transcriptPath: transcript([...preamble(), boundary(), compactSummary(), line]) }));
  }
});

test("a compact summary quoting the command is not a load; a typed /agent-routing is", () => {
  const quoted = compactSummary("Earlier the user ran <command-name>/agent-routing</command-name> and we dispatched.");
  expectDeny(runHook({ transcriptPath: transcript([...preamble(), boundary(), quoted]) }));
  expectAllow(runHook({ transcriptPath: transcript([...preamble(), boundary(), compactSummary(), typedCommand("agent-routing")]) }));
});

test("all three dispatch tools in both spellings are gated; other tools are untouched", () => {
  const f = transcript(preamble());
  for (const ns of ["t3-code", "t3_code"]) {
    for (const t of ["delegate_task", "t3_thread_launch", "create_threads"]) expectDeny(runHook({ tool: `mcp__${ns}__${t}`, transcriptPath: f }));
  }
  for (const t of ["Bash", "Agent", "mcp__t3-code__t3_thread_send", "mcp__t3-code__delegate_task_status", "mcp__cmux__spawn_agent"]) {
    const r = runHook({ tool: t, transcriptPath: f });
    expectAllow(r);
    expect(r.ledgerRows).toEqual([]);
  }
});

test("no transcript_path, a directory, or malformed stdin: allow plus a ledger line", () => {
  for (const r of [
    runHook({ payload: { tool_name: "mcp__t3-code__delegate_task", tool_input: {} } }),
    runHook({ transcriptPath: root }),
    runHook({ stdin: "{not json" }),
  ]) {
    expectAllow(r);
    expect(r.ledgerRows).toHaveLength(1);
    expect(r.ledgerRows[0].decision).toBe("fail-open");
  }
});

test("a last line with no trailing newline still decides", () => {
  const file = path.join(root, `${randomUUID()}.jsonl`);
  writeFileSync(file, [...preamble(), boundary(), skillUse("agent-routing")].map((l) => JSON.stringify(l)).join("\n"));
  expectAllow(runHook({ transcriptPath: file }));
});

test("lines split across read chunks are rejoined (tiny chunks)", async () => {
  const src = path.join(here, "..", "src", "agent-routing-reload-gate.mjs");
  expect(existsSync(src)).toBe(true);
  const { scanTranscript } = await import(src);
  const loadedAfter = transcript([...preamble(), boundary(), compactSummary(), skillUse("agent-routing"), assistantText("x".repeat(500))]);
  const loadedBefore = transcript([...preamble(), skillUse("agent-routing"), boundary(), compactSummary(), assistantText("x".repeat(500))]);
  for (const chunkBytes of [7, 64, 333]) {
    expect(scanTranscript(loadedAfter, { chunkBytes })).toEqual({ status: "loaded", compacted: false });
    expect(scanTranscript(loadedBefore, { chunkBytes })).toEqual({ status: "missing", compacted: true });
  }
});
