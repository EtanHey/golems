# Private repository Actions budget

A private repository must not quietly drain shared Actions compute. In the owner-reported
December 2026 incident, a new private repo made 216 CI runs in five days: approximately
1,508 wall-minutes (78, 128, 307, 385, 611 per day), with 138 PR runs and 78 main-push runs.
A suite grew from 2 to 14 minutes as 286 e2e tests ran on one worker. Draft pushes ran
it too; superseded runs were never cancelled. GitHub refusing a job was the first signal.
Do not copy private workflow contents into public fixtures; use synthetic examples.

## Before the first workflow push

- Workflow `concurrency.group` includes `github.workflow` and a ref/PR identity, with
  literal `cancel-in-progress: true`; conditional cancellation is refused deliberately. All jobs need a positive integer `timeout-minutes`.
- Prefer our own Macs: `runs-on: [self-hosted, golems-mac]` (literal list) bills no minutes and keeps running when the
  hosted allowance is spent, so the lint treats it as light (concurrency, timeout and the trigger rules still apply).
  A lone `self-hosted` stays heavy, because a billed larger runner can be named that; it can't carry both labels.
  Expressions and mapping forms stay heavy. Register a Mac runner with `~/actions-runners/register.sh <repo>`. Etan,
  2026-12-07, when the spent allowance blocked every private merge: "Run them on our machines and bypass the blockage".
- Any strategy/matrix, non-Linux or unknown runner, or estimated timeout × legs ×
  OS rate over 5 Linux-equivalent minutes is heavy; invalid timeouts also fail. Put a numeric
  `# minutes-per-day: N` comment immediately before its job key. Estimate all expected
  daily invocations, matrix cells and OS rates; update the estimate when the suite grows.
- Heavy jobs use exactly `if: github.event_name != 'pull_request' || github.event.pull_request.draft == false`.
  PR types include `opened`, `synchronize`, `reopened`, `ready_for_review`.
  Push branches must be a nonempty literal subset of `main`/`master`, with no tags,
  branch globs or ignore forms. The ready transition and main pushes run heavy work.
- Heavy PR/push events both use positive code `paths` allowlists. The mechanical lint
  allows src/app/apps/packages/tests/test/e2e/scripts/.github subtrees, package.json,
  lockfiles and root *.config.* files. Both events must end their allowlist with
  `!**/*.md` and `!**/docs/**` so nested Markdown/docs-only changes skip heavy jobs. Extend the checker with tests if a new code root
  is needed. Broad globs and paths-ignore alone do not prove a docs-only exclusion.
- Reusable `uses:` jobs cannot set timeout in the caller. They are treated as heavy;
  require the same draft/path/estimate guards, plus `# minutes-guard-callee: <reviewed ref>`
  immediately before the job. Review the callee's own job timeouts and minutes contract.
  The comment records human review; the lint cannot fetch or prove a remote callee.
- Trigger allowlist for every job (including light jobs): `pull_request`, `push`, `workflow_dispatch`, `workflow_call`,
  plus `schedule` parsed as POSIX cron in UTC with at most one execution per day across
  all cron entries. Lists, ranges, names and steps are parsed; unknown syntax fails.
  Other triggers and more-frequent schedules fail by workflow/job name, even for light
  jobs. Light jobs skip only estimate, draft and path rules. Manual-only and nightly-only workflows can pass with
  concurrency, timeout and an estimate; PR/push guards apply only when those events exist.
- A `workflow_call`-only callee needs job timeout and estimate (or reviewed delegated
  callee contract for a uses job), without caller trigger/concurrency requirements.
  Put cancellation on the caller: a callee shares `github.workflow` with its caller,
  so reusing the group with cancellation can cancel or deadlock the caller.
- Non-JS code layouts must extend the positive path allowlist with tests.
- Required path-filtered checks can stay “Expected” on docs-only PRs; keep an unfiltered
  lightweight required gate and make filtered heavy checks optional, or have that gate
  report the required status for the skipped heavy work.
- Start from [the template](../templates/github-actions/private-repo-ci.yml), adapt paths,
  then run `node scripts/ci/actions-minutes-lint.mjs <repo>` before opening the PR.

