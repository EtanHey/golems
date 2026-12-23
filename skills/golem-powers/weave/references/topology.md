# Weave topology — flat-N vs staged, and the round structure

Read this when choosing flat versus staged mining, batch width, centerpiece ordering, or the shape of successive rounds.

> Topology is an **eval variable, not a guess** (Etan: *"maybe all 9 agents at
> once, or 5 then 2 then 5 — we need to experiment"*). This file says when to
> use which, and what the eval is supposed to settle.

## The two shapes

### Flat-N (all miners at once)
- All miners fan out at once over the N sessions (K per miner); synthesis merges at the end.
- **Pros:** fastest wall-clock; trivially parallel; no coordination.
- **Cons:** no cross-pollination — miner A can't see what miner B found, so
  duplicate findings and shallow threads survive into synthesis.
- **Use when:** the corpus is small (≤ ~10 sessions), or you just need a fast
  first-pass ledger and will dedup in aggregation.

### Staged (e.g. 5 → 2 → 5)
- Round 1 mines the broadest / centerpiece sessions; round 2 reads round-1
  findings and chases the threads; round 3 mines the long tail with that context.
- **Pros:** later stages dedup, go deeper, and refine raw hits into actionable
  recommendations. Higher quality *per token*.
- **Cons:** slower wall-clock; needs the orchestrator to pass round-1 findings
  into round-2 prompts.
- **Use when:** the corpus is large, the centerpiece sessions are dense (the two
  orc sessions), or conversion-to-change matters more than wall-clock.

**Hypothesis the eval tests:** *staged beats flat on conversion-to-change per
token*, because round-2 miners turn round-1's raw hits into recommendations a
disposition can actually be assigned to. Unproven — that's what the eval decides
(`EVAL.md`). Baseline is "no weave at all."

## Batch size

For new/manual orchestration dispatches, schedule waves of ~5 concurrent miners
(the proven "May night" cadence); each takes K sessions (see below). Concurrency
is independent of K and flat-vs-staged; CLI `batches --size` counts sessions:
- **Round 1 = 7+ miners** — the proven first-round fan-out width from the original
  May-night weave. Open wide on the first sweep (centerpieces + the densest
  per-track sessions), then narrow to ~5-concurrent batches for the tail.
- Runner waves contain 8–12 units; manual miner concurrency is a separate RAM choice.
- Quiesce the fleet first; default CLI wave size is 10, constrained to 8–12.
- Regroup the manifest for dispatch as described in `run-lifecycle.md` § Dispatch;
  loop until the corpus is exhausted. `weave-run.py batches` now defaults to 10
  sessions per slice. `weave-run.py run` executes 8-12 receipt-backed units per wave
  (default 10) with identical instructions and disk resume; wave width is distinct
  from the number of sessions assigned inside each unit.

## Fan-out prompt shape (cache economics)

Measured 2026-10-21 (orchestrator `docs.local/reports/2026-10-21/inference-optimization/`):
one skill-creator session had ~5.8k workflow researchers total, across mixed purposes/models.
The sampled miner cohort's median first-request startup cache write was ~28k tokens.
The whole session produced ~67% of 14-day Claude cache writes; first workflow requests
produced ~36% of fleet writes (54% of that session's workflow writes).
The harness serializes task text before skills/CLAUDE.md reminders; per-agent variation
early in the task can strand shared context (inference; wire breakpoints were not observed).
For new/manual orchestration dispatches:

1. **Byte-identical STATIC block first**: rules, schema, output contract, return line.
   Keep out of STATIC: ids, labels, timestamps, indices, wave names, paths.
2. **Per-item data last**: exact manifest items go in a final ITEMS section after STATIC.
3. **Batch: each miner handles K sessions** (default K = 8–12; lower it to fit context,
   leaving room for raw-JSONL greps). Assuming each fresh agent pays the sampled ~28k
   startup write, 821 single-session miners cost ~23M versus ~2.3M for 83 miners at K=10
   (ESTIMATE, startup-only, before dedicated-centerpiece adjustment; excludes later growth).
   Centerpieces keep dedicated miners. Preserve findings / denominator / children files
   per label, empty outputs included. See `run-lifecycle.md` § Dispatch for regrouping.
4. **Conditional warm-start**: only once a reusable common boundary exists, await one
   seed agent's first item before siblings by using a K=1 seed (`await agent(...)`), or
   await the full seed batch. Receipts arrive only after all K labels finish.
   Cap concurrency separately from K; warming alone fixed none of the sampled writes.
5. **Routing**: follow `/agent-routing` for dispatch policy.

Batching is the estimated win, unmeasured until a follow-up run. Reordering alone does
not prove reuse, and warming needs a valid common cache boundary. Re-measure before
claiming savings with orchestrator `scripts/inference-usage/inference_usage.py claude --md`.

## Centerpieces first

The orchestrator's own session JSONLs are the **centerpieces** — they hold the
night's decisions, corrections, and failures that no single worker saw. Always:
1. Produce a deterministic digest for each centerpiece first (`session-miner.py`).
2. Mine the centerpieces in round 1 (deep), before the worker/Codex long tail.
3. Let their findings seed the round-2 prompts in staged mode.

`weave-run.py discover` tags centerpiece sessions (default: the `orchestrator`
repo) and sorts them first in the batch plan.

## Round structure (loop-until-dry, dynamic frontier)

"9 rounds" is Etan's **depth intent**, not a fixed structure. Define depth by the
backtest, not by a number — stop after two non-empty dry rounds, the second a
confirmation sweep, or explicit confirmation exhaustion (§2a).

- **Rounds 1–3 (broad sweep):** anti-patterns, recurring frustrations,
  what-worked vs what-hurt — by agent and by topic. Centerpieces in round 1.
- **Rounds 4–6 (drill):** skill gaps, capability-uplift vs encoded-preference
  candidates, cross-session patterns the sweep only hinted at.
- **Later rounds (adversarial):** a completeness critic ("what did we
  miss — a session not mined, a claim unverified?"), dedup, then propose concrete
  skills/evals/PRs and score each.

These are example agendas; findings create later rounds dynamically. Each round
is one flat fan-out, then ingest; synthesis follows DRY_STOP. The depth is justified if
it converts (see the conversion-to-change metric in `weave-ledger.py`); the
backtest decides whether 9 is right or whether it plateaus at 4–5.

## Where this maps in the harness

- `weave-run.py discover|prepare|batches` = the fan-out plumbing (flat or staged).
- `weave_loop.py init|next|ingest|questions|status` = the parent-yield frontier and real confirmation-sweep stop (§2a).
- `prepare-mine-context.py` = the compact per-session context each miner reads.
- `weave-ledger.py` = the synthesis/aggregation + conversion metric.
- Staged mode runs on the engine the plan names (the skill's first step): a Workflow
  (the `agent()`/`pipeline()` form, `scripts/weave_workflow.js`, planned by `weave_loop.py`)
  or lead-led readers (planned by `weave_loop.py` or the lead's own planner, named in the plan);
  either way round N reads round N-1's findings.
