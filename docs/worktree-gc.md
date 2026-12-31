# Worktree cleanup safety

## Keep a worktree until a deadline

In the private Git directory (`git rev-parse --absolute-git-dir`), set
`golems-keep.json` fields `who` (owner), `why` (reason) and `expires`
(UTC `YYYY-MM-DDTHH:MM:SSZ`, at most 14 days ahead).

Nightly GC, fleet sweeping and closeout, lifecycle retirement, `trim-builds`
and `settle-worktree` honor the marker. Active, malformed or unreadable markers
stop trimming and filing at settle. Expiry is reported and normal checks resume.

## Close one owned worktree

After merge and after all consumers release, the authorized parent runs
`scripts/worktree-close <absolute-worktree-path>` from outside the target.
The command looks up the owning repository from the target path and requires
that path to be a registered linked checkout. It requires fresh origin-default
ancestry or a SHA-qualified merged
PR into the default branch. Unmerged, unavailable and busy worktrees are retained.
Ancestry alone qualifies a branch whose HEAD is already on the default branch,
even if it has no PR and all its local work is uncommitted. Close only the exact
checkout whose owner has authorized filing and retirement of that local work.
This explicit owner disposition can run as soon as the proof is available. The
nightly scanner still uses its age limits. Callers must exclude new writers for
the duration because process and Git checks cannot fence them out.

The dated folder under `docs.local/worktrees-closed/` includes the branch or
detached worktree name, a short HEAD and a fingerprint of the worktree path.
It contains a README,
an inventory with file hashes, local files under `files/`, separate staged and
unstaged binary patches when needed, and a verified HEAD bundle when commits are
absent from remote branches. The bundle excludes remote history and records a
prerequisite in the fetched default branch. Recover it in a repository that has
the prerequisites listed by `git bundle verify`. Build output uses the
trim-builds allowlist. Other ignored output, including `.build.noindex` and
`target`, is filed and can take substantial space.
Unreadable files, archive collisions, special files and symlinks that cannot
be safely filed cause refusal. Check the archive before attempting recovery.

For a direct-Git target, close files the archive before migrating original
nonignored local files and restoring the tracked paths to HEAD. If Git refuses
removal, it attempts to restore the exact originals and original index without
overwriting another writer. An interrupted or incomplete rollback leaves the
archive, including any `originals/` and `index.before`, for recovery. Git
removes the clean checkout without force. The removal receipt requires both a
fresh registration read and physical absence. A broad worktree prune would also
act on other registrations, so the scoped close uses Git's exact removal alone.

