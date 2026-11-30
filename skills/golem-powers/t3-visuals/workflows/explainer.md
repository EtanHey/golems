# Narrated explainer

Use this workflow for an explainer, narrated walkthrough or interactive teaching scene in T3.
Keep the parent skill's accessibility, action buttons, honest evidence and compact-label contracts.
Spoken conversation and a short caption are the explainer exception to the no-prose-block rule;
keep long receipts and the transcript inside the inspector. Do not turn ordinary charts into narrated presentations.

## Start with a story and a real source

Copy `examples/filter.json` to your work folder. It is a public, illustrative three-record filter.
Replace its title, source and scenes with verified facts; define each unfamiliar term on first use.
Label illustrative numbers as illustrative. Never copy private prompts, messages or application
facts into public examples or PRs. Reserve the last scene for the decision, viable options and
one-line trade-offs, with the recommendation marked. If an owner action is real, give it the exact
copy button or destination link required by the parent skill. The sample's decision is illustrative.

Narration is a **real conversation**. Write each topic as a conversation written by the `claude.judgment`
role from standards/model-roles.json (never a cheap tier): the asker asks, the expert explains in full sentences, then the asker brings a deeper
follow-up and the expert gives a deeper answer. Each card holds **6 to 14 turns per card**, opening
with the asker and ending on the expert. Record that role's model, as standards/model-roles.json names it, in the story's `writtenBy`.

- Every fact the listener needs is said aloud. Card text is only short pointers: a link, a chart,
  or a checklist of things only the owner can do. Exact figures and receipts go in `detail`.
- The first time a lane term appears, say what it is, in the same turn.
- Put a comma after an opening time phrase (On Tuesday evening, ...). Use no quotation marks in
  spoken text. Say sorting instead of triage.
- Say numbers naturally and keep exact figures on screen or in `detail`. Do not pad a turn to
  reach a length; the plugin's clip budgets (short asker questions, expert answers up to its
  limit) are checked by `adash check`.

`make-spec.mjs` runs light checks only: the turn count, asker/expert order, full-sentence expert
turns, the `claude.judgment` author, quotation marks, triage, the time-phrase comma and short label/caption
pointers. Check meaning, term definitions and natural speech yourself; `adash check` owns the real
listen lint.

## Generate, then call the audio plugin

Read and invoke **audio-dashboard:adash** from its installed plugin. Do not use the retired golems
audio-dashboard skill, copy its synth runner, use system speech, or fabricate word timings.
Let `ADASH` below be the installed plugin's `bin/adash.mjs`, resolved from that plugin's SKILL.md;
let `SKILL` be this t3-visuals directory, and `WORK` your durable work directory (never /tmp).
Supply the voice-specific positive pitch ceiling used by its take checks; the generator
requires it because adash check alone does not catch a missing provider option.
Choose two installed voice profiles, one for the asker and one for the expert, each with its own
pitch ceiling; do not edit shared voice settings or read credentials.
Start with a fresh author folder: this generator replaces `adash init`. If init has already run,
inspect and explicitly remove its unrelated sample cards first. The generator refuses every
card-directory entry outside the new ORDER.json scene set before writing metadata; it never
silently deletes old content. Keep only sourced, ordered cards, then run `adash check`.

```sh
node "$ADASH" doctor --json
node "$SKILL/scripts/make-spec.mjs" "$WORK/story.json" "$WORK/author" \
  <expert-profile> <expert-pitch-ceiling-hz> <asker-profile> <asker-pitch-ceiling-hz>
node "$ADASH" check "$WORK/author"
# Have the lead route the plugin-required cross-vendor fact check of source and cards here.
node "$ADASH" narrate "$WORK/author"
node "$ADASH" build "$WORK/author" "$WORK/publish"
node "$ADASH" validate "$WORK/publish"
node "$SKILL/scripts/embed.mjs" "$WORK/story.json" "$WORK/publish" "$WORK/explainer.html"
```

