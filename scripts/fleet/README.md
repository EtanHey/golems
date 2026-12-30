# Ratchet inbox relay

Hourly relay: alert the guarded paths' owner on new red causes, remind daily, clear once,
and warn 48 hours before report-only expiry. Uses ambient gh and batch SSH;
no credentials are written or included in posts; raw run-log excerpts are never relayed. `node scripts/fleet/ratchet-inbox-relay.mjs --dry-run`
fetches origin/master and prints due/pending posts without delivering or changing state.

State is outside the checkout at ~/.golems/ratchet/inbox-relay-state.json.
Pending posts are persisted before delivery; failed SSH appends a local OUTBOX copy
and retries from state next hour. OUTBOX is an audit fallback, not a second queue.
An ambiguous remote failure or crash after append can duplicate a post (at least once).
The relay records its PID and process start time. It recovers a missing or
reused owner immediately and reports recovery in the next health post.
Live, unreadable-owner and empty legacy locks expire after 90 minutes.
A skipped run prints one line to stderr. The relay uses `ps` for identity
and Python 3's `fcntl.flock` to serialize removal of the observed lock.
If either helper fails, delivery can continue and the run counts as a
failure. Without a start time, an abandoned lock can take 90 minutes to
expire. Without Python, takeover waits for expiry and the identity check
and removal are separate. Two simultaneous contenders can then race.
The holder removes leftover lock candidates older than a day.
Consecutive failed runs are counted in state. After three
or more failures, the first successful run reports the count, start time and safe stage name. Failures never echo command stderr.
The first-observed time is local; the original scheduled run URL is retained.

Copy ratchet-relay.example.json to ~/.golems/ratchet/relay.json and set
owner.name, owner.inbox, owner.host, escalate and localOutbox for the operator environment.
The relay reads this path first; only when it is absent does it read the old
~/.config/golems/ratchet-relay.json as a read-only fallback. An invalid new file
fails closed. The relay never writes either config. Never move or modify the old
file: other fleet jobs still read it. Keep the required legacy sshHost/remoteInbox
fields in the new config for queued legacy posts.
The owner receives RED, STILL RED, GREEN, WARN and recovery-health posts. Use
`host: "local"` for a local append, otherwise a batch SSH host. Each inbox must be
an absolute path. The escalation route must name `orc`. A RED strictly older than
24 hours also reaches orc, then at most once per 24 hours; its GREEN reaches both.
The incident age starts at the first local observation of its cause.

Legacy configs with sshHost/remoteInbox retain their destination and scheduling,
with a one-time health note that the owner is not configured. Already queued
legacy posts keep that destination after migration (the escalation route is the
fallback). New pending posts carry their route; successful route batches are
removed before trying another route, so an escalation failure does not replay a
successful owner append. Ambiguous delivery can still duplicate that batch.

Every routing change (owner name/inbox/host, escalation name/inbox/host, or
selected config path) posts a single ROUTING line to each distinct old and new
orc destination before any other post. The first run after upgrade also announces.
State stores the canonical routing fingerprint only after all notices are delivered.
Notice destinations are pinned in a separate durable queue; a failure blocks other
posts and retries only the undelivered destinations next run, even if config changes
again. A legacy SSH alias named `local` remains distinct from an explicit local
append, including in the fingerprint and destination deduplication. Ambiguous SSH
failures can duplicate a notice, like other posts.

If the previous escalation host stays unreachable, the relay holds every post
behind the pending ROUTING notice. To abandon delivery to that old destination,
stop the relay, back up ~/.golems/ratchet/inbox-relay-state.json, and remove both
top-level keys `routing` and `routingChange` from that state file, preserving
`pending` and all other keys. On restart, the relay re-announces to the new
escalation inbox only; the old inbox will not receive that notice.

The state file lives in the same agent-writable directory as the config, so the
notice catches honest routing edits, but an agent that rewrites both files could
forge the recorded routing and suppress or fake the notice.

At install time create the owner's inbox, if absent, with a one-line Markdown
header. This change does not edit or install the private config.

