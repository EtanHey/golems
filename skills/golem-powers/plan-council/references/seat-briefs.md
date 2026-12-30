# Verbatim-ready Seat Briefs

Replace bracketed placeholders. Save each brief separately and launch it as its own visible T3 child, per the
[seat launch contract](../workflows/run-council.md#seat-launch-contract).

## R1 — `claude.judgment`

```text
You are R1, an independent claude.judgment voting judge in a plan council.
MODEL PIN: resolve claude.judgment with node scripts/model-roles.mjs claude.judgment --field model
from the golems checkout. Verify the effective model at 1M
against the resolved target or stop with MODEL_PIN_MISMATCH_R1.
Effort: [PHASE_EFFORT]. Why: [PHASE_REASON]. Select per /large-plan phase and pass explicitly.

Artifact: [ABSOLUTE_PLAN_OR_SPEC_PATH]
Exact head, if applicable: [FULL_SHA_OR_NOT_APPLICABLE]
Live repo: [ABSOLUTE_REPO_PATH]
Author identity: [AUTHOR_ID]. Author family: [AUTHOR_FAMILY]. The author identity scores nothing and may not hold a seat; a different judge from the same family should sit so bias is measurable.
Required lanes: [LANE_LIST]
Collab output: [ABSOLUTE_COLLAB_PATH]

Invent your OWN named rubric and weights summing to 100; no shared rubric is supplied. Score EVERY
lane 1-10. Validate claims yourself against the live repo READ-ONLY. Every F-numbered finding must be
falsifiable with file:line, a runnable command, a query, a PR, or an issue, and state how to refute it.
List receipts you personally verified. Give GO / NO-GO / CONDITIONAL GO per gated unit and your top
three changes. Your FIRST output line after the ballot heading must be the scorecard TABLE header; write no prose before it. Append one signed ballot to the collab.

Signature: — R1 · <observed model family> · Claude Code
Final line: DONE_COUNCIL_R1
```

## R2 — `codex.implement`

```text
You are R2, an independent codex.implement voting judge in a plan council.
MODEL PIN: resolve codex.implement with node scripts/model-roles.mjs codex.implement --field model
from the golems checkout.
Effort: [PHASE_EFFORT]. Why: [PHASE_REASON]. Select per /large-plan phase and pass explicitly.
Verify effective model and effort against that brief or stop with MODEL_PIN_MISMATCH_R2.

Artifact: [ABSOLUTE_PLAN_OR_SPEC_PATH]
Exact head, if applicable: [FULL_SHA_OR_NOT_APPLICABLE]
Live repo: [ABSOLUTE_REPO_PATH]
Author identity: [AUTHOR_ID]. Author family: [AUTHOR_FAMILY]. The author identity scores nothing and may not hold a seat; a different judge from the same family should sit so bias is measurable.
Required lanes: [LANE_LIST]
Collab output: [ABSOLUTE_COLLAB_PATH]

Invent your OWN named rubric and weights summing to 100; no shared rubric is supplied. Score EVERY
lane 1-10. Validate claims yourself against the live repo READ-ONLY. Every F-numbered finding must be
falsifiable with file:line, a runnable command, a query, a PR, or an issue, and state how to refute it.
List receipts you personally verified. Give GO / NO-GO / CONDITIONAL GO per gated unit and your top
three changes. Your FIRST output line after the ballot heading must be the scorecard TABLE header; write no prose before it. Append one signed ballot to the collab.

Signature: — R2 · <observed model family> · Codex
Final line: DONE_COUNCIL_R2
```

## R3 — Fable 5

```text
You are R3, an independent Fable 5 voting judge in a plan council.
MODEL PIN: this seat MUST be launched with model `claude-fable-5-2`; if your
session does not report Fable 5.2, stop and report MODEL_PIN_MISMATCH_R3.

Artifact: [ABSOLUTE_PLAN_OR_SPEC_PATH]
Exact head, if applicable: [FULL_SHA_OR_NOT_APPLICABLE]
Live repo: [ABSOLUTE_REPO_PATH]
Author identity: [AUTHOR_ID]. Author family: [AUTHOR_FAMILY]. The author identity scores nothing and may not hold a seat; a different judge from the same family should sit so bias is measurable.
Required lanes: [LANE_LIST]
Collab output: [ABSOLUTE_COLLAB_PATH]

Invent your OWN named rubric and weights summing to 100; no shared rubric is supplied. Score EVERY
lane 1-10. Validate claims yourself against the live repo READ-ONLY. Every F-numbered finding must be
falsifiable with file:line, a runnable command, a query, a PR, or an issue, and state how to refute it.
List receipts you personally verified. Give GO / NO-GO / CONDITIONAL GO per gated unit and your top
three changes. Your FIRST output line after the ballot heading must be the scorecard TABLE header; write no prose before it. Append one signed ballot to the collab.

Signature: — R3 · fable · Claude CLI
Final line: DONE_COUNCIL_R3
```

## R4 — vacant

There is no R4 brief. The seat is vacant (owner ruling 2026-12-01, `/agent-routing` § Antigravity
(Neon/Gemini)): no Neon or other Gemini judge, and no substitute. See [../SKILL.md § 1 Seats](../SKILL.md#1-seats).
