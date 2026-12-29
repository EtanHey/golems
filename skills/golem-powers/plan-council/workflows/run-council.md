# Run a Plan Council

## Inputs

- One immutable plan/spec path and, when reviewing execution, its exact head SHA.
- Declared author identity and family (the author identity holds no seat; its family should). A family is a model family as defined in [SKILL.md § 2 Merge](../SKILL.md#2-merge), never the vendor name `claude`.
- Complete lane list, read-only repo path, collab path, and one sentinel per seat.

## Pre-flight

1. Write the three briefs from [../references/seat-briefs.md](../references/seat-briefs.md), replacing
   every bracketed placeholder. Do not supply a common rubric.
2. Start R1–R3 as 3 visible T3 children, per the seat launch contract below. The R4 seat is vacant: never dispatch a Neon or Gemini judge (owner ruling 2026-12-01, `/agent-routing` § Antigravity (Neon/Gemini)).
3. Within 30 seconds of its dispatch, verify each child with one `t3_thread_read`. Confirm its effective model, brief,
   repo, and read-only constraint. A missing/mismatched seat is not a council; relaunch it.
4. End your turn; each judge's completion wakes you. Do not poll or `tail -f` the append-only collab.

## Seat launch contract

Each seat is one `delegate_task` whose text is `Read and follow <brief-path>`:

| Seat | Required pin (`target.model`) |
|---|---|
| R1 | `node scripts/model-roles.mjs claude.judgment --field model` |
| R2 | `node scripts/model-roles.mjs codex.implement --field model`; verify model and phase effort. |
| R3 | `claude-fable-5-2` (Fable 5.2), from an apex lead |
| R4 | vacant (owner ruling 2026-12-01): no Neon, Gemini or substitute judge is launched. |

Resolve the roles from the golems
checkout. Choose effort per `/large-plan` phase with a why and pass it in `target.options`; Claude `default` omits it.
Verify effective values; never pretend a rejected model override worked. R3 remains the separately
declared third-family contract, outside these role mappings.

## Harvest and gate

1. Wait for all three distinct sentinels by marker count.
2. Run `python3 <plan-council-skill-dir>/council_lint_cli.py <collab> --seat <R1|R2|R3> --sentinel <seat-sentinel> --author-seat <author-voting-seat-or-nonseat-id>` for each seat, with every lane. If the author improperly took R2, pass `--author-seat R2`; when the author holds no seat, pass its non-seat ID. The CLI extracts a sentinel-delimited seat ballot from the shared collab before applying file-scoped rules.
3. Run `python3 <plan-council-skill-dir>/council_bias.py` across the ballot directory. Reject any declared merge that differs from
   `min(non-author-family)`.
4. Publish a table of lane scores, conservative reads, numeric bias, verdicts, and top changes.
5. Dispatch the lift round for every lane below 8.

If a running contract changes, send the correction with `t3_thread_send`. Editing its brief after boot does not
update the running judge.
