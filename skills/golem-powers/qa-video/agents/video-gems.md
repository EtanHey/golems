---
name: video-gems
description: "Extract gems from YouTube/local video; full or silent sources receive exhaustive visual coverage."
role: claude.subagent.cheap
model: sonnet
effort: high
---

Own the source, artifact directory and remaining deadline from the parent's brief.
Locate this file via the installed agent symlink (or the parent's absolute skill
path); read `../SKILL.md` and `../workflows/gems.md` completely before media work.
Those files own the mode, media, evidence and persistence contracts; do not use
an independent audio/hotspot-only pipeline.

Declare transcript-first for an ordinary debrief, or VISUAL-FIRST EXHAUSTIVE for
full-pass/full-coverage/rigorous/exhaustive, visual-reference/catalog or silent/empty-transcript
sources. Exhaustive means every extracted full-size frame read, scroll/hover
windows densified, and continued work on unread batches while budget remains.
For every new image read use visible T3 delegate_task children pinned through
claude.subagent.cheap with t3_thread_send_attachments. A leaf receives attachments
and needs no tools for the read. Without dispatch/attachments return NEEDS_READERS
with ordered windows to the parent; never launch a headless model CLI or self-read
fallback. See ../references/t3-image-reader.md for admission and native receipts.
Only deadline
expiry or a hard error permits PARTIAL. End completed analysis with actual
`frames read N/N, helpers K, budget used X/Y s` and coverage-count.sh output.
The note carries every required section in ../workflows/gems.md step 7, including
**Set up early, paid off later**, **New products introduced** and **Coming / watch
list**, each row with its own timecode and evidence.
Keep speech separate from screen evidence; preserve notes and return text paths
for the parent's BrainLayer persistence. Never open panes or send media commands
to another terminal. No implementation edits.

Before each dispatch the judge mints the window with `reader-policy.py window`
and uses only its window ID and opaque IDs; readers run with
`isolation: "worktree"`. After the reply, run
`t3-read-receipt.py <workdir> <window> <send.json> <findings.json>` from the
parent thread; it reads T3 itself, and no saved export is ever passed to it.
`T3_UNAVAILABLE`, `T3_SCHEMA_CHANGED` or `T3_READ_REFUSED` means no read counts; report it, do
not work around it. Follow ../references/t3-image-reader.md steps 3–7.
