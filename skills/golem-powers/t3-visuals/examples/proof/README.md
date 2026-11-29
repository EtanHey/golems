# Public filter explainer proof

Generated from `../filter.json`, `../../templates/explainer.html` and the installed
**audio-dashboard:adash 0.1.8** plugin on 2026-11-29. No page was published.
Open [explainer.html](explainer.html) locally: its three real MP3 clips and ASR word timings
are embedded. Source prices are illustrative, not measurements of an actual store.

## Receipts

- Plugin check, narrate, build and validate passed. Build: three clips, 27,500ms,
  zero accepted failures, zero warnings. See [build.json](build.json).
- [Layout report](layout.json): 216 samples across 390/728/1100px, light/dark,
  reduced/full motion; minimum text contrast 12.0341:1, zero findings.
- [Transition report](transitions.json): real unmuted browser playback, both
  stage boundaries passed (2/2), timeline Home/ArrowRight and inspect/Escape passed.
- Node contracts: 9 passed, zero failures, zero skips on the proof machine.
  New unordered-card regression failed before the generator fix (missing exception).
  New routing contract failed on the base before the workflow existed.
- Deliberate 10px text, width squeeze and low-contrast injection produced 648
  findings and exit 1; the checker is capable of rejecting these defects.
- 728px T3 html_preview: contentHeight 547, no console messages.
- [Desktop](desktop.png), [390px](mobile.png), [playback GIF](playback.gif).
  There is no prior explainer artifact for before images or screenshot diffs.
  GIF is a sampled real-playback recording, without an audio track; listen using HTML.

## Adverse receipts retained

The first provider call failed before synthesis because pitchCeilingHz was missing.
The generator now requires an explicit positive ceiling; this run used 260 Hz.
The reference clip's measured worst one-second median was 166.33 Hz with no
windows over that ceiling. This is a local voice choice, not a universal default.

Original input wording listed three currency amounts. Six takes failed the
provider's word-matching check because ASR normalized them to currency tokens.
A proposed numeric wording change failed bare-number lint before any new take.
Neither failed revision was accepted. The final input removes the unnecessary
spoken price list and retains the previously source-checked claim that three priced
records exist before filtering; exact prices remain in details. The final three
clips passed all take and plugin listen gates in a fresh authored revision.

The lead-routed cross-vendor fact check approved all original claims and found four
unordered scaffold cards, which were removed. The generator now refuses unordered
entries before overwriting metadata. Final input wording states a subset of those
approved claims; no new factual claim was introduced.

## Scope and limits

Checked entry points: skill routing, workflow, generator, embed, layout checker,
transition audit and the public example. Checked client: local Chrome Beta over
CDP 9333 and T3's headless preview. Checked provider: installed adash with local
NarrationLayer. No alternate speech provider is promised. Checked contracts:
word counts, source/sample values, plugin millisecond timings, failed-take refusal,
script mismatch refusal, unordered cards and existing user-action rules. Checked
reverse states: seek, replay, scene boundary, inspect close and keyboard timeline.
Checked connection modes: local file and inline preview; no host or publication.
Docs: parent skill routes here and the workflow contains commands and gate limits.

Raw transcripts were read against scripts, including first and last words:
input 21 timed words, Our/here; filter 22, A/leaves; decision 21, Keeping/you.
Currency normalization in the last two raw transcripts agrees with the spoken values.
Human acoustic judgment and native screen-reader/VoiceOver testing are **NOT_RUN**.
The plugin's listen gate does not measure inside-word silence from word endpoints,
and its lower pace window is not exercised by clips shorter than fifteen seconds.
A browser pass does not establish these properties or guarantee visual taste.

Subsequent source-only fix: source-comment text now escapes angle brackets instead
of filtering one comment terminator spelling. Its regression fails before the fix;
current local source contracts are 10/10. No narration, template or embedded media
changed in that fix, so the saved playback/layout receipts remain the original run.
