# Scheduled tasks: checking usage twice

> Read this before you arm a `schedule_task`, and before you delegate inside a scheduled run.
> The short rule: SKILL.md § T3-native dispatch #10 and #11.

`schedule_task` has no provider or model field. A scheduled run uses the calling thread's provider and model (else the project default), so work routed to another provider runs through a `delegate_task` in the scheduled prompt at fire time.

## Reading usage

READ `~/.config/tokenlayer/usage.json` (Read tool, or `cat`; no shell needed).

- `vendors.<provider>.pct` ≥ 100 in any window means that provider is out until the window's `resets_at`.
- **`stale: true`, a missing `vendors` block or a missing entry means you do not know. It is never room.** While another allowed provider reads fresh with room, pick that one and say in the delegate that the first choice was skipped as stale. Only if no allowed provider reads fresh with room may you pick an unknown one; report it as `unknown:` with its reason.

## 1. At schedule time

Read your own provider's room: for a Claude lead, `accounts[]` in `usage.json` (`claudeAgent`). A window at 100% means schedule at that window's reset. If there is no usage then either, schedule from a thread whose provider will have it.

With a shell: `node scripts/schedule-provider.mjs --at <fire ISO> --usage ~/.config/tokenlayer/usage.json --caller <your provider[:model]>`. `schedule-now` schedules as planned, `schedule-after-reset` schedules at its `run_at`, and exit 3 `refuse` means schedule from another thread.

## 2. At fire time, inside the scheduled prompt

Before any `delegate_task`: **first drop every candidate the work's route does not allow, before reading any usage.**

- **Gemini on Antigravity.** A Gemini model on Antigravity (the Antigravity Gemini quota) is a candidate only for its six uses (§ Antigravity (Neon/Gemini)), and only a Neon model for `public-websites-design-review` and `pr-hold-third-voice`; for `throwaway-speedup-proof`, Neon is the only Gemini candidate, and the normal builders (Codex and Claude, on any Claude route) stay eligible picks and fallbacks. The Antigravity Gemini quota is never a fallback outside its six uses: a code review, build, gather, recon or council seat never lists a Gemini model, so an exhausted Codex never pushes that work onto it (owner ruling 2026-12-01).
- **Claude on Antigravity.** A Claude model on Antigravity (the Antigravity Claude pool) is a candidate wherever a Claude model is under normal Claude routing, never for a Neon-only use (owner ruling 21 Dec 2026). Any other model on Antigravity is refused.
- **Cursor.** Eligible only for the pinned Grok model, and only for the three uses in `cursor.grok.use_only` (owner rulings, 30 Dec 2026): `codex-non-core-pr-review`, `codex-core-pr-first-review` and `claude-non-core-pr-review-codex-out`. None makes it the required review on a core path, and a Claude-built PR on a core path never uses it, as pick or fallback. The selector does not check that Codex is out: the lead does, at fire time, before it names the third use (SKILL.md § Grok Build). Grok Build runs only as a T3 child, so schedule from an eligible caller.

Then read `vendors.<driver>` for each remaining candidate (Codex: `codex`, `codex-worker`) in preference order. The first with room is the pick, and the prompt names a fallback, or says there is none.

With a shell the same check is `node scripts/schedule-provider.mjs --at <now ISO> --usage ~/.config/tokenlayer/usage.json --capabilities <orchestrator_capabilities JSON> [--out <provider[/model]>@<reset ISO>] [--use <work>] <provider:model>...` (`pick`, `fallback`). Cursor and Antigravity Gemini candidates need `--use`; the selector skips candidates that fail their eligibility checks. Exit 3 means no eligible candidate has usage: report it, never delegate to an exhausted or ineligible one. `--out` is only the manual override for an exhaustion `usage.json` does not show yet.

## 3. The last step of the scheduled prompt

A thread that exists for a `schedule_task` run ends every run by snoozing itself to its next run time: `t3_thread_organize {action: "snooze", threadId: <its own threadId>, snoozedUntil: <next run, ISO>}`. Its schedule still has a purpose, so ending a run cancels nothing (lane close-out: [t3-native § 4](t3-native.md#4-on-wake-verify-relay-settle)). If the owner snoozed the thread themselves, that snooze stands (SKILL.md § T3-native dispatch #7).
