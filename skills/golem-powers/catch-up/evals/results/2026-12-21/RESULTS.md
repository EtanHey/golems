# catch-up eval, 2026-12-21

Master's skill catalog against this PR's catalog, on the cases in `../../cases.json` (committed in
`059bfbdd0`, repaired in `5f4cb88ee` before any scored run). Every leg ran in a skill-creator catalog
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
| **Total** | **1.750** |

Prices are skill-creator `src/cost.js` list prices over each leg's reported `modelUsage`.

## Eval Provenance (run evidence)

| agent_or_arm | model_requested | model_effective | effort_effective | model_observation_source | effort_observation_source |
|---|---|---|---|---|---|
| master (run 1) | claude-sonnet-5-5 | claude-sonnet-5-5 | medium | session JSONL model field: cell session jsonl, every leg | session JSONL effort field: cell session jsonl, every leg |
| branch (run 1) | claude-sonnet-5-5 | claude-sonnet-5-5 | medium | session JSONL model field: cell session jsonl, every leg | session JSONL effort field: cell session jsonl, every leg |
| branch (run 2) | claude-sonnet-5-5 | claude-sonnet-5-5 | medium | session JSONL model field: cell session jsonl, every leg | session JSONL effort field: cell session jsonl, every leg |

Every leg reported `apiKeySource: ANTHROPIC_API_KEY`. The per-leg values are in `run1-rows.json` and `run2-rows.json`.
