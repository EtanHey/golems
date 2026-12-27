---
name: large-plan
description: "Invoke before any git/gh and before starting another agent (delegate_task, new thread, sub-agent): make a plan, plan next steps, lead kickoff, feature batch, multi-PR; dispatch a worker, send a brief, fan out."
---

# /large-plan

**Invoke as:** `/large-plan` (single segment).  
**Source:** `$HOME/.golems/skills/golem-powers/large-plan/` (symlinked at `~/.claude/skills/large-plan`).

> Fleet law: canon #2 owns PR-loop validity and canon #7/#8 own collab/lead-routing law. This skill keeps plan scaffolding, phase routing, collab file mechanics, adapters, and evaluator gates.

> Scaffold folder-based plans with phase folders, execute them through the branch-PR-review cycle, and coordinate async agent collaboration.

## Kickoff contract

- Lead launch instructions live in `/agent-routing` § Service tier and placement: "Read and follow <repo>/LEAD.md and the global LEAD.md" (`~/.codex/LEAD.md`).
- **Claude seats:** invoke `/large-plan` with the Skill tool before the first plan action of a lane: making a plan, planning a feature batch or next steps, or kicking off a lead. Make it the first tool call, before any git/gh/grep orientation.
- **Codex seats:** read this SKILL.md body (a file read) before that action; Codex has no Skill tool.
- In the first message for a PR worker, put pre-read restrictions first, then the absolute assignment path and exactly one workflow from the child's machine. The kickoff brief selects [implementer](workflows/implementer.md) or [reviewer](workflows/reviewer.md). The worker must read the selected file before work or a verdict and load `/large-plan`, `/agent-routing` and `/pr-loop`. Keep QA, phase evaluation and research on their own routes.
- Standing ask: "Once its PRs land, invoke the updated skills at the start of each plan, dispatch or PR action." (Etan 2026-10-18, via orc collab)

## Before every dispatch
Check this at each dispatch, not only at scaffold time: a lane added later counts the same as a planned round.
When a worker, lane or sub-agent is already running, or this turn dispatches 2+:
1. `collab.md` exists at the plan root. If not, write it now from [workflows/collab.md](workflows/collab.md); a short plan's collab is a few lines.
2. This brief contains `Report to <collab path>, not to the lead thread.`
3. STATUS.md lists the new lane.
4. Validate the brief against the assignment: implementer/provider, model/effort, dependency base/head, writable outputs and report path. Record completed reviews as `rounds=0` until one occurs; distinguish the planned reviewer from an observed reviewer. Every consequential technical premise cites the inspected source/head or is labelled HYPOTHESIS with its deciding check. Implementers challenge unsupported constraints before coding; the lead corrects the premise.
Done = all four are true before the `delegate_task` / `t3_thread_launch` / `Agent` call. Otherwise, don't dispatch yet.

**Every worker, always (a first single worker too):** the dispatched thread's `title` starts with the seat prefix (e.g. `skillcreator-w93`). Follow [the thread grouping rule](../agent-routing/references/t3-native.md#thread-groups) for active top-level workers. The brief's LAST step is on the worker's own thread: `t3_thread_organize` settle (its own `threadId`) if its work is merged or handed back, or snooze to a stated time if its PR is still open. Its DONE line says which (`Thread: settled` or `Thread: snoozed until <ISO>`).

Unrelated work for a running lane goes in the shared plan with an owner and trigger; corrections, retries and findings for its active behaviour stay with that worker. An urgent interruption names the priority change and checkpoints the current head, next step and resumption owner.

