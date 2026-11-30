---
name: agent-routing
description: "Invoke before any git/gh and before starting another agent: dispatch a worker/reviewer, delegate_task, hand off; who gathers, gemini gatherer, Codex model/effort, /multitask, fan out in parallel. Pick provider/worktree. NOT for one edit or dependent steps."
---

# Agent Routing

> This skill owns fleet routing rules, role selection, delegation checks, review ownership, and model/effort dispatch policy. `standards/model-roles.json` owns role → model; `/repogolem` owns launcher mechanics and canon #6 owns launcher law.

> **Auto-dispatch triggers** (canonical in `/orc` C4): batch reads >=3, transcription >=2,
> web research >=1, or any "in parallel" / "all of these" phrasing -> fan out sub-agents
> in the SAME message before asking permission.

## Kickoff contract

- **Claude seats:** invoke `/agent-routing` with the Skill tool before the first dispatch of a lane: a worker or helper, a `delegate_task`, a hand-off, or a provider/model choice. Make it the first tool call, before any git/gh/grep orientation: live misses open with `git status`/`gh pr` and never load the skill (PR15 trigger eval, 2026-10-19).
- **Codex seats:** read this SKILL.md body (a file read) before that action; Codex has no Skill tool.
- **A lead's kickoff brief** to a worker names the skills the worker invokes (`/large-plan`, `/agent-routing`, `/pr-loop`).
- Standing ask: "Once its PRs land, invoke the updated skills at the start of each plan, dispatch or PR action." (Etan 2026-10-18, via orc collab)
- Why: Claude T3 leads made 0 Skill calls on Oct 16–18 while all three lead skills sat in their catalog (skill-edits audit, 2026-10-18).

## Service tier and placement

- Lead launch prompts say: "Read and follow <repo>/LEAD.md and the global LEAD.md" (`~/.codex/LEAD.md`, installed from the private global instruction source). Neither shared instruction body imports the lead layer; delegates' briefs never name it.
- Every delegate/sub-agent explicitly passes Claude `fastMode:false` or Codex `serviceTier:"default"`. Elevated service requires Etan's explicit request for that task.
- Mechanics (2026-11-19): pass Claude `fastMode:false` only when that model's `orchestrator_capabilities` options list `fastMode` (Opus today). Never pass it to Haiku or Sonnet: T3 refuses the child ("Unknown option fastMode"). Each Claude role's `t3_delegate.options` in `standards/model-roles.json` holds what to pass.
- Harness examples do not authorize elevated service.
- Lead threads use the repo root checkout (`t3_thread_launch` with `workspaceStrategy:{type:"root"}`); only worker threads bind worktrees.
- Use Theo's official T3 Code nightly; never build or install T3 from our fork.

Attribution: Etan, 2026-10-26.

## Routing rules (SSOT)

This section is the single source of truth for fleet routing. Fleet canon, global instructions, collab templates and other skills point here; models resolve through `standards/model-roles.json`.

### Retired provider (2026-11-27)

No Cursor in the fleet. Source: orc → all leads, 2026-11-27 21:09 IST, **NO CURSOR IN THE FLEET**. Etan: "why are we using my cursor usage again...? I need the usage kept for grokbot, and cursor doesnt have that good of models anyway". Never use Cursor as worker, gatherer, verifier or reviewer; Bugbot is retired too.

### Gathering

**Current gather route (orc → all leads, 2026-11-27 21:09 IST).** This ruling replaces the gather row and supersedes older gather defaults, including Codex seats C and its fallbacks:

> "Gathers, recons and audits: Codex Terra at low or medium (Codex is the pool to lean on). Pure file lookups: a Haiku child."

Use Codex Terra at low or medium for gathers, recons and audits; use a Haiku child for pure file lookups (2026-11-27 21:09 ruling). Keep gatherers read-only: no implementation, review or decisions. A deletion/test-edit decision still follows decision rule 2. Pin the explicitly ruled model; do not substitute an old gather role's model.

`standards/model-roles.json` is unchanged in this PR. Its `gemini.gather.text` and `gemini.gather.visual` assignments need follow-up reconciliation, along with a dedicated gather role for the new ruling. Until then, this dated ruling owns gather selection.

**Historical gathering guidance below is superseded for gather selection by the 2026-11-27 21:09 ruling.** Retain its quotes and measured evidence as provenance, not current dispatch instructions.

**Antigravity is an underused pool (2026-11-08, Etan, via orc; corrected ruling).**

> "we gotta be using agy much more, … y'all arent doing what I asked for."
>
> "ummm I never said all these need to go there??"
>
> "claude usage through agy is now natively supported in t3 code, so we can use this too. we now have 2 percent of it left for the next 15 hours so we should deplete it but also from now on we can utilize it (and maybe bench it against normal claude? to see if its on par with normal claude code same models?)"

Draw on Antigravity much more where it fits: Gemini Flash AND Claude via agy, now natively supported in T3 Code. There is no blanket Gemini-first routing and no ban on agy Claude/GPT. The 2026-11-01 agy-Claude rule and all existing routing guardrails stand unchanged. The quoted quota/window is the dated snapshot. A same-model bench of agy-Claude versus native Claude Code is pending, owned by orc; no result is claimed.

Superseded for gathers by the Terra/Haiku rule above: Easy gathers go to Antigravity Flash-high at any depth (the 2026-11-02 rule below); Codex Luna/Terra or Claude Haiku are the fallback when Antigravity is out (the 2026-10-28 rule below). Other gathers go to Antigravity first when Gemini Argon is out (the 2026-11-01 rule below). A `gemini.gather.*` gatherer gathers and verifies; Gemini handles the helper-eligible shapes described in the Role Matrix and decision rules below. A gatherer never implements, reviews or decides. Older Gemini models keep that gather-only rule; Hydrogen may build under § Execution capability (2026-11-20 ruling). Gemini 4 Neon is not a gatherer tier: it sits in the judgment tier beside Opus (§ Neon judgment tier, 2026-11-24). No Cursor in the fleet: never route a worker, gatherer, verifier or reviewer to Cursor.

### Execution capability

A task that must RUN COMMANDS (shell, ffmpeg/media conversion, builds, tests, installs, or file writes) never goes to a read-only gatherer profile (agy `gatherer`, no shell). The brief names the execution profile and required tool access.

**Gemini 4 Neon and Hydrogen may build (2026-11-20, Etan).**

> "You have the exception." / "just test it for fuck's sake." / "neon and hydrogen too tbh and MAYBE argon, and all their versions, orchestrator and none"

The change for Orchestrator (Neon) is permanent. On 2026-11-24 Neon moved up to the judgment tier (next block); Hydrogen stays here.

- **In force:** a lead may give Gemini 4 Neon or Hydrogen (plain or Orchestrator, provider `antigravity`) a task that writes files and runs commands, in a worktree, in `full-access` mode.
- **Older Gemini models:** keep the 2026-11-02 gather-only rule — use the `gatherer` profile, or `video-qa` only to describe what frames show, with the QA verdict staying with Claude; never send older Gemini models command execution, builds, tests, installs, fixes or file writes (the `shell-worker` profile included).
- **Hydrogen stays build-only:** it never reviews, never sits on a council, never holds a lead seat and never merges on its own verdict. Its builds are reviewed by Sol or Claude. Deciding a deletion or a test edit follows decision rule 2.
- **Brief rule:** a brief to a Gemini builder child must say what it may write and carry the hard rules itself (worktree only, no `rm -r`, no secrets, no live store, no host), because those threads run without guard hooks.

### Neon judgment tier

**Gemini 4 Neon gets the same standing as Opus (2026-11-24, Etan, via orc).**

> "if not, skills should all update to make sure neon is respected just as much as opus in our /agent-routing and other skills..." (Etan, 2026-11-24, via orc)

Neon means Gemini 4 Neon, plain or Orchestrator (Neon), on provider `antigravity`. Its role is `gemini.judgment` in `standards/model-roles.json`; the role's `t3_delegate` lists the model ids, and the thinking option's name comes from that Mac's catalog. Neon is a **third vendor** beside Claude and Codex.

**Owner ruling 2026-11-24:** Orchestrator (Neon) (`gemini-pro-orchestrator-neon`) may run its sub-agents on Gemini 4 Hydrogen, within Hydrogen's existing limits. Gemini 4 Argon, including Orchestrator (Argon), must not be used for any fleet role; this supersedes the earlier trial permission.