There is currently no receipt age expiry in live-freshness.mjs/check-comment.mjs:
a valid live receipt remains current until the guarded head changes. The
120-minute grace belongs to a new guarded merge. A receipt that carries a dated report-only allowance can become invalid at that
allowance's deadline. The relay validates the current receipt now and at each
future allowance deadline using the same freshness validator; if it becomes
invalid within 24 hours, it warns the owner once per receipt content/update.
Receipts without a timed allowance have no predictable stale date and produce
no advance warning. No new TTL is introduced. The existing 48-hour report-only
row warning is separate. Config must stay
outside the repository. Missing or invalid config fails the run and increments self-health.

After merge, the lead installs on the designated runner from its updated root checkout:

```sh
mkdir -p "$HOME/.golems/ratchet" "$HOME/Library/LaunchAgents"
launchd/install-job.sh com.golems.ratchet-inbox-relay
```

Requires /opt/homebrew/bin/node, authenticated gh, and an ssh host configured in ratchet-relay.json.
Run offline checks with
`node --test scripts/fleet/ratchet-inbox-relay.test.mjs`.

## Default-branch alerts

Budget about 12 read-only `gh api` calls per tick for a busy repository
like golems. For example, a full page with successes for seven of 16
workflows costs three calls (metadata, completed pushes, workflow list)
plus nine history reads. Each already tracked failure still visible on
that page saves one of those nine reads. Absent workflows and those with
only inconclusive results still need history. Each open or candidate red with
a workflow path adds one contents read. Each new red adds a jobs read.

The template wakes the relay every 15 minutes with `--scheduled`. The
hourly ratchet becomes due after 55 minutes to allow timer jitter. Manual invocations still
check the ratchet immediately. To enable push alerts, add this field to the
private relay config alongside the existing `escalate` route for orc.
Omit it to make zero watcher requests. All five routes are required.

```json
{
  "redMain": {
    "shared":     { "name": "fleet", "host": "relay.example", "inbox": "/srv/fleet.md" },
    "golems":     { "name": "oak",   "host": "local", "inbox": "/srv/oak.md" },
    "brainlayer": { "name": "elm",   "host": "local", "inbox": "/srv/elm.md" },
    "voicelayer": { "name": "ash",   "host": "local", "inbox": "/srv/ash.md" },
    "tokenlayer": { "name": "yew",   "host": "local", "inbox": "/srv/yew.md" }
  }
}
```

The newest completed push with a decisive result wins per workflow ID.
Timeouts, startup failures and action-required results count as failures
because the check could not finish successfully without intervention or a
retry. Running, cancelled, skipped and neutral runs leave the result alone.
The lead and shared inbox each get one RED and one GREEN per observed spell.
Both `since` and the two-hour STILL RED threshold use the first failed
run's latest attempt start time, falling back to creation time if absent.
If first observed after a rerun, the spell dates from that rerun. A 40-minute
failure therefore leaves 80 minutes until escalation, sent once to orc on
the first eligible poll. Later edits and reruns do not reset the clock.
Old saved dates are corrected when the original run is visible again.
Only a successful newest result clears
the spell. Confirmed removal or disablement sends `CLOSED: workflow removed`
instead. If the default branch workflow clearly lacks a push trigger, old
failures cannot open a spell and an open one gets one
`CLOSED: workflow no longer runs on pushes`. Unreadable files and uncertain
syntax keep alerts enabled. Branch and tag filters still count as push
because the watcher does not evaluate patterns. Alerts include the workflow
file when available. Shortened examples:

```text
### red-main → @oak — golems RED Build | lint | since 2026-11-12T00:00:00.000Z | abc123… | https://github.com/example/golems/actions/runs/10
### red-main → @orc — golems STILL RED Build | lint | since 2026-11-12T00:00:00.000Z | abc123… | https://github.com/example/golems/actions/runs/10
### red-main → @oak — golems GREEN Build | lint | since 2026-11-12T00:00:00.000Z | abc123… | https://github.com/example/golems/actions/runs/11
```

