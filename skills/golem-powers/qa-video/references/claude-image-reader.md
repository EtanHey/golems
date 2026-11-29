# Legacy Claude shell adapter (evaluation only)

For all new QA reads use [visible T3 children](t3-image-reader.md).
`claude-image-helper.py` is retained for historical evaluation fixtures and explicit
orchestrator-authorized experiments, never default QA or a dispatch-unavailable
fallback. `visual-batch.py` requires an explicit --helper; the QA path never uses it.
No headless model CLI is allowed in ANY qa-video mode (qa, debrief, review, gems).
Any separately authorized historical experiment is outside these modes. Historical receipts and empty-inventory tests do not prove T3 isolation,
subscription billing, current hub tracing or live QA coverage.
