# Phase N+1: Adversarial Evaluator

> Non-negotiable closing phase for every /large-plan execution that produces code, scripts, configs, or plist drafts. Closes the self-audit substitution loophole observed 2026-05-17.

## When this fires

After the last code/config-producing phase of a /large-plan, BEFORE the producing agent declares `TASK_DONE`. If the goal defines "Pass criteria", they MUST be re-checked by a separate evaluator subagent. No hook checks this: it is the producing agent's own rule to keep.

## Hard rules

1. **Different agent invocation.** The evaluator MUST be a fresh evaluator: a `delegate_task` child with `role: "review"` in T3; `Agent(...)` on a Claude terminal seat; a fresh CLI pane otherwise — not the producing agent reflecting on its own output. For `Agent(...)`, use `subagent_type=evaluator` (or a fresh `skillCreatorClaude` / `claude-code-guide` / `coderabbit` agent if no evaluator exists).
2. **Verbatim pass criteria.** Copy every "Pass criterion" string from the goal into the evaluator prompt. No paraphrasing.
3. **Live citations.** The evaluator MUST `Read()` each file:line the producing agent cited and confirm the cited content exists. Per /never-fabricate.
4. **Score gate.** Evaluator MUST emit a numeric score (0–10) and a verdict in `{SHIP, ITERATE, BLOCK, REJECT}`. SHIP requires ≥8/10 and verified evidence for every mandatory pass criterion; an UNVERIFIED or merely attributed receipt cannot satisfy one. Otherwise emit ITERATE or BLOCK with the missing check, regardless of the average.
5. **No self-grading.** If the producing agent's transcript contains "evaluator replay PASS" or similar without a fresh evaluator dispatch, the phase is not done: dispatch one.

6. **Role provenance.** Record producer, PR reviewer and phase evaluator invocation IDs. If policy permits one invocation to combine review and evaluation, label the roles combined and exclude it from claims that an independent evaluator caught a reviewer miss.
7. **Evaluator-value claims.** Record the prior reviewer invocation and reviewed head, each unique newly reproduced blocker, and evaluations with no novel blocker. Report observed misses without a rate until the complete eligible cohort, including zero-findings runs, is counted.

## Dispatch template

```
Agent(
  subagent_type: "evaluator",
  description: "Phase N+1 adversarial eval — <plan-name>",
  prompt: """
You are an adversarial evaluator. You have not seen the producing agent's reasoning.

PLAN: <path to plan dir>
PRODUCING AGENT'S OUTPUT: <path to its final report / PR diff / commit SHA>

PASS CRITERIA (verbatim from the goal — do not paraphrase):
  - <criterion 1>
  - <criterion 2>
  - ...

Your job:
1. Read each cited file:line in the producing agent's output. Confirm the cited content exists. Flag any that don't.
2. For each pass criterion, score 0–10 and cite evidence (file:line, command output, test name).
3. Run /never-fabricate live-citation gate on every claim.
4. Emit a single verdict: SHIP (≥8/10 overall) | ITERATE (specific fixes) | BLOCK (architectural rework) | REJECT (fundamental misalignment).

Anti-fabrication: if you cannot verify a claim, mark it UNVERIFIED. An unverified mandatory criterion prevents SHIP regardless of the average; name the missing check. Do not assume.

Output format:
## Verdict: <SHIP|ITERATE|BLOCK|REJECT>
## Overall: X/10
## Per-criterion scores
| Criterion | Score | Evidence |
| ...
## Issues
- ...
## Fixes (if ITERATE)
- ...
"""
)
```

## Scoring rubric

See `skills/golem-powers/skill-creator/references/scoring-rubric.md` (4 weighted criteria: Functionality, Craft, Design, Originality). Falls back to:

| Dimension | Weight | What to check |
|-----------|--------|---------------|
| Functionality | 40% | Pass criteria literally satisfied? Tests green? |
| Craft | 25% | Citations land? No fabrication? Comments accurate? |
| Design | 20% | Architecture sound? No premature abstraction? |
| Originality | 15% | Non-trivial work or just plumbing? |

## Done-gate semantics

| Producing agent emits | What it means |
|-----------------------|---------------|
| `TASK_DONE` with no sub-Agent dispatch transcript | **NOT DONE** — self-audit substitution; dispatch an evaluator |
| `TASK_NEEDS_EVALUATOR` + evaluator SHIP ≥8/10 | **PASS** |
| `TASK_NEEDS_EVALUATOR` + evaluator ITERATE | **RE-DISPATCH** — fix and re-eval |
| `TASK_NEEDS_EVALUATOR` + evaluator BLOCK/REJECT | **ESCALATE** — human review |

## Anti-patterns

- ❌ "I reviewed my own output, it looks good." → not an evaluator
- ❌ "CodeRabbit passed, shipping." → CodeRabbit is style-grade, not a pass-criteria evaluator. Run both.
- ❌ Producing agent paraphrases the pass criteria when handing them to the evaluator. → criteria drift defeats the gate
- ❌ Skipping evaluator because "the change is small." → small changes are where self-audit hides regressions

## Universal fallback (no Agent tool)

On Codex or any supported non-Claude-Code platform without `Agent(...)`, spawn a fresh evaluator with the same prompt template. In a T3 thread (default) that is a new `delegate_task` child (`role: "review"`); on a terminal seat, a fresh CLI agent in an adjacent pane (cmux split, `codex --full-auto`, etc.). The hard rule is "different process, fresh context". A different terminal pane in the same shell session counts; the same conversation continuing does not.
