# Trim build output on settlement

`scripts/trim-builds <absolute-worktree-path> [--dry-run]` trims exact ignored
directories named `node_modules`, `.venv`, `venv`, `.build`, `dist`, `.next`,
`__pycache__`, `.pytest_cache`, or `DerivedData`, including nested outputs.
The main checkout is refused. No whole worktree is removed.

## Worktree in use: refuse everything

Before any candidate, and again under the receipt lock before each removal, any
of these conditions stops further trimming. Worktree refusals print one
`REFUSED<TAB><worktree><TAB><reason>` line on stderr and write one receipt row
on a non-dry run.
Exit 4 covers a KEEP hold, T3 bindings during trimming, and unreadable T3 state
during trimming. Other refusals exit 1. `settle-worktree` stops before filing
after exit 4 or any failed `--settle-check`.

1. **A process works inside it.** `lsof -nP -d cwd -F pn` lists every process's
   current directory; any at or below the worktree (any depth, case-insensitive)
   refuses. This catches a detached push or test suite that holds no descriptor
   under `node_modules` at that moment, which the per-candidate `lsof +D` misses
   (the Fri 11 Dec 2026 loss on the M1). The caller's own process chain (this
   process and its ancestors, from `ps`) is excluded. T3 runs a
   settle command in a subshell of a terminal shell whose cwd is the worktree being
   settled. When `T3CODE_WORKTREE_PATH` names this tree and the command has a
   controlling terminal, allow helpers on that terminal ten seconds to finish
   on the initial check and one second per recheck under the receipt lock.
   A PID missing from `ps` may have started before `lsof` ran. Retry it within
   the same limit, refusing if it remains. Repeat both scans with up to
   150 ms between them. Trimming requires a clear scan. A controlling terminal
   belongs to one session, so this includes background jobs in other process
   groups, regardless of start time. A known process on a different terminal
   or without one refuses immediately, as does any other cwd user on a manual run. Refusals
   pair each PID with its short name (`ps ucomm`, never arguments), or
   `unknown` if unavailable. lsof warnings, errors or timeouts refuse. Only processes visible to the
   current user are seen (no sudo). A worktree path that is not printable ASCII is
   refused, since lsof escapes such names.