For T3, use the [settle action](trim-builds.md#register-in-t3-lead-applies-after-merge).
The settle terminal remains open through trimming and filing. Filing copies
local files in place, while T3 owns worktree removal. Preserve the worktree in
the cleanup receipt until T3 removal and both absence checks are observed.

`scripts/worktree-close --sweep [--root <directory>]... --dry-run` reports
registered linked checkouts at or below any selected root. Without roots it
discovers repositories under both `~/Gits` and `~/.t3/worktrees`.
Each row shows merge and busy evidence, logical bytes in local
files and drop candidates, and a `close-verdict` for planning a scoped close.
A remote HEAD unavailable
in local objects yields UNKNOWN. It queries origin without fetching and writes
only its own preview receipts under `docs.local/worktree-close-preview/`.
`scripts/worktree-close --sweep --root <directory> [--root <directory>]... --apply`
invokes the nightly collector's direct-Git policy on the same root selection.
The scoped dry run and apply use the same eligibility and age checks, retaining
dirty checkouts and leaving T3 worktrees to T3. The preview's `would-file` and
`would-drop` byte counts come from the close filer. The counts and the open-file
snapshot are informational. Scoped apply files ignored local data in the main
checkout's nightly archive at `docs.local/worktree-archive/<basename>`. Apply
refreshes the remote and rechecks live conditions and archive verification
before removal. The existing unscoped
`--sweep --apply` still runs the ordinary collector across the fleet.

## Nightly collector

`worktree-gc.sh --apply` removes only clean, merged, idle, unused one-level
`<main>/.worktrees/<name>` worktrees, same-repository registered
`~/Gits/<repo>-worktrees/<name>` worktrees (when the main is `~/Gits/<repo>`),
and proven-finished trees under
`~/.t3/worktrees` (including registered nested descendants). Open PR branches,
locked trees, hooks-live, nested Git repositories and reflog-only commits are kept.
The collector keeps a worktree when a running process has its working directory
inside it. If `ps` fails or `lsof` cannot establish coverage, the decision is
`KEEP-undetermined`. Prune plans still mark old `.cmux/worktrees/` entries
as `KEEP-tool-managed`.
`--repo` must name a Git toplevel; `--path` selects one registered linked tree.
Every in-scope tree, including ordinary `.worktrees` candidates, requires a
successful T3 binding lookup. A missing/unreadable database, missing schema or
failed probe is KEEP-undetermined; an unsettled or active binding is KEEP-live,
even when archived. Malformed non-string/invalid path rows are skipped with a
reason in the run log so they cannot disable other bindings. State-probe reason
cells carry short categories; full probe details stay in the run log.

Every mode (`--dry-run`, `--prune-plan`, `--apply`, T3) makes the same freshness
decision, so a report never says REMOVE for a tree apply would keep. A tree is
KEEP-active while its newest of creation (the admin dir's `commondir`, written
once by `git worktree add`) or HEAD/index/COMMIT_EDITMSG/`logs/HEAD` activity is
inside `--idle-hours` (default 6). A tree created under 1 hour ago is KEEP-active
even with `--idle-hours 0`, with or without `--path`: a worker's minutes-old,
commit-less lane looks exactly like a clean merged tree, and nothing in Git can
tell them apart. Unreadable times are KEEP-undetermined. Apply re-checks
freshness after archiving, just before removal. To retire your own lane inside
its first hour, use `git worktree remove` (never `--force`).

Sibling admission requires a direct child listed by that main repository's Git
worktree census and a matching Git common directory. Unregistered entries,
clones and foreign-repository registrations are reported KEEP-out-of-scope
in the owner queue (`latest.json`/`latest.md` on a full sweep, `last-run.*` on
scoped runs), with owner repo, path, size when measurable, and reason. These
sibling exclusions are reported immediately, without the stale-work age filter.
Symlinked roots/entries are refused. The same ancestry, open-PR, T3 binding,
index, idle, liveness, archive and removal-lock guards apply. `--path` supports
these siblings but still refuses the main checkout and paths through symlinks.
Sibling identity is rechecked after archival before `git worktree remove`.
The default sweep remains a dry run; only `--apply` removes trees. Nightly
wrapper admission and scheduling are unchanged.

`--dry-run` reports merge eligibility. `--prune-plan` also checks the nightly
live/nested-repository guards and emits REMOVE without archiving or deleting.
A REMOVE plan still requires successful archive verification before deletion.

T3 removal additionally requires a bound settled thread (archival alone is insufficient)
and a positively proven merged or closed branch PR, no active or
pending run/session/request/turn/background task, no scheduled work or T3 project
root inside the candidate, and no pinned/recovery-held binding. Missing state,
schema or bindings means KEEP-undetermined. Canonical paths match aliases in the
read-only T3 database. Thread updates and all filesystem entries (ignored notes
and output included), plus Git admin activity, must be at least 24 hours old;
`--idle-hours 0` cannot waive this minimum. A complete user-wide open-file snapshot
must prove no descriptor, cwd or mapped file inside the candidate. Partial or
failed probes keep it. These T3 proofs run again after archival, before removal.

Open PRs use one shared snapshot per repository, with full GraphQL pagination if the initial list reaches 500 rows.
A failed or incomplete open-PR lookup keeps affected candidates as `KEEP-undetermined`.
T3 candidates require a branch-specific merged/closed PR
query even when HEAD is on the default branch. Other trees only need a per-branch
merged-head query when ahead of base; a branch name alone never proves the local HEAD was merged. Closed PRs
whose HEAD is absent from the default branch and merged PR heads remain kept to
protect unmerged commits. Lookup failures affect only candidates needing that
proof, and reports retain stderr categories (rate-limit, authentication,
forbidden, not-found, network, gh-failed), without raw stderr. Any tree with a branch is kept if the open snapshot fails,
including HEADs already on the default branch; known open PRs are always kept. No repository-wide merged PR crawl is performed.

## First run on each Mac: list only, then wait for orc

The first run on **each** Mac must use `--prune-plan`. Do not enable an automatic
apply schedule or run `--apply` before orc answers the posted plan for that Mac.
Approval of one host does not authorize the other. The lead runs, from the reviewed
checkout on that host:

```bash
hostname
git rev-parse HEAD
scripts/worktree-gc.sh --prune-plan
```

The command prints `List-only plan TSV: <absolute-path>` and writes that unique
`docs.local/worktree-gc-<timestamp>-<pid>.log.plan.tsv`. Post the TSV itself (or its
readable local artifact link), host identity, source SHA, command, timestamps and
exit status to the lead's storage collab for orc. **Wait for orc's answer.** Do not
infer approval from a successful exit, REMOVE rows, silence or elapsed time. A
partial run or any unknown inventory must be disclosed, never treated as complete.
Keep the dated per-host plan and answer together as the first-run receipt.

The TSV has one row per registered linked candidate, including KEEP and tool-managed
rows (the main checkout is protected and excluded). Columns are `repo`, `path`,
`branch`, `verdict`, `reason`, `size_bytes` (allocated `du -sk` size converted to
bytes), `notes_to_archive_json` and `inventory_status`. Notes inventory uses the
same ignored-path/cache classification as the actual archiver and lists relative
paths, including ignored notes inside directories. It does not copy or hash file
contents. TSV fields escape backslash, tab, newline and carriage return as in the
archive receipt; unescape a cell before decoding its JSON. Size failures show
`UNKNOWN`; failed notes inventories show JSON `null` and `notes-unknown`. Incomplete
inventory downgrades a TSV REMOVE to KEEP-undetermined. Review the TSV as the
list-only approval artifact, not the earlier console eligibility messages.

Prune-plan does run `git fetch --prune`, updating remote-tracking refs. It also
runs the idle/live/nested guards and writes logs, reports and the TSV:
it never archives notes, takes the removal lock or calls worktree removal. Real
archive hashes and RECEIPT.tsv are produced only on a later approved apply, before
each removal. A plan is not an archive receipt or a promise that apply will remove
anything; all runtime guards still apply. Existing `--dry-run` remains a less
complete eligibility report and is not the first-run approval artifact.

Ignored data is archived under the main checkout's `docs.local/worktree-archive/`.
Only ignored caches at known locations are disposable. Every docs.local subtree
and every non-cache ignored ancestor protects all descendants. RECEIPT.tsv escapes
backslash, tab, newline and carriage return. Special files are skipped and recorded
as `special`; FIFOs are never opened. A durable REMOVING row precedes deletion.

Exit codes: 0 = completed; 3 = completed with KEEP-unpushed; 4 = PARTIAL (a
budgeted run reached its deadline; see below); 2 = invalid input
or any per-repository failure. Each per-repo failure, including crashes with exit
1 or 7, is logged as an ERROR row with its original exit code and reason, and the
sweep continues with the next repository. The final exit is 2 if any repo failed;
2 outranks 3 even when another repo has KEEP-unpushed. The nightly wrapper maps
only 3 to success and preserves other failures. Shutdown signals and timeout kill
the prune process group before releasing the nightly instance lock.

### Nightly removal notices

Nightly cleanup posts eligible worktrees to the repository lead's inbox and
keeps them for at least 20 hours. A different path, Git admin directory,
creation time or HEAD, an intervening KEEP, or a notice older than seven days
requires a new notice. For a tree under `.worktrees/`, use `golems-keep.json`
as above. For T3, use `git worktree lock --reason "why" <path>`.
Configure `~/.config/golems/worktree-gc-notify.json` with
`{"inbox":"/absolute/path/to/existing/inbox","leads":{"sample":"@team"},"default":"@fallback"}`.
Add `"create":true` only for an outbox that a carrier takes away; otherwise a missing inbox fails the night.
Without that file, a night with a tree ready to go prints `NOTICE-SKIPPED` and keeps it. Any other delivery fault also fails the night.
Notice files live under `~/.local/state/golems/worktree-gc/`
(`WORKTREE_GC_NOTICE_DIR` overrides it). Explicit close and manual sweeps are unchanged.

### Nightly budget, PARTIAL and the resume cursor

The nightly finishes inside its time limit (`WORKTREE_GC_NIGHTLY_TIMEOUT`, default
3600 s) by budgeting rather than relying on the kill. Its soft budget
(`WORKTREE_GC_NIGHTLY_BUDGET`, default three quarters of the timeout, never more than
the timeout) is split. Nightly uses `--prune-plan --verdicts-only` to log decisions
without the manual TSV inventory. The plan must stop by the first third, and
`--apply` by the end. Each pass gets its deadline as `WORKTREE_GC_DEADLINE`. A budgeted
pass judges linked worktrees in sorted repository/path order. Before it starts each
worktree it checks the deadline. Once the deadline has passed it finishes the
worktree it is on, starts no new one, and logs
`PARTIAL: <done>/<total>, resumes at <worktree>` (`<repo>` when it stopped between
repositories). It then exits **4 = PARTIAL**. A pass may stop only after it has finished at
least one worktree or repository, so each night makes progress. Repositories with no linked
worktree skip the fetch and open-PR lookup in `--apply` as well as `--prune-plan`. Before
this, a prefix of empty repositories could outrun the whole limit before the first worktree.

Only `--apply` writes the resume cursor: an owner-only file (mode 0600, directory 0700)
at `~/.local/state/golems/worktree-gc/cursor` (`WORKTREE_GC_CURSOR_FILE` overrides it),
never under `docs.local`. The next night's passes start at the cursor, so the tail of a
large fleet is never starved behind trees judged every night. A pass that reaches the
last worktree completes the cycle: it exits 0 or 3 and apply deletes the cursor, so the
following night starts a new cycle. The plan pass reads the cursor but never moves it.
`--path` runs and runs without a deadline are unbudgeted and ignore the cursor.

PARTIAL changes no safety rule. The skipped worktrees are simply judged on a later
night, with every KEEP classification, the heavy-suite lock around archive/removal, the
single-instance lock and the pin checks unchanged. The nightly wrapper accepts 4 from
either pass. It exits 4, so launchd's last exit tells a resumable night apart from a
timeout. The notifier treats 4 as a non-alarm result: it writes
`worktree-gc partial removed=<n> receipt=<path>` when something was removed, and nothing
otherwise. The hard timeout (124, alarmed) stays as a backstop. It now means a single
worktree outran the whole remaining limit, which needs a look.

Apply's first pass reads one run-start snapshot of the `~/.agents`, `~/.codex`,
`~/.claude/{skills,hooks}` and `~/.golems` symlink targets, as `--dry-run` and
`--prune-plan` already did. Walking them live took 2-8 s per worktree on a Mac whose
`~/.codex` holds about 223,000 entries, and that alone outran the hour. The live-symlink
guard just before archive/removal still walks live, so a link made after the snapshot
keeps its worktree. `WORKTREE_GC_TIMING=<file>` appends per-helper-call and
per-worktree millisecond timings to `<file>` for measuring a slow night.

### Codex marketplace backups

Codex leaves `${CODEX_HOME:-~/.codex}/.tmp/marketplaces/marketplace-backup-<id>/` behind on
every plugin-marketplace refresh, each a full clone (one M4 had 213 of them, 39 GiB). Before
the worktree passes, the nightly runs `scripts/lib/marketplace-backup-gc.py`. It removes only
direct children named `marketplace-backup-*` that are real directories, older than the age
floor by mtime, and never one of the newest 3. The nightly floor is 2 hours. The
`com.golems.marketplace-gc` LaunchAgent runs the same step hourly with a 30-minute floor.
From the main checkout, install it with `launchd/install-job.sh com.golems.marketplace-gc`
(also included in `launchd/install.sh`). The job runs from the verified hooks-live pin and logs to
`docs.local/marketplace-gc-launchd.log`. Symlinks, files, other names and everything else under
the Codex home are left alone. The boundary is the resolved Codex home: the home itself (and
its ancestors) may be a symlink, while `.tmp`, `marketplaces` and every directory below them
are opened with `O_NOFOLLOW`.

Removal never works on a live name. A candidate must be eligible, with the same device and
inode, in the listing before and the listing after the open-file snapshot (so the newest 3
are recomputed from the current listing). It is then claimed by an atomic rename into a
private 0700 `.gc-quarantine-<pid>-<random>` directory inside `marketplaces`, and its identity
and age are checked again. A mismatch is renamed back (or, when its name is taken again, kept
in the quarantine) and logged. Deletion runs only inside the quarantine, through directory
fds with `unlinkat`/`rmdir`. Every child directory it opens must have the device and inode its
parent's listing showed, and before every unlink and rmdir it re-verifies the chain of
directory identities from the quarantine down; a mismatch stops that tree and puts it back.
A link inside a backup is unlinked and its target is untouched. The next run renames trees a
killed run left in a quarantine back to their names and removes the empty quarantine.

**Known, accepted limit** (lead ruling on #1453, review round 2). No lock is shared with
Codex. A process that renames a claimed tree back to its live name between the last
verification and an unlink can still lose that one file, because the open directory fd follows
the tree. Codex restores a backup only during the activation that created it (root-cause
analysis in openai/codex#32058). The 30-minute hourly floor assumes activations complete in
seconds. A delayed activation can still race the cleaner.

A backup is skipped while any process holds a file open anywhere inside it. The check is one
system-wide `lsof -n -P -F0pfn` listing per run (about a quarter of a second), parsed as
bytes in lsof's NUL/NL field framing and matched by path prefix. It covers files deep inside
the tree as well as a process whose cwd is in it. A recursive `lsof +D` over hundreds of
clones would cost far more, and the top-level-only `+d` would miss open files in `.git/`.
lsof escapes some bytes in names, so only names of plain printable ASCII (no space or
backslash) are matched, and any other old backup is kept and counted in a log line. The
listing must be well formed: on both Macs (lsof 4.91) a full listing exits 0 with empty stderr
and holds only `p<pid>` process sets and `f<fd>`+`n<name>` file sets. A nonzero exit, any
warning, truncated output, a timeout, any other field tag, a non-numeric pid, an fd outside
lsof's documented forms, a file set without its process or a name without its fd, or a listing
that does not show this process holding its lock file removes nothing during that run. That lock
proof shows the listing ran and saw this process. It cannot prove that a listing cut off
cleanly at a set boundary is complete.

The step runs before the worktree budget clock starts, under its own lock
(`<GC lock>.marketplace-backups`), so a long worktree night or a timeout cannot starve it and
it cannot eat the worktree budget. The hourly and nightly marketplace steps share that lock.
A busy lock skips only the marketplace step. The nightly worktree pass uses its own lock
and can run while hourly marketplace cleanup is in progress. Its soft deadline
(`WORKTREE_GC_MARKETPLACE_BUDGET`, default 600 s, monotonic inside the helper) is checked before lsof (skipped when under 2 s remain, and
never given longer than what remains), before each claim and before each entry inside a tree;
a tree cut off mid-walk is renamed back for a later run. A hard timeout
(`WORKTREE_GC_MARKETPLACE_HARD_TIMEOUT`, default budget + 30 s) kills the step's whole process
group, lsof included. The nightly worktree pass continues after a marketplace timeout.
The hourly job exits 124 on timeout and saves its output in a `marketplace-hourly-*.log`
receipt alongside the nightly receipts. Rotation keeps the newest 48 hourly receipts and
preserves any older receipts still held by running processes. The hourly job sends no
alerts. For a timeout or pin refusal, inspect its launchd exit status and
`docs.local/marketplace-gc-launchd.log`. `WORKTREE_GC_MARKETPLACE_LSOF` overrides the lsof path. The cleaner reports its counts in one summary line:
`marketplace-backups: removed=<n> kept=<n> freed=<GiB>GiB skipped_open=<n>`, plus a reason line
for a skip, a recovery, an error or a deadline stop. When the nightly run removes a backup,
its notifier line carries the count: `worktree-gc removed=<n> · marketplace-backups: removed=... receipt=<path>`.

Nightly holds `~/.local/state/golems/worktree-gc.lock` for single-instance
protection (`GOLEMS_WORKTREE_GC_LOCK` overrides it). Fetch, PR, status and live-cwd
scans run without the heavy-suite lock. Each apply archive/removal takes
`~/.local/state/golems/heavy-suite.lock` (`GOLEMS_HEAVY_LOCK`) exclusively and
nonblocking, retaining exclusion from suite slots without blocking their queue
for a whole sweep. A held suite lock produces a durable `KEEP-busy` row, even
under `--idle-hours 0`, and leaves its archive/removal for the next run. Failure to
open/acquire the lock keeps the candidate undetermined. Only the removal parent
holds the descriptor; archive/git children cannot retain it. Dry runs and prune
plans never acquire it. The original whole-sweep exclusion (ccb66f4d) avoided
competing with heavy suites; scans need no suite exclusion.

Every scan writes `docs.local/worktree-gc/last-run.{json,md}`, including ERROR
rows for failed repositories. `latest.{json,md}` is the last FULL scan, complete
or partial, including scans that exit with an error. Scoped runs (`--repo`,
`--path`, `--prune-plan`, or `--sweep --root`) never change `latest.*`. Reports include `status`,
`error_count`, and an error `stage` on ERROR rows. Lookup failures remain exit 0
with `status=partial`; processing failures exit 2. Markdown is replaced first,
then authoritative JSON, each via a temporary file and rename. Compare the shared
`generated_at` to detect reads across publication. A publish failure exits nonzero
with `report publish failed` and cleans temporary files. EXIT reporting cannot
cover SIGKILL. Per-run `.repo-state` and `.repo-stderr` scratch files are removed
on exit.

Nightly GC runs the pinned `$HOME/Gits/golems/.worktrees/hooks-live` copy and refuses
an unverified pin, logging its SHA. Verified means an unmodified published master
commit at or after `GC_MIN_SAFE_SHA`, not necessarily the latest commit. Raise the floor with every GC safety fix.
Every run logs how many commits the pin is behind the fetched origin/master
(or that lag is unavailable); there is no hard freshness limit. The full remote
ref is authoritative, even if a local branch has the same short name.
An outside wrapper re-execs the verified pinned wrapper so its library and GC
come from the pin. A `GOLEMS_WORKTREE_GC_PIN_ROOT` override emits a WARNING with
its path, including on refusal.

The default completed-run reports now live in the pin's `docs.local/worktree-gc/latest.{json,md}`
(unless `WORKTREE_GC_REPORT_DIR` overrides that location).
Refused nights are visible in the launchd log (`StandardErrorPath`),
rendered as `@GOLEMS_ROOT@/docs.local/worktree-gc-launchd.log`; they do not update
`latest.*`. Inspect that log to detect a pin that keeps refusing.
Verification can still race a concurrent `install-hooks --update`; the installer
does not take the nightly lock.

Tests build independent repositories (optionally under worktree-local docs.local) and guard every GC invocation against
leaving the fixture root. Never probe `--apply` on a real repository. Installation
and launchd loading belong to the lead after review and merge.

Known limits retained from R2: a writer can race between archive and removal; a Git
removal failure can leave a partially removed, unregistered tree. Failed archives
can leave partial destinations that require manual inspection.

## Temporary disk health reporting (#710)

Per orc/Etan's 2026-10-07 ruling, `disk-free-floor` has
`report_only: gc-success-on-both-macs`. It measures Available via
`brainlayer disk --json` and counts the GC's guarded REMOVE plans. Per Etan's
2026-10-26 ruling, the disk alarm floor is 50 GB Available
(decimal GB, 1 GB = 1,000,000,000 bytes); the worktree ceiling remains 25.
The report names Available and free now. If the bounded probe is unavailable,
it checks raw free-now bytes with an explicit "free-now only; purgeable unknown"
label and reports Available as unknown. Worktree creation separately retains its
immediate-allocation floor configured in GiB; its refusal displays both measured
and required capacity in decimal GB. An unhealthy completed measurement remains
`FAIL` in the health cell and `WARN (report-only)` in the table; it alone cannot fail the aggregate.
Healthy data remains PASS. Missing, invalid, contradictory or failed source/plan
measurements fail the aggregate. Other rows remain enforced. The explicit warning
measurement travels in the head-bound verdict; the consumer validates it instead
of claiming all four real rows passed.

Enforcement resumes only after the lead has durable proof of one successful real
GC run on BOTH the MBP and M1. Merge, installation, a dry-run or a prune plan does
not satisfy that milestone. Completed apply/nightly exit 0, absence of a FAILED
marker, zero REMOVE plans or zero eligible lanes also do not qualify. Restoration
checklist:

- Retain a receipt per host: host identity, full installed GC commit, actual apply
  command, start/end timestamps, exit/completion disposition and full durable audit
  log, verified archive receipts and all KEEP/failure data.
- Each host must have a successful, complete authoritative current-session census
  covering all live lanes on that host. Retain coverage evidence bound to that host
  and the actual run, showing all live lanes covered. An incomplete process list
  or T3 lookup cannot prove this. There must be no process or T3 census
  KEEP-undetermined rows, and actual nonzero lane removals with matching
  REMOVING/REMOVED audit rows and verified archive receipts. There is no
  zero-removal exception.
- The lead verifies these conditions and containment on each host and links both
  receipts in the restoration PR. Neither host may be inferred from the other.
- Remove only this row's `report_only` field in a normal reviewed commit, retaining
  its measurement, thresholds and history. Do not turn a low-disk result into PASS.
- Rerun the current-head tables/consumer checks: unhealthy health blocks the
  aggregate again; source failures and unrelated failures must still block.

Nightly can complete with exit 0 even when a failed process check keeps every
lane. Such a run cannot count as restoration evidence. The row stays report-only
until BOTH qualifying host runs are proved.

The report-only condition changes merge gating, not the creation floor or any
permission to delete. Real GC, activation and installation remain lead-owned.

### List-run proof snapshots

Read-only runs capture live skill/hook symlink targets once. An independent
startup cwd-only lsof view retains the 90% process-coverage rule for ordinary
liveness checks. A separate strict full open-file snapshot serves T3 proofs;
its failure is categorized as `open-file-snapshot-unavailable`. They read the T3 database in one read transaction,
retaining only bound threads, project roots, enabled schedules, and unfinished
state for bound threads in a compact run-local database beside the log. Missing
or failed proof inputs keep affected candidates undetermined; a failed full-file
capture does not replace the independent cwd view. Probe diagnostics stay in the run log. A validated census
with no linked worktrees skips remote lookups because there are no candidate
verdicts to prove. Prune plans reuse the initial remote refresh per repository;
its network commands have a 45-second deadline and fail closed on timeout.
Apply retains fresh remote rechecks before removal. Per-run database, open-file
and symlink snapshots are removed on exit; plan tables and audit logs remain.

These snapshots describe the plan's observation time. `--apply` clears snapshot
inputs and retains the fresh per-candidate and post-archive removal proofs.
A plan is not permission to remove a tree using stale observations.
### Nightly release pins and notifications

The nightly wrapper also accepts the active `~/.golems/current` release under
`~/.golems/releases`. It verifies the installed receipt's full commit, version
and manifest hash, every manifest file's checksum and mode, and refuses symlinks
or unmanifested files in scripts. The main checkout's fetched origin/master must
contain that commit, which must include the archiver safety floor
`c2fb389974ebc18df088a28e08f011220edd2b8f`. Worktree pin checks remain in place.
This verifies installed integrity, not independent publisher authentication.

Every admitted run captures a dated plan followed by apply output in
`~/.local/state/golems/worktree-gc/nightly-*.log` (override with
`GOLEMS_WORKTREE_GC_RECEIPT_DIR`). Apply repeats its own safety checks.
Set `GOLEMS_WORKTREE_GC_NOTIFY` to a private inbox path in the installed plist
to opt in. One small O_APPEND write reports the removal count and receipt path
when anything was removed (prefixed `partial` on a PARTIAL night); raw failures
other than 0, 3 or 4 append one ALARM, including refused pins and timeouts.
Zero-removal successful or PARTIAL nights stay silent.
The inbox parent must already exist. Notification write errors are logged.

Release rows are also checked against the claimed commit's Git blobs and modes
in the main checkout. The generated release package.json must equal the
release builder's runtime dependency projection of that commit's package.json.
Stray `__pycache__/*.pyc` files are refused, including manually generated bytecode;
they require investigation and cleanup before the next run. The wrapper prevents
its own Python processes from generating bytecode. All GC logs, journals and
reports go to the main checkout's docs.local, including for release pins.

On a release-only host without the hooks-live symlink, configure the installed
plist's ProgramArguments wrapper and WorkingDirectory under `~/.golems/current`,
and set `GOLEMS_WORKTREE_GC_PIN_ROOT` to that absolute current path in its
EnvironmentVariables. The override warning is intentional. The default hooks-live
symlink to current also works. The notification inbox may itself be a symlink.
Plan exit 3 means completed with KEEP-unpushed and still proceeds to apply.
TERM, INT and HUP are forwarded to the supervisor, which kills the GC process
group and reaps it before releasing the lock and emitting the alarm.
