---
name: agent-routing-reload-gate
description: "PreToolUse guard: T3 dispatches denied until /agent-routing is loaded, once per session and after every compaction. Triggers: agent-routing reload, dispatch after compaction."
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
| A `Skill` tool_use with `skill: "agent-routing"` or `"<plugin>:agent-routing"`, or a typed `/agent-routing` command | allow |
| A `compact_boundary` line | deny, unless the load sits in that boundary's preserved segment (messages the compaction kept verbatim, `compactMetadata.preservedMessages`) |
| The start of the file (never compacted) | deny |

So a session that never compacted needs one load at any point, and every compaction needs a
new one. Not loads: another skill, a lookalike name (`agent-routing-notes`), a sidechain
(sub-agent) line, or the compact summary quoting the command.

Deny reason, one line:
`AGENT-ROUTING-RELOAD-GATE: Load /agent-routing first (Skill tool), then retry this dispatch. Required once per session and after every compaction.`

## Fail-Open

This is a reminder gate, not a safety gate. Each of these allows the dispatch and appends one
line to the ledger:
- a missing, unreadable or non-regular transcript, or no `transcript_path`;
- a hit on the scan cap: 32 MiB read or 1.5 s, well inside the 5 s manifest timeout;
- malformed or oversized (over 256 KiB) hook input, or any internal error.

Lines over 512 KiB (request blobs, tool results) are never parsed; only lines that contain
`compact_boundary` or `agent-routing` are.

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

- **Sub-agent dispatches are unverified.** If a sub-agent's hook payload carries the parent's
  `transcript_path` while its own Skill load goes to its sidechain file, a sub-agent that loads
  `/agent-routing` and then dispatches is judged by its parent's loads. Not checked live.
- **A load in the same assistant message as the dispatch** may not be flushed when the hook
  runs; the deny says to retry, and the retry passes.
