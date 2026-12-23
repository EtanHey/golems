# Run Manifest

One manifest is the source of truth for a headless run. It maps every worker to
its branch, worktree, brief, log, PID identity, model/effort, lead, artifacts,
timestamps, extracted signals, token count, and duration.

## Run Fields

- `run_id`, `repo`, `lead`, and `mode`
- `degraded_mode`: exactly `lead-reachable-only`, `no-pane`,
  `no-listen-name`, and `no-self-monitor`
- `workers`: object keyed by validated immutable worker name
- pipeline-only `stages`, `active_stage`, and `continue_on_failure`

Every mutation reloads and atomically rewrites the manifest under its advisory
lock. PID liveness is accepted only when PID, process start time, and command
identity still match.

New process records include `start_kind`: `linux-start-ticks-v1` stores kernel
`/proc/<pid>/stat` field 22 ticks, while `ps-lstart-utc-v1` stores `ps lstart`
sampled with `LC_ALL=C TZ=UTC` on macOS. Both retain command equality and reject
zombies. Linux parses after the final `)` of the comm field.

Legacy records without `start_kind` are re-sampled using fixed-environment
`lstart`. A matching start and command remain live; absent/zombie PIDs or a
different command are dead. A same-command start mismatch is ambiguous (clock
or locale drift versus PID reuse): sweep, launch verification, harvest, and
cleanup raise an actionable error and preserve that worker's evidence.
Verify worker exit before reconciling that manifest; never relabel a legacy
record as a new identity for an unverified PID. Unreadable kernel identity or
an unsupported identity kind also stops the operation.
If launch identity sampling fails while the child may still be alive, its PID
is retained with `start_kind: unobserved`, a nonterminal `running` status, and
the error reason. The launch result is unsuccessful. The shared predicate
blocks further operations while that PID remains live; confirmed exit/zombie
permits normal finalization. Do not replace the marker with a fresh live PID
sample without independently establishing that it is the original worker.
While a worker marked `unobserved` remains live, every `watch` exits 1 immediately regardless of its timeout; rerun it after the worker exits or after independently verifying its identity and correcting the entry.

## Worker States

| State | Terminal | Meaning |
|---|---|---|
| `preparing` | no | Branch/worktree/log setup is underway. |
| `running` | no | Startup verification saw a valid Codex event or the process remained alive through the grace period. |
| `failed_launch` | yes | The process died before activity or launcher diagnostics showed an executable/command/fetch failure. |
| `completed` | yes | After process exit, the final turn completed and its last assistant message ended with exact `TASK_DONE` on its own line. |
| `failed` | yes | A structured Codex error or turn failure was present. |
| `parser_failed` | yes | A recognized JSONL record was malformed or could not be interpreted safely. |
| `incomplete` | yes | The process exited without a structured failure and without exact `TASK_DONE`. |

`TASK_DONE` and PR URLs are read only from `agent_message` events. Tool output is
ignored because it may contain copied skill docs and false marker text.
Messages and PR URLs from earlier turns remain available as evidence, but earlier
done markers cannot complete a later turn.

A watch timeout returns 124 and records `watch_timeout_at` without changing the
worker's phase. Run-level `completion_state: watch_timeout` is an observer outcome,
not a worker state. A later watch rechecks the process before parsing its log.

When watch cannot check a worker's identity or read its finished log, it leaves
that entry untouched, finalizes the other workers whose exit is confirmed, and
returns 1 naming each worker it could not check or finalize.
After a failed `ps` or `/proc` read, run the same command again. Agents can
inspect process state and macOS start time with
`LC_ALL=C TZ=UTC ps -p <pid> -o stat= -o lstart=`. A person can add
`-o command=` to compare the full command with the manifest entry. On Linux,
count the fields of `/proc/<pid>/stat` after the last `)` because the process
name can contain spaces. State is the first field after it and start ticks are
the twentieth (field 22 overall).

To reconcile a worker's `process` entry:

- If you have confirmed the original worker exited, set `"process": null`
  and run the same command again. Check first: setting it to `null` while the
  worker is still alive lets the tool treat it as finished.
- If the original worker is still running, leave the entry alone or fill in
  all five fields from the verified process: `pid`, `stat`, `start_time`,
  `start_kind`, and `command`. Use the platform-specific start field and
  kind described above.

`preparing` records include the launcher's `preparation_process` identity. Watch
waits while that owner is alive; a dead or missing owner (including legacy records)
requires explicit reconciliation. Setup may have spawned a child before recording
its identity, so the launcher's exit alone cannot prove that the worker exited.

## Harvest and Cleanup

`harvested_at`, `harvest_output`, and `harvested_files` prove that the log,
manifest, and declared worktree-contained artifacts have durable copies.
Cleanup refuses a missing harvest receipt, a matching live process, or deletion
of an unmerged branch without explicit force.

Run-level commands accept either `--run-id <id>` (resolved below `--run-dir`) or
an explicit `--manifest`. `harvest --run-id <id>` defaults to
`<run-dir>/<id>/harvest`; artifact patterns are always worktree-relative and
copy below `<output-dir>/<worker>/artifacts/`.
