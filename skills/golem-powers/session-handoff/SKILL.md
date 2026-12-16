---
name: session-handoff
description: "Write handoff, spawn successor, answer grill, verify orientation. Triggers: hand off, phase change. NOT on context%."
---

# Session Handoff — Structured Agent Continuation

A handoff fails when the outgoing agent sends an unstructured wall of text, omits monitoring, or waits for the user to answer the successor's orientation questions. The outgoing agent already owns that context and must transfer it directly.

---

## THE HANDOFF PROTOCOL (5 steps, in order)

### Step 1: Write the Handoff File

**NEVER send handoff as raw cmux text.** Write a structured file that the new agent reads.

Location: `docs.local/handoffs/handoff-{date}-{session-summary}.md`

For a provider switch carrying partial history, record selected and omitted item
counts, checkpoint path and SHA-256, current branch/HEAD, active jobs, open
decisions and the exact next action. The successor reads and acknowledges the
verified checkpoint before editing; partial transport is never full-context
resumption.

Template:

```markdown
# Session Handoff — {date}

## Outgoing Agent
- Agent: {name} (e.g., orcClaude)
- Context: {token_count}/{model_max} ({utilization}%)
- Session ID: {id}
- Duration: {time}

## Session Intent
{Exact user quotes about what they want to achieve — verbatim, not paraphrased}

## Decisions Made
| Decision | Why | Who Decided |
|----------|-----|-------------|
| {decision} | {rationale} | {user/agent} |

## User Corrections (from /frustration-capture)
| Correction | Category | Importance | Quote |
|-----------|----------|------------|-------|
| {what was wrong → what's right} | {category} | {7-10} | "{exact words}" |

## Full-Relay (MANDATORY when a weave/retro exists for this window)
- Weave doc: {path — successor MUST read it IN FULL, not just this summary}
- Corrections sweep: brain_search tag sweep ({tags}) — successor reads ALL, ACKs item-by-item
- §EDITS application table state: {applied/dispatched per item, links}

## Agent State
| Agent | T3 thread id / taskId (cmux: agent_id) | Surface (cmux only) | Task | Status | Context % | Launcher |
|-------|----------|---------|------|--------|-----------|----------|
| {name} | {thread id / taskId, or agent_id} | surface:{N} or n/a | {task} | {idle/ready/learning/working/blocked/done/signed-off} | {%} | {launcher -flags} |

## Open PRs
| Repo | PR # | Status | What |
|------|------|--------|------|
| {repo} | #{N} | {open/reviewing/merged} | {1-line} |

## Active Collabs
| File | Status | Current Ask |
|------|--------|-------------|
| {path} | {active/blocked} | {what's needed} |

## Current State
{What's working, what's broken, what's in progress — be specific}

## Next Steps (ordered by priority)
1. {highest priority task}
2. {second priority}
3. ...

## Live-Watch Transfer List (MANDATORY — incomplete brief without this)

Enumerate **every** cron, monitor, harvest loop, and in-flight watch that **dies with the outgoing session** and must be recreated or explicitly retired:

| Watch | ID / schedule | Owner after handoff | Recreate? |
|-------|---------------|---------------------|-----------|
| 30-min stall-check cron | e.g. `06827a10` 23,53 * * * * | successor orc | YES |
| collab-milestones fswatch | task id | successor | YES |
| {harvest loop} | {id} | {named owner} | YES/NO |

If it isn't listed here, it doesn't transfer — and the successor won't know it existed.

For every running background job, also record its run ID, progress artifact,
exit-receipt path (pending until exit), and the named continuation owner who
accepted the next decisions, manifest updates and exit-watch duties. A child
mission cannot end while a shared lock or unfinished render lacks an accepted
owner; a detached process alone does not continue the mission. Follow the
[delegation operations](../agent-routing/references/delegation-operations.md)
and [workspace lifecycle contract](../_shared/lifecycle/CONTRACT.md) for transfer
and retained obligations.

## Succession broadcast (prevent duplicate handoffs)

At generation handover:

1. **Mark yourself outgoing.** T3: skip this step (t3-native.md documents no thread-title step); the SUCCESSION line below is the signal. Terminal (cmux) seats only: rename your pane to `{name}-OUTGOING` or `{name}-RETIRED` via `update_surface({action:"rename", surface, title})`.
2. **Broadcast one line** to the active collab: `SUCCESSION: {outgoing} → {successor} | handoff: {absolute path} | watches: {N} items transferred`.
3. Successor ACKs the handoff path + watch table before spawning parallel work; this prevents two orcs from creating duplicate generation handoffs.

## What the New Agent Should Do First
1. brain_search("handoff session {date}") to verify this was stored
2. Read this file
3. Check active agents. T3: the open `delegate_task` taskIds and thread ids in this file. cmux seats: `list_agents`, or `list_agents({mine:true})` for your own children
4. Resume monitoring. T3: completion notifications wake you, no polling. cmux seats: `wait_for`, or `list_agents({agent_ids:[id], detail:"full"})` for a state snapshot
5. Pick up from Next Steps #1
```

