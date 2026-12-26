# cmux adapter: visible panes outside T3

Read this before you dispatch a round into visible panes. In a T3 thread use SKILL.md § T3-native execution instead: its completion notification is the liveness guard, and nothing below is armed.

## Kick off a parallel round

**The orchestrator MUST, in this order:**

1. Create or update `collab.md` at the plan root from the [collab protocol](../workflows/collab.md), with its mandatory sections filled in (Goal, Agents, Task Board in `STATUS.md`, Constraints, Gates).
2. Arm the addressed monitor **before dispatching any worker** per `/collab-monitor`: Claude uses native Monitor. Codex seats arm no collab monitor; their guard is the process-exit watch in step 3.
3. Arm a process-exit or scheduled process/registry liveness watcher for every worker. The addressed-message collab monitor **MUST NOT be the only worker-liveness guard**.
4. Put the collab path and `Report to <collab path>, not to the lead thread, then end your task.` in every kickoff prompt. Require each agent to append either `### @<agent> → @<listen-name> — [ISO-timestamp] Phase N done: <summary>` or `### @<agent> → @<listen-name> — [ISO-timestamp] Phase N blocked: <need/from whom>`.
5. Spawn one agent per phase (Task tool or CLI agents) only after the native Monitor returns its task ID (Codex seats: once the process-exit watch is attached) and the separate liveness watchers are armed.
6. When every agent reports `done`, the lead first confirms every worker's CLEANUP RECEIPT and runs the prune step (SKILL.md § Close a phase), and only then advances rounds.

## Keep the watches

cmux adapter: for the native Monitor, record the returned watch identifier, re-arm on the 30-minute expiry and after every compaction, and use TaskStop before replacing a native watch or closing its lane. Keep the same routing state; do not attach duplicate streams. Codex seats have no collab watch to stop. Every DONE/BLOCKED heading needs a unique ISO timestamp; verify the report and requested artifact before advancing.

## Platform features

Per-CLI details: [claude.md](claude.md), [codex.md](codex.md), [capabilities.yaml](capabilities.yaml).

| Feature | cmux adapter: Claude Code | cmux adapter: universal fallback |
|---------|---------------------------|----------------------------------|
| **Parallel phase agents** | `Agent(isolation="worktree", run_in_background=true)` | Pre-create worktrees, then launch repoGolem workers with `-w <abs-path>` |
| **Phase worktree isolation** | `Agent(isolation="worktree")`: auto-creates and cleans up | Use the [worktree launch guard](../../agent-routing/references/worktree-launch.md); create from its verified commit, then pass the absolute path |
| **Collab file monitoring** | Native Monitor per `/collab-monitor`; re-arm after expiry and compaction | None for Codex seats ("Codex seats must not poll collabs"); read `collab.md` once on the process-exit wake |
| **Worker liveness** | Process-exit notification or a scheduled process/registry check | `skills/golem-powers/codex-workflows/scripts/codex-workflows.sh watch --run-id <run-id>`; read the finished log once, never poll `read_screen` |
| **PR waiting** | `/pr-loop` review loop | `/pr-loop` review loop |
| **Watch cleanup (plan done)** | `TaskStop` the returned Monitor task ID | End the process-exit watch; there is no collab watch to stop |
| **Background phase execution** | `Agent(run_in_background=true)` | `nohup codex --full-auto "..." > phase.log 2>&1 &` |
