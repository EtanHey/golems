# Atomic workflow snapshots

The package commands `workflows:backup` and `workflows:restore` still use the two shell scripts. Keep `workflow_snapshot.py` beside them. The helper requires Python 3.8+ on a filesystem with advisory directory locks, atomic rename and directory sync. Both commands use curl.

## What a restore can see

A backup that fails before publication leaves the old selection and bytes alone. This includes an empty directory, a legacy folder with standalone templates and an explicitly empty list. A restore that overlaps publication can choose either complete generation. It finishes choosing before its first POST.

The old implementation overwrote files before replacing the list. Replacing A and adding C, then failing the list rename, made the previous A+B list restore new A beside old B. Even a successful backup could change the second request after the first was accepted.

## Publication and recovery

1. Backup fetches all pages, then exclusively locks the workflows directory. Competing writers serialize local changes. The directory stays in place as its contents change. Neither command holds this lock during network requests.
2. Under the lock, finish any committed publication left by an interrupted process. Stage the next batch in a private subdirectory on the same filesystem. Exclusive creation under the actual export names detects destination name collisions. Validate the JSON and duplicate selection, check destinations and sync staged files before publication.
3. **The first replacement of `.workflow-list` publishes the snapshot.** The versioned object contains every basename, JSON body, modification time and previous destination identity. Restore can use it immediately, even before a single flat file has changed.
4. Sync the directory, replace the selected flat files, sync again, then replace the object with the ordinary JSON array of basenames and sync once more. Unselected exports stay on disk. An empty array selects nothing.

A failure after the first rename reports a committed snapshot with incomplete finalization or sync. Keep the manifest in place. The next backup that reaches publication checks the interrupted batch before installing another. It skips matching bytes and times, restores pending files still in their recorded prior state, and stops on unrelated changes so the operator can inspect the named destination. Recovery can itself be interrupted and retried. Sync errors leave durability uncertain.

Only a private staging directory with a matching ownership record and expected contents is eligible for cleanup under the writer lock. An interruption before writing that record may leave an invisible, unclaimed directory. No staging path participates in legacy selection.

## How restore pins a generation

A committed object supplies all bytes directly. For a plain list, restore holds its descriptor open, captures contents and file times, and checks the manifest's device and inode again. Holding the descriptor prevents inode reuse. Even identical list text can refer to different generations. For a missing list, restore enumerates legacy exports and verifies the list is still absent. A change during capture, including a file read error across a change, causes a retry. Five unstable attempts fail before any POST. An invalid manifest fails closed.

The shared selector preserves filename order and separate ID-less templates. It uses zoned `updatedAt` values for an ID when all are usable, otherwise file times. A tie for newest stops the operation. Restore passes the captured bodies to curl through `-d @-`, retaining the original line-break handling. A connection failure or non-2xx response stops the restore and reports the number already accepted.

## Boundaries and verification

Upgrade both scripts together. An old reader expects an array and cannot read the temporary object. Direct readers of the flat files can see installation in progress. Only cooperating writers and restores follow this protocol. Publication needs extra memory and disk space for a complete batch. The protocol does not promise power-loss durability, consistency across upstream pages or rollback of accepted remote requests.

Run `bun test ./packages/content/src/__tests__/workflow-snapshot.test.ts ./packages/content/src/__tests__/workflow-transfer.test.ts` from the repository root. The fixtures copy the real commands and use invented records on loopback. They force publication failure, a commit during the first POST, a commit between file reads, competing writers, process death at rename boundaries and interruption during recovery. The checks cover exact request bodies, order, membership, legacy discovery, pagination, duplicate selection and accepted counts.