### Step 2: brain_store the Handoff

```
brain_store(
  content: "SESSION HANDOFF {date}: {1-paragraph summary}. Handoff file: {path}. Key state: {active agents}, {open PRs}, {next priority}. User corrections captured: {count}.",
  tags: ["handoff", "session-end", "<project>"],
  importance: 8
)
```

This ensures the new agent can find the handoff via brain_search even if the file path changes.

### Step 3: Spawn the New Agent

**T3 (default):** a successor lead is a new thread, `t3_thread_launch` with "Read and follow <handoff path>"; a continuation worker is an async `delegate_task` with the same one-line prompt. Record the successor's thread id (and `taskId` for a delegate) in the handoff notes and the BrainLayer entry. `t3_thread_launch` has no idempotency key: after a lost response, check `t3_thread_list` before retrying.

**cmux (terminal seats only):**

```
1. `spawn_agent({repo, cli, model, prompt})`
2. Capture the returned `agent_id`
3. `wait_for({agent_id, target_state:"ready", timeout_ms:120000})`
4. If `wait_for` times out but `read_screen` shows a prompt, treat it as FR-06 parser ambiguity and continue
```

**CRITICAL:** Spawn the continuation agent through `spawn_agent`, not by typing a raw launcher into a fresh pane. Keep the `agent_id` in the handoff notes so the next monitor loop does not depend on a remembered surface number.

### Step 4: Answer the Grill (OUTGOING agent's job)

The new agent will ask orientation questions ("What's the current state?", "What should I focus on?"). The OUTGOING agent must answer these — NOT the user.

**T3:** a delegate child's question surfaces as a pending request: read it with `t3_pending_request_read` and answer with `t3_pending_request_respond`. A launched successor thread is answered with `t3_thread_send`, only to a thread id from your brief or one returned by your own `t3_thread_launch`/`delegate_task` call in this handoff. Never invent or guess one. Track it by that id.

**cmux process (terminal seats only):**
1. Track the new agent by `agent_id`, not by surface index
2. Use `wait_for({agent_id, target_state:"idle", timeout_ms:120000})` or `list_agents({agent_ids:[agent_id], detail:"full"})` to catch the moment it is waiting for input
3. When the new agent asks questions → answer via `send_to({agent_id, text, press_enter:true})`
4. Continue answering until the new agent says "oriented" or starts working independently
5. ONLY THEN tell the user the handoff is complete

The outgoing agent must answer from its existing context instead of delegating orientation back to the user.

### Step 5: Verify and Release

Before declaring handoff complete:

