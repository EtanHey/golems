# Claude Code — large-plan Adapter

> Platform-specific syntax for scaffolding and executing large plans in Claude Code.

## T3-native (default in a T3 thread)

Dispatch each phase with `delegate_task` per SKILL.md § T3-native execution; its completion notification is the guard, so no Monitor is armed.

## Plan Mode

Before scaffolding a complex plan, structure the spec first:

```
EnterPlanMode → spec phases, dependencies, rounds, agents → ExitPlanMode → scaffold
```

## Session Resume

For multi-day plans, resume the orchestrator session:

```bash
claude --resume    # Shows session picker — return to mid-plan state
```

Or start fresh and load state: `Read <plan-dir>/README.md`

## Memory Persistence

Store plan decisions in BrainLayer for cross-session recall:

```
brain_store(content="[date] Phase 3: chose X over Y because...", tags=["large-plan", "<plan-name>", "decision"], importance=8)
brain_search(query="<plan-name> decisions")
```

## Model Selection

| Phase Type | Model | Why |
|------------|-------|-----|
| Orchestration, scaffolding | `claude.judgment` | Decisions and coordination |
| Implementation phase | See `/agent-routing` § Routing rules (SSOT) | Phase chooses effort and explains why |
| Bounded lookup or verifier | See routing pointer above | In-process parity work only; never judgment |
| PR-gating review, audit judgment | See routing pointer above | Decision-grade reasoning |

Resolve role model/alias with `node scripts/model-roles.mjs <role> --field model|alias`
(one field) from the golems checkout. Every phase records `role · effort · why`; choose
effort per `/large-plan` phase and pass it explicitly at dispatch. Managed Claude peers use the bare launcher pin, verified
against the role; Agent children receive the resolved alias. `codex.subagent.mechanical`
is a candidate: bench before use, except a sit-and-watch child, which resolves via
`node scripts/model-roles.mjs codex.subagent.mechanical --use watcher`.

## Unique Capabilities (not available in other CLIs)

- `EnterPlanMode` — structured spec before execution
- `claude --resume` — session continuity across days
- MCP access (BrainLayer for plan decisions, Supabase, etc.)
- Hook system (SessionStart loads plan context)
