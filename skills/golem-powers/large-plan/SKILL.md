---
name: large-plan
description: "Invoke before any git/gh and before starting another agent (delegate_task, new thread, sub-agent): make a plan, plan next steps, lead kickoff, feature batch, multi-PR; dispatch a worker, send a brief, fan out."
---

# /large-plan

Plan work, dispatch it, keep it moving, close it. Who builds, reviews or gathers, and on which model, lives only in `/agent-routing`. Fleet canon #2, #7 and #8 own the PR-loop, collab and lead laws.

| You are about to | Read |
|---|---|
| Dispatch, or end a turn | The next three sections |
| Create a plan | [Write the plan](#write-the-plan), then [workflows/scaffold.md](workflows/scaffold.md) for a folder plan |
| Plan any visible front-end change | [workflows/ux-ui.md](workflows/ux-ui.md) |
| Run the next phase | [workflows/execute-phase.md](workflows/execute-phase.md) |
| Write or join a collab | [workflows/collab.md](workflows/collab.md) |
| Close a phase or a plan | [Close a phase](#close-a-phase), [workflows/phase-evaluator.md](workflows/phase-evaluator.md) |
| Run visible panes outside T3 | [adapters/cmux.md](adapters/cmux.md) |

## Kickoff contract

- Lead launch instructions live in `/agent-routing` § Service tier and placement: "Read and follow <repo>/LEAD.md and the global LEAD.md" (`~/.codex/LEAD.md`).
- **Claude seats:** invoke `/large-plan` with the Skill tool before the first plan action of a lane: making a plan, planning a feature batch or next steps, or kicking off a lead. Make it the first tool call, before any git/gh/grep orientation.
- **Codex seats:** read this SKILL.md body (a file read) before that action; Codex has no Skill tool.
- In the first message for a PR worker, put pre-read restrictions first, then the absolute assignment path and exactly one workflow from the child's machine. The kickoff brief selects [implementer](workflows/implementer.md) or [reviewer](workflows/reviewer.md). The worker must read the selected file before work or a verdict and load `/large-plan`, `/agent-routing` and `/pr-loop`. Keep QA, phase evaluation and research on their own routes.

## Before every dispatch

Check this at each dispatch, not only at scaffold time: a lane added later counts the same as a planned round.

**When a worker, lane or sub-agent is already running, or this turn dispatches 2+:**
1. `collab.md` exists at the plan root. If not, write it now from [workflows/collab.md](workflows/collab.md); a short plan's collab is a few lines.
2. This brief and the dispatch's task text both contain `Report to <collab path>, not to the lead thread.`, with the real path written out.
3. The brief matches the assignment: implementer/provider, model/effort, dependency base/head, writable outputs and report path. Record completed reviews as `rounds=0` until one occurs, and name the planned reviewer apart from an observed one. Every technical premise that matters cites the source/head you inspected, or is labelled HYPOTHESIS with the check that decides it. Implementers challenge an unsupported constraint before coding; the lead corrects it.
4. **Write the new lane into STATUS.md before calling the dispatch tool.**

Done = all four are true before the `delegate_task` / `t3_thread_launch` / `Agent` call. Otherwise, don't dispatch yet.

**Every worker, always (a first single worker too):**
- The dispatched thread's `title` starts with the seat prefix (e.g. `skillcreator-w93`). Follow [the thread grouping rule](../agent-routing/references/t3-native.md#thread-groups) for active top-level workers.
- The brief's LAST step is on the worker's own thread: `t3_thread_organize` settle (its own `threadId`) if its work is merged or handed back, or snooze to a stated time if its PR is still open. Its DONE line says which (`Thread: settled` or `Thread: snoozed until <ISO>`).

**New work while a lane runs:** unrelated work goes in the shared plan with an owner and trigger. Corrections, retries and findings for the lane's active behaviour stay with that worker. An urgent interruption names the priority change and checkpoints the current head, next step and who resumes.

### T3-native execution (default in T3)

1. **Dispatch:** each phase or PR is its own `delegate_task` child. Lifecycle (discover, dispatch, review rounds, PR linking): [agent-routing/references/t3-native.md](../agent-routing/references/t3-native.md). Who does which role: `/agent-routing` § Routing rules (SSOT).
   - Pass the plan and `collab.md` by absolute path. Keep each `taskId`, accepted brief path and artifact destination in the plan. A brief without an accepted task is `not-dispatched`.
   - Accepted, queued, submitted, read and acted-on are different states; record which one the receipt proves, with its message/run ID. Unknown stays unknown. A successful return or queued text proves neither submission nor acknowledgement; advance only on the state the dependency needs.
   - With a collab, every brief says `Report to <collab path>, not to the lead thread, then end your task.`
   - A child that edits gets `isolation: "worktree"`, made from your committed HEAD. A worktree made by hand follows the [worktree launch guard](../agent-routing/references/worktree-launch.md).
   - Work for the other Mac dispatches directly with `environmentId`: [cross-machine.md](../agent-routing/references/cross-machine.md).
2. **Wait:** the completion notification is the liveness guard (canon #7), so end the turn.
   - With a collab, the lead's one name waiter also watches it for lines addressed to the lead. It is for awareness only: dispatch the next step on the child's completion wake, never from a waiter-woken turn, where T3 can refuse `delegate_task` (`parent_not_active`; `/collab-monitor` § Lanes with a collab).
   - Arm nothing else: no second collab monitor, no process/registry liveness watcher, no `ScheduleWakeup` / `CronCreate` / `/loop` polling turn.
   - Don't relay worker updates into chat.
3. **On wake:** read the verdict and verify the artifact (PR exists, head SHA, file scope) before relaying or advancing. Then make every dispatch that finished outputs already allow (the next step, the review of a finished output, the next phase's prep) and end the turn. After a merge, fast-forward the root checkout first ([below](#close-a-phase)).
   - **After an outage,** resume from a checkpoint of the last accepted artifact, pending operation and error time. First check that the checkout exists and its branch/head match the checkpoint, resolve the old task/lease, and see whether the pending operation already completed remotely. A missing checkout or moved head is a named resume error: never continue on a stale copy. Keep one successor owner. Report outage time separately from rework; never infer lost capacity from error counts.
4. **PR waiting:** the owning parent finishes existing feedback and branch fixes/pushes, calls `watch_pull_request`, inspects its `watching:true` receipt, and ends the turn. Link created, taken-over and pushed PRs immediately. Ordinary wakes and pushes keep the watch. No routine list or rearm, repeating timer, Monitor or child for PR waiting; one one-shot wake at the earlier of the wait's time bound and its 20-minute queue mark. Unwatch before handback. Every wait, PR or not, names its success, failure and time bound, and a worker's push or suite outlives its turn. On a PR-watch wake, follow the [waiting policy](../pr-loop/references/review-loop.md#waiting-policy-no-polling-turns).
5. **Leads never do ops themselves** (Etan 2026-10-19, via orc). A deploy, install, restart or reconnect hop is a `deploy-local-prod` dispatch (`/agent-routing` § Lead Topology #7). For a file or job that no completion event covers, use one bounded `codex.subagent.mechanical` child with a deadline and one terminal report; resolve it with `node scripts/model-roles.mjs codex.subagent.mechanical --use watcher` (`--field model` for the id). For PRs outside T3 only, reuse one existing pinned-head `pr-watch` process or bounded cheap watcher with its current deadline, following the PR-loop exit semantics; never duplicate it or poll in the lead.
6. **Settle** each lane at its terminal state (PR merged or handed off, artifact verified) (a child with no PR, such as a reviewer or recon: as soon as its report is verified), not only when the plan closes. In order: no new sends; [schedule cleanup under t3-native § 4](../agent-routing/references/t3-native.md#4-on-wake-verify-relay-settle); `task_cancel` its `taskId` to stop queued runs; `unwatch_pull_request` its PR; `t3_thread_organize {action: "settle", threadId: <childThreadId>}`. Never omit threadId: an omitted threadId settles the calling lead thread. Then overwrite STATUS.md; append a collab line only if the worker's own line for that change never landed. Idle with no artifact pending = settle now. Provider release timing and the worktree caveat: `/agent-routing` § Goal Contract.
7. **Scheduled-task threads** end every run snoozed to their next run time (`t3_thread_organize` snooze with their own `threadId`), unless Etan snoozed the thread himself. A plan that creates a `schedule_task` puts that step last in its prompt. Before you schedule, and again inside the prompt before any `delegate_task`, check the provider's room and name a fallback: `/agent-routing` § T3-native dispatch #10-#11. A scheduled prompt points to one versioned procedure and lists temporary parameter overrides. At fire time reconcile its revision and standing steps; an omitted step still applies. Record the explicit decision behind a changed delivery, wake, cutoff or snooze instead of keeping competing step lists.

### cmux adapter: parallel rounds

Outside T3, with visible panes, read [adapters/cmux.md](adapters/cmux.md) before you dispatch. It owns the monitor and liveness watchers, the kickoff order and the platform table.

## At every turn end (lead)

Do this before ending a turn, and before any extended wait.

1. **Sweep your idle threads, on EACH Mac** (`environmentId` for the other one): `t3_thread_list {allProjects: true, settled: false, snoozed: false, includeSubagents: true, titleContains: "<seat prefix>"}`, following `nextCursor` until it is null. Delegated children count as subagents, so `includeSubagents: false` hides them. An older owned thread without the prefix: settle or retitle it once.
   - Deal now with every listed thread that is not running: settle it through T3-native step 6 (verify and harvest its docs.local first), or snooze it to when it is next needed, with the reason in the plan.
   - The sweep covers every project you manage: advance or close each actionable idle thread you own there.
   - Leave alone: a thread Etan snoozed himself (`/agent-routing` § T3-native dispatch #7); a scheduled-task thread snoozed to its next run; a lead whose DONE or CLOSED awaits your verification, which is not idle ([collab.md § Status and wakes](workflows/collab.md#status-and-wakes) item 7).
2. **Give every unfinished mandatory item** an accountable owner and a next action tied to an authoritative event before you call the queue converged. Zero running children with ready mandatory work means act on that work.
3. **Check your timed duties.** A timed duty needs a timed wake: before ending a turn that owes a reading, publish or cutoff at a set time, arm a T3 `schedule_task` for that time with the duty as its prompt, or arrange a send at that time from a seat that will be awake. Record in the plan which scheduled task or sending seat carries each duty, and its wake source. A mail waiter alone does not arrange that send, and a snooze ending starts no turn, so neither carries a duty. List owned snoozed threads too (`snoozed: true`, same scope and pagination): one snoozed to a duty's time without its scheduled task or timed send is a miss to fix now.
4. **Then your own thread.** If nothing of your own is running (no running child, no background command of yours, no watcher armed for a result you still need), snooze your own lead thread to the earliest thing you expect (a child's ETA, a scheduled check, a stated deadline): `t3_thread_organize {action: "snooze", threadId: <your own threadId>, snoozedUntil: <ISO>}`.
   - Your standing addressed-mail waiter (canon #7; `/collab-monitor`) is not running work: it never keeps you awake, and it stays armed.
   - Snooze is sidebar state, not a wake: write the snooze time, the reason and your owned wake source (that mail waiter, or a schedule) in the plan. Snooze is not wake evidence ([waiting policy](../pr-loop/references/review-loop.md#waiting-policy-no-polling-turns)).
   - If Etan snoozed your thread himself, leave it as he left it (#7 there). Never settle your own lead thread: the seat stays open.

## Status and collab

A parallel round uses the [collab protocol](workflows/collab.md): template, update gates, message format, tiers. Status and wake rules: [workflows/collab.md#status-and-wakes](workflows/collab.md#status-and-wakes). In short:

- The lead overwrites one `STATUS.md` in place (it holds the Task Board); `collab.md` holds decisions and status lines. Each status change gets ONE appended collab line. Progress never goes into orc's T3 thread.
- `@orc` and terminal lines (DONE, CLOSED, BLOCKED …) are wake words: only for blocked, a lane done, or an Etan decision. A lead's terminal line always wakes the lead-of-leads in the same run; a worker's goes to its own lead.
- `@etan` is for one-way doors only. A release, install or deploy ships without asking.
- Workers post as `<lead>-w<N>`.
- A multi-topic update to the owner, or to orc for relay, opens with one short line saying what needs the owner's attention now, or that nothing does.

## Write the plan

ALWAYS use `/large-plan` for planning, including short work. A short plan is a few lines with the same skeleton: Goal, Time, Round, Tools (model, effort and why), Steps, Depends On, Status, and verification. Keep it inline or in one plan file; phase folders are for larger work: `bash scripts/scaffold-plan.sh <plan-dir> <plan-name> <phase-count>`, with the layout in [scaffold.md](workflows/scaffold.md).

**Before ranking a batch,** reconcile the active cycle, actual assignees and unfinished parent/design dependencies. Ready but unassigned work does not displace required assigned work.

**Estimates** name their endpoint and whether review, CI, external approval and installation waits are included. Close them with observed start/end clocks and separately summed active work; a missing end stays unpaired. Calibrate only from comparable paired estimates.

**Cut PRs by tryable behaviour** under canon rule 9, including the behaviour's tests, proof and docs. Line and commit counts do not define a slice. Fix same-behaviour defects in the open PR; unrelated defects get a new PR.

**An audit inside an authorized repair task** does not close on a findings list. First give each actionable defect an implementation owner (routed under `/agent-routing`) and a user-visible acceptance check, staying inside the repair's authorization.

**Each slice of a multi-PR plan declares its invariant test:** the behavior that must hold and the command or case that proves it before READY. For each phase acceptance, name its public caller and a broken call-site variant the check must reject; a predicate-only check cannot close a phase if that caller can bypass it. Fill this in even when using the scaffold script or templates.

**A multi-PR plan reports chain span as its convergence metric:** elapsed time from the first PR opening to the last merge in the linked fix chain, excluding unmerged roots and dependabot bundles, with stack and follow-up links reported separately. An unmerged root's chain span is pending, not zero. Keep per-PR time beside it. `node scripts/pr-chain-span.mjs EtanHey/golems --since ISO --until ISO` prints both (p50/p90).

**A visible front-end change:** name every stage of [workflows/ux-ui.md](workflows/ux-ui.md) in the plan, even while app details are pending.

**Non-code deliverables:** at scaffold time, ALWAYS ask "Are there non-code deliverables alongside the code phases?" (data or content, docs, configuration, research). They are often the user's main goal. If yes, give them their own phase or parallel track.

**A hands-on owner gate:** group one keyboard session into a concise milestone with action, pass criterion, expected time and status. Keep one canonical verdict receipt linked from every waiting task; one-time secrets use the secure request surface.

**A plan that dispatches Codex** keeps the daily one-line Codex count in its STATUS.md: `/agent-routing` § Codex seats, rule F.

### Sequential or parallel

EVERY plan decides this at scaffold time, from the phases' `Depends On` fields:

1. Group phases with no dependency on each other into one **round**. A round runs in parallel; rounds run one after another.
2. A phase that depends on another goes in a later round. A round of one phase runs sequentially through [execute-phase](workflows/execute-phase.md).
3. If ANY round has 2+ phases, create `collab.md` at the plan root.
4. Add `## Execution Strategy` to the main README.md: round, phases, mode, agents.

Name shared mutable files, generated schemas and resettable databases too. Serialize conflicting writers; disjoint or read-only work proceeds. A resource that gets reset needs one owner and an announced reservation interval before dependent fixtures start; without it those phases stay blocked.

For large or heavy plans, run `/plan-council` on the authored plan before execution begins.

### Choosing effort per phase

Every role line in a phase needs a resolved model, a chosen effort and a one-line reason before dispatch. The effort rungs and the phase template: [scaffold.md § 5](workflows/scaffold.md#5-fill-in-phase-readmes). Codex caps (`/agent-routing` § Codex seats, rule D) and the Claude builder's default (§ Model pins and dispatch there) win over them.

## Close a phase

A bounded phase ends in `/pr-loop`. Before marking it done:

- **Proof:** prove it the cheapest real way, with the proof its change kind owes: [Pick the proof](../pr-loop/SKILL.md#pick-the-proof) (prompt or skill text → eval table; regression → a real-CLI ratchet row in repos with a ratchet table, otherwise a fail-first test on real code; race → fail-first race test or TLA+/TLC; daemon or protocol → real-client session on the real binary). The proof must be able to fail on the old behaviour. No test file is required per edit. Mock-green is not live-green.
- **Quality:** tests and build pass; no `any`, proper interfaces; JSDoc on exports and CLAUDE.md updated if needed; no duplicated logic.
- **Claims:** `/never-fabricate` before you say "done" or report results.
- **Root checkout:** "Leads keep the root checkout ff-only current after each merge." Run the guarded block in `/pr-loop` `references/merge-and-verification.md` § After Merge: Update Tracking, step 1, verbatim. It stops with a `ROOT-FF STOP` line, which you report in the collab, and never forces. Exit 0 lists the changed AGENTS.md/CLAUDE.md files to re-read before the next dispatch.

**Phase exit:** a phase is not closed until every worker's CLEANUP RECEIPT is present (format: `/pr-loop` `references/merge-and-verification.md` § Cleanup Receipt) and the lead has run the prune step: `git worktree prune`, delete merged branches, and roll `docs.local/<sprint>/` up into one README. Only then does the lead advance to the next round.
- **Missing receipt:** ask that worker. The phase stays open until that worker posts it; the lead never writes a receipt on a worker's behalf.
- **Worktree removal belongs to the implementer:** "the implementer removes its worktree at DONE" and "regenerable caches need no OK". The lead verifies the receipt's `worktree: removed: <path>; proof: absent from git worktree list --porcelain after git worktree prune` line against `git worktree list --porcelain` and never removes a worker's worktree itself, except leftovers of settled or merged lanes.
- **Lane close and settle** require `git worktree remove`, then `git worktree prune`, with that removal proof; prune alone never removes a worktree. Dirty files or local-only commits are preserved: the receipt names the path, reason, and lead escalated to. A receipt with neither removal proof nor an escalated exception is invalid.

## Phase N+1: Adversarial Evaluator (NON-NEGOTIABLE)

Every /large-plan output that produces code, scripts, configs, or plist drafts **MUST** end with a Phase N+1: a separate evaluator invocation, never the producing agent grading its own work.

- Hand it a verbatim copy of every pass criterion. It re-reads each cited file:line.
- SHIP needs ≥8/10 with evidence for every mandatory criterion. ITERATE: fix, then evaluate again. BLOCK or REJECT: escalate for human review.
- Until then the producer reports `TASK_NEEDS_EVALUATOR`, not `TASK_DONE`. This is your own rule to keep; no hook checks it.

Dispatch prompt, rubric and verdict table: [workflows/phase-evaluator.md](workflows/phase-evaluator.md).
