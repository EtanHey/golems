<!-- IDENTITY: golems monorepo, EtanHey, AI agent packages and skills -->
# Golems Monorepo

> Bun workspace of reusable agent packages, CLIs, and evaluated workflow skills.

## Packages

The current workspace inventory and package purposes live in `README.md`.
Before changing a package, read its `CLAUDE.md` if it has one.

## Key Relationships

- **ClaudeGolem** preserves persona guidance and Claude CLI status workflows
- **CoachGolem** reads getStatus() from Teller (read-only)
- **Services** (briefing) imports from Coach for daily plan generation
- **Cloud Worker** remains a local/successor-host runnable scheduler; Railway service was deleted on 2026-07-05
- **Most packages** depend on Shared for Supabase, LLM, state; golem-skills, golems-tui, green-invoice-mcp and mock-mcp do not

## Development

```bash
bun install              # Install all workspace deps
bun run test             # Package suite (bun test ./packages), as CI runs it
```

CI runs on PRs into any base branch, so a stacked PR gets the full suite (semantic mutants: input-changing PRs + nightly).

**UI work** (dashboard pieces: golems-tui, Remotion content, dashboard templates): invoke BOTH design skills, `frontend-design:frontend-design` and `emil-design-eng`, at session start, say so in your first message, and give the PR a `## Design skills` section saying where each shaped a choice. `scripts/ci/ui-skills-check.mjs` refuses a UI PR without it, in CI and in `merge-preflight`.

## Worktree-Isolated Agents

Agents declaring `isolation: worktree` in `.claude/agents/*.md` get their own git
worktree, for parallel work without file conflicts.

## Communication Style

- **Formality:** 2/10 — Very casual
- **Length:** Brief, direct
- **Tone:** Friendly, sometimes playful

See `packages/claude/SOUL.md` for bot persona.

## Never write durable content to /tmp

Durable content goes in the repo or its `docs.local/` — never `/tmp`,
`/private/tmp`, `/var/folders`, or `$TMPDIR`, which are wiped on reboot and
invisible to the rest of the fleet. Worktrees go in `<repo>/.worktrees/<name>`.
Genuinely ephemeral? `WEAVE_ALLOW_TMP=1 <command>` — allowed and logged.
Claude and Cursor panes are held to this by the `tmp-block` PreToolUse hook;
**Codex enforcement requires hooks-live install and owner trust review in plain `codex`**;
a seat counts as guarded only after native denial is verified. The installer's `--status` reports wiring, trust unverified. Contract and limits:
`skills/golem-powers/tmp-block/SKILL.md`.
