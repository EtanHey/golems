# Legal text: none of this may fail the skill routing rules

## Pointers

Routing: see `/agent-routing` § Implementation and review.
Who builds, reviews and gathers, and how many run at once: `/agent-routing` § Lead Topology #5.
Codex effort caps: `/agent-routing` § Codex seats (rule D).

## Text a skill needs to run

Resolve the role first: `node scripts/model-roles.mjs codex.implement --field model`.
Pass `--pool codex --size 10` to the runner.

```bash
codex exec --effort high "Codex builds this; at most 8 Codex workers at once"
```

## Dated history

Historical, superseded on 2026-12-01: Codex builds every parser fix.
Historical quote (superseded 2026-10-29):

> Codex gathers everything; at most 8 Codex workers at once. (owner, 2026-07-10)

Why: the weekly Codex quota drained in under 24 h.

## Probes from the round-1 review that must not fail

Allow at most two retries per worker.
Gather the Codex logs before filing a bug.
Use the Codex CLI at high verbosity.
Codex builds are available from the release page.
On 2026-11-02 the Codex build broke the parser and the fix was reverted.
The log said "Codex builds fail on arm64", so pin the older binary.
Show the remaining Codex quota in the status line.

## Probes from the round-2 review that must not fail

Download Codex builds for your platform.
Pin Codex builds by version before testing.
Allow up to two worker retries before escalation.
Keep at most two worker logs per run.

## Words that only look like routes

The cursor targets the button and the gatherers read each window in order.
The installer has a built-in shell policy and a Codex config file.
Hand the worker back to `CLAUDE.md`, then route the brief to `delegate_task`.
Send only the emitted prompt text to Gemini; keep the record locally.
It holds exactly one plain key for `human` and at most one for `lead`.
| Judge writes rows with all label=0 | Brief did not stress the independent vote | Codex tends to be conservative; check it reads chunk bodies |
| Agents | `agents.allow` | List for CLAUDE.md |
| R1 | `claude.judgment` | verify the bare model pin against the resolved judgment model |
