# Proof validity

Read this when [Pick the proof](../SKILL.md#pick-the-proof) sends you here, before the run. [Pin what ran](#pin-what-ran) applies to every proof; of the others, apply the
sections that match the run or the behaviour you claim.

## Isolation before execution

Bind every archive, socket, journal and audio endpoint or data root to a synthetic test instance you own, and
verify those bindings before any test. Never touch the resident service, or kill an existing listener, to find
out that isolation failed. Expand setup and type-generation script chains before calling them read-only. Resets,
seeds and writes need the target repo's exclusive-window and data-preservation rules; if it has none, stop and
ask the lead.

## Setup and attribution

Before a fresh worktree's full suite, check only the interpreter features, runner and platform dependencies,
service readiness and socket-path length it needs. This check never installs a model, wakes a resident app or
runs another suite. Record `SETUP_FAILED` separately, and repair setup once before repeating the suite.

A failure you suspect is environmental or already on the base needs the same focused command at base and
candidate, with matched interpreter, dependencies and host conditions. Name which it is: baseline failure,
candidate regression, or blocked before evaluation.

## Pin what ran

Take base and candidate SHAs, loaded source path and revision, final check revision, exact arguments and input
hashes from the proof checkout at runtime. Include the executed-case count and the assertion that tells old from
new. The receipt is invalid if source is shadowed, the checkout or an input changed, or the candidate label
differs from the source that ran; name the invalid field. If a selector, fixture, dispatcher or helper changes
after RED, rerun the final check on both the bug source and the candidate; the earlier receipt is superseded.

## Nonempty comparisons

A parity receipt names expected and exercised case counts, behaviour categories and every skip, with a control
that proves the collection is not empty. Zero comparisons, all abstentions, an empty identity parser or a
skipped-only run is `INCONCLUSIVE`. Keep the targeted fix-removed controls and record surviving and unexecuted
mutants. A semantic acceptance must fail controls that omit each required output field.

When you rewrite or relax an assertion, cite the changed accepted requirement, say which protection is kept,
replaced or retired, and run a defect variant against the replacement. Lowering a bound or deleting a check
cannot by itself close a regression.

## Numbers and load

- Keep baseline, target and observed values apart, with units, sample count, workload identity and every
  individual failure and retry. A changed limit or dataset gets a new comparison.
- Load and race claims include base and candidate failure counts over repetitions, load workers, and a negative
  control on the original ordering hazard, not a nearby helper.
- Latency tables keep individual timings, central and tail metrics, quantile estimator, warm or cold state and
  per-case regressions on the same real turns. First sound and body completion stay separate. A better median
  with a worse p90 is judged against the declared tail budget.
- Results support only the measured workload and sample. Changed final code needs a rerun, or evidence that the
  changed files cannot affect that path.
- Timeout changes come from measured samples, platform slowdown, cleanup grace and rounding. They never relax the
  product latency target, and a changed workload or platform needs them validated again.

## Private fixtures

Public CI uses synthetic records only. A run that explicitly requires private data fails if its manifest or files
are absent; a skip never counts as passed real-data proof.

## Unavailable or substituted proof

Before you call an acceptance untestable, look for existing fixture, headless and public-call seams and try the
smallest case that tells old from new; record the seam that failed. Do not add a production abstraction only for a
preferred test shape. A substitute names the original criterion it does not meet, the authorized scope change and
the narrower behaviour it does establish. Offscreen output cannot prove installed interaction. A denied guard
action remains denied.

## Transport updates

After a transport update, run a previously connected client and a fresh client through the installed transport.
Report disconnected seats, or zero attached clients, before any live claim.

## CI workflow proof

- Trigger and path-filter edits: cover a normal PR, an allowed stacked base and an excluded-path control at the
  pinned head.
- Discovery edits: map each suite file to the command and job that runs it, and to its exclusions. Show that a new
  intended suite is discovered and a documentation example is excluded.
- A declared exclusion means not applicable. An unstarted required workflow or a skipped real step is `NOT_RUN`.
