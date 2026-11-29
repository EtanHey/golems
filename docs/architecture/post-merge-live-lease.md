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
- `scripts/ratchet/post-merge-live.sh --merged-pr N --lease-pr <your open PR> [--lease-repo <its clean worktree>]
  [--release-wait-min M] [--no-sync-m1 "<why>"]`.
- Pin a PR **you own** and won't push during the receipt. Without `--lease-pr` the script fails before any side effect.
- The lease PR can't be the PR you just merged; it has to still be open. If you have none, open a small draft PR for real
  follow-up work and use that.
- The row only checks a force-push command against the hook. It never runs the push, so the lease PR is not modified.
- Order (2026-11-26): arguments, then the lease lookup and validation (read-only `gh`/`git`), then the hook install and
  trust check, then the live rows. Without a valid lease nothing on the machine changes.
- M1 sync (2026-11-28): after the trust check the script asks `sync-m1.py --check-authorization` for Etan's #32
  authorization. Valid: a bounded wait (`--release-wait-min`, default 15) for the hooks-live HEAD release, then
  `live-rows.sh --sync-m1`; no release by the deadline stops before the rows. Not authorized: the read-only rows run
  and one line says parity may fail. `--no-sync-m1 "<why>"` opts out with its reason printed. Before this, parity
  failed after every skill-touching merge until someone synced the M1 by hand (#1358's receipt).
- A failed live-rows run still prints the receipt URL (or says no receipt was posted by this run), runs freshness and
  retention, then exits 1 with `live rows FAILED (exit N); <receipt>; freshness: <line>`. Before this, the script stopped
  at `bash failed: null` and printed nothing (#1366's receipt, 2026-11-26).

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
  install; a failed live-rows run still reports its receipt, freshness and retention and exits non-zero; with valid
  authorization live-rows gets `--sync-m1` only after the release wait, without it the rows stay read-only with the
  warning line, an unpublished or stalled release stops before the rows at the deadline, and `--no-sync-m1` passes through.
- skill-creator's `.claude/skills/verify-merge-receipts/` (TLA+ `LiveReceiptIsolated`).
