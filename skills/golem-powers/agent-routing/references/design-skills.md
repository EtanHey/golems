# Design skills: who loads what, and in which order

> Read this before you brief UI, motion or visual work. Who builds and who reviews: SKILL.md
> § Implementation and review and § Review sizing. Ruling: the owner's FRONTEND RULE, 2026-10-28.

## Who loads them

- "Split: Claude for visual slices" (Etan, 2026-10-28, via orc/PHX). `claude.build` (at medium, no `fastMode`) builds taste-heavy visual slices with BOTH `frontend-design:frontend-design` and `emil-design-eng` loaded; Codex does the plumbing. Keep visual slices small.
- A fresh red-team Claude (`claude.judgment`, never the implementer) with BOTH skills reviews every visual PR and cites [pr-loop's required proof](../../pr-loop/SKILL.md#visual-proof). Codex computer-use recorders may produce the artifacts and functional checks.
- Claude uses the official auto-updating `frontend-design:frontend-design` plugin and the five vendored Emil skills. Codex uses all six vendored skills (its pinned one is named `frontend-design`) plus the upstream drift/updater path. The two names denote one route per provider, not a duplicate.
- Grok Build and Gemini/agy receive none. More Emil skills await the owner's decision.

## Order

Sequence (lead guidance): `frontend-design` sets the holistic direction before planning and reviews the assembled full page at the end. `emil-design-eng` handles each interactive component or section inside that direction: feedback, keyboard/focus, loading/empty/error states, gestures, interruption and reduced motion. Holistic layout and tokens win on visual cohesion; Emil governs local interaction craft.

- **VoiceBar and app UIs:** holistic → every page/section with Emil → holistic review of the complete navigation/settings flow. Adapt web recipes to native conventions.
- **BrainLayer, cmuxlayer, VoiceLayer, Golems and etanheyman.com websites:** holistic frontend-design pass → `/large-plan` → each interactive row's implementer gets both skills, the shared tokens and required states → holistic assembled-page pass.
- **Motion:** `animate` implements justified motion, `review-animations` reviews a motion diff, `improve-animations` audits and writes plans, `find-animation-opportunities` proposes with restraint. No animation is a valid decision. Do not load the full suite into every worker. Give Emil a concrete task, because a bare invocation only greets.

## Limits

- `improve-animations` is audit mode only (`quick` or `standard`). Its `execute` mode is **never** used in the fleet: it self-dispatches and self-reviews. Write plans only under `docs.local/animation-plans/`, never a tracked `plans/` directory. Send the plans to the lead, who routes implementation and review. Any authorized read-only helpers are capped at two and follow normal model rules (default service, no fast).
- `animate` uses the repo's existing dependencies. It references `pick-ui-library` and `choreograph`; neither is installed. Skip those steps, and never fetch either, or a replacement library, to satisfy the reference.