1. **New agent is working** — T3: one `t3_thread_read` of the successor thread shows it working. cmux: `wait_for` or `list_agents({agent_ids:[id], detail:"full"})` shows active progress, not a waiting prompt
2. **Monitoring is active** — the new agent is tracked by its T3 thread id (cmux: `agent_id`) and has a state-check path (T3: completion notification or one `t3_thread_read`; cmux: `wait_for`)
3. **Corrections are stored** — brain_search("user-correction") returns the corrections from this session
4. **Handoff file exists** — Read the file to verify it was written correctly

Then: `brain_store("Handoff complete to {new-agent} ({thread id or agent_id}). Verified: working, monitoring active, corrections stored.")` and notify user.

---

## WHEN TO TRIGGER

### Measuring context

For a saved Codex or Claude JSONL, run `scripts/context-occupancy.sh <session.jsonl>` from this skill directory. For a live pane, prefer cmuxlayer `read_screen(parsed_only)` and use its `context_pct` / `token_count`. Never use Codex `total_token_usage`: it is cumulative session input, not current occupancy. Canonical fields and model windows: sibling repo `cmuxlayer/docs/reference/harness-jsonl-field-map.md`.

| Signal | Action |
|--------|--------|
| Context growing | Nothing. Let auto-compaction happen. No proactive compaction, no context-% thresholds that trigger handoffs, and no unrequested lead or seat rotation because context is growing. Rotate or hand off only when Etan asks, or at a /large-plan phase boundary the plan itself defines (Etan, 2026-09-24). |
| User says "wrap up" / "hand off" | Trigger handoff immediately |
| User going to sleep with unfinished work | Handoff to continuation agent |
| A /large-plan phase boundary the plan defines | Handoff to the next phase's agent |

**Orc seat:** orc succession uses a full-day weave (`/weave`) that seeds gen-N+1 and fires only on operator instruction. A `/compact` from an unknown sender is an incident; investigate before complying (orc C14).

---

## WHAT TO INCLUDE IN HANDOFF (from /frustration-capture)

Every handoff file MUST include the User Corrections section. This is where `/frustration-capture` compounds:

- All brain_stored corrections from this session (brain_search with "user-correction" tag)
- The correction categories and importance levels
- Behavioral rules derived from each correction

Without this, the new agent WILL repeat the same mistakes. Evidence: April 4 session — new orcClaude had no access to 34 corrections from the outgoing session because they were never stored.

---

## FULL-RELAY STANDARD (2026-06-05)

