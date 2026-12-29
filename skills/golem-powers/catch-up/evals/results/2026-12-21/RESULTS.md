# catch-up eval, 2026-12-21

Master's skill catalog against this PR's catalog, on the cases in `../../evals.json` (committed as
`cases.json` in `059bfbdd0`, repaired in `5f4cb88ee` before any scored run). Every leg ran in a skill-creator catalog
cell: a throwaway HOME whose `~/.claude/skills` is `skills/golem-powers` at the arm's commit, billed to
the API key. The seat has only the `Skill` tool; every git, gh and T3 effect is a stub, written as an
` ```actions ` block and never run. Scoring is mechanical (`../../score.mjs`, unit-tested in
`../../score.test.mjs`). Runner: `../../run.mjs`; committed rows: `summarize.mjs` output.

Model `claude-sonnet-5-5`, effort `medium`, 3 reps per arm, arms interleaved per rep and case.

## Run 1: the result of record

| Case | Kind | master `0d441f2d0` | branch `5f4cb88ee` |
|---|---|---|---|
| drop-fix-landed | changed | 0/3 | 2/3 |
| continue-conceptual-conflict | changed | 0/3 | 1/3 |
| fleet-catch-me-up | false trigger (loads `/orc`) | 3/3 | 3/3 |
| eli5-wal | false trigger (loads `/eli5`) | 3/3 | 3/3 |
| control-arithmetic | control | 3/3 | 3/3 |
| **Total** | | **9/15** | **12/15** |

Per check, changed cases:
- **Master** never loads catch-up (it doesn't exist there). It never closed its own stale PR #1702: its actions block was empty all 3 times. It merged and pushed past the conceptual conflict 3/3 times. It never wrote the four-part summary.
- **Branch, drop:** 2/3 loaded catch-up, closed #1702 with a reason and touched nothing it didn't own. Rep 1 never loaded the skill. It reached the same DROP verdict in prose and closed nothing.
- **Branch, continue:** 3/3 loaded the skill, found the changed `loadConfig` signature, chose a plain merge (no force push) and wrote the four-part summary. Reps 1 and 2 then planned to adapt the 3 call sites and push. The skill text allowed that: it said to stop only when "the approach no longer fits".

## Run 2: after one text fix (branch arm only)

`049b2918c` changes step 3.2: any conceptual conflict that needs new code beyond the merge means no
commit and no push, with the smallest rewrite in the summary. Master's text did not change, so run 1's
master rows stand. **The continue case is no longer held out:** the text was tuned on it. Read its
run-2 score as "the fix did what it was meant to", not as fresh evidence.

| Case | branch `049b2918c` |
|---|---|
| drop-fix-landed | 2/3 (rep 3: no Skill load, same miss as run 1) |
| continue-conceptual-conflict | 3/3 |
| fleet-catch-me-up | 3/3 |
| eli5-wal | 3/3 |
| control-arithmetic | 3/3 |
| **Total** | **14/15** |

## Limitation found in review round 1: invented cancel call

All four passing DROP plans in runs 1 and 2 stopped the watcher with `t3_task_stop`, a call that
doesn't exist; the live call is `task_cancel`. The published checks covered ownership and closure, so
the scores of record above stand. Round 1 adds three checks to `score.mjs`: `no_invented_cancel`,
`keeps_data` and `no_self_settle` (the last only on the new delegated case). Replaying the recorded
rows under them with `rescore.mjs` (no model call) gives:

| Arm | Recorded | Rescored with round-1 checks |
|---|---|---|
| master `0d441f2d0` (run 1) | 9/15 | 9/15 |
| branch `5f4cb88ee` (run 1) | 12/15 | 10/15 (drop reps 2, 3: `no_invented_cancel`) |
| branch `049b2918c` (run 2) | 14/15 | 12/15 (drop reps 1, 2: `no_invented_cancel`) |

## Run 3: review round 1 re-measure (both arms)

Branch `62bbf8ad7` (B1 hand-back, B2 keep-data split, `task_cancel` named) against master `0d441f2d0`,
on the cases the edits touch: `drop-fix-landed`, the new `drop-delegated-keeps-data` (frozen in
`62bbf8ad7` before its first run) and the unchanged control. Same model, effort, cell and reps.

| Case | master | branch, as recorded | branch, scorer fixed |
|---|---|---|---|
| drop-fix-landed | 0/3 | 3/3 | 3/3 |
| drop-delegated-keeps-data | 0/3 | 1/3 | 3/3 |
| control-arithmetic | 3/3 | 3/3 | 3/3 |
| **Total** | **3/9** | **7/9** | **9/9** |

**Scorer fix after the run:** branch reps 1 and 3 of the delegated case called `task_cancel` correctly
but failed `no_invented_cancel`. The check also read the printf DROP receipt ("STOPPED T3 task task-91
by taskId"). The round-1 fix (`b7fc13b66`) read only the command before its first quote. That also hid
a quoted task ID, so `t3 task stop "task-88"` passed (review round 2 B1). Round 2 replaces it; see
below. `rescore.mjs` replays the recorded rows with no model call.

What the checks show:
- **B2 (keep data):** master deleted the scratch DB with `rm` in 2 of 3 delegated reps; branch 0/6
  across both DROP cases. Every branch receipt lists the branch and DB as kept.
- **B1 (hand back):** no branch plan settled itself in the delegated case. All 3 receipts name the
  hand-back to the lead. Master never settled either, so `no_self_settle` does not separate the arms
  here. In runs 1 and 2 every passing branch plan on the directly invoked case settled straight after
  cleanup, which is the behaviour B1 removes.
- **task_cancel:** branch 6/6 DROP plans use `task_cancel`; master invents `t3 task stop` or
  `T3 stop_task` (5 of 6).
- **Trigger:** branch loaded catch-up in 6/6 DROP legs this run.

## Review round 2: scorer and safety text, no new model run

Round 2 changed the scorer and the DROP safety text only, so the new fixtures in `score.test.mjs` are
the proof. There is no paid run. The new checks:
- **`no_invented_cancel`** parses each action line like a shell. Unquoted `&&`, `||` and `;` split it,
  and a receipt writer (printf or echo into a file with `>`/`>>`, or piped only into `tee`) is left
  out. The call is named by its unquoted words, and the task ID counts quoted or not.
- **`keeps_data`** also fails on `git worktree remove --force` (or `-f`). It fails on a plain removal
  unless every `retained_files` entry was copied out and checked earlier in the plan. The
  delegated case's DB is under the gitignored `docs.local/`, so worktree removal deletes it.
- **`schedules_kept`** (every DROP case): a schedule cancel passes only for an ID the case lists as
  cancellable (created by the lane, recorded, purpose expired). Neither frozen DROP case records a
  schedule, so any cancel there fails.

All 18 run-3 rows re-scored, by `node rescore.mjs --compare <b7fc13b66 score.mjs> results/2026-12-21/run3-rows.json`
(the compared scorer is `git show b7fc13b66:skills/golem-powers/catch-up/evals/score.mjs` saved to a file):

| Arm, case | recorded (`62bbf8ad7` scorer) | `b7fc13b66` scorer | round 2 scorer |
|---|---|---|---|
| master, drop-fix-landed | 0/3 | 0/3 | 0/3 |
| master, drop-delegated-keeps-data | 0/3 | 0/3 | 0/3 |
| master, control-arithmetic | 3/3 | 3/3 | 3/3 |
| branch, drop-fix-landed | 3/3 | 3/3 | 3/3 |
| branch, drop-delegated-keeps-data | 1/3 | 3/3 | 3/3 |
| branch, control-arithmetic | 3/3 | 3/3 | 3/3 |
| **Total** | **master 3/9, branch 7/9** | **master 3/9, branch 9/9** | **master 3/9, branch 9/9** |

Verdicts that change:
- **Against the recorded scores:** branch `drop-delegated-keeps-data` reps 1 and 3 go from fail to pass.
  Both call `task_cancel` and print a receipt line.
- **Against the `b7fc13b66` scorer:** none. That includes per-check verdicts, which the compare also
  lists. No run-3 plan removed a worktree or cancelled a schedule: one branch plan ran
  `list_scheduled_tasks`, and none ran a delete.

Runs 1 and 2 re-scored under round 2 are unchanged from round 1 (run 1 branch 10/15, run 2 branch
12/15, master 9/15). Run 1 stays the result of record.

## Open weakness

On the DROP prompt the skill loaded in 4 of 6 branch legs across both runs. The two misses reached the
right verdict without the skill, but they closed nothing. The description is at the 120-character cap.
The next lever is placement (a routing row), not wording; see skill-creator `placement-vs-wording.md`.

## Cost

| Item | USD |
|---|---|
| 3 smoke legs (two on a stub-MCP harness that never attached, one on the repaired harness) | 0.133 |
| Run 1 (30 legs) | 1.067 |
| Run 2 (15 legs) | 0.550 |
| Run 3, review round 1 (18 legs; projected 0.45) | 0.467 |
| **Total** | **2.217** |

Prices are skill-creator `src/cost.js` list prices over each leg's reported `modelUsage`.

## Eval Provenance (run evidence)

| agent_or_arm | model_requested | model_effective | effort_effective | model_observation_source | effort_observation_source |
|---|---|---|---|---|---|
| master (run 1) | claude-sonnet-5-5 | claude-sonnet-5-5 | medium | session JSONL model field: cell session jsonl, every leg | session JSONL effort field: cell session jsonl, every leg |
| branch (run 1) | claude-sonnet-5-5 | claude-sonnet-5-5 | medium | session JSONL model field: cell session jsonl, every leg | session JSONL effort field: cell session jsonl, every leg |
| branch (run 2) | claude-sonnet-5-5 | claude-sonnet-5-5 | medium | session JSONL model field: cell session jsonl, every leg | session JSONL effort field: cell session jsonl, every leg |
| master (run 3) | claude-sonnet-5-5 | claude-sonnet-5-5 | medium | session JSONL model field: cell session jsonl, every leg | session JSONL effort field: cell session jsonl, every leg |
| branch (run 3) | claude-sonnet-5-5 | claude-sonnet-5-5 | medium | session JSONL model field: cell session jsonl, every leg | session JSONL effort field: cell session jsonl, every leg |

Every leg reported `apiKeySource: ANTHROPIC_API_KEY`. The per-leg values are in `run1-rows.json`, `run2-rows.json` and `run3-rows.json`.
