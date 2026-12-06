# Private repository Actions budget

A private repository must not quietly drain shared Actions compute. In the owner-reported
December 2026 incident, a new private repo made 216 CI runs in five days: approximately
1,508 wall-minutes (78, 128, 307, 385, 611 per day), with 138 PR runs and 78 main-push runs.
A suite grew from 2 to 14 minutes as 286 e2e tests ran on one worker. Draft pushes ran
it too; superseded runs were never cancelled. GitHub refusing a job was the first signal.
Do not copy private workflow contents into public fixtures; use synthetic examples.

## Before the first workflow push

- Workflow `concurrency.group` includes `github.workflow` and a ref/PR identity, with
  literal `cancel-in-progress: true`. All jobs need a positive integer `timeout-minutes`.
- A job with timeout over 5 minutes (or no valid timeout) is heavy. Put a numeric
  `# minutes-per-day: N` comment immediately before its job key. Estimate all expected
  daily invocations, matrix cells and OS rates; update the estimate when the suite grows.
- Heavy jobs use exactly `if: github.event_name != 'pull_request' || github.event.pull_request.draft == false`.
  PR types include `opened`, `synchronize`, `reopened`, `ready_for_review`.
  Push branches include `main` or `master`. The ready transition and main pushes run heavy work.
- Heavy PR/push events both use positive code `paths` allowlists. The mechanical lint
  allows src/app/apps/packages/tests/test/e2e/scripts/.github subtrees, package.json,
  lockfiles and root *.config.* files. Both events must end their allowlist with
  `!**/*.md` and `!**/docs/**` so nested Markdown/docs-only changes skip heavy jobs. Extend the checker with tests if a new code root
  is needed. Broad globs and paths-ignore alone do not prove a docs-only exclusion.
- Reusable `uses:` jobs cannot set timeout in the caller. They are treated as heavy;
  require the same draft/path/estimate guards, plus `# minutes-guard-callee: <reviewed ref>`
  immediately before the job. Review the callee's own job timeouts and minutes contract.
  The comment records human review; the lint cannot fetch or prove a remote callee.
- Start from [the template](../templates/github-actions/private-repo-ci.yml), adapt paths,
  then run `node scripts/ci/actions-minutes-lint.mjs <repo>` before opening the PR.

Visibility comes from `gh api repos/<owner>/<repo>`, bound to the push URL in the hook.
Public repositories skip this private policy. Unknown visibility is explicitly treated
as private. Invalid YAML, missing parser, or missing evidence refuses the push.
The publication-boundary hook examines committed workflow trees, including intermediate
unpublished revisions, rather than unstaged files. The existing clone/hook installers
carry this check; install the merged hook pin through the normal guarded installer.
No private clone is automatically edited. `node scripts/ci/actions-minutes-lint.mjs --all
[~/Gits]` reports every local clone, failures by workflow/job/guard, and a failing-clone count.
It is a read-only retro inventory, not evidence that every remote repository is configured.

## Daily meter and limits

`node scripts/actions-minutes.mjs` uses existing gh authentication (GET only, no new scopes).
It discovers all owned private repos, paginates runs and jobs including previous attempts,
rounds each job up to a whole minute, and caches completed-run results outside any repo in
`~/.golems/actions-minutes/cache.json`. Incomplete runs are provisional and never cached.
Old runs rerun this month are included; attribution is to the job's UTC start day and
calendar month. Cross-month jobs are charged to their start day rather than split.
Completed jobs on self-hosted runners and skipped jobs cost zero. Unknown runner labels,
API failures or malformed state produce UNKNOWN, never a green zero.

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
**Plan and actual allowance: UNKNOWN; owner confirmation required.**

Required private config `~/.config/golems/actions-minutes.json` has these keys:

- `owner`: GitHub login; if omitted, use the authenticated `gh api user` login.
- `dashboard_dir`: absolute directory for the triage dashboard.
- `inbox_path`: absolute path to the triage inbox.
- `allowance_minutes`: confirmed Linux-equivalent allowance, or `null` when unknown.
- `allowance_confirmed`: boolean; keep false until the owner confirms allowance and cycle.

Missing config or output paths exits 2 UNKNOWN with one line naming the missing key.
There are no default output paths into another repository. Missing plan, unconfirmed
allowance, partial data or in-flight runs keeps exit 2 UNKNOWN. A null allowance disables
threshold alerts; known totals can still raise advisory alerts against an unconfirmed
numeric allowance. No API bodies or tokens are logged.

Each run overwrites `actions-minutes.md` and `.json` under the triage dashboard path set
in the private config. At 50%, 75% and 100%, it appends one addressed line per month per
threshold to the triage inbox path set in the private config. A single-process lock, sent
ledger and inbox readback deduplicate retries (including a crash after append).
Exit codes: 0 known under 50%; 3 known at least 50%; 4 known at least 75% (including
100%); 2 UNKNOWN. An unknown collection never erases known partial totals as a green result.

Daily scheduling uses the existing `launchd/install-job.sh com.golems.actions-minutes`
path on the **M4 owner Mac only**, at 09:10 local time. Its host admission refuses other
chips, including M1. The lead creates `~/Library/Logs/golems/` and runs installation from the merged persistent root checkout,
then verifies the job and fresh output. No jobs are installed by this PR's tests or worker.
The hook installer's fleet jobs are a different mechanism and are not used for this meter.
