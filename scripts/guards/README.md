# Daily refusal accounting

Run `node scripts/guards/refusal-count.mjs --day YYYY-MM-DD --account local-a`
to produce private JSON. Pick a distinct stable label for each machine and
ledger set. Use `--dir DIRECTORY` for a snapshot. Omit the day for all days.
The original table and `--total` modes still work without accounting.

Each decision has an opaque ID derived from the input kind, label, guard and
exact line. Keep IDs and output private. Only after independent evidence
identifies the decision and its owner ruling, add an entry to a private JSON
array and rerun with `--rulings FILE` using the same label and input.

```json
[{ "id": "<64 lowercase hex digits from decisions>", "expected": "allow" }]
```

An observed refusal is wrong for `allow` and right for `refuse`. Omit pending
or unscored decisions. Repeated lines or repeated rulings stay unresolved.
Changed records get new IDs. Rulings outside the selected records appear in
`unmatched`. Never match by rule, date or position alone.

Check `groups` by day, guard and rule and `totals` across the selection.
Each count equals right + wrong + unresolved. Inspect `missing`, `bad`
(all input days), and `excluded` even when every observed decision is scored.
The count covers only recorded decisions. A readable file cannot establish
that its hook was active throughout the day.

`--fixture FILE` is a separate source. The historical fixture date records
when it was written. Its reports span two days and may overlap ledgers.
Keep those totals separate. The daily ratchet (`node scripts/guards/check-daily.mjs`)
replays a measured distribution with synthetic records and example rulings.
It checks exact counts in both directions. It does not score policy or set
a limit on how many correct refusals a machine can issue.
