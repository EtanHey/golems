# Execute a Plan Phase

> Run one sequential or parallel phase from the plan check through implementation, lead-routed review and phase close.

## Inputs

1. **Plan directory** — path to the plan folder
2. **Phase number** — which phase to execute (or auto-detect next incomplete)

## Steps

### 1. Read Plan State + Collab Check

```
Read <plan-dir>/README.md
Find the first phase that is NOT marked as done
Read that phase's README.md for steps
```

**Collab awareness check:**
1. Does `<plan-dir>/README.md` have an `## Execution Strategy` section?
2. Does any round show "parallel"?
3. Does `<plan-dir>/collab.md` exist?

| Condition | Action |
|-----------|--------|
| No Execution Strategy section | This is a sequential-only plan. Proceed normally. |
| Parallel rounds exist + collab.md exists | You are part of a collab. Read collab.md FIRST. Follow its update gates at every checkpoint below. |
| Parallel rounds exist + NO collab.md | **STOP.** Run scaffold workflow step 6 to create collab.md before proceeding. |

**If running as part of a collab:**
- Run pre-flight checks first, then append one status line (`learning`, "Pre-flight: N tests green.") to collab.md per [Status and wakes](collab.md#status-and-wakes)
- Append one line when your status moves to `working`

### 2. Implement and hand off for review

Follow the [implementer workflow](implementer.md) through the assigned endpoint. In a sequential plan, you are also the lead. After the implementer handoff, route the review as lead and merge only when the [PR endpoint](../../pr-loop/SKILL.md#decision-table) permits it, approval covers the current head and required checks pass. If the PR stays unmerged, stop before step 3.

### 3. Update Plan

**Phase-close gate — the lead owns it, and it runs BEFORE any `done` below.** The lead confirms that every
worker's CLEANUP RECEIPT for this phase is present (`/pr-loop` `references/merge-and-verification.md` § Cleanup
Receipt) and runs the prune step: `git worktree prune`, delete merged branches, roll `docs.local/<sprint>/` up into
one README. A missing receipt keeps the phase open until that worker posts it; the lead does not write it for them.
Lane close and settle require the implementer's `git worktree remove` (no `--force`), then `git worktree prune`,
and removal proof in the receipt: the path is absent from `git worktree list --porcelain`.
Preserve dirty files or local-only commits; name the path and reason and escalate to the lead.
A receipt without removal proof or a named, escalated exception is invalid.

Only after the gate passes, in `<plan-dir>/README.md`, mark the phase as done:
```
| N | Phase Name | folder | done | PR #XX merged |
```

Update findings.md with final notes.

**If collab:**
1. Append a timestamped, addressed Messages heading: `### @<agent> → @<listen-name> — [ISO-timestamp] Phase N done: PR #XX merged. Next: <what is unblocked>`, with your CLEANUP RECEIPT under it. The receipt comes first; the lead's gate reads it
2. The lead then overwrites STATUS.md: status → `done`, PR link (workers do not edit STATUS.md)
3. If ALL your assigned phases are done → status → `signed-off`
4. If this completes a round → the lead runs the phase-close gate above (every worker's CLEANUP RECEIPT present, prune step run) and only then advances to next round

**If blocked at any step:** append `### @<agent> → @<listen-name> — [ISO-timestamp] Phase N blocked: <need/from whom>`. STATUS.md changes and unaddressed prose do not wake the tag-scoped collab monitor (cmux adapter); in T3, append it, then end your task: the completion notification wakes the lead.

### 4. Continue

**Sequential plan:** Check if there's a next phase. If yes, go back to step 2.

**Collab plan:** Check collab.md:
- Do you have more phases assigned in the current round? → Go to step 2
- Is the current round complete (all agents done)? → Wait for orchestrator to advance round
- Is the next round yours? → Wait for round advancement, then go to step 2
- All your phases done? → Sign off in collab.md

If all phases done, the plan is complete.
