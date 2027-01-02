---
name: agent-routing-reload-gate
description: "Denies T3 dispatches until /agent-routing loads each session. Triggers: agent-routing reload, dispatch after compaction."
disable-model-invocation: true
---

# Skill: Agent-Routing Reload Gate

> After a compaction, a lead dispatched a child with no `/agent-routing` load first, and the
> brief broke routing law (orc, 19 Dec 2026). Wording misses after compaction; a hook does not
> (0/48 to 48/48 in the skill-creator reminder-hook evals).

## What It Enforces

A **PreToolUse** hook on the T3 dispatch tools `delegate_task`, `t3_thread_launch` and
`create_threads`, in both the `mcp__t3-code__` and `mcp__t3_code__` spellings. Claude seats
only: there is no Codex hook, because no agent approves a Codex hook.

The gate streams the file at `transcript_path` (from the hook payload) from its end:

| Found first, reading backwards | Verdict |
|---|---|
| A `Skill` tool_use with `skill: "agent-routing"` or `"<plugin>:agent-routing"` whose `tool_result` (same `tool_use_id`) succeeded, or a typed `/agent-routing` command envelope at the start of a user message | allow |
| A `compact_boundary` line | deny, unless the load sits in that boundary's preserved segment (messages the compaction kept verbatim, `compactMetadata.preservedMessages`) |
| The start of the file (never compacted) | deny |

So a session that never compacted needs one load at any point, and every compaction needs a
new one. Not loads: a Skill call whose result failed (`is_error: true`, "Permission denied",
"Unknown skill"; an earlier successful load still counts), another skill, a lookalike name
(`agent-routing-notes`), another agent's sidechain line, the compact summary quoting the
command, or the command tags quoted later in a user message.

### Sub-agents

A payload with `agent_id` comes from a sub-agent. On Claude Code 2.1.353 (checked live) that
payload carries the parent's `transcript_path`, and the sub-agent's own lines are in
`<session>/subagents/agent-<agent_id>.jsonl` next to it. The gate reads that file, so a
sub-agent clears its own refusal by loading `/agent-routing` itself; the parent's loads never
count for it. A file only counts as the sub-agent's once it holds a row the sub-agent wrote (a
top-level `agentId` equal to its own); an empty file, another agent's rows, or an `agentId`
nested in the parent's Agent tool result do not. If that file is absent or holds no such row,
only lines tagged with its `agentId` in the `transcript_path` file count. If neither has a line
of that agent, the gate fails open with a ledger reason. A child path whose real target is
outside the session's `subagents` folder (a symlink out) fails open too. The main thread
ignores every sidechain line.

Deny reason, one line:
`AGENT-ROUTING-RELOAD-GATE: Load /agent-routing first (Skill tool), then retry this dispatch. Required once per session and after every compaction.`

### Captains

A T3 Code captain has only T3's own tools: no Skill tool, no file reads. Once this gate denies it
after a compaction, it cannot do what the deny asks. The hook takes a thread for a possible
captain when `ENABLE_CLAUDEAI_MCP_SERVERS` and `ENABLE_TOOL_SEARCH` both equal the string `false`.
For such a thread, and only when the normal check would deny, a `delegate_task` passes if its
`task` holds this line on its own:

`Routing rules: read and follow ~/.golems/current/skills/golem-powers/agent-routing/SKILL.md before you choose a model or start another agent.`

Without it the deny names that line. The routing rules the captain itself needs (which worker,
which model) belong in the captain's own brief.

The two settings are a sign, not an identity: a lead whose owner turned both off gets the same
way through, which is acceptable for a reminder, since its worker still gets the rules. A thread
with one of them or neither, a sub-agent, and the other two dispatch tools are checked as before.
So is a captain whose hook does not see both settings.

## Fail-Open

This is a reminder gate, not a safety gate. Each of these allows the dispatch and appends one
line to the ledger:
- a missing, unreadable or non-regular transcript (a FIFO is opened non-blocking and refused
  at once), or no `transcript_path`;
- a hit on the scan cap: 32 MiB read or 1.5 s, well inside the 5 s manifest timeout;
- ambiguous evidence: an unreadable candidate row (a truncated boundary), a candidate row over
  the 512 KiB line cap (a boundary with a huge preserved list, a padded Skill row), or an
  agent-routing Skill call with no result yet;
- a sub-agent whose own lines cannot be found, or whose file links outside its `subagents`
  folder;
- malformed or oversized (over 256 KiB) hook input, or any internal error.

Only lines that contain `compact_boundary`, `agent-routing`, `"is_error":true` or a
`tool_result` are parsed, and only under 512 KiB. Every tool_result is paired with its call by
`tool_use_id`, so a refusal whose text names no skill (`Permission denied`) is still seen.
A command envelope over the cap counts as a candidate row after the same leading whitespace
the normal parser accepts. Ledger reasons are fixed strings or error codes, never any part of the
hook input or transcript.

Ledger: `AGENT_ROUTING_RELOAD_GATE_LEDGER`, default
`~/.claude/logs/agent-routing-reload-gate-ledger.jsonl`. Denies are ledgered too, so wrong
refusals can be counted. A broken ledger never blocks a dispatch.

## Output Schema

- allow, fail-open, or not a dispatch tool: `{}`
- deny: `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"AGENT-ROUTING-RELOAD-GATE: ..."}}`

## Install

Registered in `scripts/hooks/manifest.json` for the `mbp` and `client` hosts, next to
`reviewer-order-gate`, with `timeout: 5`. The hook installer wires it.

## Run It

```bash
bun test ./skills/golem-powers/agent-routing-reload-gate/evals/
```

Synthetic transcripts in the real Claude Code JSONL shapes are fed to the real hook. With the
hook file absent (`AGENT_ROUTING_RELOAD_GATE_HOOK` pointing nowhere, or master before this
gate), the harness reports the ungated `{}`, so every deny and ledger case fails.

## Known Gaps

- **A load in the same assistant message as the dispatch** may have no result yet when the
  hook runs; that fails open with a ledger reason.
- **A sub-agent's own compaction** counts only when its boundary line carries its `agentId`
  or sits in its own file.
