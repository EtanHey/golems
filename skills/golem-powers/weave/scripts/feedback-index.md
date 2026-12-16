# Feedback index v1

Run locally with Python 3.10 or newer. The CLI reads JSON files and prints one JSON object.
It never fetches source records. Use synthetic data or upstream projections that have already
discarded all content. Only numeric identifiers and fixed enums are accepted.

```sh
umask 077
python3 feedback-index.py manifest.json publications.json feedback.json playback.json > index.json
```

A complete reconciliation exits 0. Exit 1 writes the partial result and explains the gaps in
`issues`. Exit 2 indicates invalid input, an incompatible cutoff or a read error. It emits a
fixed diagnostic and no index. Trailing files may be omitted to measure what is missing.
To omit an intermediate feed use its explicit absent envelope.

## Four input files

These four synthetic files, in order, give one measured revision. The reaction follows
full target coverage. The times and IDs are invented.

```json
{"schema":1,"kind":"manifest","cutoff":100,"status":"complete","expected":1,"rows":[
  {"key":[1,1,1,1,1],"state":"active","published":1,"targets":[
    {"card":1,"round":1,"clip":1,"duration":9000,"start":1000,"end":3000}]}]}
```

```json
{"schema":1,"kind":"publications","cutoff":100,"status":"complete","expected":1,"rows":[
  {"key":[1,1,1,1,1],"state":"active","published":1,"targets":[
    {"card":1,"round":1,"clip":1,"duration":9000,"start":1000,"end":3000}]}]}
```

```json
{"schema":1,"kind":"feedback","cutoff":100,"status":"complete","expected":1,"covered":[[1,1,1,1,1]],"rows":[
  {"key":[1,1,1,1,1],"card":1,"round":1,"clip":1,"kind":"answer","entity":1,"version":1,
   "at":10,"deleted":false,"via":1,"transcript":null}]}
```

```json
{"schema":1,"kind":"playback","cutoff":100,"status":"complete","expected":1,"covered":[[1,1,1,1,1]],"rows":[
  {"key":[1,1,1,1,1],"clip":1,"start":0,"end":4000,"at":5,"source":"exact"}]}
```

- Supply an independent manifest of committed publications and a separate inventory of
  committed operations. Identical replays collapse. Conflicting manifest rows retain an
  unresolved revision. Projection-only rows stay in `unresolved` outside the denominator.
  Use `active`, `superseded`, `unavailable`, `unauthorized`, `unresolved` or `deleted_attested`.
  The last requires independent deletion evidence. A failed lookup cannot establish deletion.
- `expected` counts raw input rows before deduplication, from an independent source count.
  Set `status` to `complete`, `partial`, `capped` or `absent`. An absent file has empty rows
  and, where applicable, empty `covered`. A cap or count mismatch blocks completeness even
  when all known keys match. No local comparison can detect two identically truncated sources.
- A key consists of host, deployment, owner incarnation, page incarnation and immutable
  publication revision, in that order. Use positive integers below 2^63 for all IDs and
  versions. Feedback and playback may have a null revision. Such events remain ambiguous
  even on a single-revision page. They invalidate measurement on candidate revisions.
  `covered` explicitly lists the keys for which the feed can measure absence. Include a key
  with no rows only when the source can attest to zero events there.
- Use one comparable clock in nonnegative integer ticks for cutoff, published and at.
  Unknown publication and event clocks are null. Project incomparable clocks as null.
  Use a complete inventory with one target per immutable clip, scoped to its card and round.
  Duration and half-open target and playback offsets are milliseconds. Empty targets
  indicate an unknown inventory. Never distribute a card total across its clips or revisions.
- Each feedback event identifies an `answer`, `note`, `mark` or `voice` entity within a
  revision. Use null for all three of card, round and clip on an unlinked reaction.
  The origin key stays fixed across mirrors. `via` records the observing host. Map copies
  to their origin upstream only with independent identity evidence. Replays with identical
  payloads count once. Supply every version from 1, including edits and tombstones.
  Conflicts, clock regressions and gaps quarantine the affected history. For voice use
  `available`, `pending`, `missing` or `unknown` for transcript availability at that version.
  Supply null for all other kinds. A transcript update advances the same entity's version.
- Playback sources are `exact`, `coalesced`, `latest_card`, `seek` or `unavailable`. Only exact spans
  contribute to the interval union. Use each span's own completion clock. Summary clocks
  cannot establish order. A seek uses equal offsets and contributes no duration.
  For a missing clip use `unavailable` with null offsets and clock, even in a covered revision.
  A summary makes the full duration unknown, even when exact subtotals are available.

## Reading the result

`coverage` contains one counts-only row per manifest key, with publication state,
measurement flags, source labels, live counts and tombstones. Null counts are unavailable.
`covered_ms` requires reliable coverage for the revision. `known_ms` retains confirmed
subtotals. `target_tiers` counts targets by strongest observed evidence across history
(range, answer, note, unknown), including targets without reactions. A measured zero
records no play in the supplied feed. It cannot establish
whether a person listened. `totals` describes observed reconciled records, including
partial feeds. Check `complete`, `sources`, measured counts and `issues` before using totals.

`index` preserves individual version histories, mirror provenance and transcript states.
Each version has a tier (full target range, linked answer, linked note including voice, or
unknown) and an independent order. `before` means the exact union established the whole
target strictly before this reaction. `after` means a complete feed establishes that
completion required a later span. Ties and uncertain timing can yield `ambiguous`.
Without target coverage the order is `unknown`. The top-level entity tier describes its
latest version only. No revision-wide tier or comprehension claim follows from these fields.

Run `python3 __tests__/test_feedback_index.py` from this directory to reproduce the synthetic
join regressions, coverage checks and invalid-input controls.
