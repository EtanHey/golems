# Security PRs: the codex-security scan

> Read this for every security PR. Who builds and who reviews: SKILL.md § Implementation and review.

## Which scan

XS/S security PRs get a diff-scoped Standard scan, M/L or anything touching auth/guards a full Deep scan. The PR body records the scan's reported token use, and cost is never a reason to skip it.

## Starting a Deep scan

Deep scans run from `<repo>Codex --scan -E high` (workspace-write, no approvals, computer use off, Locals T3code on by default, Drive read-only and other connectors off, the `codex.security` model, a per-launch Deep Scan cost cap); a bypass seat cannot start one.

Proven T3 Deep-scan route (try it before the interim below): from the lead, `delegate_task` with `runtimeMode: "auto"` on the `codex` instance, the `codex.security` model at high effort, serviceTier `default`, scope `.` (Deep scans the whole target).

- `auto` gives the managed workspace-write profile Deep needs; `full-access` disables it.
- The child's completion wakes the lead, so no `t3_thread_send` is needed. The start call blocks until the scan aggregates, so don't wait for an early scan id.
- A top-level T3 Codex thread with runtimeMode `auto` works too. It can't `t3_thread_send` to a `full-access` lead (`runtime_mode_escalation_denied`), so its brief names a report path and the lead reads that report.
- Proven 2026-10-27 on the model `codex.security` had then; not yet run on the current one.

**T3 seats (interim):** If the Deep scan can't start from a T3 seat ("the parent must provide a managed filesystem permission profile"), run a Standard scan with its scope widened to every touched auth/guard path, plus one full-repo Standard pass. Record in the PR body: "Deep scan unavailable from T3 (interim)", both scans' scope, and their reported token use. Tell the Claude security reviewer, before its round, that Deep was unavailable and which Standard scopes ran. Cost is never a reason to skip either pass.

## A refused scan or review

A security-policy refusal means the review is unavailable, not that the scan passed or a product defect was found. Keep the refusal category and the changed-file coverage manifest, report the gap to the lead, and use only the active defensive-review route. Never repeat a denied operation through another transport to evade the denial.
