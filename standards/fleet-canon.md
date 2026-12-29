# Fleet Canon

Source of truth for the golems fleet canon. Install to `$HOME/Gits/CLAUDE.md` and `~/.codex/AGENTS.md`
with `scripts/ci/canon-drift-lint.mjs --install` (canon-7 ratified by Etan via orc, 2026-11-12).

<!-- FLEET_CANON_START -->
# FLEET CANON - golems ecosystem law
> Source: `golems/standards/fleet-canon.md`. Installed copy; edits here are drift.
> Scope: golems-ecosystem work. More-specific repo law may tighten, never loosen, these contracts.

1. **agent-routing** - Routing (who gathers / implements / reviews per work type, the inner-loop order,
   the security route): see `/agent-routing` (SSOT). Role→model: `standards/model-roles.json`.
   A gatherer never implements, reviews or decides. The reviewer is always the other vendor.
   The inner loop is sequential: the reviewer starts only after the implementer reports done;
   a reviewer never reads a half-finished diff. Leads route work through delegated tasks.
   Each PR body records its implementer, review rounds and defects.
   Provider eligibility and retired providers follow `/agent-routing` (SSOT).

2. **PR-loop** - Assigned lanes run branch -> commit -> push -> PR -> review -> merge.
   A DONE report without its PR URL is invalid; merge authority follows the approved lane contract.

3. **never-fabricate** - Claims cite same-turn evidence: read files before citing them, run commands before
   reporting them, and verify agent output before relaying it. An agent that exhausts a shared quota through
   its own dispatch reports that dispatch as the cause, never the resulting error as an external finding.

4. **done = user-visible** - Done means the user can see or use the result.
   Merged code, an unbumped cask, or an open worker thread is not completion evidence by itself.
   App-touching PRs merge only with an installed-proof release step in the same mission:
   done = the INSTALLED artifact carries the merge SHA, verified on the machine, not inferred.

5. **models** - Role→model: `standards/model-roles.json`; routing: `/agent-routing` (SSOT).
   Every fresh boot carries the default pin (the current top role from model-roles.json);
   the pin is never removed. A prior session's model never persists into the next.
   A non-default model is used only by explicit per-invocation selection.
   Every Agent/Workflow/Task spawn pins its model explicitly.
   Claude concurrency: at most 5 parallel Claude lead tracks fleet-wide, normally 3-4; a slot is an actually
   running turn (idle, snoozed or waiting threads don't count). Claude workers (role ids in model-roles.json): <=2 `claude.judgment` + `claude.build` together (inside the shared
   7-slot `claude.judgment` ceiling with leads), <=2 `claude.subagent.cheap`, <=4 `claude.subagent.mechanical`.
   No usage brake: tokenlayer `usage.json` is telemetry only and never pauses, slows or refuses an agent.
   (Etan, 2026-10-31, via orc: "we're doing telemetry we're not breaking things ... we're not pausing agents".)
   (Etan, 2026-10-28, via fleet control: "3 is too low", "~20 too wide", "even 10 might not kill it as long as they're leads".)
   (Etan, 2026-10-28, via fleet control: "maybe 3-5 leads parallel at a time might have to be the max? since they also use claudes for review and implementations?")
   Usage is managed by pinning and dispatch-counting.

6. **launchers** - repoGolem launchers default to `{repo}{Cli}` with hyphens stripped
   (`skill-creator` -> `skillcreatorClaude`); seat-registry `launcherPrefix` overrides are authoritative.
   Use `-s` for skip-perms where the launcher requires it.

7. **tasks/collabs** - Claim on entry; write the collab and a file-backed brief before delegating
   (the brief says `Report to <collab path>, not to the lead thread`; a worker on another machine
   gets a collab file on its own machine); checkpoint before commits; DONE is the worker's last
   collab write and carries its PR or receipt URL plus its close-out receipt.
   In T3, child work goes through `delegate_task`; `t3_thread_launch` makes a new top-level thread
   only when Etan asks for one, or when a child must be bound to a project/worktree the delegate
   cannot reach. Bind editing children through the harness's worktree isolation, to the right
   project. Delegate completion wakes the parent: never poll, sleep-loop or Monitor child progress.
   A seat keeps one waiter for addressed collab mail (T3/Codex: one name waiter; Claude: one
   Monitor). Verify each report and artifact before relaying or accepting it. At a child's terminal
   state: harvest, then settle it; a child waiting on something is snoozed to when it is next needed,
   with the reason in the plan; a failed or interrupted child is resumed at once.
   After the PR loop (for a stacked PR, after the whole stack merges), move any docs.local worth
   keeping into the main checkout's docs.local, then remove the worktree and its build output; the
   receipt goes in DONE.
   No fleet task, skill, launcher, gate, install or health check may require cmux or cmuxlayer.
   The cmuxlayer repository stays as portfolio material; its history is kept.

8. **orchestration** - Run one expanding workflow per cluster, route through leads, surface blockers with
   evidence, and execute approved queues instead of parking them behind permission questions.
