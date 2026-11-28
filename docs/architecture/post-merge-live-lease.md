# post-merge-live needs a stable lease PR

Status: decided and implemented 2026-11-02 (ci-hygiene lead): `--lease-pr` is required. Confirmed by skill-creator's TLA+ model (FV3, `LiveReceiptIsolated`: auto-pick = finding, pinned lease = pass).

## What the lease is
`scripts/ratchet/post-merge-live.sh --merged-pr N --lease-pr <your open PR>` runs the LIVE rows after a guarded merge. The
`live-human-confirm` row proves the installed human-confirm hook with a real lead token. That token is
issued against a **lease**: an OPEN PR that has a clean local worktree on its branch at the PR's exact head
(`post-merge-live.mjs`, the lease search before `live-rows.sh`). Until 2026-11-02 the script picked the first open
PR whose worktree matched when `--lease-pr` was missing; it now refuses to run without one.

## What went wrong (2026-11-02, golems #1007)
- Run 1 auto-picked another lead's open PR branch (`docs/collab-monitor-lead-watches-collab`, #1083). That
  branch was pushed and merged while the receipt ran, so the token issued for the old head was denied:
  `live-human-confirm` step C = DENY, receipt `ok=false` (1/3).
- Run 2: that PR was merged, so no open PR had a matching worktree: `no valid lease: need an OPEN PR with a
  clean local worktree on its branch at its exact head`.
- Run 3, pinned with `--lease-pr 1079 --lease-repo <that PR's own clean worktree>`: 2/3 + parity WARN, PASS.
  #1007's code was never at fault.

## Usage
- `scripts/ratchet/post-merge-live.sh --merged-pr N --lease-pr <your open PR> [--lease-repo <its clean worktree>] [--no-m1-install "<why>"]`.
- Pin a PR **you own** and won't push during the receipt. Without `--lease-pr` the script fails before any side effect.
- The lease PR can't be the PR you just merged; it has to still be open. If you have none, open a small draft PR for real
  follow-up work and use that.
- The row only checks a force-push command against the hook. It never runs the push, so the lease PR is not modified.
- Order (2026-11-26, M1 step added 2026-11-28): arguments, then the lease lookup and validation (read-only `gh`/`git`),
  then the hook install and trust check, then the M1 install of the merge's release (below), then the live rows. Without a
  valid lease nothing on either machine changes.
- A failed live-rows run still prints the receipt URL (or says no receipt was posted by this run), runs freshness and
  retention, then exits 1 with `live rows FAILED (exit N); <receipt>; freshness: <line>`. Before this, the script stopped
  at `bash failed: null` and printed nothing (#1366's receipt, 2026-11-26).

## The M1 runs the merge's release before the rows (2026-11-28)
`installed-skill-parity` compares this checkout (master) with the M1's **installed** release. `golems-release.yml`
publishes `v<UTC committer date YYYY.MM.DD>-<sha7>` about 2 minutes after each master merge, but until now nothing
installed it on the M1, so every skill-touching merge's receipt failed parity (#1358's receipt: FAIL 2/3) until someone
installed the release by hand. Now, after the trust check and before `live-rows.sh`:
1. `gh pr view <N> --json state,mergeCommit` gives the merge SHA; the tag follows `scripts/release/README.md`. The run
   waits up to `--release-wait-min` (default 15) for that release to be published with its 3 assets, printing progress,
   else stops: `release v… for <sha8> not published after <n> min`.
2. Admission over `ssh m1` (BatchMode): at least 32 GiB free in `~`, and `~/.m1-heavy.next` empty, absent or naming
   `post-merge-live-pr<N>`; otherwise it stops with `M1 install blocked: <reason>`. A heavy lock (`~/.m1-heavy.lock`)
   held by another owner is waited on up to `--m1-lock-wait-min` (default 20), then `M1 install blocked: heavy lock held
   by "<last took line>"`. The lock is never removed.
3. One ssh session takes the heavy lock (`mkdir`, a `took` line in `~/.m1-heavy.log`), re-checks the reserve under it,
   runs `sh ~/.golems/current/scripts/release/install.sh --channel <tag>`, and releases the lock (`released` line,
   `rmdir`) on any exit. Then `~/.golems/release.json`'s `commit` must equal the merge SHA, else the run stops.
4. The live rows, receipt, freshness and retention run as before.

Every failure stops before the rows, so no receipt is measured against a stale M1. The only skip is
`--no-m1-install "<why>"`, whose reason is printed in the run output; there is no environment-variable bypass.

## Options considered
1. **Keep the auto-pick, document pinning** (this note): zero code risk tonight, but relies on leads reading it.
2. **Require `--lease-pr`**: the error names the flag. A small code change; every caller passes its own PR.
3. **Auto-pick only the caller's own PRs** (by author or a lane label): keeps the convenience, but "own" is
   ambiguous when every PR's author is EtanHey.

Decision: 2 (option 1 was the interim note, PR #1084, superseded by this change). Rationale: option 3's ownership signal doesn't exist (all PRs share one
GitHub author), and an explicit flag is the cheapest way to make the receipt deterministic.

## Verification
- `scripts/tests/ratchet-post-merge.test.mjs`: no `--lease-pr` fails closed with no tool call; only the named PR's clean
  exact-head worktree is accepted; dirty or mismatched worktrees are refused; an invalid lease never reaches the hook
  install; a failed live-rows run still reports its receipt, freshness and retention and exits non-zero; the M1 step
  installs the merge's release (waiting for it), admits on disk, reserve and heavy lock, checks `release.json`, and stops
  with no rows on any failure. The fake `ssh m1` runs the real remote scripts in a scratch HOME.
- skill-creator's `.claude/skills/verify-merge-receipts/` (TLA+ `LiveReceiptIsolated`).
