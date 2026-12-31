---
name: cursor-workflows
description: "Grok Build: no child is started, except a burn on orc's word. Triggers: Grok Build, Cursor dispatch."
---

# Cursor workflows

No Grok Build child is started, except an end-of-week burn on orc's word. When a burn is allowed and what its read counts for is in [`/agent-routing` § Grok Build](../agent-routing/SKILL.md#grok-build): read it first.

For a burn, resolve `cursor.grok` from `standards/model-roles.json` and match the exact model and options in the target Mac's `orchestrator_capabilities` catalog. Use T3 `delegate_task` with provider instance `cursor` and `target.options: {fastMode:false, reasoning_effort:"high"}`, and give the child a read-only brief: its findings come back in its report. If the role, its model or its options are unavailable, report it to the lead and start nothing else.

Other Cursor models, the Cursor CLI, the Cursor diff pass and Bugbot remain out of the fleet routing.