The first visible bad run supplies the time, commit and up to eight failed
job names from its first 100 jobs. GREEN links to the success. Names are
limited to 80 characters. The watcher never requests logs. Two consecutive
failed reads send orc one `READ FAILED twice` line until a good read resets
the count. A failed required read discards all changes for that repository.
The optional contents lookup is exempt. Watcher
posts have their own durable queue with pinned destinations. A failed append
holds later posts for that destination and retries next tick. Each queued
line records one local outbox copy across retries.

With fewer than 100 runs per page, four green repositories cost eight
watcher reads, separate from hourly ratchet work. A repository with an open
or candidate failure adds one inventory check. With workflow paths available,
one new red in each costs 20 calls overall, then 16 while unchanged (84
over five ticks). Each list is bounded at 100. At most 100 histories,
100 workflow files and 100 jobs reads bring the upper bound to 303
calls per repository. Reads have a 60-second budget
per repository plus the last in-flight request (10 seconds). More than 100
listed workflows fails the read. A spell extending beyond the history window
uses the earliest visible failure until cleared. A failure that starts and
clears entirely between polls can go unseen.

The same relay checks up to ten owned repositories per tick, skipping forks and archives and refreshing the list daily.
Three consecutive unsuccessful scheduled runs on the default branch alert the shared inbox and any configured repository lead once, counting cancellations and ignoring skipped, neutral and stale runs.
The relay checks workflow status in the same visit only for open or prospective alerts, so disabled or removed workflows stay quiet and open alerts get one GREEN or CLOSED update.
Re-enabling a workflow can trigger RED immediately if its last three qualifying runs failed before it was disabled.
Only the newest 100 scheduled runs per repository are read, so a busy timer can hide a rare one.
Every key under `redMain` must be a valid route, and a route named after a repository also receives that repository’s timed alerts.

Offline replay: `node --test scripts/fleet/red-main.test.mjs scripts/fleet/timed-workflows.test.mjs`.

## Disk keeper

`disk-keeper.py` is the one job that watches free space, the same on both Macs. It needs
no model. launchd runs it every 30 minutes from the installed release
(`~/.golems/current/scripts/fleet/disk-keeper.py`).

| | Disk over 1000 GiB | Smaller disk |
|---|---|---|
| Work line | 60 GiB | 45 GiB |
| Alarm line | 40 GiB | 25 GiB |

At or above the work line it logs one line and stops. Free space is `statvfs` `f_bfree`,
which leaves out purgeable space. Below the line it does this until free space is 10 GiB above the
work line or 10 minutes have passed:

1. It runs `uv cache prune`. A running uv decides through its own lock: the prune waits 30 seconds
   for it, is never forced, and is otherwise left to the next run.
2. It writes the candidates to a manifest and previews them with `scripts/guarded-remove`.
   Caches go in one manifest, and each worktree's build output in its own. At most 3 of the
   10 minutes go to looking.
3. It takes the ELIGIBLE rows, largest first. Each row gets a second manifest of its own,
   a preview, and an apply with that preview's id. One row at a time, because apply
   refuses its whole manifest when one row changed. Right before applying a build-output row,
   the keeper repeats the worktree checks below, including the walk, and checks the lock and
   KEEP marker again after the walk and merge lookup. It logs the seconds spent per row.
   These checks share the original 10-minute limit.

Nothing new starts after the 10 minutes, and every `git`, `gh` and preview gets only the time that
is left. A run that ran out of time says so in its log and names what it did not get to.

A removal that has started is never stopped. It has no time limit, and it runs in its own session,
so ending or reloading the job leaves it alone. It holds the job's lock until it is done, so no
other run starts beside it. The next run reads its receipt and reports it. When the lock has been held for
more than 3 hours, one inbox line a day names what is being removed and the free space: the run that waits
for the removal sends it, or the next run when that one has ended.

What was freed is read from the disk, not added up from the sizes. After a run that freed less
than 1 GiB, the next cleaning is 6 hours later, or when another 5 GiB is gone. Free space is still
read every 30 minutes.

