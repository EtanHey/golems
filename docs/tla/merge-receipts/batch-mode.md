# Declared batches: source correspondence

Batch mode adds a separate admission path. The existing MergeReceipts model still checks
the default single-PR path. Its two-PR state space does **not** prove batch admission,
the four-member ceiling, body declarations, coverage metadata, or the two-hour deadline
measured from the first member. These are checked by the synthetic history tests and the
real-git/CLI fixture in `scripts/tests/ratchet-{live-freshness,batch-cli}.test.mjs`.

Changed-source mapping:

- `check-comment.mjs`: ordinary `CIRun` still uses `checkVerdict`. Explicit batch PRs defer
  Mac admission to the tip; this new alternative is outside `CheckAccepts` and
  `ReceiptMatchesMerge` (the model assumes per-PR Mac receipts).
- `post-merge-live.mjs`: default lease lookup, hook pin, status and live row order are unchanged.
  Batch selection reads first-parent guarded merges before these actions and repeats the
  selection before rows and before adding coverage. `LivePost` still describes the live
  verdict; the following coverage PATCH is a separate step. A crash between them leaves no
  coverage and cannot close a batch. A changed tip refuses coverage.
- `live-freshness.mjs`: default `Fresh` and bounded prior-receipt grace remain. Explicit batch
  admission has its own bounded interval, measured from member 1, not the latest merge.
  A passing live verdict, matching coverage and exact-tip Mac PASS close the batch
  (short closure additionally records a reason and the declared total). Before that,
  any member's failed verdict or a late receipt blocks PRs and scheduled freshness; only
  the next ordinal declaring the active id/total can use PR admission. No prior-receipt fallback
  runs after a batch failure. These additions are outside the existing `Fresh` operator.
- `guarded-paths.sh`, `guarded-set.mjs`, hook pin/status, lease token and live-row producer
  are unchanged. Receipt coverage lists the merged PRs and SHAs, not branch heads.

The verification skill names sync commit `475763a465b9e8f12d9706b0ba7efdb71522e34e`.
That object was unavailable locally and origin returned `not our ref`; the historical
sync-to-source diff could not be checked. Do not advance that sync pin or treat the TLC
pass as batch-model coverage. The PR needs lead-routed design-conformance review.

## Review round 1 corrections

Admission now checks `candidate.index = merged member count + 1 <= total` BEFORE merge,
and a closed/previously used id cannot start another batch. Totals are 2–4; every member
must touch guarded paths. Merged declarations come from first-parent commit messages,
not mutable PR bodies. Historical ids are read from those immutable messages.

The batch wrapper runs the existing scratch-HOME Mac producer with `--install <tip>` and
an explicit open lease. It publishes the resulting tip-bound Mac verdict; closure now
requires that verdict plus passing live coverage. `--close-short <reason>` records the
shortfall and reason, and runs the same checks at an incomplete batch's current tip.
These batch transitions remain outside MergeReceipts; their admission, missing-Mac and
short-recovery cases have fail-first tests. Default single-PR model actions remain intact.

## Final review corrections

`--batch` and recovery now create a detached instrument worktree at the guarded tip,
verify HEAD/clean/detached before and after the run, and remove it without force. The
producer's `--batch-tip` mode independently checks the instrument checkout; `--no-post`
cannot downgrade a refusal in this mode. Rows and instruments come from the tip tree.

Merged PR-body and commit-message declarations must agree. Disagreement never receives
grace or silently falls back to the ordinary path; normal `--merged-pr` also refuses a
batch-declared PR. Explicit `--close-short` recovery records both declarations and all
actual members, requiring the same Mac/live proof, even for a complete mismatched batch.
The original model does not cover these worktree/provenance/recovery transitions; tests
exercise them. The default single-PR model and its limitations remain unchanged.
