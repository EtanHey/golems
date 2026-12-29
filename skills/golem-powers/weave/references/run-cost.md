# Measure a single run offline

From the repository root, try the invented example with Python 3.9 or later.

```sh
python3 -B skills/golem-powers/weave/scripts/run-cost.py skills/golem-powers/weave/scripts/__tests__/fixtures/run-cost.json
```

Supply one JSON accounting projection following the fixture. Keep it local.
The command accepts numeric accounting fields only, plus two boolean
flags. Use `-` to read a projection from stdin. Never pass source text or identifiers.

* Set `chunks` from the planned cohort. Give each reader chunk and checker batch
  a unique nonnegative integer `unit` within its phase. Report final `finds`
  and newly `checked` counts once. Split resumed checking into disjoint batches.
* In each row give final usage and include earlier attempts in `retries` with
  usage and price only. Alternatively use an inclusive provider total once,
  with no itemized retries. Each input count includes ordinary, cache-read and
  cache-write tokens exactly once. Use a common tokenizer throughout.
  `micro_usd` is the recorded list charge in millionths of a US dollar including
  cache pricing. No model rates are guessed. Input and price must be positive,
  output may be zero. All counts and prices are integers.
* Independently count unique final verdicts in `checked`. Supply `held_spans`
  as one list per original chunk, indexed by reader unit from zero. Include
  empty lists. Combine all pieces and looks for each original into one reader
  total and list its positive verdicts in original writing order. Use inclusive
  nonnegative [first, last] row numbers in the original coordinate system.
  A span counts as distinct only when it overlaps no earlier counted span
  in its own chunk. Touching endpoints overlap. The fixture keeps the first
  and third spans because the rejected middle span cannot block the third.
* Set `complete` true only after checking cohort membership, final judgments
  and unique verdicts. The CLI checks totals and unit uniqueness. It cannot
  establish verdict identities, writing order or row mapping from counts.
  Set `missing_attempts` true if some attempts lack accounting. Never omit
  a known charge or substitute zero for unknown usage.

Exit 0 reports observed tokens and recorded list USD per distinct find
(primary) and per held find. The fixture charges 140 reader tokens including
a retry and 60 checker tokens across three held finds, two distinct. That is
100 tokens and $0.0005 per distinct find.

Missing attempts suppress rates unless you append e.g. `--extra-usd 0.25`
to declare a finite nonnegative allowance for the whole run. This returns
`bounded_incomplete` with exit 0 and a conditional upper USD rate computed
from the recorded sum plus the allowance. The caller must justify the bound.
No missing tokens are estimated. USD amounts are decimal strings.
The allowance can have up to 100 integer digits and 100 fractional places
after applying any exponent, including trailing fractional zeros. This leaves
room for fractions of a microdollar while keeping fixed-point output small
even for scientific notation. Excess precision or size gives exit 2.

Exit 1 withholds rates for incomplete runs, unbounded missing attempts or
zero held finds. Exit 2 rejects malformed inputs including missing phase
data or prices. A bound cannot repair these errors.
