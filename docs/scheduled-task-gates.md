# Scheduled task gates

A T3 scheduled task can carry a **gate script** (Settings > Scheduled tasks > the task > Gate script).
Before each **timed** run, T3 runs that string with `/bin/sh -c`. Exit 0 lets the run go ahead; any other
exit skips it until the next tick. Run now and webhook triggers bypass the gate. The gate gets 60 seconds,
no arguments and no task-specific environment; its working directory is the task's worktree or the project
root. T3 keeps the first 4 KB of output and does not interpret it. A spawn failure or a timeout also
prevents the run. (Recon of the T3 source, 2026-12-11: `ScheduledTaskService.ts`, `scheduledTask.ts`.)
The `schedule_task` MCP tool has no gate field today: gates are pasted in the Settings UI.

The gates in `scripts/gates/` let a scheduled agent run only when there is something to do, so an hourly
schedule does not spend an agent turn to find nothing. Each one:

- needs no model and no network, and finishes in about a second (the tests hold each check under 5 s);
- prints one line, `RUN: <why>` or `SKIP: <why>`, which lands in T3's kept output;
- keeps a small JSON state file under `~/.golems/gates/` (outside every repo; `--state <path>` overrides it,
  which is how the tests use temp directories) and writes it **only on a passing (RUN) check**;
- **fails open** (runs) where a broken measurement would otherwise skip forever: a gate that silently
  skips every tick hides the very thing it guards, while a wrongly passing gate costs one extra run.
  Each fail-open case says `fail open` in its RUN line. Bad flags are the exception: argparse exits 2, so
  the run is skipped. Paste the gate string into a terminal once before saving it in Settings.

They run under the macOS system `python3` (3.9) because T3's environment may not have Homebrew on `PATH`.

## Gate strings to paste

| Task | Gate script |
|---|---|
| orc triage | `${HOME}/Gits/golems/scripts/gates/orc-triage-gate` |
| disk keeper | `${HOME}/Gits/golems/scripts/gates/disk-keeper-gate --below-gib 45` |
| late-backup alarm | `${HOME}/Gits/golems/scripts/gates/backup-late-gate --older-than-hours 36` |

Paste each with `${HOME}` replaced by the absolute home directory (`echo "$HOME"`): T3 passes the gate its
server's environment, which is not guaranteed to set `HOME`, and an empty `HOME` would make the path miss and
skip the task forever. The paths point at the golems root checkout, which follows master; run from a
worktree, orc-triage-gate looks for the orchestrator repo in the wrong place. Each gate prints its flags with
`--help`.

## orc-triage-gate

State: `~/.golems/gates/orc-triage-gate.state`. Runs when any of these holds:

1. **Inbox changed.** `docs.local/collab/orc-inbox.md` or `orc-inbox.OUTBOX.md` in the orchestrator repo
   (the `orchestrator` directory beside the golems checkout)
   has a different size from the last passing check (a file appearing counts; a vanished file does not).
   The gate reads sizes with `stat` only and never opens either file. `--inbox <path>` (repeatable)
   replaces the two defaults.
2. **Digest slot due.** A slot time has passed since the last passing check, looking back over today and
   yesterday in local time. Default slot `10:00`; `--slots 10:00,18:00` adds an evening digest, and
   `--slots ''` turns slots off. A machine that slept through a slot runs at its first check after waking.
3. **A thread went idle.** `t3 thread list --json --project <p>` (default project: the orchestrator repo,
   `--idle-project` repeatable) shows a thread that is not settled, not snoozed (an expired snooze counts
   as not snoozed), not in a working state (`queued`, `pending`, `preparing`, `starting`, `running`,
   `waiting`), has no pending background task, is not blocked on a thread wait, and was last updated over
   `--idle-minutes` (default 45) ago. Each idle episode (thread id plus its `updatedAt`) triggers one run;
   the same idle thread does not re-trigger every tick, but a thread that wakes and goes idle again does.
   `--no-idle` turns this condition off.

The `t3` CLI talks to the local T3 server and opens no session folders. It lists only top-level threads of
one project: delegated child threads do not appear, so this condition sees orc's own threads and any
top-level lead threads in the listed projects, not their workers. A CLI failure (missing binary, nonzero
exit, no JSON, over 20 s) **fails open**. The gate finds `t3` on `PATH`, else `~/.t3/bin/t3`
(`--t3-bin` overrides).

The first check, or one whose state file is missing or not JSON, runs once to set a baseline.

## disk-keeper-gate

State: `~/.golems/gates/disk-keeper-gate.state` (records the last measurement; the decision does not use it).
Runs when the space available on the home volume is under `--below-gib` GiB (default 45; `--path` picks
another volume).

The number is `statvfs` **`f_bavail × f_frsize`**: bytes a non-root user can allocate now. It leaves out
APFS purgeable space, which Finder's and BrainLayer's "Available" add, so on a Mac with large purgeable
caches this gate reads lower than Finder and runs the keeper earlier. That is the safe direction: the keeper
then measures properly. (`f_bfree` would add the root-reserved blocks; on APFS the two are usually equal.)
A volume that cannot be measured **fails open**.

## backup-late-gate

State: `~/.golems/gates/backup-late-gate.state`. The task it gates raises the alarm, so RUN means
"the backup is late".

Source, established by reading BrainLayer (`src/brainlayer/backup_daily.py`, `observability_backup.py`,
`AGENTS.md` § Data & Locks, `docs/backup-strategy.md`): the daily database backup
(`com.brainlayer.backup-daily`, 03:17 local) appends JSONL receipts to
`~/.local/share/brainlayer/logs/backup-daily.log` (`--log` overrides). The gate takes the newest receipt
with `backup_log_provenance: "real"`, `uploaded: true`, `verified: true`, a Drive file name and no
`drive_md5_match: false`, which is the rule BrainLayer's own observability uses for the newest verified
offsite copy. Its time is `snapshot_created_at`, or UTC midnight of the dated filename for legacy receipts.

Runs when that backup is older than `--older-than-hours` (default 36, BrainLayer's own staleness
threshold), when no receipt qualifies, when the newest one is dated over 5 minutes in the future, or when the
log is missing or unreadable (**fails open**: an unreadable log means the backup cannot be shown to exist).
One alarm per late backup, repeated every `--repeat-hours` (default 24; `0` alarms at every check) while it
stays late. A newer verified backup ends it.

## Tests

`python -m pytest scripts/tests/test_scheduled_task_gates.py -q`: every condition false (skip) and true
(run) on fixtures, state written only on a run, fail-open cases, and each check under 5 s. A fake `t3`
script stands in for the CLI.
