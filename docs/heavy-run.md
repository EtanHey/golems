# Run tests and proofs with a memory watchdog

On macOS, `bun run test` queues the package suite through the same pinned
`heavy-suite.py` as pre-push. The helper verifies and reuses a push's slot.
If Python 3 or the hooks-live helper is missing, the command warns on
stderr and runs unqueued, like pre-push. A refusal from an available
helper still stops the suite. Check the pin with
`node scripts/hooks/install-hooks.mjs --status`. CI and non-Mac hosts run
the suite directly. Extra arguments pass through, e.g. `bun run test -t "case name"`.

Update the pinned hooks-live tree, then run `python3 scripts/hooks/install-heavy-run.py`.
Use `heavy-run --lane my-proof -- bun test`, `heavy-run -- bun run check`, or
`heavy-run --limit-gb 8 -- your-proof-command`.

**Never run `heavy-run` while holding a lane mkdir lock yourself; `heavy-run` IS
the lane lock now.** Wrapping it in your own lock takes both M4 slots or waits
until `--max-wait` expires on M1 (3900 seconds by default).

The watchdog takes exactly one lane mkdir slot. M1 uses `~/.m1-heavy.lock`.
M4 tries `~/.m4-heavy.lock`, then `~/.m4-heavy-2.lock`. Each host has one FIFO
queue for all its lane slots. The oldest waiter can take any available slot,
and a returning caller joins at the tail. Before each slot
sweep on M4 it runs `~/.local/bin/m4-heavy-gate --quiet` if present; only exit 0
admits. Missing gates are recorded in the heavy log and stderr; admission relies on the slot alone.
`--max-wait` (default 3900 seconds: one holder's whole 3600-second run budget plus its kill grace) bounds admission; expiry refuses execution (75).

The defaults are sized for the M1, the slowest Mac and the one where performance is measured: a full VoiceLayer
suite there runs XCTest (~1,357 s) plus ~239 s before its bun suites. A repo may still set its own run budget
(`--timeout-seconds` / `GOLEMS_HEAVY_TIMEOUT_SECONDS`), but the job waiting behind it usually belongs to another
repo, so the wait default must already outlast one holder's default budget. It covers one holder ahead, not a
queue: a waiter queued behind another waiter on a busy slot can still time out (75). Keep `--max-wait` above the budget.

The ordinary `heavy-suite.py` flock wrapper also refuses slot/load expiry,
unavailable load or lock setup, invalid load/poll/wait or memory settings, and `FORCE=1`
with exit 75 before `SUITE START`. Nested ordinary wrappers reuse an outer
admission only when its active run receipt, native PID/birth ancestry and live
slot ownership agree. An inherited `HELD` marker alone is refused. Missing or
unreadable outer records prevent nested reuse; they do not abort the outer job.
Admission still uses the existing load threshold and 3900-second wait budget;
waiting does not terminate the queued push or another holder.

The runtime watchdog sums Darwin physical footprint (per-PID RSS fallback) or Linux RSS every two seconds and
terminates only its new session's original process group on limit. Observed
escapees count toward the limit but are never signaled: they produce an
`ALARM unkillable escapee` log and exit 126. Group memory limits exit 125.
Unobserved escapees can evade measurement. RSS fallback may undercount compressed/swapped memory.
Each acquired slot immediately receives `owner` with `lane`, `worker`, ISO UTC
`start`, `pid`, `token`, `cmd` and the native process birth token `pid_start`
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
a wrong slot name. Ask the golems lead about those. The alarm uses the same two
kinds. The command writes the full owner
record to the host's heavy log before it frees the slot.
If the alarm cannot offer a release command, ask the golems lead to inspect it.

A process that left the session and hides its marker cannot be seen, as with
the watchdog. The lane queue and heavy-suite flock use separate namespaces.

See [the complete contract](../scripts/hooks/heavy-suite.md#memory-watchdog-heavy-run)
for ownership, log paths, lane admission, and limitations.
