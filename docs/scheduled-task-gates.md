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

- needs no model, and usually finishes in about a second. The tests hold each check under 5 s. The only
  network use is orc-triage-gate's optional `--carry-from` ssh pull. Its `t3` calls share one 5 s
  wall-clock budget and its ssh pulls share one 10 s budget, so its worst case is about 15 s plus start-up
  (tests hold a hung `t3` under 10 s and a hung ssh under 15 s), far inside T3's 60 s;
- prints one line, `RUN: <why>` or `SKIP: <why>`, which lands in T3's kept output;
- keeps a small JSON state file under `~/.golems/gates/` (outside every repo; `--state <path>` overrides it,
  which is how the tests use temp directories) and writes it **only on a passing (RUN) check**.
  orc-triage-gate also keeps a ledger there, written whenever it changes (see below);
- **fails open** (runs) where a broken measurement would otherwise skip forever: a gate that silently
  skips every tick hides the very thing it guards, while a wrongly passing gate costs one extra run.
  Each fail-open case says `fail open` in its RUN line. Bad flags are the exception: argparse exits 2, so
  the run is skipped. Paste the gate string into a terminal once before saving it in Settings.
- treats a state file it cannot trust as a fresh baseline: missing, unreadable, not UTF-8, not a JSON
  object, no valid `last_pass_at`, a `last_pass_at` more than 5 minutes in the future, or a field the gate
  needs missing or of the wrong type. The check then runs (or alarms) once and rewrites the file, and its
  RUN line names the problem. A corrupt state never makes a gate skip.
- admits **at least once**, not exactly once. There is no lock: two checks of one gate that start at the
  same moment can both read the old state and both RUN, and the last write wins. The write itself is
  atomic (temp file in the same directory, fsync, rename), so the file is never half-written. Extra runs
  are the safe direction.

They run under the macOS system `python3` (3.9) because T3's environment may not have Homebrew on `PATH`.

## Gate strings to paste

| Task | Gate script |
|---|---|
| orc triage | `${HOME}/Gits/golems/scripts/gates/orc-triage-gate --exclude-title 'orc triage'` |
| disk keeper | `${HOME}/Gits/golems/scripts/gates/disk-keeper-gate --below-gib 45` |
| late-backup alarm | `${HOME}/Gits/golems/scripts/gates/backup-late-gate --older-than-hours 36` |

