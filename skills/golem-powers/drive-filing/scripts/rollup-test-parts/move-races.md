# Preserving both writers during a rollup

Repair proposal for [the two move races](../rollup-move-races.test.mjs).
The tests exercise the real [rollup CLI](../rollup.mjs) on synthetic data.
Production is unchanged.

## Failure evidence

At `32304b58f1dbd2216309c6431ba6b5b971c836f6` both cases exit successfully,
publish a handoff and mark the run complete. The tests fail at their final
comparisons. Both writers have already published their prepared entries.

- After the file link, both identity reads see the original. The editor
  replaces the source name before unlink. Unlink removes the revision.
  The destination still matches the intent, so reconciliation accepts it.
- After the destination check, another organizer publishes an empty folder
  while progress is being recorded. On macOS the rename replaces that
  folder with the source, destroying the other organizer's inode and mode.

The regression requires every version to be recoverable at a journaled
location. A directory clash must preserve both original directory identities,
permissions and contents. Both cases must report conflict, exit nonzero
and withhold the handoff and completion marker.

## Proposed moves

Serialize cooperating applies through recovery and publication. Editors
can still save independently. Pin each parent directory and record the
scanned device, inode and type with full precision. Recheck existing safety
rules before moving. Keep newly held items in place.

Use a single same-filesystem operation that fails if the destination exists.
Candidate backends to verify are Darwin `renameatx_np` with `RENAME_EXCL`
and Linux `renameat2` with `RENAME_NOREPLACE`. Refuse unsupported operations
and cross-device moves. Rechecking paths still leaves a race. Ordinary
rename can overwrite a directory and a copy can leave a partial tree.

- **Directory** — move directly to the monthly name without replacement.
  Check the resulting identity and whether the source reappeared.
- **File** — first persist a versioned immutable intent naming the source,
  destination and a unique private recovery slot under the excluded
  `docs.local/_drive-filing/` journal on the same volume. Record possible
  locations before mutation. Keep the exclusive hard link to the monthly
  name so the original survives an atomic save. Check both identities.
  Replace the public unlink with a no-replace move of the source into
  the private slot. Examine the entry actually captured.
- **Displaced revision** — persist conflict with every surviving location.
  Restore the revision only by moving it back without replacement. If
  another save has arrived, keep the captured revision in its reported
  slot. Update locations and keep the run blocked even after restoration.
  Never publish an unexpected entry under the original scan result.

## Recovery after interruption

Inspect all intent names without following links before any new move.
A recorded conflict stays open. In this table a match means the scanned
identity and type, with eligibility checked again.

| Evidence | Action |
| --- | --- |
| Only the original source matches before the move | Retry exclusively if still eligible, otherwise leave it held. |
| Source and destination both present | Preserve both. Treat uncertain link ownership or any replacement as a conflict. |
| Only the matching directory destination remains | Reconcile the move after checking the source stayed absent. |
| File destination and owned recovery slot both match, source absent | Flush the affected directories and durably record verified capture before retiring only the private duplicate under exclusive control. |
| Only the matching file destination remains | Require proof of verified capture. An interrupted unlink in an older intent can look identical to success. |
| Unexpected slot, missing evidence or contradictory identities | Keep every entry, report the progress path and stop the batch. |

Rescan the final public inventory. Only after all moves reconcile may a
run publish a handoff, finish progress and write the completion marker,
in that order. Validate any previously published handoff before resuming
the missing receipts. Never overwrite a handoff or infer success from
one remaining path.

The guarantee starts when the original is linked. Hard links cannot
preserve old bytes during in-place writes. A racing replacement can reach
the private slot before inspection. If even temporary relocation is
forbidden, require cooperation from writers or stop before capture.
Arbitrary writers inside the private journal are outside this design.

Before shipping, replay both cases and the existing recovery tests.
Interrupt after each namespace change and journal transition. Retry twice,
including an occupied slot and a second editor save during restoration.
Prove the native operations on each supported filesystem and exercise
unsupported operations. Those results remain open.
