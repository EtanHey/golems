---
name: cursor-workflows
description: "Route eligible Grok Build work via T3 sub-agents. Triggers: Grok Build, Cursor dispatch."
---

# Cursor workflows

Use the [Grok Build route](../agent-routing/SKILL.md#grok-build) during its authorized window. It covers recon and gathering, bounded mechanical edits, and other-vendor review of non-core PRs. Check eligibility in `/agent-routing` before dispatch.

Resolve `cursor.grok` from `standards/model-roles.json` and match the exact model and options in the target Mac's `orchestrator_capabilities` catalog. Use T3 `delegate_task` with provider instance `cursor` and `target.options: {fastMode:false, reasoning_effort:"high"}`. Use worktree isolation for edits and a read-only brief for gathers and reviews. If the role is unavailable, report it to the lead.

Other Cursor models, the Cursor CLI, the Cursor diff pass and Bugbot remain out of the fleet routing.
