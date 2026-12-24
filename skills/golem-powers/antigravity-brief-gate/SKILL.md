---
name: antigravity-brief-gate
description: "Antigravity brief guard: denies secrets, installs, builds, dev servers, missing hard rules. Triggers: gemini dispatch."
disable-model-invocation: true
---

# Skill: Antigravity Brief Gate

> An Antigravity thread has no guard hooks, so its brief is the only guard it has. Rules: `/agent-routing` § Antigravity (Neon/Gemini).

## Why

On 2026-12-19 a lead, after a compaction, dispatched an Antigravity (Gemini) child whose brief told it to copy a local env file into a worktree, install, build and run a dev server. The routing rules forbid every one of those steps, but nothing checked the brief.

## What it enforces

A Claude **PreToolUse** hook on T3 `delegate_task`, `t3_thread_launch` and `create_threads` (the `t3_code`, `t3-code`, `t3_code_direct`, `t3-code-direct` and `t3code` spellings). It acts only on a child whose provider is Antigravity: a provider id equal to `antigravity`, in any case, or starting `antigravity-`/`antigravity_`. Claude, Codex and other targets pass untouched. The provider id comes only from the parsed hook input, with T3's own precedence:

- `delegate_task` and `create_threads`: `target.providerInstanceId` or `target.driverKind`. T3 runs the named instance and refuses a `driverKind` that doesn't match its driver, so either one naming Antigravity is an Antigravity child. A `target` sent as JSON text, which T3 also accepts, is parsed first.
- `t3_thread_launch`: `modelSelection.instanceId` when that key is present, else the legacy `modelSelection.provider` when it is a string (T3's `ModelSelection` decoder).

It reads the dispatch text (`task`, `message`, or each Antigravity thread's `prompt`) plus every brief file that text names: the path after every `Read and follow`, several on one line included, and any absolute path ending in `.md` that exists. A path in quotes or a code span is read whole, whatever it holds: spaces, parentheses or punctuation (`"/abs/Design (v2).md"`), and inside quotes a backslash-escaped quote (`"Design \"Red\" Notes.md"`). Markdown emphasis around a word (`**.env.local**`, `_brief.md_`) is dropped before matching. A path after `Report to` is where the child writes, not a brief, so it is not read. Briefs are read one level deep. A named brief whose path, or whose resolved target through a symlink or a relative path, is a secrets file fails check 1 and is never opened. The dispatch is **denied** when any of them:

| # | Check | What trips it |
|---|---|---|
| 1 | names a secrets file | a word matching `names` or `paths` in `secret-read-guard/secret-files.json` (the only list; `not_names` such as `.env.example` pass) |
| 2 | asks for an install | `npm ci/install/i`, `pnpm/bun/yarn install/add/i`, `pip install`, `uv pip install`, `uv sync`, `brew install` |
| 3 | asks for a build | `npm/pnpm/bun/yarn run build`, `pnpm/bun/yarn build`, `next build`, `vite build`, `swift build`, `xcodebuild`, `cargo build` |
| 4 | asks for a dev server | `npm/pnpm/bun/yarn run dev`, `pnpm/bun/yarn dev`, `next dev`, `vite` run as a command |
| 5 | lacks the hard-rules block | no line equal to the first line of `agent-routing/references/antigravity-hard-rules.md` |
| 6 | is a throwaway proof that is not complete | [the one use that may build](#the-one-use-that-may-build) |

Commands match case-sensitively, as a shell runs them, so prose such as "a Vite app" passes. `next` and `vite` are plain words too, so they count only in command position: at a line, list-item (`1.`, `2)`, `-`) or code-span start, after a shell operator or a package runner (flags allowed between, `npx --no-install vite`), or right after an instruction verb, a colon allowed (`Run next build`, `Then run: next build`, `Start vite --host`). Markdown emphasis or a code span may wrap the command (`Run **next build**`). A bare `vite` counts when the command ends there or takes a flag after a space or a positional root (`vite ./web`); `vite-node` is another tool and passes. "Keep the next build simple." and "Use vite for the bundle." pass. A "don't run `npm install`" line still trips check 2: the hard rules already forbid it, so drop the line. The deny message names every check that failed and what tripped it.

To pass check 5, name the hard-rules file in the task (`Read and follow <its absolute path>`) or paste it whole, first line included. The file is the single copy of the block; its first line is the marker.

Check 5 proves only that the marker line is present in the task or a named brief. It does not prove the child received all six rules: a task holding the marker line alone, for example inside a fenced example, passes. Requiring the whole canonical block is a follow-up.

### The one use that may build

Neon's throwaway proof of a speed-up (use 6 in `/agent-routing`) may name a build command. The dispatch names a Neon model. Put these three lines at the top, at the left edge, before any code block:

```text
Read and follow <absolute path of agent-routing/references/antigravity-hard-rules.md>
This is a throwaway proof of a speed-up (Antigravity use 6).
Baseline, measured today: 840 ms.
```

The second line, on a line of its own, is what makes a brief a proof: check 6 then takes the place of check 3. It and the baseline line count only in the task itself or in a file the task assigns with `Read and follow`, and only there:

- before the first line that holds three backticks or three tildes, wherever they stand in it;
- at the left edge: no leading space or tab, no `>`. One list mark or emphasis marks may wrap the line, in any case.

A `Read and follow` that assigns a file with the form follows the same two rules. So a quoted, indented or fenced example never opens the build check, and a form placed after a code block is refused.

Check 6 refuses a proof without a `Baseline, measured` line that holds a number, without the whole hard-rules file (named or pasted), without one of `gemini.judgment`'s model ids in `standards/model-roles.json`, or that names `git push`, `gh pr create` or `rm -r`. A sentence that only forbids one of those three is refused too: the hard-rules file already forbids them, so drop it. A build without the use line is refused as before, and the refusal ends with this form.

A parsed dispatch with no Antigravity child is never refused, whatever its size. The gate always parses hook input up to 32 MiB, about twice the largest batch the T3 schema allows (20 `create_threads` entries × 120,000 characters, each at most six JSON characters), and checks only the Antigravity children. Hook input past 32 MiB, or input that doesn't parse, can't be read for provider ids, so the gate decides from the raw text: it scans all of it for any JSON spelling of `antigravity`, each letter as itself in either case or as a `\uXXXX` escape (`\u0061ntigravity`). With none, no string in the input can name an Antigravity provider, so it allows. With one, it denies under fail closed.

## Fail closed

This is a safety gate. Each of these denies:
- a `Read and follow` path that is missing, not a file or unreadable (a relative one with no `cwd` in the payload too);
- more than 5 brief files, or more than 256 KB of briefs in all (per Antigravity child);
- hook input past 32 MiB, or input that doesn't parse, holding any JSON spelling of `antigravity`;
- a parsed dispatch whose shape is broken (`tool_input` not an object, `threads` not a list, a `target` text that doesn't hold an object), a missing hard-rules file or marker, or any internal error.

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
- An Antigravity instance whose id doesn't start with `antigravity`, named by `providerInstanceId` alone with no `driverKind`, isn't recognised: the hook can't see T3's instance list.
- Check 6 sees fixed lines only. Whether the baseline was really measured, and whether the task keeps to the hard rules, is for the lead's audit.
- Check 5 sees the marker line, not the six rules behind it (see above). Follow-up: require the whole canonical block.