## At every turn end (lead)
Before ending a turn, and before any extended wait, on EACH Mac (`environmentId` for the other one): `t3_thread_list {allProjects: true, settled: false, snoozed: false, includeSubagents: true, titleContains: "<seat prefix>"}`, following `nextCursor` until it is null. Delegated children count as subagents, so `includeSubagents: false` hides exactly the threads Etan sees idle; the prefix is why every dispatched title carries it (an older owned thread without it: settle or retitle it once). Every listed thread that is not running gets dealt with now, through the `/agent-routing` § T3-native dispatch #4 sequence (verify and harvest its docs.local, apply [schedule cleanup under t3-native § 4](../agent-routing/references/t3-native.md#4-on-wake-verify-relay-settle), `task_cancel`, `unwatch_pull_request`, then settle with its explicit `threadId`), or is snoozed to when it is next needed, with the reason in the plan. A thread Etan snoozed himself is left alone (#7 there). Scheduled-task threads snooze themselves to their next run (#10 there). The sweep covers every project you manage: advance or close each actionable idle thread you own there, but a lead whose DONE or CLOSED awaits your verification is not idle ([collab.md § Status and wakes](workflows/collab.md#status-and-wakes) item 7).

Before calling the queue converged, give every unfinished mandatory item an accountable owner and a next action tied to an authoritative event. Zero running children with ready mandatory work means act on that work, not convergence.

Also list owned snoozed threads (`snoozed: true`, same scope and pagination). Check their timed duties against the plan's wake sources below: a thread snoozed to a duty's time without its scheduled task or timed send is a miss to fix now. Arm that wake before ending the turn; leave the owner's own snoozes alone.

