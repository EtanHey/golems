# Routing Verification and Incident Lessons

This is the audit and failure-diagnosis reference; read it when creating/checking a collab, diagnosing a route, or copying the routing template.

## Pre-Collab Gate

Every collab declares the route before spawning:

```markdown
## Agent Routing
| Task | Tool | Agent ID | Surface/Workspace | Goal File | Report Path | DONE Marker | Status |
|---|---|---|---|---|---|---|---|
| Scan schema | Codex Terra gatherer | agent:abc | surface:XX / workspace:1 | goals/schema.md | reports/schema.md | DONE_SCHEMA | PENDING |
| Implement fix | Codex | agent:def | surface:YY / workspace:1 | goals/fix.md | reports/fix.md | DONE_FIX | PENDING |
| Coordinate | Claude | self | self | collab.md | final-report.md | DONE_ORC | IN_PROGRESS |
```

If a row points at an existing managed worker, supersede only within the same PR (its review rounds; a Codex child also only while it is under about 2 hours and 40 turns, `/agent-routing` § Codex seats A); any additional PR gets a fresh implementer with a compact checkpoint (`/agent-routing` § Lead Topology #5).

## Mid-Sprint Gate

1. Claude context above 50% while workers are idle -> route remaining gather/implementation work now.
2. Dead worker surface -> recover the managed lane within 60 seconds and redeliver its file-backed goal.
3. Claude running bulk SQL, grep, scans, or git-history analysis -> gathering-route violation.
4. Dispatching lead with no fleet-canon-#7 guard -> fired-and-forgot violation; flag the lead.
5. Repeated large scrollback reads despite a report/DONE contract -> wait on the artifact instead.
6. Goal narrowed from the user mission to one issue/PR -> restore the full mission in the file-backed goal; supersede only within the same PR, and any additional PR gets a fresh implementer with a compact checkpoint.

## Post-Sprint Gate

Audit whether each lead used assigned workers and how much gathering Claude did. Claude doing more
than 30% of data gathering is a process finding. Completion is checked against the contracted
artifact, not worker narration or a DONE marker.

## Incident Lessons

- Historical Cursor-specific AP1/AP2/AP3 incidents are retained in Git history.
- **AP4: Claude implements.** A coordinating Claude does not implement; `/agent-routing` § Lead Topology owns the only tiny-lead carve-out and its exact bound.
- **AP5: orchestrator writes long content.** For documents over 50 lines, delegate drafting; the orchestrator supplies a short outline and synthesizes.
- **AP7: model self-identification.** Codex text is not runtime proof. Read the child's post-`task_started` session `turn_context`.
- **AP9/AP11: raw or verbose launch.** Fleet canon #6 owns launcher law; `/repogolem` owns invocation mechanics.
- **AP10: skillCreator bypass.** Skill/hook/agent/global-setting work pauses until skillCreator is in the loop.

The historical `evals/results/cursor-multitask-headless-ab-2026-06-05.json` did not observe effective
runtime model/effort. It is non-comparable history and MUST NOT support numeric evidence.

Verbatim user corrections retained from the incidents:

> "So no cursors were run, it seems. Am I correct?"

> "I stopped Cursor because it seems like it sent it to do things I'm not looking for anyone to do things. This is research."

> "brainlayer cursor scan is GPT-5.4. What the hell?"

> "CORRECTION: Cursor Pro does NOT have a usage limit"

## Self-Check Before a Change

```text
PAUSE. Am I about to change code or files?
- Coordinating Claude? Route it to Codex unless `/agent-routing` § Lead Topology authorizes its tiny-lead exception.
- Domain agent with no assigned Codex? It may be the implementer.
- Domain agent with assigned Codex? Send it to that Codex.
- Read-only scan/query? The § Gathering route under the SSOT (the 2026-11-27 21:09 ruling), never Gemini.
- SkillCreator-domain path without skillCreator? Stop and route for audit.
```

Historical utilization data set an orchestrator target below 30 Write/Edit calls per session; treat
crossing it as a routing smell and inspect whether the lead absorbed worker work.

## Copy Template

```markdown
## Agent Routing (MANDATORY)

| Task | Tool | Rationale |
|---|---|---|
| [gathering task] | Codex Terra gatherer (read-only) | Scanning, no changes |
| [implementation task] | Codex | File changes |
| [coordination task] | Claude | Orchestration and user interaction |

Rules:
- Gatherers return read-only findings; the routed implementer consumes the distilled handoff.
- Visible launch: fleet canon #6; invocation details: `/repogolem`.
- One PR = one fresh implementer; supersede a changed mission within the same PR with one full file-backed goal (`/agent-routing` § Lead Topology #5).
- Monitor/close lifecycle: fleet canon #7; worker-state detail: [delegation operations](delegation-operations.md#goal-delegation-contract).
```

## Bench history

Measurements kept as a record. They route nothing.

**Neon bench for rule 2 (skill-creator, 2026-11-24, after the owner's ruling).** Gemini 4 Neon (agy, its Medium tier) against same-day Opus 5.5, in sandbox clones with nothing deleted, each answer scored by two independent graders. *Deletion-hazard recon* on the 2026-09-29 cleanup-routing cases (a cmuxlayer slice of 28 tools about to be deleted, plus a golems scripts slice; `/agent-routing` § Evidence), original answer key, 3 reps per arm: Neon caught 15/15 hazards under both graders; Opus caught 15/15 under one grader and 14/15 under the other. Fisher p = 1.0, so read it as parity, not superiority. On the cmuxlayer slice, where Flash-High caught 0/3, Neon caught 9/9 across its 3 reps, including the by-name `_engine` test hook. It repeated one false positive in every rep: it counted a call inside a handler that is itself being deleted as a live caller. *Seeded-defect review* (4 PRs, 10 seeded defects, 2 reps): Neon found 14/20, Opus 13/20 (Opus on 2026-09-29: 13/20), Fisher p = 1.0. False positives were 0 for Neon under both graders and 6 and 2 for Opus. The samples are small (3 and 2 reps per arm), so this supports parity on these cases only. Since the owner ruling of 2026-12-01 this bench is history: Neon reviews and decides nothing (`/agent-routing` § Antigravity (Neon/Gemini)).

Visual re-bench 2026-09-30 (22 visual items incl. 10 harder: near-dup screens, one-frame flash, 10 px OCR, contact-sheet diffs; n=2, headers verified): Flash-High 44/44, 0 fabrications, ~11 min per batch; Pro-High 43/44, ~3 min, fabricated its self-reported timing in 2/2 runs → visual tier = Flash-High.

Historical, superseded on 2026-12-01: easy gathers once went to Antigravity Flash-high, other gathers to Antigravity first when Gemini Argon was out, with Codex Luna/Terra or Claude Haiku as the fallback. No Gemini model gathers, recons or verifies now, and a `gemini.gather.*` role is not a gather route (`/agent-routing` § Antigravity (Neon/Gemini)). A gatherer never implements, reviews or decides.
