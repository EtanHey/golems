# Workflow backups and restores

The content package commands `workflows:backup` and `workflows:restore` use curl and the Python helper `workflow_snapshot.py` beside the shell scripts. Upgrade all three files together. Older readers expect a list of filenames and cannot use a snapshot interrupted during installation.

## Which copy will restore use?

Keep `workflows/.workflow-list` in place, especially after an interruption. Its format tells restore where to read the last complete backup.

| What is on disk | What gets sent |
|---|---|
| Array of filenames | Only the named JSON files. An empty array means zero workflows, even if old exports remain on disk. |
| Snapshot object | The JSON bodies inside the object, even when only some flat files have been updated. |
| No manifest | Legacy top-level JSON exports, with a warning. This can include old, unselected workflows. |
| Invalid manifest or missing listed file | Nothing. Repair the listed export or create a fresh backup from a known good source. |

Restore orders the selected files by filename. Each template without an ID is independent. For duplicate IDs, restore compares zoned `updatedAt` values when all are usable and file times otherwise. A tie for newest stops the operation.

## What happens if a process stops?

Backup fetches all pages before taking an exclusive lock on the workflows directory. It stages and syncs the batch under its final basenames in a private directory. The first replacement of `.workflow-list` commits every body and file time together. Before this replacement the previous backup remains untouched.

After that commit, backup syncs the directory, installs the selected flat files, syncs again and replaces the object with the ordinary filename list, then syncs once more. New exports are owner-only (0600). Unselected old files remain. If installation stops, restore can still use the committed snapshot. A later backup publishes its own batch directly. It never needs to finish the interrupted one. Sync errors leave power-loss durability uncertain.

A hard stop may leave a private `.workflow-stage-*` directory consuming space. Git and restore ignore it. Future writers leave it alone because the name alone cannot establish ownership.

Restore holds a shared directory lock only while capturing and validating the entire batch. It releases the lock before sending the first POST. If a request fails, check the accepted count and reconcile those workflows on the server before retrying. The scripts send no rollback requests.

This protocol requires local advisory directory locks, same-filesystem atomic rename and directory sync. It needs room for the whole batch in memory and on disk. Direct reads of the flat files can see installation in progress. Upstream changes between pages and concurrent edits outside these commands are outside the protocol.