**Then your own thread.** If, after that sweep, nothing of your own is running (no running child, no background command of yours, no watcher armed for a result you still need), snooze your own lead thread to the earliest thing you expect (a child's ETA, a scheduled check, a stated deadline). On T3 seats: `t3_thread_organize {action: "snooze", threadId: <your own threadId>, snoozedUntil: <ISO>}`. Your standing addressed-mail waiter (canon #7; `/collab-monitor`) is neither of those exclusions: it never keeps you awake, and it stays armed. Snooze is sidebar state, not a wake: write the snooze time, the reason and your owned wake source (that mail waiter, or a schedule) in the plan. Snooze is not wake evidence ([waiting policy](../pr-loop/references/review-loop.md#waiting-policy-no-polling-turns)). If Etan snoozed your thread himself, leave it as he left it (#7 there). Never settle your own lead thread: the seat stays open. (Etan, 2026-11-27, via orc.)

**A timed duty needs a timed wake.** Before ending a turn that owes a reading, publish or cutoff at a set time, arm a T3 `schedule_task` for that time with the duty as its prompt, or arrange a send at that time from a seat that will be awake (for example, the orchestrator's own schedule). Record which scheduled task or sending seat and its wake source carries each timed duty in the plan. A standing mail waiter alone does not arrange that send. A snooze may accompany the wake for the sidebar; its ending starts no turn and never carries the duty.

## Quick Actions

| What you want to do | Workflow |
|---------------------|----------|
| Plan any visible front-end change | [workflows/ux-ui.md](workflows/ux-ui.md) |
| Create a new plan from a description | [workflows/scaffold.md](workflows/scaffold.md) |
| Execute the next phase in a plan | [workflows/execute-phase.md](workflows/execute-phase.md) |
| Start async collab on a phase | [workflows/collab.md](workflows/collab.md) |

---

## Available Scripts

| Script | Purpose | Usage |
|--------|---------|-------|
| `scripts/scaffold-plan.sh` | Create folder-based plan structure | `bash scripts/scaffold-plan.sh <plan-dir> <plan-name> <phase-count>` |

---

## Core Concept

ALWAYS use `/large-plan` for planning, including short work. A short plan is a few lines with the same skeleton: Goal, Time, Round, Tools (model, effort and why), Steps, Depends On, Status, and verification. Keep it inline or in one plan file; phase folders are for larger work.

Before ranking a batch, reconcile the active cycle, actual assignees and unfinished parent/design dependencies; implementation-ready unassigned work does not displace required assigned work. Delivery estimates name their endpoint and whether review, CI, external approval and installation waits are included. Close them with observed start/end clocks and separately summed active work; a missing end stays unpaired. Calibrate only from comparable paired estimates.

A plan that dispatches Codex keeps the daily one-line Codex count in its STATUS.md: `/agent-routing` § Codex seats, rule F.

When planning phases for any visible front-end change, read [workflows/ux-ui.md](workflows/ux-ui.md) and name every stage in the plan, even while app details are pending.

Cut PRs by tryable behaviour under canon rule 9, including the behaviour's tests, proof and docs. Line and commit counts do not define a slice. Fix same-behaviour defects in the open PR; unrelated defects get a new PR. An audit inside an authorized repair task does not close on a findings list: before closing it, give each actionable defect an implementation owner (routed under `/agent-routing`) and a user-visible acceptance check, staying inside the repair's authorization.

Each slice of a multi-PR plan declares its invariant test: name the behavior that must hold and the test command or case that proves it before READY. For each phase acceptance, name its public caller and a broken call-site variant the check must reject; a predicate-only check cannot close a phase if that caller can bypass it. Fill this in even when using the scaffold script or workflow templates.

The plan reports chain span as its convergence metric: elapsed time from the first PR opening to the last merge in the linked fix chain, excluding unmerged roots and dependabot bundles, with stack and follow-up links reported separately. An unmerged root has no completed chain span; report it as pending rather than zero. Keep per-PR time alongside it.

Run `node scripts/pr-chain-span.mjs EtanHey/golems --since ISO --until ISO` to produce chain-span and per-PR latency metrics (p50/p90).

Large plans are folder-based: one folder per phase, each containing a README.md (steps) and findings.md (shared knowledge). A main README.md acts as the index with a progress table and routing.

```
plan-dir/
  README.md              # Index: progress table, routing, execution rules
  collab.md              # Created when parallel phases exist (see below)
  phase-1-name/
    README.md            # Steps for this phase
    findings.md          # Shared knowledge room (agents write here)
  phase-2-name/
    README.md
    findings.md
  ...
```

### Execution Decision: Sequential vs Parallel

For large or heavy plans, run `/plan-council` on the authored plan before execution begins.

**EVERY plan must decide this at scaffold time.** Analyze the dependency graph:

```
Phases with NO cross-dependencies  →  Parallel (collab.md + multiple agents)
Phases that depend on each other   →  Sequential (execute-phase, one at a time)
Mixed                              →  Rounds (parallel within round, sequential between rounds)
```

Alongside dependencies, name shared mutable files, generated schemas and resettable databases. Serialize conflicting writers while disjoint/read-only work proceeds. Before dependent fixtures start, a reset resource needs one owner and an announced reservation interval; without it those phases stay blocked.

**Decision tree:**
1. Draw the dependency graph from phase `Depends On` fields
2. Group independent phases into **rounds** (phases in the same round can run in parallel)
3. If ANY round has 2+ phases → create `collab.md` at plan root
4. Add `## Execution Strategy` to the main README.md showing rounds and parallelism

Example:
```markdown
## Execution Strategy

| Round | Phases | Mode | Agents |
|-------|--------|------|--------|
| 1 | Phase 1, Phase 2 | **parallel** (collab) | brainClaude, golemsClaude |
| 2 | Phase 3 (depends on 1+2) | sequential | mainClaude |
| 3 | Phase 4, Phase 5 | **parallel** (collab) | brainClaude, golemsClaude |
```

When a round has parallel phases, the orchestrator dispatches through its harness branch. In a T3 thread the default is **T3-native execution** (next); the numbered steps under **cmux adapter** apply to visible pane fleets outside T3.

### T3-native execution (default in T3)

"No polling turns. No collab-monitor wakes in Codex, and no "watch #410" loops. Use T3 completion notifications or a single bounded check. Mechanical polling or rebases go to [`codex.subagent.mechanical`]." (Etan 2026-10-18, via orc collab)

1. **Dispatch:** each phase or PR is its own `delegate_task` child. Lifecycle (discover, dispatch, review rounds, PR linking): [agent-routing/references/t3-native.md](../agent-routing/references/t3-native.md). Who does which role: `/agent-routing` § Routing rules (SSOT). Pass the plan and `collab.md` by absolute path, and retain each `taskId`, accepted brief path and artifact destination in the plan. A brief without an accepted task is `not-dispatched`. Dispatch and steering receipts distinguish accepted, queued, submitted, read and acted-on states with message/run IDs where available; unknown states stay unknown. A successful return or queued text proves neither submission nor acknowledgement; advance only on the state the dependency requires. With a collab, every brief says `Report to <collab path>, not to the lead thread, then end your task.`
   Work for the other Mac (M1) dispatches directly with `environmentId`: [agent-routing/references/cross-machine.md](../agent-routing/references/cross-machine.md).
2. **Guard:** the completion notification is the liveness guard (canon #7). With a collab, the lead's one name waiter also watches it for lines addressed to the lead, so the collab carries the messages: "when there is a collab the message shouldn't travel through the chat, but have the monitor on the […] collab damn it" (Etan 2026-11-02, via orc). That waiter is not a polling turn, and it is for awareness only: dispatch the next step on the child's completion wake, never from a waiter-woken turn, where T3 can refuse `delegate_task` (`parent_not_active`; `/collab-monitor` § Lanes with a collab). Arm no second collab monitor, no process/registry liveness watcher, no `ScheduleWakeup` / `CronCreate` / `/loop` polling turn. On a completion wake, make every dispatch that finished outputs already allow (the next step, the review of a finished, unreviewed output, the next phase's prep), then end the turn; with nothing ready, just end the turn. Don't relay worker updates into chat.
3. **On wake:** read the verdict and verify the artifact (PR exists, head SHA, file scope) before relaying or advancing. After an outage, resume promptly from a checkpoint of the last accepted artifact, pending operation and error time. Before replacement/resumption, verify the checkout exists and its branch/head match the checkpoint, resolve the old task/lease, and check whether the pending operation completed remotely before repeating it. A missing checkout or moved head is a named resume error, not permission to use a stale copy; keep one successor owner. Report outage time separately from rework, never capacity lost from error counts. After a merge, fast-forward the root checkout first (**Branch Lifecycle** below). **Phase exit** below still applies.
4. **PR waiting:** the owning parent finishes existing feedback and branch fixes/pushes, calls
   `watch_pull_request`, inspects its `watching:true` receipt, and ends the turn. Immediately link
   created/taken-over/pushed PRs; ordinary wakes/pushes retain the watch. No routine list or rearm,
   repeating timer, Monitor or child for PR waiting. Every wait, PR or not, names its success, failure
   and time bound, and a worker's push or suite outlives its turn; both rules live in the waiting policy.
   On a PR-watch wake, follow the [waiting policy](../pr-loop/references/review-loop.md#waiting-policy-no-polling-turns).
5. **Leads never do ops themselves** (Etan 2026-10-19, via orc). **Uncovered non-PR waits / non-T3 fallback:** a deploy, install, restart or reconnect hop remains a
   `deploy-local-prod` dispatch (`/agent-routing` § Lead Topology #7). Native T3 PR monitoring above
   takes precedence over the historical cheap-watcher rule. For a file/job no completion event covers,
   use one bounded mechanical child with a deadline and one terminal report; resolve it with
   `node scripts/model-roles.mjs codex.subagent.mechanical --use watcher` (`--field model` for the id).
   For PRs outside T3 only, reuse one existing pinned-head `pr-watch` process or bounded cheap watcher
   with its current deadline, following the PR-loop exit semantics. Never duplicate it or poll in the lead.
6. **Settle** each lane at its terminal state (PR merged or handed off, artifact verified) (a child with no PR, such as a reviewer or recon: as soon as its report is verified), not only when the plan closes: conclude the child (no new sends), apply [schedule cleanup under t3-native § 4](../agent-routing/references/t3-native.md#4-on-wake-verify-relay-settle), `task_cancel` its `taskId` to stop queued runs, `unwatch_pull_request` its PR, then `t3_thread_organize {action: "settle", threadId: <childThreadId>}`. Never omit threadId: an omitted threadId settles the calling lead thread. Then overwrite STATUS.md (no second collab line: the worker's line already recorded the change; append one only if none landed). Idle with no artifact pending = settle now, not later: "settle idle workers". Provider release timing and the worktree caveat: `/agent-routing` § Goal Contract.
7. **Scheduled-task threads** end every run snoozed to their next run time (`t3_thread_organize` snooze with their own `threadId`), never idle between runs, unless Etan snoozed the thread himself (his snooze stands); a plan that creates a `schedule_task` puts that step last in its prompt (`/agent-routing` § T3-native dispatch #10). `schedule_task` has no provider field: the run uses the caller's provider. Before you schedule, and again inside the scheduled prompt before any `delegate_task`, READ `~/.config/tokenlayer/usage.json` (Read tool or `cat`, no shell needed): `vendors.<provider>.pct` ≥ 100 (any window) means out until `resets_at`; your own Claude provider is in `accounts[]`. **`stale: true` or a missing entry means you do not know: do NOT pick that provider while another provider reads fresh with room.** Pick the fresh one, and say in the delegate that the first choice was skipped as stale; only if none reads fresh with room may you pick an unknown one, and then say so. Name the fallback in the delegate; `scripts/schedule-provider.mjs` does the same check if you have a shell (`/agent-routing` § T3-native dispatch #10-#11). A scheduled prompt points to one versioned procedure and lists temporary parameter overrides. At fire time reconcile its revision and standing steps; omission alone is not an exemption. Record the explicit superseding decision for delivery, wake, cutoff or snooze changes instead of keeping competing step lists.

### cmux adapter: parallel rounds

1. Creates/updates `collab.md` using the [collab protocol](workflows/collab.md)
2. Arms the addressed monitor **before dispatching any worker** per `/collab-monitor`: Claude uses native Monitor. Codex seats arm no collab monitor: "Codex seats must not poll collabs; T3 delegate completions already wake you."
3. Arms a process-exit or scheduled process/registry liveness watcher for every worker. The addressed-message collab monitor **MUST NOT be the only worker-liveness guard**
4. Spawns one agent per phase (Task tool or CLI agents) only after the native Monitor returns its task ID (Codex seats: once the process-exit watch is attached) and the separate liveness watchers are armed
5. Includes the collab.md path in every kickoff prompt with `Report to <collab path>, not to the lead thread, then end your task.`, requires each agent to append either `### @<agent> → @<listen-name> — [ISO-timestamp] Phase N done: <summary>` or `### @<agent> → @<listen-name> — [ISO-timestamp] Phase N blocked: <need/from whom>`; when all phases are done, the lead first confirms every worker's CLEANUP RECEIPT and runs the prune step (`git worktree prune`, delete merged branches, `docs.local/<sprint>/` rollup; see **Phase exit**), and only then advances rounds

### Plan Lifecycle

```
Scaffold plan  →  Analyze dependencies  →  Group into rounds
                                                |
                    ┌───────────────────────────┘
                    ▼
              Round has 1 phase?  →  Execute sequentially (execute-phase)
              Round has 2+ phases? → T3: delegate_task per phase, end the turn (completion wakes the lead)
                                     cmux adapter: create collab.md, arm message + liveness guards, spawn agents in parallel
                    |
                    ▼
              All round phases done  →  lead: every CLEANUP RECEIPT + prune  →  Advance to next round  →  Repeat
```

### Non-Code Deliverables Check (MANDATORY at scaffold time)

**At scaffold time, ALWAYS ask:** "Are there non-code deliverables alongside the code phases?"

Common non-code deliverables:
- Data enrichment / content curation (entity files, research docs, grill enhancement)
- Documentation updates (READMEs, portfolio pages, design docs)
- Configuration changes (LaunchAgents, hooks, environment)
- Research outputs (A/B test results, comparative analysis)

For a hands-on owner gate, group one keyboard session into a concise milestone with action, pass criterion, expected time and status. Keep one canonical verdict receipt linked from every waiting task; one-time secrets use the secure request surface.

If yes, add a separate phase or parallel track for the non-code work. Non-code deliverables are often the user's PRIMARY goal — the code is just infrastructure supporting it.

### Branch Lifecycle (per phase)

A bounded phase ends in `/pr-loop`.

After each merge the lead keeps the root checkout current: "Leads keep the root checkout ff-only current after each merge." Run the guarded block in `/pr-loop` `references/merge-and-verification.md` § After Merge: Update Tracking, step 1, verbatim. It stops with a `ROOT-FF STOP` line, which you report in the collab, and never forces. Exit 0 lists the changed AGENTS.md/CLAUDE.md files to re-read before the next dispatch.

```markdown
- **Implementer:** <role selected via `/agent-routing` § Routing rules (SSOT), including any dated trial> → model: <resolved model> · effort: <low|medium|high|xhigh|default> · why: <one line>
- **Reviewer / decisions:** <role selected via the routing pointer above, including any dated trial and review sizing> → model: <resolved model> · effort: <low|medium|high|xhigh|default> · why: <one line>
- **Config:** golems `standards/model-roles.json`; resolve each required field with `node scripts/model-roles.mjs <role> --field <field>`. Candidate roles require their bench gate before use. Codex dispatches use only the allowed Codex models in `/agent-routing` § Model pins and dispatch.

## Choosing effort per phase

Every role line requires a resolved model, chosen effort and one-line reason before dispatch.
Effort is not in the model-roles config; the phase declares it. For Gemini,
replace the effort placeholder with the resolved `launcher_tier` (no `effort` field/flag).
For Claude/Codex, `default` means omit the effort flag; do not invent a level.
Codex phases choose a concrete level for their explicit dispatch flag.
Low is only for known-output mechanical work; medium suits mechanical splits/refactors.
High/xhigh suit open-ended implementation, hard debugging or contradictory evidence;
security effort: `/agent-routing` § Implementation and review. Evidence: skill-creator cleanup-routing R2 (2026-09-30, 48 verified runs): medium best-or-joint-best on mechanical cleanup; never default xhigh; a data point, not a ceiling.
Every Codex dispatch passes `-E` / `effort:` explicitly with the phase's reason.
Codex caps and the Claude builder's default win over these rungs: `/agent-routing` § Codex seats, rule D, and § Model pins and dispatch.

## Invariant test
```

---

## Parallel Execution (Collab Protocol)

When a round has 2+ independent phases, use the **full collab protocol** defined in [workflows/collab.md](workflows/collab.md).

**Status and wakes:** one `STATUS.md` overwritten in place by the lead, plus ONE appended collab line per status change; progress never goes into orc's T3 thread; `@orc` and terminal lines (DONE, CLOSED, BLOCKED …) are the wake words, only for blocked, a lane done or an Etan decision; a lead's terminal line always wakes the lead-of-leads in the same run, whatever a triage's digest slot says (a worker's goes to its own lead), and a sweep never snoozes or settles a lead awaiting verification; `@etan` asks go to orc's stable page and are for one-way doors only (a release, install or deploy ships without asking); workers post as `<lead>-w<N>`. A multi-topic update to the owner, or to orc for relay, opens with one short line saying what needs the owner's attention now, or that nothing does. Rules quoted verbatim in [workflows/collab.md#status-and-wakes](workflows/collab.md#status-and-wakes).

**In T3:** `collab.md` holds decisions and status lines, `STATUS.md` the Task Board (steps 1–2 below). Dispatch and waiting follow [T3-native execution](#t3-native-execution-default-in-t3); none of the watches below are armed.

**Complexity tiers** (from collab workflow):
- **Lightweight** (~40 lines): 2 agents, fully independent work
- **Standard** (~100 lines): 2-3 agents, some dependencies
- **Complex** (~200 lines): 3+ agents, multi-repo, round-based

See [workflows/collab.md](workflows/collab.md) for the full protocol, mandatory sections, update gates, message format, and anti-patterns.

### cmux adapter: orchestrator duties

**The orchestrator MUST:**
1. Create `collab.md` at plan root using the template from the collab workflow
2. Fill in all mandatory sections (Goal, Agents, Task Board in `STATUS.md`, Constraints, Gates)
3. Arms the addressed monitor **before dispatching any worker** per `/collab-monitor`: Claude uses native Monitor. Codex seats arm no collab monitor; their guard is the process-exit watch in step 4
4. Arm a process-exit or scheduled process/registry liveness watcher for every worker. The addressed-message collab monitor **MUST NOT be the only worker-liveness guard**
5. Spawn agents with the collab path and `Report to <collab path>, not to the lead thread, then end your task.` in their kickoff prompts only after the native Monitor returns its task ID (Codex seats: once the process-exit watch is attached) and the separate liveness watchers are armed; require each agent to append either `### @<agent> → @<listen-name> — [ISO-timestamp] Phase N done: <summary>` or `### @<agent> → @<listen-name> — [ISO-timestamp] Phase N blocked: <need/from whom>`; when all agents report `done`, the lead must first confirm every worker's CLEANUP RECEIPT and run the prune step (`git worktree prune`, delete merged branches, `docs.local/<sprint>/` rollup; see **Phase exit**), and only then advance rounds

cmux adapter: for the native Monitor, record the returned watch identifier, re-arm on the 30-minute expiry and after every compaction, and use TaskStop before replacing a native watch or closing its lane. Keep the same routing state; do not attach duplicate streams. Codex seats have no collab watch to stop. Every DONE/BLOCKED heading needs a unique ISO timestamp; verify the report and requested artifact before advancing.

Fleet law for claim/guard/DONE/harvest-close lives in canon #7; this workflow keeps the concrete template, status table, and update gates.

---

## Integration with Other Skills (Building Blocks)

**MANDATORY for every phase:**

| Skill | When | Why |
|-------|------|-----|
| `/pr-loop` | A bounded phase ends there | Procedural branch-to-merge checklist. |
| Proof | All implementation | Prove it the cheapest real way, with the proof its change kind owes: [Pick the proof](../pr-loop/SKILL.md#pick-the-proof) (prompt or skill text → eval table, regression → a real-CLI ratchet row in repos with a ratchet table, otherwise a fail-first test on real code, race → fail-first race test or TLA+/TLC, daemon or protocol → real-client session on the real binary). The proof must be able to fail on the old behaviour. No test file is required per edit. Mock-green is not live-green. |
| `/never-fabricate` | Before claiming "done" or reporting results | Evidence before assertions: Read() files before summarizing them, verify before claiming. Enforced by the false-green-gate hook. |
| `/plan-council` | Review one authored plan/spec | Declared cross-family judges, live validation, measured bias, and lift round. |

**Optional per phase:**

| Skill | When to use |
|-------|-------------|
| `/coderabbit` | PR-stage bot review inside `/pr-loop` |
| Manual QA checklist | Generate test plans per phase from the diff |
| `/prd` | Create PRDs from phase specs |
| `/pr-loop` step 5 | CodeRabbit review + atomic commit |

---

## Platform Features vs Universal Fallbacks

> In a T3 thread the T3 column is the default. The two **cmux adapter** columns cover visible pane fleets outside T3: Claude Code first, then the universal fallback for Codex.
> Full adapter docs: [adapters/](adapters/)

| Feature | T3 (default in T3) | cmux adapter: Claude Code | cmux adapter: universal fallback |
|---------|--------------------|---------------------------|----------------------------------|
| **Parallel phase agents** | `delegate_task` per phase, `isolation: "worktree"`; retain each `taskId` | `Agent(isolation="worktree", run_in_background=true)` | Pre-create worktrees, then launch repoGolem workers with `-w <abs-path>` |
| **Phase worktree isolation** | `delegate_task` `isolation: "worktree"`, from the parent's committed HEAD | `Agent(isolation="worktree")` — auto-creates + cleans up | Use the [worktree launch guard](../agent-routing/references/worktree-launch.md); create from its verified commit, then pass the absolute path |
| **Collab file monitoring** | With a collab, the lead's one name waiter also watches `collab.md` for lines addressed to it (awareness only, not a polling turn; `/collab-monitor` § Lanes with a collab); dispatch and verify the artifact on the completion wake | Native Monitor per `/collab-monitor`; re-arm after expiry and compaction | None for Codex seats ("Codex seats must not poll collabs"); read `collab.md` once on the process-exit wake |
| **Worker liveness** | Completion notification wakes the parent | Process-exit notification or a scheduled process/registry check | `skills/golem-powers/codex-workflows/scripts/codex-workflows.sh watch --run-id <run-id>`; read the finished log once, never poll `read_screen` |
| **PR waiting** | T3 owning parent uses the `watch_pull_request` `watching:true` receipt; no routine list or rearm, repeating timer or child; one one-shot wake at the earlier of the wait's time bound and its 20-minute queue mark. Unwatch before handback; see `/pr-loop`'s [waiting policy](../pr-loop/references/review-loop.md#waiting-policy-no-polling-turns) | `/pr-loop` review loop | `/pr-loop` review loop |
| **Watch cleanup (plan done)** | At each child's terminal state (PR merged or handed off), `task_cancel` its taskId; `unwatch_pull_request` its PR; then `t3_thread_organize {action: "settle", threadId: <childThreadId>}`. Never omit threadId: an omitted threadId settles the calling lead thread. See /agent-routing § Goal Contract for provider release timing and the worktree caveat. | `TaskStop` the returned Monitor task ID | End the process-exit watch; there is no collab watch to stop |
| **Background phase execution** | `delegate_task` `mode: "async"` | `Agent(run_in_background=true)` | `nohup codex --full-auto "..." > phase.log 2>&1 &` |

---

## Quality Gates (before marking phase done)

| Gate | Check |
|------|-------|
| Typed right | No `any`, proper interfaces |
| Documented | JSDoc on exports, CLAUDE.md updated if needed |
| DRY | No duplicated logic |
| Tests pass | `bun test` / `npm test` green |
| Build passes | No compile errors |
| Cleanup receipts | One CLEANUP RECEIPT per worker PR, and the lead's prune step ran (below) |

**Phase exit:** a phase is not closed until every worker's CLEANUP RECEIPT is present (format: `/pr-loop`
`references/merge-and-verification.md` § Cleanup Receipt) and the lead has run the prune step:
`git worktree prune`, delete merged branches, and roll `docs.local/<sprint>/` up into one README. A missing
receipt is a question to that worker, not a closed phase: the phase stays open until that worker posts it, and the lead
does not write a receipt on a worker's behalf.
Worktree removal belongs to the implementer: "the implementer removes its worktree at DONE" and
"regenerable caches need no OK". The lead verifies the receipt's
`worktree: removed: <path>; proof: absent from git worktree list --porcelain after git worktree prune` line against `git worktree list --porcelain` and never removes a worker's worktree itself, except leftovers of settled or merged lanes; retirement path:
`/pr-loop` § Cleanup Receipt. Lane close and settle require `git worktree remove` (no `--force`),
then `git worktree prune`, with removal proof that the path is absent from `git worktree list --porcelain`.
Dirty files or local-only commits are preserved: the receipt names the path, reason, and lead escalated to.
Neither removal proof nor an escalated exception = invalid receipt; prune alone never removes a worktree.

---

## Phase N+1: Adversarial Evaluator (NON-NEGOTIABLE)

Every /large-plan output that produces code, scripts, configs, or plist drafts **MUST** end with a Phase N+1 that:

1. **Spawns a separate evaluator subagent** (NOT the producing agent's self-audit).
   - Use `Agent(subagent_type=evaluator, ...)` or equivalent platform fallback.
   - The evaluator MUST be a different agent invocation from the one that produced the work.
2. **Hands the evaluator a verbatim copy of every "Pass criterion"** from the original /goal hook (no paraphrasing, no summarization).
3. **Requires the evaluator to re-Read each cited file:line** and run anti-fabrication checks (per /never-fabricate Live-citation gate).
4. **The evaluator MUST score ≥8/10** OR produce an `ITERATE` verdict with specific fixes.
5. **SELF-AUDIT IS NOT EVALUATION.** If the producing agent grades its own work, the /goal hook does not pass — re-dispatch with explicit `subagent_type` ≠ producing agent.

**Template:** [workflows/phase-evaluator.md](workflows/phase-evaluator.md) — minimal evaluator-subagent dispatch (prompt format, scoring rubric link).

**Done-gate semantics:**

| Producing agent emits | /goal hook treats as |
|-----------------------|----------------------|
| `TASK_DONE` without evaluator dispatch transcript | **FAIL** (substitution loophole) |
| `TASK_NEEDS_EVALUATOR` + transcript of separate evaluator scoring ≥8/10 | **PASS** |
| `TASK_NEEDS_EVALUATOR` + evaluator `ITERATE` verdict | **RE-DISPATCH** (do not declare done) |
