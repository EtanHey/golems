# Heavy suite queue

Golems queues guarded CI rows and touched suites together. GitHub runs the full suites when the PR is ready. The following example is for other repositories that queue a package suite (omit `GOLEMS_HEAVY_PRE_PUSH=1` in release hooks):

```sh
if command -v git >/dev/null; then unset $(git rev-parse --local-env-vars); fi; HS="$HOME/Gits/golems/.worktrees/hooks-live/scripts/hooks/heavy-suite.py"; if [ -f "$HS" ] && command -v python3 >/dev/null; then GOLEMS_HEAVY_PRE_PUSH=1 python3 "$HS" -- bun run test; else echo "heavy-suite: helper missing; running unqueued" >&2; bun run test; fi
```

Clear Git’s local environment first: inherited hook variables can redirect fixture commits into the real repository and alter its HEAD or `core.bare` config.

The helper comes from the installed, pinned hooks-live tree, moved only by
`install-hooks.mjs --apply --update`. There is no dev-checkout fallback.
Already opted-in repositories must update their hook line to use this path;
updating golems alone does not rewrite their hooks. `install-hooks.mjs --status`
reports helper availability without installing it.

Nightly worktree GC also runs the pinned hooks-live copy and refuses an unverified pin, logging its SHA.

Replace `bun run test` in both branches with that repository's existing suite.
For the skill suite, use `bash scripts/ci/run-skill-tests.sh`, retaining its environment requirements
(including isolated TMP_BLOCK_LEDGER). This wrapper installs no hooks itself.

By default, opted-in commands for the same OS user share three slots:
`~/.local/state/golems/heavy-suite.slot{0,1,2}.lock`.
`GOLEMS_HEAVY_SUITE_SLOTS` changes capacity (clamped to 1..8; invalid input uses 3).
Configure the same capacity for all participants. `GOLEMS_HEAVY_LOCK` remains a
namespace override: `/path/suite.lock` produces `/path/suite.slot0.lock`, etc.
Cooperating callers register in arrival order in the sibling `suite.lock.queue`
directory before load and memory checks. Only its head may acquire a slot, and
the next waiter may take another available slot as soon as the head acquires.
Returning callers register at the tail. Catchable cancellation and expiry remove
the caller's ticket. Later admissions remove stale tickets after a PID and
native birth-token check, while an unreadable identity keeps its place.
To recover an abandoned ticket that the queue cannot verify, confirm its PID
and birth identity no longer belong to a waiter, then `rmdir` that exact ticket directory.
The queue guard is held only for registration and the slot attempt. Keep its
file and directory in place while schedulers are active.

Kernel ownership is authoritative. The wrapper and private gate write the
holder PID and native `pid_start` under the acquired slot lock. Waiters label
stale or unverifiable records as such. Never delete
slot files: a new inode could allow overlap. Each new holder also holds LOCK_SH
on the legacy `heavy-suite.lock` namespace file. Shared legacy locks allow new holders to coexist and exclude old LOCK_EX
holders in both directions, so pin updates need no fleet drain. The new helper
does not rewrite legacy metadata while holding a shared lock.
Older callers and GC continue to coordinate through physical locks.
Candidate trees from before the FIFO change run the older private gate when
the ratchet invokes `local-run.sh` and remain outside FIFO until rebased.
Manual heavy-lock holders remain outside FIFO until they release their locks.
The private regression installer gate uses this same semaphore; the ratchet's
`GOLEMS_HEAVY_LOCK` override continues to select the real user's namespace.

Never wrap `install-hooks`, `post-merge-live` or `local-run` in an outer heavy-suite
lock or wrapper: their installer takes a suite slot itself, and rejects running in
one with `run installer outside an existing heavy suite`. Run them plainly
(detached if needed), or inside `heavy-run`. `GOLEMS_HEAVY_SUITE_HELD` is only
for `heavy-suite.py`'s own children; exporting it is not a workaround.

### Inside the line (`--in-line`)

