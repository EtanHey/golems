# Company repository workflow review

## Scope and evidence

- Run date, approved repositories, and access mode (host CLI or local history).
- Per repository, the ref for policy files and the PR and CI sample sizes, date
  ranges, selection methods, and any incomplete coverage.
- Sources checked, including CONTRIBUTING, CODEOWNERS, PR templates, workflow
  files, and readable branch policies. Record unavailable evidence as unknown.

## Pull requests and reviews

| Repository | Merged PRs sampled | Typical size (lines/files) | Median creation-to-merge time | Review and approval patterns |
| --- | ---: | --- | --- | --- |

Summarize recurring review feedback, using minimal local references. Give
counts for human, bot, and unknown reviewers with the denominator and the number
of PRs for which comment evidence was available. Compare the written process
with observed practice.

## CI

| Repository / workflow / trigger | Runs sampled | Typical duration and its definition | Failed / eligible completed runs | Cancelled, skipped, or incomplete |
| --- | ---: | --- | --- | --- |

Explain the failure-rate denominator and distinguish elapsed time from billed
runner minutes. Identify repeated slow or failing checks and note which checks
are verified as required. Leave billing or branch policy unknown when unseen.

## Suggested changes

| Priority | Observation and local reference | Small change to try | Evidence it helped |
| --- | --- | --- | --- |

Consider these where the evidence supports them:

- PR loop and review habits the team could adopt. Explain whether an agent
  reviewer fits the observed workflow, what it would cover, and what permission
  it would need. Keep human judgment and approval visible.
- CI cost and hardening. Consider canceling superseded runs, path filters
  compatible with required checks, timeouts, caching, and required-check
  configuration. Describe how to verify that each change preserves coverage.
- UI PRs. Show a before/after image table using the same state and viewport.
- Verification. Suggest property tests for recurring bug families and name
  the invariant. Reserve formal models for actual concurrent protocols with a
  specific ordering or state invariant to check.

## Open questions

List evidence gaps or policy decisions that could change the recommendations.
