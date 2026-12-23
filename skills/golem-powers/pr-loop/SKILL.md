---
name: pr-loop
description: "Invoke before any git/gh or agent dispatch: open a PR, merge, ship, CI, full-stop/READY UNMERGED. Signs: 🤖 model + harness line, Co-Authored-By."
---

# PR Loop

> Fleet law: canon #2 owns branch→commit→push→PR→review→merge and PR URL validity. This skill owns the procedural loop, review handling, edge cases, and worker-vs-lead endpoint mechanics.

## Kickoff contract

- **Claude seats:** invoke `/pr-loop` with the Skill tool before the first PR action of a lane: opening, updating, merging or shipping a PR, or fixing red CI. Make it the first tool call, before any git/gh/grep orientation: live misses open with `git status`/`gh pr` and never load the skill (PR15 trigger eval, 2026-10-19).
- **Codex seats:** read this SKILL.md body (a file read) before that action; Codex has no Skill tool.
- For a PR worker, follow the [large-plan kickoff brief](../large-plan/SKILL.md#kickoff-contract).
- Standing ask: "Once its PRs land, invoke the updated skills at the start of each plan, dispatch or PR action." (Etan 2026-10-18, via orc collab)
- Why: Claude T3 leads made 0 Skill calls on Oct 16–18 while all three lead skills sat in their catalog (skill-edits audit, 2026-10-18).

## Ownership

Who implements and who opens the inner-loop reviewer pane is owned by `/agent-routing` § Routing rules (SSOT). Never start that reviewer yourself unless that routing law makes you the owner.

Every Codex dispatch in this loop (short seats, no waiting inside a turn, no task that is only reading or running scripts or tests, effort caps, the daily count) follows `/agent-routing` § Codex seats.

This skill begins at branch preparation and ends at the authority-appropriate endpoint:

- Lead, when the endpoint permits merge: reviewed, latest-head-green PR merged, verified, root checkout fast-forwarded, and cleaned up; released/installed where applicable at the [feature-batch gate](references/merge-and-verification.md#feature-batch-gate), without asking Etan.
- Worker whose brief says the lead owns merge: ready-for-review PR, review responses addressed, URL handed to the lead, unmerged.
- A worker must hand the reviewed PR to its lead unmerged.

Run `scripts/ci/release-gate.mjs <repo>` at the feature-batch gate, not after every PR. At the batch endpoint, `MERGED_UNRELEASED`, `RELEASED_UNINSTALLED`, or `UNKNOWN` is a stop; release/install and rerun until `CLEAN`. A `MERGED_UNRELEASED` mid-batch is expected, not a stop: keep merging the batch.

## Full stop endpoint

Select **full stop** for a PR-workflow “full stop” command, an explicit no-merge request, or a third-party upstream base (for example, pingdotgg/t3code). Emphasis (“Full stop.”), quotations and questions about the phrase do not select it; read-only inspection does not start PR preparation.
This endpoint overrides generic ship/merge rules for every role and survives handoffs and watch wakes until the user explicitly changes it. Confirm the live PR base, not the fork remote; see [full-stop rules](references/full-stop.md).
Never merge, enable auto-merge, enqueue, push the default branch, or delegate those actions. Before work and each push, verify auto-merge/queue state; disarm only this account’s enrollment or our own PR’s setting we control, otherwise stop BLOCKED before a push that would merge.
Keep the normal proof, draft-first, lead-routed review and latest-head checks. Finish with **READY UNMERGED**, **WAITING FOR MAINTAINER APPROVAL** (only a verified upstream human-approval requirement remains), or **BLOCKED**; use the [readiness and handoff contract](references/full-stop.md).
Terminal readiness ends PR preparation unmerged; it is not a held draft or release/install/LIVE proof.

## Required Sequence

Keep these as four explicit turns:

1. Fix.
2. Commit, push, and open the PR as a draft; mark it ready only when the inner loop is done.
3. Babysit CI and reviews to green on the latest commit; answer findings and re-push.
4. Merge only when the dispatch authority permits it.

When stopping early, state the completed step, PR URL/state, and exact next turn. A DONE signal is not a receipt.

Run the loop in this order:

1. Confirm expected branch/worktree and sanitize repository state. Give every checkout-sensitive command an explicit working directory or `git -C`; a prior Codex execution call's `cd` does not carry over. If a read used the wrong checkout, invalidate it and repeat the affected reads in the intended checkout.
2. Implement under repository law and run the relevant tests. Before opening a PR that adds or changes a private repository workflow, run `node <golems>/scripts/ci/actions-minutes-lint.mjs <repo>`; unknown visibility is treated as private. Follow `standards/private-repo-ci.md` (timeouts, cancellation, draft/path guards and daily estimates).
3. Invoke `/never-fabricate`. Per-PR visual proof is required below; builder self-QA and real-client runs remain at the feature-batch gate. A PR touching UI files names both design skills, `frontend-design:frontend-design` and `emil-design-eng`, in a `## Design skills` section saying where each shaped a choice ([template](references/pr-creation.md#design-skills-template)); golems CI and `merge-preflight` refuse it otherwise.
4. Run the bounded local CodeRabbit pre-commit pass when available, then commit with the ratified identity trailer.
5. Push and open the PR as a **draft** (`gh pr create --draft`) with a [plain-words title](references/pr-creation.md#pr-title), a signed body and exactly one
   `size:*` label (`scripts/ci/pr-size-labels.sh suggest` before opening, `compute` after). In T3, immediately link every created/taken-over/pushed PR and every
   stack layer; linking does not arm a watch. The lead-routed other-vendor inner review runs on the
   draft, and CI runs locally (the repo's pre-push hooks and suites), so review bots stay quiet.
   When the inner reviewer APPROVEs and the local checks pass, run `gh pr ready <N>`. That flip
   starts the bots, once (Etan, 2026-11-01).
6. After the flip, apply the target repo's bot policy (never request a bot review by hand when the flip already triggered one), invoke allowed PR reviewers, and wait for evidence per the [waiting policy](references/review-loop.md#waiting-policy-no-polling-turns): T3 parent watch and its receipt first; bounded reads for a decision, one cheap watcher only outside T3, never a polling turn.
7. Every finding is labelled **BLOCKING** (correctness, security, data loss, a broken contract, a missing required proof) or **NON-BLOCKING** (everything else). Fix only BLOCKING findings and row NON-BLOCKING ones as follow-ups; reply to every CRITICAL/MAJOR/HIGH finding, push, and request re-review. A round with zero BLOCKING findings is an APPROVE, and NON-BLOCKING findings never open another round ([classify](references/review-loop.md#classify-each-review-comment)). **Every real bug you fix also gets a guard that stops its class coming back:** a lint rule, a ratchet row (repos with a ratchet table), a fail-first test on the real code (fails on base, passes on the branch), or, when the bug is about the order of events, a fail-first race test or a TLA+ property, chosen by the order-of-events row of [Pick the proof](#pick-the-proof). Name the guard in the PR body next to the Loop-record defect count. Skip it only for a concrete technical reason that none of these can catch this bug class; effort or time never counts. A defect belonging to this PR's tryable behaviour gets its fix and guard in this PR, even when found outside the changed lines. An unrelated defect gets a new PR with its fix and guard (canon #9), and the 2-review-round cap still holds (owner decision, 2026-11-02).
8. No Cursor in the fleet. Never dispatch the Cursor diff pass or request Bugbot, at any PR size.
9. Confirm required checks and the routed review are green on `headRefOid`, then hand off unmerged or merge under the lane's authority. Investigate already-posted findings under the normal finding rules.
10. After an authorized merge, verify the remote merge/content, fast-forward the root checkout ([Update Tracking](references/merge-and-verification.md#after-merge-update-tracking-mandatory)), and update tracking. For each resolved issue, run `gh issue view N --json state` (add `--repo owner/repo` for cross-repo issues); if still open, close it with a comment linking the merged PR. That holds for a change with nothing to release or install (docs-only, CI-only, a repo with no install), which is done at merge. For a change that ships in a released or installed artifact, comment instead that its PR merged and name the delivery receipt still owed, and close the issue once the batch receipt proves delivery ([merged and done](references/merge-and-verification.md#feature-batch-gate)). Then release/install/live-probe at the feature-batch gate, the deploy hop routed to `deploy-local-prod`. Before allocating, handing off, settling or retiring a workspace, read and follow the [workspace lifecycle contract](https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/_shared/lifecycle/CONTRACT.md) (`golems: skills/golem-powers/_shared/lifecycle/CONTRACT.md`); record REMOVED, RETAINED or acknowledged TRANSFERRED. End the merge comment or DONE report with the [CLEANUP RECEIPT](references/merge-and-verification.md#cleanup-receipt).

Every wait names its success, failure and time bound, and every wait and PR-watch wake follows the [waiting policy](references/review-loop.md#waiting-policy-no-polling-turns).

## Merge Cadence (risk-sized)

The risk-sized rulings (Etan 2026-10-18, via orc collab), with the bot clarification below:

> **Merging:** small PRs merge right away on fast CI + 1 review. Heavy or e2e tests run per FEATURE BATCH (a full plan or feature change tested together), not per PR and not as a pre-merge gate.

> XS/S: 1 reviewer, 1 round.

> Full panel only for L, data or security paths, and that panel = [composition: `/agent-routing` § Routing rules (SSOT)].

**Bot clarification (2026-11-04):** Review bots (CodeRabbit/Codex) run only AFTER the inner loop, and they're advisory. Answer an already-posted bot finding like any finding; never await a bot or rate-limit recovery.

> Give each test/build its own ports and temp folders so they run in parallel.

| PR | Merge when (everything at `headRefOid`) |
|---|---|
| XS/S | Fast CI green + one clean review round from the routed reviewer → merge promptly |
| M | Same, up to 2 rounds; round 2 only for BLOCKING findings |
| L, data or security paths | Full panel, same round cap |

Who reviews, how many, and the panel: `/agent-routing` § Routing rules (SSOT), which wins on conflict. Every size keeps the Hard Gates below: never zero reviews, exact-head green, no unreplied CRITICAL/MAJOR/HIGH finding, never a draft.

- Preflight names non-required failures, including security checks, in `READY-WITH-NOTE`. With no required checks configured, any failure blocks.
- **Fast CI** is the repo's required PR checks. Any heavy/e2e suite configured as a required check remains a per-PR gate. Other heavy/e2e suites, daemon real-client runs, visual self-QA and the release gate run at the [feature-batch gate](references/merge-and-verification.md#feature-batch-gate): before the batch is released, installed or declared done. A PR that alone ships to users is a single-PR batch and runs that gate itself.
- **Bots** run after the inner loop and are advisory. No Cursor or Bugbot; never dispatch or request them. Answer already-posted findings; a real finding after merge gets fixed in a NEW PR (canon #9).
- **Parallel-safe:** tests and builds take their own ports and temp dirs per run; no global one-at-a-time locks.
- **Merge queue:** two or more approved PRs on one strict up-to-date base get one exclusive driver (default: their owning lead; across leads, they agree one driver or orc names it). Post the order and each merge in the shared merge-turns log the lead names.
- **Queue updates:** only the driver updates or merges these PRs, one branch at a time. Require a clean merge of master, with no conflict resolution or other commits; otherwise return it to its reviewer. Merge only at that updated head with required checks green, then take the next; never use the admin exception for this queue.
- **Guarded queue merges:** overlap the next PR's Mac table with the previous merge's live receipt using a lease PR that stays unchanged during the receipt; follow the [queue receipt mechanics](references/merge-and-verification.md#merge-queue-receipts).

## Pick the proof

Before opening the PR, name the change kind and put its proof in the body. The proof that counts **could have failed on the old behaviour**: show the old state failing, not only the new one passing. A PR that touches two kinds owes both proofs. Unit tests count when they are that fail-first check; no test file is required per edit. Mock-green is not live-green.

| Change kind | Proof | Done when the body has |
|---|---|---|
| Prompt or instruction: skill text, CLAUDE.md/AGENTS.md rows, injected agent copy, tool descriptions | An eval table: the PR's text vs main's text on the same cases, run on the real agent ([/skill-creator](../skill-creator/SKILL.md) Core Loop, RED → GREEN). Include the cases meant to change, false triggers and an unchanged control. The eval runs bill an API key through the skill-creator cell, never the login ([Eval Auth](../skill-creator/SKILL.md#eval-auth--api-keys-never-a-login)). A sha256 byte pin, a token count, green unit tests or a reviewer approving the wording prove nothing about agent behaviour. | Pass counts per arm, n, model and cost; or `Proof: unmeasured: <reason>` |
| UI, static (layout, spacing, colour, copy, breakpoints) | Before/after screenshots per [Visual proof](#visual-proof), at desktop and 390 px plus the states the change is about (the breakpoint boundary, light/dark) | The visual-proof template filled with attached artifacts |
| UI, motion or timing (a one-frame flicker, a jump, a transition, scroll position) | A before/after recording plus a measurement per frame or step: frames showing the glitch, position or brightness per frame, or a real-browser test asserting the invariant (for example, the heading's offset stays put). Static screenshots cannot show a one-frame bug. | The recording in the GIF field and the measured numbers before and after |
| Audio or timing the user hears | Live verification in a real client: play it and write what was heard and when | The observed result; "not verified live" is a caveat, never a pass |
| Regression (a bug that came back, or could) | In a repo with a ratchet table (golems, skill-creator): a ratchet row through the real CLI, FAIL at the bug SHA and PASS at the fix SHA (`unit` rows never count). Elsewhere: a fail-first test on the real code with a real fixture, not a mock | The base failure output and the branch pass, or the row's FAIL/PASS SHAs |
| Order of events (races, interleavings, retries, rollback) | In-process race over a few states: a fail-first race test that forces the interleaving with a latch, gate or injected delay (no sleep-and-hope). A multi-phase procedure or protocol with concurrent actors and crash or rollback points, too many states to cover by test: a TLA+/TLC spec whose bug configs violate and fixed configs pass | Base failure and branch pass, or the TLC run with each config's expected result |
| Daemon, socket, MCP or protocol | A real client session on the real binary at the feature-batch gate; unit tests, `socat` and `curl` are insufficient. After a transport update, exercise both a previously connected client and a fresh client through the installed transport; report disconnected seats or zero attached clients before a live claim | The real-client transcripts, including continuity and fresh connection |
| CI workflow or hosted tooling | One real run on the hosted service beyond unit tests. Trigger/path-filter edits cover a normal PR, an allowed stacked base and an excluded-path control at the pinned head. For discovery edits, map suite files to their executing command/job and exclusions; demonstrate a new intended suite is discovered and a documentation example excluded | Run links and coverage; an unstarted required workflow or skipped real step is `NOT_RUN`, never a pass; declared exclusions are non-applicability |
| No behaviour change (docs, comments, typo, pure rename) | The repo's fast checks; nothing more | `Proof: none needed (no behaviour change)` |

### Proof validity

Apply only the rows relevant to the claimed behaviour:

- **Isolation before execution:** bind every archive, socket, journal and audio endpoint/data root to an owned
  synthetic test instance and verify those bindings before tests. Never touch the resident service or kill an
  existing listener to discover isolation failure. Expand setup/type-generation script chains before calling
  them read-only; resets, seeds or writes need the target repo's exclusive-window and data-preservation rules;
  if it defines none, stop and ask the lead.
- **Setup and attribution:** before a fresh worktree's full suite, check only required interpreter features,
  runner/platform dependencies, service readiness and socket-path length. Record `SETUP_FAILED` separately;
  repair setup once before repeating the suite. This preflight never installs a model, wakes a resident app or
  runs another suite. Suspected environmental/pre-existing failures need the same focused command at base and
  candidate with matched interpreter, dependencies and host conditions; distinguish baseline failure,
  candidate regression and blocked-before-evaluation.
- **Pin what ran:** derive base/candidate SHAs, loaded source path/revision, final check revision, exact
  arguments and input hashes from the proof checkout at runtime. Include executed-case count and the
  discriminating assertion. Source shadowing, a checkout/input change or a candidate label differing from
  executed source invalidates the receipt; name the invalid field. If a selector, fixture, dispatcher or
  helper changes after RED, rerun the final check revision on both bug source and candidate; the earlier
  receipt is superseded.
- **Nonempty comparisons:** parity receipts name expected/exercised case counts, behavioural categories and
  every skip, with a nonempty collection control. Zero comparisons, all abstentions, an empty identity parser
  or a skipped-only run is `INCONCLUSIVE`. Preserve targeted fix-removed controls and record
  surviving/unexecuted mutants. A semantic acceptance must fail controls omitting each required output field.
  When rewriting or relaxing an assertion, cite the changed accepted requirement, account for
  retained/replaced/retired protection and run a defect variant against its replacement; lowering a bound or
  deleting a check cannot alone close the regression.
- **Numeric and load acceptance:** keep baseline, target and observed values separate, with units, sample
  count, workload identity and every individual failure/retry. Changed limits or datasets get a new
  comparison. Load/race claims include base/candidate failure counts over repetitions, load workers and a
  negative control exercising the original ordering hazard, not a nearby helper. Latency tables retain
  individual timings, central/tail metrics, quantile estimator, warm/cold state and per-case regressions on
  the same real turns; first-sound and body-completion endpoints stay separate. A better median with worse p90
  is adjudicated against the declared tail budget. Results support only the measured workload/sample; changed
  final code needs a rerun or evidence the changed files cannot affect that path. Timeout changes derive from
  measured samples, platform slowdown, cleanup grace and rounding; they never relax the product latency target
  and are revalidated for a changed workload/platform.
- **Private fixtures:** public CI uses synthetic records only; an explicitly required private-data run fails
  if its manifest/files are absent. A skip cannot count as passed real-data proof.
- **Unavailable or substituted proof:** before declaring acceptance untestable, inspect existing fixture,
  headless and public-call seams and attempt the smallest discriminating case; record the failed seam. Do not
  add a production abstraction solely for a preferred test shape. A substitute names the unmet original
  criterion, authorized scope amendment and narrower behaviour established. Offscreen output cannot prove
  installed interaction; a denied guard action remains denied.

## Visual proof

Etan, 2026-10-28, via orc/PHX: "the cloud reviewers get actual proof of changes when codexes are done so they can approve it on actual proof and not just hope that the code is correct ... spacing ... GIFs for each animation and stuff in PRs for verification."

Every visual PR requires before/after screenshots at desktop AND 390 px width,
one GIF per animation/interaction, and e2e screenshot diffs before merge.
Record actual viewport and image dimensions and inspect for nonblank captures;
DOM presence or a requested phone width cannot validate a blank/wrong-size image.
For a new screen or sign-in transition, exercise the normal entry path as well as
any direct URL, including applicable empty-data/signed-out states and the resulting
signed-in state. A direct URL alone proves reachability only when that is the
explicit product contract. Menu/state-machine proof drives each documented event
through the actual app binding; an unexecuted code trace remains `UNVERIFIED`.
Before native e2e, identify the run's owned app bundle/process and use an isolated
artifact. Stop if it targets a protected resident daily-driver or another lane's
process, unless the mission explicitly authorizes that restart.
**When you're done, close the browser you opened** (Etan, 2026-11-01: no background reaper; the skill closes it). Close your own tabs and quit any browser you started: agent browser → `page.close()` then `agent-browser release <lease>`; a headless or Playwright browser → `browser.close()`; T3 preview → `t3_preview_close`; a cmux browser pane → `close_surface`; a temporary browser profile → quit that instance. Never leave a window open on Etan's screen.
Use the [PR-body template](references/pr-creation.md#visual-proof-template).
Links must be reviewable GitHub attachments or committed files; ignored paths
alone are insufficient. Reviewers inspect and cite the artifacts; a review that
cites only code is INVALID and does not count as a round. Builder-driven real
running-session self-QA remains required at the feature-batch gate.
Routing: see `/agent-routing` § Routing rules (SSOT).

Enforcement: `visual` label OR changed paths in `scripts/visual-proof-globs.json`
triggers `scripts/visual-proof-check.mjs`. No skip label or env bypass exists.
Other repos wire the same validator in one line: `PR_BODY="$PR_BODY" PR_LABELS="$PR_LABELS" PR_CHANGED_FILES="$PR_CHANGED_FILES" node <pr-loop>/scripts/visual-proof-check.mjs` (labels are a JSON string array; files newline/NUL separated; adapt the committed glob list to the repo's surfaces).
Rollout to other repos is a follow-up; this change wires golems only.

## Hard Gates

- A PR that adds or changes a Codex hook definition needs the owner's `/hooks` approval in plain `codex` on each Mac after install; an agent never approves a hook. Ask the owner first and merge only while the owner is there; merge-preflight refuses it until `--codex-hooks-owner-present`.

- Never run `vercel deploy`/`vercel --prod`/`npx vercel`; Vercel deploys follow golems [standards/vercel-deploys.md](../../../standards/vercel-deploys.md) — only the deploy agent deploys, after `node scripts/vercel-budget.mjs` passes.

- **Local Docker / CI (Etan, 2026-10-27):** "don't replay GitHub CI with local Docker by default; push and let GitHub run it. CI running locally first may just make sense if it's faster iterations."
  A local Docker run must go through the golems repo's `scripts/docker/container-teardown.mjs` so containers are torn down (usage: the golems repo's `scripts/docker/README.md`).

- **One-way doors only:** "Nothing waits on Etan except true one-way doors: deleting data/creds/accounts, money, messaging people. Tags, releases, installs, deploys, upgrades ship without asking." (Etan 2026-10-19, via orc) A lead never stops for Etan before a tag, release, install, deploy or upgrade: it ships. Remote branch deletes and force pushes still need the `human-confirm-gate` token, because they delete data; that is a one-way door, so the two rules agree.
- **Leads never do ops themselves** (Etan 2026-10-19, via orc): the deploy hop goes to the `deploy-local-prod` sub-agent and mechanical checks and waits go to the mechanical tier outside native T3 PR waiting; the lead routes them and verifies the artifact. Tiers and quote: `/agent-routing` § Lead Topology #7.
- **Root checkout current:** "Leads keep the root checkout ff-only current after each merge." (Etan 2026-10-19, via orc) Why: root brainlayer sat 1,017 commits behind and its lead read stale instructions (bl-lead collab, 2026-10-19 21:06 IDT). Steps: [Update Tracking](references/merge-and-verification.md#after-merge-update-tracking-mandatory).
- Missing Loop-record = not ready. Use the PR-body template; a same-vendor review states its reason.

- Never merge with zero reviews. Waiting 15 minutes does not waive the review gate; merge only after at least one review and the required review conditions pass.
- Draft first, ready once: the inner loop runs on a draft and the PR flips to ready only after the
  inner reviewer APPROVEs and local checks pass. Bots are configured to skip drafts; a bot that still
  reviews drafts is a config bug to report to ci-hygiene, not a reason to skip the draft.
  Draft handling depends on effective bot settings, so check [Bots after the flip](#bots-after-the-flip)
  before relying on it. Never merge a draft.
- Avoid a duplicate manual bot request when an eligible current-head automatic review already exists;
  request only missing/stale evidence under the permitted bot policy.
- A green run on an older SHA is not green. Verify the PR head matches the latest pushed commit.
- Never merge with an unreplied CRITICAL, MAJOR, or HIGH finding.
- One clean review at headRefOid with required checks green may merge; round 2 only for BLOCKING findings; no round 3 (canon #9): after round 2 the lead verifies the final fixes, or the unfinished behaviour is parked.
- For merge-authorized endpoints, after a clean other-vendor review at `headRefOid`, run `~/.golems/current/scripts/merge-preflight <owner/repo> <N> --head <headRefOid>`. Every required check in the base branch's ruleset `required_status_checks` must be reported with the latest run from every surviving source at that exact head completed with SUCCESS. SKIPPED, NEUTRAL, queued, pending, cancelled and never-reported required checks are NOT passed. A UI PR without its `## Design skills` section is NOT READY too. After `gh pr ready`, wait for the ready-triggered suites; never merge immediately on the draft's skipped runs. Use the parent-owned watch for pending runs, then rerun preflight. Default merge: `gh pr merge <N> --merge --match-head-commit <headRefOid you saw green>`; omit `--delete-branch`. `--admin` is allowed only to skip the up-to-date rule (not for a merge queue; see Merge Cadence), after every required check is reported and green at that exact head; the merge receipt in the DONE report must include the preflight OK lines for those checks and the `ADMIN-ELIGIBLE: BEHIND only` line. It cannot bypass another protection or a missing check. Never ask Etan to approve or merge a PR; only true one-way doors wait for him. Workers follow their brief's merge authority.
- On EtanHey repos, bot verdicts are comments, not formal self-reviews.
- Repo bot policy tightens the fleet default panel. No Cursor or Bugbot in the fleet; never request them. Investigate actual posted findings under the normal finding rules.
- **Never write that a review happened unless it exists** (Etan, 2026-11-10, via orc: a PR sat two days with a note saying a bot had reviewed it; the bot had skipped the draft). Before a PR body or comment says a bot or a reviewer reviewed, find that review or comment on the PR at the current head (`gh pr view <N> --json reviews,comments`). If it is not there, write what is true: `requested, no review yet`, or `unavailable (<reason>)`.
- `--body` on `gh pr merge` sets the MERGE COMMIT message, **not** the PR description.
- "git log is where you look when you already know something is wrong; the PR page is where you look to find out." Put actionable receipts in the PR body before merge.
- PR-referenced artifacts must be committed or quoted inline; gitignored `docs.local/` paths alone are not reviewable.
- R-010 keeps merge commits as the default until the commit-traceability condition is discharged in the canonical registry.
- Daemon/socket/MCP/protocol changes require a real client session at the feature-batch gate; unit tests, `socat`, and `curl` are insufficient. A live repo hook that enforces it per merge is never bypassed.
- Human-visible changes require builder-driven visual QA in a real running state at the feature-batch gate, or an explicit not-performed caveat.
- Heavy/e2e suites, real-client runs, builder visual self-QA and the release gate remain batch gates, except for a single-PR batch. Required visual proof artifacts and their e2e screenshot diffs are per-PR pre-merge stops.
- Before a done/deployed/green claim, run the applicable false-green/deploy/QA gates and make the required live probe.
- Never place real client data in public PR text, fixtures, comments, or commit messages.
- Never delete a stacked PR's base branch before its children are retargeted and mergeable.
- Never merge or clean up from the linked worktree holding the active session.

## Bots after the flip

ci-hygiene owns the bot config. This is what each bot does once a draft is marked ready
(2026-11-01). Where it says unverified, the first draft→ready PRs will settle it. Marking ready also
starts the heavy CI suites, which skip drafts in golems.

| Bot | After `gh pr ready` | What you do |
|---|---|---|
| CodeRabbit | Skips drafts; marking ready triggers its one review (vendor docs, verified 2026-11-01; ~8–9 min in our repos). On only in core repos (brainlayer, voicelayer), with no re-review per push. | Don't request it by hand after ready. Other repos: request `@coderabbitai review` only for a core-risk change. |
| Codex | Draft behavior unverified. | If it hasn't reviewed ~10 min after ready, comment `@codex review` once. |
| Copilot | Reviews only on request; automatic review is not enabled. | Don't request it. |
| Macroscope | Marking ready triggers a correctness check by design; set to manual-only, which should stop it (unverified). | Request it only for a core-risk PR. |
| Qodo, Greptile | Don't run automatically. | Request one only for a core-risk PR, per the repo's bot policy. |
| DeepSource, CodeQL | CI-style checks on every push. | Nothing. |

The 10-minute fallbacks above apply only while the PR is still blocked on something else anyway.
Never hold a merge for a bot: follow [Merge Cadence](#merge-cadence-risk-sized), and record an unavailable
bot only if it was requested or posted a usage notice. Retired bots are never requested. A bot that reviews a draft anyway is a config
bug: tell ci-hygiene.

## Decision Table

| Situation | Action |
|---|---|
| Full stop selected (including a third-party upstream base) | Follow [full-stop rules](references/full-stop.md); no merge/auto-merge/queue/default-branch push, including on watch wakes |
| Full-stop proof, checks and review pass at the final head | Hand off READY UNMERGED; keep it ready, never merge or convert the terminal handoff to a held draft |
| Brief says lead owns merge | Worker stops at reviewed PR handoff; lead verifies latest head before merge |
| Brief grants this seat merge authority | Complete review loop, merge with the required method, then verify and clean up |
| PR is draft | Inner loop in progress: finish it, then `gh pr ready <N>`. Visibly held: follow the [waiting policy](references/review-loop.md#waiting-policy-no-polling-turns). Never merge a draft |
| Review conflicts with design | Read the cited design and investigate; dismiss only with explicit evidence |
| XS/S PR, fast CI green at head, one clean routed review | Merge now (seat with merge authority); no wait for bots or heavy gates |
| PR touches daemon/socket/MCP/protocol | Merge on the size cadence; queue the real-client run for the feature-batch gate (run it now for a single-PR batch) |
| PR changes a visible surface | Require per-PR visual proof before merge; queue builder visual self-QA for the feature-batch gate (run it now for a single-PR batch) |
| Requested bot unavailable, or real usage notice posted | Never wait. Record the actual limitation and merge only on the required checks and routed review. Cursor and Bugbot are retired. |
| Release gate says `MERGED_UNRELEASED` mid-batch | Expected; keep merging the batch |
| PR merged; release + install pending; Etan away | Ship: tag, release, install now; route the hop to `deploy-local-prod` and verify its artifact. Never ask Etan |
| Remote branch delete or force push | `human-confirm-gate` token required (one-way door: deletes data) |
| Lead must deploy and probe a Mac | Dispatch `deploy-local-prod`; checks and waits go to the mechanical tier, not the lead |
| You just merged #N | Fast-forward the root checkout (`merge --ff-only`); report if it fails; re-read AGENTS.md/CLAUDE.md if they changed |
| You just merged a guarded golems PR (`guarded-paths.sh "<merge>^1" "<merge>"` exit 0) | After the root fast-forward, dispatch `scripts/ratchet/post-merge-live.sh --merged-pr N --lease-pr <your open PR>` to `deploy-local-prod` and verify its receipt URL and freshness PASS; exit 2 is a stop ([Update Tracking](references/merge-and-verification.md#after-merge-update-tracking-mandatory) step 1b) |
| Last PR of the batch merged | Run the feature-batch gate (heavy/e2e, real-client, visual QA, release gate to `CLEAN`) before any done claim |
| `BLOCKED` while `gh pr checks` is all green | Diagnose the exact required-check and protection state at the same head; see [BLOCKED with every check green](references/merge-and-verification.md#blocked-with-every-check-green). A missing required approval stays blocked until an eligible reviewer supplies it; only a verified settings error needs an authorized settings correction and verification. Admin may skip only the up-to-date rule after exact-head required checks and independent review pass, under [Merge Authority](references/pr-creation.md#merge-authority) |
| Linked-worktree merge cleanup fails | Verify whether the remote merge already succeeded before any retry |
| PR is stacked | Preserve the base branch until children are retargeted |
| Work stops before endpoint | Report stop-state and next turn; do not say done |

## Read the Relevant Reference

- Starting, stopping, or working under a lead? Read [references/dispatch-and-handoffs.md](references/dispatch-and-handoffs.md).
- Preparing commits, opening the PR, or sizing it? Read [references/pr-creation.md](references/pr-creation.md).
- Invoking reviewers, receiving feedback, or re-reviewing? Read [references/review-loop.md](references/review-loop.md).
- Merging, releasing, verifying, or cleaning up? Read [references/merge-and-verification.md](references/merge-and-verification.md).
- Deciding merge authority, method, or R-010 status? Read [Merge Authority](references/pr-creation.md#merge-authority).
- Writing any GitHub body/comment/review or commit trailer? Read [references/github-identity.md](references/github-identity.md).
- Need harness-specific commands or live-model provenance? Read the matching file under [adapters/](adapters/).

## Cross-Skill Routing

- `/agent-routing` § Routing rules (SSOT) owns the inner-loop reviewer and implementation routing.
- A PR opened by a worker on the other Mac (remote PR watch, settle): [agent-routing/references/cross-machine.md](../agent-routing/references/cross-machine.md) § 2 and § 4.
- `/coderabbit` owns receiving-side review technique; this skill owns advancement through the PR loop.
- `/never-fabricate` owns verification receipts and claim discipline.
- `/deploy-verify` owns post-merge deployed/live proof.
- Which proof each change kind owes: [Pick the proof](#pick-the-proof). Prove it the cheapest real way; mock-green is not live-green.
- `/false-green-gate` and `/qa-verdict-gate` flag their respective stop conditions (advisory).
