---
name: catch-up
description: "Triggers: catch up, catch me up on this thread or PR, is this PR still needed. NOT fleet status (orc) or a topic (eli5)."
---

# catch-up

Bring the owner back into ONE old thread with the least reading, or clear the thread out when its
work is no longer needed. Run it in the thread being caught up, every time "catch up" or "catch me
up" is said there; a thread may be caught up many times.

## Scope

- **This skill:** one thread or one PR. Is its work still needed? Then DROP it or CONTINUE it, and
  end with the four-part summary.
- **Not this skill:** "catch me up on everything", the fleet, what everyone is doing, a status
  board → `/orc`. "Explain X simply", "I know nothing about X" → `/eli5`.
- **Not pstack's `ketchup`:** that recaps a chat since your last message and checks nothing. Leave
  it alone; it does a different job.
- Not the retired `catchup` skill: that name is gone and stays retired.

Built from the lessons of a public catch-up workflow (owner ruling 21 Dec 2026: adapt it, don't copy
it), fitted to our doors, review routing and git guards.

## 1. Is this thread's work still needed?

Fetch first, then check live state, never memory:

```sh
git fetch origin
gh pr view <N> --json state,mergedAt,closedAt,isDraft,headRefOid,mergeStateStatus,statusCheckRollup,reviewDecision
```

Answer four questions, each with the evidence you read:

1. **Did its PR already merge or close?**
2. **Is the problem still present on the default branch?** Read the code on `origin/<default>`.
   Was it fixed by another commit, or made obsolete by a later change, such as a deleted file or a
   new design? `git log origin/<default> --since=<branch point> -- <paths it touches>` finds candidates.
3. **Is another thread's PR further along?** Look for open or merged PRs on the same files or issue.
4. **Is it still worth the owner's attention?** A tiny win on code that is about to be replaced may not be.

**DROP only when the evidence is clear.** When it is borderline, CONTINUE and say what made it close.

## 2. DROP: close, notify, stop, keep data, hand back

1. **Close only what this thread owns:** its own PRs, plus issues it opened that are now obsolete.
   Give each a one-line reason that links the evidence, e.g. "Fixed on master by #812." Never close,
   merge or edit another thread's or another person's PR or issue. When closing in favour of another
   open PR, leave the shared issue open for that PR.
2. **Notify, within the doors.** If another agent's PR in the owner's own repos supersedes ours, a
   comment there linking ours is fine. A message to a real human (their PR, an email, a chat) is a
   one-way door: ask the owner first.
3. **Stop only what this thread started, by recorded handle.** A T3 task: `task_cancel` with its
   `taskId`. A process: its PID, after you check its command line. **Never by port, process name or
   pattern** (no `pkill -f`, no `lsof -ti :PORT | xargs kill`).
4. **Keep data and report it.** Branches, databases, scratch files and other data stay by default,
   even the ones this thread made: a recorded name proves what a thing is, not that it is safe to
   delete (an unmerged branch or a task database can hold the only copy of something). List each one
   in the receipt. Deleting data needs the owner's authorization. Even then, a branch delete goes
   through `/git-guardian` (a fleet branch through its archive route,
   `scripts/fleet/archive-and-delete-branch.sh`); `scripts/guarded-remove` handles only the files and
   folders it supports; never `rm`. Shared data, the owner's uncommitted files and anything without a
   recorded handle are never deleted.
5. **`unwatch_pull_request`** for every PR this thread watches.
6. **Schedules: cancel only the expired ones this lane made.** Run `list_scheduled_tasks` on each
   Mac and project the lane scheduled in. Cancel one (`delete_scheduled_task`) only when all three
   hold: this lane created it, the plan recorded its `scheduledTaskId`, and its purpose has ended.
   A schedule the owner created, one the lane did not record, and a recurring one still serving
   another purpose all stay. A scheduled-task run that ends snoozes to its next run and cancels
   nothing. The receipt says `schedules cancelled: <ids>` or `schedules cancelled: none`
   (`agent-routing/references/t3-native.md` § 4).