2. **Another unsettled T3 thread is bound to it.** T3 gives a settle script
   `T3CODE_PROJECT_ROOT` and `T3CODE_WORKTREE_PATH` but no thread id, and the
   `t3 thread list` CLI hides subagent children (the shared-worktree case that
   matters). So the script reads T3's projection read-only
   (`$WORKTREE_GC_T3_DB`, else `$T3CODE_HOME/userdata/statev2.sqlite`, else
   `~/.t3/userdata/statev2.sqlite`; `mode=ro`, never written), table
   `orchestration_v2_projection_threads`. Every non-deleted row whose
   `payload_json.worktreePath` is bound to the worktree (below) and whose
   `settledOverride` is not `settled` refuses. That is T3's own definition of
   settled (`ThreadSearch.ts`). Archived but unsettled threads also refuse. The
   settling thread itself is already settled when T3 runs the script, so it never
   blocks itself. In a settle run, check 3 also applies.

   A thread is **bound** when its `worktreePath` is the worktree or inside it,
   comparing each path both as written and as its realpath (symlinks in any
   existing prefix resolved), all compared like T3's `worktree_path_key` index:
   trimmed, `\` to `/`, no trailing slash, lowercase. A thread path that no longer
   exists still matches by its written form. One implementation,
   `scripts/lib/t3-bindings.py`, serves both checks and `settle-worktree`.
3. **Another T3 thread is bound to it (settle runs).** See
   [Settle refuses when another thread is bound](#settle-refuses-when-another-thread-is-bound).
   - Covered: any thread on this Mac's T3 server, subagents and side chats included.
   - Not covered: threads on another Mac or another T3 home. A missing table or
     column, an unreadable database, or a settle run (`T3CODE_WORKTREE_PATH` set)
     with no database refuses. So does any non-deleted row whose record cannot be
     read, naming its thread id (`unreadable T3 thread record (<ids>)`): invalid
     JSON, no `worktreePath` key (T3's schema requires it, so a missing key means
     the payload changed shape, as after a key rename), or a field of the wrong
     type (`worktreePath`, `settledOverride`, `settledAt`, `lineage` and its
     `parentThreadId`, `rootThreadId`, `relationshipToParent`, `sideChat`). This
     holds for manual runs too. A deleted row is read only as the parent of a
     bound thread (below), and refuses the same way when unreadable. A manual run on a
     machine with no T3 state skips this check and still runs check 1.
   - Race: a thread bound or a process started after the final check is not seen.
     This is not filesystem fencing.
4. **A KEEP marker holds it.** An active, malformed or unreadable
   [KEEP marker](worktree-gc.md#keep-a-worktree-until-a-deadline), or a failed or
   timed-out marker checker, stops trimming and filing. An expired marker is
   reported and normal checks resume. Dry runs report the hold without writing
   a receipt. A KEEP hold still exits 4 if its receipt cannot be written.
   T3 itself ignores `golems-keep.json`. To keep a T3 worktree until you release
   it, run `git worktree lock --reason "why" <path>` from the main checkout.
   Release it with `git worktree unlock <path>`. The lock protects the worktree
   from removal. Keep the marker while you also need to preserve build output.

A settling thread whose own provider process is still alive with its cwd in the
worktree also refuses; that run trims nothing and T3 does not retry it.

## Settle refuses when another thread is bound

T3 skips the settle script only when the settling thread's PARENT has the
identical `worktreePath` string; it does no realpath check and looks at no other
thread (T3 nightly 6068, `apps/server/src/orchestration-v2/ThreadSettlementService.ts:775-818`,
`runSettleScript`). So `settle-worktree` first runs `trim-builds --settle-check
<worktree>`, which trims nothing, and refuses both steps while a KEEP marker
holds or any non-deleted T3 thread other than the settling one is bound to the
worktree. Settled, archived and unsettled threads all count.

T3 passes no thread id, so the settling thread is identified from T3 state the
way T3 chose it: a settled, non-deleted thread whose written `worktreePath` equals
`T3CODE_WORKTREE_PATH` exactly (T3 sets that variable to the thread's projection
path verbatim, `:802` and `packages/shared/src/projectScripts.ts:46-47`), minus a
child whose parent shares the path (T3 skips its script, `:810-816`). T3 reads that
parent with `getThread`, which returns deleted rows too (t3code b053e816,
`apps/server/src/orchestration-v2/ProjectionStore.ts:7251-7268`), so a deleted parent
on the same path also rules its child out.

- Exactly one such thread: it is the settler; every other bound thread refuses,
  except the settler's own chain (below).
- More than one: refuse, naming them (`cannot tell which thread is settling: N
  settled threads bound by T3CODE_WORKTREE_PATH could be the settling one (...)`).
- None, in a settle run: refuse (`cannot tell which thread is settling`).
- A manual run (`T3CODE_WORKTREE_PATH` unset) has no settler, so any bound thread
  refuses; with no T3 state at all the check passes, as in check 2.

**The settler's own owner chain counts as the settler.** T3's storage cleanup
treats a parent and the threads below it whose every link up to it is a subagent
or a side chat (same `rootThreadId`) as ONE owner, and can remove that worktree
once the settle script returns, whatever its exit status (t3code b053e816,
`apps/server/src/storageCleanup.ts:245-271` `worktreeOwner`, used at `:1580-1582`
and `:1653-1654`). Refusing there would mean the `docs.local` files are never
filed, then removed. The check mirrors that rule in three steps:

1. **Group by real path.** T3 groups live threads by REAL path: threads storing one
   checkout through different symlinked spellings are one group (`:1496-1508`,
   `:1561-1565`). The settler's group is every bound thread whose `worktreePath`
   has the settler's real path (T3's key: the resolved path's realpath, or the
   resolved path when that fails). Case is not folded: T3's `pathKey` folds it only
   on Windows (`:357-360`) and Node's `realpath`, like Python's, keeps the written
   case, so a case-only spelling is another group and refuses.
2. **Find T3's owner of that group, whichever thread is settling.** `worktree_owner`
   is `worktreeOwner` ported as is: a single thread owns itself; otherwise the group
   needs exactly ONE top (a thread whose parent is not in the group), and every
   thread's walk up to it must link by `relationshipToParent == "subagent"` or
   `sideChat == true`, carry the top's `rootThreadId`, find each parent inside the
   group, and never repeat a thread. No owner (two tops, no top, a cycle, a fork or
   other link, another `rootThreadId`, a parent outside the group) means T3 keeps
   the worktree as "shared by N threads", so NOTHING is folded and the settle
   refuses. This is checked before any thread is counted as the settler's, so a
   parent cycle through an alias cannot pass.
3. **Fold only settled chains.** With an owner, a thread counts as the settler when
   every thread on its walk up to the owner, the owner included, is settled. The
   owner can be the settler's parent through an alias: a settling subagent on the
   real path whose parent stores an alias is folded with that parent, because T3
   runs that child's script (the paths differ) and can then remove the worktree.

Everything else refuses, through an alias or not, named in the refusal:

- a fork (`relationshipToParent == "fork"`) or a thread below a fork: T3 has no
  owner and keeps that worktree as "shared by N threads" (`:1653-1654`);
- an unrelated thread, settled or not, a thread with another `rootThreadId`, or
  one whose parent is outside the group: a second top, so no owner;
- a thread in a subdirectory of the worktree, or one whose path no longer
  resolves to the settler's real path: another group, for which T3 keeps the
  worktree (`:1645-1654`);
- an UNSETTLED thread on the chain, and every thread below it: T3 keeps the
  worktree while it runs (`:1656`, `storageCleanupThreadIdle`). An unsettled child
  that is idle does not stop T3's removal under its age, merge or settled-days
  rules, and T3 skips the child's own settle script while its parent shares the path
  (`ThreadSettlementService.ts:810-816`), so that worktree is retried only by the
  nightly collector. Delegated children auto-settle when their work is done
  (`ThreadSettlementService.ts:363-375`), which keeps this window short.

With no owner, the threads named are those not on a settled chain to the
settler's own top (falling back to every other group member), so the refusal
names the thread that breaks the chain.

A refusal prints `REFUSED<TAB><worktree><TAB><reason>`,
appends one receipt row (`trigger` as below, outcome `REFUSED worktree: <reason>`),
and makes `settle-worktree` exit nonzero without running `worktree-close`. A
passing check writes no row. The trim run then repeats checks 2–4 under the
receipt lock before each removal.

**A late binding or KEEP hold still stops filing.** If the trim exits 4,
`settle-worktree` stops before `worktree-close`. Right before filing it runs
`--settle-check` again, so a thread binding or KEEP hold after the trim also
stops it. A trim failure for any other reason (a
busy candidate, a process working in the worktree) still files, as before. A
thread bound or marker written between that last check and `worktree-close` is
not seen. Filing only copies.

Each check reads T3 state once: `trigger` and the first check share one read, and
only the repeat under the receipt lock reads again, so a locked database (10 s
timeout per read) delays a refusal by one timeout per check.

**A refusal skips filing.** A late refusal keeps the remaining build output.
The worktree is retried at the next settle of a thread bound to it, or picked up by the nightly
collector (`worktree-gc.sh --apply`, [Worktree cleanup safety](worktree-gc.md#nightly-collector)),
which applies its own T3 binding guards.

## Candidate checks

The command ports the closed worktree-GC branch's conservative rules: candidates
must be ignored, contain no tracked or nonignored files, Git metadata, notes,
or special files. Protected names and `.build*` prefixes are compared with
`casefold()`; Git tracked/nonignored queries use literal, case-insensitive pathspecs. Nested repositories, `docs.local`, `.git`, the whole
`.build.noindex` subtree and unknown `.build*` roots are kept. Symlink candidates
and candidates reached through a symlink parent are refused. Internal symlinks
(including dangling links and links to outside targets) are unlinked without
following them; their targets are untouched.
`lsof -nP +D` must report no descriptors; warnings, errors or timeouts refuse
removal. Checks repeat immediately before deletion. A refusal returns nonzero;
other independent candidates may already have been trimmed. This is a build-only
guard, not a check that the entire checkout is clean, pushed or merged.

Removal uses `shutil.rmtree(path, onexc=stop)` on Python 3.12+ and its
`onerror` equivalent on older Python (including CI Python 3.11), stopping at the
first error. Deletion is permanent; partial removal can occur. No Trash command runs.
Non-dry trim runs and refused settle checks append rows to
`<target repository main checkout>/docs.local/trim-builds/receipts.tsv`:
`path<TAB>bytes<TAB>mtime<TAB>trigger<TAB>outcome`.

| Outcome | path | bytes, mtime |
|---|---|---|
| `TRIMMED` | removed directory | allocated bytes unlinked, directory mtime |
| `REFUSED worktree: <reason>` | worktree | empty |
| `REFUSED: <reason>` | refused candidate | empty |
| `NOTHING: no build output found` | worktree | `0`, empty |

A run that cannot write its receipt row exits nonzero, an empty run included.

`trigger` says who ran it: `t3-settle thread=<id> (the one settled thread bound by
T3CODE_WORKTREE_PATH)` from T3 state, `t3-settle thread=unknown (<why>)` (including
the ambiguous case), or `manual ppid=<n> thread=unknown (no T3 settle environment)`.
The thread id is identified from T3 state because T3 passes none. Rows from
#1511 (before settle identified the settler this way) say `(inferred: latest
settled thread bound to this worktree)`. Rows from before receipts had a trigger
column have only the first three fields (all `TRIMMED`, trigger unknown); readers
treat a 3-field row that way. No script reads the file today. Tabs and newlines in fields become
spaces. A run that fails before the main checkout is known (not a linked
checkout, main checkout refused) cannot locate the file and writes no row.
Bytes count `lstat().st_blocks * 512` once per removed inode, excluding file
inodes with hardlinks outside the candidate. Internal symlink targets contribute
no bytes. This records allocated blocks unlinked by actual removal, not a move
to Trash or logical file length. APFS clone/snapshot sharing and concurrent disk
activity mean exact volume free-space gain remains UNKNOWN; do not report this
field as a measured volume delta. Dry-run writes no receipts.
Dry-run stdout is readable TSV with header `path<TAB>bytes<TAB>reason`, one row
per eligible candidate. Refusals go to stderr and return nonzero; never treat an
incomplete list as approval. Before the first real use on **each Mac**, the lead
posts this dry-run list before applying. A posted list does not replace the
checks repeated by the apply invocation.
The receipt is locked and opened before removal, flushed/fsynced after it. An
interruption or write error after removal can leave a missing receipt; neither
this nor lsof prevents a concurrent writer from starting after the final check.
Run only after producers have stopped. This is not filesystem fencing.

## Register in T3 (lead applies after merge)

The current golems settle command runs only `trim-builds` and files nothing.
After the updated script lands, replace that entire command with the
`settle-worktree` command below. In the project's root `t3.json`, update the
settle entry in `scripts` and keep the other entries. The command first leaves
the worktree where T3 started the terminal.

```json
{
  "scripts": [
    {
      "name": "File merged worktree and trim build output",
      "command": "cd \"$T3CODE_PROJECT_ROOT\" && \"$T3CODE_PROJECT_ROOT/scripts/settle-worktree\" --hold-on-filing-error \"${T3CODE_WORKTREE_PATH:?worktree required}\" || [ $? -ne 4 ]",
      "runOnSettle": true,
      "stopOnSettle": false
    }
  ]
}
```

T3 leaves a failed settle terminal open and keeps every worktree with an
open terminal. The flag maps a filing failure to exit 4,
so the suffix keeps the terminal open just as it does for KEEP, including
binding or state holds during trimming. Without the flag, direct callers get
the original filing error (usually 1 or 2). Filing status 3 means unmerged
work, which the wrapper keeps and handles internally.

An ordinary trim failure still allows filing. The suffix lets T3 close the
terminal after that failure if filing succeeds or the work is unmerged.
An ordinary precheck failure, a checkout error, a failed `cd` or a missing
script lets T3 close the terminal **without filing**.
Check stderr and the receipt for refusals even when T3 sees success.

The command first refuses both steps while a KEEP marker holds or another T3 thread is bound
([above](#settle-refuses-when-another-thread-is-bound)), then runs the build trimmer, then checks the settled
binding and merged HEAD and files a verified archive synchronously. T3's
original terminal protects the checkout from storage cleanup until the command
returns. Filing only copies data and does not take the removal lock.
A proven unmerged tree skips filing after the trim. An undetermined filing
reports its hold even if trimming succeeded. If the hold occurred before archive
creation, retry through T3 settlement after it clears. Once the dated branch
directory exists, a same-day retry refuses that destination, even if filing was
incomplete. Keep the failed settle terminal open to protect unfiled notes.
Preserve the existing archive and retry on a later day, or save the newer
notes by hand outside the worktree before closing the terminal.
T3's official cleanup owns
worktree removal and may retain a tree with local changes. See [Worktree cleanup safety](worktree-gc.md#close-one-owned-worktree).
Do not register multiple settle scripts: T3 selects the **first** one with
`runOnSettle: true`; combine with an existing settle command if necessary.
Project settings overrides can supersede `project.scripts`; check the effective
project scripts in T3 after registration. This PR changes no project config.

Source checked locally (not proof of installed T3 behavior):
`apps/server/src/orchestration-v2/ThreadSettlementService.ts:756-805` closes
terminals and invokes the project's settle script only for an existing, owned
worktree. Root-checkout threads and children sharing their parent's worktree
skip it. `project/ProjectSetupScriptRunner.ts:494-518` selects the settle script
and passes `projectScriptRuntimeEnv` from `packages/shared/src/projectScripts.ts`:
`T3CODE_PROJECT_ROOT` is the project root and `T3CODE_WORKTREE_PATH` the thread's
worktree. `packages/contracts/src/t3ProjectFile.ts` defines `t3.json` and
`runOnSettle`. Settlement is distinct from a provider run simply ending.

## Targeted verification

```sh
python3 -m unittest discover -s scripts/tests -p test_trim_builds.py
bats scripts/tests/test-worktree-close.bats
```

The in-use cases run a real `sleep` child with its cwd in a fixture worktree and
use the installed lsof; the T3 cases use a fixture database under the test's
`T3CODE_HOME`, never this Mac's real T3 state.

Fixtures use disposable repositories under `docs.local/trim-builds`. Deterministic
lsof stubs cover errors and idle/busy outcomes; a real open descriptor test also
checks the installed lsof. Tests guard against calling system Trash, including
when replayed against the old implementation. No real working tree is trimmed.
`local-run.sh` is unchanged from master; its existing scratch teardown remains
outside this command.