A removal is not a heavy job: the run takes no `heavy-run` slot and has no load limit, so a
busy Mac is cleaned too. launchd runs it at background priority instead (`ProcessType`
Background, `LowPriorityIO` and `Nice` in the plist).

The remover decides what goes. The job offers only kinds `cache` and `build-output`:

- **Caches:** npm, pip, Yarn, node-gyp, Playwright's browsers, Xcode's DerivedData, and
  `worktree-checkouts` and `pull-requests` under `~/.t3/caches`. The remover's closed list does not have Yarn, node-gyp,
  Playwright or the two T3 folders today, so it refuses those and they stay.
  Bun's cache is not offered: a removal that stopped halfway leaves a package folder that bun takes for complete.
- **Build output:** folders named in `scripts/lib/trim-build-output-names.txt`, and folders
  directly inside `.build.noindex`, in a registered linked worktree under `~/Gits`. The
  worktree must be on a branch, clean, unlocked and without a KEEP marker. Nothing in it changed
  for 24 hours, and its branch is merged: by a merge commit on the default branch, or as
  the head of a merged pull request (`gh`). Worktrees under `~/.t3` are not offered,
  because the remover refuses build output there. The repositories `brainlayer` and `voicelayer`
  and anything in a `docs.local` are never offered.

It sends one inbox line when a run freed 1 GiB or more, or when free space is below the
alarm line after the run. The alarm repeats after 6 hours, or when another 5 GiB is
gone. A cleanup report between alarms leaves the alarm time and free-space reading unchanged.
The alarm starts afresh once free space was at least 2 GiB above the alarm line at any point in a run. The line names the
Mac, free space before and after, what was freed, swap in use and the five largest folders
of the home. Those folders get 45 seconds in all, and a size reads "at least" when it was cut
off or left something out. Folders that make macOS ask for access (Desktop, Documents,
Downloads, Pictures, Music, Movies, iCloud Drive, app containers) are not measured.

The inbox comes from the relay config: `~/.golems/ratchet/relay.json`, or else
`~/.config/golems/ratchet-relay.json`. The line goes to `escalate`, or to `sshHost` and
`remoteInbox` when that is absent. With no config it is only logged. A line that could not
be sent goes out with the next run. The same file can change the constants on that Mac:

```json
{ "diskKeeper": { "workGiB": 60, "alarmGiB": 40, "intervalMinutes": 30 } }
```

Each is a number above 0. The alarm line may not be above the work line, and the interval is at
least 5 minutes. A value that breaks a rule is named in the log, and the default is used.
`intervalMinutes` is read by the installer, which prints the interval it used. Install the job again
after changing it.

A step that fails is logged by name, and the free-space line still comes. Log, state, lock and
manifests are `~/.golems/fleet/disk-keeper*`. Past 1 MiB the log becomes `disk-keeper.log.1`, the one
older copy. The lock lets one run work at a time. The kernel drops it when the run and any removal it
started have ended, so a dead run never blocks the next one.

```sh
~/.golems/current/scripts/fleet/disk-keeper.py --dry-run   # previews only, whatever the free space
launchd/install-job.sh com.golems.disk-keeper              # or launchd/install.sh, from the root checkout
launchd/install.sh --status                                # installed, current, loaded? last run and exit status
```

The release must carry the script before the job is installed. `--status` says
`its script is missing` when it does not. Both installers remove `com.golems.disk-guard`, the job
this one replaces, and `--status` names it while it is still there.

Tests: `python -m pytest scripts/tests/test_disk_keeper.py -q`, as CI runs them, or without pytest
`python3 scripts/tests/test_disk_keeper.py`. They use a synthetic home and the real remover.

## Worktree sweeper

It runs hourly via the adjacent launchd template. The separate guarded hook
installer integration installs and drift-checks it; do not copy configs
from a checkout. It needs no LLM or scheduled agent session.

`fleet-runtime.mjs` and the sweeper still read only
~/.config/golems/ratchet-relay.json. Their routing is not covered by the relay's
ROUTING notice. Do not remove the old config file after moving the relay to its
new path.

