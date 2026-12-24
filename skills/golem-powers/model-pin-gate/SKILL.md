---
name: model-pin-gate
description: "PreToolUse guard: unpinned spawns from any seat and sub-apex Fable targets block. Triggers: model pin, Fable seat, spawn."
disable-model-invocation: true
---

# Skill: Model-Pin Gate

> Every spawn pins its model explicitly (canon #5); a non-default model such as Fable is used only by explicit per-invocation selection, never inherited. Routing: see `/agent-routing` § Routing rules (SSOT).

## What It Is

`model-pin-gate` is a Claude Code **PreToolUse** hook for `Task|Agent|Workflow`
and, with the prepared settings matcher, cmux `spawn_agent`, `dispatch_to_agent`,
legacy repoGolem pane launches, and T3 `delegate_task`, `t3_thread_launch` and `create_threads`
(both `t3-code` and `t3_code` MCP names). `t3_thread_send` is a follow-up, not a spawn, and is not matched.
It reads the current session's recent assistant model from `transcript_path` with
a bounded tail read. It also honors explicit apex-seat identifiers
(`orchestrator`, `orc`, `skillcreatorLead`) when a caller deliberately targets
Fable.

The hook enforces Etan's fleet model policy:

| Spawn surface | Verdict |
|---|---|
| `Agent` or `Task` without `tool_input.model`, from any seat (an unreadable seat model included); an alias such as `modelName` does not pin, though the Fable rules still read it | BLOCK: `MODELPIN_AGENT_UNPINNED` |
| `delegate_task` whose `target` lacks `providerInstanceId`, `model` or an effort option in `options`, from any seat | BLOCK: `MODELPIN_SPAWN_UNPINNED` |
| `t3_thread_launch` whose `modelSelection` lacks `instanceId` (or the legacy `provider`), `model` or an effort option | BLOCK: `MODELPIN_SPAWN_UNPINNED` |
| `create_threads` where any one thread's `target` lacks one of the three; the refusal names that thread by index and title | BLOCK: `MODELPIN_SPAWN_UNPINNED` |
| a target that is present but unreadable (a non-JSON string, null, a list) | counts as unpinned |
| a `target` or `modelSelection` sent as JSON text | parsed once at the entry; every rule, the Fable ones included, sees the object |
| a Fable seat's `delegate_task` whose target is JSON text | BLOCK: `MODELPIN_DELEGATE_UNPINNED`, as before; only a Fable target from an authorized apex lead gets the object's answer |
| a transcript that cannot be read | the Fable-seat rules are skipped with an advisory; every other rule still runs and can refuse |
| a model the latest `standards/evidence/t3-catalogs-*.json` lists on that instance with no effort option on any Mac | PASS without an effort option |
| `Agent`, `Task`, or `Workflow` explicitly targeting Fable from a non-apex seat | BLOCK: `MODELPIN_FABLE_BELOW_APEX` |
| cmux `spawn_agent`, `dispatch_to_agent`, or `new_split` targeting Fable from a non-apex seat | BLOCK: `MODELPIN_CMUX_FABLE_TARGET` |
| explicit Fable target from `orchestrator`, `orc`, or `skillcreatorLead` | PASS for separate seats |
| explicit non-Fable model (`opus`, `sonnet`, `haiku`, or another explicit non-Fable model) | PASS |
| `Workflow` script with `agent(` calls and fewer `model:` pins than `agent(` calls | ADVISORY: `MODELPIN_WORKFLOW_AGENT_MODEL_ADVISORY` |
| `Workflow` script with unpinned `agent(` calls, after `WEEKLY_RESET_AT` (2026-09-06T02:05Z = ~05:05 IDT, Etan 8A) | FLAG: `MODELPIN_WORKFLOW_AGENT_UNPINNED` |
| `Workflow` script pins Fable, apex seat, before `WEEKLY_RESET_AT` | ADVISORY: `MODELPIN_FABLE_IN_WORKFLOW` (Etan 2026-09-05 amnesty) |
| `Workflow` script pins Fable, any seat, after `WEEKLY_RESET_AT` | FLAG: `MODELPIN_FABLE_IN_WORKFLOW` (07-18 law) |
| `Agent`/`Task` pins Fable from an apex seat, before / after `WEEKLY_RESET_AT` | ADVISORY / FLAG: `MODELPIN_FABLE_SUBAGENT` |
| `Agent`/`Task`/`Workflow` targets Fable from a non-apex seat (any date) | FLAG: `MODELPIN_FABLE_BELOW_APEX` |
| `Workflow` script with enough `model:` pins | PASS |
| unrelated tools, malformed payloads (no `tool_input` object, `create_threads` without a `threads` list) | PASS fail-open |

A missing-pin refusal (`MODELPIN_AGENT_UNPINNED`, `MODELPIN_DELEGATE_UNPINNED`, `MODELPIN_SPAWN_UNPINNED`)
lists every missing field as the exact path to add (`target.model: "<model>"`,
`modelSelection.options.<effort option>: "<level>"`) and never names a model, from a Fable seat too.
Effort counts under any of the option ids the T3 catalogs use: `effort`, `reasoningEffort`,
`reasoning_effort`, `reasoning`, `thought_level`, `thinking_level`, given as an object or as
`[{id, value}]`. `Agent`/`Task` are not asked for effort: the Agent tool leaves effort to the user.
`Workflow` is unchanged.

The Workflow path is intentionally heuristic and advisory-only. It counts
`agent(` occurrences versus `model:` occurrences and does not attempt full
JavaScript parsing inside a 500ms hook.

Owner-requested advisor routing: see `/agent-routing` § Lead Topology #8.

## Dispatch check

The same hook checks every T3 `delegate_task` call (`src/dispatch-check.mjs`). It reads the tool input and the brief the task names, nothing else.

| The call | Result |
|---|---|
| `target.options.serviceTier` is set and not `default`, or `target.options.fastMode` is `true` | refused |
| the target is Codex (`driverKind` `codex`, or an instance id `codex` or `codex-*`) with no `serviceTier` | refused |
| the task says `Read and follow <absolute path>.md`, has no `target.environmentId`, and that file does not exist here | refused |
| neither the task nor its brief, when the hook can read it, says where to report, or `title` has no seat prefix | one-line note to the calling agent, never refused |
| a `Kind: speed` or `Kind: defect` line, at the start of a line and outside code fences, with no real `Step 0:` (what is measured on the unmodified code first) or `Equal output:` (how unchanged output is shown) line; no `Kind:` line on a `role: "implementation"` call is only a note | refused; never asked of `role: "review"`. Task and brief lines count together; with a brief it can't read, only a kind stated in the task is judged |

A refusal names the field and the value to pass.

- **Why Codex must state its tier.** T3 passes the parent's options on only when the child has the parent's provider instance and model. This hook runs only in Claude, so a Codex child never inherits one; it gets the tier set in the Codex config.
- **Which path counts.** Only the task's first `Read and follow`. It must start a line or sentence, before any code fence, and the text must end right after the path: a full stop, a blank line or the end of the task. A comma, any further word or a next line that carries on makes it unclear, and unclear is allowed. Also allowed: a placeholder, a relative path, a path the task names twice, a path the hook has no permission to look at, and any task that says create, write, save or generate before the phrase, since the worker may make the file first.
- **When the report note stays quiet.** The hook can't tell whether a brief it doesn't read has a report line. So it gives no report note when the brief is on the other Mac, when it can't read the brief, or when the task names any other `.md` file.
- **Errors.** A call the check can't read is allowed with a note. The model check and this one run separately, so one failing never hides the other's refusal. On a blocked call the reason also carries the notes and says if the model check could not run, because the reason is the field Claude Code documents as reaching the agent.
- **No owner exception.** No existing gate carries one for a dispatch, so elevated service the owner asked for is refused too.

## T3 seat identity

T3's Claude adapter supplies `T3CODE_THREAD_ID` in the Claude process environment
and starts the SDK at the thread cwd. The wrapper passes that environment id and
its actual cwd separately from tool input. For T3 sessions, payload/input seat
claims and Fable-model inference grant no authority. A lead requires a nonempty,
non-`thread:delegated-task:` id, equal canonical payload/process cwd, and a `.git`
directory at one of the exact apex checkout roots mapped in the detector.
Linked worktrees have a `.git` file and
are refused; arbitrary root checkouts and unknown sessions gain no apex status.
Missing filesystem evidence grants no T3 lead privilege.

These roots mirror the existing APEX_SEATS and fleet registry, not every T3
project. This is a same-user policy guard, not authenticated thread identity:
a worker with arbitrary shell access can change cwd and environment and run the
hook manually. An unprefixed delegated session deliberately launched at an apex
root is also indistinguishable here. T3 state/lineage authentication is not
claimed. Owner intent is enforced by routing instructions, not inferred from a
tool's task text. `detectModelPin(payload, context)` accepts trusted wrapper
context for deterministic replay; payload fields cannot supply it.

## Hook Contract

Input is the Claude Code PreToolUse stdin payload:

```json
{
  "hook_event_name": "PreToolUse",
  "transcript_path": "/path/to/transcript.jsonl",
  "tool_name": "Agent",
  "seat_id": "skillcreatorWorker",
  "tool_input": { "model": "opus", "prompt": "..." }
}
```

Output schema:

- allow: `{}`
- block: `{"decision":"block","reason":"..."}`
- advisory: `{"systemMessage":"..."}`
- dispatch note: `{"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":"..."}}`

The hook is local-only: no network, no BrainLayer, no subprocesses, bounded
stdin/transcript reads, and fail-open on malformed input or internal errors.
Caught failures emit a visible advisory that the check could not run; the action
is still allowed and exception details are omitted. A transcript that cannot be
read is the exception: it hides only the seat's model, so the rules that do not
need the seat still run on the original payload and can refuse.

`install-snippet.json` pins the absolute Node path:
`$HOME/.nvm/versions/node/v22.22.0/bin/node`.

## Run It

```bash
bun test ./skills/golem-powers/model-pin-gate/evals/
python3 skills/golem-powers/model-pin-gate/evals/run_suite.py
```

Programmatic: `import { detectModelPin } from "./src/model-pin-gate.mjs"` →
`detectModelPin(payload)` returns `{ verdict, seatModel, tool, violations, advisories }`.

## Stated Limits

- The Fable-seat rules depend on a recent assistant `model` field in the
  transcript. The missing-pin rules do not: they refuse from every seat.
- The hook is offline and cannot read the live catalog. Which models take no
  effort option comes only from the newest checked-in catalog snapshot,
  found from the hook's own real path. A model added since that snapshot, or a
  hook copy with no snapshot beside it, gets no exemption and must name an
  effort option. The option ids it accepts are a fixed list; a provider that
  adds a new effort id needs it added here.
- The gate checks that an effort option is present, not that its value is one
  the model accepts; T3 checks that.
- Codex seats have no model-pin-gate entry. A Codex seat reaches `delegate_task`,
  `t3_thread_launch` and `create_threads` without this gate.
- Separate-seat Fable targets require an apex identifier outside T3, or the T3
  identity checks above. T3 delegates always require T3 identity; legacy seat
  claims and transcript inference cannot authorize an explicit delegate target.
- Workflow checks are advisory-only by design. They are a cheap reminder to pin
  each `agent()` call and avoid brittle parsing in a hot hook path.

For Fable-seat delegates, only `target.model` counts as an explicit pin. Missing
provider, claudeAgent, claude-eval, and unknown instance aliases require it: the
hook has no dynamic provider catalog and treats unknown aliases as potentially
Claude-backed. Known Codex, Cursor and Antigravity instance names keep their
other-provider behavior. A missing transcript model still limits inheritance
detection as described above.

A nested `claude -p` inherits T3CODE_THREAD_ID and cwd from a T3 lead, so those
signals alone cannot distinguish it from that lead at an apex root. A real
nested CLI started with entrypoint `t3-code` retained that value in its
SessionStart hook. CLAUDE_CODE_ENTRYPOINT therefore does not distinguish that
nested CLI from the parent, and is not used as an authority check. A nested CLI
at an apex root may still gain the parent's cmux seat privilege; the same-user
policy limitation remains.
