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
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync, openSync, writeSync, closeSync } from "node:fs";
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
// The tool_result Claude Code writes for a Skill call, linked by tool_use_id.
const skillResult = (use, { content, isError, ...extra } = {}) => userText([{
  type: "tool_result", tool_use_id: use.message.content[0].id,
  content: content ?? `Launching skill: ${use.message.content[0].input.skill}`, ...(isError ? { is_error: true } : {}),
}], { sourceToolAssistantUUID: use.uuid, ...extra });
// A Skill call and its successful result.
const loaded = (skill = "agent-routing", extra = {}) => {
  const use = skillUse(skill, extra);
  return [use, skillResult(use, extra)];
};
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

function runHook({ tool = "mcp__t3-code__delegate_task", transcriptPath, payload, stdin, env = {} } = {}) {
  const ledger = path.join(root, `${randomUUID()}.ledger.jsonl`);
  const body = stdin ?? JSON.stringify(payload ?? {
    session_id: SESSION, transcript_path: transcriptPath, cwd: "/repo", hook_event_name: "PreToolUse",
    tool_name: tool, tool_input: { task: "Read and follow /repo/brief.md" },
  });
  const started = performance.now();
  const proc = existsSync(HOOK)
    ? spawnSync(NODE, [HOOK], { input: body, encoding: "utf8", timeout: 10_000, env: { PATH: process.env.PATH, HOME: root, AGENT_ROUTING_RELOAD_GATE_LEDGER: ledger, ...env } })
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
  const f = transcript([...preamble(), ...loaded(), assistantText("LOADED"), boundary(), compactSummary(), attachment("skill_listing")]);
  expectDeny(runHook({ transcriptPath: f }));
});

test("loaded after the last compaction: allow", () => {
  const f = transcript([...preamble(), boundary(), compactSummary(), ...loaded(), assistantText("ok")]);
  const r = runHook({ transcriptPath: f });
  expectAllow(r);
  expect(r.ledgerRows).toEqual([]);
});

test("plugin-namespaced load after the last compaction: allow", () => {
  const f = transcript([...preamble(), boundary(), compactSummary(), ...loaded("golems:agent-routing")]);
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
  const r = runHook({ transcriptPath: bigTranscript({ head: loaded() }) });
  expectAllow(r);
  expect(r.ledgerRows).toHaveLength(1);
  expect(r.ledgerRows[0].decision).toBe("fail-open");
  expect(r.ledgerRows[0].reason).toMatch(/^scan cap hit after \d+ bytes/);
  expect(r.elapsedMs).toBeLessThan(4000); // manifest timeout is 5 s
});

test("a 50 MB transcript with a recent boundary decides inside the cap", () => {
  const deny = runHook({ transcriptPath: bigTranscript({ head: loaded(), tail: [boundary(), compactSummary()] }) });
  expectDeny(deny);
  expect(deny.elapsedMs).toBeLessThan(4000);
  const allow = runHook({ transcriptPath: bigTranscript({ tail: [boundary(), compactSummary(), ...loaded()] }) });
  expectAllow(allow);
  expect(allow.ledgerRows).toEqual([]);
});

// ---- near misses and edges ---------------------------------------------------
test("never compacted, one load at any point: allow", () => {
  const f = transcript([...preamble(), ...loaded(), ...Array(50).fill(0).map(() => assistantText("work"))]);
  expectAllow(runHook({ transcriptPath: f }));
});

test("a load kept verbatim by a partial compaction (preserved segment) counts", () => {
  const kept = [...loaded(), assistantText("LOADED")];
  const f = transcript([...preamble(), ...kept, attachment("hook_success"), boundary(kept.map((l) => l.uuid)), compactSummary()]);
  expectAllow(runHook({ transcriptPath: f }));
});

test("a load just before the preserved segment does not count", () => {
  const kept = [assistantText("after"), assistantText("tail")];
  const f = transcript([...preamble(), ...loaded(), ...kept, boundary(kept.map((l) => l.uuid)), compactSummary()]);
  expectDeny(runHook({ transcriptPath: f }));
});

test("a load between two compactions does not count after the second", () => {
  const f = transcript([...preamble(), boundary(), compactSummary(), ...loaded(), boundary(), compactSummary()]);
  expectDeny(runHook({ transcriptPath: f }));
});

