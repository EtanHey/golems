---
name: cursor-workflows
description: "Grok Build via T3: first reviewer of Codex-built work, read-only. Triggers: Grok Build, Cursor dispatch."
---

# Cursor workflows

Grok Build reviews Codex-built work first, and does nothing else: no build, recon, gathering or edits. When a Claude review is needed as well is in [`/agent-routing` § Grok Build](../agent-routing/SKILL.md#grok-build).

Resolve `cursor.grok` from `standards/model-roles.json` and match the exact model and options in the target Mac's `orchestrator_capabilities` catalog. Use T3 `delegate_task` with provider instance `cursor` and `target.options: {fastMode:false, reasoning_effort:"high"}`, and give the child a read-only brief: its findings come back in its report. If the role, its model or its options are unavailable, report the block to the lead.

Other Cursor models, the Cursor CLI, the Cursor diff pass and Bugbot remain out of the fleet routing.