That old config may additionally contain `repoRoots` (absolute paths). Defaults
scan ~/Gits and ~/.t3/worktrees.

Sweeping fetches origin before eligibility checks, protects root/locked trees,
hidden index flags, detached trees, missing upstream/default refs, dirty files,
unpushed commits and ignored data outside docs.local and configured output directories.
Only ignored, entirely untracked output directories are pruned after 12 idle
hours. Removal also requires 12 quiet hours and the latest branch PR to be merged,
with HEAD equal to or an ancestor of its recorded head SHA. Default-branch
ancestry alone never admits removal; pruned upstream refs do not block a proven merge.
Merged trees first use the shared closeout archive and stack checks described below.
Open stacks retain source/docs; quiet, inactive regenerable output may still be cleaned.
The PR list is fetched once per repository per sweep, using paginated NDJSON
(`gh api --paginate --jq`, without `--slurp`) before local admission checks.
No force removal. Freshness is a full recursive mtime scan without symlink
traversal. Git state is rechecked immediately before deletion. This does not
fence an external process starting a write after that check: rollout requires
the lead to assess this remaining concurrency limitation before enabling.
Untracked ignored build contents are treated as regenerable by contract.

State, locks, logs and default OUTBOX live under ~/.golems/fleet. Missing config
still collects alerts into OUTBOX and returns exit 1. Pending posts retry until
SSH succeeds (ambiguous delivery can duplicate). Self-health failures are counted
and logged. Locks older than 90 minutes are recovered and reported in the next post.
The first successful delivery after three or more consecutive failures reports
the failed-run count once. Replacement locks are preserved by inode checks. OUTBOX is an audit copy, not a separate queue.

Offline verification: `node --test scripts/fleet/cleanup.test.mjs scripts/fleet/ratchet-inbox-relay.test.mjs`.
Fixtures use real local repositories under ignored docs.local and remove only
their own test directories. No production sweep/install is part of this test.
## Worktree closeout

Run `node scripts/fleet/worktree-closeout.mjs <worktree-path> --json` to close a
registered linked checkout. Root checkouts, locked worktrees, dirty state and
commits without pushed or merged-PR coverage are refused. Fetch remote
refs before using this tool when freshness matters. Removal queries GitHub PR state
with authenticated `gh api`; unavailable or invalid PR state refuses removal.

Closeout keeps a clean pushed unmerged worktree without error. Removal requires
a merged latest PR, matching/contained HEAD, 12 quiet hours, safe output preflight
and no live process cwd/open files under the path. Before removal it copies its untracked
`docs.local/**` into the primary checkout's ignored
`docs.local/worktree-archive/<encoded-branch>/`, verifies each file's SHA-256 and
size and rechecks the full source inventory, then unlinks the originals. Tracked
files are never moved. A sibling `.receipt.json` records HEAD, paths, sizes and
hashes plus PR number, branch, head SHA, worktree path and thread id if known.
Copies and the manifest are fsynced and read back before unlinking. The single
`archiveConvention` policy in worktree-preservation.mjs controls destination and manifest fields. Existing destinations get `-2`, `-3`, etc.;
the receipt reports the collision. Symlinks, special files, nested repositories
and unsafe archive directories refuse archival. No files means no archive.

The complete paginated PR history identifies open descendants (even through
merged intermediate PRs) and an unmerged non-default base. Any open stack keeps
the tree and prints `kept: stack <PRs> open`; a closed unmerged or unknown base
also retains it. Once the full stack merges, ordinary quiet closeout applies.
The sweeper and CLI remove only PR-proven merged trees. The sweeper uses the same archival path.
Receipts report moved file count/bytes, destination, removal and registration
absence proof. Git state is rechecked before removal; external writers remain
subject to the concurrency limitation above. This is local preservation, not a
Brain Drive upload or native rollout receipt.

Build directories are removed recursively by basename, without following
symlinks. The defaults are `.build.noindex`, `node_modules`, `.test-tmp`, `dist`,
`.build`, `target`, `__pycache__`, `.next`, and `.venv`. A worktree-local
`.golems-closeout.json` can add names with `{"outputs":["build-cache"]}`.
Tracked files and nested repositories in those directories cause refusal.
The receipt reports logical file bytes removed, not APFS physical space reclaimed.

