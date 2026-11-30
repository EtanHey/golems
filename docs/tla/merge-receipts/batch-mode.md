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
  An exact passing final-tip verdict plus matching coverage closes the batch. Before that,
  any member's failed verdict or a late receipt blocks PRs and scheduled freshness; only
  candidates declaring the active id/total can use PR admission. No prior-receipt fallback
  runs after a batch failure. These additions are outside the existing `Fresh` operator.
- `guarded-paths.sh`, `guarded-set.mjs`, hook pin/status, lease token and live-row producer
  are unchanged. Receipt coverage lists the merged PRs and SHAs, not branch heads.

The verification skill names sync commit `475763a465b9e8f12d9706b0ba7efdb71522e34e`.
That object was unavailable locally and origin returned `not our ref`; the historical
sync-to-source diff could not be checked. Do not advance that sync pin or treat the TLC
pass as batch-model coverage. The PR needs lead-routed design-conformance review.