For orc triage, run `orc-triage-gate --baseline` once before saving its string (otherwise the first check
reports the whole inbox history); the string that also carries the M1 OUTBOX is under
[Proposal (not applied)](#proposal-not-applied).

Paste each with `${HOME}` replaced by the absolute home directory (`echo "$HOME"`): T3 passes the gate its
server's environment, which is not guaranteed to set `HOME`, and an empty `HOME` would make the path miss and
skip the task forever. The paths point at the golems root checkout, which follows master; run from a
worktree, orc-triage-gate looks for the orchestrator repo in the wrong place. Each gate prints its flags with
`--help`.

## orc-triage-gate

State: `~/.golems/gates/orc-triage-gate.state`. Ledger: `~/.golems/gates/orc-triage-ledger.json`
(`--ledger <path>` overrides it). Runs when any of these holds:

1. **An `@orc` line is pending.** A heading addressed to orc, still unanswered, is new or has been pending
   for `--repeat-minutes` (default 30) since it last passed. Details below. The watched files are
   `docs.local/collab/orc-inbox.md` and `orc-inbox.OUTBOX.md` in the orchestrator repo (the `orchestrator`
   directory beside the golems checkout); `--inbox <path>` (repeatable) replaces the two defaults. Each
   watched file's rotated archives in the same directory (`orc-inbox.OUTBOX.sent-*`, `orc-inbox.md.sent-*`)
   are watched too.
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

**The triage task's own thread is excluded by title.** Each scheduled run leaves a thread behind in the
task's project: an unbound task launches a new thread titled with the task's title (T3 launches it with
`titleRenamed: true`, so it keeps that title), and a bound task sends to its bound thread. When the run ends
that thread is unsettled and idle, so an hour later it would count as a new idle episode and the gate would
run every tick. `--exclude-title <title>` (repeatable, exact and case-sensitive) stops a thread with that
title from counting as idle. Name the triage task exactly `orc triage`, as the gate string assumes, or
change both together. For a bound task, pass the bound thread's current title. Add one `--exclude-title`
for every other scheduled task whose thread sits in a watched project. This is safe because the
excluded thread is the task's own output, not new work for orc: conditions (a) and (b) still fire, other
threads still count, and only an exact title match is excluded. The cost is that a human-made thread with
exactly that title is also never counted as idle.

The `t3` CLI talks to the local T3 server and opens no session folders. It lists only top-level threads of
one project: delegated child threads do not appear, so this condition sees orc's own threads and any
top-level lead threads in the listed projects, not their workers. The gate checks every record for the
fields it reads (`threadId`, `title`, `settled`, `status`, `pendingBackgroundTasks`, `blockedOnThreadWait`,
`snoozed`, `snoozedUntil`, `updatedAt`) and their types. A CLI failure **fails open**: a missing binary, a
nonzero exit, output that is not UTF-8 JSON, a record that is not an object or lacks a valid field, or
running past the shared 5 s budget. A timeout kills the CLI's whole process group. An empty list `[]` is a
real "no threads". The gate finds `t3` on `PATH`, else `~/.t3/bin/t3` (`--t3-bin` overrides).

### Pending `@orc` lines (condition 1)

The gate reads the watched files' contents (headings only count; bodies are never printed).

- **Addressed.** A heading line `### <poster> -> @orc ...` (`→` works too). The addressees are the `@name`
  words right after the arrow, so `### weave-lead -> @skills-lead @orc - ...` counts and `@orc` later in
  the line does not. A poster written `@name` is `name`. Lines addressed only to others (`-> @all`,
  `-> @skills-lead`), headings without an arrow, orc's own lines, and body text never pass the gate.
- **Id.** sha256 of the heading line after normalizing (`→` becomes `->`, runs of whitespace become one
  space). Not the line number and not the file: a heading that moves into a rotated `*.sent-*` archive keeps
  its id, so it is neither new nor answered. Reasons print the first 12 hex characters.
- **Answered.** A later `### orc -> @<poster> ...` heading in any watched file answers every earlier item
  from that poster. "Later" compares first-seen time in the ledger, then file age (older file first), then
  line order, so a reply above the item in the same file does not count. Or `orc-triage-gate --ack <id>`
  (an id prefix of at least 8 characters) for an item that needs no reply: it prints
  `acked <id> (<poster>, <file>)` and exits 0; an unknown or ambiguous id exits 2. Answered is permanent.
  **A pass never marks anything answered**, so an item orc has not answered comes back. A poster orc
  answers under another name (a worker whose lead orc replies to) needs `--ack`.
- **Pending and repeat.** A new pending item passes at once. A still-pending item passes again once
  `--repeat-minutes` (default 30) have gone by since it last passed. Every RUN restarts the repeat clock of
  every pending item, since the run puts all of them in front of triage.
- **Ledger.** `items` (poster, file, first seen, last pass, answered by/at), `replies` (orc reply ids and
  first-seen times), `carried`, `carry_failed` and `missing_reported`. Written atomically (temp file in the
  same directory, fsync, rename) whenever it changes, on SKIP too, so it survives a restart. About 1.5 MB for
  today's 10 MB inbox; a check over it takes about 0.2 s. **A corrupt ledger fails open**: every check
  runs with `ledger orc-triage-ledger.json is <problem>, running (fail open); carry skipped; fix or move it
  aside`. The gate never rewrites or resets it, because a fresh ledger would forget what was answered and
  carried. A missing ledger is a normal first run.
- **Baseline (one-time, by hand).** `orc-triage-gate --baseline` records every addressed line already in
  the watched files and marks each pending one answered (`by: baseline`), then prints the counts. Without it
  the first check reports all of history: a read-only check of the live M4 inbox on 2026-12-11 found 5698
  addressed lines, 2407 of them with no later `orc -> @<poster>` reply.
- **Missing or unreadable files.** If none of the watched files exists (for example, the gate runs from a
  worktree, so the orchestrator path is wrong), condition 1 cannot see mail. The gate runs once with
  `no watched inbox exists (...), running (fail open)`, and again only after a file appears and vanishes
  again. A file that exists but cannot be read fails open on every check (`inbox unreadable: <file>`).

### Carrying the M1 OUTBOX

Triage runs on the M4, but skills-lead's OUTBOX lives on the M1. `--carry-from <ssh-host>:<path>`
(repeatable) pulls that file with `ssh -o BatchMode=yes -o ConnectTimeout=5 <host> cat <path>` (no model;
all pulls share one 10 s budget; a timeout kills ssh's process group) before condition 1 is checked. Each
block addressed to `@orc` (the heading plus its body up to the next `### `) whose id is not yet in the
ledger's `carried` list is appended to `--carry-to` (default the M4 `orc-inbox.md`; it is watched
automatically). Appends open the file in append mode, one write per block, and never rewrite it. A block
whose heading is already in the target (the M1 appended it there itself) is recorded without a second copy.
Because carried ids live in the ledger, a rotated or re-read M1 OUTBOX never appends a block twice. The
carried block is then a new pending item like any other.

If the host is unreachable, ssh fails, or the budget runs out, the reason says
`carry from <host>:<file> failed (<why>), running at the repeat cadence (fail open)`. That passes once and
then again only every `--repeat-minutes` while the failure lasts, not every check. The gate never rotates
or deletes anything on either Mac; rotating the M1 OUTBOX stays with triage. `--ssh-bin` swaps the ssh
client (the tests use a fake one).

Reasons name item ids, posters and file names only, never block bodies.

### Proposal (not applied)

Nothing here is applied: the live triage task, its Settings, `~/.golems/gates/*` and the inbox files are
untouched. Proposed shape for orc's triage task:

1. Once, by hand on the M4, before saving the gate:
   `${HOME}/Gits/golems/scripts/gates/orc-triage-gate --baseline`
   so today's history does not wake triage.
2. Settings > Scheduled tasks > `orc triage`: thread mode **One thread, fresh session each run**
   (`freshSession: true` through `schedule_task`), and this Gate script, with `${HOME}` replaced by the
   absolute home directory as above and `<M1 OUTBOX>` by the absolute path of `orc-inbox.OUTBOX.md` in
   the orchestrator checkout's `docs.local/collab/` on the M1:

   ```
   ${HOME}/Gits/golems/scripts/gates/orc-triage-gate --carry-from 'm1:<M1 OUTBOX>' --exclude-title 'orc triage'
   ```

   `m1` is the M4's ssh `Host` alias for the M1 (from `~/.ssh/config`; another alias there resolves to the
   same address). This public file cannot hold the M1's absolute path (the publication boundary refuses
   home-directory paths); the filled-in string goes to orc in the private inbox.

