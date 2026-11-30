# Research intake coordinator

Status: the receiving seat routes the whole batch here and ends its turn.
You own the report/prompt lifecycle, verification and one return summary.
Read the supplied verifier parameter; do not pick a separate implicit default.
You skip SKILL.md intake dispatch; never recursively dispatch a coordinator.
The brief names the lead as step owner; you cannot self-override the family rule.

## Intake and concurrent work

1. Inventory every supplied link, including already-filed reports. Delegate
   harvest/readback/filing/NotebookLM mirroring to a Drive-write-capable child per
   /agent-routing § Execution capability; wait for its receipt. Its task: locate the
   R-number prompt; use /drive-filing for the project destination. File the report
   as R{NN}-<slug>-result in results/ beside prompts/, verify by readback and
   record export_route. Missing associations stay PARKED, not guessed. Brief that
   child as the coordinator's harvest child: skip SKILL.md intake dispatch, verify
   nothing, and return the filed links plus a local export path for each report.
2. Pin the grounding corpus/code revision. Split on report headings and freeze
   exact numbered claim lists before grading. Pass each child its section,
   citations, list, baseline and references/verifier.md; require exact ID coverage.
3. Resolve the verifier role and validate the live T3 catalog before fan-out.
   Record model, effort and fast-mode setting; these are ordinary subscription
   workers, not paid eval cells.
4. Start section verifiers. While they run, organize reports and associated
   prompts and orchestrate the lifecycle; the Drive-capable child performs its
   Drive/NotebookLM steps. Keep verification moving while waiting for its receipt.
   Do not promote unverified conclusions into context or memory as facts.
5. Collect evidence and send the flags, VERIFIED audit and decision-critical
   unresolved queue to one adjudicator. Normally use the other family. An
   explicit step-owner same-family override doubles the random VERIFIED audit
   from 85 to 170 (all if fewer); record that override and sample seed/IDs.
6. Follow references/adjudicator.md for audit expansion, final counts/rates,
   VERIFY-SUMMARY.md and safe fact/correction/proposal storage. Return one batch
   summary with per-report filed links, R-number associations, verdict counts,
   storage evidence, unresolved items and lifecycle gate results.

## Visible section verifiers

Use T3 `delegate_task`, not a headless CLI. Resolve `VERIFIER_ROLE` (default
`claude.research.verifier`) from `standards/model-roles.json` using
`scripts/model-roles.mjs`; pass the resolved model explicitly and pin
`providerInstanceId: "claudeAgent"` with high effort. Call
`orchestrator_capabilities` first and use the role's catalog-supported options.
The fleet rule "never fast" means: pass `fastMode: false` wherever the model offers that option,
and pass no fastMode option for a model that does not offer it (`claude.research.verifier` in T3; model per `standards/model-roles.json`).
The resolved `claude.research.verifier` model's lack of this option does not make its section pending. Keep
`claude.judgment` (model per `standards/model-roles.json`) only as an explicit escalation for a contested section;
record the reason and resolved model, with fastMode:false when offered.

Run at most 2 concurrent verifier children (fleet canon #5); queue the rest and
start the next queued section only when a running child finishes. This is an
upper bound, not permission to exceed shared fleet capacity: count any `claude.judgment`
escalations inside the judgment-worker and shared judgment ceilings too.

Use a pinned clean checkout. Dispatch with `isolation: "shared"` and instruct
children not to write, edit, install, store memory or spawn children. If the
runtime offers a read-only mode, select it; approval-required is not read-only.
Record the source head before dispatch and verify it is unchanged after results.

Create one visible child per frozen section, with only its section, sources,
fixed claims, pinned baseline and verifier rubric. Do not pass other sections,
other verdicts, private answer keys or the full report. Each task is read-only,
no children or memory writes; return JSON to the coordinator. Logical input
isolation is not OS filesystem confinement. The coordinator validates exact ID
coverage before persisting results.

Retain each task ID, child thread link, selected/observed model and options,
verdict artifact and unresolved state. A failed launch stays pending: record its
real exit code or signal and the stderr line naming the problem, redacting
credentials before saving or sharing it. If T3 exposes only a structured error,
record that exact error and mark exit/signal/stderr unavailable; never invent
an underlying cause or replace it with a generic success/failure label. Never
load an API key or retry with an API launcher to work around a child failure.

For an explicit Codex-family override use `delegate_task`, the resolved model,
serviceTier default and high effort. Switch adjudicator family as required.
Send the flags, VERIFIED audit and critical unresolved queue to a separate
adjudicator in two steps. First send only the fixed claims and original sources,
without verifier verdicts, rationale, corrections or paths to those artifacts.
Collect its returned blind grades. Only then supply the verifier verdicts for
comparison and reconciliation. Record both timestamps in the receipt as
`blind grades returned at` and `verifier verdicts supplied at`, with result and
message links; the first must precede the second. A verifier never adjudicates
its own section. No verifier writes memory.
