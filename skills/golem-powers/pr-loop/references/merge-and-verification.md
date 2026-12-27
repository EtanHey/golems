# Merge, release, verification, and cleanup

Read this before an authorized merge and through remote verification, tracking, and cleanup, and at the
[feature-batch gate](#feature-batch-gate) for heavy/e2e, runtime, visual QA, and release/install.

For merge authority, the normal merge and up-to-date-only `--admin` exception, and R-010, first read
[Merge Authority](pr-creation.md#merge-authority).

The merge paths, “mission is MERGED” example and alternative endings below apply only to merge-authorized endpoints; [full stop](full-stop.md) ends at verified unmerged PR handoff, retains its workspace and reports `ROOT-FF STOP: not merged`.

## Merge queue receipts

After a guarded merge, run the next PR's Mac table at its already-pushed updated head in parallel
with the previous merge's post-merge live receipt. The receipt must lease an open PR the driver owns
and will not push during the receipt: use a separate standing lease PR, or the next queued PR only
AFTER its update has been pushed. Push nothing to that lease PR until the receipt posts; if further
changes are needed, wait for the receipt before pushing them and rerun checks at the new head.

Follow [Update Tracking step 1b](#after-merge-update-tracking-mandatory) for dispatch, receipt
verification and CI reruns. PR-scoped `live-tier-freshness` has no grace: the latest guarded merge's
receipt must post before the next PR's ratchet can pass (`standards/ratchet.md`). Never waive freshness.

## Merge Receipts: commit message vs PR body (2026-09-08)

> git log is where you look when you already know something is wrong; the PR page is where you look to find out.

Eight PRs in one day had detailed receipts written only to merge commit messages, leaving their
reasoning, verification, deliberate non-changes, and caveats invisible on the PR page.

A receipt belongs on the PR body when it carries something a reader could act wrongly without: a
caveat, a deliberate non-change, a "this does not make X safe" qualifier, or a limitation on what the
merge proved. Pure narration of what changed need not be duplicated; the diff already says that.

Append the receipt before merging; never replace the author's original description:
`gh pr view <N> --json body --jq .body > f && cat addendum >> f && gh pr edit <N> --body-file f`

## Deploy Truth Gate

Fleet law for user-visible completion lives in canon #4. Before emitting `TASK_DONE` or any "done / deployed / green / render-complete" message, run the **false-green gate** on the turn (hook-enforced; not model-invocable) —
`bun skills/golem-powers/false-green-gate/scripts/false-green-gate-cli.mjs <transcript|->`,
exit 3 = FLAG. A FLAG means the claim is unearned — run the missing live probe, then claim. Compose with `/deploy-verify` and `/qa-verdict-gate` as the domain requires.

Functional self-QA runs at the [feature-batch gate](#feature-batch-gate), before the batch is handed off
or declared done — "merged" ≠ "converged into one verified build."

## PR-Referenced Artifacts Must Be Committed

Artifacts cited in PR bodies, review threads, or merge verification **cannot live
only in gitignored `docs.local/`** — reviewers and CI cannot fetch them.

```
WRONG: PR body links orchestrator/docs.local/plans/foo.md (gitignored)
RIGHT: Commit the artifact to a tracked path, paste the excerpt inline, or link
       a committed copy; docs.local is local cache only when a committed record exists
```

## Single-Account Review Verdicts

On EtanHey repos (single GitHub account), agent PR verdicts go as **PR comments**
— inline review comments or `gh pr comment` — NOT formal self-review
REQUEST_CHANGES (GitHub blocks self-approve/self-request-changes).

**Required approvals:** a missing required approval stays blocked until an eligible reviewer supplies it.
A clean routed PR-comment verdict does not replace that required approval. Only a verified settings error
needs an authorized settings correction and verification; admin may skip only the up-to-date rule under [Merge Authority](pr-creation.md#merge-authority).

```
WRONG: gh pr review --request-changes on your own PR
RIGHT: Post structured verdict as a PR comment after a clean bot-reviewed loop
```

Merge authority: [Merge Authority](pr-creation.md#merge-authority) (Etan's ruling; SSOT).

After a clean other-vendor review at `headRefOid`, run
`~/.golems/current/scripts/merge-preflight <owner/repo> <N> --head <headRefOid>`.
Required checks come from the base branch's ruleset `required_status_checks`; each latest run
per name at the exact head must complete with SUCCESS. SKIPPED, NEUTRAL, queued, pending,
cancelled or missing required checks block. Marking a draft ready starts suites: wait for those
runs with the parent-owned watch, then rerun preflight. A draft's skipped checks never count.

If an advisory (non-required) check fails, preflight names it and emits
`READY-WITH-NOTE` with the failed check names once the required checks and other
gates pass and the PR has zero unresolved review threads. No ruling is needed;
`--advisory-ruling <ref>` still works and adds the recorded disposition to the
receipt. Cancelled and timed-out optional checks count as red and get the note
too. Pending checks still block. A branch with no required checks has no
optional checks: any red check blocks there. Before a red check counts as
optional, preflight also reads classic branch protection: a check it requires
blocks when red, pending or missing, and protection that cannot be read blocks.
Security analyzers always gate readiness and never qualify as advisory. They are
recognised by check, workflow or app name: known scanners (CodeQL, Snyk,
Semgrep, Sonar, Trivy, Checkmarx, GitGuardian, Gitleaks, TruffleHog, Dependabot,
OSV, Bandit, Socket, Aikido, Veracode, Checkov, OWASP Dependency-Check and
others), any word containing "vuln", and the whole words SAST, DAST, SCA,
secret(s), security, audit and CVE.

In `EtanHey/brainlayer`, preflight can accept a skipped Swift analysis and a neutral GitHub CodeQL check reporting only the missing Swift configuration with zero annotations.
The base workflow must match the approved filter, and the complete change list, including old names, must touch none of its paths.
Every other security check must succeed, and the latest completed push or scheduled CodeQL run on main must have passed with Swift within eight days.

Default merge: `gh pr merge <N> --merge --match-head-commit <headRefOid you saw green>`.

A PR that adds or changes a Codex hook definition needs the owner's `/hooks` approval in plain `codex` on each Mac after install; an agent never approves a hook. Ask the owner first and merge only while the owner is there; merge-preflight refuses it until `--codex-hooks-owner-present`.

`--admin` is allowed only to skip the up-to-date rule, with every required check reported and
green at that exact head, with the preflight OK lines and `ADMIN-ELIGIBLE: BEHIND only` recorded in the DONE report. It cannot
bypass review protections or other blockers. Never ask Etan to approve or merge a PR; only
true one-way doors wait for him. Workers follow their brief's merge authority.
Omit `--delete-branch`; retirement follows the workspace lifecycle contract.

### BLOCKED with every check green

`mergeStateStatus` can stay `BLOCKED` while `gh pr checks` shows every required check green.
GitHub's `statusCheckRollup` still counts an older cancelled or failed run of a required check
from a superseded workflow run (a body or label edit, or a new push, cancels the older run),
even after a newer run of the same check passed. `gh pr checks` shows only the newest run, so it
hides the stale entry (seen on golems #1095 and #1096, 2026-11-02, reported by ci-hygiene).
`BLOCKED` alone does not diagnose this: a missing required eligible approval or verified review-protection error
also shows as `BLOCKED`. List the non-passing rollup entries:

```bash
gh pr view <N> --json statusCheckRollup --jq '.statusCheckRollup[]
  | select((.conclusion // .state) | IN("SUCCESS") | not)
  | [(.name // .context), (.conclusion // .state // .status), (.detailsUrl // .targetUrl)] | @tsv'
```

1. Keep only required checks whose newest run passed and whose listed entry is an older
   CANCELLED or FAILURE run. A required check whose newest run failed is a real failure: fix it.
   A pending entry, or a status context with no Actions run URL, needs its own diagnosis.
2. Take the run id from each kept URL (`.../actions/runs/<run id>/job/...`), de-duplicate the ids
   (two stale jobs often share one run), and run `gh run rerun <run id> --failed` once per id.
3. When those re-runs pass, re-check the required checks, findings and review at the unchanged
   `headRefOid`, then merge under the rule above. A remaining protection block needs diagnosis; only the up-to-date rule qualifies for the admin exception.

### Worktree-Locked Local Merge

First run `~/.golems/current/scripts/merge-preflight <owner/repo> <N> --head <green head>`.
In multi-worktree repos, `gh pr merge <N> --merge --match-head-commit <green head>` can fail
**locally** even though the PR is fully mergeable: the post-merge branch cleanup
may check out the default branch, and git refuses when another worktree holds it
(`failed to run git: fatal: 'main' is already used by worktree at
'$HOME/Gits/brainlayer-prod'`).

1. **Verify remote BEFORE retrying.** The remote merge often already succeeded —
   only the local checkout/delete failed:
   `gh pr view <N> --json state,mergedAt,mergeCommit`. If `state` is `MERGED`,
   do NOT re-merge; finish cleanup only.
2. **Remote fallback.** Merge server-side without touching local checkouts:
   `gh api graphql` with the `mergePullRequest` mutation and `expectedHeadOid: <green head>`, or
   `gh api -X PUT repos/{owner}/{repo}/pulls/<N>/merge -f merge_method=merge -f sha=<green head>`. Re-run the installed pinned-head preflight immediately before any API fallback too.
3. **Delete the remote branch explicitly.** After a remote/API merge the branch
   can survive auto-cleanup — check `gh api repos/{owner}/{repo}/branches/<branch>`
   and `git push origin --delete <branch>` if it is still there.
4. **Fast-forward main where main lives.** Update the worktree that actually holds the
   default branch, not the linked worktree you worked in: run the guarded block in
   [Update Tracking](#after-merge-update-tracking-mandatory) step 1 with `<root>` set to that worktree.

Known topology: brainlayer — `main` is held by `$HOME/Gits/brainlayer-prod`; briefs
into multi-worktree repos must pin the exact worktree path (see /repogolem's
brainlayer topology note).

### Stacked PR Branch-Delete Trap

If GitHub refuses a merge because the PR belongs to a stack, the repo lead can
dissolve the group with `gh stack unstack <number>` or
`gh api -X POST repos/<owner>/<repo>/stacks/<number>/unstack`.
Neither command changes a branch or a commit.

If a child PR is based on the branch you are merging, deleting the base branch
can auto-close the child. Closed PRs cannot be retargeted (`Cannot change the
base branch of a closed pull request`; #456 needed replacement #462).
Safe order: merge base **without** `--delete-branch`, then immediately retarget
children. If squash artifacts conflict, rebase children with
`git rebase --onto origin/<target-branch> origin/<base-branch>` while the base
exists. Delete the base branch only after children are retargeted, rebased if
needed, and mergeable. For golems/master, `<target-branch>` is `master`.

### Post-Merge Verification

After every merge, verify the merge commit contains the changes from your latest
pushed SHA. For squash merges, this is content/tree verification, not ancestor
containment. Mid-review external merges can strand fixes (#475 merged without
`d6a292a`; recovered by cherry-pick #476).

Deployment/live claims are governed by canon #4 and the Deploy Truth Gate above.

### After Merge: Update Tracking (MANDATORY)

**Every merged PR MUST update its tracking. No exceptions.**

1. **Root checkout** — "Leads keep the root checkout ff-only current after each merge." (Etan 2026-10-19, via orc)
   Why: root brainlayer sat 1,017 commits behind and its lead read stale instructions (bl-lead collab, 2026-10-19 21:06 IDT).
   After each merge, run this block once, with the two placeholders filled in. `<root>` is the repo's
   main checkout, not your linked worktree, and `<default>` is its default branch. It runs in a subshell,
   so its stops never close your shell. The default branch's configured `@{u}` selects the base:
   `upstream/<default>` when tracking upstream, otherwise `origin/<default>`; missing or unexpected tracking stops rather than guessing. A deliberate fork-origin policy must STOP if it differs from the PR base; never substitute fork proof for upstream proof.
   ```bash
   ROOT='<root>' DEFAULT='<default>'
   (
     set -eu
     BRANCH=$(git -C "$ROOT" branch --show-current)
     if [ "$BRANCH" != "$DEFAULT" ]; then
       echo "ROOT-FF STOP: $ROOT is on '${BRANCH:-detached HEAD}', not $DEFAULT; not merging. Report it." >&2
       exit 2
     fi
     BASE=$(git -C "$ROOT" rev-parse --abbrev-ref --symbolic-full-name '@{u}') ||
       { echo "ROOT-FF STOP: default branch has no tracking ref" >&2; exit 2; }
     BASE_REMOTE=${BASE%%/*}
     case "$BASE" in "origin/$DEFAULT"|"upstream/$DEFAULT") ;; *) echo "ROOT-FF STOP: unexpected tracking ref $BASE" >&2; exit 2 ;; esac
     OLD=$(git -C "$ROOT" rev-parse HEAD)
     git -C "$ROOT" fetch -q "$BASE_REMOTE" "refs/heads/${DEFAULT}:refs/remotes/$BASE" || { echo "ROOT-FF STOP: fetch failed; report it." >&2; exit 3; }
     git -C "$ROOT" merge -q --ff-only "$BASE" ||
       { echo "ROOT-FF STOP: ff-only failed (local changes or divergence); report it, never force." >&2; exit 4; }
     git -C "$ROOT" diff --name-only "$OLD" HEAD -- '*AGENTS.md' '*CLAUDE.md'
     HEAD_SHA=$(git -C "$ROOT" rev-parse HEAD)
     BASE_SHA=$(git -C "$ROOT" rev-parse "$BASE")
     COUNTS=$(git -C "$ROOT" rev-list --left-right --count "HEAD...$BASE" | tr '\t' '/')
     [ "$HEAD_SHA" = "$BASE_SHA" ] && [ "$COUNTS" = 0/0 ] || { echo "ROOT-FF STOP: $BASE ahead/behind=$COUNTS" >&2; exit 5; }
     printf 'root: %s HEAD=%s %s=%s ahead/behind=%s\n' "$ROOT" "$HEAD_SHA" "$BASE" "$BASE_SHA" "$COUNTS"
   )
   ```
   - A nonzero exit is a `ROOT-FF STOP`: report its line to your lead or collab and leave the root as it
     is. Never force it: no `reset --hard`, no stash, no rebase, no branch switch on the root.
   - Exit 0 prints the changed AGENTS.md and CLAUDE.md paths, then the root receipt readback. Re-read those files before your
     next action.
   - `scripts/tests/pr-loop-root-ff.test.mjs` executes this exact block against Git fixtures.
1b. **Guarded golems merge: post the live receipt.** Right after step 1, check what actually landed, using
   the verified remote merge SHA `<merge>` and its first parent:
   `scripts/ratchet/guarded-paths.sh "<merge>^1" "<merge>"`.
   - Exit 1 means no guarded path: skip this step.
   - Exit 2 means it cannot tell: STOP and report it. Never treat it as unguarded.
   - Exit 0 means guarded ("Mac rows required"): the lead dispatches this exact command, from the golems root
     checkout, to `deploy-local-prod` and verifies what it reports:
   ```bash
   scripts/ratchet/post-merge-live.sh --merged-pr <N> --lease-pr <your open PR>
   ```
   `--lease-pr` is required: an open PR you own and won't push during the receipt (its clean exact-head worktree
   is the token lease; add `--lease-repo <path>` to pick the worktree). It updates the mbp hooks-live install, runs
   the live rows, posts the `golems-ratchet-live` receipt on #N, and prints the comment URL and the live-tier
   freshness line. Never borrow another lead's PR: a branch that moves mid-receipt denies the token (#1007). Done means a zero exit, a printed
   receipt URL and a freshness PASS. Any nonzero exit or FAIL is a stop: report it rather than re-running
   blindly. After the receipt posts, re-run any failed master/PR `ratchet` jobs. A posted comment alone does
   not re-run CI. Rules and the 120-minute grace: `standards/ratchet.md`.
2. **Collab file** — If this PR is part of a collab, update the task board status with the PR number: ✅ Done when
   the change has nothing to release or install; otherwise "merged, delivery receipt pending", then ✅ Done once
   the batch receipt proves delivery ([Feature-Batch Gate](#feature-batch-gate), merged and done)
3. **Roadmap** — If this PR completes a roadmap phase, update `$ORCHESTRATOR_REPO/roadmap/README.md`
4. **BrainLayer** — `brain_store` what changed and why (tagged `pr-merged`, `<project>`)

```
WRONG: Merge PR, exit silently               ← Tracking drift!
WRONG: "I'll update the collab later"         ← You won't. Do it NOW.
WRONG: Only update one of collab/roadmap/BL   ← Update ALL relevant trackers.
WRONG: Root checkout left behind origin       ← The next session reads stale instructions.
WRONG: git -C <root> reset --hard origin/main ← Never force; report the failed ff-only.
```

If you are an autonomous agent, this step is NON-NEGOTIABLE. The orchestrator should NEVER discover completed work by accident.

---

### Declared guarded batches (optional)

The single-PR receipt path above stays the default. Under orc's 2026-11-30 02:12 ruling,
2–4 reviewed guarded PRs may merge back to back on green hosted checks, with one Mac run
and one live receipt at the tip. Declare the same unique id and total in every PR body:

```text
Batch: morning-hooks 1/3
```

Use 2/3 and 3/3 next. Every member must touch guarded paths. Admission checks the ordinal
BEFORE merging: after two merges, only 3/3 can proceed. Completed batches admit no more
members, and closed ids cannot be reused, even after later batches or ordinary merges.
Only this batch's next PR gets pending-receipt admission; undeclared PRs retain the existing
gate. Once golems #1399's stack guard fix lands, open new batches as a real stack. The lead
still owns reviews and exact-head merge checks. Do not interleave other guarded work.

Preserve the literal `Batch: <id> <n>/<total>` line in EACH merge/squash commit's message.
Pass it in the merge commit body (alongside any other merge text/rulings), for example with
`gh pr merge ... --body-file <prepared merge-message file>` while keeping the exact-head
merge options above. Candidate declarations come from open PR bodies; merged declarations
come from immutable first-parent commit messages. A missing or different line in either
source makes freshness red with a named Batch declaration disagreement. Body edits cannot open or silently erase a batch; an explicit
covered recovery receipt is required. The normal `--merged-pr N` command refuses any PR
whose body declares a batch and directs the caller to `--batch`.

Dispatch from the golems root checkout:

```bash
scripts/ratchet/post-merge-live.sh --batch morning-hooks --lease-pr <your open PR>
```

The explicit lease rules above still apply. The wrapper resolves the latest guarded merge
and creates a clean DETACHED instrument worktree at that SHA under the root
checkout's `.worktrees/`. It runs THAT checkout's `local-run.sh --pr <lease> --install <tip>
--batch-tip <tip>` from that checkout, using its own rows and instruments. Both the wrapper
and producer reject a dirty or wrong-head instrument checkout; the wrapper rechecks after
the run. `--batch-tip` never downgrades a ratchet_post_mode refusal through `--no-post`.
The producer still installs artifacts in its existing scratch HOME. The wrapper removes
the instrument worktree with `git worktree remove`, without force. A failed removal is a
stop and preserves the named worktree for diagnosis. It posts the resulting tip-bound
`golems-ratchet-mac` verdict on the merged tip PR, then runs the live receipt. The lease head never substitutes for the measured tip. This
reuses the current Mac producer and seven real rows instead of duplicating their setup.
A Mac failure stops before the live run and posts the failed table when available.

Closure requires BOTH that exact-tip Mac PASS and a live PASS recording all covered PRs
and merge SHAs. Finish within two hours of the FIRST guarded merge. Until closure, a fifth
member, duplicate ordinal, failed receipt or overdue tip receipt blocks admission. Failed
or overdue batches block everyone. The wrapper rechecks the guarded tip around its runs;
a changed tip refuses coverage. A nonzero exit is a stop, not permission for a blind retry.
Evidence, including the Mac log and coverage, goes under `docs.local/batch-receipts/`.

If a member is abandoned, a partial batch cannot advance, or declarations disagree, close the
actual guarded tip with a logged reason:

```bash
scripts/ratchet/post-merge-live.sh --batch morning-hooks --close-short "member 3 abandoned after review" --lease-pr <your open PR>
```

This runs the same Mac and live checks, records the reason, declared total and actual
covered merges on the receipt, and closes only if both checks pass. An abandoned 2/3
batch remains red after its deadline until then; the reason alone never clears it. After
short closure, remaining members need a fresh id starting at 1, or the single-PR path.
For a forgotten first or middle merge-message line, use the same command at the actual
guarded tip. Coverage records both declarations (including a missing one) for every
disagreement, the reason, and the members actually merged. A complete but mismatched
batch also needs this explicit recovery. PR-body rulings from all covered members are
provided to the Mac table, which posts only its bounded table text. Never edit merged
declarations to recover a stuck batch.

---

## Feature-Batch Gate

> **Merging:** small PRs merge right away on fast CI + 1 review. Heavy or e2e tests run per FEATURE BATCH (a full plan or feature change tested together), not per PR and not as a pre-merge gate.

(Etan 2026-10-18, via orc collab.) The batch is the lead's plan or feature change (`/large-plan`). Its
gate runs once, on the batch head, before the batch is released, installed or declared done. It is not
a per-PR pre-merge stop. Mid-batch PRs merge on the [risk-sized cadence](../SKILL.md#merge-cadence-risk-sized).

At the batch gate, in order:

1. Heavy/e2e suites on the batch head (the default branch after the batch's last merge).
2. The [Daemon Verification Gate](#daemon-verification-gate), if any batch PR touched daemon, socket, MCP or protocol code.
3. The [Visual Self-QA Gate](#visual-self-qa-gate), if any batch PR changed a visible surface.
4. Release/install, then `scripts/ci/release-gate.mjs <repo>` until `CLEAN`. Tag, release, install, deploy
   and upgrade without asking Etan; only one-way doors wait for him ([Hard Gates](../SKILL.md#hard-gates)).
   The lead routes the deploy hop (release → install → restart → live probe → seat reconnect) to the
   `deploy-local-prod` sub-agent and verifies the artifact it reports; it does not run the hop itself.
   Checks and waits go to the mechanical tier (`/agent-routing` § Cheap sub-agents). Mid-batch,
   `MERGED_UNRELEASED` is expected. At the batch endpoint, `MERGED_UNRELEASED`, `RELEASED_UNINSTALLED`
   or `UNKNOWN` is a stop.
5. The [Deploy Truth Gate](#deploy-truth-gate) live probe, then the done claim.

Canon #4 (done = installed) still holds, at the batch: the batch is not done until the installed
artifact carries the batch head, verified on the machine. Under canon #9, fix a same-behaviour defect
in its PR while that PR is open; an unrelated defect or a defect found after merge gets a new PR.
The gate reruns on the new head. Record the gate results, and any `Verified-Runtime:`
line, in the batch's closing PR body.

**Merged and done.** For a change that ships in a released or installed artifact, merged and done are
separate claims; a change with nothing to release or install (docs-only, CI-only, a repo with no install)
is done at merge. A mid-batch PR is reported merged as soon as it merges, but done or delivered (to the
owner, to orc, or by closing its issue) only once the batch's install receipt proves the running build
contains its merge commit. Read the build identity from the live process or app; files on disk, a release
tag or a cleanup receipt's root checkout SHA are not a running-build receipt. If it reports a commit of
this repository, run `git merge-base --is-ancestor <merge> <running-commit>` (exit 0 = delivered). A version
counts only when the live process reports one that names its own commit (as golems release names do, e.g.
`2026.12.12-fd129ad`); run the same check on that commit and record the version. Install metadata or a
version that does not name its commit does not bind the running process to a build. If neither can be
obtained, the PR stays merged, not yet delivered, and the receipt names the gap. One batch receipt covers
every PR in the batch; until it exists, report each PR as merged, not yet delivered, and name the receipt
still owed.

**Release timing.** Record timestamps from one clock for batch merge, main CI and full-suite
terminal states, tag, registry availability, tap update and each host's installed probe; mark
inapplicable milestones explicitly. Derive critical-path wall time from those intervals without
adding overlapping waits. A release-speed target is still missed if any mandatory dependency
alone exceeds it.

**Release freezes.** Record the freeze owner, included commit range, required per-host installed
receipts and release event. After verifying those receipts, the release owner posts the same
receipt to release the freeze; no separate ceremonial announcement adds a gate. Excluded PRs
stay outside that release and get their own named batch.

**Single-PR batch:** a PR that alone ships to users runs this gate itself, before its release/install,
and before its merge when merging is what deploys it.

Heavy suites stay parallel-safe: each run takes its own ports and temp dirs, with no global
one-at-a-time lock.

---

## Daemon Verification Gate

> [!CAUTION]
> HARD STOP AT THE FEATURE-BATCH GATE: IF ANY PR IN THE BATCH TOUCHES DAEMON, SOCKET, MCP, OR PROTOCOL CODE, COMPLETE REAL CLIENT RUNTIME VERIFICATION ON THE BATCH HEAD BEFORE THE BATCH IS RELEASED, INSTALLED, OR DECLARED DONE. MARKDOWN INTENT IS NOT ENOUGH.

**When:** at the [feature-batch gate](#feature-batch-gate), not before every merge, except VoiceLayer daemon PRs (below). A mid-batch daemon PR
merges on the size cadence and its real-client run is queued for the batch. A single-PR batch runs it
before that PR ships.

**Triggers when:** PR touches daemon, socket, MCP, protocol, VoiceBar runtime, or any socket-based daemon code (BrainBar, VoiceBar, cmux MCP, VoiceLayer MCP daemon, `flow-bar/**`, `launchd/**`, `src/mcp-server*.ts`, `src/mcp-socket-owner.ts`, `src/socket-*.ts`, `src/daemon*.ts`, `src/paths.ts`, `src/process-lock.ts`, `src/resolve-binary.ts`, `src/whisper-server.ts`).

**socat/curl/unit tests are NOT sufficient.** Real client test required.

**Live hook (VoiceLayer).** Run `./scripts/voicelayer-verify.sh` before any merge of a VoiceLayer daemon PR. `hooks/daemon-gate-precheck.py` only sees `--admin` merges, so do not rely on it: the normal non-admin merge still owes verification. Never bypass a hook refusal or disable the hook. A daemon PR without its matching `.verified/` artifact cannot merge through CLI or API. Hook widening to every merge is tracked in [golems #1391](https://github.com/EtanHey/golems/issues/1391); until then the pre-merge verification is explicit.

For VoiceLayer:

1. Run `./scripts/voicelayer-verify.sh` on the exact PR head before any merge of a daemon PR, and on the batch head before release/install.
2. If the script says runtime verification is required, rebuild/relaunch VoiceBar when prompted.
3. Press F5 in the real VoiceBar client, speak `verification test`, release, and confirm paste fired.
4. Confirm `.verified/verified-runtime-<branch>-<short-sha>.txt` exists and contains `Verified-Runtime: <sha>`.
5. Add the exact `Verified-Runtime: <sha>` line to the batch's closing PR body (the daemon PR's own
   body for a single-PR batch).
6. Only then release, install, or claim done.

If you release, install, or claim done on a batch without the matching verify artifact, you violated the gate. `brain_store` the violation immediately as an `orc-correction` with what happened, why the hook/skill failed, and how to prevent recurrence.

For non-VoiceLayer daemon PRs:

1. Start a fresh session after the install. T3 (default): a NEW `delegate_task` child (never a reused
   one), whose task calls the changed MCP tools and reports their raw output. cmux (terminal seats only):
   open a NEW pane (`cmux new-split right`).
2. In cmux, launch a fresh Claude Code session in that pane.
3. Verify MCP tools are available AND return real results.
4. If tools are unavailable or return errors, the PR is NOT done.

**Why:** Real regressions passed markdown-only gates and shell smoke tests. Persistent clients, app focus, hotkeys, paste behavior, and MCP framing failures only show up in live sessions.

---

## Visual Self-QA Gate

**Triggers when:** the PR touches anything a human SEES — UI views, dashboards,
HTML pages, menu-bar apps (BrainBar/VoiceBar), TUI surfaces.

**When:** at the [feature-batch gate](#feature-batch-gate), before the batch is released, installed or
declared done; a single-PR batch runs it before that PR ships. Mid-batch, the PR merges on the size
cadence only after per-PR visual proof passes; builder self-QA is queued for the batch.

**Per-PR stop:** attach desktop and 390 px before/after screenshots, one GIF per
animation/interaction, and e2e screenshot diffs using the PR-body Visual proof
template. Reviewers must inspect and cite those artifacts before merge. This
artifact gate does not replace the builder running-session batch gate below. Each visual finding
links the exact picture/state, the requested behaviour it checks, its severity under the existing
BLOCKING/NON-BLOCKING rules, and the smallest fix. Before relaying a visual PASS, the lead opens
the artifacts and checks the interaction against the request; unread artifacts cannot earn PASS.

**The rule:** the BUILDER clicks INTO a real running session and screenshots it. Mechanical checks (PID running, commit-matches, server responds)
are NOT a functional pass — "generated" ≠ "verified."

1. Run the real thing (deployed URL or live app — not the build directory).
2. Click into a REAL session/state, exercising the changed surface.
3. Screenshot (desktop + mobile where the surface is mobile-first) and attach the
   `/never-fabricate` R7 Verification Receipt to the PR/collab message.
4. **Route visual QA of menu-bar apps to Codex computer-use** — Codex has driven
   BrainBar before; Claude CU is weak there. Known gotcha: the `LSUIElement`
   grant dialog is a focus state, not a hard block (fallback: `screencapture`
   CLI + coordinate clicks).
5. Cannot screenshot? Then say so: "VISUAL VERIFICATION NOT PERFORMED — needs
   manual check before release." Never claim a visual pass from text tools (R7).

---

## What NOT To Do

```
WRONG: gh pr create && gh pr merge --auto    ← No review!
WRONG: gh pr create && gh pr merge --merge   ← Same message, no review!
WRONG: "PR created, done!"                   ← Mission is MERGED, not created
WRONG: Skip review "because it's a small change" ← Small changes break things too
```

## Finishing a Branch (Alternative Endings)

Not every branch goes through the full PR flow. When implementation is done:

1. **Verify tests pass** before offering options
2. **Present options:**

| Option | When to Use | Commands |
|--------|-------------|----------|
| **Create PR** (default) | Most cases — full review loop | Continue with [steps 7-11](pr-creation.md#the-full-loop) |
| **Merge locally** | Small team, already reviewed | `git checkout main && git merge <branch> && git branch -d <branch>` |
| **Keep as-is** | Need to park work | Set a [worktree KEEP marker](https://github.com/EtanHey/golems/blob/master/scripts/fleet/README.md#keep-a-worktree-until-a-deadline) with a reason and expiry. |
| **Discard** | Wrong approach, start over | Requires typed "discard" confirmation. `git branch -D <branch>` |

**Worktree cleanup (lane close):** The lead's leftover sweep covers settled or merged lanes under `<main>/.worktrees` only, after all consumers release and the contract permits retirement. Use the existing scoped `worktree-gc.sh` protections; live consumers and unpreserved data stay retained. T3-managed paths remain `KEEP-out-of-scope` for that sweep: never bypass managed-root ownership with a direct-removal fallback. For both harnesses, the authorized parent follows the contract's [interim retirement path](https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/_shared/lifecycle/CONTRACT.md#parent-retirement-path-both-harnesses-interim) (`golems: skills/golem-powers/_shared/lifecycle/CONTRACT.md`) from outside the resource.

Before allocating, handing off, settling or retiring a workspace, read and follow the [workspace lifecycle contract](https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/_shared/lifecycle/CONTRACT.md) (`golems: skills/golem-powers/_shared/lifecycle/CONTRACT.md`); record REMOVED, RETAINED or acknowledged TRANSFERRED.

After allocation, read files from the assigned worktree before editing; another checkout's reads do not carry over. For a linked-worktree merge, use the [remote fallback](#worktree-locked-local-merge) and [root update](#after-merge-update-tracking-mandatory) as applicable. These PR mechanics do not authorize workspace retirement.

### Cleanup Receipt

End the merge comment or lane report with this block. The contract owns preservation, consumers, collector authority and proof; there is no child-run removal recipe. The lead verifies the receipt against the direct remover result, fresh successful registration read and physical observation. Keep local-only history, dirty files and unresolved review consumers with a named owner; escalate holds to the lead.

Keep the existing field lines for parser compatibility. REMOVED requires the contract's direct remover result, fresh successful registration read and physical absence. RETAINED uses `kept because`; acknowledged TRANSFERRED records the successor/custody evidence on that same field with the retained path. A pushed unmerged handoff alone never releases consumers. Append proof or custody references without changing the `worktree:` and `branch:` tokens; historical receipts remain readable, but their shape does not establish valid removal.

After checking the contract's authority and consumer releases, the authorized parent can run `scripts/worktree-close <absolute-worktree-path>` from the main checkout for a direct-Git worktree. Record its archive and removal proof below. For a T3 worktree, use the configured settle action and record RETAINED until T3 supplies removal and both absence checks.

```
CLEANUP RECEIPT (mandatory in the merge comment or the DONE report):
- root: <path> HEAD=<sha> <base-remote>/<default>=<sha> ahead/behind=0/0
  OR ROOT-FF STOP: <reason>
- worktree: removed: <path>; proof: git worktree remove rc 0; absent from git worktree list --porcelain; path absent (lstat)
  OR worktree: <path> kept because <reason>; escalated to <lead>
- branch: <name> deleted local+remote | kept because <reason>
- files this PR added outside src/tests: <list or none>; each is: committed reference (docs/reference|docs/rationale|README) |
  stored to BrainLayer <chunk-id> and deleted | moved to docs.local/<day>/ | deleted with an authorized disposition receipt
- docs.local this lane created: <paths>; preservation/disposition and linked receipts under the contract and /drive-filing
```

File dispositions record completed authorized actions; BrainLayer storage, moving or rollup alone grants no deletion authority. Workspace retirement follows Etan's DONE quote and PHX's merged-PR/last-consumer reading in the contract.

The required root field has exactly two forms (strip the Markdown bullet/indent before matching this regex):
```regex
^(?:root: (/[^\r\n]+) HEAD=([0-9a-f]{40}) ((?:origin|upstream)/[^\s=]+)=\2 ahead/behind=0/0|ROOT-FF STOP: \S[^\r\n]*)$
```
OK requires an absolute path, equal full 40-character lowercase hexadecimal SHAs, the configured base tracking ref, and ahead/behind exactly `0/0`; any other counts require STOP. Reuse [Update Tracking](#after-merge-update-tracking-mandatory) step 1's readback. Examples (OK, then STOP):
```text
root: /srv/repos/t3code HEAD=0123456789abcdef0123456789abcdef01234567 upstream/main=0123456789abcdef0123456789abcdef01234567 ahead/behind=0/0
ROOT-FF STOP: not merged
```
Unmerged handoffs must use `ROOT-FF STOP: not merged`. The lead rejects a DONE whose receipt lacks a valid root field. A STOP records a blocker; it is never a silent pass.

The lead's phase close (`/large-plan` exit criteria) checks for one receipt per
worker, including a valid root field (OK readback or explicit STOP blocker) and a contract-backed disposition. A bare `removed` line is invalid; a valid RETAINED or acknowledged TRANSFERRED records the continuing owner obligation.

---

## After Merge: Store Component Reasoning

For every NEW file > 50 lines or with non-obvious architecture decisions:

```
brain_store("New file: {path} ({lines} lines). Purpose: {why}. Key decisions: {list}. Alternatives considered: {list}.",
  tags=["component-reasoning", "{repo}", "pr-{N}"], importance=7)
```

Future sessions query this instead of opening files to understand design choices.

---