With fresh sessions every run posts into the one `orc triage` thread, so `--exclude-title 'orc triage'`
still covers it. What a fresh session loses: the previous runs' conversation, so a run no longer remembers
what it triaged, ruled or promised last hour unless that is written down. The inbox replies
(`### orc -> @<poster>`), the ledger and orc's collab files carry that state instead; a run that answers
nothing in the inbox leaves its items pending, and they come back at the repeat cadence. Each run also pays
its own orientation reads again. What it gains: no context growth across hourly runs, and no stale
judgments carried forward.

**Fallback if the pull cannot work** (ssh from the M4 to the M1 blocked): the M1 appends its addressed
blocks to the M4 inbox **file** over ssh (an append to `orc-inbox.md`, never a message into orc's thread).
The gate then sees them as ordinary pending lines, and a later pull would not double them.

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
`~/.local/share/brainlayer/logs/backup-daily.log` (`--log` overrides). The gate follows BrainLayer's
`observability_backup._daily_snapshot` loop: among receipts with `backup_log_provenance: "real"` (skipping
`BackupAlreadyRunningError` ones), it takes the **last one in log order** with `uploaded: true`,
`verified: true`, a non-empty string Drive file name and a snapshot time. That copy counts as verified only
when `drive_md5_match` is absent or literally `true`. Its time is `snapshot_created_at`, or UTC midnight of
the dated filename for legacy receipts.

Runs when that copy failed verification (`drive_md5_match` present and not `true`; BrainLayer reports
`db_snapshot_unverified`), when it is older than `--older-than-hours` (default 36, BrainLayer's own
staleness threshold), when no receipt qualifies, when it is dated over 5 minutes in the future, or when the
log is missing or unreadable (**fails open**: an unreadable log means the backup cannot be shown to exist).
The future-dated case is stricter than BrainLayer, which reports `unknown` there. One alarm per state of the
backup, repeated every `--repeat-hours` (default 24; `0` alarms at every check) while it stays bad. A newer
verified backup ends it.

## Tests

`python -m pytest scripts/tests/test_scheduled_task_gates.py -q`: every condition false (skip) and true
(run) on fixtures, state written only on a run, fail-open cases, corrupt and future-dated state, a hung
`t3`, malformed thread records, the triage thread's exclusion, BrainLayer's receipt rule, and each check under
5 s (10 s for the hung-`t3` case, 15 s for a hung ssh). For triage's condition 1: addressed vs unaddressed
lines, answered by a reply or `--ack`, the repeat cadence across restarts, a heading rotated into a
`*.sent-*` file, `--baseline`, a corrupt ledger left untouched, and carry (append once, idempotent across
runs, unreachable host at the cadence only). Fake `t3` and `ssh` scripts stand in for the real ones; each
test points `HOME` at a temp directory, so the real `~/.golems/gates` is never touched.