7. **Worktree: preserve data, then the implementer removes its own.** Plain `git worktree remove`
   refuses a dirty tree but deletes ignored files, `docs.local/` included. Before any removal,
   copy every file you keep, ignored data included, out of the checkout and check the copy (`cmp` or
   `shasum` against the original; for a SQLite DB, `sqlite3 <db> ".backup <dest>"`, then
   `PRAGMA integrity_check` on the copy). A list of paths is not a copy. If a copy cannot be made
   and checked, keep the worktree and escalate its path and reason to your parent. Once the lane is
   released, remove your own worktree: `git worktree remove <path>` (never `--force`), then
   `git worktree prune`. The receipt carries
   `worktree: removed: <path>; proof: absent from git worktree list --porcelain after git worktree prune`.
   The parent verifies that line and never removes a worker's worktree itself, except leftovers of
   settled or merged lanes (`/large-plan`, cleanup receipts).
8. **Hand back, or settle only when nothing needs the checkout.**
   - **Delegated worker** (a lead or parent started you): do not settle. Post the DROP receipt (what
     you closed, stopped, kept and copied, the schedules cancelled, and the worktree proof or
     escalation) to the collab or inbox your brief names, and hand back. The parent verifies the
     proof, harvests and settles you (`agent-routing/references/t3-native.md` § 4).
   - **Directly invoked worker** (no parent; the owner talks to this thread): settle only after the
     same checks: every close and stop succeeded, steps 6 and 7 are done and in the receipt, and
     nothing still needs the checkout. Then `t3_thread_organize` with `settle` is your last tool
     call, after the receipt.
   - On any failure, report the blocker and stay unsettled. **A lead thread is never settled by
     catch-up** (`large-plan/workflows/collab.md` item 7, sweep precedence 1).

## 3. CONTINUE: check fit, update, verify

1. **Look for conceptual conflicts first.** Read what changed on the default branch since the branch
   point in the areas the PR uses: renamed or moved paths, changed function signatures or
   invariants, new rules in skill or instruction text. **A clean merge or rebase does not prove the
   implementation still fits.**
2. **Found a conceptual conflict? Stop before pushing.** If the PR needs new code to fit the
   default branch, beyond the merge itself (call sites to adapt, a moved path, a broken invariant),
   the approach has changed, even when the fix looks small. Push nothing and commit nothing. Put
   the smallest credible rewrite in the summary as the next step (for example, "change the 3
   `loadConfig(path)` calls to the new object form"), for the owner or the lead to approve.
3. **No conceptual conflict: update the branch the `/pr-loop` way.** In golems, run
   `bash scripts/ratchet/guarded-paths.sh origin/master HEAD` first: exit 0 means the PR touches
   guarded paths and its Mac table must be rerun at the new head; exit 2 is a stop. Default to
   `git merge origin/<default>`: it needs no force push. Rebase only when there is a reason, and
   then the push is a force push: it goes through `/git-guardian` and the human-confirm-gate, and
   `--force-with-lease` is never a way around that check. Never push to the default branch.
4. **Verify the update kept the intent.** After a rebase, `git range-diff <old-base>..<old-head>
   <new-base>..<new-head>`. After a merge, compare the PR's net change before and after
   (`git diff <old-merge-base> <old-head>` against `git diff origin/<default>...HEAD`).
5. **Run focused checks** for the touched area. Never call it green without the output.
6. **Re-review follows `/agent-routing`**, never "whoever reviewed before". A worker never starts
   its own reviewer; ask the lead.

## 4. The 15-second summary

End every catch-up, DROP or CONTINUE, with these four parts and nothing else. No commit logs, no
diff play-by-play.

- **What this is:** one sentence.
- **Where it's at:** PR link, what is built, update status (merged in, rebased, untouched and why),
  live CI and review state.
- **What's left:** 1 to 3 bullets.
- **Next step:** one action or decision, your recommendation first.
