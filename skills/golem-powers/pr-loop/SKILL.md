---
name: pr-loop
description: "Invoke before any git/gh or agent dispatch: open a PR, merge, ship, CI, full-stop/READY UNMERGED. Signs: 🤖 model + harness line, Co-Authored-By."
---

# PR Loop

> Canon #2 owns branch → commit → push → PR → review → merge, and the rule that DONE needs a PR URL. This skill owns the steps, the gates and where each role stops. Who builds or reviews, and on which model, lives only in `/agent-routing`.

## Kickoff contract

- **Claude seats:** invoke `/pr-loop` with the Skill tool before the first PR action of a lane: opening, updating, merging or shipping a PR, or fixing red CI. Make it the first tool call, before any git/gh/grep look around.
- **Codex seats:** read this SKILL.md (a file read) before that action; Codex has no Skill tool.
- For a PR worker, follow the [large-plan kickoff brief](../large-plan/SKILL.md#kickoff-contract).
- Standing ask: "Once its PRs land, invoke the updated skills at the start of each plan, dispatch or PR action." (Etan 2026-10-18, via orc collab)

## Ownership

| You are | You stop when |
|---|---|
| Lead, or a worker whose brief grants merge | The reviewed PR is merged at a green latest head and verified, the root checkout is fast-forwarded and the workspace is closed. The lead then releases and installs at the [feature-batch gate](references/merge-and-verification.md#feature-batch-gate). |
| Worker whose lead merges | The PR is ready, review findings are answered and the lead has the URL. A worker must hand the reviewed PR to its lead unmerged. |
| Anyone under [full stop](#full-stop-endpoint) | The PR is READY UNMERGED. |

The lead routes the inner reviewer (`/agent-routing` § Implementation and review); a worker never starts one. What may go to Codex, gathers and script runs included: `/agent-routing` § Codex seats.

Stopping early? State the step you finished, the PR URL and state, and the exact next turn. Do not say done.

## Full stop endpoint

Select **full stop** for a PR-workflow "full stop" command, an explicit no-merge request, or a third-party upstream base (for example pingdotgg/t3code; check the live PR base, not the fork). Emphasis, quotes and questions about the phrase do not select it, and read-only inspection starts no PR work.

It overrides every ship and merge rule here, for every role, through handoffs and watch wakes, until the user changes it. Never merge, enable auto-merge, enqueue, push the default branch or delegate those. Everything else stays: proof, draft first, routed review, latest-head checks.

Before work and before each push, check auto-merge and queue state. Disarm only what this account armed, or a setting we control on our own PR; anything else is **BLOCKED** before a push that would merge.

Finish as **READY UNMERGED**, **WAITING FOR MAINTAINER APPROVAL** (only a verified upstream human approval is left) or **BLOCKED**. Keep the finished PR ready, never back in draft. Read the [full-stop rules](references/full-stop.md) before you start.

## Required Sequence

Fix, open the draft, babysit to green and merge are separate turns.

1. **Checkout.** Confirm the branch and worktree and a clean state. Give every checkout-sensitive command its own working directory or `git -C`; an earlier `cd` may not carry over. If you read from the wrong checkout, read again from the right one.
2. **Build.** Follow repo law and run the relevant tests. Name the change kind and make [its proof](#pick-the-proof). Before a PR that adds or changes a workflow in a private repo (unknown visibility counts as private), run `node <golems>/scripts/ci/actions-minutes-lint.mjs <repo>` and follow `standards/private-repo-ci.md`.
3. **Check claims.** Invoke `/never-fabricate`. A PR touching UI files also needs a `## Design skills` section naming `frontend-design:frontend-design` and `emil-design-eng` ([template](references/pr-creation.md#design-skills-template)), and [visual proof](#visual-proof).
4. **Commit.** Run the bounded local CodeRabbit pass when available, then commit with the [identity trailer](references/github-identity.md#commit-trailer).
5. **Push and open a draft** (`gh pr create --draft`): a [plain-words title](references/pr-creation.md#pr-title), a signed body with the proof and one Loop-record line, and exactly one `size:*` label (`scripts/ci/pr-size-labels.sh suggest` before opening, `compute` after). In T3, link every PR you create, take over or push, and every stack layer, right away; linking does not arm a watch.
6. **Inner loop, on the draft.** The lead-routed other-vendor review runs while CI runs locally (pre-push hooks and suites), so bots stay quiet. When the inner reviewer APPROVEs (after a round 2 CHANGES: when the lead has checked the final fixes and posted `LEAD-CHECK`) and local checks pass, run `gh pr ready <N>`. That flip starts the bots and the draft-skipped suites, once.
7. **Findings.** Label each one **BLOCKING** (correctness, security, data loss, a broken contract, a missing required proof) or **NON-BLOCKING** (everything else).
   - Fix BLOCKING findings, push and request re-review. List NON-BLOCKING ones as follow-ups; they never open another round, and a round with none BLOCKING is an APPROVE.
   - Reply to every CRITICAL, MAJOR or HIGH finding: fixed, or why not. Investigate before you dismiss one, even as "by design" ([how](references/review-loop.md#investigate-before-dismissing-critical)).
   - **Every real bug you fix gets a guard against its class:** a lint rule, a ratchet row (repos with a ratchet table) or a fail-first test on the real code; for an order-of-events bug, a fail-first race test or a TLA+ property. Name it in the PR body beside the Loop-record defect count; golems fix PRs also fill its [Defect class](references/pr-creation.md#defect-class-template). Leave it out only for a concrete technical reason that none of these kinds can catch this bug class. One kind failing means try the next; effort or time never counts.
   - A defect in this PR's own behaviour is fixed here, even outside the changed lines. An unrelated one, or one found after merge, is fixed in a NEW PR (canon #9).
8. **Wait** by the [waiting policy](references/review-loop.md#waiting-policy-no-polling-turns), on every wait and every wake: name the success, the failure and a time bound. In T3 the parent lead arms the PR watch, checks its receipt and ends its turn; workers never watch. When a decision needs the state now, make one bounded read. Outside T3, use one cheap watcher, never a polling turn.
9. **Merge or hand off** by [Hard Gates](#hard-gates), as your brief permits.
10. **After the merge:**
    - Verify the remote merge and content, then fast-forward the root checkout and update trackers ([Update Tracking](references/merge-and-verification.md#after-merge-update-tracking-mandatory)). If the fast-forward fails, report it and leave the root as it is; never force it.
    - Issues: a change with nothing to release or install is done at merge, so close its issue if still open. For a change that ships in an artifact, comment that the PR merged and which delivery receipt is owed; close the issue when the batch receipt proves delivery ([merged and done](references/merge-and-verification.md#feature-batch-gate)).
    - Before allocating, handing off, settling or retiring a workspace, follow the [workspace lifecycle contract](https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/_shared/lifecycle/CONTRACT.md) (`golems: skills/golem-powers/_shared/lifecycle/CONTRACT.md`) and record REMOVED, RETAINED or acknowledged TRANSFERRED.
    - End the merge comment or DONE report with the [CLEANUP RECEIPT](references/merge-and-verification.md#cleanup-receipt).

## Merge Cadence (risk-sized)

**Merging:** small PRs merge right away on fast CI + 1 review. Heavy or e2e tests run per FEATURE BATCH (a full plan or feature change tested together), not per PR and not as a pre-merge gate. XS/S: 1 reviewer, 1 round.

| PR | Merge when (checks green at `headRefOid`, review [covering it](#hard-gates)) |
|---|---|
| XS/S | Fast CI green and one clean round from the routed reviewer: merge now |
| M | The same; round 2 only for BLOCKING findings |
| L, data or security paths | Full panel (`/agent-routing` § Review sizing), same round cap |

- **Fast CI** is the repo's required PR checks. A heavy suite configured as a required check still gates each PR.
- **The feature batch** carries the rest: other heavy/e2e suites, real-client runs, builder visual self-QA, release and install. Run its [gate](references/merge-and-verification.md#feature-batch-gate) after the batch's last merge, before any release, install or done claim. A PR that alone ships to users is its own batch.
- `scripts/ci/release-gate.mjs <repo>` runs at that gate, not per PR. `MERGED_UNRELEASED` mid-batch is expected, not a stop: keep merging. At the end, anything but `CLEAN` is a stop.
- **Two or more approved PRs on one strict up-to-date base** need one driver and a set order: read [Merge queue](references/merge-and-verification.md#merge-queue-receipts) before merging any of them.
- Give each test/build its own ports and temp folders so they run in parallel. That means own ports and temp dirs per run, and no global one-at-a-time locks.

## Pick the proof

Before opening the PR, name the change kind and put its proof in the body. Proof counts only if it **could have failed on the old behaviour**: show the old state failing, not only the new one passing. Two kinds owe both proofs. A unit test counts when it is that fail-first check; no test file is required per edit. Mock-green is not live-green.

| Change kind | Proof | Done when the body has |
|---|---|---|
| Prompt or instruction: skill text, CLAUDE.md/AGENTS.md rows, injected agent copy, tool descriptions | An eval table: this text against main's on the same cases, run on the real agent ([/skill-creator](../skill-creator/SKILL.md) Core Loop), with the cases meant to change, false triggers and an unchanged control. Runs bill an API key, never the login ([Eval Auth](../skill-creator/SKILL.md#eval-auth--api-keys-never-a-login)). Byte pins, token counts, unit tests and an approved wording prove nothing about behaviour. | Pass counts per arm, n, model and cost; or `Proof: unmeasured: <reason>` |
| UI, static (layout, spacing, colour, copy, breakpoints) | Before/after screenshots per [Visual proof](#visual-proof), plus the states the change is about (breakpoint edge, light/dark) | The filled visual-proof template |
| UI, motion or timing (flicker, jump, transition, scroll position) | A before/after recording plus a measurement per frame or step, or a real-browser test of the invariant. Screenshots cannot show a one-frame bug. | The recording in the GIF field and the numbers before and after |
| Audio or timing the user hears | Play it in a real client and write what was heard and when | The observed result; "not verified live" is a caveat, never a pass |
| Regression (a bug that came back, or could) | Repo with a ratchet table (golems, skill-creator): a ratchet row through the real CLI, FAIL at the bug SHA and PASS at the fix SHA; `unit` rows never count. Elsewhere: a fail-first test on the real code with a real fixture, not a mock | The base failure and the branch pass, or the row's two SHAs |
| Order of events (races, retries, rollback) | Few states, in one process: a fail-first race test that forces the interleaving with a latch, gate or injected delay, never a sleep. Concurrent actors with crash or rollback points, too many states to test: a TLA+/TLC spec whose bug configs violate and fixed configs pass | Base failure and branch pass, or each TLC config's expected result |
| Daemon, socket, MCP or protocol | A real client session on the real binary, at the feature-batch gate; unit tests, `socat` and `curl` are not enough. After a transport update, both an already connected and a fresh client. VoiceLayer owes its verify script before every merge ([Daemon gate](references/merge-and-verification.md#daemon-verification-gate)) | The real-client transcripts |
| CI workflow or hosted tooling | One real run on the hosted service. For trigger, path-filter or test-discovery edits, read [CI proof](references/proof-validity.md#ci-workflow-proof) | Run links; an unstarted required workflow or a skipped real step is `NOT_RUN`, never a pass |
| No behaviour change (docs, comments, typo, pure rename) | The repo's fast checks, nothing more | `Proof: none needed (no behaviour change)` |

**Every proof pins what ran** ([full list](references/proof-validity.md#pin-what-ran)): take base and head SHAs, the source that was loaded, exact arguments, input hashes and the executed-case count from the checkout that ran, and name the assertion that tells old from new. If the test, a selector, a fixture or a helper changes after the failing run, run both sides again; the earlier receipt no longer counts. Zero cases, or only skips, is `INCONCLUSIVE`.

**Before the run**, read the section that matches it:

- It touches a service, archive, socket, journal, audio endpoint or data root, or runs a setup, type-generation, reset or seed script: [isolation](references/proof-validity.md#isolation-before-execution).
- A fresh worktree's full suite, or a failure you think is the environment's or already on main: [setup and attribution](references/proof-validity.md#setup-and-attribution). "It fails on main too" needs the same command at base and head under the same conditions.
- A parity claim, or a rewritten or relaxed assertion: [comparisons](references/proof-validity.md#nonempty-comparisons).
- Load, race, latency or timeout changes: [numbers and load](references/proof-validity.md#numbers-and-load).
- Private data: [private fixtures](references/proof-validity.md#private-fixtures). Proof you cannot get: [substitutes](references/proof-validity.md#unavailable-or-substituted-proof). A transport update: [transport](references/proof-validity.md#transport-updates).

## Visual proof

Every visual PR carries, before merge: before/after screenshots at desktop and 390 px, one GIF per animation or interaction, and e2e screenshot diffs, as GitHub attachments or committed files. Use the [PR-body template and capture rules](references/pr-creation.md#visual-proof-template). Golems CI names each missing field and has no skip label.

Reviewers open and cite the artifacts; a review that cites only code is INVALID and does not count as a round. The visual reviewer's brief includes the [UI review checklist](references/ui-review-checklist.md); the review carries its table with all ten answered. Routing: see `/agent-routing` § Routing rules (SSOT).

**Close the browser you opened** when you are done: your tabs, and any browser, preview, pane or temporary profile you started ([how](references/pr-creation.md#visual-proof-template)).

## Hard Gates

**Before every merge**

- **Never merge with zero reviews.** Merge only after at least one review: the routed reviewer's verdict, covering the current head, or after its round 2 CHANGES the lead's `LEAD-CHECK` on that head. Waiting does not waive the review gate. Golems CI enforces this; on other repos check it yourself, because merge-preflight only prints a note there.
- One clean review covering `headRefOid`, with required checks green at that exact head, may merge; round 2 only for BLOCKING findings; no round 3 (canon #9): after round 2 the lead verifies the final fixes, or the unfinished behaviour is parked.
- Never merge a draft, or with an unreplied CRITICAL, MAJOR or HIGH finding.
- **Check the head before you trust it.** First compare the PR's live `headRefOid` with the last commit the worker pushed, or with the authorised update from master. If they differ, stop: the PR may be stale or still changing. Then check that the review covers that head: a verdict on it, or one on the commit before a clean merge of master (no conflict resolution, no other commits). Then pin that head in the next step.
- **Run `~/.golems/current/scripts/merge-preflight <owner/repo> <N> --head <headRefOid>`** and merge only on `MERGE-READY` or `READY-WITH-NOTE`, with `gh pr merge <N> --merge --match-head-commit <that head>`. Every required check must be SUCCESS at that exact head: a run on an older SHA, SKIPPED, NEUTRAL, pending, cancelled and missing are not passes. After `gh pr ready`, wait for the suites the flip starts, then run it again.
- `--admin` may skip only the up-to-date rule, and only after preflight printed `ADMIN-ELIGIBLE: BEHIND only`. The DONE report includes both the preflight OK lines for the required checks and that line. Never use it in a merge queue. Behind without that line? Update the branch.
- Omit `--delete-branch`. Keep a stacked PR's base branch until its children are retargeted and mergeable.
- Never merge or clean up from the linked worktree holding the active session. If local cleanup fails, check whether the remote merge already succeeded before any retry.
- `BLOCKED` while every check is green: read [BLOCKED with every check green](references/merge-and-verification.md#blocked-with-every-check-green). A missing required approval needs an eligible reviewer, never `--admin`.
- Missing Loop-record = not ready. A same-vendor review needs the [allowance](references/pr-creation.md#same-vendor-allowance).
- Adding or changing a Codex hook definition? Ask the owner first, and merge only while they are there. After the install, the owner approves it with `/hooks` in plain `codex` on each Mac; an agent never approves a hook. merge-preflight refuses until `--codex-hooks-owner-present`.
- Never ask Etan to approve or merge a PR. Merge commits stay the default (R-010).

**What you write on the PR**

- **Never write that a review happened unless it exists** on the PR and covers the current head (`gh pr view <N> --json reviews,comments`). Otherwise write `requested, no review yet` or `unavailable (<reason>)`.
- On EtanHey repos, verdicts are PR comments, not formal self-reviews.
- `--body` on `gh pr merge` sets the MERGE COMMIT message, **not** the PR description. Put caveats a reader needs in the PR body before the merge.
- Commit or quote every artifact the PR refers to; a gitignored `docs.local/` path is not reviewable.
- Never place real client data in PR text, fixtures, comments or commit messages.

**Shipping**

- **One-way doors only:** "Nothing waits on Etan except true one-way doors: deleting data/creds/accounts, money, messaging people. Tags, releases, installs, deploys, upgrades ship without asking." (Etan 2026-10-19, via orc) A remote branch delete or force push also meets the `human-confirm-gate` hook, because it is a one-way door.
- **Leads never do ops themselves** (Etan 2026-10-19, via orc): the deploy hop goes to `deploy-local-prod`, and mechanical checks and waits outside the T3 PR watch go to the mechanical tier. The lead verifies the artifact. Tiers: `/agent-routing` § Lead Topology #7.
- Before a done, deployed or green claim, run the false-green, deploy and QA gates that apply and the live probe. No visual check done? Say so.
- Never run `vercel deploy`, `vercel --prod` or `npx vercel`: only the deploy agent deploys ([standards/vercel-deploys.md](../../../standards/vercel-deploys.md)).
- Do not replay GitHub CI in local Docker by default; push and let GitHub run it. A local Docker run goes through golems `scripts/docker/container-teardown.mjs`.

## Bots after the flip

Draft first, ready once: marking ready starts the bots. Review bots (CodeRabbit/Codex) run only AFTER the inner loop, and they're advisory. Answer an already-posted bot finding like any finding; never await a bot or rate-limit recovery. Never request Bugbot or a Cursor pass.

- Draft handling depends on effective bot settings. A bot that reviews drafts is a config bug for ci-hygiene, not a reason to skip the draft.
- Follow the target repo's bot policy, and never request a bot review by hand when the flip already triggered one or a current-head automatic review already exists.
- Before you request any bot, read [what each bot does](references/review-loop.md#what-each-bot-does-after-the-flip). Record one as unavailable only if it was requested or posted a usage notice.

## Decision Table

| Situation | Action |
|---|---|
| PR is a draft | Inner loop: finish it, then `gh pr ready <N>`. Deliberately not moving: hold it visibly ([waiting policy](references/review-loop.md#waiting-policy-no-polling-turns)) |
| Daemon or visible-surface PR, approved mid-batch | Merge on the size cadence once its per-PR proof is in; queue the real-client run or builder self-QA for the batch gate. A single-PR batch runs it now |
| Merged; release and install pending; Etan away | Ship now through `deploy-local-prod` and verify its artifact |
| You just merged #N | Fast-forward the root checkout (`merge --ff-only`); re-read AGENTS.md/CLAUDE.md if they changed |
| You just merged a guarded golems PR (`guarded-paths.sh "<merge>^1" "<merge>"` exit 0) | After the root fast-forward, dispatch `scripts/ratchet/post-merge-live.sh --merged-pr N --lease-pr <your open PR>` to `deploy-local-prod` and verify its receipt URL and freshness PASS; exit 2 is a stop ([step 1b](references/merge-and-verification.md#after-merge-update-tracking-mandatory)) |

## Read the Relevant Reference

- Starting, stopping, or working under a lead: [dispatch-and-handoffs.md](references/dispatch-and-handoffs.md).
- Commits, opening or sizing the PR, UI sections, [Merge Authority](references/pr-creation.md#merge-authority): [pr-creation.md](references/pr-creation.md).
- Reviewers, bots, feedback, waiting: [review-loop.md](references/review-loop.md).
- Merging, queues, batches, releasing, verifying, cleaning up: [merge-and-verification.md](references/merge-and-verification.md).
- Any GitHub body, comment, review or commit trailer: [github-identity.md](references/github-identity.md).
- Harness commands and live-model provenance: [adapters/](adapters/).
- A PR opened by a worker on the other Mac: [cross-machine.md](../agent-routing/references/cross-machine.md) § 2 and § 4.
- Other skills: `/coderabbit` (receiving a review), `/deploy-verify` (live proof after a merge), `/false-green-gate` and `/qa-verdict-gate` (advisory stops).
