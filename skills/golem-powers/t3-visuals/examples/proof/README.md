# Public filter explainer proof

Open [explainer.html](explainer.html) locally. It embeds three real MP3 clips and
ASR-derived word timings from installed **audio-dashboard:adash 0.1.8**. No page
was published. The prices in `../filter.json` are illustrative, not store data.

## Current browser proof after review fixes

- [DOM boundary report](transitions.json): real unmuted playback, both handoffs
  PASS (2/2). An independent browser wrapper fingerprints every visible stage
  slot, including caption, verdict, options, opacity, transform and geometry,
  before/after the actual handoff and on the next animation frame. Expected
  rule: identical DOM before the next spoken cue. No pure-state comparison.
- [Prior-template failure](boundary-before.json): the same audit fails on the
  preceding template because its caption and verdict disappear. This replaces
  the earlier inadequate pure-state/label-only audit; that old result is not
  continuity proof.
- [Layout report](layout.json): 216 overflow/overlap samples at 390/728/1100px,
  light/dark, reduced/full motion; 180 settled contrast samples, minimum
  12.0341:1, zero findings. Mid-fade frames do not receive contrast scores.
- [Engine checks](engine.json): repeated-phrase occurrence lookup, clip-end
  keyframe clamping, hidden-panel inert/tab state and missing-phrase recording.
  An injected missing phrase also makes the playback audit fail before playing.
- Local Node contracts: 12/12, zero skips on the proof machine; description-cap
  suite: 8/8. Single-sentence and missing-marker cases included. CI now runs the
  explainer contract next to the existing action contract.
- Catalog description retains all original trigger verbs plus narrated explainers.
  No static catalog-trigger evaluator was found for this skill; its paid runner
  was not invoked. Trigger eval NOT_RUN; textual contracts do not prove selection.
- [Desktop](desktop.png), [390px](mobile.png), [sampled playback GIF](playback.gif).
  No earlier feature artifact exists for before-image diffs. The GIF has no
  audio track; listen through the HTML.

## Audio and source receipts

[Build report](build.json): 3 clips, 27,500ms, zero accepted failures/warnings.
The plugin check/narrate/build/validate pipeline passed. Review changes affected
only scene rendering/captions, generation validation, tests and docs; no spoken
script or audio changed, so no re-narration was performed. First/last timed words
were checked against scripts: input21 Our/here, filter22 A/leaves, decision21
Keeping/you. Currency normalization in raw transcripts agrees with the values.

Superseded: the workflow now narrates each card as an asker/expert conversation
(workflows/explainer.md). This proof keeps the retired fact + verdict clips below.

Lead ruling: fact sentence 14–20 words with **a time or a number**, followed by
one 3–6 word verdict. Each part must be a single sentence. Terse screen captions
are separate from speech; the inspector contains the transcript.

Adverse audio receipts retained in the private build work folder: an initial
missing pitch ceiling blocked synthesis; six input takes failed currency-list
normalization; proposed numeric spelling failed bare-number lint before audio.
The final input removes unnecessary spoken amounts, retaining approved claims
and exact prices in details. No failed revision was accepted. The generator now
requires an explicit voice-specific pitch ceiling; this local run used260Hz.
Four unordered scaffold cards found by source review were removed; the generator
now refuses unordered entries before overwriting metadata.

## Scope and limits

Checked entry points: skill routing text, workflow, generator, embed, template,
layout checker, playback audit and example. Client: local Chrome Beta CDP9333;
provider: installed adash/NarrationLayer. No alternate speech provider is promised.
Contracts: cadence, fixture values, plugin millisecond timings, failed-take and
script mismatch refusal, stray cards, pitch option, source comments, data marker
and parent action rules. Reverse states: seek, replay, handoff, inspector close,
keyboard timeline, hidden panels. Connection: local file; no host/publication.
The whatIf hook is empty until a builder supplies real branch start/stop handlers.
Docs include commands and gate limits. Existing embedded MP3s are reused exactly.

Human acoustic judgment, native VoiceOver/screen-reader testing and paid model
eval remain **NOT_RUN**. Plugin lower pace windows are not exercised by clips
under15seconds; inside-word silence is unavailable from word endpoints. Browser
and transcript checks do not establish those properties or visual taste.

Final mechanical correction after round2: previous verdict/options clear or replace at the
next scene's first word, not at the next verdict. The [reviewer probe](final-cue-probe.json)
shows equal handoffs and empty verdictBeforeOwn in every scene. The supplemental
[options probe](final-options-probe.json) seeds stale options and verifies they clear
after the next cue. A standalone marker test runs even with PATH empty: that run
passes9 tests and skips only the media-dependent test. Full local head suite:12/12.
Browser setup requires the playwright/index.mjs entry file. Spoken scripts unchanged.
