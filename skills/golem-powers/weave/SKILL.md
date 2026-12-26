---
name: weave
description: "Orchestrator convergence: mine JSONLs, cite findings, route actions. Triggers: weave, run weave."
---

# `/weave`

> **Version: v1.3**

> **At convergence, fan out deep cross-session mining, then prove each finding
> turned into a real change — or kill it.**

`/weave` is an orchestrator-only convergence skill. Workers do not self-invoke
it. It mines across recent Claude and Codex sessions, verifies the findings, and
routes every finding through an action ledger. The ledger's strict
conversion-to-change metric is the anti-waste spine: fan-out without disposition
and verified change is not convergence.

## First step: choose the reader engine

Before any reader starts, the lead picks one of the two engines below and writes it in the
run plan with one line of why: `Engine: <workflow | lead-led readers> - <why>`. Neither is the
default; a plan with no engine line is not ready to start readers.

| | Inner-looping dynamic workflow | Readers led by the lead, with the runner |
|---|---|---|
| Who starts readers | Claude Code's Workflow tool: one `agent()` per round item, in waves | The lead: its own dispatches, or `weave-run.py run` for receipt-backed waves |
| Who drives rounds | The script, through a helper agent that runs `weave_loop.py` | The lead, between waves, with `weave_loop.py` or its own planner; the plan names which |
| Worked example | [scripts/weave_workflow.js](scripts/weave_workflow.js) | [§2a](references/run-lifecycle.md#2a-phase-recursion-loop--no-fixed-round-cap-2026-07-10) and the `weave-run.py run` paragraph after it |
| Brief and report | The static reader brief plus its ITEM. Readers write their item's files only; the lead writes the collab lines, not the children (an exception to "each reports to the collab" below) | One pointer brief per child; each reports to the collab |

Both engines keep the same loop and limits: finds are checked by a request that did not write them, and
a claim not yet confirmed (`verified: false`) is read again next round; every spawn pins its model; never
fast or priority. The work counts as finished, and synthesis starts, only after two non-empty dry rounds
(`DRY_STOP` in `weave_loop.py`). A plan may set an early HALT (time, budget, the owner), reported as halted,
not finished; `weave_loop.py init --max-rounds N` is one (`BACKSTOP_HIT`); no round limit is set by default.

## Non-negotiable law

- A weave run uses the formal skill through `skillcreator`; no ad-hoc "lite weave."
- The harness, high-importance routed conclusions, conversion metrics, registry
  transitions, and retro are committed artifacts. Scratch digests and findings
  may be regenerated; conclusions may not live only in `docs.local/`.
- Weekly weave readers have their own role, for reading past sessions and reporting findings: `/agent-routing` § Gathering.
- All other gather and judgment routes: `/agent-routing` § Gathering and § Role Matrix; `/agent-routing`
  `references/model-and-effort.md` § Decide From the Mission owns model/effort choice; quota-probe before launch,
  preserve worker lineage. One pointer brief per child; each reports to the collab, or, for
  tool-free readers, one result file per chunk and only the lead posts.
  No Cursor in the fleet. Cursor is retired; use supported roles through `/agent-routing`.
- New/manual dispatches give each miner K sessions with a STATIC-first prompt (centerpieces
  keep a dedicated miner; [cache shape](references/topology.md#fan-out-prompt-shape-cache-economics)),
  centerpieces first, in bounded waves. The retained legacy cursor runner is not a route
  for new work (see `/cursor-workflows`). Expand one
  flat frontier per depth; never nest `parallel()` calls.
- Rounds create rounds; stop after 2 non-empty dry rounds, the second a confirmation sweep (or explicit confirmation exhaustion); synthesis last; caps are backstops ([§2a](references/run-lifecycle.md#2a-phase-recursion-loop--no-fixed-round-cap-2026-07-10)). A zero-agent work batch is a coverage defect.
- Disk artifacts outrank agent receipts. Missing miner outputs are re-mined.
- Coverage claims start with a source census: authorized host/home/provider trees,
  plain/compressed representations, and present, indexed, archived, missing or
  excluded sources. Keep missing transcripts and excluded alternate homes visible
  in the denominator; a provider-only sweep cannot establish all-history coverage. Use `condense.py inventory-census` and record `deliberate_exclusions[]` ([corpus discovery](references/run-lifecycle.md#corpus-discovery--deliberate-self-exclusion--orcui-attribution)).
- Separate live-tail from historical-backfill coverage by host, logical session,
  format and modification window. Report discovered, admitted, checkpointed,
  indexed and excluded-old-file counts; a live canary does not prove historical coverage.
- Tool-call aggregates retain the exact input-file manifest, date/mtime cutoff,
  excluded-file counts and calls observed outside the selection. Keep a raw-to-canonical
  namespace map and raw spellings; replay the cutoff to reproduce the population.
- An index gap permits a bounded source chase only within the run's admitted corpus
  (census/manifest) or the task's explicitly authorized corpus, at cited coordinates. Preserve passage provenance
  and report the index gap; prior recoveries grant no access to private session
  homes or unmasked live jobs.
- Usage, attribution, retention and convergence comparisons follow the measurement
  contracts in [verification and discharge](references/verification-and-discharge.md#measurement-contracts).
  Missing counters and unjoined identities remain unknown, never observed zero.
- Every finding needs cited evidence and a disposition. "Never landed" claims
  require live `gh`/git verification.
- After synthesis, run the mandatory Red/Blue/Red fact-check until dry, apply
  corrections everywhere, discharge every skill edit, update the rule registry,
  and let the final boss—not the workflow—decide whether the loop may finish.
- Re-score the prior run against what actually landed. Re-poll terminal state at
  write time; stamps come from `date`; every write gets same-turn read-back.
- The successor reads the entire weave, corrections, discharge table, and every
  BROKEN-OPEN registry row, then ACKs them item by item.
- Keep this frontmatter `description` at 1024 characters or fewer; an over-long description silently
  skip-loads the skill (weave's own 1272-char description tripped this). [g1:86 → 2026-05-31.md:69]

## Trigger and decision table

| Situation | Action |
|---|---|
| **"weave"** | Arm the skill, run `scripts/convergence-gate.sh` with the fleet's mode, and wait. Never auto-fire. In a T3 fleet that means the §1.1 capture, then `--fleet t3 --t3-state <file> --t3-projects "<ids>"`. Inside T3 with `cmux` on PATH, `auto` checks both fleets. |
| **"weave now"** | Fire immediately, skipping the gate. Operator override — use only when the operator knows the fleet is quiet. |
| Gate path | Require 0 open fleet PRs, idle and settled workers, no in-flight Codex, RAM headroom, and explicit demo approval. Prefer orc's SENTINEL over raw PR count when present. |
| T3 fleet (leads/workers are T3 threads or `delegate_task` children) | Capture the `weave-t3-fleet/v1` snapshot (`references/run-lifecycle.md` §1.1): `t3_thread_list` for every fleet project, `task_status` per task, `t3_thread_read` per child the listing misses, `t3_pending_request_list` for your own thread. Then run the gate with `--fleet t3 --t3-state <file> --t3-projects "<ids>"`. It passes only when convergence is proven: any working, waiting or unknown state, missing field, duplicate row, unswept project or missing child blocks. A `result_available` task whose worker thread is unsettled blocks too: settle it first. |
| cmux fleet | Run the gate with `--fleet cmux`; it reads `cmux list-status` pane idleness. |
| Gate cannot detect a fleet | BLOCKED. Pass `--fleet` and its input; never treat "nothing to check" as converged. |
| Small corpus (about 10 sessions or fewer) | Flat fan-out may be appropriate; still verify on disk and loop until dry. |
| Large or centerpiece-heavy corpus | Use staged mining, with centerpiece digests first and later rounds seeded by earlier findings. |
| Finding is a failure | Add evidence-cited `cause_layer` and route the fix to code, instructions, or tool description. |
| Skill edit/new candidate | End APPLIED, DISPATCHED with acknowledged owner, or TRACKED with evidence; no fourth state. |
| Live sessions grow during the run | Run the delta wave and re-aggregate before close. |
| Roadmap-only model-change tracking | Do not block the run or claim it is implemented. |

## Phase gates

1. Enter through the fleet-canon-#7 claim/guard contract; `/collab-monitor` owns the concrete watcher.
2. Converge, discover, prepare, batch; write the engine line in the plan; then mine and verify files on disk.
3. Aggregate the ledger; report both strict and refined conversion metrics.
4. Re-score the prior run, red-team every load-bearing claim, and propagate corrections.
5. Discharge every edit, emit verified intent briefs and grill carryover, then run the delta wave.
6. Update the committed retro and rule registry, perform full relay, and exit only through the final boss.

## Read the relevant reference

- Running the gate (T3 snapshot schema: §1.1; cmux fleet: §1.2), discovery, mining,
  dispatch, delta wave, or miner contract? Read [references/run-lifecycle.md](references/run-lifecycle.md).
- Aggregating, re-scoring, red-teaming, correcting, discharging edits, or computing
  correction rates? Read [references/verification-and-discharge.md](references/verification-and-discharge.md).
- Emitting track intents, self-QA gates, grill carryover, name claims, or monitors?
  Read [references/outputs-and-coordination.md](references/outputs-and-coordination.md).
- Writing retros, model-change roadmap notes, registry transitions, or checking
  the artifact inventory? Read [references/continuity-and-registry.md](references/continuity-and-registry.md).
- Choosing flat versus staged topology, batch width, or centerpiece ordering?
  Read [references/topology.md](references/topology.md).

## Cross-skill routing

- `/skill-creator` owns the session-mining engine and skill evaluation.
- `/agent-routing` § Review routing owns review topology; never start a reviewer yourself.
- `/large-plan` receives mined track intents; domain leads author the plans.
- `/never-fabricate` owns evidence and verification discipline.
- `/pr-loop` owns PR conversion and review handling.
- `/orc` owns convergence detection and miner dispatch.
- Fleet canon #7 owns lead/orchestrator monitor law; `/collab-monitor` owns the concrete watcher.
