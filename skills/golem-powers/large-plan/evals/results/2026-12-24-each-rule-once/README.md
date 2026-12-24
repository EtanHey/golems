# Eval evidence: large-plan with each rule said once, main's text against the shorter one

Run 2026-12-24 on the real agent, API key in a fenced cell, 3 runs per case. Models: `claude-haiku-5-5` and
`claude-sonnet-5-5`. Each arm loads the whole skill catalog of its commit.

| Arm | Commit | Text |
|---|---|---|
| main | `82c05956b` | before this change |
| short | `96f0c34bd` (sheets), `777e8404f` (bodies, exact values); same skill text | first shorter version |
| fixed | `36eee4e52` | short, plus one clause: write the real collab path in the task text too |

## Result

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

- Two misses in 12 against none is too few runs to tell a real drop from noise. Settling it needs a larger Sonnet
  sample on both texts, which was over this task's spending limit.
- The sheets are at their ceiling, so they can show a lost rule but not a better text. Most decisions can be guessed:
  no-skill Haiku missed only 5 of the 32. The exact-value sheets were added for that reason; they were not run
  without the skill.
- Each sheet asks 8 or 14 questions in one prompt, so answers in a sheet are not independent.
- After these runs, one rule from main's text went back into the dispatch step (isolate a child that edits, and the
  worktree launch guard). No run here has that line.
- The one-clause fix came after seeing the short text's misses on these same cases.

## Files

`build-cases.mjs` writes `cases.jsonl` and `decisions.json` (the key); `score.mjs` scores them. `exact.mjs` builds and
scores `exact-cases.jsonl`. Questions and keys were committed before their runs.
