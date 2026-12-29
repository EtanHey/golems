# Dispatch, stop-state, and worker handoff rules

Read this when a PR loop starts, stops early, runs autonomously, or has separate worker and lead ownership.

[Full stop](full-stop.md) constrains every role: carry the endpoint and PR URL to the lead/successor; neither handoff nor “merge only on instruction” restores merge authority. Its verified terminal handoff is an end state, not the early stop described below.

## Stop-State and End-State

**End state, precisely:** done = required checks GREEN on the **LATEST** commit and a clean routed review
covering it. Not "a green run exists" — green on the commit that is actually at the head of the PR. Review
bots are advisory: answer a bot that flags something important, but a silent or rate-limited bot is
recorded as unavailable in the PR body only if actually requested or a real usage notice was posted. Bots are never awaited ([Merge Cadence](../SKILL.md#merge-cadence-risk-sized)).

**The four explicit turns**, in order, none skipped and none merged into a neighbour:
1. fix
2. commit + push + open/update the PR
3. babysit to green on the latest commit (invoke bots after the inner loop, answer findings, re-push)
4. merge **only on instruction** (lead authority or the brief's merge policy)

**Stop-state clause — when you stop before the end state (no PR, or PR not merged):** state exactly
where you stopped and what the next turn is. "Stopped after step 2: PR #N is open, CI running, next is
step 3 babysit" is a valid stop. "Done" without a PR URL, or silence, is not. A stop-state line makes
an early stop legible instead of a stall.

## Autonomous Agent Mode

If you are running autonomously (no human in the loop), these rules are mandatory:

1. **The [Hard Gates](../SKILL.md#hard-gates) hold with nobody watching:** a routed review covering the head, at most two rounds, a reply to every CRITICAL/MAJOR/HIGH finding before handoff or merge.
2. **Wait** per the [waiting policy](review-loop.md#waiting-policy-no-polling-turns), never in a timed polling turn. No response, however long, does not waive the review.
3. **Post to collab** with PR number immediately after creation and after worker handoff or lead merge (with test counts).

## Hierarchical Worker Mode

When a dispatch brief says **LEAD owns merge** (or "worker endpoint = PR + review
responses"):

- Worker's endpoint = **PR opened + review responses addressed** — do NOT
  re-derive `MISSION = MERGED` or merge locally.
- Worker stops at: branch → implement → verify → commit → push → PR → invoke
  reviewers → fix review threads → post TASK_DONE with PR URL and the
  [CLEANUP RECEIPT](merge-and-verification.md#cleanup-receipt).
- LEAD merges after a clean loop on the worker PR.
- A worker must hand the reviewed PR to its lead unmerged.

### Effort Is Set Per Dispatch (Etan, 2026-09-05)

Etan, verbatim; the ellipsis is his:

> "Codex being high instead of xhigh on default is nice, but leads need to know that they should
> also control the effort levels for more/less complex/more already scoped and focused jobs… not
> always needed high."

A lead writing a dispatch brief chooses effort per `/large-plan` phase and records
`role · effort · why`. Pass that effort explicitly at dispatch with `-E/--effort <value>`;
the brief and launch command must agree. The phase's acceptance boundary, ambiguity, and
blockers inform the choice; a job category does not prescribe a fixed effort.
If a brief names no effort or reason, the lead has not finished writing it.
Codex effort caps and seat limits: `/agent-routing` § Codex seats (rule D for effort).

### Spawn Only What the Job Needs (Etan, 2026-09-05)

Etan, verbatim — relayed via orc, the ellipsis is his:

> "tell the agents to do it wisely and not just blindly make workflows and sub-agents… especially
> when they're Fable, make sure they're not creating Fable sub-agents and workflows full of Fables
> when they don't actually need them, instead of just pin-gating it."

Sub-agents and workflows only when the task needs parallelism or a context the seat cannot hold.
Every spawn pins its model explicitly (canon #5).
Routing (who implements/reviews and model selection): see `/agent-routing` § Routing rules (SSOT).
Resolve roles via `node scripts/model-roles.mjs <role> --field model|alias` (one field).
Choose effort per `/large-plan` phase, record `role · effort · why`, and pass it explicitly
at dispatch. The gate (`model-pin-gate`) is the backstop, not the decision.

## Draft First, Ready Once

The rule is step 6 of the [Required Sequence](../SKILL.md#required-sequence):

```
WRONG: open a ready PR, then iterate with the inner reviewer while bots re-review every push
WRONG: leave the PR in draft and call it "review without merge"
RIGHT: gh pr create --draft → inner loop on the draft → gh pr ready <N> → bot loop → merge
```

## Lead Merge-Timing

Never merge while the worker is still pushing fixes, or a CRITICAL/HIGH thread still waits for one. In this order:

1. **Compare the head.** The PR's live `headRefOid` (`gh pr view <N> --json headRefOid,commits,reviewDecision`) must be
   the last commit the worker pushed, or the authorised update from master. If not, stop and ask the worker. A verdict
   on the PR's head does not show that the head is the worker's final push.
2. **Check the review covers it.** The latest verdict names that head, or names the commit before a clean merge of
   master ([what survives](review-loop.md#reading-review-comments)). After a fix commit, a new review
   is needed; after a round 2 CHANGES there is no third one: the lead checks the final fixes and posts `LEAD-CHECK`.
3. **Pin it.** Pass that head to merge-preflight and to `--match-head-commit`.