On a Mac with the heavy-run line, a push, `local-run.sh`, `post-merge-live.sh`,
`live-rows.sh` and `prepush-touched.sh` each hold one line slot for their whole
run, through `scripts/hooks/in-line.sh` and `heavy-suite.py --in-line -- <command>`.
Started inside a line slot, they run in that slot. Started inside a suite slot on
such a Mac, they are refused at once: nothing in a suite slot may wait for the
line. `--in-line` without a command exits 0 when no slot is needed: the machine
has no line, or the caller proved a held line slot. The M4 has a line when its gate script exists, the M1 when `heavy-run`
is installed in hooks-live. Other machines run the command as it is.

The lock order is line slot, shared side of `heavy-suite.lock` (held for the whole
`--in-line` job, so worktree GC stays out), then a suite slot. A job that holds a
suite slot never waits for the line. The private gate inside a line slot takes a
suite slot without the load check and without waiting for its turn in the suite
queue: the first waiter there may be waiting for the load of that very line job.

`GOLEMS_HEAVY_HOME` tells such children where the outer receipt is, because the
Mac table gives its installer a scratch HOME. It proves nothing by itself.

An `--in-line` job is never stopped by a limit, because it may be in the middle of
an install. Over 8 GiB (`--limit-gb`) or its `--timeout-seconds` it gets one
warning line each and goes on. Inside `heavy-run` that outer job's limits hold.

A wait that runs out prints `WAIT EXPIRED` with the place, what held it up and what
to do, and exits 75. The private gate, the installer, `local-run.sh`,
`post-merge-live.sh` and the push hook keep that code. It speaks of the stage that
waited: a push may have finished its other checks, and a batch may have posted its
Mac table before its live install waits. A table that waited in vain measures no
row and posts nothing. A push or batch whose table script is older than the line
stops with `NOT RUN` and exit 1 before any row. Other refusals of a slot also exit 75, without
those words. A command that itself exits 75 is a failure: `heavy-suite.py` and
`heavy-run` log it and return 1.

Before acquiring a slot, the wrapper waits until free + inactive RAM reaches
6 GiB. `GOLEMS_HEAVY_MIN_FREE_GB` / `--min-free-gb` changes this floor (0 disables
it). macOS uses `vm_stat`; Linux uses `/proc/meminfo`. Memory is checked again
after the load wait, before acquiring any slot or legacy lock. Unavailable memory data or expiry
below the floor returns 75 without starting the suite.

Before acquiring a slot or legacy lock, the wrapper waits while uptime's
1-minute load exceeds twice the CPU count. On a Mac with the heavy-run line it
asks the line's own check instead (the M4's gate script, the M1's readings), with
the same pause switch, so the limit has one source. No load/RAM wait holds either lock.
`GOLEMS_HEAVY_MAX_LOAD` / `--max-load` replaces either with a load number;
`GOLEMS_HEAVY_POLL_SECONDS` / `--poll-seconds` changes the 5-second poll interval.
WAIT logs are throttled to 30 seconds and report a blocking ticket's name, PID
and identity status, a busy guard, a slot holder, or a resource gate.
`GOLEMS_HEAVY_MAX_WAIT_SECONDS` / `--max-wait-seconds` sets one budget for slot,
memory and load waits. By default the wrapper adds 3900 seconds to the time until its turn,
assigning jobs ahead in FIFO order to the next available slot at their run limit plus stop grace.
The estimate excludes slots blocked by holds. If all slots are held, the release time is unknown
and the default wait uses the cap.
The default wait tops out at 14400 seconds. Above two hours it warns at registration
that agent background commands end after two hours. Explicit waits keep their exact value.
The optional `.budget` file beside each ticket and `run_seconds` in owner records carry that sum.
Missing or damaged budgets count as 3610 seconds. A short explicit wait or a load threshold
below all three load averages gets a warning. Slot, load and memory expiry
refuse execution with exit 75 and no SUITE START, including a caller at the
head of the FIFO queue. Unavailable load or memory observations, unusable
physical locks, FIFO guards or ticket namespaces also refuse with exit 75.
The private installer gate uses the same default and load environment
override and continues to refuse slot/load expiry.
`GOLEMS_HEAVY_FORCE=1` refuses with exit 75; it grants no scheduling bypass.
Nonfinite load/wait/floor/poll settings, negative load/wait/floor values and
nonpositive poll intervals refuse with exit 75 before SUITE START. Nonnumeric arguments are parser errors
(exit 2), also without launch. Missing helper/Python retains the hook's existing
full-suite fallback; an available wrapper never falls back to unqueued execution.
A broken suite command or failing suite still fails the hook.

