# Run tests and proofs with a memory watchdog

Update the pinned hooks-live tree, then run `python3 scripts/hooks/install-heavy-run.py`.
Use `heavy-run --lane my-proof -- bun test`, `heavy-run -- bun run check`, or
`heavy-run --limit-gb 8 -- your-proof-command`.

**Never run `heavy-run` while holding a lane mkdir lock yourself; `heavy-run` IS
the lane lock now.** Wrapping it in your own lock takes both M4 slots or waits
until `--max-wait` expires on M1.

A golems push, the Mac ratchet table (`local-run.sh`), the live receipt
(`post-merge-live.sh`, `live-rows.sh`) and `prepush-touched.sh` take one slot of
this line by themselves, for their whole run, and honour the pause below. The
limits only warn there: such a job is never stopped by the line. Start them
plainly. Inside a `heavy-run` job they use its slot, and that job's limits hold.
Exit 75 means that a stage did not start: its wait ran out or its slot was refused.
Stages before it may have run. A push can finish its CI rows and touched suites
before the private suites of its Mac table wait. A command's own 75 is reported as 1.
See [Inside the line](../scripts/hooks/heavy-suite.md#inside-the-line---in-line).

Run cheap checks such as the publication check and lint before joining the queue.

## How much work fits on this machine?

Use `heavy-run --line` (or `--line --json`) for a read-only snapshot of
slots, run limits including stop grace, and tickets in order. Places include
stale tickets until admission clears them. Older tickets show “lane not known”.
Jobs started without `--lane` appear as `unnamed-suite`.
On M4 the primary slot shows as `withheld` when reserved for a backup or
when the reservation check fails. The second slot can still take a job.
The last line explains a quiet window, pressure check or slot availability.

Use `heavy-run --records --since 24` for jobs that ended in the last day.
Each lane shows jobs, jobs per hour over that window, median and longest run
in seconds, median wait in seconds and largest known peak in bytes. Without
`--since`, the window starts at the earliest retained queue entry, with a
minimum of one hour. Both windows stop at 90 days. A waiter that never starts
contributes its full wait and no run time. Missing measurements show as a dash.
Broken lines are counted by line number on stderr.

After slot cleanup a separate writer updates `~/.m1-heavy.jsonl` or
`~/.m4-heavy.jsonl`. The newest 5,000 jobs within 90 days survive each
atomic replacement. The final line may appear just after the wrapper exits.
A write failure warns without changing the result. An uncatchable kill or
power loss can leave no record. Each line stores the lane, slot basename,
queue, start and end times in Unix seconds, exit code or signal, stop reason
and sampled peak. Use short non-sensitive lane labels with letters, digits,
dots, colons, underscores or hyphens. Other labels are grouped as `other`.
The history excludes commands, working directories and environment values.

Peak bytes are the largest sum across owned processes in any one watchdog
reading, at most once every two seconds. Samples miss short peaks and shared
pages can count more than once. Any incomplete reading makes the peak null.

## Admission

The watchdog normally takes one lane mkdir slot. M1 uses `~/.m1-heavy.lock`.
M4 tries `~/.m4-heavy.lock`, then `~/.m4-heavy-2.lock`. Each host has one FIFO
queue for all its lane slots. The oldest waiter can take any available slot,
and a returning caller joins at the tail. Before each slot
sweep on M4 it runs `~/.local/bin/m4-heavy-gate --quiet` if present; only exit 0
admits. A missing M4 gate is recorded in the heavy log and stderr. Linux uses
the single-slot queue without a pressure check.

For a timed job that needs every lane slot, run
`heavy-run --whole-mac --lane timing --timeout-seconds 900 -- your-command`.
It joins at the tail. At the front it waits for running jobs to finish and for
all slots to be available together. A backup reservation on the primary also
keeps it waiting.
Later tickets wait even if one slot is free. The usual pressure check, quiet
window, wait limit (exit 75) and watchdog still apply. It never changes the
quiet window. On a one-slot host it takes the usual slot. Programs outside
the lane queue can still run.

`--line` marks the ticket and both owners. In JSON look for `whole_mac: true`
and, on later tickets, `behind_whole_mac` with its place. `--records` counts one
job. After a killed wrapper, check each dead slot separately with the updated
`--release-dead` command below.

On M1, heavy-run requires normal memory pressure (level 1) and fewer than
1000 swapped-out pages per 30 seconds. At a one-minute load of 20 or more,
the CPU must be at least 50% idle over two seconds. A load of 60 or more
always holds the line. The first check samples the swap counter twice,
two seconds apart. Later checks compare successive polls at the same rate
limit. At load 20 or more, each check takes about two extra seconds for
the CPU reading unless memory pressure, swap or the load ceiling already
holds the line. On M1, `heavy-run --line` can take about six seconds.
After a quiet window, sampling starts fresh. Failed readings retry
once a minute. After ten minutes of continuous failures a warning allows
slot admission. A busy Mac keeps the first waiter at the front, so jobs
behind it wait too. WAIT and timeout messages explain the hold.
A suite that takes only the suite lock asks the same check, unless
`GOLEMS_HEAVY_MAX_LOAD` or `--max-load` sets a load number for it.

On either Mac, pause new starts for a measurement with
`heavy-run --quiet-until 15 --why "timing run" --lane benchmark` (15 minutes)
or `heavy-run --quiet-until 13:05 --why "timing run"` (next local 13:05).
The optional lane names the requester, otherwise the worker name or
`heavy-run` is shown. Running jobs continue. A second `--quiet-until`
replaces the current window, and `--quiet-end` ends it regardless of who
set it. The command refuses to write windows longer than four hours.
The window is stored in
`~/.m1-heavy.quiet` or `~/.m4-heavy.quiet` (UTC `from` and `until`, `who`,
`why`). Waiters ignore expired, unreadable or over-four-hour windows
with a notice. A quiet window still counts against your wait budget.

The default wait is 3900 seconds plus the time until a slot opens for you if every job ahead
uses its full run limit and stop grace, up to a total wait of four hours (14400 seconds).
Older jobs count as 3600 seconds plus 10 seconds to stop. A default wait over two hours
triggers a warning when you join because agent background commands end after two hours.
An explicit `--max-wait` or `GOLEMS_HEAVY_MAX_WAIT_SECONDS` wins. A short wait prints a warning
and keeps your place until expiry (75). The estimate cannot predict how long a gate will stay closed.

The ordinary `heavy-suite.py` flock wrapper also refuses slot/load expiry,
unavailable load or lock setup, invalid load/poll/wait or memory settings, and `FORCE=1`
with exit 75 before `SUITE START`. Nested ordinary wrappers reuse an outer
admission only when its active run receipt, native PID/birth ancestry and live
slot ownership agree. An inherited `HELD` marker alone is refused. Missing or
unreadable outer records prevent nested reuse; they do not abort the outer job.
It warns when the load threshold is below all three current load averages.

The runtime watchdog sums Darwin physical footprint (per-PID RSS fallback) or Linux RSS every two seconds and
stops the whole job on limit. A process of the job that moved to a group of its own counts toward the limit
and is stopped too, after a check that it is still the same process; it produces an
`ALARM escapee outside the job group` log and exit 126. Group memory limits exit 125.
Unobserved escapees can evade measurement. RSS fallback may undercount compressed/swapped memory.
Each acquired slot immediately receives `owner` with `lane`, `worker`, ISO UTC
`start`, `pid`, `token`, `cmd`, `pid_start` (native process birth token) and `run_seconds` (including grace)
as separate `key=value` lines.
Set `GOLEMS_HEAVY_WORKER` for a named worker (default `heavy-run:<pid>`).
The wrapper releases its own slot after command exit or catchable signal
cleanup. A killed waiter leaves a ticket that subsequent admission can reap
by PID and birth token. After the same dead holder has been observed for more
than an hour, the slot sweep sends one alarm to the configured inbox.
Set `GOLEMS_HEAVY_INBOX` or put one absolute path to an existing inbox file in
`~/.config/heavy-run/inbox`. The environment variable takes precedence.
When delivery is unavailable, heavy-run prints the alarm on stderr and retries
on a later sweep, with the job's exit status preserved. A missing inbox file is
not created, so an inbox that was rotated away gets the alarm once it is back.
Delivery happens after the queue lock is released, so other waiters can still
sweep and take a turn. A waiter stuck on a slow inbox keeps its own place in the
FIFO, so waiters queued behind it still wait for it. If it already took a slot
in the same pass, it keeps that slot until the inbox answers or the waiter is
killed; SIGTERM frees the slot. Each owner's alarm is posted once, also across
an inbox rotation: a waiter holds that owner's state lock and the inbox lock
from its final "already sent?" check until it has marked the alarm sent.

Use `heavy-run --release-dead .m4-heavy.lock` to release a dead local slot when
the command can verify that its workload has exited. Release is always manual
because a killed wrapper can leave children using memory. A missing owner or an
unverifiable workload leaves the slot held, with exit 75. A refusal that waiting
can change (a live, short-lived or unverifiable process, or another release
claiming the same slot) ends with `try again later: heavy-run --release-dead <slot>`:
run that command again in a few minutes. A refusal about the stored record itself
has no hint and will not clear by waiting: a missing, unreadable, duplicated or
invalid run receipt, an owner record that is missing, unreadable or changed, or
a wrong slot name. Ask the golems lead about those. The alarm gives a separate
instruction for unreadable markers below. The command writes the full owner
record to the host's heavy log before it frees the slot.
If the alarm cannot offer a release command, ask the golems lead to inspect it.

If only unreadable workload markers block release, the refusal lists each PID,
short name (`ucomm`), parent PID and start time alongside the job start time.
The alarm says “A person should inspect these processes, then run: `heavy-run --release-dead <slot>`”.
This command prints the next step in the terminal.
Check each PID in your own terminal with `ps -o command= -p <pid>`.
If all are unrelated, paste the release command printed in the terminal,
including the `@stamp` after `--ignore-pids 123,456`. It identifies the run
and the processes by start time. A changed list, reused PID or readable job
marker stops release. Inspect the new refusal before trying again.

When a job ends but something of it cannot be stopped or verified, its slot stays held and a `HELD` line names
the PIDs. The next waiter takes the slot by itself once they are gone. If they are not the job's, paste the
release command that the `HELD` and `WAIT` lines print. See
[Held slots](../scripts/hooks/heavy-suite.md#held-slots).

A process that left the session and hides its marker cannot be seen, as with
the watchdog. The lane queue and heavy-suite flock use separate namespaces.

See [the complete contract](../scripts/hooks/heavy-suite.md#memory-watchdog-heavy-run)
for ownership, log paths, lane admission, and limitations.
