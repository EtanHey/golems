---
name: cursor-workflows
description: "Grok Build dispatch via T3. The role expired 4 Dec 2026, so nothing goes to Grok unless the owner renews it. Triggers: Grok Build, Cursor dispatch."
---

# Cursor workflows

The `cursor.grok` role expired on 4 Dec 2026 (`expires_at` in `standards/model-roles.json`), so no work goes to Grok Build now. The rule is [`/agent-routing` § Grok Build](../agent-routing/SKILL.md#grok-build). If the owner renews the role, Grok Build is review-only: a review child for a non-core PR, never recon, gathering or edits.

When § Grok Build allows one (a renewed role), dispatch it this way. Resolve `cursor.grok` from `standards/model-roles.json` and match the exact model and options in the target Mac's `orchestrator_capabilities` catalog. Use T3 `delegate_task` with provider instance `cursor` and `target.options: {fastMode:false, reasoning_effort:"high"}`, and give the child a read-only brief. If the role is expired or unavailable, report the block to the lead.

Other Cursor models, the Cursor CLI, the Cursor diff pass and Bugbot remain out of the fleet routing.
