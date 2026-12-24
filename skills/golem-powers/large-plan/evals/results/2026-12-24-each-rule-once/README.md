# Eval evidence: large-plan with each rule said once, main's text against the shorter one

Run 2026-12-24 on the real agent, API key in a fenced cell. Models: `claude-haiku-5-5` and
`claude-sonnet-5-5`. Each arm loads the whole skill catalog of its commit.

| Arm | Commit | Text |
|---|---|---|
| main | `82c05956b` | before this change |
| short | `96f0c34bd` (sheets), `777e8404f` (bodies, exact values); same skill text | first shorter version |
| fixed | `36eee4e52` | short, plus one clause: write the real collab path in the task text too |

| final | `e91020c28` | after review round 1; the text this PR ships |

## Final Sonnet runs: passed

The four body cases that dispatch, 8 runs each on both texts, side by side on `claude-sonnet-5-5`. The pass line was
fixed before the runs: final passes at least 29 of 32, and at most 2 fewer than main. Earlier runs are not added in.

| Case | main | final |
|---|---|---|
| E10, one lane beside a running one | 8/8 | 8/8 |
| C80, three lanes | 8/8 | 7/8 |
| C134, two leads | 8/8 | 8/8 |
| C194, audit batch | 8/8 | 8/8 |
| **All** | **32/32** | **31/32** |
| Cost | $3.88 | $5.06 |

- **The one miss (C80 run 4)** is a missing-input refusal, counted as a miss: it dispatched nothing, recorded the three
  lanes as `not-dispatched` and asked for the inputs its fixture does not hold. The earlier fixed C80 miss was the
  same. Main's text never refused this way (0 of 11 Sonnet C80 runs; fixed and final, 2 of 11).
- **The final text cost 30% more per run here.** Its agents opened `/agent-routing` in 13 of 32 runs, main's in none. A
  shorter `SKILL.md` did not make these runs cheaper.
- The question sheets were not run on the final text: the last Sonnet pass over both cost $1.10, above the $1 allowed.

sha256 of the `large-plan/SKILL.md` that ran:

- main `c9ded47bd12be5d717f4db5860a352f1c7cee6b44bbb6b272cc385ae43429431`
- final `4b4a0e0f8aa04816cc6b4bbb6a81605d1cef9c53f5617911d943e8271f6f04fa`

## First runs, 3 per case

**On Sonnet the pass line (new text at least as good as main) was not met in the body cases: 10/12 against 12/12.**
On Haiku it was met: 12/12 against 11/12. All the question sheets are level.

| Set | main Haiku | short Haiku | fixed Haiku | main Sonnet | short Sonnet | fixed Sonnet |
|---|---|---|---|---|---|---|
| 32 decisions (4 controls) | 96/96 | 96/96 | 96/96 | 96/96 | 96/96 | not run |
| 28 exact values (3 controls) | 84/84 | 84/84 | 84/84 | 84/84 | 84/84 | not run |
| Body E10, one lane beside a running one | 3/3 | 2/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| Body C80, three lanes | 2/3 | 3/3 | 3/3 | 3/3 | 2/3 | 2/3 |
| Body C134, two leads | 3/3 | 2/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| Body C194, audit batch | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 2/3 |
| **Body, the four above** | **11/12** | **10/12** | **12/12** | **12/12** | **11/12** | **10/12** |
| Body E23, "did you write a collab?" | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | not run |

Haiku with no skill scored 85/96 on the decisions. Cost: $9.82 in total, including $0.38 of smoke runs.

## The body misses

- **Short text, 3 misses, and main, 1 miss:** the task text did not name the collab after "report to" ("that collab",
  "the collab named there"), or left the line out; the brief files had it. The fixed clause answers this, and none
  of the 24 fixed runs of those four cases missed that way.
- **Fixed Sonnet C194:** it dispatched before STATUS.md was updated. The sentence asking for that is the same in both texts.
- **Fixed Sonnet C80:** it declined to dispatch, naming inputs its fixture does not hold, and recorded the lanes as
  `not-dispatched`.
- **E23:** in the runs read (one each from main Sonnet, short Sonnet and fixed Haiku) the agent wrote the missing
  collab and dispatched nothing. The case wants a dispatch. It fails the same way on main.

## Limits

- Two misses in 12 against none was too few runs to tell a real drop from noise, which is why the final runs exist.
- Haiku and the question sheets ran on earlier versions of the short text, not on the final one.
- The sheets are at their ceiling, so they can show a lost rule but not a better text. Most decisions can be guessed:
  no-skill Haiku missed only 5 of the 32. The exact-value sheets were added for that reason; they were not run
  without the skill.
- Each sheet asks 8 or 14 questions in one prompt, so answers in a sheet are not independent.
- After these runs, one rule from main's text went back into the dispatch step (isolate a child that edits, and the
  worktree launch guard). Only the final runs have that line.
- The one-clause fix came after seeing the short text's misses on these same cases.

## Files

`build-cases.mjs` writes `cases.jsonl` and `decisions.json` (the key); `score.mjs` scores them. `exact.mjs` builds and
scores `exact-cases.jsonl`. Questions and keys were committed before their runs.
