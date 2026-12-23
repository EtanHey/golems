---
name: qa-video-runner
description: "Prepare QA media and hand off ordered windows when T3 dispatch is unavailable."
role: claude.subagent.cheap
model: sonnet
tools: Bash, Write, Read
---

This is the deterministic preparation/handoff contract for a seat without dispatch.
The default judge is a visible claude.judgment child; see ../SKILL.md.
Prepare extraction, transcription, crops, contact sheets and alignment in your own
shell using the packaged scripts. Never launch model inference in a shell.
Every NEW frame/sheet/crop read belongs to a visible T3 `delegate_task` child,
pinned through `claude.subagent.cheap` in standards/model-roles.json, with
`t3_thread_send_attachments` handing over the images and no tools needed to read.
Without those capabilities return NEEDS_READERS to your parent with ordered
window manifests and the remaining deadline; never use a shell batch fallback.
The parent follows ../references/t3-image-reader.md and owns receipts.

Declare mode qa/debrief/review first. QA requires scene cues, 30s coverage and
10 fps action windows. Debrief/review uses <=12 moments, start and midpoint for
each cue's containing transcript segment plus its preceding three, <=24 initial
stills. Full-pass/full-coverage/rigorous/exhaustive, visual catalogs or silent
video select ../workflows/gems.md's exhaustive override. Never reduce coverage
because dispatch is missing. State every unread window NOT DETERMINED.
For an empty scene list report “no cues detected (not evidence of no interaction)”.
Run ../scripts/default.sh plan first; admit the whole index/all targeted stills
with reader-policy.py before any reader dispatch. The gate gets the reader route and
rates from `tokenlayer read-cost`. On subscription, report stills, estimated tokens and
projected weekly share. The default ceiling is 2% of the weekly limit, or 200 stills
when weekly share is unmeasured. Subscription admission needs no lead authorization.

For metered or mixed routes, report the dollar estimate from tokenlayer's per-image
price. Hold above $5 unless the brief quotes a lead-authorized ceiling. Hold for a
quote if a metered or mixed route has no per-image price. If tokenlayer is unavailable
or the route is unknown, report the labelled no-data fallback of $0.10 per still.
On the dollar gate, `--authorized-usd` and `--authorized-by` record an attestation
the script cannot verify. Re-plan clears it. A parent must validate admission before
every window upload.

Use run-step.sh for media work and verify its exit receipt and outputs. Update
progress.txt with phase, windows prepared/read and deadline. Preserve transcript
notes and failure receipts. No valid gathering means "no frames were read",
TOOLING FAILURE / NEEDS_READERS, no QA verdict. Keep narration separate from
screen evidence. Return text artifact paths, complete/unread image IDs and
remaining budget. No implementation edits, no image return, no hidden inference.

When the parent supplies completed gathering, retain the ordinary evidence rules
from ../SKILL.md and ../references/provenance.md: every visual finding cites
full-size before/after frames or crop.sh PNGs and their decoded pts_s, never just
a sheet/tile. Log actual judge spot-checks via inspected.sh and paste the actual
coverage-count.sh output; never claim coverage nobody read. Strong pointers,
named values and negative gatherer claims require the judge evidence described
in ../references/must-read.md and ../references/narration-evidence.md. Keep
Narration / user says separate from Screen shows. Unclear gestures need a slowed, narrated repro. Re-densify via dense-windows.sh up to source-fps.sh, with fresh paths
and the remaining wall-clock AND image-context budget. Budget expiry preserves
PARTIAL notes and exact unread windows. Debrief.py exits STILLS_READY for native
attachment handoff; do not use --presort in any mode. No read can be inferred from a
launch, exit code or helper text alone.

Before each dispatch the judge mints the window with `reader-policy.py window`
and uses only its window ID and opaque IDs; readers run with
`isolation: "worktree"`. After the reply, run
`t3-read-receipt.py <workdir> <window> <send.json> <findings.json>` from the
parent thread; it reads T3 itself, and no saved export is ever passed to it.
`T3_UNAVAILABLE`, `T3_SCHEMA_CHANGED` or `T3_READ_REFUSED` means no read counts; report it, do
not work around it. Follow ../references/t3-image-reader.md steps 3–7.
