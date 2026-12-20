---
name: antigravity-brief-gate
description: "PreToolUse guard: Antigravity dispatches naming secrets, installs, builds or dev servers, or missing the hard rules, are denied. Triggers: antigravity brief, gemini dispatch."
disable-model-invocation: true
---

# Skill: Antigravity Brief Gate

> An Antigravity thread has no guard hooks, so its brief is the only guard it has. Rules: `/agent-routing` § Antigravity (Neon/Gemini).

## Why

On 2026-12-19 a lead, after a compaction, dispatched an Antigravity (Gemini) child whose brief told it to copy a local env file into a worktree, install, build and run a dev server. The routing rules forbid every one of those steps, but nothing checked the brief.

## What it enforces

A Claude **PreToolUse** hook on T3 `delegate_task`, `t3_thread_launch` and `create_threads` (the `t3_code`, `t3-code`, `t3_code_direct`, `t3-code-direct` and `t3code` spellings). It acts only on a child whose provider is Antigravity: `target.providerInstanceId` or `target.driverKind` (`modelSelection.instanceId` for `t3_thread_launch`) equal to `antigravity`, in any case, or starting `antigravity-`/`antigravity_`. Claude, Codex and other targets pass untouched.

It reads the dispatch text (`task`, `message`, or each Antigravity thread's `prompt`) plus every brief file that text names: the path after `Read and follow`, and any absolute path ending in `.md` that exists. A path in quotes or a code span is read whole, spaces included (`"/abs/Design Notes.md"`), and Markdown emphasis around a word (`**.env.local**`, `_brief.md_`) is dropped before matching. A path after `Report to` is where the child writes, not a brief, so it is not read. Briefs are read one level deep. A named brief whose path, or whose resolved target through a symlink or a relative path, is a secrets file fails check 1 and is never opened. The dispatch is **denied** when any of them:

| # | Check | What trips it |
|---|---|---|
| 1 | names a secrets file | a word matching `names` or `paths` in `secret-read-guard/secret-files.json` (the only list; `not_names` such as `.env.example` pass) |
| 2 | asks for an install | `npm ci/install/i`, `pnpm/bun/yarn install/add/i`, `pip install`, `uv pip install`, `uv sync`, `brew install` |
| 3 | asks for a build | `npm/pnpm/bun/yarn run build`, `pnpm/bun/yarn build`, `next build`, `swift build`, `xcodebuild`, `cargo build` |
| 4 | asks for a dev server | `npm/pnpm/bun/yarn run dev`, `pnpm/bun/yarn dev`, `next dev`, `vite` run as a command |
| 5 | lacks the hard-rules block | no line equal to the first line of `agent-routing/references/antigravity-hard-rules.md` |

Commands match case-sensitively, as a shell runs them, so prose such as "a Vite app" passes. `next` and `vite` are plain words too, so they count only in command position: at a line, list-item (`1.`, `2)`, `-`) or code-span start, after a shell operator or a package runner, or right after an instruction verb (`Run next build`, `Start vite --host`). A bare `vite` counts when the command ends there or takes a flag or a positional root (`vite ./web`). "Keep the next build simple." and "Use vite for the bundle." pass. A "don't run `npm install`" line still trips check 2: the hard rules already forbid it, so drop the line. The deny message names every check that failed and what tripped it.

To pass check 5, name the hard-rules file in the task (`Read and follow <its absolute path>`) or paste it whole, first line included. The file is the single copy of the block; its first line is the marker.

Check 5 proves only that the marker line is present in the task or a named brief. It does not prove the child received all six rules: a task holding the marker line alone, for example inside a fenced example, passes. Requiring the whole canonical block is a follow-up.

A dispatch with no Antigravity child is never refused, whatever its size. The gate parses hook input up to the largest batch the T3 schema allows (20 `create_threads` entries × 120,000 characters, each counted at six JSON characters, plus 1 MiB) and checks only the Antigravity children. Past that size it scans the rest for the word `antigravity` (any case): with no such word it allows, otherwise it denies under fail closed.

## Fail closed

This is a safety gate. Each of these denies:
- a `Read and follow` path that is missing, not a file or unreadable (a relative one with no `cwd` in the payload too);
- more than 5 brief files, or more than 256 KB of briefs in all (per Antigravity child);
- hook input past the schema-sized bound above that names `antigravity`;
- malformed hook input, a missing hard-rules file or marker, or any internal error.

The manifest runs it through `golems-fail-open.py --fail-closed`, so a missing or broken hook denies too. A named secrets file is never opened.

## Output

- allow, or not an Antigravity dispatch: `{}` and exit 0
- deny: `{"decision":"block","reason":...,"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":...}}`, the reason on stderr, exit 2

Each deny appends one line (time, rule, sha256 of the dispatch text; never the text) to `~/.claude/logs/antigravity-brief-gate-ledger.jsonl` (`ANTIGRAVITY_BRIEF_GATE_LEDGER` overrides).

## Install

Registered in `scripts/hooks/manifest.json` for the `mbp` and `client` hosts. Claude only: Codex has no hook on these tools.

## Run it

```bash
uv run --no-project --with pytest python -m pytest skills/golem-powers/antigravity-brief-gate/tests -q -p no:cacheprovider
```

## Known gaps

- `t3_thread_send` to an Antigravity thread that is already running is not checked, and neither is a brief file named only inside another brief.
- A secrets file named without its extension or path ("copy the local env file") is not a word the list matches.
- Check 5 sees the marker line, not the six rules behind it (see above). Follow-up: require the whole canonical block.
