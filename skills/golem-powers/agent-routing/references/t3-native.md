# T3-Native Dispatch

> The child lifecycle for a lead running in a T3 thread. SKILL.md § Routing rules (SSOT) picks the
> vendors; this file owns the T3 mechanics.

Why this exists: "Codex seats must not poll collabs; T3 delegate completions already wake you."
(Etan 2026-10-18, via orc collab)

## 1. Discover

- Call `orchestrator_capabilities` before the first `delegate_task` of a lane. Pick the provider
  instance and model from its live catalog (the composer's catalog, custom models included), never a native tool's model list:
  that list is not the full set.
- Resolve the role first (`node scripts/model-roles.mjs <role> --field model`), then match it in
  the catalog. Heavy steps, scheduled runs included, go through each Mac's heavy slot (SKILL.md
  § Dispatch Boundaries › Two Macs); file reads and edits alone take no slot. Pin `target.providerInstanceId`, `target.model` and the effort option the catalog
  advertises in `target.options` on every dispatch (canon #5: "Every Agent/Workflow/Task
  spawn pins its model explicitly."). An inherited model is not a pin.
- The role's model is missing from the catalog → report `BLOCKED` to the lead. Never substitute.
- For a Grok Build review, match the `cursor.grok` role against provider instance
  `cursor` and pass `fastMode:false` and `reasoning_effort:"high"` explicitly. SKILL.md § Grok Build
  says which PRs it may take: check it before dispatch.

### Codex instances

For ordinary Codex implementers, recon and reviewers, explicitly select `target.providerInstanceId: "codex-worker"`.
A Codex child inherits its parent's Codex instance. A Claude lead naming only the codex driver gets whichever
codex instance T3 lists first (OrchestratorMcpService.ts:1337-1386); always name the instance.
Remember: the role picks the model, the work type picks the instance.
Keep `codex` for security (implementers + scans), UI / computer-use recorders, browser / web-QA workers,
and Etan. Codex reviewers on security or full-panel PRs stay on `codex`; ordinary Codex reviewers use `codex-worker`.

If `codex-worker` is missing from `orchestrator_capabilities`, fall back to `codex` per dispatch and
report to the lead. This is not a BLOCKED condition: an instance isn't a model; keep the role's model pin.
Recreating the instance is a lead action.
Leads note in their STATUS how many of their Codex dispatches named `codex-worker`.

Recreate the worker instance in `~/.t3/userdata/settings.json` under `providerInstances` (hot-reloaded).
Merge this entry into the existing map:

```json
{
  "providerInstances": {
    "codex-worker": {
      "driver": "codex",
      "displayName": "Codex worker (lean MCP)",
      "config": {
        "binaryPath": "~/.local/bin/codex",
        "launchArgs": "-c plugins._default.enabled=true -c plugins.'codex-security@openai-curated-remote'.enabled=false -c plugins.'computer-history@openai-bundled'.enabled=false -c plugins.'computer-use@openai-bundled'.enabled=false -c plugins.'unified-computer-use@openai-bundled'.enabled=false -c mcp_servers.node_repl.enabled=false -c thread_unload_delay_secs=60"
      }
    }
  }
}
```

T3 needs an absolute path: expand `~` to your home directory when pasting. The single quotes delimit plugin IDs in `launchArgs`; argument splitting removes them
before Codex receives the dotted configuration keys.

`binaryPath` must be the `~/.local/bin/codex` link, which follows Codex upgrades, never a versioned release path.
`CODEX_HOME` defaults to the shared `~/.codex`; no credential copy. To undo, remove the entry.

Precondition: `T3CODE_CODEX_LAUNCH_ARGS` must stay unset in the T3 server env. If set, it REPLACES
every Codex instance's launchArgs (codexLaunchArgs.ts:5-8), so the worker loses its trim.
Check `launchctl getenv T3CODE_CODEX_LAUNCH_ARGS` (empty), then inspect the running T3 server env:
identify its PID from `ps -axo pid,ppid,args` and check `ps eww -p <server-pid> -o command=` locally
for that variable. Do not paste the whole environment; report only whether this variable is absent.

#### C5: live one-shot after an upgrade

After every Codex CLI upgrade (noticed by `whats-new` or a `codex --version` check), the lead
dispatches this one-shot check to read-only children and only reads their reports.
`plugins._default` behaviour needs fresh evidence after each upgrade:

1. Dispatch a read-only child on the running `codex` instance to collect a current baseline of its
   app-server's MCP children by family using the same ancestry/count method below. The child returns
   family names and counts, not raw process environments; supply its report to the child in step 2.
2. Dispatch one trivial read-only delegate with `target.providerInstanceId: "codex-worker"`, the role's
   model and default service tier. Give it this task: "Walk your own ancestry from the shell/Python PID
   through PPIDs (`ps -axo pid=,ppid=,args=`) until your `codex app-server`. Record that app-server PID
   and count its children by family, including MCP descendants behind launcher wrappers. Use this
   app-server's process tree, never a machine-wide count. Report codex-security, computer-history,
   node_repl, cua_repl, BrainLayer, VoiceLayer, and every other running MCP server/plugin family;
   missing families count as zero. Compare with the supplied current baseline from the `codex` instance.
   Return counts and added family IDs only; change nothing."
3. **PASS (accepted C1 rule):** codex-security, computer-history, node_repl and cua_repl all 0,
   BrainLayer and VoiceLayer present, and no other new MCP family versus the `codex` instance.
   Disabled entries are allowed; compare running families. Missing ancestry or baseline evidence cannot pass.
4. **FAIL:** dispatch ordinary work on `codex` and report to the lead that owns the instance
   (lifecycle lead, else skill-creator), with the counts and any added families. Use `codex` for
   ordinary dispatches until the owner restores the trim and a fresh check passes.

## 2. Dispatch

Worktree bases and the single post-launch preparation read follow the canonical
[worktree launch guard](worktree-launch.md). Keep default-ref intent distinct from
`delegate_task` isolation, which uses the parent committed HEAD.

- `delegate_task` with `mode: "async"`. Use `mode: "wait"` only when this turn cannot continue
  without the result; its `timeoutMs` is the parent's wait budget and never cancels the child.
- Retain the returned `taskId` (STATUS file or lane notes). `task_status` is for a result needed
  mid-turn; `task_cancel` stops a child and its queued turns.
- `clientRequestId`: one per round, stable across retries of that same round; a new round gets a
  new id.
- `isolation: "worktree"` for anything that edits files. The worktree branches from the parent's
  **committed** local HEAD and runs project setup. Uncommitted edits and gitignored files
  (`docs.local/` briefs, `.env`) are not copied: commit what the child needs, or pass absolute paths
  into the parent checkout. Omitted isolation shares the parent checkout; keep that to read-only work.
- Set `role` to match the brief (`implementation`, `review`, `research`). Leave `runtimeMode` unset:
  a supervised mode parks the child on human approvals the parent cannot give. Restrict a child in
  its task text instead.
- The task prompt is the child's whole context; it gets no parent history. A payload over a few
  lines goes to a file, sent as `Read and follow <absolute path>`, and names the skills the child
  invokes.
- Record instruction visibility as verified, absent or unknown from actual child-load evidence.
  A file on disk or a child's self-report does not certify expanded startup context. Carry essential
  boundaries in the brief even when injection is unobservable; an unlogged expansion stays unknown
  and cannot establish a provider compliance violation.
- **Cold child = fresh child.** Prompt-cache windows are Claude ~60 min and Codex ~30 min (Dara A.,
  2026-10-19). If the lead has been idle longer than the child's window, dispatch a FRESH child with a
  compact checkpoint (brief path, PR URL and head SHA, open findings) instead of a `t3_thread_send` or
  "Read and follow" into the old child: waking a cold child re-reads its whole context uncached
  (Claude 7.4M + Codex 0.4M tokens a week, cache audit 2026-10-19). A same-PR fix round inside the
  window may still reuse the child (SKILL.md § Lead Topology #5).
- When a lane arms a `schedule_task`, record its `scheduledTaskId` in the plan
  ([large-plan § At every turn end](../../large-plan/SKILL.md#at-every-turn-end-lead)). The close-out in § 4 uses
  that record to check eligibility.

### Thread groups

- Every open top-level worker or seat sits in a group whatever its state: running, waiting, snoozed, or
  finished and not yet settled. If `standards/thread-groups.json` lists the repo it works on, that is the
  group, not its lead's; pass its id, name and icon exactly. Any other repo uses the group its lead sits
  in, so group the lead first.
- A lead joins its own repo's group if listed. Otherwise it may join the group of the lead that launched
  it or, once it has an open top-level thread of its own, open a group named for its domain, never for a
  thread title. A lead in a listed group or its launcher's stays there while it is open.
- On the other Mac (`environmentId`) the gate passes only an exact entry of that file: it cannot
  read that Mac's threads, so any other group stays refused.
- Agents never group delegate children, orc, triage, coach or owner-created threads.
- Settle a finished worker the same hour. Ungroup workers as they settle, plus any group T3 adds at
  launch against these rules; a lead leaves a domain group it opened in the same turn as its last worker.
  Ungroup only what you can group again.

## 3. Wait

- An async child's completion wakes the parent with a notification. End the turn. Do not poll
  `task_status`, schedule a wakeup, or spawn a watcher or collab monitor for it.
- "No polling turns. No collab-monitor wakes in Codex, and no "watch #410" loops. Use T3 completion
  notifications or a single bounded check." (Etan 2026-10-18, via orc collab)
- If a timer wake is unavoidable (a Monitor `timeout_ms`, `ScheduleWakeup` `delaySeconds`, a cron or
  background-watcher interval), keep the delay inside the seat's cache window: ≤50 min on a Claude
  seat, ≤25 min on a Codex seat. Never 3600 s: wakes past the window cost Claude 7.4M tokens a week
  (20 busts; 35 Monitor arms at 3600 s, cache audit 2026-10-19). Prefer the completion notification. A one-shot `schedule_task` for a duty at a set time is not a polling timer and is outside this delay cap.
- Reading a finished child yourself uses up its wake. When its final result reaches you through
  `task_status`, a `delegate_task` wait, or a `t3_thread_read` page that shows it, T3 marks the task
  read (`acknowledged`) and sends no completion wake for it. A wake already queued drops that child,
  and is cancelled once every child in it has been read. So a peek at a finished child before its
  wake replaces the wake: act on what you read in that turn, because nothing wakes you for it later.
  Reading a child that is still running, `t3_thread_wait` and `task_cancel` mark nothing.
  Source: T3 upstream `ac042a2c86e`, `OrchestratorMcpService.ts:2397-2428,2518-2545,4236-4251`
  (the reads that mark it), `:3566,4327-4391` (the ones that don't), `Orchestrator.ts:17491-17503`
  (no wake once read) and `stories/DelegatedTasks.story.ts:80-122` (a queued wake rewritten, then cancelled).
- **Children stand at `starting` after a usage limit.** When a thread hits an account's usage limit, T3
  holds that account's delegated starts, in the server's memory, until the reset time the message named.
  A limit on one model holds only that model; OpenCode counts each upstream provider by itself. Held: a
  turn an agent sends to a delegated child, whether the child is new or the lead writes to an old one.
  Not held: top-level threads, and a message Etan types himself.
  - No tool shows the hold. Its signs: children stay at `starting`, and `t3_thread_read` of the thread
    that failed shows `usage_limit` with a reset time.
  - After an early reset, or after the account was changed outside T3 (Claude too), call
    `orchestrator_capabilities {refresh: true}` once per Mac (`environmentId` for the other one). The hold
    ends when T3 sees the new sign-in, or a complete, newer usage report that has room again; then the
    children begin by themselves, a few every half minute. A report that is still full keeps the hold or
    moves its reset time. Never cancel and send them again (the work runs twice), and stop no process.
  - Room is there and they still wait? After overload errors T3 pauses and then lets a few through at a
    time. A start also waits for an earlier one in the same worktree, or for a free place while many starts
    of that account are under way. A start the provider never accepts keeps its place, so do not wait on
    it without end: find that thread and report it.
  - Source: T3 `DelegateLaunches.ts` (`reconcileQuota`, `updateLogin`, `launchKey`, `dispatch`) and
    `ProviderTurnStartService.ts` (`launches.acquire`); the hold was seen on both Macs on 30 Dec 2026.

## 4. On wake: verify, relay, settle

- A lifecycle proof links launch, first wait, completion, interruption and recovery receipts for
  the current task path. Report the first failed transition and surviving owned descendants;
  spawn success or historical results cannot certify the current T3 lifecycle.
- Session/helper launch receipts bind the owning task and PID to native process birth identity,
  not an executable basename or PPID alone. Retain ownership-unknown processes for investigation.
  Harvest and settle through the owning harness before claiming helper release. For footprint
  claims, measure process counts and physical/compressed bytes at launch, completion, harvest and
  terminal settle; report survivors with their owning session. Completion alone is not release,
  and matching executable names never justify consolidating authentication-isolated servers.
- Read the report (`task_status` summary). A DONE line is a prompt to verify, not a receipt.
- Task completion comes from `status`, `workState` and `summary` only. `workState` of `working` or
  `waiting_for_children` means the task is not finished ("a completed turn with live nested work is
  not a completed task"). A terminal status with `workState` `result_available` means it is: the
  `summary` is the final result and "remains stable after publication". Harvest it now.
- `hasPendingChildRuns` is later activity in the backing child thread, not task state:
  it "does not reopen the task", even when true after completion. It is not a reason to delay
  harvesting. Treat it as cleanup: once the summary is verified and relayed, `task_cancel` the
  `taskId` ("task_cancel stops those turns too"). (Live `task_status` contract, quoted.)
- Before relaying, verify the artifact: the PR exists and is not a draft, its head SHA matches the
  reported head, and its file list matches the scope (`gh pr view <url> --json
  headRefOid,files,isDraft,labels`). Re-run a cheap claimed check or hand it to a cheap verifier.
- Relay only the verified values, then conclude the child: no further sends for new work. At its
  PR's terminal state (merged or handed off; never at the first DONE) settle it ("settle idle workers"; "the implementer removes its worktree at
  DONE" (Etan 2026-10-18, via orc collab)).
- Before settle, require `git worktree remove` (no `--force`), then `git worktree prune`, and the
  receipt's removal proof that the path is absent from `git worktree list --porcelain`.
  Preserve dirty files or local-only commits; the receipt names the path, reason, and lead escalated to
  (`/pr-loop` § Cleanup Receipt). Neither proof nor an escalated exception = invalid receipt.
- **Cancel the lane's scheduled runs.** Before a lane settles, whoever closes it (the worker as its
  last step before DONE, else the lead before settle) runs `list_scheduled_tasks` on each Mac and
  project the lane scheduled in. It calls `delete_scheduled_task` on each task the lane created
  that has no purpose once the lane ends, such as an hourly re-check of a hunt that is over. The
  list does not say who created a task: match it against the `scheduledTaskId`s the plan recorded
  (§ 2). Leave these alone:
  - a schedule the owner created;
  - a schedule the lane did not record;
  - one whose runs still have a purpose. A scheduled-task thread ending a run snoozes to its
    next run and cancels nothing (SKILL.md § T3-native dispatch #10).

  The DONE line names them: `schedules cancelled: <ids>` or `schedules cancelled: none`. Why: a
  finished lane left its hourly runs going ("I should have stopped them when the hunt ended", a
  captain thread's close-out, relayed by orc 2026-12-20).
- Then `task_cancel` the `taskId`, `unwatch_pull_request` its PR, and `t3_thread_organize {action: "settle", threadId: <childThreadId>}`.
  Never omit threadId: an omitted threadId settles the calling lead thread.
  See /agent-routing § Goal Contract for provider release timing and the worktree caveat.
  Source: T3 upstream `96fc7b95`, `Orchestrator.ts:3851-3854,3887-3910` (settle detaches) and
  `OrchestratorMcpService.ts:2371-2423` (`task_cancel` doesn't).

## 5. Review rounds

- After the implementer's report, the repo's Claude lead starts each [reviewer](../../large-plan/workflows/reviewer.md) round with a NEW `delegate_task`, fresh `taskId` and `clientRequestId`. A Codex seat that leads a mission hands the finished report to that lead. Include the original brief, PR URL, head SHA, prior findings, responses and open objections. Count eligible rounds under the [review cap](../../pr-loop/references/review-loop.md#review-loop-one-clean-review-covering-the-head-may-merge), including disputed blockers. Never use `t3_thread_send` to the `childThreadId` for review.

## 6. Pending questions

- A child with `hasPendingQuestion` is the lead's to answer: read it with `t3_pending_request_list`
  / `t3_pending_request_read` (`threadId` = the `childThreadId`) and reply with
  `t3_pending_request_respond`. Its completion still wakes the parent afterwards.
- Routing, scope and model questions never go to Etan: "workers never ask Etan routing questions"
  (Etan 2026-10-18, via orc collab). Only an Etan-only decision becomes an `@etan` ask in the collab.

## 7. Top-level threads

- `t3_thread_launch` and `create_threads` create ordinary top-level conversations. Use them only
  when a separate or new thread is explicitly asked for. "Dispatch a worker/subagent" is
  `delegate_task`, never a thread launch.
  Exception: cross-project and linked-environment (other Mac) code writers are launched with
  `t3_thread_launch`; the procedure lives only in [cross-machine.md](cross-machine.md).
- `t3_thread_launch` has no idempotency key: after a lost response, check `t3_thread_list` before
  retrying.
- After a worktree launch, perform the [single preparation read](worktree-launch.md#exactly-one-read-after-a-worktree-t3_thread_launch).
  Acceptance alone is not success; PENDING never starts a polling or model-retry loop.

## 8. PRs

- `link_pull_request` for every PR opened in the lane, each stack layer included. The parent links
  it after verifying and checks `list_thread_pull_requests` before closing the lane.
- `watch_pull_request` is parent-owned: a child cannot watch, because its parent thread owns the PR.
  Handle existing comments first, then end the turn. On a PR-watch wake, follow the
  [waiting policy](../../pr-loop/references/review-loop.md#waiting-policy-no-polling-turns).
  `unwatch_pull_request` before handing the work back.

## 9. Owned elsewhere

- Dispatch to a linked environment (the other Mac): [cross-machine.md](cross-machine.md).
- Fresh implementer per PR, reviewer freshness, concurrency and settle timing:
  SKILL.md § Lead Topology #5. Not restated here.
- Vendors per work type and inner-loop order: SKILL.md § Routing rules (SSOT).
- Model per role: `standards/model-roles.json`; effort per `/large-plan` phase.
- Codex child and Codex-led seat limits (how long, how many, what a seat may lead, never waiting
  inside a turn, effort caps): SKILL.md § Codex seats. Not restated here.
- Timed duties (a reading, publish or cutoff at a set time): [large-plan § At every turn end (lead)](../../large-plan/SKILL.md#at-every-turn-end-lead). Not restated here.
