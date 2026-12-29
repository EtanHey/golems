# Ratchet tables (all repos)

> Etan-ordered 2026-10-06. A ratchet table stops us going in circles: every bug we hit becomes a
> row that replays it against the real thing, and the row can only get stricter.
> Script: `scripts/ratchet/table.mjs` (repo-agnostic; any repo calls it with its own row file).

## The six rules

1. **Every row is a real failure we hit**, replayed against the REAL binary or service
   (a cmux NIGHTLY socket, not a fake screen; the real daemon/DB fixture; the real socket/app; a
   hook as the real installer installed it, not the hook's source). Each row is shown to FAIL on
   the bug commit and PASS on the fix commit, and records both SHAs (`bug_sha`, `fix_sha`).
   "Installed" in a per-PR row means installed into a scratch HOME, never the live machine (see
   below).
2. **Seed rows from the circles we went in.** Every bug that came back, or was "fixed" twice,
   becomes a row. Behavior rows (pass/fail) count as much as numeric ones.
3. **Required check.** The ratchet job is in the branch ruleset's required checks. A missing
   result, socket or binary is FAIL, never SKIP. So is a run that selects no rows.
4. **PR-comment table** on every PR: baseline | this PR | Δ | ceiling | status, as ONE sticky
   comment refreshed in place, so implementer and reviewer self-correct. The baseline cell of a
   pass/fail row may be `—`: its base value never decides a verdict, so a producer may skip it.
   To see whether a red pass/fail row is already red on master, look at the hourly `ratchet` run
   there. Numeric rows keep a measured baseline.
5. **Ratchet direction only.** Any PR may add a row or tighten a ceiling. These need a lead ruling
   in the PR body, one line per row, `ratchet-loosen: <row-id> <ruling>`:
   - loosening a ceiling;
   - changing what a row measures (its `command` or `metric`, or a longer `timeout_s`), unless it is
     a pure tightening;
   - flipping its direction;
   - moving a row to another runner;
   - demoting `real` to `unit`;
   - removing a row.
6. **Mock-green is not a row.** A row that cannot reach the real thing is labeled `unit`. It is
   shown and still fails the job when red (it is a test), but it never counts as ratchet evidence:
   the verdict counts real rows only, and a table with zero real rows is not a ratchet.

## Real, without touching the live machine

A row that needs a machine (an installed hook, a real binary) never mutates that machine's live
install to measure a candidate. Two tiers:

- **Candidate rows (per PR).**
  - **Where it runs:** the producer installs the PR head into a SCRATCH HOME (and a scratch
    `CODEX_HOME`), outside every repository. It uses the real installer, the real interpreter
    and the real binaries (git, ssh-keygen, gh, codex).
  - **Mac Node PATH:** `local-run.sh` resolves Node once before changing HOME, using the
    installer's `sh -c 'command -v node'` resolution inside Node. It prepends that directory
    to the caller's full PATH for both scratch installation and row execution, and records
    the selected absolute path and version in the run's `node.log`.
  - **Trusted keys:** keys a gate trusts are fixtures generated in that scratch HOME. Their pin
    is committed in the scratch tree only, never pushed. A token issuer such as
    `golems-lead-confirm` is called only against that fixture anchor.
  - **What it can replay:** bug and fix SHAs replay there freely. Nothing is mocked, so these
    rows are `real`.
  - **Where the table goes:** it is bound to the PR head.
- **Live rows (post-merge, lead-run).**
  - The lead runs them after installing the merged commit on the real machine, and posts them
    on the merged PR. Examples: the live `--status` with drift 0, or the live gate with a real
    lead-issued token.
  - They read the live install and never downgrade it.
  - **No ratchet run ever installs a candidate on, or replays a bug SHA against, the live HOME.**

## Row file (one per repo, JSON)

```json
{
  "schema": 1,
  "rows": [
    {
      "id": "hooks-live-drift",
      "metric": "hooks-live files drifted from the candidate after install",
      "kind": "real",
      "runner": "mac",
      "direction": "max",
      "ceiling": 0,
      "bug_sha": "<commit where the row FAILS>",
      "fix_sha": "<commit where the row PASSES>",
      "command": "scripts/ratchet/rows/hooks-drift.sh"
    }
  ]
}
```

- **Strict schema:** an unknown key, in the file or in a row, is rejected (exit 2). A field nobody
  checks is a field a producer could later read unchecked.
- `id`: `[A-Za-z0-9_.:-]+`, the charset a `ratchet-loosen:` line can name.
- `kind`: `real` | `unit`. Real rows must carry `bug_sha` and `fix_sha`.
- `ref_kind` (optional): `commit` (default) or `fixture-hash`, for a failure that was fixed in a
  private fixture rather than a commit. It keeps the commit SHAs and adds `bug_fixture` and
  `fix_fixture`, the fixture content hashes on which the row FAILS and PASSES.
- `direction`: `max` (value ≤ ceiling), `min` (value ≥ ceiling), or `pass` (value must be boolean
  `true`; `ceiling` is `true`).
- `runner` (optional): which producer measures the row, e.g. `ci`, `mac` or `live`. `--runner`
  selects those rows, so each producer posts its own table.
- `command`: how the producer reproduces the row. The table script never runs it.
- `timeout_s` (optional, positive integer): the producer's time limit for the row. Raising or
  removing it is loosening.
- Editing the evidence (`bug_sha`, `fix_sha`, `ref_kind`, `bug_fixture`, `fix_fixture`) is not
  loosening, but every such edit is listed in the table.

## Results file (one per run)

```json
{ "head_sha": "<the SHA measured>", "results": { "hooks-live-drift": 0, "gate": { "value": true, "detail": "579/579" } } }
```

- **Values:** a value is a number, a boolean, or `{ value, detail }`.
- **Could not start:** `{ "cannot_run": "<tool>", "detail": "<why; fix>" }` means the row was never
  started because a tool it needs is missing. The table shows `CANNOT RUN HERE` with the tool
  named. It is never a PASS: the verdict is FAIL and a schedule counts it as a failing row. A row
  that ran and failed stays FAIL, and a `cannot_run` that is not a short tool name is MISSING.
- **Bound to a SHA:** a results file bound to any SHA other than `--head` is stale, and every
  row is then MISSING. So is a file that is absent or unreadable.
- **Published verbatim:** `detail` is published as written, so keep secrets out of it. Cells are
  escaped, so no detail can break the table or forge a line.

## Running it

```bash
node scripts/ratchet/table.mjs --rows <rows.json> --results <results.json> --head <sha> \
  --base-ref <base sha> [--baseline <base-results.json>] \
  [--pr-body-file <body.md>] [--runner <name>] [--marker <name>] [--title <text>] \
  [--repo <owner/name> --pr <number> --author <login>] [--out <table.md>]
```

- **`--head` is required.**
- **`--base-ref` is required too.** The script reads the row file as committed at that SHA
  (`git show`) and checks rule 5 across ALL its rows, whatever `--runner` selects. Only a base
  commit that verifiably has no row file is a bootstrap ("direction unchecked" in the table). A
  ref that is not a commit exits 2; there is no flag to skip the comparison. A row file that was
  renamed or copied from another base path, or deleted, exits 2: it is never a bootstrap.
- **What the caller supplies:** the two inputs the script cannot verify, the row file path and
  the base SHA, come from the CI workflow (a hardcoded path, and the event payload's base SHA),
  never from the PR's own files.
- **Posting:** with `--repo/--pr/--author` it upserts ONE comment whose first line is
  `<!-- ratchet-table: <marker> -->`, posted by `--author`. It creates the comment once and PATCHes
  it thereafter, and never touches another author's comment. Use one marker per producer.
- **Verdict line:** the comment's second line is always
  `<!-- ratchet-verdict: {"head":…,"ok":…,"real_pass":…,"real_total":…,"bootstrap":…} -->`. A consumer:
  - reads that line only (`readVerdict`), from the same comment the producer PATCHes: the OLDEST
    comment by the trusted author whose first line is the marker (`findSticky`);
  - checks that the comment's author is the producer it trusts;
  - FAILs a `bootstrap: true` verdict whenever the base branch has a row file.
- **Exit codes:**
  - `0`: every selected row PASS, and nothing loosened without a ruling.
  - `1`: any row FAIL, MISSING or CANNOT RUN HERE, no row selected, or an unruled loosening.
  - `2`: bad input (row file, arguments, base ref, a non-string SHA, PR body).
- **Other repos:** call the script pinned to a golems SHA (fetch
  `scripts/ratchet/table.mjs` at that SHA, or vendor that exact file with the SHA in a comment).
  It has no dependencies beyond node.

## Rerunning the required check

On a PR, `ratchet-head` and `ratchet-base` measure in parallel with read-only tokens.
`ratchet-base` first measures the base's numeric rows with the base's own checkout, producer
and rows, and uploads them. Only then does it measure the head rows listed in
`RATCHET_BASE_JOB_ROWS` (`.github/workflows/ratchet.yml`). `ratchet-head` measures every other
head row, so a new row needs no edit there. Rename or remove a listed row in the list too.
The required job `ratchet` reads the latest receipts and ruleset (`live-tier-freshness` and
`ruleset-strict`), checks the commit IDs and that each file holds only its own rows, then posts
the table and checks the Mac receipt.
Only this job can write comments. A failed, skipped or cancelled measurement fails
the decision unless the whole run was cancelled. Outside PRs the base job is skipped
by design and `ratchet-head` measures all its rows. Only a verified absence of the row file at the PR base allows bootstrap.

After posting a receipt, open the workflow run, choose the **ratchet** job and re-run
that job alone if both measurements succeeded. Or use the numeric job ID from the
job URL with `gh run rerun --job JOB_ID`. To find it, run
`gh run view RUN_ID --json jobs --jq '.jobs[] | [.name, .conclusion, .databaseId]'`.
The Mac producer makes this choice automatically. Re-run all jobs if a measurement
failed or an artifact expired.

[GitHub retains outputs of jobs excluded from a rerun](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs).
Each measurement uploads under a name containing its own attempt number and returns
the [immutable artifact ID](https://github.com/actions/upload-artifact/tree/v7.0.2#using-outputs).
The final job [downloads by ID](https://github.com/actions/download-artifact/tree/v8.0.2#download-artifacts-by-id)
into separate directories. A partial rerun therefore reuses the successful measurements.
A full rerun produces new IDs. Missing IDs or files fail the check.

## Companion scripts (golems)

The opt-in `.githooks/pre-push` checks packages (below), runs CI ratchet rows, then `scripts/ci/prepush-touched.sh` under one heavy-suite lease, forwarding the captured ref updates to the touched-suite runner on stdin; any failure blocks. It releases that lease before starting Mac rows. The Mac installer's existing private gate acquires the same queue itself; its refusal of nested leases remains enforced. On a Mac with the heavy-run line the whole hook, Mac rows included, runs in one line slot (`scripts/hooks/heavy-suite.md`, "Inside the line"); a wait for it that runs out exits 75 and blocks the push as not run. It reads every pushed ref and uses `guarded-paths.sh origin/master <sha>` to select guarded pushes; their CI rows use the existing runner and table evaluator against `origin/master` and block on FAIL/MISSING or unruled loosening, with the row and reproduction command printed. `live-tier-freshness` is printed but informational locally (it measures master). On the M4 receipt host, a guarded branch with an open PR also runs `local-run.sh --pr <N> --head <sha>` before pushing: this measures the clean local branch tip, retains the current remote head for the real lease probe, refuses posting if that PR head or candidate checkout changes during measurement, and posts the pending head's Mac table before CI starts. Other hosts, missing tools and branches without an open PR print the M4 receipt command and continue; the first PR still needs a manual Mac receipt. `GOLEMS_PREPUSH_RATCHET=0` skips only Mac rows, prints a warning, and records the bypass in the existing `~/.claude/logs/tmp-block-ledger.jsonl` hook ledger (`TMP_BLOCK_LEDGER` override); an unwritable ledger blocks the bypass. CI rows have no new bypass.

**Packages check** (`scripts/ci/prepush-packages.mjs`): before any queue wait, the hook stops a guarded push from a checkout where none of the root's direct dependencies is installed, and prints `run: bun install --frozen-lockfile`. It never installs. A partial install only warns. An unguarded push without packages goes through: its touched suites are left to GitHub, and the hook says so at the start.

GitHub runs the full suites once the PR is ready. Run `bun run test` to check all packages by hand. The touched runner selects changed Bun package tests and tests in the same package with a matching source path (including `__tests__`), relative import or literal file path. Workspace imports follow exact and wildcard package exports across packages and one re-export from a bare entry point. Unresolved exports keep the importing test in scope for that package. Unmatched package sources print a warning. Changed package Python tests and those naming a changed file in the same package run with pytest. In addition to workflow suites, it selects up to ten more tracked test files naming changed scripts per push, in Git path order. It prints the count and leaves excess matches to GitHub. Changed tests and package source matches do not consume that allowance. The usual scheduling budget still applies.

- `scripts/ratchet/run-rows.mjs --rows <file> --head <sha> --out <results.json> [--runner <name>]
  [--cwd <dir>] [--only id,id | --exclude id,id]`: the generic producer. Unknown IDs for
  the selected runner are errors. It runs each selected row's `command` (bash). A `pass` row
  is true only on exit 0. A numeric row must exit 0 and print its number on the last stdout line,
  or it is left out (MISSING).
- **Python rows** (`scripts/ratchet/python-env.mjs`): a row whose command names `python3`,
  `python` or `PYTHON_BIN` never runs on whichever `python3` comes first on PATH. The producer
  resolves one interpreter per run. An explicit `PYTHON_BIN` comes first; CI sets it to the
  setup-python interpreter. Otherwise it uses a uv-managed environment built from
  `scripts/ratchet/python/.python-version` and `requirements.txt` (the one place pytest and
  pyflakes are pinned) and kept in `~/.local/state/golems/ratchet-python/`. Every row of that run
  gets the interpreter first on PATH and in `PYTHON_BIN`, as in CI, because a row can reach
  `python3` indirectly. Row commands are unchanged. A row that reaches `python3` only through the
  files it runs is listed in `INDIRECT_PYTHON_ROWS` (in `python-env.mjs`) and is a Python row too.
  `scripts/ratchet/python-reach.mjs` follows each row's command through local imports and script
  paths, transitively and through symlinks, and the test fails when a row reaches Python unlisted.
  Two reviewed inventories sit beside it, and the test fails when an entry stops being reached:
  `NOT_EXECUTED_EDGES` (a path that names a fixture's own copy, not this repo's file), and
  `HOST_INTERPRETER_INSPECTION`. The status wrappers `hooks-status` and `live-hooks-status` are on
  the second, not the first: `install-hooks.mjs --status` and `hook-interpreters.mjs` run host
  interpreter candidates only to inspect them (their version, and with `-I` and the stdlib only, the
  Codex config and the Firecrawl plan). That host interpreter is what those rows measure, and no
  pinned package is needed; Python workloads run only under `--apply`, which no row passes.
- **The managed environment's lock and layout.** `<name>.current` is a symlink to one tree under
  `trees/`. A published tree is never changed or deleted: a repair builds a new tree and switches
  the link with one rename, so a run reading the old tree is never cut off. Building, publishing and
  revalidating happen under `<name>.current.lock`, a directory that appears atomically with its
  owner record (pid, process start time, random token). Age never revokes it. It is taken over only
  when its owner is provably gone (no such pid, or the pid now belongs to a process with another
  start time), by renaming it to `.dead-<owner token>`. Those tombstones are never removed, so of
  two runs that saw the same dead owner only one can take over. A run releases the lock only while
  its record is still the run's own. Only the lock's disappearance is retried; any other error
  reading it surfaces as CANNOT RUN HERE `python`, and a failed cleanup never skips the release. The interpreter must import every pin; when
  none does (no uv, a failed build, a `PYTHON_BIN` without pytest), each Python row reads
  `CANNOT RUN HERE <tool>` with the fix, and pre-push refuses the push. There is no fallback to a
  bare `python3`.
- **Python pins: trust boundary and hash policy.** The ratchet job runs on `pull_request`, never
  `pull_request_target`. It already executes code the PR controls: every row command and every
  test it runs. So the PR also controls what CI installs, and the setup-python inputs
  (`.python-version`, `requirements.txt`) are part of that trust boundary, not outside it. The
  measuring jobs have read-only tokens. Only the final job can write PR and issue comments. Hashes are **not**
  used: `requirements.txt` pins the two direct packages to exact versions, and their transitive
  dependencies resolve from PyPI at install time, unpinned and unhashed. Hash-pinning would not
  move the boundary, because a PR that can edit the pins can edit the hashes and the commands
  beside them. What it would buy is protection from a replaced upload on PyPI; that risk is
  accepted for a measurement job with no deploy or secret beyond its token. Two known limits:
  a transitive release can change a CI result with no diff in this repo, and, because `PYTHON_BIN`
  is set for the whole job, a PR that changes the pins has its base measured on the interpreter
  installed from the PR's pins.
- `scripts/ratchet/check-comment.mjs --repo --pr --marker --head --rows --runner --author <login>`
  exits 0 only when that producer's comment carries a fixed-line verdict for exactly `--head`
  with every real row of `--runner` PASS. The comment must be by an allowed author.
- golems' own producers:
  - `scripts/ratchet/local-run.sh` produces the per-PR candidate tier, in a scratch HOME;
  - `scripts/ratchet/live-rows.sh` produces the post-merge live tier, and the lead runs it.

Owner hook installs retain their canonical Node path in
`~/.claude/hooks/golems-hook-node.json` with the version observed at `--apply`.
Later installs and `install-hooks.sh --status` use that path regardless of caller PATH;
the shell entry point may run under another Node without changing the hook runtime.
Missing/non-executable binaries, changed versions, invalid records and registration
changes fail status. Re-run `--apply` to acknowledge an upgrade at the same path.
If the recorded runtime vanished, lost executable permission, or its record is
malformed, explicitly choose a replacement with `--node <path>`, for example:
`bash scripts/hooks/install-hooks.sh --host mbp --update --apply --node /absolute/path/to/node`.
The replacement must be an absolute, shell-safe plain path, executable, and report
a `vX.Y.Z` version. It overrides broken recorded state, rewires managed hooks, and
records the replacement path/version only at apply; dry-run writes nothing.
`--node` repairs owner installs and cannot accompany `--status` or release `--source`.
Status continues to report a damaged recorded runtime until it is repaired.
Legacy installs without a record use the single absolute path already registered by
their managed Node hooks; status is read-only and reports the missing version baseline.
Only absolute Node-like executable first tokens count for adoption; bare commands
and shell/Python wrappers do not conflict with an existing absolute Node path.
The next apply records it without switching runtimes. Conflicting legacy paths refuse
adoption. A fresh install (or migration of an old bare `node` command) chooses the
stable absolute PATH spelling once, rather than
the versioned realpath. Neither the live status row nor the candidate receipt needs
a PATH workaround for hook registration comparisons; the lead still owns the live
post-merge receipt.

## Convergence close: baseline and open targets (Etan, 2026-10-06)

The ratchet is the starting point of the §12 pristine sprint. At convergence close, each repo's
lead records two short artifacts:

- **`docs.local/ratchet/BASELINE-<date>.md`:** the ratchet table as merged on main, with its SHA
  and date.
- **Open targets:** every known failure or improvement that has no row yet, each with its issue
  or PR link and the row it would become. This list is the §12 sprint backlog, which starts by
  turning targets into rows and tightening ceilings.

## Scheduled alert deduplication

Push, pull_request and manual runs keep the raw table verdict. Only hourly scheduled
runs use `scripts/ratchet/schedule.mjs`: a new `(latest guarded master SHA, sorted failing
row IDs)` cause fails once. Identical repeats pass with a `master still RED` warning
and summary linking the first run; their table still shows the actual failing rows.
One bot-owned `ratchet-red` issue stores the cause and first-run URL. Repeats edit its
body without posting comments or changing issue state. Recovery closes it; recurrence
reopens it and fails again. Serialized schedules prevent competing state writers.
Re-running a failed scheduled run without fixing its cause also finishes green with
the unchanged-cause warning. Malformed tables/state and API failures stay RED. A corrupt
stored state body blocks every scheduled run with exit 2, even after the table recovers;
remove the issue's `ratchet-red` label or its `<!-- golems-ratchet-schedule -->` marker
to reset tracking before the next run. A green scheduled conclusion with
this warning is alert deduplication, not evidence that master or its receipts passed.

## CI debt ceilings and live-tier freshness

`py-undefined-names` uses pinned pyflakes 4.0.0 `UndefinedName` diagnostics (F821),
starting at 299 on `61508f58`. It checks git-tracked Python only, excluding path components
`vendor`, `vendored`, `third_party`, `node_modules`, `.worktrees` and `docs.local`.
Syntax/read/tool errors are MISSING, never a zero count. The five `size-*` rows count newline
bytes (as `wc -l` does), starting at 1084/853/1078/792/613. Growth fails; reductions pass.
These static checks are `unit` rows: they enforce ceilings but do not claim installed proof.

`live-tier-freshness` makes CI watch the lead-only live tier. It finds the latest first-parent
commit on `origin/master` touching the same guarded directories as `guarded-paths.sh`, then
requires the merged master PR for that commit to carry the lead's `golems-ratchet-live` sticky
comment. The fixed-line verdict must match that merge SHA or a later first-parent master commit, have `bootstrap: false`, and
pass every real live row defined on master. Missing, stale, red, wrong-author receipts and API
failures fail closed. Candidate PR changes and later unguarded merges do not invalidate a receipt.
Without PR scope (master pushes, manual dispatch, the hourly schedule), for 120 minutes from `merged_at`, the immediately preceding guarded merge's valid receipt may cover a missing/invalid latest receipt; all current row, report-only and head checks apply.
Two consecutive unreceipted guarded merges fail; after 120 minutes the latest receipt is required.
With PR scope (`RATCHET_PR_BASE`/`RATCHET_PR_HEAD`, the PR-time row) there is no grace: the latest guarded merge's own receipt is required at once, so no PR merges until it passes ([merge gate](../docs/architecture/merge-gate.md)). Run `scripts/ratchet/post-merge-live.sh --merged-pr N --lease-pr <your open PR>`: update mbp hooks-live, use that PR's clean exact-head worktree as the token lease, run live rows with installed-skills.json, print comment URL and freshness. `--lease-pr` is required and checked before any side effect: an auto-picked lease can be another lead's branch that moves mid-receipt (#1007; docs/architecture/post-merge-live-lease.md).
Exit 3 means Codex hook trust is missing: the owner must open plain `codex` (no `--profile`), run `/hooks`, approve the changed definitions, then rerun; no live rows run or receipt is posted.
Optional `--lease-repo <path>` picks among worktrees of that PR. Later unguarded master SHAs are accepted; branch SHAs and receipts preceding the guarded merge are rejected. The receipt measures the live
install's status and token probe; this CI row checks the receipt, never uses lead tokens or
installs hooks. It is labeled `unit` so receipt checks cannot be mistaken for a live replay.

The existing required `ratchet` job enforces this row on every PR, guarded or not, and on master
pushes and manual dispatch. Hourly scheduled runs evaluate this row under the
[scheduled alert deduplication](#scheduled-alert-deduplication) policy above.
Since 2026-11-26 non-guarded PRs are no longer exempt: a missing or red live receipt blocks
every merge until the lead fixes the install and posts a passing receipt (#1348/#1357). Failure output prints the exact `post-merge-live.sh --merged-pr N --lease-pr <your open PR>` command. After the lead publishes the receipt, rerun the failed master/PR ratchet jobs
(or dispatch the workflow); posting a comment alone does not rerun CI. This prevents a green CI
claim for merged-but-uninstalled guarded changes. It does not continuously inspect the machine:
after a passing receipt, later local tampering still requires a fresh lead live run to detect.

## Merge-gate ruleset rows

`ruleset-strict` (`ci`, `unit`) runs `scripts/ci/ruleset-tight.mjs --visible` and fails unless
master's ruleset 23948189 is active, targets master, requires `ratchet`, and requires branches to be up to date
(`strict_required_status_checks_policy: true`). GitHub hides `bypass_actors` from the workflow
`GITHUB_TOKEN` (verified on an Actions run, 2026-11-26), so this row says it did not check them.
`ruleset-tight` (`live`, `unit`) runs the same script without `--visible` under the lead's admin
token and also requires `bypass_actors: []`; a hidden field fails closed. A red `ruleset-tight`
makes the live receipt `ok: false`, which turns `live-tier-freshness` red on every PR.
Both are `unit`: they read GitHub settings, not an installed binary. See
[merge gate](../docs/architecture/merge-gate.md).

## Installed skill parity on both Macs

As of 2026-11-15, this row is blocking again. Its temporary report-only metadata
has been removed: the 2026-11-09 backstop passed and the lead recorded both-Mac
PASS receipts for #1276 and #1280 (real live 3/3). It remains a real `live` row,
so it gates guarded merges. Current receipt expectations contain no parity
report-only allowance; old policy fixtures remain for historical base validation.
The metric's bracket records the retired policy; its measurement text is unchanged.
Removing report-only status is pure tightening and requires no `ratchet-loosen:`
ruling under rule 5.

Follow-up: automatic live receipt refresh after each guarded merge needs a
separate M4 standing-lease PR. Design question: which stable, exclusively owned
clean exact-head open PR worktree supplies the lease, how is that ownership
renewed/revoked, and how does refresh fail closed on a moving PR/head without
borrowing another lane's tokens? This change adds no automatic refresh.

`installed-skill-parity` is a read-only `live` row: it inventories the local and SSH host's
`.claude/skills`, `.agents/skills`, and `.codex/skills` afresh. Names, entry shapes, readable
SKILL.md catalogs, supporting file hashes and executable bits must match. HOME prefixes are
normalized; bounded mirrored sources require explicit per-entry target aliases. Finder files,
`.git`, `node_modules`, `__pycache__`, `.pytest_cache`, `.pyc` files, and namespace metadata
outside actual skill trees are excluded. This proves parity of installed skill source content;
excluded dependencies/caches are not claimed byte-identical or runtime-equivalent. Harness-owned
nested skills are measured without writing their install. Missing SSH, Python, roots, content
or the required-readable manifest fails; there is no capability skip.

The row also compares enabled Claude plugins. For each configured Claude config dir, both hosts
read `<dir>/settings.json` and collect the `enabledPlugins` keys whose value is `true`. A key
enabled in a different set of config dirs on the two hosts fails by name, e.g.
`plugin-enabled-mismatch class-plugin@class-market: local=[.claude,.claude-secondary] remote=[]`.
A missing `settings.json`, a non-JSON or non-object file, or a malformed `enabledPlugins` (not an
object, or a non-boolean value) fails closed as `plugin-settings-invalid <dir>: <host> <reason>`,
never as "no plugins enabled". A settings object without `enabledPlugins` counts as none enabled.
An inventory without a plugin section, or with other config dirs, fails. The output field
`plugin_enabled_parity` reports this check separately from skill parity. Added 2026-10-31 after a
plugin cached but not enabled on one Mac showed as "Unknown skill" there while skill parity
stayed green.

Supporting paths also follow `scripts/release/shipped-paths.json`, the builder's
single shipping policy: checkout-only evals, tests, fixtures and other excluded
paths do not affect parity against a release install. Shipped supporting bytes
and executable bits still decide parity. The local scanner sends this policy
with its Python source over SSH; no remote checkout, policy file or Node is needed.
Missing or malformed local policy fails closed. The class fixture builds and
extracts a real release tarball to verify checkout/release parity and byte/mode drift.

Create an owner-only regular file at `~/.golems/ratchet/installed-skills.json`, owned by the
runner's user. Its JSON is `{"schema":1,"host":"class-remote",
"identity":"/absolute/path/to/existing-identity","requirements":"/absolute/path/to/.golems/ratchet/requirements-v2.json"}`.
Use actual private values locally; the identity path must be an absolute existing file. The
requirements file lives beside the config, under the config's own directory (`~/.golems/ratchet/`),
as a regular file you own with mode exactly 0600, not a symlink. A requirements path with any
ancestor named `docs.local` (as written or resolved, any letter case) is refused by name:
`docs.local/` is archivable scratch, and an archive pass that removed it once broke every receipt
(#1429). Containment is canonical: the resolved file must sit under the config's real directory, so
a symlinked spelling of that directory is accepted and a parent link that escapes it is refused. A
missing file is refused with its path. Every refusal prints the fix: copy the requirements file to
`~/.golems/ratchet/requirements-v2.json` and point `requirements` at it. The optional `"claude_config_dirs"` is a nonempty list of `~/`-relative Claude config dirs
whose enabled plugins must match, default `["~/.claude"]` (for example
`["~/.claude","~/.claude-secondary"]`). The same list applies to both hosts; it is sent inside the
scanner over SSH, never as a shell argument. The checker only passes the existing identity path to SSH, with `IdentitiesOnly=yes` and
`IdentityAgent=none`; it does not read credential bytes. No configuration is shell-evaluated.
The private requirements JSON is
`{"schema":2,"identities":["<local identity object>","<remote identity object>"],
"roots":{"<root>":{"readable":["class-a","namespace/class-b"],
"allow_broken":[],"allow_empty":[],"target_aliases":{}}}}`, with all three roots and nonempty
readable lists. Freeze required catalogs from the approved source before reconciliation;
never regenerate them to excuse a lost skill. An alias maps an entry to its ordered local,
remote normalized targets, not to a content exception. Keep host identities and real manifests
in `~/.golems/ratchet/` beside the config, never in `docs.local/` or public fixtures. The command also supports explicit
`--left/--right --requirements` fixture inputs, labeled `fixture`; the live row never supplies
those flags. Run `python3 -B scripts/ratchet/installed-skills.py --check-config` to validate inputs
without SSH or issuers, then the same command without flags for the read-only live row.

The documented `scripts/ratchet/live-rows.sh --merged-pr <N> --lease-pr <open PR>
--lease-repo <checkout>` and freshness recovery command load this same default config. Set
`RATCHET_SKILL_CONFIG` to an explicit private file to override the default. Recovery explicitly
selects the default path. Missing, insecure or malformed configuration fails with a named
actionable error before GitHub, lease or issuer probes. Creating the file only supplies this row's
inputs; it does not install hooks, deploy the checker or prove the whole live tier. The lead runs
that post-install tier, including real issuers and publication, after review.

M1 sync is **off by default** in `live-rows.sh`. `--sync-m1` requires Etan's standing
authorization for M1 installs (#32); without it the parity row stays red after a guarded merge
until he authorizes a sync. `--no-sync-m1` explicitly retains the default after a manual sync. Both
paths keep parity read-only and blocking, with no sync-helper invocation.
`post-merge-live.sh` requests the authorized sync itself: after the lease check and the M4 hook
install (which moves hooks-live to master) it runs `python3 -B scripts/ratchet/sync-m1.py
--check-authorization`. Valid: it waits, bounded by `--release-wait-min` (default 15), for
`v<UTC commit date of hooks-live HEAD>-<sha7>` with its 3 uploaded assets, then calls live-rows with
`--sync-m1`. Each `gh release view` in the wait is timed out at the remaining deadline and a late
answer is rejected; no release by the deadline stops before the rows with `release v… for <sha8>
not published after <n> min`. Missing/invalid authorization keeps the read-only path and prints
`M1 sync not authorized (Etan #32): parity may fail after a skill-touching merge`; the script never
creates the file. `--no-sync-m1 "<why>"` prints the reason and passes `--no-sync-m1`; there is no
environment-variable bypass. sync-m1.py owns every M1-side step.
Authorization is `~/.golems/ratchet/m1-sync-authorized.json`: a regular, current-user-owned file
with no group/other permissions, opened with O_NOFOLLOW and checked with fstat; its parent must
not be group/world-writable. This is a policy gate: anything that can set HOME can forge it;
nothing cryptographically ties `words` to Etan. Fields: schema version 1 (`schema`), item 32 (`item`), scope
`m1-skills-install` (`scope`), Etan's verbatim answer (`words`), YYYY-MM-DD answer date (`date`).
Only Etan's own answer to #32 may create it; no enabling sample is shipped. Missing/invalid
authorization prints exactly `M1 sync not authorized (Etan #32)` before release lookup/SSH/SCP.

Authorized `--sync-m1` requires published `v<UTC commit date>-<short LIVE_HEAD>` assets and
verifies SHA256SUMS, MANIFEST identity and every payload file before SSH. Missing/draft release
exits 2 with a re-run instruction; gh auth/network errors exit 1 with the actual error.
An M1 is current only when release.json and a post-guard success marker both report X, with
no unfinished stage for X. Only then is there no copy or backup. An incomplete stage or an
installed X without a marker fails with `needs attention`; investigate the original failure,
never infer success from release.json alone. A successful apply atomically writes success.json
in its head-prefixed stage only after every guard and repoint passes. Otherwise:
back up skill roots (log path/size), record release/config/skill inventories, copy verified
assets via BatchMode SSH/SCP, `install.sh --from-file --sums --preserve-releases`, then vendor
repoint dry-run/apply. Preserve M1-only entries and Codex `Keeping existing path` messages;
release/vendor links may be replaced. Managed checkout links may repoint to the installed
same-name skill, but must remain present. Compare config.toml hashes even after install failure.
The guard accepts an exact top-level model replacement with the verified release's
`codex.implement` value (`default-model`), alone or before the existing env-scrub
insertion and Firecrawl migration. Every other byte must match. With Python 3.11 or newer,
the guard verifies that the insertion adds only `shell_environment_policy.ignore_default_excludes = false`
to the parsed TOML and preserves every other byte. The guard refuses the insertion without
`tomllib` (Python before 3.11). The hash report records `config_change` as
`none` or the applied changes joined by `+` when the guard passes.
No /Applications, BrainLayer, audio,
restarts or signals. Failures stop before parity. Local run logs/assets: `m1-sync.log`,
`m1-sync/`; remote stage retains before.json/install.log. `after_m1_sync` reserves RC-I5's future
skills-sync receipt hook without issuing one. Offline tests (fake gh/ssh/scp via PATH):
`WEAVE_ALLOW_TMP=1 python3 -B -m unittest discover -s scripts/tests -p test_m1_sync.py`.

Recover a stuck stage or missing marker only as part of an M1 sync authorized under Etan #32;
the default read-only live-row path never performs recovery. The authorized lead first retains
the failed stage's before.json/install.log, then restores the affected skill roots from the
matching known-good `~/.claude/skills.bak-*.tgz`. Return `~/.golems/current` to the corresponding
retained pre-sync release. If the config.toml guard failed, restore config.toml from a trusted
pre-sync backup unless the failure was solely the managed env-scrub insertion. Keep the verified
key if removing that exact inserted span in memory yields the recorded before digest and the
parsed change adds only the managed key. Then reset `~/.golems/release.json` to the recorded
pre-sync release (or remove it if
there was none), and remove the exact failed stage directory under `~/.golems/m1-sync/` after
retaining its evidence. Re-run the authorized `--sync-m1` flow to create a fresh completion
marker only after all guards pass. Never hand-write `success.json` or clear state to claim
success without restoring the affected state first.

Name/content parity and required readability are separate output fields. Explicitly approved
source-invalid entries remain in `disclosed_invalid`; they cannot satisfy a required-readable
entry. The initial source had one dangling entry on both hosts and an empty namespace on both;
its approved private manifest preserves these shapes without claiming zero dangling links or
restored content. Account-owned metadata and active sessions remain untouched. This filesystem
row does not prove UI/session reload; use a safe installed catalog command separately.

The initial failure/fix are frozen private before/after host-inventory pairs (`fixture-hash`),
with the same source commit on both sides: the repair changed the remote installed catalog,
not the source checkout's tracked HEAD. Synthetic class-only tests run through the Python
skill suite and reject missing/extra/broken/hash/mode/target drift, including required skills
lost on both hosts. Fresh live SSH proof accompanies the saved RED/GREEN pairs.

Schema 2 inventories pin SHA-256 digests of the observed IOPlatformUUID, normalized hostname,
and resolved HOME as `identity: {machine, hostname, home}`. Private requirements pin the ordered
local/remote objects as `identities`; equal machines, absent/malformed identities or mismatched
pins fail. Identity comes from each host's read-only macOS system observation, not the caller's
SSH label. JSON object/list/member types are strict. Normal output contains only booleans and
counts; root/entry/host-role diagnostics stay on stderr in the lead's local log.

The original schema 1 inventories and their hashes remain immutable historical name/content
evidence. They cannot supply fresh host identity proof. Schema 2 requirements and fresh host
observations are stored separately; the row's fix fixture points at the new identity-bearing pair.
Run class-only tests with `WEAVE_ALLOW_TMP=1 python3 -B -m unittest discover -s scripts/tests
-p 'test_installed_skill*.py'`; their owned temporary directories are outside the measured
checkout and contain no durable evidence.

The touched-suite step defaults to a 180-second scheduling budget (`GOLEMS_PREPUSH_BUDGET_SECONDS`). Direct references to changed files run before fallback suites, fastest estimated command first in each group. Estimates use `~/.golems/prepush-durations.json` (atomic EWMA updates; unknown commands estimate 30 seconds; corrupt ledgers warn and use defaults). Before starting a command, elapsed suite time plus its estimate must fit. A running command, including its one flake retry, finishes even if it exceeds the estimate, so this is not a hard timeout. Remaining commands appear in one `DEFERRED to hosted CI` block and an audit entry in `~/.golems/prepush-flakes.jsonl`; deferral permits the push, while an executed failure still blocks. Set `GOLEMS_PREPUSH_BUDGET_SECONDS=0` for a full local run. Package tests and deterministic gates remain outside this budget.