Slot and legacy descriptors are O_CLOEXEC and non-inheritable; only the wrapper
holds them.
Children and detached descendants receive no slot fd. SIGKILL of the wrapper
releases its slot even if its child survives. INT/TERM/HUP trigger verified
tree cleanup. An inherited `GOLEMS_HEAVY_SUITE_HELD` marker alone grants no
admission. An ordinary nested wrapper must read the active outer run receipt,
match its suite ID and root wrapper PID/birth identity, corroborate live flock
holder metadata and a busy slot lock (or live lane owner metadata), and verify
its native PID/birth ancestry to that holder. Unreadable, missing, terminal or
uncorroborated receipts and unverified ownership/ancestry refuse with exit 75
and no SUITE START. Verified nested wrappers preserve the root holder marker
through further nesting and reuse admission without taking another slot.
QUEUED / SUITE START / SUITE DONE log tokens and exit status
are preserved; START/DONE include the slot index. Keep fleet START/DONE posts
until all callers opt in; commands outside the wrapper may overlap.
Tests use synthetic homes, slots and commands.

Set `GOLEMS_HEAVY_PRE_PUSH=1` only in Git pre-push hooks. It reads Git's inherited stdin
before any scheduling gate: a nonempty list of valid ref lines with 40- or
64-zero local object IDs skips the suite with one notice. Empty or malformed
input and any real local object ID still run the suite. Hooks must leave stdin
unconsumed until this call. Release and other commands omit the variable, preserving
their stdin. Missing helper/Python retains the existing full-suite fallback.
Older installed helpers ignore the variable and keep running the full suite,
so source and caller PRs can land independently. The deletion skip becomes active
after the owner updates the installed pin; these source PRs do not install it.

Every launched command has an absolute execution budget: `--timeout-seconds` /
`GOLEMS_HEAVY_TIMEOUT_SECONDS` (3600 by default, finite and > 0), followed by
`--kill-grace-seconds` / `GOLEMS_HEAVY_KILL_GRACE_SECONDS` (10 by default,
finite and >= 0). CLI overrides environment. Invalid values return 2 before
launch, including FORCE and HELD paths. Timeout returns 124; caught
INT/TERM/HUP return 130/143/129. Child errors retain their status, except 75, which becomes 1. Cleanup failure
changes a successful command to 70; other failures remain primary.

The wrapper captures the leader's native birth identity before releasing its
exec gate. The launch trampoline remains the suite's group leader through
cleanup; it waits the actual command and reports its status over a private pipe.
The pipe descriptors are closed in the command. Signal authority comes **only**
from either:

- Membership in the suite's own process group observed while the suite leader
  was alive, with the leader's start time matching its captured identity.
- An observed lineage edge: a parent chain to the suite leader recorded by
  `proc_identity` while the parent incarnations were alive.

Cleanup also forwards to the new session's group before reaping its direct
child, whose unreaped PID prevents group-ID reuse. After reaping, only the
per-process identity checks may authorize signals. Darwin short-info hints can
mark unreadable same-group or observed-parent children incomplete during
cleanup; those hints never authorize an individual PID signal.