Visibility comes from `gh api repos/<owner>/<repo>`, bound to the push URL in the hook.
Public repositories skip this private policy. Unknown visibility is explicitly treated
as private; restore gh authentication/network and retry after a refusal. Invalid YAML, missing parser, or missing evidence refuses the push.
The minutes hook examines only pushed ref tips when an unpublished workflow change
is present, never intermediate workflow trees or unstaged files. The publication
scanner still checks all unpublished history. Only immediate .github/workflows/*.yml
or *.yaml files count; GitHub ignores nested workflow directories. The existing clone/hook installers
carry this check; install the merged hook pin through the normal guarded installer.
The YAML parser is a vendored, licensed bundle resolved from the hook's own tree,
so owner hooks-live worktrees and unpacked client releases require no node_modules
for this check. The clone digest and installer fixture share one dependency list.
No private clone is automatically edited. `node scripts/ci/actions-minutes-lint.mjs --all
[~/Gits]` reports every local clone, failures by workflow/job/guard, and a failing-clone count.
Unreadable inventory entries are skipped and reported rather than aborting later clones.
It is a read-only retro inventory, not evidence that every remote repository is configured.

## Daily meter and limits

`node scripts/actions-minutes.mjs` uses existing gh authentication (GET only, no new scopes).
It discovers all owned private repos, paginates runs and jobs including previous attempts,
rounds each job up to a whole minute, and caches completed-run results outside any repo in
`~/.golems/actions-minutes/cache.json`. Incomplete runs are provisional and never cached.
Run listing is bounded with `created>=<UTC month start>`; reruns of older-created
runs are therefore an undercount. Completed-run cache entries older than the previous
month are pruned. Attribution is to the job's UTC start day and calendar month. Cross-month jobs are charged to their start day rather than split.
Completed jobs on self-hosted runners and skipped jobs cost zero. Unknown runner labels,
API failures mark affected repos unknown; known minutes remain a LOWER BOUND.
Copilot review runner and cloud-sandbox usage draw from the same compute pool, so
this Actions-jobs-only meter can undercount the shared allowance.

Live check on 2026-12-06: the timing endpoint returned `billable.UBUNTU.total_ms: 0`
for a successful run whose `run_duration_ms` was 1175000; jobs showed actual durations.
The meter probes timing once per uncached repo and uses jobs, not those zero timings.
The jobs API lacks authoritative invoice totals; this is an estimate, not billing proof.

Current [runner pricing](https://docs.github.com/en/billing/reference/actions-runner-pricing)
rounds each job up. Current standard rates are $0.006 Linux x64, $0.005 Linux arm,
$0.002 Linux slim, $0.010 Windows and $0.062 macOS per minute. The old multipliers
URL redirects to this rates page. Normalize to Linux-equivalent minutes using rate/0.006
(Windows 1.6667, macOS 10.3333), rather than silently using obsolete 2/10 multipliers.
Larger/custom runners are UNKNOWN until explicitly supported; no guessed rates.
[GitHub billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
now describes a shared compute allowance in dollars: Free $12/month (2,000 baseline
Linux minutes), Pro $18/month (3,000 baseline Linux minutes), Team $18/month and
Enterprise $300/month. These documented plan values do not establish this account's entitlement.
`gh api user -q .plan.name` returned no value on 2026-12-06 (plan:null).
**Plan is reported UNKNOWN when unreadable; it never gates alerts or budget state.**

Required private config `~/.golems/actions-minutes/config.json` has these keys:

- `owner`: GitHub login; if omitted, use the authenticated `gh api user` login.
- `dashboard_dir`: absolute directory for the triage dashboard.
- `inbox_path`: absolute path to the triage inbox.
- `allowance_minutes`: Linux-equivalent allowance, or `null` when unknown; the documented
  Free-equivalent 2000 is a useful UNCONFIRMED configuration pending owner confirmation.
- `allowance_confirmed`: boolean; keep false until the owner confirms allowance and cycle.

Missing config or output paths exits 2 UNKNOWN with one line naming the missing key.
There are no default output paths into another repository. A numeric allowance produces
OK/50%/75%/100% and alerts even when UNCONFIRMED or the plan is unreadable. Partial
collections still compute state/alerts from known minutes and say `partial (N unknown)`;
in-flight jobs are also a lower bound. Only all-unknown collection or missing allowance
makes the collection UNKNOWN. UNCONFIRMED appears on summary, dashboard and alert lines. No API bodies or tokens are logged.

Each run overwrites `actions-minutes.md` and `.json` under the triage dashboard path set
in the private config. At 50%, 75% and 100%, it appends one addressed line per month per
threshold to the triage inbox path set in the private config. A single-process lock, sent
ledger and inbox readback deduplicate retries (including a crash after append). The lock
records pid, start ISO and a random owner token; a dead pid or lease older than six hours is
reclaimed. Reclaim and cleanup delete the lock only while its bytes still match what that process
read or wrote, so a newer owner's lock survives even on a reused inode; a stale lock it cannot read
exits 2 by name and is never removed blind. A healthy held lock exits 2 with its pid/start and
leaves the existing dashboard intact.
Exit codes: 0 known under 50%; 3 known at least 50%; 4 known at least 75% (including
100%); 2 UNKNOWN. An unknown collection never erases known partial totals as a green result.

Daily scheduling uses the existing `launchd/install-job.sh com.golems.actions-minutes`
path on the **M4 owner Mac only**, at 09:10 local time. Its host admission refuses other
chips, including M1. The lead creates `~/Library/Logs/golems/` and runs installation from the merged persistent root checkout,
then verifies the job and fresh output. No jobs are installed by this PR's tests or worker.
The hook installer's fleet jobs are a different mechanism and are not used for this meter.
