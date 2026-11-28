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
- `scripts/ratchet/post-merge-live.sh --merged-pr N --lease-pr <your open PR> [--lease-repo <its clean worktree>] [--no-m1-install "<why>"]`
  `[--release-wait-min N] [--m1-lock-wait-min N] [--m1-install-timeout-min N]` (minutes, above 0, at most 120).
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
3. One ssh session takes the heavy lock (`mkdir`, this run's random token in `~/.m1-heavy.lock/owner`, a `took` line in
   `~/.m1-heavy.log`), re-checks the reserve under it, and runs `sh ~/.golems/current/scripts/release/install.sh
   --channel <tag>` in its own process group (`perl` `setpgrp`) under an M1-side watchdog: after
   `--m1-install-timeout-min` (default 15) it signals that whole group and the session exits 124. On any exit the M1 side
   stops the group (TERM, up to 5 s, KILL, up to 5 s) and checks with `ps` that no live process of it is left. Only then
   does it remove the lock (`released` line, `rmdir`), and only while the owner file still holds this run's token;
   another owner's lock is never removed. If any process of the group is still running, the lock stays, a `kept the
   heavy lock` line names the pids in `~/.m1-heavy.log`, and the session exits 78. No `perl`, or an installer that never
   leads its own group, exits 79 before any install. Then `~/.golems/release.json`'s `commit` must equal the merge SHA,
   else the run stops.
4. The live rows, receipt, freshness and retention run as before.

### Every wait ends (Codex r1 on #1397, 2026-11-28)
A stalled `gh`, an established but silent ssh, or a stuck installer used to hang the gate forever, possibly while holding
the M1 heavy lock, and an answer that arrived after a wait's deadline was still accepted.
- Each `gh release view` and admission `ssh` inside a wait is killed (SIGKILL) at that wait's deadline, and an answer that
  lands after it counts as no answer. The waits must be above 0 minutes (at most 120), since a 0-minute wait could never
  accept an answer. A probe cut off at the deadline is named in the stop message.
- ssh runs with `ServerAliveInterval=15`, `ServerAliveCountMax=3` on top of `ConnectTimeout=10`, so a dead connection
  dies in about 45 s. `gh pr view`, `gh api` and the `release.json` read have a 60 s cap.
- The install's local ssh is killed after the install bound plus a grace (a tenth of the bound, 2 to 60 s, plus 12 s), so the M1's
  own 124 normally arrives first. The grace includes 12 s for the M1's own group stop. A non-pty ssh that drops or is killed sends the M1 no signal, so the M1-side watchdog
  is what ends an orphaned install and frees the lock; the local side never touches it. Exit 255 (ssh lost the M1) and
  the local timeout both stop the run with no rows and say so.

### A descendant that ignores TERM (Codex Sol r2 on #1397, 2026-11-28)
The watchdog used to walk the installer's tree with `pgrep -P`. A descendant that handled or ignored TERM outlived its
parent, was reparented, and could no longer be found; the EXIT trap then killed the watchdog before its KILL pass, and
the lock was released while that process could still change the install. The installer now leads its own process group,
which its descendants keep after reparenting, and the lock is released only when `ps` shows no live member of that group.
`set -m` cannot do this portably: dash, Linux's `/bin/sh`, turns job control off without a tty. A process that leaves
the group itself (`setsid`) is out of reach; the real installer starts no background processes.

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
  with no rows on any failure. The fake `ssh m1` runs the real remote scripts in a scratch HOME. Stalled `gh release view`
  and admission ssh end at their wait (the reviewer's 700 ms late answers past a 60 ms deadline are rejected); an install
  past its bound, a dropped ssh and a silent ssh all stop with no rows, and the M1-side script itself stops the installer
  and frees the lock (checked after the local run returns); a lock that changed hands is left alone.
- skill-creator's `.claude/skills/verify-merge-receipts/` (TLA+ `LiveReceiptIsolated`).