The environment marker may only narrow candidates; it never authorizes a
signal, even for a process born after suite start. A matching marker without
either authority is listed in `unattributed_marker_processes` as
"unattributed marker process (not signalled)" and makes cleanup incomplete.
It is never included among proven members or signal targets. Every recipient
is checked again immediately before TERM/KILL (Linux retains a pidfd). A reused
PGID, UID exclusions and unresolved identity evidence cannot establish cleanup.
Nested wrappers retain the root ID but clean only their observed inner tree;
they do not classify the root's other marker processes. Two empty observations
and a reaped child are required for successful cleanup. Cleanup failure returns 70 only when
the command would otherwise succeed. What happens to the slot then is under
[Held slots](#held-slots).

Private, atomic run records live in `~/.local/state/golems/runs/<suite_id>.json`;
terminal `<suite_id>.cleanup.json` receipts retain identities seen, signals,
survivors and incomplete evidence, without command/environment contents. The
active record is removed only after verified cleanup. Unreadable processes
outside the observed tree do not become members or signal targets. Known members
with unavailable identity prevent successful cleanup, even after disappearing:
they could have spawned an unobserved detached child. On Darwin, permission-denied
full BSD reads fall back to short BSD metadata bracketed by matching
`KERN_PROC_PID` birth timestamps. This covers transient setuid children such as
`/bin/ps` without an executable allowlist. Verified foreign-UID members prevent
successful cleanup while alive and remain excluded from individual signals;
their verified lifetimes still supply lineage for discovering descendants. A detached
branch escaping its original group before any lineage observation cannot be
signalled safely, even if it retains the marker. Wrapper SIGKILL, owner-exit supervision and inherited
root deadlines need A2; this change does not install a guardian or update hooks-live.

Nested cleanup failures additionally write private
`<suite_id>.inner-<wrapper_pid>-<birth_hash>.json` records under `runs/<suite_id>/`.
Successful nested cleanup writes no record. The outer `SUITE DONE` notice checks
only that suite's directory and adds
`inner_failures=<count> (see <directory>/<suite_id>/<suite_id>.inner-*.json)` when present,
even if outer cleanup succeeds. All outer record operations (directory creation, START and terminal writes, and
successful-cleanup unlink), inner diagnostics writes and pointer discovery are
best-effort: exceptions preserve the command result. Outer record failures emit
at most one warning per wrapper run. A failed outer START write still lets
that admitted outer command run: cleanup decides from live process state. The
one exception is `heavy-run`: its job does not start unless the record with the
job's process group is saved ([Held slots](#held-slots)).
When supervision itself fails, its notice ends with
`; cause=<class>(<errno name>) at <file>:<line> suite_id=<id>`, plus
`from <class>` for a direct cause; the failure record stores the same text as
`cause` beside `reason`. Record warnings name their cause the same way. None of
them prints an error's message, since it can hold a path or a command, and
`<file>` is `other` unless it is one of heavy-suite's own scripts. If the
cause cannot be named, the notice is printed without it.
Nested admission now reads the active outer record and refuses reuse when
the record is missing, unreadable or cannot be corroborated with live ownership
and ancestry; best-effort outer writes do not grant nested admission.
Both outer records (including `.cleanup.json`) and inner records cap diagnostic
lists and dictionaries at 200 entries, with `<field>_total` retaining the original
size. Collections longer than 200 keep the first 100 and last 100 entries
(in insertion order for dictionaries); shorter collections remain intact.
Identity-reason lists per retained PID are also capped at 200, with counts
in `identity_unavailable_reasons_totals`. Caps affect stored diagnostics only,
never cleanup decisions. The existing inner `members_seen_count` remains available.

## Held slots

A slot goes to the next job only when nothing of the last one is known to be running. After a failed
cleanup the wrapper looks once more at every process it had recorded for the job, by PID and birth, and at
any other process in the job's session or with its marker. If nothing is left, the slot is freed as usual.
Otherwise the wrapper exits with its normal status and leaves the slot **held**, with the PID and birth of
every such process stored for it, however many fit in 16 MiB, about 200,000 (lane slot: a file `held`
beside `owner`; flock slot: the whole name of its lock file plus `.held`, such as `heavy-suite.slot0.lock.held`,
so no two `GOLEMS_HEAVY_LOCK` values share a note; a `GOLEMS_HEAVY_LOCK` that contains `.held` or `.first` is
refused with exit 75, so no lock file can bear a note's name). It writes one `HELD slot=... pids=...` line to
stderr, and for a lane slot also to the heavy log. A process that cannot be verified counts as running. In the
last look, a process the system lists but cannot describe counts only if its session or group is the job's; if
neither can be read, it does not count, so an unreadable process of another user never holds a slot. If the
cleanup itself breaks, every process the wrapper knew of goes into the hold.

Only a missing hold file means that nothing is held. A hold that cannot be read keeps the slot for that look,
and the `WAIT` line says why; the next look reads it again. A hold that was read but is damaged keeps the slot
too, and the `WAIT` line prints the release command, which gives it up without checking anything in it.

A `heavy-run` job does not start when its run record cannot be saved, for example on a full disk: that record
is what lets `--release-dead` free a slot the job leaves dead. The wrapper prints `REFUSED START: the run
record could not be saved`, gives the slot back and exits 75.

The hold is on disk before a second cancel can act. If it cannot be written, for example on a full disk, the
wrapper prints `HOLD NOT WRITTEN` with the PIDs instead of `HELD`:

- A lane slot stays taken as a dead slot. Free it with `--release-dead` once those processes are gone.
- For a flock slot, a note written before the job started (`heavy-suite.slotN.lock.first`) takes the hold's place.
  It keeps the slot for processes in the job's session or with its marker. For any other one the line says
  `The slot is NOT kept for pids=...`.

A hold ends in one of three ways:

- **By itself.** The next waiter checks the recorded births on every poll and takes the slot once those
  processes are gone. A reused PID has another birth, so it holds nothing; neither does an entry that names
  no process. An entry whose birth could never be read holds for as long as its PID is in use.
- **You stop the processes** named in the `HELD` or `WAIT` line, if they are the job's.
- **You give the slot up** although they run, for processes that are not the job's. The `HELD` line, the
  `WAIT` lines and the time-out line of a waiting job all print the command: `--release-dead SLOT
  --ignore-pids 123,456` with the full paths, every PID still there and, where one is set, `GOLEMS_HEAVY_LOCK`.
  Paste it as printed. It refuses until every PID still there is named, and then prints the command again
  with the new ones. A lane release writes the ignored PIDs to the heavy log.
  For a dead lane with no hold, use the stamped list printed by the receipt
  check below. A plain PID list works only for a hold.

A long-lived server started inside a heavy job is stopped with the job, so start it outside.

On macOS the marker of Apple's own programs, such as `/bin/sh` and `/bin/sleep`, cannot be read. One of
those that left the job's session before any scan saw it is therefore missed, and the slot is freed.

A held lane slot also gets the dead-slot alarm after an hour. If its `held` file is missing, it is an
ordinary dead slot, which `--release-dead` frees through the run receipt. An older installed release
sees a held lane slot as occupied, but does not know a held flock slot. SIGKILL of the wrapper leaves no hold:
the flock slot is free at once and the lane slot stays dead until `--release-dead`. Worktree GC does not
look at holds.

## Memory watchdog (`heavy-run`)

After updating the pinned hooks-live tree, run
`python3 scripts/hooks/install-heavy-run.py` to install `~/.local/bin/heavy-run`.
Use `heavy-run [--limit-gb 8] [--lane NAME] -- bun test` (or `bun run check`,
or a proof command). `heavy-run` selects lane mkdir admission (`--lane-slots`)
in place of the heavy-suite flock slots. M1 uses `~/.m1-heavy.lock`; M4 tries
`~/.m4-heavy.lock`, then `~/.m4-heavy-2.lock`. Host detection reads macOS
`machdep.cpu.brand_string` (Apple M1 / Apple M4); unknown Macs refuse admission.
Non-Darwin uses the conservative one-slot M1 layout in HOME.
One FIFO queue per host (`~/.m1-heavy.queue` or `~/.m4-heavy.queue`) serves
all its slots. A registered waiter retains its place during pressure checks.

### Whole Mac tickets

`heavy-run --whole-mac --lane timing -- command` uses the same queue and limits.
It reserves every lane slot, one on M1 and two on M4. The queue has four states
for this job.

1. **Waiting.** One ordinary empty ticket, no slot. Only the oldest live
   waiter tries. Expiry or cancellation removes the ticket. The next waiter
   reaps a killed waiter by PID and birth.
2. **Claiming.** Under the FIFO guard, try primary then secondary without
   waiting for a holder. Roll back before retrying. Each directory appears
   with its owner and a provisional hold for the wrapper. After a kill here
   the next waiter can clear that hold. Backup and quiet checks still apply.
3. **Running.** Leave the queue with all slots. Save one receipt naming the
   primary, remove provisional holds, then open the command gate. Nested
   line checks use the primary. No running job waits for another lane slot.
4. **Finished.** Release each slot independently or keep the same survivor
   evidence in each. A killed holder needs the usual manual release per slot.

There is no cycle. Waiters hold no slots between attempts, the guard never
waits for a slot to open, and holders need no turn in this queue to finish.
An unresolved workload can keep slots occupied, but each wait still expires.

Older FIFO waiters ignore the `.whole` file beside the ticket. They still wait
behind it, then see two occupied directories with ordinary owners and ignore
the extra `whole_mac=1` field. Their wait estimate can be short. An old release
command cannot match the secondary to the primary receipt and refuses it.
Use the updated command for both.

### Lane admission and cleanup

**Never run `heavy-run` while holding a lane mkdir lock yourself; `heavy-run` IS
the lane lock now.** Wrapping it in your own lock takes both M4 slots or waits
until `--max-wait` expires on M1.

Before each acquisition sweep, M4 runs `~/.local/bin/m4-heavy-gate --quiet`
when present. Nonzero results (including 1 WAIT and 2 unmeasurable), execution
errors and gate timeout all wait/refuse; no lock is held during the gate.
Missing gate is recorded in the heavy log and stderr; admission then relies on the slot alone. Lane admission
uses neither the heavy-suite RAM floor nor its load gate. The 8 GiB runtime
watchdog remains active. `--max-wait` (alias `--max-wait-seconds`, same queue calculation as above)
bounds the whole admission, including the pressure gate; expiry returns 75 and
never starts unqueued. WAIT notices repeat every 30 seconds.

Immediately after mkdir, each acquired directory receives a private file named
exactly `owner`. Its fields are `lane=`, `worker=`, `start=` (ISO 8601 UTC),
`pid=`, `token=`, `cmd=` (shell-quoted command), `pid_start=` (native
process birth token), and `run_seconds=` (including stop grace).
`GOLEMS_HEAVY_WORKER` supplies the worker identity, defaulting to `heavy-run:<pid>`.
Backslashes and CR/LF inside values are escaped, keeping one field per line.
If the escaped record exceeds 4096 bytes, long lane, worker and command labels
are shortened to 1024 bytes each. Process identities and budgets stay intact.
A directory without `owner` stays foreign; no timestamp or PID permits reclaim. Took/released entries append to
`~/.m1-heavy.log` or `~/.m4-heavy.log` in the existing `<lane> took HH:MM` /
`<lane> released HH:MM` format. Wait diagnostics validate the holder's PID
and birth token. Release requires the original directory inode, owner-file inode,
PID, birth token and random token, and uses nonrecursive rmdir. Foreign, ownerless,
replaced or nonempty directories are never reclaimed. Catchable INT/TERM/HUP,
normal/nonzero exit and watchdog cleanup release the owned slot, unless processes of the job
are left ([Held slots](#held-slots)). A cancel that lands
as the slot is being released, or a second one during the first, still ends the run
with 128+N, after the release. SIGKILL or a
host crash cannot clean a mkdir slot: inspect its ownership before manual repair.
Like the lanes' mkdir protocol, this assumes cooperating same-user writers;
concurrent malicious renaming between ownership verification and rmdir is not
an atomic filesystem fencing guarantee.

Only `--in-line` jobs and the private gate hold both kinds, in the order
[above](#inside-the-line---in-line). Heavy-run refuses inherited
`GOLEMS_HEAVY_SUITE_HELD` ownership, and refuses FORCE. Ordinary heavy-suite
children under heavy-run inherit the existing HELD marker and reuse admission
only after the outer receipt, live lane owner and PID/birth ancestry checks above.
Direct heavy-suite callers (even with `--limit-gb`) retain flock admission.
GC retains its exclusive heavy-suite lock and never takes a lane slot, so these
paths cannot deadlock. Plain heavy-run never takes heavy-suite.lock, so GC is
**not** excluded from its workloads. GC excludes ordinary heavy-suite participants
and `--in-line` jobs. Keep installer/GC coordination separate.

The trampoline starts a new session. It handles TERM/INT/HUP until the wrapper
finishes TERM, up to a five-second grace (ending early when only the leader
remains), and KILL to its process group, then reaps it.
The unreaped direct child reserves its PID/group ID; processes outside its
session cannot join. Members that moved to a group or session of their own get the same two
signals one by one, each after a check that the PID still has the recorded birth and user. A process whose
identity changed or cannot be read is not signalled. After KILL, cleanup waits up to five seconds for all of
them to disappear, and looks for processes in the job's session or with its marker that no scan had linked to
the job. Those are reported and hold the slot; they are never signalled.
An already-reaped leader is refused. Catchable wrapper signals use the
same cleanup. For direct heavy-suite flock callers, SIGKILL releases kernel
descriptors. With a mkdir slot, waiters record the first time the owner is
observed dead and send one alarm per owner after an hour, even when a different
slot is free. The configured inbox comes from `GOLEMS_HEAVY_INBOX` or one
absolute path in `~/.config/heavy-run/inbox`. Without a writable inbox,
heavy-run prints the alarm on stderr and retries delivery on a later sweep.
A missing inbox file is never created. Delivery runs after the FIFO lock is
released, so a slow inbox does not hold the lock; the delivering waiter keeps
its FIFO place, so waiters behind it still wait for its turn, and a slot it took
in the same pass stays held until delivery returns or the waiter is killed.
A delivering waiter holds the owner's `dead-<token>` directory flock and the inbox
flock from its final `.sent` check through creating `.sent`, so concurrent
waiters post one alarm per owner even across an inbox rotation; the per-owner
marker line covers a waiter killed before it marked `.sent`. The sweep removes a
`dead-*` record from the queue directory once its owner holds no slot, and
keeps every record while any slot owner is unreadable.

`heavy-run --release-dead SLOT` accepts a local slot name. It requires a dead
wrapper, exactly one readable run receipt matching the owner and slot, an exited
workload leader, and no process in the recorded group or session or with the
readable suite marker. The receipt records the workload group before the
command can start; without it the command does not start ([Held slots](#held-slots)). The release locks the slot directory, checks ownership
again, then writes the owner record to the heavy log before freeing the slot.
Release is manual because the killed wrapper's workload can keep running.
A process that left the session and hides its marker cannot be seen.

When the only remaining doubt is unreadable markers, the refusal shows each
PID, reason, short name (`ucomm`), parent PID and start time alongside the
job start time. If the name lookup fails, it shows `unknown` and the
native birth token. The alarm leaves out the stamped command. A person
checks each process with `ps -o command= -p <pid>` in their own terminal,
then runs `heavy-run --release-dead SLOT` to get the command
with `--ignore-pids 123,456@stamp`. Keep the entire suffix. It ties the list
to this run and these process births. The check runs again and refuses any
extra or missing PID, changed birth, live job marker, group or session.
Waiting and retrying without the list is always an option.

Memory is summed about every two seconds from observed descendants, retaining
birth identities across reparenting. Darwin uses `proc_pid_rusage` with
`RUSAGE_INFO_V2.ri_phys_footprint` through ctypes; same-uid observation needs no
task-port entitlement. This counts physical footprint including compressed and
swapped accounting. If a per-PID call fails, that PID falls back to RSS from
`ps`; Linux uses RSS throughout. Alarm lines list the metrics actually used
(`phys_footprint`, `rss_fallback`, `rss`). Fallback RSS can undercount under
memory pressure and can double count shared pages.

At threshold, one line goes to the Mac's heavy log (Linux: `~/.heavy-run.log`)
with lane, metric, total GiB, and the top process executable name. If log writing
fails, the alarm is printed to stderr and the threshold exit code is retained.
Exit 125 denotes a memory limit; 126 denotes `ALARM escapee outside the job group` when any
measured member is outside the owned group. Both stop the whole job as
described above.
A tracked escapee may exit before cleanup; its alarm still stands. Normal command
exit codes pass through (so a command may itself return 125/126; use the log to
disambiguate). Cleanup uncertainty changes successful exit to 70.

Tracking is best effort: an escapee that detaches and reparents between scans
before ever being observed may escape measurement. Processes in the session can
create other groups; their memory counts when observed, and they are stopped with the job.
Alarm handling requires an operator; this is not a sandbox.
Logging includes commands, so avoid secrets in command arguments.
