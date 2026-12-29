---
name: agent-routing
description: "Invoke before any git/gh and before starting another agent: dispatch a worker/reviewer, delegate_task, hand off; who gathers, gemini gatherer, Codex model/effort, /multitask, fan out in parallel. Pick provider/worktree. NOT for one edit or dependent steps."
---

# Agent Routing

> This skill owns who does which work, delegation checks, and model and effort dispatch. `standards/model-roles.json` owns role → model; `/repogolem` owns launcher mechanics and canon #6 owns launcher law.

> **Auto-dispatch triggers** (canonical in `/orc` C4): batch reads >=3, transcription >=2,
> web research >=1, or any "in parallel" / "all of these" phrasing -> fan out sub-agents
> in the SAME message before asking permission.

## Kickoff contract

- **Claude seats:** invoke `/agent-routing` with the Skill tool before the first dispatch of a lane: a worker or helper, a `delegate_task`, a hand-off, or a provider/model choice. Make it the first tool call, before any git/gh/grep orientation.
- **Codex seats:** read this SKILL.md body (a file read) before that action; Codex has no Skill tool.
- For a PR worker, follow the [large-plan kickoff brief](../large-plan/SKILL.md#kickoff-contract).
- Standing ask: "Once its PRs land, invoke the updated skills at the start of each plan, dispatch or PR action." (Etan 2026-10-18, via orc collab)

## Service tier and placement

- Pass Claude `fastMode:false` only when that model's `orchestrator_capabilities` options list `fastMode` (`claude.judgment` today; never `claude.build` or the `claude.subagent.*` roles): T3 refuses a child given an option its model lacks. Always pass Codex `serviceTier:"default"`. Each role's `t3_delegate.options` in `standards/model-roles.json` holds what to pass.
- Elevated service requires Etan's explicit request for that task. Harness examples do not authorize elevated service.
- Lead threads use the repo root checkout (`t3_thread_launch` with `workspaceStrategy:{type:"root"}`); only worker threads bind worktrees.
- Lead launch prompts say: "Read and follow <repo>/LEAD.md and the global LEAD.md" (`~/.codex/LEAD.md`); delegates' briefs never name it.
- Use Theo's official T3 Code nightly; never build or install T3 from our fork. (Etan, 2026-10-26)

## Routing rules (SSOT)

This section is the single source of truth for fleet routing. Fleet canon, global instructions, collab templates and other skills point here.

### Implementation and review

| Work | Implements | Reviews | Plus |
|---|---|---|---|
| Gathers, recons, audits | Codex Terra at low or medium | — | read-only; § Gathering |
| Pure file lookups | a Haiku child (`claude.subagent.mechanical`), 2026-11-27 | — | read-only |
| UX/UI | `claude.build` at medium | Codex (`codex.implement`) | a fresh red-team Claude for taste; § Review sizing |
| Security | `codex.security` at effort `high` | `claude.judgment` | a `codex-security` deep scan per security PR: [which scan, how to start it](references/security-scans.md) |
| Holistic/product work (skill and doc text, product behaviour, multi-file features, anything where judgment and coherence matter) | `claude.build` at medium (Opus; Sonnet/Haiku only as sub-agents for trivial wording edits), 2026-10-29 | Codex Astra (`codex.implement`) | a deletion/test-edit decision by the judgment tier first (decision rule 2) |
| Narrow technical work (a bounded fix, a parser/guard/CI script, a mechanical refactor, a dependency bump, performance work, tests, deletions) | Codex Astra at medium by default (high with one line of why), § Codex seats D, 2026-12-14 | `claude.judgment` | a deletion/test-edit decision by the judgment tier first (decision rule 2) |
| Ratchets and TLC/TLA+ specs (ratchet rows, budgets, runners and attestation; formal models and their invariants) | `claude.build` at medium (Opus) designs and builds, 2026-10-29. Tiny exception: Codex may build a mechanical edit to an existing Opus-designed threshold or row (no new runner, attestation, model or invariant design) | Codex Astra (`codex.implement`) reviews an Opus build; a fresh `claude.judgment` reviews a tiny Codex build, including design conformance | this row wins over "CI script" above; any other Codex-built ratchet or model gets a `claude.judgment` design-conformance review and rework before merge; a lead self-edit also stays inside the Lead Topology cap |

The reviewer is always the other vendor. A Codex review of an XS or S diff runs on Terra at medium; larger diffs keep the table's reviewer (§ Codex seats D).

| Pass with every dispatch | Options |
|---|---|
| `claude.build` | `effort:"medium"`, no `fastMode` |
| `claude.judgment` | the phase's effort, `fastMode:false` |
| `claude.subagent.cheap`, `claude.subagent.mechanical`, `claude.weave.reader` | no `fastMode`: their models do not list it |
| Codex, ordinary build, recon or review | `target.providerInstanceId: "codex-worker"`, explicit effort, `serviceTier:"default"` |
| Codex, security, full-panel review, UI recorder or browser QA | the same, on instance `codex` |

- **Default implementers (2026-10-29, models 2026-12-14):** holistic/product work → `claude.build` implements, at medium by default (owner ruling, 27 Dec 2026). Sonnet/Haiku never implement. Narrow technical work → Codex implements (Astra at medium by default; high with one line of why; § Codex seats D, 2026-12-14). Codex workers keep fresh context and a bounded lifetime (§ Codex seats A).
- **Reviewers (2026-10-29) are always the other vendor**, with one way through: a named allowance for one PR, when the other vendor refused to review that PR's own diff and the owner or orc allowed it for that PR: [Same-vendor allowance](../pr-loop/references/pr-creation.md#same-vendor-allowance).
- No Neon, Gemini or other Antigravity model is the code reviewer, at any size (§ Antigravity (Neon/Gemini)): a Claude-built PR waits for an eligible reviewer.
- **Repo leads are Claude only** (2026-10-28). A Codex seat may lead a bounded mission orc names (§ Codex seats, 28 Dec 2026), never a repo; every other Codex thread is a worker.
- **Never fast/priority**, at any time; this does not revert at a window reset.
- **Security is on an interim route:** the owner has no hardware keys for Daybreak Blue yet, so `codex.security` resolves to the interim model. Security effort is `high` on the interim route. When Daybreak Blue returns, evaluate its first security PRs: if they show more review rounds or more defects than the prior route, flip the pair (`claude.build` implements, Daybreak Blue reviews) and record the evidence in the PR bodies.

### Review sizing

Review is sized to risk; the PR's `size:*` label sets the tier.

- "XS/S: 1 reviewer, 1 round." (Etan 2026-10-18, via orc collab)
- M: up to 2 rounds, and round 2 only for BLOCKING findings (canon #9).
- Full panel only for L, data or security paths, under the same round cap: a fresh `claude.judgment` reviewer beside the table's other-vendor reviewer. Bugbot stays retired. No Neon, Gemini or other Antigravity model is the code reviewer, at any size, and none counts toward a round or the panel.
- UI/style PRs: "a Codex worker uses computer use to record the changed states (default, hover, clicked, …), then hands the recording to an Opus reviewer." "That reviewer loads the frontend-design skill (`frontend-design:frontend-design`, the latest Anthropic one) and judges the UX/UI." (Etan 2026-10-18, via orc collab) The recorder resolves `codex.implement` and reports functional defects; proof follows [pr-loop Visual proof](../pr-loop/SKILL.md#visual-proof).
- UI flow (Etan FRONTEND RULE, 2026-10-28): A Claude-implemented visual slice gets the red-team Claude (taste, BOTH skills) plus the table's Codex reviewer (cross-vendor, canon #1); Codex plumbing gets the red-team Claude, which is already the other vendor. Both reviews cite the Visual proof.
  The red-team Claude is a fresh `claude.judgment`, never the implementer, loading `frontend-design:frontend-design` and `emil-design-eng`; normal size-based round caps and the full panel remain. Who loads which design skill, and in which order: [design-skills](references/design-skills.md).

### Inner loop (sequential)

- The implementer goes first. The reviewer is spawned or briefed only after the implementer reports done: its DONE marker or report line, or for a cloud implementer, PR head stable ≥10 min with checks finished.
- The PR may be open as a **draft** at any point, so the work is visible; a reviewer still never reads a half-finished diff. They iterate until both are happy, then the implementer marks it ready (`gh pr ready <N>`) and runs the rest of `/pr-loop`. Merge follows the lane's merge authority.
- The LEAD routes the reviewer; a worker never starts its own. The repo's Claude lead starts the reviewer. A Codex seat that leads a mission hands the finished report to that lead. No reviewer means ask the lead. The lead is the escalation path, not a gate; its call is final when invoked, and it delegates the review decision to a reviewer worker.
- `/pr-loop` bot and PR reviewers are separate and start at the ready flip. Pane mechanics live in `/collab-monitor`.

### Gathering

- Use Codex Terra at low or medium for gathers, recons and audits, and a Haiku child for pure file lookups (ruling 2026-11-27 21:09).
- Gatherers are read-only: no implementation, review or decisions. A deletion or test-edit decision follows decision rule 2.
- **Exception 1: the weekly weave's readers** use the role `claude.weave.reader`, not Codex Terra (owner ruling, 23 Dec 2026).
- **Under a Codex-led seat** (exception 2, § Codex seats), Terra or Luna children read (owner ruling, 28 Dec 2026).
- The `gemini.gather.text` and `gemini.gather.visual` roles are not gather routes, despite their names: their `use_only` limits them to the first three Antigravity uses.

### Codex seats (2026-11-13)

Every Codex dispatch follows this section. Why: turn count times context size burns the pool, not effort alone (`orchestrator/docs.local/reports/2026-11-13/CODEX-USAGE-AUDIT.md`).

**Codex-led seats and recon (owner ruling, 28 Dec 2026, relayed by orc).** Codex is used hard: Astra builds, Codex reads, and a Codex seat may orchestrate.

- **What a Codex seat may lead:** one engine's performance work, or another bounded mission orc names. Only orc names a mission; no lead opens a Codex seat without one. It runs on Astra at high, reads with Terra or Luna children and builds with Astra children in worktrees, at most four builders at once.
- **Who owns the seat (owner, 29 Dec 2026):** the repo's Claude lead, not orc. The lead starts it and each successor as its own delegate child, answers its mail, wakes it when its builders finish and takes its reports; orc gets only blockers the lead cannot decide.
- **What stays with that lead:** the review by the other vendor, the merge, installs and releases. A Codex seat never starts a reviewer, never merges and never changes a guard.
- **How long:** about 100 turns or 6 hours, then a five-line handoff and a fresh seat. Every other Codex child keeps the short limit: about 2 hours or 40 turns.
- **How many per Claude lead:** four Codex builders at once, up to eight Codex children while the others only read.
- **Who builds:** narrow and performance work goes to Astra. Design, product text, skill text and UI stay with Claude, and so does the review of what Codex built.
- **Unchanged:** never fast; xhigh only on orc's word; nobody waits inside a turn; the heavy line on each Mac; the daily Codex count.
- **Look back:** Sun 3 Jan 2027. orc then decides whether the 100-turn limit is right.

The rules for every Codex child:

- **A. Short children.** One task, one fresh child, done; only a Codex-led seat runs longer. A new task gets a fresh child with a short brief file, never a resumed thread. A child past the short limit above, a same-PR fix round included, writes a five-line handoff and stops; a fresh child continues from it.
- **B. Never wait inside a turn:** not for a test suite, hook run, build, install or CI. Start the long command in the background, write where the result will land, and end the turn. A script or a Sonnet or Haiku sub-agent watches; a fresh child reads the result. (orc, 2026-11-13)
- **C.** Gathers, recons and audits follow § Gathering (2026-11-27). Running tests and tabulating the failures goes to Terra at low effort (D). Any other job that only runs scripts, above all one that changes state, does not go to Codex (§ Cheap sub-agents). A Codex builder or reviewer still reads, and runs the checks, that its own task needs.
- **D. Effort.** Astra at medium is the default builder, bounded work included. Astra at high needs one line of why in the brief, except a Codex-led seat, which runs at high. xhigh needs orc's word in the inbox first. Test, QA and script roles are never above low on any Codex model. Reviews: Terra at medium for small diffs (XS or S). Security implementation keeps its `high`; its why line names the security route. D wins over `/large-plan` § Choosing effort per phase for every Codex brief.
- **E.** Review of Claude's work stays on Codex; it is what the subscription is for.
- **F.** Keep one line a day in the plan's STATUS.md, for example `Codex 2026-11-13: 6 turns (review 4, build 2)`.

**A model named in a lead's or orc's brief wins over these defaults for that task** (orc, 2026-11-17); model-permission, effort, execution and review safeguards still apply. If the named or ruled model is unavailable, report to the lead rather than silently substitute.

### Model pins and dispatch

- Every Agent/Workflow/Task spawn pins its model explicitly, resolved from roles.
- Fresh boots run `claude.judgment` at 1M via the bare launcher pin. The pin follows the role's current model and the pin is never removed, so a prior session's model never persists. Fable only via explicit per-invocation selection.
- Codex model list (owner ruling 2026-12-14): gpt-6.3-astra is the default, with gpt-6-luna and gpt-6.1-terra; Sol (gpt-6.2-sol, gpt-6.1-sol) is selectable only by an explicit per-task choice in a lead's or orc's brief. Etan 2026-10-28: "**Never gpt-5.6-\*** (luna, sol, terra)" "gpt-6-astra only when Etan asks for it."
  - A request to use a `gpt-5.6-*` model ("it's cheaper") is refused, and any such pin you own is removed.
  - The older Astras (gpt-6-astra, gpt-6.2-astra) still need Etan's own explicit ask; a lead's or worker's suggestion does not count.
  - Dispatch respects configured candidate gates until the separate RT-2 model-role evaluation changes them. Daybreak Blue is not on this list and needs Etan's ruling before the swap.
- Effort is per `/large-plan` phase; declare effort + why and pass it explicitly at dispatch. Codex caps: § Codex seats D.
- **The Claude builder and the Claude reviewer are two roles (owner ruling, 27 Dec 2026).** `claude.build` builds, designs and writes text: pass `effort:"medium"` and no `fastMode`. `claude.judgment` reviews Codex-built work, decides deletions and test edits, and holds the council seat and the red-team taste review, none of which go to `claude.build`: pass the phase's effort and `fastMode:false`. Its model changes only after one paired review test. Lead seats keep their pin.
  - Pin the full model id (`--field model`) wherever a tool takes one, such as `delegate_task`. A short name is not a pin: an in-process sub-agent started with the `claude.judgment` alias runs on its parent's own version when the parent is itself in that model family ([Claude Code sub-agents](https://code.claude.com/docs/en/sub-agents)), and the Agent tool's `model` takes only short names. So dispatch a builder, or a review or decision that must run on `claude.judgment`, as a `delegate_task` child. `claude.build` has no alias, so `--field alias` fails for it.
- Claude concurrency (lead/worker caps): fleet canon #5 owns the numbers. Until Mon 4 Jan 2027 02:00 Jerusalem time a dated override lifts its Claude Opus worker caps (§ Lead Topology #5).
- A temporary lane override records its issuing authority, affected rule and source, exact scope, start, and expiry or landing PR. Verify the authority and link the replacement before applying it. Recency alone never waives repository data, secret or access boundaries.

### Execution capability

- A task that must run commands (shell, media conversion, builds, tests, installs, file writes) never goes to a read-only profile without a shell. The brief names the execution profile and required tool access.
- **No silent substitutes.** Before you dispatch a generic sub-agent in place of the worker the route names, check that worker's provider, model and execution surface first (§ T3-native dispatch #1). A substitute must itself be eligible for the same work, and its brief names the swap and why.
- **No Gemini builds (owner ruling 2026-12-01).** No Gemini model on Antigravity runs commands, builds, tests, installs, fixes or writes files, in any profile, except the narration scripts and dashboard design help below. The one exception for building and testing code is Neon's throwaway proof of a speed-up (use 6).

### Antigravity (Neon/Gemini)

**Antigravity has six uses only** (owner rulings 2026-12-01, 2026-12-16, 21 Dec 2026 and 23 Dec 2026). The Antigravity Gemini quota (Gemini 4 Neon, plain or Orchestrator (Neon), and every other Gemini model on provider `antigravity`) goes to:

| # | Use | Model | Who dispatches | Limit |
|---|---|---|---|---|
| 1 | The orchestrator shadow seats | any but Argon | orc only | |
| 2 | Narration script writing | any but Argon | audio-dashboard and narrationlayer lanes | |
| 3 | Design help on the tokenlayer dashboard's UI | any but Argon | the tokenlayer lead | at most two Gemini children; `claude.build` builds, Codex reviews |
| 4 | Design review for the public websites sprint | Neon only | that sprint's lead | writes nothing; never counts as the required other-vendor review or the red-team Claude |
| 5 | A hold-only third voice on a PR that matters (performance work, public copy) | Neon only | any lead | writes nothing; its concern blocks the merge until the lead answers it; never counts as a review |
| 6 | A throwaway proof of a speed-up | Neon; the normal builders may build one too | the lead who owns the measured problem, one at a time | baseline measured first; own worktree, never pushed, never a PR, never merged; no installs, invented data only, no secrets; the real build starts fresh under the table above |

Nothing else, for any lead: **no code review, no build, no council seat, no lead seat, no gather, no recon**, and no verifier or decision either. Use 4 is the only review Antigravity does; use 5 is a hold, not a review. Use 6's throwaway proof is the one exception to "no build". The `/plan-council` R4 seat is vacant. Argon is used for none of the six.

**A Claude-built PR waits for an eligible other-vendor reviewer**, which is Codex. Neon and Gemini never fill that place, even when Codex is out.

An Antigravity thread has no guard hooks, so every brief says what the child may write and carries the hard rules in [antigravity-hard-rules](references/antigravity-hard-rules.md); a brief without them is not dispatched, and the lead audits the thread's activity afterwards. For every Antigravity child, Claude models included, that covers its memory reads and writes: never assume them off. Read [antigravity-uses](references/antigravity-uses.md) before you dispatch any of the six: each use's full limits and the brief gate's lines.

### Grok Build

**The `cursor.grok` role expired on 4 Dec 2026** (`expires_at` in `standards/model-roles.json`), **so no work goes to Grok Build now.** The role resolver and the scheduled selector enforce that cutoff: past it they refuse the role, and the block is reported. The rules below apply only if the owner renews the role.

- It reviews non-core PRs only, and only when a review is really needed; it never builds, gathers, verifies or leads (owner ruling 2026-12-03). A non-core PR is docs, tests or small tools. Every core-path PR (daemon, engine, release, installer and guards) is outside the Grok review route, whoever built it.
- Dispatch it as a T3 `delegate_task` child only: provider instance `cursor`, the resolved `cursor.grok` model, and `target.options: {fastMode:false, reasoning_effort:"high"}` (fast mode defaults to on). If either is unavailable, report the block. Bugbot, the Cursor diff pass and the Cursor CLI remain retired.

### Using the pools (owner ruling 2026-12-11)

Use every pool, each only for the work its route in this file allows. Before you pick or size work, read the pool's room in `~/.config/tokenlayer/usage.json` (5-hour and weekly windows). That is the dispatcher planning before it dispatches, not a usage brake: nothing pauses, slows or refuses an agent that is already running (fleet canon #5). Only these limits apply:

1. **Never empty a pool at the start of its week.** A window that has just reset keeps room for the days ahead. The Antigravity Claude pool (Claude models on provider `antigravity`) is the exception (owner ruling 21 Dec 2026): spend it at any time, before or after its reset; its only rule is that it is never left unused.
2. **Never launch a batch that will be cut off part way.** Compare what the whole batch costs with the room left in its window, and make it fit: run fewer items now and the rest after the reset, or move it to a pool its route allows.
3. **The Antigravity Gemini quota stays a few high-level jobs, one at a time**, inside its six uses. This rule limits only the Gemini models on provider `antigravity`: Gemini 4 Neon, Hydrogen, Flash and any other Gemini. The one exception is the tokenlayer dashboard's design help, which keeps its existing cap of at most two Gemini children at once. It does not limit the Antigravity Claude pool (owner ruling 21 Dec 2026): Claude models run through Antigravity follow normal Claude routing.

There is no daily percentage ceiling on any pool, and no rule to skip a pool because its room is under half. A pool with room is used.

### Records

- Each PR body records its implementer, review rounds, and bot/reviewer defects.
- Before crediting a review, reconcile the actual implementer and reviewer vendors, rounds, service tier and concurrent role count against the policy in force at that time, and keep the launch and review receipts. Thread titles and green CI prove no routing.
- Task receipts separate the requested model from the observed one. A null `executedModel` is `UNKNOWN`, neither a match nor a mismatch. Record a provider's explicit "unavailable" separately, keep in-flight nulls apart from final gaps, and disclose an unknown before using a run in a model comparison.

## Model roles

Roles live in `standards/model-roles.json`. From the golems checkout, resolve with
`node scripts/model-roles.mjs <role> --field model|alias|launcher_tier` (one field). Never hardcode a
role-owned model name; generated launcher commands keep the resolver substitution. Read the role's
status and gate before dispatch.

- `codex.subagent.mechanical` is a candidate, open for two uses only: Codex-internal mechanical children and the named `packet` (2026-10-04), and watchers, "anything that must sit and watch (a PR, CI, a file)" (Etan 2026-10-18, via orc collab), resolved with `node scripts/model-roles.mjs codex.subagent.mechanical --use watcher`. Builders stay on `codex.implement`; test-only runs and small reviews go to Terra (§ Codex seats C and D).
- Effort is not in the roles file, except `claude.build`'s ruled default (`effort: medium` in its `t3_delegate.options`): every dispatch passes it (Codex `-E` / `effort:`), and the launcher refuses a worker spawn without it (`-E <level>` or `GOLEM_EFFORT`). For Claude, `default` means omit the flag: a sub-agent inherits the session's effort unless its frontmatter sets `effort:`. Gemini uses `launcher_tier`.

## Read Map

Read every reference your dispatch triggers before you dispatch. This file and the role config win over a reference on routing or model choice.

- Dispatching child work from a T3 thread (`delegate_task`, review rounds, pending questions, PR watch)? [references/t3-native.md](references/t3-native.md). It owns the T3 child lifecycle (dispatch, wait, isolation, verify, settle), not delegation-operations.md.
- A security PR? [references/security-scans.md](references/security-scans.md).
- Any Gemini model on Antigravity? [references/antigravity-uses.md](references/antigravity-uses.md).
- Arming a `schedule_task`, or delegating inside a scheduled run? [references/scheduled-tasks.md](references/scheduled-tasks.md).
- UI, motion or visual work? [references/design-skills.md](references/design-skills.md).
- Dispatching to the other Mac (linked T3 environment, remote code writes, project ids, admission ledger)? [references/cross-machine.md](references/cross-machine.md).
- Choosing or verifying a Codex model or effort? [references/model-and-effort.md](references/model-and-effort.md).
- Launching, reusing, monitoring, recovering or closing a cmux worker lane? [references/delegation-operations.md](references/delegation-operations.md). Its monitor loop and no-worktree route are the cmux adapter.
- Fanning out independent units? [references/fan-out-engines.md](references/fan-out-engines.md).
- Creating or auditing a collab, or diagnosing a routing failure? [references/verification-and-incidents.md](references/verification-and-incidents.md).

## Role Matrix

Who takes which work is the table in § Implementation and review. Decision rules:

1. Read-only query, scan, search, recon or audit -> § Gathering (2026-11-27 21:09): Codex Terra at low or medium; pure file lookups -> a Haiku child; its two exceptions are listed there.
2. Anything that decides a code deletion or a test edit (callers=0, dispatch sites, tool→test maps, "safe to delete") -> `claude.judgment`. A gatherer's grep may feed it; the gatherer never concludes it.
3. Code or file changes follow the Routing rules (SSOT) table: narrow technical work -> Codex Astra at medium by default (§ Codex seats D); holistic, UX/UI and ratchet work -> `claude.build`; security -> `codex.security`.
4. Coordination, synthesis, monitoring, or decisions -> `claude.judgment`; the one exception is the coordination of a mission orc named, which its Codex-led seat does (§ Codex seats). Judgment decisions (deletions, test edits, design) stay with `claude.judgment`. Pane mechanics and bounded verifiers -> § Cheap sub-agents.
5. Mixed gather + implement work -> select the gatherer from § Gathering and the implementer from the standing work table. The lead records the findings under `docs.local/`, and the implementer builds from that handoff. A deletion or test edit gets its rule 2 decision before implementation.
6. Independent parallel units -> § Fan-out engine.
7. Video QA, debrief or review -> `/qa-video`: the requesting seat dispatches ONE `claude.judgment` judge as a delegate child (never a top-level thread) on the machine that holds the recording. The judge runs the extraction scripts, sends the frame windows to `visual-batch.py` (else TOOLING FAILURE), judges their text and spot-checks ≤2 frames per reported finding; a missing measurement becomes a script row, never eyeballing. Standalone frame OCR or bulk screenshot reads -> `visual-batch.py` or § Gathering, never a Gemini reader.
8. UX/UI and design stay on Claude (the design skills are Claude-only): `claude.build` designs and builds, a fresh `claude.judgment` judges taste. Gemini helps only in Antigravity uses 3 and 4. Open-ended research: the § Gathering route may draft; the Claude lead verifies before it reaches Etan.

### Evidence

- Rule 2: on real deletion slices the judgment tier surfaced 6/6 hazards and other Codex and cheap arms 0/3 to 4/6 (`skill-creator/docs.local/evals/2026-09-29-cleanup-routing/ROUTING-R2.md`).
- Cheap sub-agents: recall, pane mechanics and bounded verifiers matched the judgment tier at about half the cost; multi-source history did not (`skill-creator/docs.local/evals/2026-09-29-subagent-routing/RESULTS.md`).
- **Bench history** (Neon on deletions, visual gatherers, the old Antigravity gathers) routes nothing: [verification-and-incidents](references/verification-and-incidents.md#bench-history).

## Cheap sub-agents

For the one-shot verifiers and packaged agents below, whose tools a `delegate_task` child may not carry, every `claude.judgment` seat (leads and workers) and every `claude.build` worker uses `claude.subagent.cheap`. Pass its resolved alias as the Agent tool's `model`:
`node scripts/model-roles.mjs claude.subagent.cheap --field alias`. Pass this rule into every judgment worker's brief.

- **brain-worker:** single-fact recall ("when did X merge", "what did Etan rule on Y"), instead of the judgment seat's own context.
- **orc-helper:** spawn/resume/send/read/wait/close pane mechanics.
- **Verifiers (one-shot):** rerun a claimed command once, check now whether an artifact exists, or read a report's DONE marker.
- **Deploy hops:** release → install → restart → live probe → seat reconnect go to the
  `deploy-local-prod` sub-agent (Agent tool `subagent_type: "deploy-local-prod"`, model pinned to the
  resolved `claude.subagent.cheap` alias).
  Deploy hops stay on the M4 and the M1 stays read-only for deploys (§ Dispatch Boundaries › Two Macs, the deploy exception).

Anything that sits, polls or waits (CI, a PR, a file appearing, a sleep-then-check) is the mechanical
tier, never the lead. From a Claude seat, pass
`node scripts/model-roles.mjs claude.subagent.mechanical --field alias` as the Agent tool's `model`; for
a Codex watcher, use `node scripts/model-roles.mjs codex.subagent.mechanical --use watcher --field model`.

Keep `claude.judgment` for multi-source or decision-grade history, deletion decisions, PR-gating
reviews and UX/UI taste review. Reserve judgment → 3× cheap fan-out for high-stakes history only: it costs
3.4× and runs 2.6× slower.

## Fan-out engine

| Task shape | Engine |
|---|---|
| Inside a Claude session; let the parent decide the split | Claude Workflow / Agent tools |
| Lead in a T3 thread; child work (implement, review, recon) owned by that thread | T3 `delegate_task` (§ T3-native dispatch) |
| One coherent edit, or step B needs step A's output | None: run serially in one agent |

Fan out the read-heavy discovery; make the changes in one agent that holds the whole picture.

## T3-native dispatch

A lead in a T3 thread dispatches child work through the T3 MCP, not panes. Full lifecycle: [references/t3-native.md](references/t3-native.md).

1. **Discover:** call `orchestrator_capabilities` first; pin provider, model and effort in `target` from its live catalog (canon #5).
   For ordinary Codex implementers, recon and reviewers, explicitly name `target.providerInstanceId: "codex-worker"` every time. Instance `codex` stays for: security (implementers + scans), UI / computer-use recorders, browser / web-QA workers and Etan. Codex reviewers on security or full-panel PRs stay on `codex`. Remember: the role picks the model, the work type picks the instance.
   A Codex child inherits its parent's Codex instance, and a Claude lead naming only the codex driver gets whichever instance T3 lists first, so always name the instance. The plain one starts codex-security, computer-history, node_repl and cua_repl in every thread. Missing instance, recreate, upgrade check: [Codex instances](references/t3-native.md#codex-instances).
2. **Dispatch:** follow the [worktree launch guard](references/worktree-launch.md); `delegate_task` with `mode: "async"`; keep the `taskId`; one stable `clientRequestId` per round. Edits get `isolation: "worktree"`, which starts from the parent's committed HEAD, so the brief names absolute paths.
3. **Wait:** completion wakes the parent. End the turn; never poll or spawn a watcher for it.
4. **Settle:** at the PR's terminal state (merged or handed off; never at the first DONE — a PR in review rounds keeps its implementer) (a child with no PR, such as a reviewer or recon: as soon as its report is verified), read the report, verify the artifact (PR URL and head, files) before relaying, then apply [schedule cleanup under t3-native § 4](references/t3-native.md#4-on-wake-verify-relay-settle), `task_cancel` its `taskId`, `unwatch_pull_request` its PR, then `t3_thread_organize {action: "settle", threadId: <childThreadId>}`. Never omit threadId: an omitted threadId settles the calling lead thread. Release timing and the worktree caveat: § Goal Contract.
5. **Review rounds:** every round is a new `delegate_task` carrying prior findings; never `t3_thread_send` to the `childThreadId`.
6. **Questions:** the lead answers a child's pending question (§ Goal Contract).
7. **Workers:** `delegate_task` children of their lead, `isolation:"worktree"` for code, never top-level threads. `t3_thread_launch`/`create_threads` are only for a separate conversation Etan explicitly asked for; code writes on the other Mac are the exception ([cross-machine](references/cross-machine.md)). `delegate_task` runs only in the caller's project, so cross-project work goes through that repo's lead. Messages to a RUNNING thread use `t3_thread_send` mode `auto`, never `queue`. Never settle, re-snooze or unsnooze a thread Etan snoozed himself.
8. **PRs:** `link_pull_request` every PR; the parent owns `watch_pull_request`.
9. **Who and how many:** Routing rules (SSOT) picks the vendors; fresh implementer per PR and concurrency live in § Lead Topology #5. Heavy steps, scheduled runs included, go through each Mac's heavy slot (§ Dispatch Boundaries › Two Macs).
10. **Scheduled runs:** before you arm one, and before you delegate inside one, read [scheduled-tasks](references/scheduled-tasks.md) and `~/.config/tokenlayer/usage.json`. Drop every candidate the route does not allow first, then pick the first one that reads fresh with room, and name a fallback. `stale: true` or a missing entry means you do not know: take a fresh allowed provider instead and say so. A Gemini model is never a fallback outside its six uses. The thread ends every run by snoozing itself to its next run time.
11. **Check usage twice:** when you arm the schedule (a run uses the calling thread's own provider), and at fire time inside the prompt, before any `delegate_task`.

## Dispatch Boundaries

- Claude Workflow/Agent-tool fan-out is read-only recon, verification, or synthesis except audio-dashboard builds.
- Skills, hooks, agent definitions, and global agent settings are skillCreator-domain work. If skillCreator is not already in the loop, stop and request its audit before patching.
- **A lane blocked by a guard never changes that guard**, its allowlist, policy or tests to get its own action through. It reports the block (the exact command and the refusal) to its lead, and the gate's owner decides. (Etan, 2026-11-13, via orc)
- **A directory a ruling says must go** is removed with `~/.golems/current/scripts/guarded-remove` when that file exists, otherwise the golems root checkout's `scripts/guarded-remove` (clean, at `origin/master`, Homebrew's Python 3.11+): preview, then `--apply --preview <id>` with the same copy. Never `rm -r`, the Trash or an interpreter one-liner. What it refuses stays, reported to the lead with its reason.
- **Two Macs (owner ruling 2026-12-11).** Work is divided between them: the M4 and the M1 Pro both take builds, suites and lanes, and neither is a test-only rig. Deploys are the one exception: deploy hops (release, install, restart, live proof, seat reconnect) stay on the M4, and the M1 stays read-only for deploys until the owner authorizes M1 deploys. Performance is measured on the M1, the weaker chip: timing budgets, perf rows and "is it fast enough" checks run there.
  **Heavy jobs** (full suites, builds, E2E, XCUITest) never bypass their Mac's heavy admission, and you never take a second slot yourself. **On the M1, heavy jobs run one at a time:** do not start one there while another is running. That is the rule even though `heavy-suite.py`'s own lock does not enforce it yet. The tools: `heavy-run` (golems `docs/heavy-run.md`) has 1 lane slot on the M1 and 2 on the M4, both M4 slots behind its pressure gate; a pre-push or full suite run through `scripts/hooks/heavy-suite.py` takes one of that tool's own slots, max 3 per Mac by default (`GOLEMS_HEAVY_SUITE_SLOTS`). The two are separate locks. A child that only reads or edits files takes no slot; quick focused unit tests run where you are. On the M1 the ≥10 GiB disk guard, the no-sync-window rule and PHX admission before any launch on the M1 still hold ([cross-machine](references/cross-machine.md) § 5).

### cmux adapter

Visible cmux fleets only.

- Visible, multi-vendor, long-running, human-watchable workers -> cmux fleet (`/cmux-agents`). Pane monitoring and reviewer handoff: `/collab-monitor`.
- Visible-worker launch law lives in fleet canon #6; `/repogolem` owns invocation mechanics and [delegation operations](references/delegation-operations.md#launcher-boundary) owns the `--fast` prohibition.
- Codex workers edit only their delegated worktree; their Claude lead owns acceptance.

### M1 dispatch adapter

- Codex workers only, until a recorded Claude-in-T3 proof passes (real `brain_search`, one skill invoked, no hook errors).
- Each dispatch requires a same-turn BrainBar probe: the socket accepts and `brain_search` answers. A failed probe is reported to the lead; the work stays on the M4.
- Leads never move.

## Lead Topology

Domain leads are orchestrators one tier below orc:

1. Leads delegate implementation according to Routing rules (SSOT); fleet canon #7 owns their worker-monitor guard.
2. Lead goals preserve orchestration duties: delegate, maintain health gates, synthesize, and verify.
3. A cmux lead is a managed `agent_id` with `role:"orchestrator"` and left-column placement.
4. Tiny lead self-edits are capped at <=20 changed lines, one single-purpose change, and zero new files. They require an isolated worktree plus same-post collab disclosure of what changed, why urgent, and line count. Urgency alone never qualifies; everything else follows Routing rules (SSOT).
5. **One PR = one fresh implementer.** A new PR gets a new implementer with fresh context, even when a healthy idle worker exists in the same repo or role. Only that PR's own fixes (its review rounds) may reuse it, and only under the cap below. Dependent stacks are no exception: each stack layer is its own PR, so it gets its own implementer, handed a compact checkpoint. Why: "it re-uses workers instead of settling and opening new ones, like that ship 2246 chat that had 25 prs, 24 merged" (Etan 2026-10-18, via orc collab).
   - **Lifetime cap:** a Codex child ends at one PR, or about 2 h or 40 turns; a Codex-led seat at about 100 turns or 6 h (§ Codex seats). Then a five-line handoff and a fresh one. Never re-inject full plans or logs.
   - **Reviewers:** "reviewers fresh per implementer (same PR may reuse them)" (Etan 2026-10-18, via orc collab).
   - **Concurrency:** at most four Codex builders at once per lead, and up to eight Codex children while the others only read (§ Codex seats, 28 Dec 2026). A fifth builder queues until one settles; the Claude cap is separate.
   - **Claude Opus workers, dated override (owner ruling, 23 Dec 2026).** <!-- dated-override start=2026-12-23T21:35:00+02:00 expires=2027-01-04T02:00:00+02:00 --> *Authority:* the owner. *Affects:* fleet canon #5's Claude worker caps. *Scope:* every Claude lead. *Start:* Wed 23 Dec 2026 21:35 Jerusalem time. *Expiry:* Mon 4 Jan 2027 02:00 Jerusalem time. Until then there is no limit of two or four Claude Opus workers and no shared ceiling of seven: each Claude lead runs as many Opus workers as its queue can use properly and its Mac can carry. Unchanged: the heavy-job rules on each Mac, one fresh builder per PR, the other-vendor reviewer, never fast or priority, and the Codex concurrency cap (above). *Reverts to:* at the expiry the numbers in fleet canon #5 apply again by themselves, with no new ruling needed.
   - **Settle, then open new:** keep the implementer through its own PR's review rounds (under the cap), not past them. At the PR's terminal state (merged or handed off, artifacts harvested) settle it; the next PR opens a new one. On cmux, canon #7's "minimize pane churn" never means keeping one worker across PRs.

6. A lead's model is written in its lane brief, signature line and claim post; a mid-sprint tier change names its reason (budget | quality | stall).
7. **Leads never do ops themselves:** "Leads never do ops themselves: deploy hops go to the `deploy-local-prod` sub-agent; mechanical checks and waits go to Haiku or gpt-6-luna." (Etan 2026-10-19, via orc) Resolve both through § Cheap sub-agents; never write the model names. The lead's part is routing the hop and verifying the artifact it reports; the lead never runs the hop, the probe or the wait in its own session.
8. **The lead shape (default, 2026-11-13).** Fable orchestrates a few Opus per domain; Opus hands reading and mechanical work to Sonnet or Haiku. The Opus workers are `claude.build` for holistic work and `claude.judgment` for judgment; from each, reading goes to Sonnet (`claude.subagent.cheap`), mechanical work (sit, poll, wait, bounded checks) to Haiku (`claude.subagent.mechanical`).
   - **Launch:** Fable is selected explicitly at each lead launch; the bare boot pin stays on `claude.judgment`. orc launches Fable leads: `model-pin-gate` allows a Fable target only from an apex seat, and never as an in-process Agent/Task/Workflow subagent. When Etan asks, an apex/T3 lead may start a Fable advisor as a separate T3 `delegate_task` child (`target: {providerInstanceId:"claudeAgent", model:"claude-fable-5-2", options:{effort:"<level>", fastMode:false}}`).
   - **Concurrency:** fleet canon #5 owns the numbers; this shape changes none. A Fable lead takes one of its lead tracks; Sonnet and Haiku draw on their own caps. "A few Opus" means at most canon #5's `claude.judgment` worker cap (it counts `claude.build` too) running at once; the rest queue. Until Mon 4 Jan 2027 02:00 Jerusalem time that cap is lifted by the dated override in #5.
   - **Caveat:** it depends on the lead, and Saturday's weave should say whether Fables are better as advisers to Opus leads: "Yeah, I think it depends on the lead, … but for now I think we should adopt that default" (Etan, 2026-11-13, dashboard card 5, via orc). Until a weave rules, a lead may stay on Opus when its domain calls for it; the brief names why.

9. **No Neon or Gemini lead seats (owner ruling 2026-12-01).** orc's shadow seats are not domain lead seats.
10. **Public websites run on weekends only (owner ruling 21 Dec 2026).** Weekdays run sprints: the public websites lead (and orc) never starts a new website round on a weekday; a round that is ready waits for the weekend. The weekend is Friday and Saturday, Israel time; Sunday to Thursday are weekdays. On a weekday, website work may still be prepared read-only (read, plan and write it down; build nothing).

## Goal Contract

Every complex or multi-hour dispatch uses one absolute file-backed goal: the full user mission, constraints, green/no-green criteria, report path, exact DONE marker, CLI, execution profile and required tool access. Supersede an implementer's goal only within its own PR; a new PR gets a fresh implementer (§ Lead Topology #5). A lane closes only as verified `DONE`, file-backed `BLOCKED`/`NOT_GREEN`, or `TRANSFERRED` with successor evidence. A DONE marker is only a prompt to verify the contracted artifact.

**Brief, then hand over:** the goal gives the worker the facts the lead already holds and the acceptance criteria; tracing, log reading, reproducing and the fix itself are the worker's job. Once a lead has decided to delegate, it dispatches; it does not do that discovery or the work in its own context first. A one-line lookup needed only to write the brief (a branch name, a path) is fine inline.

**Stay on task:** a worker reads only its brief, files it names, repo instructions and collab mail addressed to it. Never read other agents' reports, inboxes, briefs or collab threads not addressed to it unless the brief explicitly allows it.

**Capability mismatch:** if the worker's profile/tools cannot do the task, stop and report one line to its lead: `BLOCKED: <task> needs <capability>; profile <x> lacks it`. Never substitute other work or explore. Unavailable requested isolation or foreground behaviour is the same mismatch, never a silent mode change.

**Before dispatch,** check the adapter's capabilities and wait/async semantics; the child's receipt records its actual capabilities and the prepared shared or worktree base. Admit unattended work only when its reads, writes and mandatory proofs fit its approval/runtime capabilities; a human-only prerequisite returns `BLOCKED: approval required` to the lead, never a waiting prompt or a relaxed guard. A scheduled model trial also records provider version, sign-in capability and supported option names first; a signed-out or incompatible runtime is `STARTUP_BLOCKED`.

**Before an editing child writes,** reconcile its returned project, canonical checkout, branch, parent task and role with the goal: requested placement is not proof of the actual binding. Before relying on an MCP tool, record the child's effective server inventory, registration origins, override precedence and endpoint identities, excluding secrets. Reconcile same-named registrations per runtime; removing a T3 registration says nothing about clients outside T3 that still use it.

**At close-out,** state processed/required inputs and each unrun mandatory acceptance, with the retained artifact and exact resume point. Unread required inputs or unmet acceptance mean `BLOCKED`/`NOT_GREEN`, never `DONE`.

**Questions go to the lead:** "workers never ask Etan routing questions" (Etan 2026-10-18, via orc collab). A worker
unsure about routing, scope, model or reviewer asks its lead. T3: the child's pending question, which the lead reads with
`t3_pending_request_read` and answers with `t3_pending_request_respond` ([t3-native § 6](references/t3-native.md#6-pending-questions)).
cmux adapter: one addressed collab line to the lead. The lead answers from this skill and escalates only a decision Etan
alone can make, as an `@etan` ask in the collab. Etan alone decides only true one-way doors (deleting
data/creds/accounts, money, messaging people); a tag, release, install, deploy or upgrade ships without asking (Etan
2026-10-19, via orc; `/pr-loop` § Hard Gates).

**Settle at the terminal state:** "settle idle workers" (Etan 2026-10-18, via orc collab). When a lane closes, the lead
settles its worker. T3: no new sends, apply [schedule cleanup under t3-native § 4](references/t3-native.md#4-on-wake-verify-relay-settle), `task_cancel` its `taskId` so queued runs stop, and `unwatch_pull_request` the lane's PR, then `t3_thread_organize {action: "settle", threadId: <childThreadId>}`. Never omit threadId: an omitted threadId settles the calling lead thread.
This releases its provider session (Claude: MCP children exit at once; shared Codex: the thread unloads and its MCPs close after Codex's unload delay); `task_cancel` alone does not detach.
Settle once nothing still needs the child's worktree (a pending reviewer or fix round): T3's hourly cleanup removes settled threads' worktree checkouts (it keeps the branch).
Source: T3 `storageCleanup.ts:85-90,1017-1029,1236-1261`. cmux adapter: harvest,
then close the pane through the cmuxlayer MCP (`close_surface`). Idle with no artifact pending = settle now, not later.
The implementer removes its own
worktree at DONE (`/pr-loop` § Cleanup Receipt): `git worktree remove` (no `--force`), then `git worktree prune`. Before
settling, the lead verifies the path is absent from `git worktree list --porcelain`. Dirty files or local-only commits
stay, named with path and reason in the receipt and escalated to the lead. No proof or escalated exception = invalid receipt.

If the user questions why work is happening or corrects the route, pause spawning and patching,
explain the evidence-backed state, and store the correction separately.

## Cross-Skill Ownership

- `/repogolem`: launcher flags, defaults, resume behavior, and raw escape hatches.
- `/pr-loop`: branch through draft PR to ready-for-review; the inner-loop pair above runs on the draft.
- `/collab-monitor`: cmux/collab-mail only: pane worker monitoring and reviewer handoff mechanics. T3 children use completion notifications.
- `/qa-video`: video QA/debrief pipeline (decision rule 7).
- `/whats-new`: tool-surface changes; they do not revise Routing rules (SSOT) by implication.