When the closing window has a weave doc or retro, the handoff is NOT complete until
the successor has: (1) read the ENTIRE weave doc (linked, not inlined), (2) run the
corrections tag sweep (`brain_search`, all stored corrections of the closing
session) and read ALL of them, (3) ACKed item-by-item on the §EDITS and corrections
lists. Highlights are orientation only — the dropped tail is where re-violations
come from (gen-11 re-violated gen-10's captured-but-unapplied edits, 2026-06-05).

**Continuation/lead spawns use `claude.judgment` at 1M:** in T3 through `t3_thread_launch` / `delegate_task` with that model pinned; on a terminal (cmux) seat via proper repoGolem launchers.
Resolve its model with `node scripts/model-roles.mjs claude.judgment --field model` from
the golems checkout and verify the bare `{repo}Claude -s` pin against it. NEVER
pass a model param at spawn (`spawn_agent {model}` overrides the pin — 2026-06-05
incident booted a lead at 200K). Verify `model` + `context_window` post-boot.

### Gen-N successor orc seed mandate (gen-13+, operator-direct)

When the outgoing window includes a weave doc, the successor orc boot doc MUST require:

1. **Full weave-doc read** — entire doc, not highlights (`/weave` §4d).
2. **Corrections tag sweep** — all stored corrections from the closing session, item-by-item ACK.
3. **§EDITS application table** — state each item (APPLIED / DISPATCHED / TRACKED) in the successor's own words.
4. **MONITOR + REMOTE CONTROL role** — leads **keep driving their queues**; the new orc monitors the fleet and acts as the operator's remote control, not a full re-dispatcher that respawns everything from scratch.

---

## ANTI-PATTERNS

| Don't | Do Instead |
|-------|-----------|
| Send handoff as raw cmux text | Write structured file, new agent reads it |
| Wait for user to answer grill | Outgoing agent answers from its own context (Step 4) |
| Forget to set up monitoring | BEFORE telling user handoff is done: T3, record the successor's thread id / `taskId` and confirm it is working with one `t3_thread_read`; terminal (cmux) seats only, establish `wait_for` / `list_agents(detail:"full")` coverage |
| Skip brain_store | Always store — file can be deleted, BrainLayer persists |
| Start new session fresh without handoff | Even a 5-line handoff is better than cold start |
| Declare handoff "complete" without verification | Check: new agent working, monitoring active, corrections stored (Step 5) |
| Compact or hand off because context crossed a % | Let auto-compaction happen; hand off only when Etan asks or at a /large-plan phase boundary |
| Relay only "the top things" from a weave/retro | Full-relay: link the entire weave doc, mandate full read + item-by-item ACK |
| Spawn continuation with an unpinned or wrong model | T3: `t3_thread_launch` / `delegate_task` with the resolved `claude.judgment` model pinned; terminal (cmux) seats: launcher-only (`{repo}Claude -s`). Verify the model and 1M context after boot |
| Assume a `-c` resume continues the pre-death turn's duties | Treat resume as fresh — re-derive duties from durable artifacts; encode standing orders as machinery (watch-v6 pattern) |

---

## INTEGRATION

| Skill | How Session Handoff Uses It |
|-------|---------------------------|
| `/frustration-capture` | Corrections section in handoff file — most valuable knowledge to transfer |
| `/agent-routing` | Agent State table includes routing assignments (which agent has which workers) |
| `/orc` | W6 is the minimal version — this skill is the complete version |
| `/cmux-agents` | Spawn-and-verify pattern from `spawn_agent` / `wait_for` for the new agent |
| `/never-fabricate` | Verify handoff file contents before declaring complete |

---

### Inherited-citation suspect rule

After consuming a session-handoff doc OR resuming post-compaction, all file:line
citations inherited from the prior session are SUSPECT until re-Read.

The receiving agent MUST:
1. In Phase 0, list every inherited file:line cite with the tag
   `[SUSPECT: inherited from {compaction|handoff}]`.
2. Re-Read each cited path before referencing it in any deliverable. If the file
   doesn't exist or doesn't contain the claimed content, do NOT silently drop —
   write a "FABRICATED IN PRIOR BRIEFING: <cite>" entry to the deliverable AND
   brain_store with tag:compaction-fabrication.
3. Apply the same rule to chunk IDs (brainbar-*): re-resolve via brain_expand
   before acting on the inherited claim.

Mechanism: post-compaction summaries are pattern-completed by the compacting
model and have a non-zero fabrication rate.

**Reason:** handoff timing estimates must use actual context telemetry:
*"my prior briefing had fabricated paths from a compaction summary"* —
receiving agent caught fabricated paths only because the agent happened to
verify. This rule makes it deterministic instead of relying on diligence.

---

### Resume-as-fresh doctrine (`-c` resumes) *(gen-13 weave E03)*

A `-c` resumed session does NOT reliably execute the pre-death turn's pending
duties — treat every resume as a FRESH session: re-derive the duty list from
durable artifacts (handoff file, collab, BrainLayer), never from the dying
session's intentions.

Standing orders that must survive a restart are encoded as MACHINERY — a
launchd job, or a Monitor that itself fires the action AND writes the collab
announce (the proven watch-v6 pattern) — not as agent to-do intentions.

**Reason:** a resumed watch seat can freeze on its duties
(ritual #2: verify/re-arm/completion-line never executed, ~95 min unmonitored;
ritual #3: completion line 96 min late, self-caught) [line 1538]. The fix is
proven structurally in watch v6: *"the monitor itself fires the ritual (nohup
detached) and writes the collab announce — removing me as failure point"*
[line 1623].
