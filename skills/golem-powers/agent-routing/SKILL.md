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
- For a PR worker, follow the [large-plan kickoff brief](../large-plan/SKILL.md#kickoff-contract).
- Standing ask: "Once its PRs land, invoke the updated skills at the start of each plan, dispatch or PR action." (Etan 2026-10-18, via orc collab)
- Why: Claude T3 leads made 0 Skill calls on Oct 16–18 while all three lead skills sat in their catalog (skill-edits audit, 2026-10-18).

## Service tier and placement

- Lead launch prompts say: "Read and follow <repo>/LEAD.md and the global LEAD.md" (`~/.codex/LEAD.md`, installed from the private global instruction source). Neither shared instruction body imports the lead layer; delegates' briefs never name it.
- Always pass Grok Build `fastMode:false`. Pass Claude `fastMode:false` only when its model lists it. Always pass Codex `serviceTier:"default"`. Elevated service requires Etan's explicit request for that task.
- Mechanics (2026-11-19): pass Claude `fastMode:false` only when that model's `orchestrator_capabilities` options list `fastMode` (Opus today). Never pass it to Haiku or Sonnet: T3 refuses the child ("Unknown option fastMode"). Each Claude role's `t3_delegate.options` in `standards/model-roles.json` holds what to pass.
- Harness examples do not authorize elevated service.
- Lead threads use the repo root checkout (`t3_thread_launch` with `workspaceStrategy:{type:"root"}`); only worker threads bind worktrees.
- Use Theo's official T3 Code nightly; never build or install T3 from our fork.

Attribution: Etan, 2026-10-26.

## Routing rules (SSOT)

This section is the single source of truth for fleet routing. Fleet canon, global instructions, collab templates and other skills point here; models resolve through `standards/model-roles.json`.

A temporary lane override records its issuing authority, affected rule and source, exact scope,
effective time, and expiry or landing PR. Verify the authority and link the replacement before
applying it. Recency alone never waives repository data, secret or access boundaries; model,
effort and review safeguards still apply to task-scoped model choices (§ Codex seats).

### Using the pools (owner ruling 2026-12-11)

Use every pool: Claude, Codex, Antigravity and Grok, each only for the work its route in this file allows. Before you pick or size work, read the pool's room in `~/.config/tokenlayer/usage.json` (its 5-hour and weekly windows). Reading that room to size a batch is the dispatcher planning before it dispatches, not a usage brake: nothing pauses, slows or refuses an agent that is already running (fleet canon #5). Only these limits apply:

1. **Never empty a pool at the start of its week.** A weekly window that has just reset keeps room for the days still ahead of it. The Antigravity Claude pool (Claude models on provider `antigravity`) is the exception (owner ruling 21 Dec 2026): spend it at any time, before or after its reset; its only rule is that it is never left unused.
2. **Never launch a batch that will be cut off part way.** Estimate what the whole batch costs, compare it with the room left in the window it will run in, and make it fit: run fewer items now and the rest after the reset, or move it to a pool its route allows. A batch that stops halfway wastes everything it spent.
3. **The Antigravity Gemini quota stays a few high-level jobs, one at a time**, inside its six uses (§ Antigravity (Neon/Gemini)). This rule limits only the Gemini models on provider `antigravity`: Gemini 4 Neon, Hydrogen, Flash and any other Gemini, plain or Orchestrator. The one exception is the tokenlayer dashboard's design help, which keeps its existing cap of at most two Gemini children at once. It does not limit the Antigravity Claude pool (owner ruling 21 Dec 2026): Claude models run through Antigravity follow normal Claude routing (§ Routing rules (SSOT)), with rule 1's exception, and are not bound to the six uses.

There is no daily percentage ceiling on any pool (the daily Antigravity cap of 15% is withdrawn) and no rule to skip a pool because its 5-hour or weekly room is under half (withdrawn too). A pool with room is used. Any copy of either rule, in this repo, a plan or a brief, is void.

### Grok Build

**Grok is a review sub-agent only (owner ruling 2026-12-03, relayed by orc 08:42 IST; withdraws every Grok gather, recon and mechanical-edit permission in this file, including § Temporary: until a Claude weekly meter resets and the scheduled-task selector; the model pin and options below still apply to the review child):** Grok Build runs only as a review child for a non-core PR, and only when a review is really needed. No Grok builders, Grok main threads, recon, verification, e2e runs, test ports or capture scripts. Claude Opus builds and does the mechanical work, in the lead or in Claude children. A Grok worker already running when this ruling landed finishes its task; nothing new starts on Grok except a review.

Grok Build is the only Cursor-provider route during the window below. Use it exclusively as a T3 `delegate_task` child. Resolve `cursor.grok` in `standards/model-roles.json` and check the target Mac's catalog. Use provider instance `cursor` with the resolved model and explicit `target.options: {fastMode:false, reasoning_effort:"high"}`. Fast mode defaults to on. If the model or required options are unavailable, report the block without substituting a different Cursor model. Bugbot, the Cursor diff pass and the Cursor CLI remain retired.

### Temporary: until a Claude weekly meter resets (2026-12-02)

**ENDED at that reset; kept as history.** Apply this routing until the first Claude weekly reset, Fri 4 Dec 2026 21:00 Jerusalem time. It takes precedence over the standing work table and gather defaults. The relayed Codex lead estimate puts the Codex reset by about Fri 4 Dec 2026 10:00 Jerusalem time.

- Codex is the default for builds, recon, scans, mechanical work and release chores. Pin `gpt-6.2-sol` at default service tier. Run as many Codex children as the lane can use and the Mac can carry.
- Claude reviews Codex-built PRs on core paths (daemon, engine, release, installer and guards), implements UI work requiring the design skills (`frontend-design:frontend-design`, `emil-design-eng`), and handles short lead turns. Route other builds and recon away from Claude.
- Grok Build reviews non-core PRs from Codex or Claude (docs, tests and small tools), only when a review is really needed; its gather, recon and mechanical-edit uses are withdrawn (§ Grok Build, owner ruling 2026-12-03). All core-path PRs (daemon, engine, release, installer and guards) are outside the Grok review route, regardless of who built them. Route a Codex-built core change to Claude even when its diff is small. Apply existing UI taste, security and full-panel review requirements.
- The reviewer is always the other vendor. A Grok Build implementation started before the 2026-12-03 ruling still needs an eligible reviewer from another vendor. Neon is never a reviewer. Every merge requires review and green required checks.
- For holistic non-UI work (skill and doc text, product behaviour, multi-file features), Codex builds when the work can be specified in a brief and the lead routes its review by path. When it cannot, it waits for the reset.

The window reverts automatically at that reset. The standing implementation and review table, the Codex role's default model and the four-worker cap apply again. The Grok Build allowance expires with this window; until then its only use is non-core review (§ Grok Build). The role resolver and scheduled selector enforce the UTC cutoff in `cursor.grok.expires_at`.

### Gathering

**Standing gather route (2026-11-27, superseded during the temporary window above).** This ruling replaces the gather row and supersedes older gather defaults, including Codex seats C and its fallbacks:

> "Gathers, recons and audits: Codex Terra at low or medium (Codex is the pool to lean on). Pure file lookups: a Haiku child."

Use Codex Terra at low or medium for gathers, recons and audits; use a Haiku child for pure file lookups (2026-11-27 21:09 ruling). Keep gatherers read-only: no implementation, review or decisions. A deletion/test-edit decision still follows decision rule 2. Pin the explicitly ruled model; do not substitute an old gather role's model.

**The one exception: the weekly weave's readers** use the role `claude.weave.reader`, not Codex Terra (owner ruling, 23 Dec 2026). That role lands in `standards/model-roles.json` with PR #1715; until then, it is not resolvable on a checkout without that PR.

The `gemini.gather.text` and `gemini.gather.visual` roles in `standards/model-roles.json` are not gather routes: their `use_only` limits them to the first three Antigravity uses (§ Antigravity (Neon/Gemini)), and none of the six is gathering. A dedicated role for this gather ruling is still a follow-up; until then, this dated ruling owns gather selection.

**Historical gathering guidance below is superseded for gather selection by the 2026-11-27 21:09 ruling.** Retain its quotes and measured evidence as provenance, not current dispatch instructions.

**Antigravity is an underused pool (2026-11-08, Etan, via orc; corrected ruling).**

> "we gotta be using agy much more, … y'all arent doing what I asked for."
>
> "ummm I never said all these need to go there??"
>
> "claude usage through agy is now natively supported in t3 code, so we can use this too. we now have 2 percent of it left for the next 15 hours so we should deplete it but also from now on we can utilize it (and maybe bench it against normal claude? to see if its on par with normal claude code same models?)"

Superseded by § Antigravity (Neon/Gemini) (owner ruling 2026-12-01): Antigravity now has six uses only, and gathering is not one of them. The quotes above are dated history.

Historical, superseded on 2026-12-01: easy gathers once went to Antigravity Flash-high, other gathers to Antigravity first when Gemini Argon was out, with Codex Luna/Terra or Claude Haiku as the fallback. No Gemini model gathers, recons or verifies now, and a `gemini.gather.*` role is not a gather route (§ Antigravity (Neon/Gemini)). A gatherer never implements, reviews or decides.

### Execution capability

A task that must RUN COMMANDS (shell, ffmpeg/media conversion, builds, tests, installs, or file writes) never goes to a read-only gatherer profile (agy `gatherer`, no shell). The brief names the execution profile and required tool access.

**No silent substitutes.** Before you dispatch a generic sub-agent in place of the worker the route names (a Codex implementer or reviewer, for example), check that worker's provider, model and execution surface first (§ T3-native dispatch #1). A substitute must itself be eligible under these Routing rules for the same work, and its brief names the swap and why.

**No Gemini builds (owner ruling 2026-12-01).** The 2026-11-20 permission for Gemini 4 Neon and Hydrogen to build is withdrawn. No Gemini model on Antigravity (Neon, Hydrogen, Flash, Argon or any other, plain or Orchestrator) runs commands, builds, tests, installs, fixes or writes files, in any profile (`shell-worker` and `video-qa` included), except the narration scripts and dashboard design help that § Antigravity (Neon/Gemini) allows, under the hard rules there. The one exception for building and testing code is Neon's throwaway proof of a speed-up (use 6, owner ruling, 23 Dec 2026): it stays in its own worktree, is never pushed or merged, and the real build still follows § Implementation and review. The public websites design review and the Neon hold write nothing at all.

### Antigravity (Neon/Gemini)

**Antigravity has six uses only (owner ruling 2026-12-01, relayed by orc on 2026-12-01 08:31 IST and again on 2026-12-02 02:14 IST; the fourth added by owner ruling 2026-12-16, relayed by orc; the fifth by owner ruling 21 Dec 2026; the sixth by owner ruling, 23 Dec 2026).** The Antigravity Gemini quota (Gemini 4 Neon, plain or Orchestrator (Neon), and every other Gemini model on provider `antigravity`) goes to:

1. **The orchestrator shadow seats.** orc runs them; no other lead opens one.
2. **Narration script writing** in the audio-dashboard and narrationlayer lanes.
3. **Design help on the tokenlayer dashboard's UI.** Design help only: at most two Gemini children, owned by the tokenlayer lead. `claude.judgment` still builds with both design skills, and Codex reviews.
4. **Design review for the public websites sprint (Gemini 4 Neon only, `gemini.judgment`).** The lead of the public websites sprint dispatches it. Neon reviews the PR's visual design and taste and cites the PR's visual proof ([pr-loop Visual proof](../pr-loop/SKILL.md#visual-proof)) for every finding. It is a review only: it writes nothing and builds nothing, and the lead checks each finding before acting on it. It runs alongside the routed code reviewer (the other vendor from § Implementation and review), plus the red-team Claude taste review where the UI flow requires one (§ Review sizing). It never counts as the required other-vendor review, and it never replaces the red-team Claude.
5. **A hold-only third voice on PRs that matter (Gemini 4 Neon only, `gemini.judgment`; owner ruling 21 Dec 2026).** On a PR that matters, such as performance work or public copy meant to sound human, any lead may ask Neon for a third opinion. Neon can only HOLD the PR: a concern it raises blocks the merge until the lead answers it. It never counts as a review and never replaces the other-vendor reviewer, so the PR still needs its routed review. It writes nothing; its opinion comes back only in its report. Any public copy Neon writes has its long dashes (em dashes) stripped before use.
6. **A throwaway proof of a speed-up (of the Gemini models, Neon alone, `gemini.judgment`; owner ruling, 23 Dec 2026).** Neon may build and test a small throwaway proof of a speed-up, not only propose one. Neon is not the only one who may: the normal builders in § Implementation and review may build a proof too. The proof shows that a gain is possible and about how big. Then `claude.judgment` or the Codex builder builds the real thing under the table in § Implementation and review, and a smaller gain than the proof showed is acceptable. Limits:
   - **Who and when:** the lead who owns the measured problem dispatches it, one proof at a time per lead. A baseline measurement exists first, and the proof is measured the same way.
   - **Where it writes:** only inside its own worktree, on a branch that is never pushed and never opened as a PR. Nothing from it is merged or copied over as it is: the real build starts fresh and gets its normal other-vendor review.
   - **What it never does:** no installs of any kind; no host, launch-agent or app changes; no `rm -r`. If the proof needs a package that is not there, it stops and says so.
   - **Data and secrets:** invented data only. It never copies, exports or samples real records, from a live store, production, a local dump or a development database. It uses no secret from any source: not a file, not the environment, not a key store, not a CLI. A proof that needs real data or a secret stops and says so.
   - **Cheaper helpers:** to save its own quota, it may hand parts of the building to cheaper models, `claude.subagent.cheap` or a small Codex model, through T3 children, never another Gemini. Each of those briefs carries the same hard rules, invented data and no secrets included, and those children work in the same worktree. This is the only case where `claude.subagent.cheap` writes code, and that code is throwaway.
   - **Report and audit:** it reports the baseline, the proof's number, how it was measured, what was left out, and the diff as text. The lead audits the thread's activity afterwards, checks the number by rerunning the measurement once, then removes the worktree.
   - **Weight:** it decides nothing, and a proof is never evidence that a change is safe.
   - **The brief gate:** `antigravity-brief-gate` lets this use, and no other, name a build command. Its brief names the hard-rules file (`Read and follow <absolute path of references/antigravity-hard-rules.md>`), which carries the limits above, and adds two fixed lines at its top, before any code block: `This is a throwaway proof of a speed-up (Antigravity use 6).` and the measured baseline with its number, `Baseline, measured today: 840 ms.` The dispatch names a Neon model. The gate refuses a proof that misses one of these four, or that names `git push`, `gh pr create` or `rm -r`. It still refuses an install, a dev server and a secrets file in every brief.

Nothing else, for any lead: **no code review, no build, no council seat, no lead seat, no gather, no recon**, and no verifier or decision either. Use 6's throwaway proof is the one exception to "no build", and it is never merged. Use 4 is the only review Antigravity does; use 5 is a hold, not a review. The 2026-12-01 ruling supersedes the 2026-11-24 Neon judgment tier, the 2026-11-20 permission for Neon and Hydrogen to build, the 2026-11-08 "draw on Antigravity much more" ruling, and every Antigravity or Gemini gather, easy-work and verifier rule in this file; those blocks stay only as dated history. Work that an older rule sent to Neon or Gemini takes its route from this file instead:

| Work | Route |
|---|---|
| PR code review (the required other-vendor review) | The other vendor from the table in § Implementation and review: Codex reviews a Claude build; `claude.judgment` reviews a Codex build |
| Build (holistic or narrow) | The table in § Implementation and review (a speed-up may first get Neon's throwaway proof, use 6; the real build still follows the table) |
| Gather, recon, audit, one-shot verifier | § Gathering (2026-11-27 21:09 ruling); one-shot verifiers per § Cheap sub-agents |
| `/plan-council` seat | R1–R3; the R4 seat is vacant (`/plan-council` § 1 Seats) |
| Lead seat | Claude (§ Lead Topology) |
| Deletion or test-edit decision | `claude.judgment` (decision rule 2) |

**A Claude-built PR waits for an eligible other-vendor reviewer.** The standing route is Codex. Grok Build is eligible for non-core review during the temporary window. Neon and Gemini are ineligible for it; Neon's design review (use 4) and its hold (use 5) run beside it and never fill it.

**History:** a temporary exception (owner ruling 2026-12-03) let Gemini 4 Neon review Claude-built core-path PRs, on the diff only and read-only, while Codex was out. It ended when Codex answered again, about 10:08 IST on 2026-12-03, and routes nothing now.

- **Hard rules for the six uses (an Antigravity thread has no guard hooks):** every brief to an Antigravity child says what it may write and carries its own hard rules: worktree only; no `rm -r`; no secrets files and no `op`; no live store or prod data; no force push, remote branch delete or push to the default branch; no host, install or launch-agent changes. A design review (use 4) or a hold (use 5) carries them in read-only form: it may write nothing anywhere (no files, PR comments, reviews, commits, pushes or state-changing commands), and its findings come back only in its report. A throwaway proof (use 6) carries them plus its own: no push at all, no PR, no installs of any kind, no app changes, invented data only (no copy or export of real records), no secret from any source (file, environment, key store or CLI), and the same rules in every cheaper child's brief. A brief without them is not dispatched; the lead adds them first. These rules are instructions, not enforcement: nothing in the thread prevents a breach, so the lead audits the thread's activity afterwards. That includes memory: an Antigravity thread CAN call BrainLayer (the hooks-off project setting only affects Claude seats), so its memory reads and writes are audited from its activity, never assumed off (orc, 2026-11-24 03:42, from that night's shadow rehearsal).
- **Argon:** Gemini 4 Argon, including Orchestrator (Argon), is not used for any of the six uses either (owner ruling 2026-11-24).
- **Role data:** `gemini.judgment`, `gemini.gather.text` and `gemini.gather.visual` in `standards/model-roles.json` carry the same limit in their `use_only` and `never_for` fields. `gemini.judgment` (Neon) lists all six uses; the two `gemini.gather.*` roles (Flash, Hydrogen) list the first three, so no other Gemini model does the design review, the hold or a throwaway proof. Their names stay so existing resolvers keep working; a resolved Gemini role is still only for its listed uses.
- **Evidence kept as history:** the 2026-11-24 Neon bench (§ Evidence: deletion reachability) and the Gemini gather benches stay as measurements. They route nothing.

### Implementation and review

#### Implementation default (Etan, 2026-10-29)

Historical quote (superseded by the 2026-10-28 default):

> "**EXPERIMENT, starting now for a few days: FLIP the roles.** Claude Opus 5.5 IMPLEMENTS and Codex gpt-6.1-sol REVIEWS." (Etan 2026-10-18, via orc collab)

- Historical metrics remain: "Track it in your STATUS: PRs merged per day, hours from open to merge, defects caught after merge. We compare at the end." (Etan 2026-10-18, via orc collab)
Etan (2026-10-28, via orc/PHX): use Sol/Terra/Luna for more of the work so the Claude 5-hour window survives; not all work needs Claude.

- Default implementers (2026-10-29, replaces the 2026-10-28 Sol/Terra default; Etan, via fleet control: Claude quality is generally higher on holistic work, Codex stays heavy on recon): holistic/product work (skill and doc text, UX/UI, product behaviour, multi-file feature work, anything where judgment and coherence matter) → Claude Opus implements. Sonnet/Haiku never implement; they are sub-agents only for trivial edits (changing some words). Narrow technical work (a bounded fix, a parser/guard/CI script, a mechanical refactor, a dependency bump) → Codex implements (Astra at medium by default; high with one line of why; § Codex seats D, 2026-12-14). Claude also holds the leads. Codex workers keep fresh context and a bounded lifetime (§ Codex seats, 2026-11-13; it supersedes the recon note above), explicit effort and `serviceTier:"default"`.
- Reviewers (2026-10-29) are always the other vendor: Codex (`codex.implement`) reviews a Claude implementation, `claude.judgment` reviews a Codex implementation, with no exception. No Neon, Gemini or other Antigravity model is the code reviewer, at any size (§ Antigravity (Neon/Gemini), owner ruling 2026-12-01): a Claude-built PR waits for an eligible reviewer (§ Temporary: until a Claude weekly meter resets). Neon's design review for the public websites sprint (use 4) and its hold on a PR that matters (use 5) run beside that reviewer and never count as it.
- UI/UX (2026-10-28): Claude Opus implements and reviews taste; Codex handles only mechanical parts. A fresh taste reviewer and the other-vendor reviewer remain required.
- Leads are Claude only (2026-10-28); no Neon or other Gemini thread holds a lead seat (owner ruling 2026-12-01; orc's shadow seats are orc's, § Antigravity (Neon/Gemini)). Codex never holds a lead seat or long context: the owner ruled on 2026-10-28 that Codex threads are workers only.
- Historical, superseded by § Gathering (2026-11-27 21:09) and § Antigravity (Neon/Gemini) (owner ruling 2026-12-01): the 2026-11-02 rule sent easy work (gathers, reads, greps, inventories, simple read-only checks) to Antigravity Flash-high, and the 2026-11-01 rule sent other gathers to Antigravity Claude when Gemini Argon was out. Neither routes anything now: easy work and gathers go to § Gathering, and Flash-High's 0/3 on deletion hazards (§ Evidence: deletion reachability) still shows why no gatherer decides a deletion.
- Luna/Terra/Haiku (2026-10-28): the tier for mechanical edits at any time; Sonnet 5.5 is a valid worker tier between Haiku and Opus.
- Keep the Claude 5h window alive (2026-10-28). Never fast/priority: explicitly pass `fastMode:false` (only where the model's catalog offers `fastMode`) / `serviceTier:"default"`. This supersedes the dated budget-pacing note; it does not revert at a window reset.

| Work | Implements | Reviews | Plus |
|---|---|---|---|
| UX/UI | `claude.judgment` | Codex (`codex.implement`) | — |
| Security | `codex.security` at effort `high` | `claude.judgment` | a `codex-security` deep scan per security PR |
| Holistic/product work (skill and doc text, product behaviour, multi-file features, anything where judgment and coherence matter) | `claude.judgment` (Opus; Sonnet/Haiku only as sub-agents for trivial wording edits), 2026-10-29 | Codex Astra (`codex.implement`) | a deletion/test-edit decision by the judgment tier first (decision rule 2) |
| Narrow technical work (a bounded fix, a parser/guard/CI script, a mechanical refactor, a dependency bump, tests, deletions) | Codex Astra at medium by default (high with one line of why), § Codex seats D, 2026-12-14 | `claude.judgment` | a deletion/test-edit decision by the judgment tier first (decision rule 2) |
| Ratchets and TLC/TLA+ specs (ratchet rows, budgets, runners and attestation; formal models and their invariants) | `claude.judgment` (Opus) designs and builds, 2026-10-29 (Etan, via orc: highest quality, thought through). Tiny exception: Codex may build a mechanical edit to an existing Opus-designed threshold or row (no new runner, attestation, model or invariant design) | Codex Astra (`codex.implement`) reviews an Opus build; a fresh `claude.judgment` reviews a tiny Codex build, including design conformance | this row wins over "CI script" above; any other Codex-built ratchet or model gets an Opus design-conformance review and rework before merge; a lead self-edit also stays inside the Lead Topology cap |

The reviewer is always the other vendor. Claude and Codex are the standing review vendors. Grok Build is a third vendor during the temporary window, restricted to eligible non-core reviews. No Neon or Gemini model fills an Implements or Reviews cell (§ Antigravity (Neon/Gemini), owner ruling 2026-12-01); Neon's public websites design review is an extra read-only review beside the cell, never in it, and a Neon hold (use 5) is not a review at all.

Interim route (Etan 2026-09-30/10-01): Daybreak Blue requires a hardware security key from 2026-10-01. `codex.security` resolves to the interim model until Etan has keys; then one config line switches it back.

Security effort is `high` on the interim route (Etan 2026-09-30: "6.1 Sol high implements"); a security phase records it like any other phase effort.
Deep scans run from `<repo>Codex --scan -E high` (workspace-write, no approvals, computer use off, Locals T3code on by default, Drive read-only and other connectors off, the `codex.security` model, a per-launch Deep Scan cost cap); a bypass seat cannot start one. XS/S security PRs get a diff-scoped Standard scan, M/L or anything touching auth/guards a full Deep scan; the PR body records the scan's reported token use, and cost is never a reason to skip it.

Proven T3 Deep-scan route (try it before the interim below): from the lead, `delegate_task` with `runtimeMode: "auto"` on the `codex` instance, the `codex.security` model at high effort, serviceTier `default`, scope `.` (Deep scans the whole target). `auto` gives the managed workspace-write profile Deep needs; `full-access` disables it. The child's completion wakes the lead, so no `t3_thread_send` is needed. The start call blocks until the scan aggregates, so don't wait for an early scan id. Also proven end to end: a top-level T3 Codex thread with runtimeMode `auto`. It can't `t3_thread_send` to a `full-access` lead (`runtime_mode_escalation_denied`), so its brief names a report path and the lead reads that report. Proven 2026-10-27 on gpt-6.1-sol (etanheyman.com #127 and a delegated start probe); not yet run on Astra.

**T3 seats (interim):** If the Deep scan can't start from a T3 seat ("the parent must provide a managed filesystem permission profile"), run a Standard scan with its scope widened to every touched auth/guard path, plus one full-repo Standard pass. Record in the PR body: "Deep scan unavailable from T3 (interim)", both scans' scope, and their reported token use. Tell the Claude security reviewer, before its round, that Deep was unavailable and which Standard scopes ran. Cost is never a reason to skip either pass.

A security-policy refusal means the review is unavailable, not that the scan passed or a product
defect was found. Retain the refusal category and changed-file coverage manifest, report the gap
to the lead, and use only the active defensive-review route. Never repeat a denied operation
through another transport to evade the denial.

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
- Gemini Argon never reviews, because it fabricates (owner ruling 2026-10-18, via orc). The earlier "Opus + Cursor" panel membership is superseded by the 2026-11-27 ruling. Full panel only for L, data or security paths: a fresh `claude.judgment` reviewer, retaining the table's other-vendor reviewer (Codex) when Claude implements so cross-vendor review holds. Bugbot stays retired. See § Temporary: until a Claude weekly meter resets for the scoped Grok Build review route. No Neon, Gemini or other Antigravity model is the code reviewer, at any size (§ Antigravity (Neon/Gemini), owner ruling 2026-12-01), and none counts toward a round or the panel.
- UI/style PRs: "a Codex worker uses computer use to record the changed states (default, hover, clicked, …), then hands the recording to an Opus reviewer." "That reviewer loads the frontend-design skill (`frontend-design:frontend-design`, the latest Anthropic one) and judges the UX/UI." (Etan 2026-10-18, via orc collab) The recorder resolves `codex.implement` and reports functional defects; proof requirements now follow [pr-loop Visual proof](../pr-loop/SKILL.md#visual-proof).
- UI flow (Etan FRONTEND RULE, 2026-10-28): A Claude-implemented visual slice gets the red-team Claude (taste, BOTH skills) plus the table's Codex reviewer (cross-vendor, canon #1); Codex plumbing gets the red-team Claude, which is already the other vendor. Both reviews cite the Visual proof. In the public websites sprint, its lead also dispatches the Neon design review (§ Antigravity (Neon/Gemini), use 4), which cites the same Visual proof; it is extra, never one of these required reviews, and never the red-team Claude.
  The red-team Claude is a fresh `claude.judgment`, never the implementer, loading `frontend-design:frontend-design` and `emil-design-eng`; normal size-based round caps and the full panel remain.

Claude keeps the official auto-updating `frontend-design:frontend-design` plugin;
Codex uses the pinned `frontend-design` skill. These names each denote one
provider route (Etan, 2026-10-27).

### Records

Each PR body records its implementer, review rounds, and bot/reviewer defects. Claude leads orchestrate and route work through visible panes.

Before crediting review, reconcile the actual implementer and reviewer vendors, rounds, executed
service tier and concurrent role count against the policy in force at that time. Keep the launch
and review receipts; thread titles and green CI cannot establish compliant routing or replace review.

Task receipts distinguish the requested model from the observed executed model. A null
`executedModel` is `UNKNOWN`, neither a match nor a mismatch; record a provider's explicit
unavailable observation separately. Keep in-flight nulls separate from terminal telemetry gaps
and disclose unknown identity before using a run in a model comparison.

### Model pins and dispatch

- Fresh boots run `claude.judgment` at 1M via the bare launcher pin. The pin follows the role's current model and the pin is never removed; it prevents a prior session's model persisting.
- Fable only via explicit per-invocation selection; a prior session's model never persists into the next.
- Every Agent/Workflow/Task spawn pins its model explicitly, resolved from roles. For Grok Build, use § Grok Build.
  - **ENDED; history.** **Until Fri 4 Dec 2026 21:00 Jerusalem time** (§ Temporary: until a Claude weekly meter resets): a Codex worker pins `gpt-6.2-sol` as its default tier, overriding the model that `codex.implement` resolves to (the role default remains configured in `standards/model-roles.json`). Confirm `gpt-6.2-sol` is in that Mac's `orchestrator_capabilities` catalog; if it is missing, report `BLOCKED` to the lead, never substitute. At the reset this line lapses and the role's model applies again.
- Codex model list (owner ruling 2026-12-14, relayed by orc; replaces the 2026-10-28 list): gpt-6.3-astra is the default, with gpt-6-luna and gpt-6.1-terra; Sol (gpt-6.2-sol, gpt-6.1-sol) is selectable only by an explicit per-task choice in a lead's or orc's brief. Etan 2026-10-28: "**Never gpt-5.6-\*** (luna, sol, terra)" "gpt-6-astra only when Etan asks for it."
  - Resolve role defaults through § Model roles; the 2026-10-28 Luna/Terra fan-out permission is policy. Dispatch still respects configured candidate gates until the separate RT-2 model-role evaluation changes them.
  - A request to use a `gpt-5.6-*` model ("it's cheaper") is refused, and any such pin you own is removed (2026-10-18 ruling).
  - The older Astras (gpt-6-astra, gpt-6.2-astra) still need Etan's own explicit ask; a lead's or worker's suggestion does not count (2026-10-18 ruling). The 2026-12-14 ruling opened gpt-6.3-astra only.
  - Daybreak Blue's return to `codex.security` is not on this list. It needs Etan's ruling against the list before the swap (open question, 2026-10-18).
- Effort is per `/large-plan` phase; declare effort + why and pass it explicitly at dispatch. Codex effort caps: § Codex seats, rule D.
- Claude concurrency (lead/worker caps): fleet canon #5 owns the numbers. Until Mon 4 Jan 2027 02:00 Jerusalem time a dated override lifts its Claude Opus worker caps (§ Lead Topology #5).
- Usage is managed by default-pinning and dispatch-counting, not by usage-blocking buckets.

### Codex seats (2026-11-13)

Every Codex dispatch follows this section. It is the only home of these rules; other skills point here.

Etan (2026-11-12, via orc): "I want y'all to start being a little more conservative with codex or finding the way to optimize it because I barely use codex or the chat GPT sub outside of T3 code and I want it to last longer."

Evidence (orc's Codex usage audit, 6–12 Nov 2026, both Macs, 1,321 sessions): 13.3 billion tokens in 6.5 days, 98% of it cached input, the same big context re-read on every model call. So the burn is turn count times context size, not effort level alone. Sessions of 2 hours or more were 52% of everything; reading, searching and running scripts were 31%; review was 7%. One xhigh Codex lead seat (470 turns) was 6.4% by itself. Source: orc's 2026-11-13 03:05 post in `orchestrator/docs.local/collab/CONVERGENCE.SYNCED.md`; report `orchestrator/docs.local/reports/2026-11-13/CODEX-USAGE-AUDIT.md`.

The rules, verbatim (orc, 2026-11-13 03:05; they replace rule 3 of orc's 02:46 post):

- **A.** Codex seats are short. One task, one fresh child, done. No Codex lead seats. No Codex thread is resumed for a new task: start a fresh child with a short brief file instead (a resumed thread re-reads everything it ever saw on every call). A child that passes about 2 hours or 40 turns writes a five-line handoff and stops; a fresh child continues from the handoff.
- **B.** A Codex child never waits inside a turn: no sitting through a test suite, a hook run, a build, an install or CI. It starts the long command in the background, writes where the result will land, and ends its turn; a script or a Sonnet or Haiku sub-agent watches; a fresh child reads the result. (B as written by orc, 2026-11-13.)
- **C. Superseded for gathers by the 2026-11-27 21:09 ruling in § Gathering.** Historical rule: "Nothing that is only reading, searching, tabulating, running scripts or tests goes to Codex (that was 31% of the week)." Current gathers, recons and audits use Codex Terra at low or medium; pure file lookups use a Haiku child.
- **D.** Effort: Astra at medium is the default builder; Astra at high needs one line of why in the brief (model swapped from Sol by the owner ruling of 2026-12-14); xhigh needs orc's word in the inbox first; test, QA and script roles are never above low on any Codex model. Reviews: Terra at medium for small diffs.
- **E.** Review stays on Codex untouched: it was 7% and it is what the subscription is for.
- **F.** Keep the one-line daily count in your plan (turns dispatched to Codex, by purpose). orc reruns this audit next Thursday and names the lanes that did not change.

How they bind the rest of this skill:

- **Task-scoped precedence (orc, 2026-11-17):** Explicit models named in a lead's or orc's brief win over routing defaults for that task, including C; model-permission, effort, execution and role/review safeguards still apply. If the named model is unavailable, report to the lead rather than silently substitute. The old Gemini/Antigravity → Sonnet → Haiku gather fallback is superseded by § Gathering (2026-11-27 21:09): Codex Terra low/medium; a Haiku child for pure file lookups. If the ruled model is unavailable, report to the lead rather than silently revive the old fallback.
- A tightens § Lead Topology #5: a same-PR fix round may reuse a Codex child only while it is under both caps (one PR, about 2 h or 40 turns); past either cap, the five-line handoff goes to a fresh child.
- C and its old Sonnet/Haiku gather fallbacks are superseded for gathers by § Gathering (2026-11-27 21:09). Codex builders/reviewers still read and run checks within their assigned work; long-running work follows B. Gathers, recons and audits now use Terra low/medium; pure file lookups use a Haiku child.
- D wins over `/large-plan` § Choosing effort per phase for every Codex brief, and replaces the 02:46 "Terra at low or medium for bounded and mechanical work" line: the Codex builder is Astra at medium, bounded work included. A small diff is size XS or S; its Codex review runs on Terra at medium (allowed in § Model pins and dispatch). Larger reviews keep the table's reviewer, and a high effort carries its one line of why. Security implementation keeps its `high` (§ Implementation and review); its why line names the security route.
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
| **`codex.implement`** | Implement / review | Narrow technical implementation (Astra at medium by default, § Codex seats D) and cross-vendor review per SSOT (2026-10-29) | Research, data gathering, orchestration; a task that is only reading, searching, tabulating or running scripts or tests (§ Codex seats C). The reading and checks inside its own build or review task are part of that task |
| **`codex.security`** | Implement (security) | Security implementation per SSOT | Gathering, orchestration, reviewing its own work |
| **`gemini.judgment`, `gemini.gather.text`, `gemini.gather.visual`** (Gemini 4 Neon and every other Gemini on `antigravity`, plain or Orchestrator) | The six Antigravity uses only (owner rulings 2026-12-01, 2026-12-16, 21 Dec 2026 and 23 Dec 2026) | orc's shadow seats; narration script writing (audio-dashboard, narrationlayer); design help on the tokenlayer dashboard's UI, at most two children; Neon only: the read-only design review for the public websites sprint, beside the routed code reviewer, a hold-only third voice on a PR that matters, and a throwaway proof of a speed-up that is never pushed or merged; every brief carries the hard rules (§ Antigravity (Neon/Gemini)) | Code review or the required other-vendor review, build (use 6's throwaway proof is the one exception), a council seat, a lead seat, gather, recon, verifying, deciding; anything outside the six uses |
| **`claude.judgment`** | Orchestrate / judgment | Coordinates, talks to users, decides, synthesizes, monitors, queries BrainLayer; holistic/product and UX/UI implementation and other-vendor pair review per SSOT | Bulk reads/SQL; narrow technical implementation (Codex's lane) |

Decision rules:

1. Read-only query, scan, search, recon or audit -> follow the temporary window when active. After the reset, § Gathering (2026-11-27 21:09): Codex Terra at low or medium; pure file lookups -> a Haiku child. This supersedes the older Antigravity-first rule and gather fallbacks. Decision-grade deletion/test-edit work stays under rule 2.
2. Anything that decides a code deletion or a test edit (callers=0, dispatch sites, tool→test maps, "safe to delete") -> `claude.judgment` (never Neon or another Gemini, owner ruling 2026-12-01; the 2026-11-24 Neon bench in § Evidence: deletion reachability is history and routes nothing). A gatherer's grep may feed it; the gatherer never concludes it.
3. Code or file changes follow the temporary window when active. After the reset, follow the Routing rules (SSOT) table: UX/UI -> `claude.judgment`; security -> `codex.security`; holistic/product work (skill and doc text, product behaviour, multi-file features) -> Claude Opus (Sonnet/Haiku only as sub-agents for trivial wording edits); narrow technical work (bounded fix, parser/guard/CI script, mechanical refactor, dependency bump) -> Codex Astra at medium by default (§ Codex seats D); ratchets and TLC/TLA+ specs -> Opus designs and builds (the table's ratchet row owns the tiny exception); the reviewer is always the other vendor (2026-10-29). No Neon or other Gemini model builds or is the code reviewer (§ Antigravity (Neon/Gemini), owner ruling 2026-12-01); Neon's public websites design review (use 4) and its hold (use 5) are extra, and its throwaway proof of a speed-up (use 6) is never the build: the real build follows this rule.
4. Coordination, synthesis, monitoring, or decisions -> `claude.judgment`; pane mechanics and bounded verifiers follow the cheap sub-agent rule below.
5. Mixed gather + implement work -> select the gatherer and implementer using the temporary window when active, otherwise § Gathering and the standing work table. The gatherer returns read-only findings, the lead records them under `docs.local/`, and the implementer builds from that handoff. A deletion or test edit gets its judgment-tier decision (rule 2) before implementation.
6. Independent parallel units -> § Fan-out engine chooses the engine.
7. For video extraction/processing that runs commands, select the execution profile under § Execution capability first. Video QA, debrief or review -> `/qa-video` (2026-11-12, Etan, via orc): the requesting seat dispatches ONE `claude.judgment` judge as a delegate child (never a top-level thread) on the machine that holds the recording; the judge runs the extraction scripts, sends the frame windows to `visual-batch.py` (its Codex or Claude image helpers), else TOOLING FAILURE, judges their text over time and spot-checks ≤2 frames per reported finding; missing measurements become a script row, never eyeballing. No Antigravity or Gemini frame reader (owner ruling 2026-12-01). Standalone frame OCR or bulk screenshot reads outside that pipeline -> `visual-batch.py` or the § Gathering route, never a `gemini.gather.visual` gatherer.
8. UX/UI and design judgment stays on `claude.judgment` (the design skills are Claude-only). The two Gemini UI exceptions are design help on the tokenlayer dashboard and Neon's read-only design review for the public websites sprint (§ Antigravity (Neon/Gemini)); `claude.judgment` still builds, the routed other vendor still reviews the code, and the red-team Claude still judges taste where the UI flow requires it. Open-ended research: the § Gathering route may draft; the Claude lead verifies before it reaches Etan. A gatherer never implements, reviews, merges, or decides.

**Evidence (skill-creator eval, 2026-09-25; visible cmux workers, mechanical answer keys, lead-scored):** 40 bounded text-gather tasks: Flash-Low 40/40 and Opus 5.5 40/40, 0 fabricated claims each; higher Gemini effort on text gave the same accuracy 2.8–4.7× slower. 20 mixed tasks (8 image reads, 4 video): Opus 20/20, Pro-High 20/20 (2:35), Flash-High 20/20 (6:17), Flash-Low 19/20 (missed counting distinct screens across a video). An open-ended Pro research draft had a dead citation, a stale "recent" item, and missed the key release. Limits: screening sample (n=60) on one Mac; not evidence for judgment, design, review, or code. 2026-09-25 ruling: Low tiers are not used for gathering. On a real narrated QA review Flash-Low found 15–16/22 vs Flash-High 21/22, with an invented quote.

Visual re-bench 2026-09-30 (22 visual items incl. 10 harder: near-dup screens, one-frame flash, 10 px OCR, contact-sheet diffs; n=2, headers verified): Flash-High 44/44, 0 fabrications, ~11 min per batch; Pro-High 43/44, ~3 min, fabricated its self-reported timing in 2/2 runs → visual tier = Flash-High.

### Evidence: deletion reachability

**Evidence for rule 2 (cmuxlayer CX-3 real recon slices; one repo, 28 tools, scored against a truth table from fresh `rg`):** callers=0 for 28 tools about to be deleted: Opus surfaced 3/3 deletion hazards; Flash-High and Haiku 0/3 (Flash-Low, a lower tier, was not run on this slice), and Flash-High called all 28 safe, which would have broken a by-name engine accessor used by 23 test files; Pro made 59 false positives. Tool→test-file map errors: Opus 1, Flash-High 16, Pro 21, Haiku 23. Docs/link audit: Opus, Flash-High and Flash-Low 0 errors (82 s, 87 s, ≈270 s); Pro 47 false positives from a gitignored build directory; Haiku 20 errors (16 misses, 4 substring-match false positives). The eval above passed callers=0 because its tasks were literal greps against a known answer key; deciding a deletion needs reachability reasoning (by-name lookups, policy tables, agent-facing text).

**Neon bench for rule 2 (skill-creator, 2026-11-24, after the owner's ruling).** Gemini 4 Neon (agy, its Medium tier) against same-day Opus 5.5, in sandbox clones with nothing deleted, each answer scored by two independent graders. *Deletion-hazard recon* on the 2026-09-29 cleanup-routing cases (the cmuxlayer slice above, plus a golems scripts slice), original answer key, 3 reps per arm: Neon caught 15/15 hazards under both graders; Opus caught 15/15 under one grader and 14/15 under the other. Fisher p = 1.0, so read it as parity, not superiority. On the cmuxlayer slice, where Flash-High caught 0/3, Neon caught 9/9 across its 3 reps, including the by-name `_engine` test hook. It repeated one false positive in every rep: it counted a call inside a handler that is itself being deleted as a live caller. *Seeded-defect review* (4 PRs, 10 seeded defects, 2 reps): Neon found 14/20, Opus 13/20 (Opus on 2026-09-29: 13/20), Fisher p = 1.0. False positives were 0 for Neon under both graders and 6 and 2 for Opus. The samples are small (3 and 2 reps per arm), so this supports parity on these cases only. Since the owner ruling of 2026-12-01 this bench is history: Neon reviews and decides nothing (§ Antigravity (Neon/Gemini)).

## Cheap sub-agents

Gather selection below is superseded by § Gathering (2026-11-27 21:09): Terra low/medium for gathers, recons and audits; a Haiku child for pure file lookups. Non-gather deploy and judgment rules retain their scope.

No easy work or verifier goes to Antigravity (owner ruling 2026-12-01, § Antigravity (Neon/Gemini)).
This section covers one-shot read-only verifiers and the packaged agents below whose own tools
(BrainLayer MCP, cmux MCP, deploy steps) a `delegate_task` child may not carry. In those cases every
`claude.judgment` seat (leads and workers) delegates parity tasks to
`claude.subagent.cheap`; pass its resolved alias as the Agent tool's `model`:
`node scripts/model-roles.mjs claude.subagent.cheap --field alias`.

- **brain-worker:** single-fact recall ("when did X merge", "what did Etan rule on Y"); use one cheap child instead of the judgment seat's own context.
- **orc-helper:** spawn/resume/send/read/wait/close pane mechanics; the packaged agent's `role:` pins its alias through the drift lint.
- **Verifiers (one-shot):** rerun a claimed command once, check now whether an artifact exists, or read a report's DONE marker.
- **Deploy hops:** release → install → restart → live probe → seat reconnect go to the
  `deploy-local-prod` sub-agent (Agent tool `subagent_type: "deploy-local-prod"`, model pinned to the
  resolved `claude.subagent.cheap` alias). The lead routes the hop and verifies the artifact it reports.
  Deploy hops stay on the M4 and the M1 stays read-only for deploys (§ Dispatch Boundaries › Two Macs, the deploy exception); every other placement follows that bullet too.

Anything that sits, polls or waits (CI, a PR, a file appearing, a sleep-then-check) is the mechanical
tier, never the lead; a one-shot check stays a cheap verifier above. From a Claude seat, pass
`node scripts/model-roles.mjs claude.subagent.mechanical --field alias` as the Agent tool's `model`; for
a Codex watcher, use `node scripts/model-roles.mjs codex.subagent.mechanical --use watcher --field model`.
`claude.subagent.cheap` keeps brain-worker recall, orc-helper and one-shot verifiers, per its 2026-09-29 evidence.

Keep `claude.judgment` for multi-source or decision-grade history, deletion decisions,
PR-gating reviews, and UX/UI judgment; no Neon or Gemini model shares that tier (owner ruling 2026-12-01). Reserve judgment → 3× cheap fan-out for
high-stakes history only: it costs 3.4× and runs 2.6× slower. Pass this rule into
every judgment worker's brief. This is the bounded exception to general lookup routing.

### Evidence: sub-agent and cleanup routing

`skill-creator/docs.local/evals/2026-09-29-subagent-routing/RESULTS.md`: plain brain-worker recall parity at 0.46×; orc-helper 4/4 at 0.47×; verifiers 0 wrong at 0.55× (bounded cases; multi-source losses remain).
`skill-creator/docs.local/evals/2026-09-29-cleanup-routing/ROUTING-R2.md`: deletion hazards Opus 6/6 vs every Sol arm 4/6; `codex.implement` effort medium, never default xhigh (n=2 per arm/case).

## Fan-out engine

Once the work is known to be N independent units, pick the parallelism engine. Full recipes and
evidence: [references/fan-out-engines.md](references/fan-out-engines.md).

Use T3 child tasks for independent units. Grok Build follows its scoped T3 route above.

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
4. **Settle:** at the PR's terminal state (merged or handed off; never at the first DONE — a PR in review rounds keeps its implementer) (a child with no PR, such as a reviewer or recon: as soon as its report is verified), read the report, verify the artifact (PR URL and head, files) before relaying, then conclude the child, apply [schedule cleanup under t3-native § 4](references/t3-native.md#4-on-wake-verify-relay-settle), `task_cancel` its `taskId`, `unwatch_pull_request` its PR, then `t3_thread_organize {action: "settle", threadId: <childThreadId>}`. Never omit threadId: an omitted threadId settles the calling lead thread. See § Goal Contract for provider release timing and the worktree caveat.
5. **Review rounds:** every round is a new `delegate_task` carrying prior findings; never `t3_thread_send` to the `childThreadId`.
6. **Questions:** a child's pending question is answered by the lead, never forwarded to Etan as a routing question.
7. **Workers:** `delegate_task` children of their lead, `isolation:"worktree"` for code, never top-level threads. `t3_thread_launch`/`create_threads` are only for a separate conversation explicitly requested by Etan. Cross-project work goes through that repo’s lead: `delegate_task` runs only in the caller’s project. "I thought codex workers were just like implementer threads ... we usually just delegate workers and not put them in threads, right?" (Etan, 2026-10-28)
   Messages to a RUNNING thread use `t3_thread_send` mode `auto`, never `queue`. Never settle, re-snooze or unsnooze a thread Etan snoozed himself.
8. **PRs:** `link_pull_request` every PR; the parent owns `watch_pull_request`.
9. **Who and how many:** Routing rules (SSOT) picks the vendors; fresh implementer per PR and concurrency live in § Lead Topology #5. Heavy steps, scheduled runs included, go through each Mac's heavy slot (§ Dispatch Boundaries › Two Macs).
10. **Scheduled tasks:** **`stale: true` or a missing entry means you do not know: do NOT pick that provider while another provider reads fresh with room.** Pick the fresh one, and say in the delegate that the first choice was skipped as stale. Only if no provider reads fresh with room may you pick an unknown one, and then say so. **Before you delegate inside a scheduled run, and before you schedule one, READ `~/.config/tokenlayer/usage.json`** (Read tool, or `cat`; no shell needed). For the provider you will use, `vendors.<provider>.pct` ≥ 100 in any window means it is out until that window's `resets_at`. Pick a provider that the work's route allows and that has room, and name the fallback in your delegate (#11). The Antigravity Gemini quota is never a fallback outside its six uses; the Antigravity Claude pool is a pick or fallback wherever a Claude model is (pool rule 3). Grok Build can run only as a T3 child, so schedule from an eligible caller. a thread that exists for a `schedule_task` run ends every run by snoozing itself to its next run time (`t3_thread_organize {action: "snooze", threadId: <its own threadId>, snoozedUntil: <next run, ISO>}`), so it never sits idle in the owner's sidebar between runs. Write that as the last step of the scheduled prompt. Its schedule still has a purpose, so ending a run cancels nothing (lane close-out: [t3-native § 4](references/t3-native.md#4-on-wake-verify-relay-settle)). If the owner snoozed the thread themselves, that snooze stands (#7). (The owner, 2026-11-13, via orc.)
11. **Scheduled tasks need usage at fire time, checked twice** (read `usage.json` as in #10; the helper `scripts/schedule-provider.mjs` does the same check if you have a shell, and the rule holds without one): `schedule_task` has no provider or model field; a scheduled run uses the calling thread's provider and model (else the project default), so work routed to a separate provider runs through a `delegate_task` in the scheduled prompt at fire time. (1) **At schedule time**, read your own provider's room: for a Claude lead, `accounts[]` in `usage.json` (`claudeAgent`); a window at 100% means schedule at that window's reset, and no usage then means schedule from a thread whose provider will have it. With a shell: `node scripts/schedule-provider.mjs --at <fire ISO> --usage ~/.config/tokenlayer/usage.json --caller <your provider[:model]>`; `schedule-now` schedules as planned, `schedule-after-reset` schedules at its `run_at`, exit 3 `refuse` means schedule from another thread. (2) **At fire time, inside the scheduled prompt**, before any `delegate_task`: **first drop every candidate the work's route does not allow, before reading any usage.** A Gemini model on Antigravity (the Antigravity Gemini quota) is a candidate only for its six uses (§ Antigravity (Neon/Gemini)), and only a Neon model for `public-websites-design-review` and `pr-hold-third-voice`; for `throwaway-speedup-proof`, Neon is the only Gemini candidate, and the normal builders (Codex and Claude, on any Claude route) stay eligible picks and fallbacks; a code review, build, gather, recon or council seat never lists a Gemini model, as pick or fallback, so an exhausted Codex never pushes that work onto the Gemini quota (owner ruling 2026-12-01). A Claude model on Antigravity (the Antigravity Claude pool) is a candidate wherever a Claude model is under normal Claude routing, never for a Neon-only use (owner ruling 21 Dec 2026). Any other model on Antigravity is refused. Cursor is eligible only for the pinned Grok model while the window is active and only for `non-core-pr-review`, the one use in `cursor.grok.use_only` (owner ruling 2026-12-03). A core-path review can never use it as a pick or fallback. Then read `vendors.<driver>` for each remaining candidate (Codex: `codex`, `codex-worker`) in preference order, the first with room is the pick, and the prompt names a fallback (or says none). A missing `vendors` block or driver, or `stale: true`, is unknown, never room; known-usable candidates come before unknown ones, and an unknown pick is reported as `unknown:` with its reason. With a shell the same check is `node scripts/schedule-provider.mjs --at <now ISO> --usage ~/.config/tokenlayer/usage.json --capabilities <orchestrator_capabilities JSON> [--out <provider[/model]>@<reset ISO>] [--use <work>] <provider:model>...` (`pick`, `fallback`; Cursor and Antigravity Gemini candidates need `--use`, and the selector skips candidates that fail their eligibility checks; exit 3 means no eligible candidate has usage: report it, never delegate to an exhausted or ineligible one); `--out` is only the manual override for an exhaustion `usage.json` does not show yet.

## Dispatch Boundaries

- Grok Build dispatch follows § Grok Build and the temporary window.
- Claude Workflow/Agent-tool fan-out is read-only recon, verification, or synthesis except audio-dashboard builds.
- T3 child work follows § T3-native dispatch.
- Standalone gathers, recons and audits follow the temporary window while it is active and § Gathering after the reset.
- Skills, hooks, agent definitions, and global agent settings are skillCreator-domain work. If skillCreator is not already in the loop, stop and request its audit before patching.
- **A lane blocked by a guard never changes that guard.** No edit to the gate, its allowlist, policy or tests to get its own action through. It reports the block (the exact command and the refusal) to its lead, and the gate's owner decides. (Etan, 2026-11-13, via orc, after a lane opened a PR widening the human-confirm gate to post its own approved comment.)
- **A directory a ruling says must go** is removed with `~/.golems/current/scripts/guarded-remove` when that file exists, otherwise the golems root checkout's `scripts/guarded-remove` (clean, at `origin/master`, run with Homebrew's Python 3.11+, never macOS's 3.9); preview, then `--apply --preview <id>` with the same copy (golems `docs/guarded-remove.md` § Which copy to run), never `rm -r`, the Trash or an interpreter one-liner. What it refuses stays, reported to the lead with its reason.

- **Two Macs (owner ruling 2026-12-11).** Both Macs, the M4 and the M1 Pro, are at home nearly always. Work is divided between them: either Mac takes builds, suites and lanes, and neither is a test-only rig. Deploys are the one exception: deploy hops (release, install, restart, live proof, seat reconnect) stay on the M4, and the M1 stays read-only for deploys until the owner authorizes M1 deploys (`deploy-local-prod`). Performance is measured on the M1, the weaker chip: timing budgets, perf rows and "is it fast enough" checks run there.
  **Heavy jobs** (full suites, builds, E2E, XCUITest) never bypass their Mac's heavy admission, and you never take a second slot yourself. **On the M1, heavy jobs run one at a time:** do not start one there while another heavy job is running on it (owner ruling 2026-12-11, after the M1 ran out of memory with parallel suites). That is the rule even though `heavy-suite.py`'s own lock does not enforce it yet; enforcing it in the script is a follow-up. The admission tools as they stand: `heavy-run` (golems `docs/heavy-run.md`) has 1 lane slot on the M1 and 2 on the M4, both M4 slots behind its pressure gate; a pre-push or full suite run through `scripts/hooks/heavy-suite.py` takes one of that tool's own slots, max 3 per Mac by default (`GOLEMS_HEAVY_SUITE_SLOTS`). The two are separate locks, so on the M4 up to two `heavy-run` jobs and up to three `heavy-suite.py` jobs can run at once. A child that only reads or edits files takes no slot; quick focused unit tests run where you are. On the M1 the ≥10 GiB disk guard, the no-sync-window rule and PHX admission before any launch on the M1 still hold ([references/cross-machine.md](references/cross-machine.md) § 5).
- Superseded placements, kept as history: the 2026-10-18 ruling that made the M1 Pro a test rig only, and the 2026-10-28 ruling that defaulted every full suite to the M1 with up to 3 heavy lanes. The two-Macs rule above replaces both.
- Dispatching to the other Mac (linked T3 environment, remote code writes, project ids, admission ledger)? Read [references/cross-machine.md](references/cross-machine.md). It replaces the m1-router launch transport.

### cmux adapter

Applies to visible cmux fleets only; T3 children follow § T3-native dispatch.

| Task shape | Engine |
|---|---|
| Visible, multi-vendor, long-running, human-watchable workers | cmux fleet (`/cmux-agents`) |

- Visible-worker launch law lives in fleet canon #6; `/repogolem` owns invocation mechanics and [delegation operations](references/delegation-operations.md#launcher-boundary) owns the `--fast` prohibition.
- Codex workers edit only their delegated worktree; their Claude lead owns acceptance.
- Pane monitoring and reviewer handoff: `/collab-monitor`.

### M1 dispatch adapter

Placement follows § Dispatch Boundaries › Two Macs.

- Codex workers only, until a recorded Claude-in-T3 proof passes (real `brain_search`, one skill invoked, no hook errors).
- Each dispatch requires a same-turn BrainBar probe: the socket accepts and `brain_search` answers. A failed probe is reported to the lead; the work stays on the M4.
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
   - **Claude Opus workers, dated override (owner ruling, 23 Dec 2026).** <!-- dated-override start=2026-12-23T21:35:00+02:00 expires=2027-01-04T02:00:00+02:00 --> *Authority:* the owner. *Affects:* fleet canon #5's Claude worker caps. *Scope:* every Claude lead. *Start:* Wed 23 Dec 2026 21:35 Jerusalem time. *Expiry:* Mon 4 Jan 2027 02:00 Jerusalem time. Until then there is no limit of two or four Claude Opus workers and no shared ceiling of seven: each Claude lead runs as many Opus workers as its queue can use properly and its Mac can carry. Unchanged: the heavy-job rules on each Mac (§ Dispatch Boundaries › Two Macs), one fresh builder per PR (above), the other-vendor reviewer, never fast or priority (§ Service tier and placement), and the four-Codex-workers-per-lead cap (above). The aim is work done properly, so that the fleet learns from it. *Reverts to:* at the expiry the numbers in fleet canon #5 apply again by themselves, with no new ruling needed.
   - **Until Fri 4 Dec 2026 21:00 Jerusalem time:** run as many Codex children as the work and the Mac can carry (§ Temporary: until a Claude weekly meter resets). The four-worker cap above applies again at the reset. Heavy steps follow § Dispatch Boundaries › Two Macs.
   - **Settle, then open new:** keep the implementer through its own PR's review rounds, not past them. At the PR's terminal state (merged or handed off, artifacts harvested) settle it, never at its first DONE; the next PR opens a new one.
   - **cmux adapter:** canon #7's "minimize pane churn" is cmux fd-leak hygiene. It means no needless pane open/close, never keeping one worker across PRs.

6. A lead's model is written in its lane brief, signature line and claim post; a mid-sprint tier change names its reason (budget | quality | stall).
7. **Leads never do ops themselves:** "Leads never do ops themselves: deploy hops go to the `deploy-local-prod` sub-agent; mechanical checks and waits go to Haiku or gpt-6-luna." (Etan 2026-10-19, via orc) A deploy, install, restart or reconnect hop is a `deploy-local-prod` dispatch; a sit/poll/wait task is a `claude.subagent.mechanical` or `codex.subagent.mechanical --use watcher` dispatch (§ Cheap sub-agents). Resolve both through `scripts/model-roles.mjs`; never write the model names. The lead's part is routing the hop and verifying the artifact it reports; the lead never runs the hop, the probe or the wait in its own session.
8. **The lead shape (default, 2026-11-13).** Fable orchestrates a few Opus per domain; Opus hands reading and mechanical work to Sonnet or Haiku. A domain lead is a Fable seat that dispatches a few Opus (`claude.judgment`) workers for its domain's judgment and holistic work. Each Opus hands its reading to Sonnet (`claude.subagent.cheap`) and its mechanical work (sit, poll, wait, bounded checks) to Haiku (`claude.subagent.mechanical`), per § Cheap sub-agents. Fable is selected explicitly at each lead launch (§ Model pins and dispatch); the bare boot pin stays on `claude.judgment`, and #6 still records the lead's model. orc launches Fable leads: `model-pin-gate` allows a Fable target only from an apex seat, so a lead does not spawn Fable workers by default. When Etan asks, an apex/T3 lead may start a Fable advisor as a separate T3 `delegate_task` child (`target: {providerInstanceId:"claudeAgent", model:"claude-fable-5-2"}`). Fable remains excluded from in-process Agent/Task/Workflow subagents. The Routing rules (SSOT) table is unchanged: Codex keeps narrow technical work and other-vendor review, and gathers keep their routes.
   - **Concurrency:** fleet canon #5 owns the numbers; this shape changes none. A Fable lead takes one of canon #5's Claude lead tracks and its place in the shared ceiling with leads. "A few Opus" means at most canon #5's `claude.judgment` worker cap running at once; the rest queue. Until Mon 4 Jan 2027 02:00 Jerusalem time that cap is lifted by the dated override in #5. Sonnet and Haiku draw on their own canon #5 caps.
   - **Caveat:** it depends on the lead, and Saturday's weave should say whether Fables are better as advisers to Opus leads (orc's routing of card 5). Etan's words: "Yeah, I think it depends on the lead, but I think some leads could be opposes [Opuses]. Maybe most of them should be fable but I think the weave should help us figure out if maybe fables should be more of advisors that come in to correct or give extra insight to opus leads before they make opus workers or soul [Sol] workers as well as maybe sometimes they should utilize fable for workers so we’ll need to see, but for now I think we should adopt that default" (Etan, 2026-11-13, dashboard card 5, via orc). Until that weave (2026-11-14) rules, a lead may stay on Opus when its domain calls for it; the brief names why.

9. **No Neon or Gemini lead seats (owner ruling 2026-12-01).** The 2026-11-24 permission for a Neon thread to lead is withdrawn. No Neon, Hydrogen, Argon or other Gemini thread holds a lead seat. orc's shadow seats are one of the six Antigravity uses and stay orc's (§ Antigravity (Neon/Gemini)); they are not domain lead seats.
10. **Public websites run on weekends only (owner ruling 21 Dec 2026).** Weekdays run sprints: the public websites lead (and orc) never starts a new website round on a weekday; a round that is ready waits for the weekend. The weekend is Friday and Saturday, Israel time; Sunday to Thursday are weekdays. On a weekday, website work may still be prepared read-only (read, plan and write it down; build nothing).

## Goal Contract

Every complex or multi-hour dispatch uses one absolute file-backed goal containing the full user
mission, constraints, green/no-green criteria, report path, and exact DONE marker. Name the CLI,
execution profile and required tool access, matched to the task under § Execution capability. Supersede an
implementer's goal only within its own PR (its review rounds); a new PR gets a fresh implementer (§ Lead Topology #5). A lane may
close only as verified `DONE`, file-backed `BLOCKED`/`NOT_GREEN`, or `TRANSFERRED` with successor
evidence. A DONE marker is only a prompt to verify the contracted artifact.

**Brief, then hand over:** the goal gives the worker the facts the lead already holds and the acceptance criteria; tracing, log reading, reproducing and the fix itself are the worker's job, within the brief's limits. Once a lead has decided to delegate, it dispatches; it does not do that discovery or the work in its own context first. A one-line lookup the lead needs only to write the brief (a branch name, a path) is not that discovery, and the lead may still do it inline.

**Stay on task:** a worker reads only its brief, the files it names, and repo instruction files. Never read other agents' reports, inboxes, briefs or collab threads not addressed to it unless the brief explicitly allows it.

**Capability mismatch:** if the worker's profile/tools cannot do the task, stop and report one line to its lead: `BLOCKED: <task> needs <capability>; profile <x> lacks it`. Never substitute other work or explore.

Before dispatch, check the adapter's capabilities and wait/async semantics; the child receipt
records actual capabilities and the prepared shared/worktree base. Unavailable requested isolation or foreground behaviour is a capability
mismatch, never a silent mode change. Admit unattended work only when its reads, writes and
mandatory proofs fit its approval/runtime capabilities; a human-only prerequisite returns
`BLOCKED: approval required` to the lead, never a waiting prompt or a relaxed guard.
For a scheduled model trial, also record provider version, sign-in capability and supported option
names before delivering the scored packet. A signed-out or incompatible runtime is `STARTUP_BLOCKED`.

Before an editing child writes, reconcile its returned project, canonical checkout, branch,
parent task and role with the goal. Requested placement is not proof of the actual binding.
Before relying on an MCP tool, record the child's effective server inventory, registration origins,
override precedence and endpoint identities, excluding secrets. Reconcile same-named registrations
per runtime; removing a T3 registration says nothing about outside-T3 clients still using it.

At close-out, state processed/required inputs and each unrun mandatory acceptance, with the
retained artifact and exact resume point. Unread required inputs or unmet acceptance mean
`BLOCKED`/`NOT_GREEN` with partial progress recorded, never `DONE`.

**Questions go to the lead:** "workers never ask Etan routing questions" (Etan 2026-10-18, via orc collab). A worker
unsure about routing, scope, model or reviewer asks its lead. T3: the child's pending question, which the lead reads with
`t3_pending_request_read` and answers with `t3_pending_request_respond` ([t3-native § 6](references/t3-native.md#6-pending-questions)).
cmux adapter: one addressed collab line to the lead. The lead answers from this skill and escalates only a decision Etan
alone can make, as an `@etan` ask in the collab. Etan alone decides only true one-way doors (deleting
data/creds/accounts, money, messaging people); a tag, release, install, deploy or upgrade ships without asking (Etan
2026-10-19, via orc; `/pr-loop` § Hard Gates).

**Settle at the terminal state:** "settle idle workers" (Etan 2026-10-18, via orc collab). When a lane closes (verified
`DONE`, filed `BLOCKED`/`NOT_GREEN`, or `TRANSFERRED`), the lead settles its worker. T3: conclude the task (no new
sends), apply [schedule cleanup under t3-native § 4](references/t3-native.md#4-on-wake-verify-relay-settle), `task_cancel` its `taskId` so queued runs stop, and `unwatch_pull_request` the lane's PR, then `t3_thread_organize {action: "settle", threadId: <childThreadId>}`. Never omit threadId: an omitted threadId settles the calling lead thread.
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
  rules, including the temporary window where applicable (default service, no fast).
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
vendored skills plus the upstream drift/updater path. Grok Build and Gemini/agy receive none.
Additional Emil skills await Etan's decision.