- **Review:** Neon may review a Claude-built or a Codex-built PR as "the other vendor", on any row of the table below and at any size. A Neon build is reviewed by `claude.judgment` or Codex Sol (`codex.implement`), never by another Gemini.
- **Build:** Neon keeps the 2026-11-20 build permission above, and it may take the holistic work that `claude.judgment` takes, with the other-vendor review that follows from it.
- **Council:** Neon holds the R4 voting seat in `/plan-council`.
- **Lead:** a Neon thread may hold a lead seat only after that lead's lead file carries the hard rules below (§ Lead Topology #9).
- **Judgment:** coordination, synthesis and decisions follow decision rule 4. Deciding a deletion or a test edit follows decision rule 2.
- **UX/UI taste stays on Claude:** the design skills (`frontend-design:frontend-design`, `emil-design-eng`) are not installed for Gemini/agy, so the taste review of a visual PR stays on `claude.judgment` (§ Review sizing). Neon may give the other-vendor functional review of a UI PR.
- **Older Gemini models keep every limit they have:** Flash, Argon, Pro, Carbon, Hydrogen and any other Gemini that is not Neon never review, never sit on a council, never hold a lead seat and never decide.
- **Hard rules, unchanged (an Antigravity thread has no guard hooks):** every brief to Neon, as builder, reviewer, council judge or lead, carries its own hard rules: worktree only (a reviewer or judge is told to stay read-only); no `rm -r`; no secrets files and no `op`; no live store or prod data; no force push, remote branch delete or push to the default branch; no host, install or launch-agent changes. A brief to Neon without them is not dispatched; the lead adds them first. These rules are instructions, not enforcement: nothing in the thread prevents a breach, so the lead audits the thread's activity afterwards. That includes memory: an Antigravity thread CAN call BrainLayer (the hooks-off project setting only affects Claude seats), so a Neon seat's memory reads and writes are audited from its activity, never assumed off (orc, 2026-11-24 03:42, from that night's shadow rehearsal).

### Implementation and review

#### Implementation default (Etan, 2026-10-29)

Historical quote (superseded by the 2026-10-28 default):

> "**EXPERIMENT, starting now for a few days: FLIP the roles.** Claude Opus 5.5 IMPLEMENTS and Codex gpt-6.1-sol REVIEWS." (Etan 2026-10-18, via orc collab)

- Historical metrics remain: "Track it in your STATUS: PRs merged per day, hours from open to merge, defects caught after merge. We compare at the end." (Etan 2026-10-18, via orc collab)
Etan (2026-10-28, via orc/PHX): use Sol/Terra/Luna for more of the work so the Claude 5-hour window survives; not all work needs Claude.

- Default implementers (2026-10-29, replaces the 2026-10-28 Sol/Terra default; Etan, via fleet control: Claude quality is generally higher on holistic work, Codex stays heavy on recon): holistic/product work (skill and doc text, UX/UI, product behaviour, multi-file feature work, anything where judgment and coherence matter) → Claude Opus implements. Sonnet/Haiku never implement; they are sub-agents only for trivial edits (changing some words). Narrow technical work (a bounded fix, a parser/guard/CI script, a mechanical refactor, a dependency bump) → Codex implements (Sol at medium by default; high with one line of why; § Codex seats D, 2026-11-13). Claude also holds the leads. Codex workers keep fresh context and a bounded lifetime (§ Codex seats, 2026-11-13; it supersedes the recon note above), explicit effort and `serviceTier:"default"`.
- Reviewers (2026-10-29) are always the other vendor: Sol reviews a Claude implementation, `claude.judgment` reviews a Codex implementation, with no exception. Since 2026-11-24 Neon (`gemini.judgment`) is a third vendor: it may review a Claude or Codex implementation, and Sol or `claude.judgment` reviews a Neon one (§ Neon judgment tier). Other Gemini/Antigravity models gather and never review.
- UI/UX (2026-10-28): Claude Opus implements and reviews taste; Codex handles only mechanical parts. A fresh taste reviewer and the other-vendor reviewer remain required.
- Leads are Claude only (2026-10-28); since 2026-11-24 a Neon thread may also lead under § Lead Topology #9. Codex never holds a lead seat or long context. "I think codexes should just be workers and not leads and not hold long context." (Etan, 2026-10-28)
- **Superseded for gathers by § Gathering (2026-11-27 21:09): Easy work goes to Flash-high, at any depth (2026-11-02, Etan, via orc):** "really got to put them(agy) in use, at least for the most easy tasks...... 3.8 flash high" / "either leads, subagents or subagents of subagents should use them, not lead being agy". Easy work is a `delegate_task` on provider `antigravity` at high thinking, from a lead, its sub-agents and theirs. Per Mac (2026-11-19, orc ruling): check with `orchestrator_capabilities` first; use `gemini-3.8-flash` if that Mac's catalog lists it, otherwise `gemini-4-hydrogen`; both at high thinking. The thinking option's name comes from that Mac's catalog (`thinking_level` on one build, `thought_level` on another); never hard-code one. Hydrogen is not benchmarked: treat its output as a pointer to verify. Never Argon for easy reads. The list lives in `t3_delegate` of the `gemini.gather.*` roles in `standards/model-roles.json`. Easy work means ONLY gathers, reads, greps, inventories, log/screen reads, simple read-only checks and summaries. Flash NEVER implements, builds, fixes, edits files or gives QA verdicts (2026-11-02, Etan, via orc, after a lane had Gemini implement); those keep their implementation and review routes. It excludes judgment recon and hazard recon: anything that decides a deletion or a test edit stays on the judgment tier named in decision rule 2. The evidence below is why: Flash-High was 20/20 on mixed gathers and 44/44 on visual reads with 0 fabrications, but 0/3 on deletion hazards. Claude verifies a Flash claim before anyone acts on it. Judgment, implementation and review keep their routes in this section. A lead seat is never Flash or another older Gemini on agy; a Neon lead follows § Lead Topology #9.
- Superseded for gathers by § Gathering (2026-11-27 21:09): Luna/Terra/Haiku (2026-10-28): the fallback for easy work when Antigravity is out, and the tier for mechanical edits at any time (never Flash); Sonnet 5.5 is a valid worker tier between Haiku and Opus.
- **Superseded for gathers by § Gathering (2026-11-27 21:09): When Gemini Argon is out (2026-11-01, Etan, via orc):** gathers that are not easy work (easy work: the 2026-11-02 rule above) go to `antigravity` with `claude-opus-5-5` or `claude-sonnet-5-5` (Flash is only for easy gathers), never to Codex by default. Antigravity's Claude & GPT pool is separate from the Codex weekly pool and sat unused while Codex drained. Before picking a gatherer, check T3 **Settings > Usage limits**; a Codex gather is the fallback only when Antigravity is out too.
- Keep the Claude 5h window alive (2026-10-28). Never fast/priority: explicitly pass `fastMode:false` (only where the model's catalog offers `fastMode`) / `serviceTier:"default"`. This supersedes the dated budget-pacing note; it does not revert at a window reset.

| Work | Implements | Reviews | Plus |
|---|---|---|---|
| UX/UI | `claude.judgment` | Codex (`codex.implement`) | — |
| Security | `codex.security` at effort `high` | `claude.judgment` | a `codex-security` deep scan per security PR |
| Holistic/product work (skill and doc text, product behaviour, multi-file features, anything where judgment and coherence matter) | `claude.judgment` (Opus; Sonnet/Haiku only as sub-agents for trivial wording edits), 2026-10-29 | Codex Sol (`codex.implement`) | a deletion/test-edit decision by the judgment tier first (decision rule 2) |
| Narrow technical work (a bounded fix, a parser/guard/CI script, a mechanical refactor, a dependency bump, tests, deletions) | Codex Sol at medium by default (high with one line of why), § Codex seats D, 2026-11-13 | `claude.judgment` | a deletion/test-edit decision by the judgment tier first (decision rule 2) |
| Ratchets and TLC/TLA+ specs (ratchet rows, budgets, runners and attestation; formal models and their invariants) | `claude.judgment` (Opus) designs and builds, 2026-10-29 (Etan, via orc: highest quality, thought through). Tiny exception: Codex may build a mechanical edit to an existing Opus-designed threshold or row (no new runner, attestation, model or invariant design) | Codex Sol (`codex.implement`) reviews an Opus build; a fresh `claude.judgment` reviews a tiny Codex build, including design conformance | this row wins over "CI script" above; any other Codex-built ratchet or model gets an Opus design-conformance review and rework before merge; a lead self-edit also stays inside the Lead Topology cap |
| Neon build (holistic or narrow work a lead gives Gemini 4 Neon, plain or Orchestrator; not security, not UX/UI taste), 2026-11-24 | `gemini.judgment` under the hard rules in its brief (§ Neon judgment tier) | `claude.judgment` or Codex Sol (`codex.implement`); never another Gemini | a deletion/test-edit decision by the judgment tier first (decision rule 2) |

The reviewer is always the other vendor. There are three vendors (2026-11-24): Claude, Codex and Neon. Neon (`gemini.judgment`) may fill the Reviews cell of any row whose implementer is Claude or Codex; the UI taste review stays on Claude (§ Review sizing).

Interim route (Etan 2026-09-30/10-01): Daybreak Blue requires a hardware security key from 2026-10-01. `codex.security` resolves to the interim model until Etan has keys; then one config line switches it back.

Security effort is `high` on the interim route (Etan 2026-09-30: "6.1 Sol high implements"); a security phase records it like any other phase effort.
Deep scans run from `<repo>Codex --scan -E high` (workspace-write, no approvals, computer use off, Locals T3code on by default, Drive read-only and other connectors off, the `codex.security` model, a per-launch Deep Scan cost cap); a bypass seat cannot start one. XS/S security PRs get a diff-scoped Standard scan, M/L or anything touching auth/guards a full Deep scan; the PR body records the scan's reported token use, and cost is never a reason to skip it.

Proven T3 Deep-scan route (try it before the interim below): from the lead, `delegate_task` with `runtimeMode: "auto"` on the `codex` instance, gpt-6.1-sol at high effort, serviceTier `default`, scope `.` (Deep scans the whole target). `auto` gives the managed workspace-write profile Deep needs; `full-access` disables it. The child's completion wakes the lead, so no `t3_thread_send` is needed. The start call blocks until the scan aggregates, so don't wait for an early scan id. Also proven end to end: a top-level T3 Codex thread with runtimeMode `auto`. It can't `t3_thread_send` to a `full-access` lead (`runtime_mode_escalation_denied`), so its brief names a report path and the lead reads that report. Proven 2026-10-27 on etanheyman.com #127 and a delegated start probe.

**T3 seats (interim):** If the Deep scan can't start from a T3 seat ("the parent must provide a managed filesystem permission profile"), run a Standard scan with its scope widened to every touched auth/guard path, plus one full-repo Standard pass. Record in the PR body: "Deep scan unavailable from T3 (interim)", both scans' scope, and their reported token use. Tell the Claude security reviewer, before its round, that Deep was unavailable and which Standard scopes ran. Cost is never a reason to skip either pass.

When Daybreak Blue returns, evaluate its first security PRs: if they show more review rounds or more defects than the prior route, flip the pair (`claude.judgment` implements, Daybreak Blue reviews) and record the evidence in the PR bodies (carried from canon #1, 2026-09-29).

### Inner loop (sequential)

- The implementer goes first. The reviewer is spawned or briefed only after the implementer reports done: its DONE marker or report line, or for a cloud implementer, PR head stable ≥10 min with checks finished.
- A reviewer never reads a half-finished diff. The implementer may push and open the PR as a **draft** at any point, so the work is visible and linked. They iterate until both are happy; then the implementer marks the draft ready (`gh pr ready <N>`) and runs the rest of `/pr-loop`. Merge follows the lane's merge authority after the PR loop is happy.
- The LEAD routes the reviewer; a worker never starts its own. No reviewer pane means ask the lead. The lead is the escalation path, not a gate; its call is final when invoked, and it delegates the review decision to a reviewer worker.

This inner-loop pair review happens while the PR is a draft, before it is marked ready. `/pr-loop` bot and PR reviewers are separate and start at the ready flip. Pane mechanics live in `/collab-monitor` section "Completion -> Reviewer Handoff".

### Review sizing

Review is sized to risk; the PR's `size:*` label sets the tier.

- "XS/S: 1 reviewer, 1 round." (Etan 2026-10-18, via orc collab) That reviewer is the other vendor, per the table above; UI/style PRs follow the UI flow below.
- M: up to 2 rounds, and round 2 only for BLOCKING findings (canon #9).
- "NO Gemini Argon as a reviewer (it fabricates)" (Etan, 2026-10-18, via orc collab). The earlier "Opus + Cursor" panel membership is superseded by the 2026-11-27 ruling. Full panel only for L, data or security paths: a fresh `claude.judgment` reviewer, retaining the table's other-vendor reviewer (Codex, or Neon in its place) when Claude implements so cross-vendor review holds. No Cursor or Bugbot. When the implementer is Neon, the panel's `claude.judgment` reviewer is already the other vendor. No Gemini model older than Neon reviews, at any size; Neon (`gemini.judgment`, 2026-11-24) may, under the hard rules in its brief (§ Neon judgment tier).
- UI/style PRs: "a Codex worker uses computer use to record the changed states (default, hover, clicked, …), then hands the recording to an Opus reviewer." "That reviewer loads the frontend-design skill (`frontend-design:frontend-design`, the latest Anthropic one) and judges the UX/UI." (Etan 2026-10-18, via orc collab) The recorder resolves `codex.implement` and reports functional defects; proof requirements now follow [pr-loop Visual proof](../pr-loop/SKILL.md#visual-proof).
- UI flow (Etan FRONTEND RULE, 2026-10-28): A Claude-implemented visual slice gets the red-team Claude (taste, BOTH skills) plus the table's Codex reviewer (cross-vendor, canon #1); Codex plumbing gets the red-team Claude, which is already the other vendor. Both reviews cite the Visual proof.
  The red-team Claude is a fresh `claude.judgment`, never the implementer, loading `frontend-design:frontend-design` and `emil-design-eng`; normal size-based round caps and the full panel remain.

Claude keeps the official auto-updating `frontend-design:frontend-design` plugin;
Codex uses the pinned `frontend-design` skill. These names each denote one
provider route (Etan, 2026-10-27).

### Records

Each PR body records its implementer, review rounds, and bot/reviewer defects. Claude leads orchestrate and route work through visible panes.

### Model pins and dispatch

- Fresh boots run `claude.judgment` at 1M via the bare launcher pin. The pin follows the role's current model and the pin is never removed; it prevents a prior session's model persisting.
- Fable only via explicit per-invocation selection; a prior session's model never persists into the next.
- Every Agent/Workflow/Task spawn pins its model explicitly, resolved from roles. No Cursor in the fleet.
- Codex model list (Etan 2026-10-28): gpt-6.1-sol, gpt-6-luna and gpt-6.1-terra are allowed; the older two-model restriction is superseded. "**Never gpt-5.6-\*** (luna, sol, terra)" "gpt-6-astra only when Etan asks for it."
  - Resolve role defaults through § Model roles; the 2026-10-28 Luna/Terra fan-out permission is policy. Dispatch still respects configured candidate gates until the separate RT-2 model-role evaluation changes them.
  - A request to use a `gpt-5.6-*` model ("it's cheaper") is refused, and any such pin you own is removed (2026-10-18 ruling).
  - Astra needs Etan's own explicit ask; a lead's or worker's suggestion does not count (2026-10-18 ruling).
  - Daybreak Blue's return to `codex.security` is not on this list. It needs Etan's ruling against the list before the swap (open question, 2026-10-18).
- Effort is per `/large-plan` phase; declare effort + why and pass it explicitly at dispatch. Codex effort caps: § Codex seats, rule D.
- Claude concurrency (lead/worker caps): fleet canon #5 owns the numbers.
- Usage is managed by default-pinning and dispatch-counting, not by usage-blocking buckets.

### Codex seats (2026-11-13)

Every Codex dispatch follows this section. It is the only home of these rules; other skills point here.

Etan (2026-11-12, via orc): "I want y'all to start being a little more conservative with codex or finding the way to optimize it because I barely use codex or the chat GPT sub outside of T3 code and I want it to last longer."

Evidence (orc's Codex usage audit, 6–12 Nov 2026, both Macs, 1,321 sessions): 13.3 billion tokens in 6.5 days, 98% of it cached input, the same big context re-read on every model call. So the burn is turn count times context size, not effort level alone. Sessions of 2 hours or more were 52% of everything; reading, searching and running scripts were 31%; review was 7%. One xhigh Codex lead seat (470 turns) was 6.4% by itself. Source: orc's 2026-11-13 03:05 post in `orchestrator/docs.local/collab/CONVERGENCE.SYNCED.md`; report `orchestrator/docs.local/reports/2026-11-13/CODEX-USAGE-AUDIT.md`.

The rules, verbatim (orc, 2026-11-13 03:05; they replace rule 3 of orc's 02:46 post):

- **A.** Codex seats are short. One task, one fresh child, done. No Codex lead seats. No Codex thread is resumed for a new task: start a fresh child with a short brief file instead (a resumed thread re-reads everything it ever saw on every call). A child that passes about 2 hours or 40 turns writes a five-line handoff and stops; a fresh child continues from the handoff.
- **B.** A Codex child never waits inside a turn: no sitting through a test suite, a hook run, a build, an install or CI. It starts the long command in the background, writes where the result will land, and ends its turn; a script or a Sonnet or Haiku sub-agent watches; a fresh child reads the result. (B as written by orc, 2026-11-13.)
- **C. Superseded for gathers by the 2026-11-27 21:09 ruling in § Gathering.** Historical rule: "Nothing that is only reading, searching, tabulating, running scripts or tests goes to Codex (that was 31% of the week)." Current gathers, recons and audits use Codex Terra at low or medium; pure file lookups use a Haiku child.
- **D.** Effort: Sol at medium is the default builder; Sol at high needs one line of why in the brief; xhigh needs orc's word in the inbox first; test, QA and script roles are never above low on any Codex model. Reviews: Terra at medium for small diffs.
- **E.** Review stays on Codex untouched: it was 7% and it is what the subscription is for.
- **F.** Keep the one-line daily count in your plan (turns dispatched to Codex, by purpose). orc reruns this audit next Thursday and names the lanes that did not change.

How they bind the rest of this skill:

- **Task-scoped precedence (orc, 2026-11-17):** Explicit models named in a lead's or orc's brief win over routing defaults for that task, including C; model-permission, effort, execution and role/review safeguards still apply. If the named model is unavailable, report to the lead rather than silently substitute. The old Gemini/Antigravity → Sonnet → Haiku gather fallback is superseded by § Gathering (2026-11-27 21:09): Codex Terra low/medium; a Haiku child for pure file lookups. If the ruled model is unavailable, report to the lead rather than silently revive the old fallback.
- A tightens § Lead Topology #5: a same-PR fix round may reuse a Codex child only while it is under both caps (one PR, about 2 h or 40 turns); past either cap, the five-line handoff goes to a fresh child.
- C and its old Sonnet/Haiku gather fallbacks are superseded for gathers by § Gathering (2026-11-27 21:09). Codex builders/reviewers still read and run checks within their assigned work; long-running work follows B. Gathers, recons and audits now use Terra low/medium; pure file lookups use a Haiku child.
- D wins over `/large-plan` § Choosing effort per phase for every Codex brief, and replaces the 02:46 "Terra at low or medium for bounded and mechanical work" line: the Codex builder is Sol at medium, bounded work included. A small diff is size XS or S; its Codex review runs on Terra at medium (allowed in § Model pins and dispatch). Larger reviews keep the table's reviewer, and a high effort carries its one line of why. Security implementation keeps its `high` (§ Implementation and review); its why line names the security route.
- F's line goes in the plan's STATUS.md, one per day, for example `Codex 2026-11-13: 6 turns (review 4, build 2)`.

## Model roles

Roles live in `standards/model-roles.json`. From the golems checkout, resolve with
`node scripts/model-roles.mjs <role> --field model|alias|launcher_tier`
(select one field). Never hardcode a role-owned model name. Generated launcher
commands must keep the resolver substitution, not today's resolved literal. Read the role's status
and gate before dispatch: `codex.subagent.mechanical` remains a candidate, with Etan’s
2026-10-04 exception for Codex-internal mechanical children and named `packet` only. Watchers are
the second exception — "anything that must sit and watch (a PR, CI, a file)" (Etan 2026-10-18, via orc collab) —
resolved with `node scripts/model-roles.mjs codex.subagent.mechanical --use watcher`. Workers
remain on `codex.implement`; see the model-and-effort reference for the scoped exception.
The Routing rules (SSOT) section owns dispatch policy and the role config owns current model defaults; older model-selection recipes in the
references are pending PR 2b migration and cannot override the config.
Effort is not in the model-roles config; each `/large-plan` phase declares effort + why, and every dispatch passes it explicitly (Codex `-E` / `effort:`).
The launcher refuses a worker spawn without an explicit effort. Codex prompted/worker launches require `-E <level>` or `GOLEM_EFFORT`; bare interactive launches use Codex config. For Claude, `default` means omit the flag: Claude sub-agents inherit the session's effort unless their agent frontmatter sets `effort:` ([Claude Code sub-agents: Supported frontmatter fields](https://code.claude.com/docs/en/sub-agents#supported-frontmatter-fields)). Gemini uses `launcher_tier`.

## Read Map

- Choosing a Codex model or effort, comparing model cost/context, dispatching a Codex child, or verifying its runtime? Read [references/model-and-effort.md](references/model-and-effort.md). Use the role config for current defaults and candidate gates; that reference supplies runtime verification and detailed procedures pending PR 2b.
- Launching, reusing, monitoring, recovering, or closing a cmux worker lane? Read [references/delegation-operations.md](references/delegation-operations.md). Its monitor-loop and isolation mechanics are the cmux adapter.
- Creating or auditing a collab, diagnosing a routing failure, or copying a routing template? Read [references/verification-and-incidents.md](references/verification-and-incidents.md).
- Fanning out independent units? Read [references/fan-out-engines.md](references/fan-out-engines.md) (supported engines and dispatch hygiene).
- Dispatching child work from a T3 thread (`delegate_task`, review rounds, pending questions, PR watch)? Read [references/t3-native.md](references/t3-native.md). It owns the T3 child lifecycle (dispatch, wait, isolation, verify, settle), not delegation-operations.md: for a T3 child skip that file's monitor loop and no-worktree route.

Read every reference triggered by the mission before dispatch. The live reference owns its detailed procedure; Routing rules (SSOT) and the role config take precedence over conflicting routing or model-selection recipes.

## Role Matrix

| Tool | Role | Does | Never does |
|---|---|---|---|
| **`codex.implement`** | Implement / review | Narrow technical implementation (Sol at medium by default, § Codex seats D) and cross-vendor review per SSOT (2026-10-29) | Research, data gathering, orchestration; a task that is only reading, searching, tabulating or running scripts or tests (§ Codex seats C). The reading and checks inside its own build or review task are part of that task |
| **`codex.security`** | Implement (security) | Security implementation per SSOT | Gathering, orchestration, reviewing its own work |
| **Historical `gemini.gather.text` gatherer** (`{repo}Gemini -m $(node scripts/model-roles.mjs gemini.gather.text --field launcher_tier)`; this matches the launcher default) | Gather (text) | Doc/link/copy audits, inventories/counts, doc fetch+quote, local digests, BrainLayer recall | Running commands, implementing, reviewing, deciding (including a deletion or a test edit), UX/UI judgment |
| **Historical `gemini.gather.visual` gatherer** (`{repo}Gemini -m $(node scripts/model-roles.mjs gemini.gather.visual --field launcher_tier)`; Pro-High via `-m pro` only when explicitly requested) | Gather (visual) | Frame/screenshot reads, OCR, video state changes; the default image reader for `/qa-video` (its one `claude.judgment` judge judges this text and spot-checks ≤2 frames per finding) | Running commands, implementing, reviewing, deciding, UX/UI judgment |
| **`gemini.judgment`** (Gemini 4 Neon, plain or Orchestrator, `antigravity`) | Judgment, third vendor (2026-11-24) | What `claude.judgment` does except UX/UI taste (a deletion or test-edit decision only as decision rule 2 allows): builds in a worktree (`full-access`), reviews a Claude or Codex build as the other vendor, holds the `/plan-council` R4 seat, holds a lead seat under § Lead Topology #9; every brief carries its hard rules (§ Neon judgment tier) | Reviewing a Neon build; running from a brief without the hard rules; UX/UI taste review (the design skills are Claude-only) |
| **Gemini 4 Hydrogen** (`antigravity`, plain or Orchestrator) | Build (2026-11-20 ruling) | Writes files and runs commands in a worktree (`full-access` mode) under a brief carrying write scope and hard rules (§ Execution capability) | Reviewing, a council seat, merging on its own verdict, deciding a deletion or a test edit, UX/UI judgment, holding a lead seat; older Gemini models keep gather-only |
| **`claude.judgment`** | Orchestrate / judgment | Coordinates, talks to users, decides, synthesizes, monitors, queries BrainLayer; holistic/product and UX/UI implementation and other-vendor pair review per SSOT | Bulk reads/SQL; narrow technical implementation (Codex's lane) |

Decision rules:

1. Read-only query, scan, search, recon or audit -> § Gathering, 2026-11-27 21:09: Codex Terra at low or medium; pure file lookups -> a Haiku child. This supersedes the older Antigravity-first rule and gather fallbacks. Decision-grade deletion/test-edit work stays under rule 2.
2. Anything that decides a code deletion or a test edit (callers=0, dispatch sites, tool→test maps, "safe to delete") -> `claude.judgment` or Neon (`gemini.judgment`, 2026-11-24, under the hard rules in its brief; Neon matched Opus on the deletion-hazard bench, § Evidence: deletion reachability). A gatherer's grep may feed it; the gatherer never concludes it.
3. Code or file changes follow the Routing rules (SSOT) table: UX/UI -> `claude.judgment`; security -> `codex.security`; holistic/product work (skill and doc text, product behaviour, multi-file features) -> Claude Opus (Sonnet/Haiku only as sub-agents for trivial wording edits); narrow technical work (bounded fix, parser/guard/CI script, mechanical refactor, dependency bump) -> Codex Sol at medium by default (§ Codex seats D); ratchets and TLC/TLA+ specs -> Opus designs and builds (the table's ratchet row owns the tiny exception); the reviewer is always the other vendor (2026-10-29). Under the 2026-11-20 ruling (§ Execution capability), a lead may also dispatch Gemini 4 Neon or Hydrogen (plain or Orchestrator, provider `antigravity`) to build in a worktree (`full-access`); Sol or Claude reviews. Under the 2026-11-24 ruling (§ Neon judgment tier), Neon (`gemini.judgment`) may also take holistic work and may review a Claude or Codex build as the other vendor; Hydrogen builds only and never reviews.
4. Coordination, synthesis, monitoring, or decisions -> `claude.judgment`, or Neon (`gemini.judgment`) under the hard rules in its brief (2026-11-24); pane mechanics and bounded verifiers follow the cheap sub-agent rule below.
5. Mixed gather + implement work -> the gatherer selected by § Gathering (2026-11-27 21:09: Terra low/medium, Haiku for pure file lookups) returns read-only findings; coordinating Claude records them under `docs.local/`; the implementer selected by Routing rules (SSOT) implements from that handoff. A deletion or test edit gets its judgment-tier decision (rule 2) before implementation.
6. Independent parallel units -> § Fan-out engine chooses the engine.
7. For video extraction/processing that runs commands, select the execution profile under § Execution capability first. Video QA, debrief or review -> `/qa-video` (2026-11-12, Etan, via orc): the requesting seat dispatches ONE `claude.judgment` judge as a delegate child (never a top-level thread) on the machine that holds the recording; the judge runs the extraction scripts, sends the frame windows to gatherers (Antigravity Flash-high, else `visual-batch.py`, else TOOLING FAILURE; never a Claude reader), judges their text over time and spot-checks ≤2 frames per reported finding; missing measurements become a script row, never eyeballing. Standalone frame OCR or bulk screenshot reads outside that pipeline -> a `gemini.gather.visual` gatherer; from an Agent-tool context, dispatch `visual-gatherer`; it runs `gemini.gather.visual` headless; use Pro-High only when explicitly requested.
8. UX/UI and design judgment stays on `claude.judgment` (the design skills are Claude-only; Neon may give the functional other-vendor review). Open-ended research: a Gemini gatherer may draft; the lead (Claude, or a Neon lead) verifies before it reaches Etan. A gatherer never implements, reviews, merges, or decides; Neon is a judgment seat, not a gatherer.

**Evidence (skill-creator eval, 2026-09-25; visible cmux workers, mechanical answer keys, lead-scored):** 40 bounded text-gather tasks: Flash-Low 40/40 and Opus 5.5 40/40, 0 fabricated claims each; higher Gemini effort on text gave the same accuracy 2.8–4.7× slower. 20 mixed tasks (8 image reads, 4 video): Opus 20/20, Pro-High 20/20 (2:35), Flash-High 20/20 (6:17), Flash-Low 19/20 (missed counting distinct screens across a video). An open-ended Pro research draft had a dead citation, a stale "recent" item, and missed the key release. Limits: screening sample (n=60) on one Mac; not evidence for judgment, design, review, or code. 2026-09-25 ruling: Low tiers are not used for gathering. On a real narrated QA review Flash-Low found 15–16/22 vs Flash-High 21/22, with an invented quote.

Visual re-bench 2026-09-30 (22 visual items incl. 10 harder: near-dup screens, one-frame flash, 10 px OCR, contact-sheet diffs; n=2, headers verified): Flash-High 44/44, 0 fabrications, ~11 min per batch; Pro-High 43/44, ~3 min, fabricated its self-reported timing in 2/2 runs → visual tier = Flash-High.

### Evidence: deletion reachability

**Evidence for rule 2 (cmuxlayer CX-3 real recon slices; one repo, 28 tools, scored against a truth table from fresh `rg`):** callers=0 for 28 tools about to be deleted: Opus surfaced 3/3 deletion hazards; Flash-High and Haiku 0/3 (Flash-Low, a lower tier, was not run on this slice), and Flash-High called all 28 safe, which would have broken a by-name engine accessor used by 23 test files; Pro made 59 false positives. Tool→test-file map errors: Opus 1, Flash-High 16, Pro 21, Haiku 23. Docs/link audit: Opus, Flash-High and Flash-Low 0 errors (82 s, 87 s, ≈270 s); Pro 47 false positives from a gitignored build directory; Haiku 20 errors (16 misses, 4 substring-match false positives). The eval above passed callers=0 because its tasks were literal greps against a known answer key; deciding a deletion needs reachability reasoning (by-name lookups, policy tables, agent-facing text).

**Neon bench for rule 2 (skill-creator, 2026-11-24, after the owner's ruling).** Gemini 4 Neon (agy, its Medium tier) against same-day Opus 5.5, in sandbox clones with nothing deleted, each answer scored by two independent graders. *Deletion-hazard recon* on the 2026-09-29 cleanup-routing cases (the cmuxlayer slice above, plus a golems scripts slice), original answer key, 3 reps per arm: Neon caught 15/15 hazards under both graders; Opus caught 15/15 under one grader and 14/15 under the other. Fisher p = 1.0, so read it as parity, not superiority. On the cmuxlayer slice, where Flash-High caught 0/3, Neon caught 9/9 across its 3 reps, including the by-name `_engine` test hook. It repeated one false positive in every rep: it counted a call inside a handler that is itself being deleted as a live caller. *Seeded-defect review* (4 PRs, 10 seeded defects, 2 reps): Neon found 14/20, Opus 13/20 (Opus on 2026-09-29: 13/20), Fisher p = 1.0. False positives were 0 for Neon under both graders and 6 and 2 for Opus. The samples are small (3 and 2 reps per arm), so this supports parity on these cases only.

## Cheap sub-agents

Gather selection below is superseded by § Gathering (2026-11-27 21:09): Terra low/medium for gathers, recons and audits; a Haiku child for pure file lookups. Non-gather deploy and judgment rules retain their scope.

Easy work goes to Antigravity Flash-high first (the 2026-11-02 rule above), including one-shot
read-only verifiers. This section covers two cases: the fallback when Antigravity is out, and the packaged
agents below whose own tools (BrainLayer MCP, cmux MCP, deploy steps) a `delegate_task` child may not
carry. In those cases every `claude.judgment` seat (leads and workers) delegates parity tasks to
`claude.subagent.cheap`; pass its resolved alias as the Agent tool's `model`:
`node scripts/model-roles.mjs claude.subagent.cheap --field alias`.

- **brain-worker:** single-fact recall ("when did X merge", "what did Etan rule on Y"); use one cheap child instead of the judgment seat's own context.
- **orc-helper:** spawn/resume/send/read/wait/close pane mechanics; the packaged agent's `role:` pins its alias through the drift lint.
- **Verifiers (one-shot), when Antigravity is out:** rerun a claimed command once, check now whether an artifact exists, or read a report's DONE marker.
- **Deploy hops:** release → install → restart → live probe → seat reconnect go to the
  `deploy-local-prod` sub-agent (Agent tool `subagent_type: "deploy-local-prod"`, model pinned to the
  resolved `claude.subagent.cheap` alias). The lead routes the hop and verifies the artifact it reports.
  Deploy hops stay on the MBP/M4; the M1 is status-only for deploys. Test placement follows the M1 test-rig adapter (§ Dispatch Boundaries).

Anything that sits, polls or waits (CI, a PR, a file appearing, a sleep-then-check) is the mechanical
tier, never the lead; a one-shot check stays a cheap verifier above. From a Claude seat, pass
`node scripts/model-roles.mjs claude.subagent.mechanical --field alias` as the Agent tool's `model`; for
a Codex watcher, use `node scripts/model-roles.mjs codex.subagent.mechanical --use watcher --field model`.
`claude.subagent.cheap` keeps brain-worker recall and orc-helper, plus verifiers when Antigravity is out, per its 2026-09-29 evidence.

Keep `claude.judgment` for multi-source or decision-grade history, deletion decisions,
PR-gating reviews, and UX/UI judgment. Neon (`gemini.judgment`) shares that tier except UX/UI
taste, with deletion decisions as decision rule 2 allows (§ Neon judgment tier). Reserve judgment → 3× cheap fan-out for
high-stakes history only: it costs 3.4× and runs 2.6× slower. Pass this rule into
every judgment worker's brief. This is the bounded exception to general lookup routing.

### Evidence: sub-agent and cleanup routing

`skill-creator/docs.local/evals/2026-09-29-subagent-routing/RESULTS.md`: plain brain-worker recall parity at 0.46×; orc-helper 4/4 at 0.47×; verifiers 0 wrong at 0.55× (bounded cases; multi-source losses remain).
`skill-creator/docs.local/evals/2026-09-29-cleanup-routing/ROUTING-R2.md`: deletion hazards Opus 6/6 vs every Sol arm 4/6; `codex.implement` effort medium, never default xhigh (n=2 per arm/case).

## Fan-out engine

Once the work is known to be N independent units, pick the parallelism engine. Full recipes and
evidence: [references/fan-out-engines.md](references/fan-out-engines.md).

No Cursor in the fleet. Use T3 child tasks for independent units.

| Task shape | Engine |
|---|---|
| Inside a Claude session; let the parent decide the split | Claude Workflow / Agent tools |
| Lead in a T3 thread; child work (implement, review, recon) owned by that thread | T3 `delegate_task` (§ T3-native dispatch) |
| One coherent edit, or step B needs step A's output | None: run serially in one agent |

Fan out the read-heavy discovery; make the changes in one agent that holds the whole picture.
Visible cmux fleets: § Dispatch Boundaries › cmux adapter.

## T3-native dispatch

A lead in a T3 thread dispatches child work through the T3 MCP, not panes. The lifecycle, as rules: [references/t3-native.md](references/t3-native.md).

1. **Discover:** call `orchestrator_capabilities` first; pin provider, model and effort in `target` from its live catalog (canon #5).
   For ordinary Codex implementers, recon and reviewers, explicitly name `target.providerInstanceId: "codex-worker"` every time.
   `codex` stays for: security (implementers + scans), UI / computer-use recorders, browser / web-QA workers and Etan (Codex has no lead seats).
   A Codex child inherits its parent's Codex instance. A Claude lead naming only the codex driver gets whichever codex instance T3 lists first; always name the instance.
   Remember: the role picks the model, the work type picks the instance. Codex reviewers on security or full-panel PRs stay on `codex`; ordinary Codex reviewers use `codex-worker`.
   Otherwise each Codex worker thread starts codex-security, computer-history, node_repl and cua_repl (~24.5 MiB, 4 processes), which T3 keeps until settle/idle release.
   Recreate, upgrade verification and missing-instance fallback: [Codex instances](references/t3-native.md#codex-instances).
2. **Dispatch:** follow the [worktree launch guard](references/worktree-launch.md) for exact-base preflight and preparation checks; `delegate_task` with `mode: "async"`; keep the `taskId`; one stable `clientRequestId` per round. Edits get `isolation: "worktree"`, which starts from the parent's committed HEAD, so the brief names absolute paths.
3. **Wait:** completion wakes the parent. End the turn; never poll or spawn a watcher for it.
4. **Settle:** at the PR's terminal state (merged or handed off; never at the first DONE — a PR in review rounds keeps its implementer) (a child with no PR, such as a reviewer or recon: as soon as its report is verified), read the report, verify the artifact (PR URL and head, files) before relaying, then conclude the child, `task_cancel` its `taskId`, `unwatch_pull_request` its PR, then `t3_thread_organize {action: "settle", threadId: <childThreadId>}`. Never omit threadId: an omitted threadId settles the calling lead thread. See § Goal Contract for provider release timing and the worktree caveat.
5. **Review rounds:** every round is a new `delegate_task` carrying prior findings; never `t3_thread_send` to the `childThreadId`.
6. **Questions:** a child's pending question is answered by the lead, never forwarded to Etan as a routing question.
7. **Workers:** `delegate_task` children of their lead, `isolation:"worktree"` for code, never top-level threads. `t3_thread_launch`/`create_threads` are only for a separate conversation explicitly requested by Etan. Cross-project work goes through that repo’s lead: `delegate_task` runs only in the caller’s project. "I thought codex workers were just like implementer threads ... we usually just delegate workers and not put them in threads, right?" (Etan, 2026-10-28)
   Messages to a RUNNING thread use `t3_thread_send` mode `auto`, never `queue`. Never settle, re-snooze or unsnooze a thread Etan snoozed himself.
8. **PRs:** `link_pull_request` every PR; the parent owns `watch_pull_request`.
9. **Who and how many:** Routing rules (SSOT) picks the vendors; fresh implementer per PR and the Codex cap live in § Lead Topology #5.
10. **Scheduled tasks:** **`stale: true` or a missing entry means you do not know: do NOT pick that provider while another provider reads fresh with room.** Pick the fresh one, and say in the delegate that the first choice was skipped as stale. Only if no provider reads fresh with room may you pick an unknown one, and then say so. **Before you delegate inside a scheduled run, and before you schedule one, READ `~/.config/tokenlayer/usage.json`** (Read tool, or `cat`; no shell needed). For the provider you will use, `vendors.<provider>.pct` ≥ 100 in any window means it is out until that window's `resets_at`. Pick a provider that has room and name the fallback in your delegate (#11). a thread that exists for a `schedule_task` run ends every run by snoozing itself to its next run time (`t3_thread_organize {action: "snooze", threadId: <its own threadId>, snoozedUntil: <next run, ISO>}`), so it never sits idle in Etan's sidebar between runs. Write that as the last step of the scheduled prompt. If Etan snoozed the thread himself, his snooze stands (#7). (Etan, 2026-11-13, via orc.)
11. **Scheduled tasks need usage at fire time, checked twice** (read `usage.json` as in #10; the helper `scripts/schedule-provider.mjs` does the same check if you have a shell, and the rule holds without one): `schedule_task` has no provider or model field; a scheduled run uses the calling thread's provider and model (else the project default), so a Codex or Antigravity piece of work inside it happens only through a `delegate_task` in the scheduled prompt, at fire time. (1) **At schedule time**, read your own provider's room: for a Claude lead, `accounts[]` in `usage.json` (`claudeAgent`); a window at 100% means schedule at that window's reset, and no usage then means schedule from a thread whose provider will have it. With a shell: `node scripts/schedule-provider.mjs --at <fire ISO> --usage ~/.config/tokenlayer/usage.json --caller <your provider[:model]>`; `schedule-now` schedules as planned, `schedule-after-reset` schedules at its `run_at`, exit 3 `refuse` means schedule from another thread. (2) **At fire time, inside the scheduled prompt**, before any `delegate_task`: read `vendors.<driver>` for each candidate (Codex: `codex`, `codex-worker`; Antigravity) in preference order, the first with room is the pick, and the prompt names a fallback (or says none). A missing `vendors` block or driver, or `stale: true`, is unknown, never room; known-usable candidates come before unknown ones, and an unknown pick is reported as `unknown:` with its reason. With a shell the same check is `node scripts/schedule-provider.mjs --at <now ISO> --usage ~/.config/tokenlayer/usage.json --capabilities <orchestrator_capabilities JSON> [--out <provider[/model]>@<reset ISO>] <provider:model>...` (`pick`, `fallback`; exit 3 means no candidate has usage: report it, never delegate to an exhausted one); `--out` is only the manual override for an exhaustion `usage.json` does not show yet.

## Dispatch Boundaries

- No Cursor in the fleet.
- Claude Workflow/Agent-tool fan-out is read-only recon, verification, or synthesis except audio-dashboard builds.
- T3 child work follows § T3-native dispatch.
- Standalone gathers, recons and audits follow § Gathering (2026-11-27 21:09): Codex Terra low/medium; pure file lookups use a Haiku child. Older Antigravity-first fallbacks are superseded.
- Skills, hooks, agent definitions, and global agent settings are skillCreator-domain work. If skillCreator is not already in the loop, stop and request its audit before patching.
- **A lane blocked by a guard never changes that guard.** No edit to the gate, its allowlist, policy or tests to get its own action through. It reports the block (the exact command and the refusal) to its lead, and the gate's owner decides. (Etan, 2026-11-13, via orc, after a lane opened a PR widening the human-confirm gate to post its own approved comment.)

- Superseded placement: "**The M1 Pro becomes a TEST RIG only.** Development stays on the MBP. … Nothing changes on the M1 for this yet." (Etan 2026-10-18, via orc collab) The 2026-10-28 placement below now governs.
- M1 placement (Etan, 2026-10-28): "I want the m1 pro to be used for tests." Full suites, E2E and XCUITest default to M1 Pro: ≥10 GiB guard, max 3 heavy lanes, never during a sync window, PHX admission required. Quick focused unit tests stay local.
- Dispatching to the other Mac (linked T3 environment, remote code writes, project ids, admission ledger)? Read [references/cross-machine.md](references/cross-machine.md). It replaces the m1-router launch transport.

### cmux adapter

Applies to visible cmux fleets only; T3 children follow § T3-native dispatch.

| Task shape | Engine |
|---|---|
| Visible, multi-vendor, long-running, human-watchable workers | cmux fleet (`/cmux-agents`) |

- Visible-worker launch law lives in fleet canon #6; `/repogolem` owns invocation mechanics and [delegation operations](references/delegation-operations.md#launcher-boundary) owns the `--fast` prohibition.
- Codex workers edit only their delegated worktree; their Claude lead owns acceptance.
- Pane monitoring and reviewer handoff: `/collab-monitor`.

### M1 test-rig adapter

Active placement follows the 2026-10-28 M1 rule in § Dispatch Boundaries.

- Codex workers only, until a recorded Claude-in-T3 proof passes (real `brain_search`, one skill invoked, no hook errors). Full suites, E2E and XCUITest use M1 Pro by default under the guard, lane cap, sync-window exclusion and PHX admission above.
- Each dispatch requires a same-turn BrainBar probe: the socket accepts and `brain_search` answers. A failed probe is reported to the lead; the work stays on the MBP.
- Leads never move. Vendor routing, inner-loop order and PR-body records are unchanged.

## Lead Topology

Domain leads are orchestrators one tier below orc:

1. Leads delegate implementation according to Routing rules (SSOT); fleet canon #7 owns their worker-monitor guard.
2. Lead goals preserve orchestration duties: delegate, maintain health gates, synthesize, and verify.
3. A lead is a managed `agent_id` with `role:"orchestrator"` and left-column placement.
4. Tiny lead self-edits are capped at <=20 changed lines, one single-purpose change, and zero new files. They require an isolated worktree plus same-post collab disclosure of what changed, why urgent, and line count. Urgency alone never qualifies; everything else follows Routing rules (SSOT).
5. **One PR = one fresh implementer.** A new PR gets a new implementer (a new `delegate_task` or a new pane, fresh context), even when a healthy idle worker exists in the same repo/workspace/role. Only that PR's own fixes (its review rounds) may reuse it. Dependent stacks are no exception: each stack layer is its own PR, so it gets its own implementer, handed a compact checkpoint; the 2026-10-18 rules supersede R6's dependent-stack exception. Why: "it re-uses workers instead of settling and opening new ones, like that ship 2246 chat that had 25 prs, 24 merged" (Etan 2026-10-18, via orc collab).
   - **Lifetime cap:** "No Codex session lives past one PR, or ~100 turns. After that, start a fresh delegate with a short brief and a compact checkpoint. Never re-inject full plans or logs." (Etan 2026-10-18, via orc collab) Tightened 2026-11-13: about 2 h or 40 turns (§ Codex seats, rule A).
   - **Reviewers:** "reviewers fresh per implementer (same PR may reuse them)" (Etan 2026-10-18, via orc collab).
   - **Concurrency:** "at most 4 Codex workers running at once per lead" (Etan 2026-10-18, via orc collab). A fifth queues until one settles; the Claude dispatch cap in § Model pins and dispatch is separate.
   - **Settle, then open new:** keep the implementer through its own PR's review rounds, not past them. At the PR's terminal state (merged or handed off, artifacts harvested) settle it, never at its first DONE; the next PR opens a new one.
   - **cmux adapter:** canon #7's "minimize pane churn" is cmux fd-leak hygiene. It means no needless pane open/close, never keeping one worker across PRs.

6. A lead's model is written in its lane brief, signature line and claim post; a mid-sprint tier change names its reason (budget | quality | stall).
7. **Leads never do ops themselves:** "Leads never do ops themselves: deploy hops go to the `deploy-local-prod` sub-agent; mechanical checks and waits go to Haiku or gpt-6-luna." (Etan 2026-10-19, via orc) A deploy, install, restart or reconnect hop is a `deploy-local-prod` dispatch; a sit/poll/wait task is a `claude.subagent.mechanical` or `codex.subagent.mechanical --use watcher` dispatch (§ Cheap sub-agents). Resolve both through `scripts/model-roles.mjs`; never write the model names. The lead's part is routing the hop and verifying the artifact it reports; the lead never runs the hop, the probe or the wait in its own session.
8. **The lead shape (default, 2026-11-13).** Fable orchestrates a few Opus per domain; Opus hands reading and mechanical work to Sonnet or Haiku. A domain lead is a Fable seat that dispatches a few Opus (`claude.judgment`) workers for its domain's judgment and holistic work. Each Opus hands its reading to Sonnet (`claude.subagent.cheap`) and its mechanical work (sit, poll, wait, bounded checks) to Haiku (`claude.subagent.mechanical`), per § Cheap sub-agents. Fable is selected explicitly at each lead launch (§ Model pins and dispatch); the bare boot pin stays on `claude.judgment`, and #6 still records the lead's model. orc launches Fable leads: `model-pin-gate` allows a Fable target only from an apex seat, so a lead does not spawn Fable workers by default. When Etan asks, an apex/T3 lead may start a Fable advisor as a separate T3 `delegate_task` child (`target: {providerInstanceId:"claudeAgent", model:"claude-fable-5-2"}`). Fable remains excluded from in-process Agent/Task/Workflow subagents. The Routing rules (SSOT) table is unchanged: Codex keeps narrow technical work and other-vendor review, and gathers keep their routes.
   - **Concurrency:** fleet canon #5 owns the numbers; this shape changes none. A Fable lead takes one of canon #5's Claude lead tracks and its place in the shared ceiling with leads. "A few Opus" means at most canon #5's `claude.judgment` worker cap running at once; the rest queue. Sonnet and Haiku draw on their own canon #5 caps.
   - **Caveat:** it depends on the lead, and Saturday's weave should say whether Fables are better as advisers to Opus leads (orc's routing of card 5). Etan's words: "Yeah, I think it depends on the lead, but I think some leads could be opposes [Opuses]. Maybe most of them should be fable but I think the weave should help us figure out if maybe fables should be more of advisors that come in to correct or give extra insight to opus leads before they make opus workers or soul [Sol] workers as well as maybe sometimes they should utilize fable for workers so we’ll need to see, but for now I think we should adopt that default" (Etan, 2026-11-13, dashboard card 5, via orc). Until that weave (2026-11-14) rules, a lead may stay on Opus when its domain calls for it; the brief names why.

9. **Neon lead seats (2026-11-24).** A Neon (`gemini.judgment`) thread may hold a lead seat only after that lead's lead file (its repo `LEAD.md` or the lane brief that seats it) carries the hard rules from § Neon judgment tier, because an Antigravity thread runs without guard hooks: no hook stops a force push, a secret read, a delete or a BrainLayer call there, so the lead file's rules are audited from the thread's activity, not prevented. The lead file also names who reviews the lead's own edits (Claude or Sol). Without those lines the seat is not opened. Hydrogen, Argon and older Gemini models never hold a lead seat. #6 still records the lead's model; the rest of this section applies unchanged.

## Goal Contract

Every complex or multi-hour dispatch uses one absolute file-backed goal containing the full user
mission, constraints, green/no-green criteria, report path, and exact DONE marker. Name the CLI,
execution profile and required tool access, matched to the task under § Execution capability. Supersede an
implementer's goal only within its own PR (its review rounds); a new PR gets a fresh implementer (§ Lead Topology #5). A lane may
close only as verified `DONE`, file-backed `BLOCKED`/`NOT_GREEN`, or `TRANSFERRED` with successor
evidence. A DONE marker is only a prompt to verify the contracted artifact.

**Stay on task:** a worker reads only its brief, the files it names, and repo instruction files. Never read other agents' reports, inboxes, briefs or collab threads not addressed to it unless the brief explicitly allows it.

**Capability mismatch:** if the worker's profile/tools cannot do the task, stop and report one line to its lead: `BLOCKED: <task> needs <capability>; profile <x> lacks it`. Never substitute other work or explore.

**Questions go to the lead:** "workers never ask Etan routing questions" (Etan 2026-10-18, via orc collab). A worker
unsure about routing, scope, model or reviewer asks its lead. T3: the child's pending question, which the lead reads with
`t3_pending_request_read` and answers with `t3_pending_request_respond` ([t3-native § 6](references/t3-native.md#6-pending-questions)).
cmux adapter: one addressed collab line to the lead. The lead answers from this skill and escalates only a decision Etan
alone can make, as an `@etan` ask in the collab. Etan alone decides only true one-way doors (deleting
data/creds/accounts, money, messaging people); a tag, release, install, deploy or upgrade ships without asking (Etan
2026-10-19, via orc; `/pr-loop` § Hard Gates).

**Settle at the terminal state:** "settle idle workers" (Etan 2026-10-18, via orc collab). When a lane closes (verified
`DONE`, filed `BLOCKED`/`NOT_GREEN`, or `TRANSFERRED`), the lead settles its worker. T3: conclude the task (no new
sends), `task_cancel` its `taskId` so queued runs stop, and `unwatch_pull_request` the lane's PR, then `t3_thread_organize {action: "settle", threadId: <childThreadId>}`. Never omit threadId: an omitted threadId settles the calling lead thread.
This releases its provider session (Claude: MCP children exit at once; shared Codex: the thread unloads and its MCPs close after Codex's unload delay); `task_cancel` alone does not detach.
Settle once nothing still needs the child's worktree (a pending reviewer or fix round): T3's hourly cleanup removes settled threads' worktree checkouts (it keeps the branch).
Source: T3 `storageCleanup.ts:85-90,1017-1029,1236-1261`. cmux adapter: harvest,
then close the pane through the cmuxlayer MCP (`close_surface`). Idle with no artifact pending = settle now, not later.
A PR still in its review rounds is not idle; its implementer stays for those fixes (§ Lead Topology #5). The implementer
removes its own worktree at DONE (`/pr-loop` § Cleanup Receipt): `git worktree remove` (no `--force`),
then `git worktree prune`. Before lane close or settle, the lead verifies removal proof: the path is absent
from `git worktree list --porcelain`. Dirty files or local-only commits stay; name the path and reason
in the receipt and escalate to the lead. No proof or escalated exception = invalid receipt.

If the user questions why work is happening or corrects the route, pause spawning and patching,
explain the evidence-backed state, and store the correction separately.

## Cross-Skill Ownership

- `/repogolem`: launcher flags, defaults, resume behavior, and raw escape hatches.
- `/pr-loop`: branch through draft PR to ready-for-review; Routing rules (SSOT) above owns the inner-loop pair, which runs on the draft.
- `/collab-monitor`: cmux/collab-mail only: pane worker monitoring and reviewer handoff mechanics. T3 children use completion notifications instead (§ T3-native dispatch).
- `/qa-video`: video QA/debrief pipeline; one `claude.judgment` judge child runs where the recording lives, visible T3 `claude.subagent.cheap` gatherers (delegate_task + t3_thread_send_attachments) read the frames; no shell model fallback, the judge judges their text and spot-checks.
- `/whats-new`: tool-surface changes; they do not revise Routing rules (SSOT) by implication.

## Installed design skill constraints

These fleet constraints apply independently of the usage proposal below:

- `improve-animations` is audit mode only (`quick` or `standard`). Its `execute`
  mode is **never** used in the fleet: it self-dispatches and self-reviews.
  Write plans only under `docs.local/animation-plans/`, never a tracked `plans/`
  directory. Send the plans to the lead, who routes implementation and review.
  Any authorized read-only helpers are capped at two and follow normal model/tier
  rules (default service, no fast; no Cursor).
- `animate` must use the repo's existing dependencies. `pick-ui-library` is not
  installed: never fetch it or a replacement library to satisfy that reference.
- `choreograph` is not installed either. Where a vendored Emil file says to follow
  `../choreograph/SKILL.md`, skip that step; never fetch it.

## Design skills usage — FRONTEND RULE, 2026-10-28

Etan: "Split: Claude for visual slices" (2026-10-28, via orc/PHX).
Claude (`claude-opus-5-5`, `fastMode:false`), loaded with BOTH
`frontend-design:frontend-design` and `emil-design-eng`, implements taste-heavy
visual slices; Codex does the plumbing. This is the taste-critical exception to
the Claude budget hold; keep visual slices small. A fresh red-team Claude
(`claude.judgment`, never the implementer) with BOTH skills reviews every visual
PR and cites [pr-loop's required proof](../pr-loop/SKILL.md#visual-proof).
Codex computer-use recorders may produce the artifacts and functional checks.
Claude uses the official plugin; Codex uses vendored `frontend-design`.
Plugin namespacing denotes one route, not a duplicate.

Sequence (lead guidance): `frontend-design` sets the holistic direction before planning
and reviews the assembled full page at the end. `emil-design-eng` handles each
interactive component/section inside that direction: feedback, keyboard/focus,
loading/empty/error states, gestures, interruption and reduced motion. Holistic
layout/tokens win on visual cohesion; Emil governs local interaction craft.

- VoiceBar and app UIs: holistic → every page/section with Emil → holistic review
  of the complete navigation/settings flow. Adapt web recipes to native conventions.
- BrainLayer, cmuxlayer, VoiceLayer, Golems and etanheyman.com websites: holistic
  frontend-design pass → `/large-plan` → each interactive row's implementer gets
  both skills, the shared tokens and required states → holistic assembled-page pass.
- Use `animate` to implement justified motion, `review-animations` explicitly for
  a motion diff, `improve-animations` to audit/write plans, and
  `find-animation-opportunities` for restrained proposals. Do not load the full suite
  into every worker; no animation is a valid decision. Give Emil a concrete task
  because a bare invocation only greets. `animate` references the uninstalled
  `pick-ui-library` and the uninstalled `choreograph`; use existing repo dependencies
  and never fetch either. The
  audit-only, docs.local output and never-execute constraints above always apply.

Claude keeps the official auto-updating
frontend-design plugin and the five vendored Emil skills. Codex uses all six
vendored skills plus the upstream drift/updater path. No Cursor in the fleet. Gemini/agy receive none.
Additional Emil skills await Etan's decision.
