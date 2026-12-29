# Atomic workflow snapshots

**Proposed repair.** The accompanying `workflow-snapshot.test.ts` is intentionally red on the original scripts. Keep the existing transfer tests.

## Failure and contract

`backup-workflows.sh` writes each live JSON file at lines 46–58, before replacing `.workflow-list` at line 65. After A and B, a failed attempt to publish revised A and new C leaves the old list pointing at revised A and old B. On the first backup there is no list to limit legacy discovery. Separately, `restore-workflows.sh` selects indices at lines 15–66 and reopens their paths at lines 69–77. A writer can change the second body after the first POST.

A restore must send one complete selection in order, with the bytes it validated. A failed publication leaves the last selection and bytes intact, including an empty or legacy directory. A restore overlapping a commit may choose either generation before its first POST. Once it sends one body, the choice is final. HTTP failures still stop at the accepted count. There is no transaction over the remote service.

## Keep the flat layout with a recoverable commit

Use the current list of basenames in steady state. During publication let that same path temporarily hold a versioned, self-contained JSON object with the complete new selection, exact serialized payloads and ordering metadata. This object is a **committed snapshot**. It must be readable even if none of its flat files exist yet.

1. Fetch all pages and validate the whole batch. Serialize writers using an exclusive advisory lock on a stable object such as the opened workflows directory, never the file being replaced. Finish any interrupted commit under that lock before starting another. Restores need no writer lock.
2. Stage privately on the same filesystem, outside the top-level JSON glob. Use unique hidden names, restrictive permissions and exclusive creation. Record each basename, exact bytes, file time and the prior destination state for recovery. Validate names, membership, parseability and duplicate resolution before publishing. Keep the same per-ID timestamp rules, tie rejection, standalone templates and file order during and after the transition.
3. Flush and sync the complete object, then atomically replace `.workflow-list` with it. **This rename commits the generation.** Sync the parent directory before touching flat exports. Before this point, a failed rename or malformed row leaves every live name and byte alone, even on the first backup.
4. Install each committed payload at its usual basename by same-directory atomic replacement with the recorded metadata. Sync the files and directory. Retain unrelated and no-longer-selected exports. Only after all files match, atomically replace the object with the ordinary filename list for that same generation and sync the directory. An empty list stays authoritative. This last step changes representation only.

## Pin a restore before any POST

- Open the manifest once. A committed object supplies all bytes directly. Reject malformed or unknown formats before posting. Only an absent manifest selects legacy mode.
- For a plain list, keep its descriptor open. For legacy, remember absence. Enumerate files **after** that first observation. Capture all selected bytes and metadata into private memory or a private spool before sending anything. Validate the actual captured bytes and retain the current missing-file, warning and tie behavior.
- Reopen the manifest path before accepting the capture, including on a read error. A changed device/inode or a transition from absent to present means discard the capture and retry before any POST. Keeping the original descriptor open prevents identity reuse. Equal list text alone misses two generations with identical filenames. Bound retries under writer churn and fail before any POST on exhaustion.
- Use only captured bytes for names and HTTP bodies, for example by feeding each to curl with `-d @-`. Preserve the current wire encoding and accepted-count diagnostics. Never re-open a mutable export mid-restore.

This works because a cooperating writer always replaces the manifest before touching a live export. A reader that straddles those writes either owns a complete committed object or detects the replacement. A writer starting after validation cannot affect the reader’s private bytes.

## Interruption and alternatives

- Before commit, discard only this operation’s staging. Interrupted staging stays invisible to both discovery modes. Clean up positively identified abandoned staging under the writer lock.
- After commit, keep the complete object authoritative until installation finishes. Report a committed snapshot needing recovery separately from a failed publication. If a sync fails, report durability as uncertain and stop advancing. The next writer verifies the object, skips matching files, repairs destinations still in their recorded prior state, and finalizes the list. Stop on unrelated edits instead of overwriting them. Recovery can itself restart at any step.
- Replacing each JSON independently still permits a mixed batch. Locking only the selection leaves the later path reads exposed. Holding a lock through HTTP blocks publication and still needs crash recovery. Immutable generation directories plus a pointer are another sound option if changing the flat export layout, lifetime management and legacy tooling is acceptable.

The temporary object costs extra space. A legacy script that expects a list will reject the object during recovery. Both cooperating scripts must be upgraded together. Check directory locking and sync behavior on target filesystems. Uncoordinated external writers, power-loss durability and upstream consistency across paginated requests are outside the regression proof.

## Proof for the repair

Run `bun test ./packages/content/src/__tests__/workflow-snapshot.test.ts` in an isolated fixture environment. The original has one passing sequential control and six failing byte comparisons. The rename hook runs a restore inside the publication window and then raises an error. The loopback handler completes a second backup while withholding the first POST response. Neither schedule uses a sleep.

For a repair, require all seven cases and the existing transfer tests to pass. Also force interruption before and after the commit rename, between flat replacements, during recovery and at final list replacement. Exercise a reader spanning capture with unchanged list text and two serialized writers. Check exact bytes, membership, warning behavior, empty selections, cleanup and restart consistency. If the publication primitive changes, move the fault to that actual boundary and prove the original failure again.