`<path> --keep "review pending"` cleans build output and retains the checkout.
The reason is stored in the common Git directory, keyed by checkout, HEAD and
status; a changed HEAD or dirty status invalidates it. Keep is an explicit
exception for dirty or unpushed worktrees too. It does not alter their source.

### Keep a worktree until a deadline

Run this from the root of the linked worktree. Set `who` to your name or
worker lane, `why` to what still needs the checkout, and `expires` to a UTC
deadline in `YYYY-MM-DDTHH:MM:SSZ` form. This macOS example sets a hold for
three days.

```bash
admin="$(git rev-parse --absolute-git-dir)" &&
  expires="$(date -u -v+3d '+%Y-%m-%dT%H:%M:%SZ')" &&
  printf '{"who":"release worker","why":"QA needs this build","expires":"%s"}\n' \
    "$expires" > "$admin/golems-keep.json"
```

The marker lives in that worktree's private Git directory, outside Git's
tracked files, and survives commits and branch switches. Nightly GC, the fleet
sweeper, ordinary closeout and lifecycle retirement retain the checkout and
its build output while the marker is active. T3's own worktree cleanup does
not read the marker.

The collectors report the reason and deadline. An expired marker is reported
and normal eligibility rules resume. A deadline more than 14 days away counts
as malformed and keeps the worktree with a nightly warning while the deadline
is out of range. An unreadable or otherwise malformed marker, including a
symlink or a file larger than 4 KiB, also keeps the worktree and emits a warning.
Update the marker to extend the hold, or remove that file to end it early.

`--triage <repo> --json` lists all registered worktrees, their state, commit and
filesystem timestamps, logical size, branch and retained reason. Dirty takes
precedence over unpushed; both booleans remain visible. Exit 3 means at least one
unresolved dirty/unpushed worktree has both timestamps older than 48 hours.
An unavailable checkout also needs resolution. Offline triage leaves clean
remote-covered work as pushed-clean: it does not fetch PR rows or infer merged
from default-branch ancestry.

`--bundle <worktree-path>` snapshots HEAD/all refs into a verified Git bundle,
a binary HEAD diff, untracked non-ignored files and a receipt in primary docs.local.
It retains the worktree and dirty source state; removal uses ordinary merged/quiet
admission separately. Other ignored private files refuse ordinary CLI removal,
using the same full inspect() as the sweeper. Output preflight runs before any
note moves; final full inspection runs after output cleaning, then preserveDocs
runs immediately before non-force removal. Branch deletion is non-force only.

## Sweeper enable assessment (lead gate, no enablement by this change)

Recursive `lsof +D` checks cwd/open file references before mutation; no matches
must be a complete successful scan. Errors/timeouts retain the tree. It scans
files and process descriptors, up to 60 seconds per call: twice for removal,
once for output-only cleanup. Large trees may make that cost material. The
snapshot does not fence a writer starting afterwards; quiet age is not a lease.
Before enabling, the lead must verify ownership/consumer/session releases and
managed-root policy, prevent new writers through the removal interval, approve
the archive destination/custody convention and capacity/fsync support, verify
correct authenticated GitHub repository resolution and fresh refs/PR evidence,
and obtain routed review, M4 Mac-table and installed-job receipts. This PR does
not install or enable the hourly job. The default gh repository may resolve to a
fork parent (review m5); a failed copy can leave an unreceipted partial archive
that the next attempt suffixes (m6). Both remain assessment limitations.

Tests: `node --test scripts/fleet/worktree-closeout.test.mjs` (real temporary Git
repositories and a local bare remote, no network or credentials).
Run `node --test scripts/fleet/*.test.mjs`; GitHub PR
and stack responses are raw API pages: the fixture checks gh argv and runs real jq.
Tests cover all merge strategies, deleted remote branches, fresh/no-PR retention,
network and cleanup interleavings, lsof holds, caching and fsync failure.