test("another skill, a lookalike name, or a sidechain load is not a load", () => {
  for (const lines of [loaded("large-plan"), loaded("agent-routing-notes"), loaded("agent-routing", { isSidechain: true, agentId: "a1b2c3" })]) {
    expectDeny(runHook({ transcriptPath: transcript([...preamble(), boundary(), compactSummary(), ...lines]) }));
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
  for (const t of ["Bash", "Agent", "mcp__t3-code__t3_thread_send", "mcp__t3-code__delegate_task_status", "mcp__other__delegate_task"]) {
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
  writeFileSync(file, [...preamble(), boundary(), ...loaded()].map((l) => JSON.stringify(l)).join("\n"));
  expectAllow(runHook({ transcriptPath: file }));
});

test("lines split across read chunks are rejoined (tiny chunks)", async () => {
  const src = path.join(here, "..", "src", "agent-routing-reload-gate.mjs");
  expect(existsSync(src)).toBe(true);
  const { scanTranscript } = await import(src);
  const loadedAfter = transcript([...preamble(), boundary(), compactSummary(), ...loaded(), assistantText("x".repeat(500))]);
  const loadedBefore = transcript([...preamble(), ...loaded(), boundary(), compactSummary(), assistantText("x".repeat(500))]);
  for (const chunkBytes of [7, 64, 333]) {
    expect(scanTranscript(loadedAfter, { chunkBytes })).toEqual({ status: "loaded", compacted: false });
    expect(scanTranscript(loadedBefore, { chunkBytes })).toEqual({ status: "missing", compacted: true });
  }
});

// ---- Codex round 1 (#1656), one block per finding, from the reviewer's falsifiers ----
const dispatch = (transcriptPath, extra = {}) => ({
  session_id: SESSION, transcript_path: transcriptPath, cwd: "/repo", hook_event_name: "PreToolUse",
  tool_name: "mcp__t3-code__delegate_task", tool_input: { task: "Read and follow /repo/brief.md" }, ...extra,
});
const expectFailOpen = (r, reason) => {
  expectAllow(r);
  expect(r.ledgerRows).toHaveLength(1);
  expect(r.ledgerRows[0].decision).toBe("fail-open");
  expect(r.ledgerRows[0].reason).toMatch(reason);
};

test("#1 a refused or failed Skill call is not a load; an earlier successful one still is", () => {
  for (const content of ["Permission denied", "<tool_use_error>Unknown skill: agent-routing</tool_use_error>"]) {
    const use = skillUse("agent-routing");
    const failed = [use, skillResult(use, { content, isError: true })];
    const r = runHook({ transcriptPath: transcript([...preamble(), boundary(), compactSummary(), ...failed]) });
    expectDeny(r);
    expect(r.ledgerRows.map((x) => x.decision)).toEqual(["deny"]);
    // A success earlier in the same context still counts past the failed retry.
    expectAllow(runHook({ transcriptPath: transcript([...preamble(), boundary(), compactSummary(), ...loaded(), ...failed]) }));
  }
  // A failure flagged only by its text (no is_error) is not a load either.
  const use = skillUse("agent-routing");
  expectDeny(runHook({ transcriptPath: transcript([...preamble(), boundary(), ...[use, skillResult(use, { content: "Unknown skill: agent-routing" })]]) }));
});

test("#1 a Skill call with no result yet allows with a ledger reason, never silently", () => {
  const r = runHook({ transcriptPath: transcript([...preamble(), boundary(), compactSummary(), skillUse("agent-routing")]) });
  expectFailOpen(r, /^ambiguous: an agent-routing Skill call has no result/);
});

test("#2 a sub-agent's own load clears its refusal; the parent's loads and other agents' never count", () => {
  const child = { isSidechain: true, agentId: "child" };
  // The reviewer's falsifier: its lines sit in the file transcript_path names.
  const inParent = transcript([...preamble(), boundary(), ...loaded("agent-routing", child)]);
  expectAllow(runHook({ payload: dispatch(inParent, { agent_id: "child", agent_type: "general-purpose" }) }));
  // The parent thread still ignores that sidechain load.
  expectDeny(runHook({ payload: dispatch(inParent) }));
  // The child is not cleared by its parent's load.
  const parentLoaded = transcript([...preamble(), ...loaded(), userText("go", child), assistantText("working")]);
  const r = runHook({ payload: dispatch(parentLoaded, { agent_id: "child" }) });
  expectDeny(r);
  expect(r.ledgerRows[0]).toMatchObject({ decision: "deny", scope: "agent-in-parent", reason: "no agent-routing load in this sub-agent's context" });

  // The live layout (Claude Code 2.1.353): the payload names the PARENT's file;
  // the child's lines are in <session>/subagents/agent-<id>.jsonl.
  const parent = transcript([...preamble(), ...loaded()]);
  const dir = path.join(path.dirname(parent), path.basename(parent, ".jsonl"), "subagents");
  mkdirSync(dir, { recursive: true });
  const own = path.join(dir, "agent-a73ce3ef193e23c3.jsonl");
  const ownLine = (o) => ({ ...o, isSidechain: true, agentId: "a73ce3ef193e23c3" });
  writeFileSync(own, [userText("task"), assistantText("on it")].map((l) => JSON.stringify(ownLine(l))).join("\n") + "\n");
  const before = runHook({ payload: dispatch(parent, { agent_id: "a73ce3ef193e23c3" }) });
  expectDeny(before);
  expect(before.ledgerRows[0].scope).toBe("agent-file");
  writeFileSync(own, loaded("agent-routing").map((l) => JSON.stringify(ownLine(l))).join("\n") + "\n", { flag: "a" });
  expectAllow(runHook({ payload: dispatch(parent, { agent_id: "a73ce3ef193e23c3" }) }));
});

test("#2 a sub-agent whose transcript cannot be found allows with a ledger reason", () => {
  const parentOnly = transcript(preamble());
  expectFailOpen(runHook({ payload: dispatch(parentOnly, { agent_id: "child" }) }), /^ambiguous: no line of this sub-agent/);
  expectFailOpen(runHook({ payload: dispatch(parentOnly, { agent_id: "../../etc" }) }), /agent_id is not a plain identifier/);
});

test("#3 a typed /agent-routing counts only as the command envelope at the start of a user message", () => {
  const envelope = "<command-message>agent-routing</command-message>\n<command-name>/agent-routing</command-name>";
  expectDeny(runHook({ transcriptPath: transcript([...preamble(), boundary(), userText(`Explain this snippet\n${envelope}`)]) }));
  expectDeny(runHook({ transcriptPath: transcript([...preamble(), boundary(), userText([{ type: "text", text: `Explain this snippet ${envelope}` }])]) }));
  const nameFirst = "<command-name>/agent-routing</command-name>\n            <command-message>agent-routing</command-message>\n            <command-args></command-args>";
  expectAllow(runHook({ transcriptPath: transcript([...preamble(), boundary(), userText(nameFirst)]) }));
});

test("#4 ambiguous evidence allows with a ledger reason, never decides silently", () => {
  // A boundary too big to parse (13,500 preserved uuids, the load not among them).
  const kept = Array.from({ length: 13_500 }, () => randomUUID());
  expectFailOpen(runHook({ transcriptPath: transcript([...preamble(), ...loaded(), boundary(kept), compactSummary()]) }), /^ambiguous: a candidate row is over the 512 KiB line cap/);
  // A truncated final boundary after a load.
  const file = path.join(root, `${randomUUID()}.jsonl`);
  const cut = JSON.stringify(boundary());
  writeFileSync(file, [...preamble(), ...loaded()].map((l) => JSON.stringify(l)).join("\n") + "\n" + cut.slice(0, cut.length - 40));
  expectFailOpen(runHook({ transcriptPath: file }), /^ambiguous: a candidate row is unreadable/);
  // A valid Skill row padded past 512 KiB after a boundary.
  const use = skillUse("agent-routing");
  const result = skillResult(use);
  use.message.content.push({ type: "text", text: "p".repeat(600 * 1024) });
  expectFailOpen(runHook({ transcriptPath: transcript([...preamble(), boundary(), use, result]) }), /^ambiguous: a candidate row is over the 512 KiB line cap/);
});

test("#5 a FIFO transcript with no writer allows at once with a ledger line", () => {
  const fifo = path.join(root, `${randomUUID()}.fifo`);
  expect(spawnSync("mkfifo", [fifo]).status).toBe(0);
  const r = runHook({ transcriptPath: fifo });
  expectFailOpen(r, /NOT_A_REGULAR_FILE/);
  expect(r.elapsedMs).toBeLessThan(2000);
}, 20_000);

test("#6 a parse error writes a fixed reason, never any part of the hook input", () => {
  const r = runHook({ stdin: "SYNTHETIC_PRIVATE_TEXT" });
  expectFailOpen(r, /^hook input is not valid JSON$/);
  expect(JSON.stringify(r.ledgerRows)).not.toContain("SYNTHETIC");
});

// ---- Codex round 2 (#1656), one block per finding, from the reviewer's falsifiers ----
const subagentsDir = (parent) => {
  const dir = path.join(path.dirname(parent), path.basename(parent, ".jsonl"), "subagents");
  mkdirSync(dir, { recursive: true });
  return dir;
};
const writeLines = (file, lines) => writeFileSync(file, lines.map((l) => JSON.stringify(l)).join("\n") + (lines.length ? "\n" : ""));

test("a child load needs a matching top-level tag in its file", () => {
  const child = { isSidechain: true, agentId: "c" };
  const parent = transcript([userText("task", child)]);
  const own = path.join(subagentsDir(parent), "agent-c.jsonl");
  const check = () => runHook({ payload: dispatch(parent, { agent_id: "c" }) });
  for (const rows of [loaded(), [typedCommand("agent-routing")]]) {
    writeLines(own, rows);
    const result = check();
    expectDeny(result);
    expect(result.ledgerRows[0].scope).toBe("agent-in-parent");
    writeLines(own, [userText("task", child), ...rows]);
    expectAllow(check());
  }
  writeLines(own, loaded("agent-routing", child));
  expectAllow(check());
});

for (const content of ["Permission denied", "Unknown skill"]) {
  test(`R2#1 a refusal flagged only by its text (${content}, no is_error) is not a load and not pending`, () => {
    const use = skillUse("agent-routing");
    use.message.content[0].id = "s";
    const refused = userText([{ type: "tool_result", tool_use_id: "s", content }], { sourceToolAssistantUUID: use.uuid });
    const r = runHook({ transcriptPath: transcript([...preamble(), boundary(), compactSummary(), use, refused, userText("try again")]) });
    expectDeny(r);
    expect(r.ledgerRows.map((x) => x.decision)).toEqual(["deny"]);
  });
}

const otherAgentRows = () => [userText("task"), assistantText("on it")].map((l) => ({ ...l, isSidechain: true, agentId: "a" }));
for (const [shape, ownRows] of [["an empty child file", () => []], ["a child file of only another agent's rows", otherAgentRows]]) {
  test(`R2#2 ${shape} falls back to the child's tagged load in the parent`, () => {
    const child = { isSidechain: true, agentId: "c" };
    const parent = transcript([...preamble(), boundary(), userText("go", child), ...loaded("agent-routing", child)]);
    writeLines(path.join(subagentsDir(parent), "agent-c.jsonl"), ownRows());
    const r = runHook({ payload: dispatch(parent, { agent_id: "c" }) });
    expectAllow(r);
    expect(r.ledgerRows).toEqual([]);
  });
}

test("R2#2 when neither source holds a row the child wrote, allow and log; a nested agentId is not the child's row", () => {
  const parent = transcript([...preamble(), ...loaded()]);
  writeLines(path.join(subagentsDir(parent), "agent-c.jsonl"), []);
  expectFailOpen(runHook({ payload: dispatch(parent, { agent_id: "c" }) }), /^ambiguous: no line of this sub-agent/);
  // A parent row naming the child only in a nested field (the Agent tool's result) is not the child's row.
  const nested = userText([{ type: "tool_result", tool_use_id: "toolu_agent", content: "done" }], { toolUseResult: { agentId: "c", status: "completed" } });
  expectFailOpen(runHook({ payload: dispatch(transcript([...preamble(), nested]), { agent_id: "c" }) }), /^ambiguous: no line of this sub-agent/);
});

test("R2#3 a child path whose real target is outside the session's subagents folder is ambiguous", () => {
  // The reviewer's falsifier: agent-link.jsonl -> the parent's own file, which holds only the parent's load.
  const parent = transcript([...preamble(), ...loaded()]);
  symlinkSync(parent, path.join(subagentsDir(parent), "agent-link.jsonl"));
  expectFailOpen(runHook({ payload: dispatch(parent, { agent_id: "link" }) }), /^ambiguous: the sub-agent transcript resolves outside/);
  // Still ambiguous when the target also holds rows tagged with that agent.
  const tagged = transcript([...preamble(), ...loaded(), userText("go", { isSidechain: true, agentId: "link" })]);
  symlinkSync(tagged, path.join(subagentsDir(tagged), "agent-link.jsonl"));
  expectFailOpen(runHook({ payload: dispatch(tagged, { agent_id: "link" }) }), /^ambiguous: the sub-agent transcript resolves outside/);
});

test("R2#4 an oversized command with leading whitespace is an over-cap candidate, not silently dropped", () => {
  const cmd = "  <command-name>/agent-routing</command-name>";
  expectAllow(runHook({ transcriptPath: transcript([...preamble(), boundary(), userText(cmd)]) }));
  const big = runHook({ transcriptPath: transcript([...preamble(), boundary(), userText(cmd + "p".repeat(600 * 1024))]) });
  expectFailOpen(big, /^ambiguous: a candidate row is over the 512 KiB line cap/);
  const bigNewline = runHook({ transcriptPath: transcript([...preamble(), boundary(), userText(`\n${cmd}${"p".repeat(600 * 1024)}`)]) });
  expectFailOpen(bigNewline, /^ambiguous: a candidate row is over the 512 KiB line cap/);
});

// ---- T3 captains -------------------------------------------------------------
const CAPTAIN = { ENABLE_CLAUDEAI_MCP_SERVERS: "false", ENABLE_TOOL_SEARCH: "false" };
const CAPTAIN_LINE =
  "Routing rules: read and follow ~/.golems/current/skills/golem-powers/agent-routing/SKILL.md before you choose a model or start another agent.";
const afterCompaction = () => transcript([...preamble(), ...loaded(), boundary(), compactSummary()]);
const withTask = (task, extra = {}) => ({
  session_id: SESSION, transcript_path: afterCompaction(), tool_name: "mcp__t3-code__delegate_task", tool_input: { task }, ...extra,
});

test("a captain may start a worker after a compaction when the task carries the routing line", () => {
  expectAllow(runHook({ env: CAPTAIN, payload: withTask(`Fix the header.\n${CAPTAIN_LINE}\nReport in the collab.`) }));
  expectAllow(runHook({ env: CAPTAIN, payload: withTask(`Fix the header.\r\n  ${CAPTAIN_LINE}  `) }));
});

test("a captain without the exact line is told which line to add", () => {
  for (const task of ["Fix the header.", `He said: "${CAPTAIN_LINE}"`, CAPTAIN_LINE.replace("golem-powers/", ""), undefined, [CAPTAIN_LINE]]) {
    const r = runHook({ env: CAPTAIN, payload: withTask(task) });
    expect(r.out.hookSpecificOutput?.permissionDecision).toBe("deny");
    expect(r.out.hookSpecificOutput.permissionDecisionReason).toContain(CAPTAIN_LINE);
    expect(r.ledgerRows[0]).toMatchObject({ decision: "deny", scope: "captain" });
  }
});

test("the routing line opens delegate_task only, and nothing for a lead, one captain variable, or a sub-agent", () => {
  const task = `Fix the header.\n${CAPTAIN_LINE}`;
  for (const tool_name of ["mcp__t3-code__t3_thread_launch", "mcp__t3-code__create_threads"]) {
    expectDeny(runHook({ env: CAPTAIN, payload: withTask(task, { tool_name }) }));
  }
  expectDeny(runHook({ payload: withTask(task) }));
  for (const name of Object.keys(CAPTAIN)) {
    expectDeny(runHook({ env: { [name]: "false" }, payload: withTask(task) }));
    expectDeny(runHook({ env: { ...CAPTAIN, [name]: "true" }, payload: withTask(task) }));
  }
  const parent = transcript([...preamble(), { ...assistantText("x"), isSidechain: true, agentId: "child" }]);
  expectDeny(runHook({ env: CAPTAIN, payload: withTask(task, { transcript_path: parent, agent_id: "child" }) }));
});