The synth-job generator emits the plugin's author-folder job (ORDER, voices and cards), not a
second audio engine. Each card's turns become its clips in order (asker as the plugin's host voice,
expert as its expert voice); the first card is the section intro the plugin requires. The embed
step joins a scene's passed turn clips into one track and shifts each turn's word timings by the
decoded length of the turns before it. It writes each joined track as a seekable MP3 in a
`<output>.audio/` folder beside the HTML, so the encoder's gapless header keeps cues on time, and
refuses a track whose decoded length drifts from its turns. Adash owns voice selection,
real synthesis, Whisper alignment, take checks, cache/resume and listen gates. A busy daemon is
WAIT: respect the plugin's queue and retry instructions, never substitute fake audio. Preserve
failed/accepted/unchecked receipts. The embed step refuses any unpassed clip and ambiguous token
alignment. Whisper can normalize spoken currency to digit tokens; use the plugin's logged wording-change
mechanism when that causes a mismatch, then keep each story turn identical to its
passed clip script before embedding. Do not bless a kept-best failure. Inspect transcript, first/last words and numbers; rephrase or fix pronunciation via a
work-local overlay and narrate again when needed. Never silence a gate to get a finished file.

## Compose from the template

`templates/explainer.html` has two panels sharing one slot, inherited multi-track keyframes,
a terse `caption` field, sticky controls, keyboard seeking, transcript inspector and immediate
hover/focus tips. Use `const {K,cue}=tracksFor(scene)` then `K(track,cue("spoken phrase",nth),to,dur)`.
`nth` is zero-based. Phrase lookup uses real aligned words; failures enter `missing`, which the
audit refuses. Motion ends are clamped within the clip. Hidden panels get `inert` and
`tabIndex=-1` from the same opacity value. Keep captions and options until the next
spoken cue replaces them; never blank them on scene load. The optional `whatIf` hook starts
empty: configure real branch start/stop handlers, then enter/back saves and restores the story
position. `embed.mjs` optionally accepts a custom template path after its output path and
refuses a missing data marker.
Extend it for the actual relationship: up to three panels, thin lines, one accent per meaning,
labels in DOM at >=12px, measured paths only where data really travels. Keep color plus a word
or shape. Use `stateAt(scene,time)` and idempotent paint: a scene inherits the preceding final
state; apply changes at real word starts and finish motion within its clip. Never reset state
on load. Carry the caption across the handoff too; the browser audit includes its visible text.
A what-if branch needs its own real narration, a saved return position, deterministic state and
back-to-story control; omit a branch when it teaches nothing. Honor reduced motion.

## Verify before delivery

The browser must be the dedicated agent Chrome Beta, never the owner's Helium windows. Start
`agent-browser start`; nonzero means stop rather than connect. The scripts connect to CDP 9333,
open their own tab and close it afterwards. Provide Playwright in the caller's Node environment,
or set `PLAYWRIGHT_MODULE` to an installed Playwright entry file. No server is needed.

```sh
node "$SKILL/scripts/check-ui.mjs" "$WORK/explainer.html" "$WORK/layout.json"
node "$SKILL/scripts/audit.mjs" "$WORK/explainer.html" "$WORK/transitions.json"
```

The layout checker samples 390/728/1100px, light/dark and reduced motion, reporting minimum
alpha-composited text contrast (>=4.5:1), >=12px fonts, text rectangles, clipping and horizontal
overflow. Unsupported image/gradient backgrounds require manual review; do not call them passed.
It checks overflow and overlap at motion midpoints too; contrast is scored only when
`__explainer.busy(scene,time)` is false, including reduced-motion settled states. Decorative odometer strips or packet glyphs
need a scoped clipping-aware checker extension, never a blanket overlap exemption.
The transition audit wraps actual browser paint calls during unmuted real playback. It
fingerprints every visible stage slot (including caption, options, opacity, transform
and geometry) immediately before/after the scene handoff and on the next animation frame.
The expected rule is exact DOM continuity before the next spoken cue. A real boundary snap
fails; pure state-function equality is insufficient. Missing phrase cues also fail. It then
checks timeline arrows and inspector Escape. Browser playback does not
prove audible pronunciation: listen and compare the real transcript. Neither audit proves
screen-reader quality; check Tab/focus, visible control bar, caption announcements and any new
what-if separately. Read the reports, inspect desktop and 390px screenshots, and fix failures.

Then `html_preview` at 728px, followed by `html_render` for an inline delivery when the caller
asks you to show it; if the parent owns rendering, hand it the file instead. Do not publish an
audio dashboard or a Page as a substitute for an unopened owner page. Publishing is a separate
explicit task. Report HTML path, real audio duration, layout minimum and transition n/n, plus any
NOT_RUN listener/accessibility gates. Stop short of a done claim if a required gate is missing.