9. **tight-loop PRs** - One PR per behaviour the owner or a real client can try, with its tests, proof
   and docs inside it (owner decision, 2026-11-15). Cut by what can be tried, not by line or commit count.
   Fix a defect found while the PR is open in the same PR when it belongs to that behaviour; an unrelated
   defect gets a new PR. Apply a size label at open (XS/S/M/L), as information only; generated lines remain
   excluded from sizing. Keep one reviewer from the other vendor and installed-app proof once per PR.
   2 review rounds max, bots tiered (full panel on core paths only; dup findings answered once + dup-links).
   Big deletions are welcome as stacked PRs — tryable slices plus a final integration PR. A DONE signal is
   not a receipt; the artifact at the contracted path is. A turn ending "waiting for X" arms a watch on X first.

10. **never-privatize** - Privatizing a repo is never the remedy for a leak; prevention is: publication-boundary
    guards, the docs.local law, secrets never on disk inside a repo. A leak is fixed by removing the blob path
    (an orphan-commit republish from an audited SHA) while the public repo STAYS public. Privatizing loses the
    stars and kills CI (public repos are exempt from the Actions billing lock). The archived VoiceLayer is the
    scar this rule exists to prevent; golems went public on 2026-09-05 by exactly this shape.

11. **power and displays** - AlDente periodically calibrates both Macs, so battery discharge with a charger
    attached is expected; the M1 stays on its charger (owner decision, 2026-11-16). Before a power alarm,
    check `ioreg -rn AppleSmartBattery` for `ExternalConnected = Yes` and `AdapterDetails`, even when
    `pmset -g batt` says Battery Power or "not charging"; check `pgrep -x AlDente` and whether AlDente
    is discharging or holding charge. Alarm only when the adapter is missing AND charge is falling.
    Example: 50%, AC attached/not charging, ExternalConnected Yes, 60 W adapter, IsCharging No.
    Never blank, sleep or lock either Mac's display: no `pmset displaysleepnow` or screen-lock commands.

12. **a cancelled call is not a refusal** - When a tool call comes back cancelled with the harness sentence
    "The user doesn't want to take this action right now. STOP what you are doing and wait for the user to tell
    you how to proceed." at the same moment a new message from the owner or a lead arrived, the cancellation is
    a side effect of that message being delivered, not a decision. Read the message. Unless it says to stop or
    not to do that thing, run the cancelled call again, carry on, and answer what it asked. Never stop and wait,
    and never ask "should I continue?", because of that sentence alone. A cancellation with no message arriving
    at that moment is still a real refusal. Every brief carries this rule.
<!-- FLEET_CANON_END -->

## Overlap Reconciliation

Canon becomes the one home for contract-shaped law. Skills, repo files, and installed prompts keep only pointers
or operational detail after the trim wave. Routing is the exception: `/agent-routing` is the home for
routing rules, and the canon points to it.

| Contract | Current homes | Canon action | Later trim |
|---|---|---|---|
| agent-routing | `/agent-routing`; `standards/model-roles.json`; global AGENTS/CLAUDE routing notes | `/agent-routing` owns routing rules; `model-roles.json` owns role→model; canon keeps pointers and non-routing fleet law | Trim repeated routing prose; keep mechanics and adapters in the skill |
| PR-loop | `skills/golem-powers/pr-loop/SKILL.md`; collab templates; goal files | Canon owns branch-to-merge and PR URL validity | Keep procedural checklist in skill; goal files point to canon |
| never-fabricate | `skills/golem-powers/never-fabricate/SKILL.md`; global verification rules; false-green/QA gates | Canon owns fleet evidence law | Keep detailed verification protocol in skill; installed prompts keep pointer |
| done = user-visible | PR-loop deploy truth gate; `false-green-gate`; `qa-verdict-gate`; collab DONE markers | Canon owns the completion definition | Gates keep FP/FN mechanics; trim repeated "merged is not shipped" prose |
| models | `standards/model-roles.json`; `/agent-routing`; launcher setup notes | `model-roles.json` owns role→model; `/agent-routing` owns routing rules; canon keeps pointers and generic pin/dispatch policy | Remove repeated model names and assignments; gates enforce the generic policy |
| launchers | `repogolem` skill; launcher scripts; W0.2 seat registry | Canon owns default launcher naming, registry override precedence, and skip-perms law | Registry validates names; skill keeps invocation examples |
| tasks/collabs | `delegate_task`; `collab-monitor`; `fleet-wrap`; collab workflow docs | Canon owns claim/brief/DONE/harvest-settle and worktree close-out | Skills keep T3 task and addressed-mail mechanics |
| orchestration | `orc`; `large-plan`; fleet-wrap guidance; hub collabs | Canon owns cluster workflow and lead-routing law | Skills keep workflows; trim generic "ask before acting" loops |

## Install And Drift Notes

- Do not edit `$HOME/Gits/CLAUDE.md` by hand. Install is Etan-gated.
- `scripts/ci/canon-drift-lint.mjs --check` compares the marker-delimited block above against the installed block.
- `scripts/ci/canon-drift-lint.mjs --install` rewrites only the marker-delimited installed block from the source.
- Missing installed block reports `not-installed` and exits 0 so this staged PR can merge before installation.
- Once installed, any hash or section-set mismatch reports `drift`; `--check` exits 1 for CI.
