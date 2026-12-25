# Video Gems Workflow

Before media work, route named model/subagent requests through [SKILL.md](../SKILL.md) § Subagent routing — named requests first.

Use this workflow when the user shares a YouTube URL, asks to extract gems,
or wants durable insights/takeaways from a video instead of QA findings.

## Route

| Input | Handling |
|---|---|
| YouTube URL (`youtube.com`, `youtu.be`, `yt.be`) | Run the full gems workflow |
| Local video path plus "gems", "insights", or "takeaways" | Run gems analysis on the local media |
| Local recording plus "QA", "bugs", or "findings" | Use `process.md` instead |
| Ambiguous "process this video" | Ask whether the target is QA findings or reusable gems |

## Already recorded?

Before any download or web fetch: if the source is a stream by a creator the stalker golem follows
(the channel in `ProgramArguments` of `launchd/com.golems.stalker-live-guard.plist`), look in the main
golems checkout's `docs.local/stalker-golem/<channel>-<date>-<time>/` (`LOG_DIR` in
`scripts/stalker/stalker-live-guard.sh`). If that stream has a folder, run `node "$SCRIPTS/stalker-receipt.mjs" <folder>`
(`SCRIPTS` is this skill's `scripts/`). It checks offline that `.stalker-completion.json` names that folder and
still matches `transcript.md`, `gems.md` and `digest.md`. On `RECEIPT OK`, work from those three; status
`published` counts too, since only the video clean-up is unfinished. On anything else, use only `transcript.md`,
and only after checking that it reaches the end of the stream; if it does not, continue below.
These files answer what was said. A request that needs frames still owes its frame reads: use `video.mp4` or
`video.ts` if it is in the folder, and download only if neither is.

## Execution Contract

All modes use visible T3 delegate_task readers pinned per SKILL.md § Execution routing (Gathering),
with t3_thread_send_attachments handing over admitted image bytes. See
[the reader contract](../references/t3-image-reader.md). No-dispatch qa-video-runner
or video-gems seats return NEEDS_READERS to their parent with complete ordered
window manifests. Without dispatch anywhere, stop with TOOLING FAILURE; no
single-reader or shell inference fallback. One judge connects the returned text.
The worker owns deterministic extraction and reader coordination in its own shell.
Never use --presort in any mode. The judge spot-checks <=2 full-size frames or crops per finding;
mandatory pointer/level evidence remains governed by SKILL.md.

Only when Etan **explicitly** asks for a **visible Gemini worker**, the lead opens a
Gemini worker using `agy --agent video-qa` (golems#563). That worker owns the
same loop in its own shell and views the images itself, like the runner. **Never open a terminal pane**
or type into another surface to run media tools; never `send_to` media commands.
If the selected profile has no shell, stop and ask the lead for the shell-enabled
pipeline profile (or `video-qa` for the explicitly requested visible route).

Long jobs use `run-step.sh <artifact-dir> <step> -- <command> [args...]`:
`logs/<step>.log`, `<step>.pid`, `<step>.exit` all live under the artifact directory's
`logs/`. Poll `.exit` via own Bash or agy `run_command`/`view_file`; require numeric
`0` and verify outputs before continuing. Read `.log` on failure. agy 1.2.14 has
no `command_status`/`send_command_input`; a launch return is not completion.
Use fresh step names/output directories for refinements. `video-qa` has no MCP
or delegation; return text to the parent for persistence and archival.

**Default mode: gems (or debrief/review)** — TRANSCRIPT-FIRST unless the exhaustive override below applies, default max(600, 24 × video minutes) seconds wall-clock budget; explicit --budget-seconds from the parent wins. Preserve transcript-derived debrief.md on budget/partial exits; absent visual reads stay NOT DETERMINED. Select ≤12 questions/claims/numbers/referenced-slide moments, at least two frames each: the start and midpoint of the containing transcript segment plus its preceding three segments (use all available when fewer than three precede it). Speech can lag the screen. Keep the ≤12-topic cap and the same deadline, but budget/count ≤24 initial frame reads and their call waves honestly. Never reduce a cue to one still to meet the budget; keep unfinished frames NOT DETERMINED. No blanket 30s coverage and no scene sweep unless the transcript references visuals. Dense 10 fps/re-densify behavior belongs to qa. Write root progress.txt at every phase and findings incrementally. The parent runs the runner in the background and reads progress.txt on delay questions.

### Small-text crop rule

**Gems and debrief/review:** a cue whose answer is small on screen gets a cropped read of the bracketed frames. Keep both start and midpoint frames and their decoded `pts_s`; select the same visible target region on each full-size frame from reader feedback or layout, never use oracle coordinates. Run `bash scripts/crop.sh "$FRAME" "$X" "$Y" "$W" "$H" "$CROP"` for each bracketed frame: `X`, `Y` are the top-left pixel coordinates, `W`, `H` are positive pixel width/height within that frame, and `CROP` is a fresh `.png` path in the run directory. Ask the reader to locate the region if its bounds are unknown. Send both resulting crops through the same reader route with the question, parent frame paths and decoded `pts_s`; preserve crop provenance in `frames.tsv`. Count these extra reads against the existing deadline. A crop without a successful read earns no evidence; exhausted budget or still unreadable text stays NOT DETERMINED.

## Visual-first exhaustive

Select **VISUAL-FIRST EXHAUSTIVE** for "full pass" / "full coverage"
(including "Full /qa-video GEMS pass"), "rigorous", "exhaustive", a
visual-reference/catalog goal, or a silent video (no audio, missing/empty
transcript). Do not run the ≤12-moment `debrief.py` planner for this mode; an
empty transcript is a mode switch, not a reason to end the visual pass.
"Full transcript debrief" alone requests the entire transcript, not exhaustive visuals.

1. Start one monotonic wall-clock deadline before setup; the same total budget
   includes extraction, readers, refinement and synthesis. Use the explicit
   parent deadline or max(600, 24 × video minutes) seconds. Display it.
2. Reuse existing frames and their decoded-PTS ledger. Otherwise run `coverage.sh`
   first, then `scene-cues.sh` and `dense-windows.sh` over visual changes; for a
   short silent clip sample the whole duration at 2 fps initially. Plan from
   metadata, not image loading. List every extracted frame in ordered batches.
3. Split across gatherer batches (debrief/review) or at least two image-reading helpers (gems), **at most six full-size
   frames per helper task, including adjacent-boundary overlap**. Create more
   tasks, never larger batches; schedule waves within the parent's concurrency
   limit and use a fresh helper context per task. This conservative cap borrows
   `visual-gather.py`'s `FIRST_BATCH_SIZE=6` (2,000-character per-call output cap):
   six 1280×720 stills are 5.53M raw pixels; six 2822×2160 demo frames are 36.57M.
   Raw pixels are not a token estimate or a guarantee of fitting context; shrink
   further for large crops or a failed/overflowed read, down to singleton tasks.
   Keep absolute paths in the parent's manifest. Give each helper opaque IDs
   (including the adjacent batch's boundary frame), mode and remaining deadline
   (SKILL.md § Execution routing owns role/model routing).
   Every helper receives **every full-size frame** assigned as an attachment and
   returns JSON only as specified in the [T3 reader contract](../references/t3-image-reader.md),
   with decoded `pts_s` in each readable finding and `NOT DETERMINED` for unread
   or unclear images. The parent derives coverage from the receipts and joins
   opaque IDs to the decoded ledger. The parent merges records
   by `(frame_id, pts_s)`, sorts by decoded timestamp, and collapses identical
   overlap records. Conflicting observations remain flagged for re-read, never
   silently overwritten. Compare merged reads with the complete extracted-frame
   manifest; list missing/unread IDs and unresolved conflicts as coverage gaps.
   A sheet, planned batch or pre-sort is not a full-size read. Dispatch-unavailable
   seats return NEEDS_READERS / TOOLING FAILURE with the unread IDs, never a self-read.
4. Read all extracted frames, including new refinement frames. Densify scroll,
   hover, tooltip and transition windows at 10 fps up to source fps, using fresh
   `dense-windows.sh` output directories; use decoded PTS for before/after claims.
   Repeat unclear windows within the remaining budget. A source-resolution limit
   may stay NOT DETERMINED after inspection; an unread frame may not.
5. While unread frames or resolvable windows remain and time remains, continue:
   dispatch/rebatch unread IDs as attachments to fresh visible children. Compact
   text findings and split smaller batches before context fills; context pressure
   alone does not authorize PARTIAL. Stop PARTIAL only on actual deadline expiry
   or a hard error (including failed reads/dispatch) or a spent wait budget; identify the cause, raw error
   path, unread IDs and remaining time. Never idle just to consume the budget.
6. End with `frames read N/N, helpers K, budget used X/Y s, gaps [frame IDs/conflicts or none]`, computed from actual
   reader receipts and elapsed wall-clock, plus pasted `coverage-count.sh` output.
   Planned frames and requested helpers stay separate from actual reads/completed
   helpers. Do not label an unexecuted plan COMPLETE. Preserve transcript-derived
   notes when a transcript exists; a silent source earns visual-only notes.

## Steps

1. Declare default transcript-first or visual-first exhaustive using the rule above.
   For exhaustive mode follow that section, then steps 7–9; steps 3–6 are the
   ordinary transcript-first path only. Create a session directory under `docs.local/qa-video/<slug>/` and set
   `WORKDIR` to it; set `SCRIPTS` to the qa-video skill's `scripts/` directory.
2. For YouTube, download metadata and **video** in your own shell; an audio-only
   download cannot provide visual evidence:
   ```bash
   yt-dlp --write-info-json --merge-output-format mp4 -o "docs.local/qa-video/<slug>/source.%(ext)s" "<url>"
   ```
   Use the actual downloaded video path. Local video needs no download.
3. In your own shell launch `bash "$SCRIPTS/run-step.sh" "$WORKDIR" gems -- python3 "$SCRIPTS/debrief.py" "$VIDEO" --workdir "$WORKDIR" --mode gems`.
   By default debrief.py calls no helper: it extracts the targeted stills, writes frames.tsv and exits `STILLS_READY` for you to view them; never use --presort in any mode; send stills as T3 attachments.
   Use a fresh workdir (source video/info.json and run-step logs are allowed); progress.txt covers every phase.
   Poll logs/gems.exit and inspect timing.json and actual outputs. A nonzero budget/partial exit still earns a transcript-only debrief.md when SRT exists; read it and report missing visual coverage.
4. Read the full transcript and plan.json; the English keyword planner ranks candidate moments across the duration, capped at 12 topics / 24 initial stills. `plan.json` preserves the topic anchor (`start`), `window_start_s`, `window_end_s` and `frame_times_s`; only candidates are scored, and unscored segments count toward the three-segment lookback too. Synthesize insights/opinions/numbers and warnings from the full transcript, including transcript-only material.
5. Send targeted moment-NN-start.jpg and moment-NN-midpoint.jpg stills as attachments
   to a visible child per window. Match IDs and decoded timestamps to frames.tsv;
   record native receipts. Never read them in the judge to plan the split. Keep
   absent/unclear observations NOT DETERMINED; no invented visuals.
6. Check that both decoded `pts_s` lie in `[window_start_s, window_end_s)`. An out-of-window frame does not earn coverage: refine inside the window or mark NOT DETERMINED. If the content is still unclear, choose a tighter ≤2 fps short window within the remaining computed total budget (or explicit parent deadline). Preserve each pass and citation. If unresolved or budget exhausted, report the limit.
7. Produce a structured gems note. Every section below is **required**, in this
   order; write `none found` under a section only after the search it describes.
   A note missing a section is incomplete, in every mode, including PARTIAL exits.
   Rows come from the transcript and the frames actually read; evidence the mode
   lacks (frames on a PARTIAL or transcript-first gap, speech on a silent video)
   is `NOT DETERMINED`, and the section names the unread spans it could not cover.
   - source title, URL, channel/speaker, and date if available
   - top gems with timestamps
   - **Set up early, paid off later.** Search the whole transcript and the frame
     reads for every tease, promise or "stay tuned" ("stick around", "at the end",
     "I'll show you", "more on that later", "we'll get there") and every early
     mention that comes back later. One row each: the setup's timecode and quote
     (plus frame if shown), then the payoff's timecode with its own evidence, a
     frame with `pts_s` and a transcript quote, or `no payoff found`. A payoff
     can be shown and not said: the promised thing appears on screen done, merged
     or live. A plain example used to illustrate a point is not a setup. Never
     invent a setup: if something is shown done with no earlier setup, write
     `no setup found` and list it under New products.
   - **New products introduced.** Every product, feature, service, integration or
     merged change the video introduces, announces or shows, even in passing or
     only as an example: name, timecode, transcript quote and frame with `pts_s`.
     Ask of every PR, repo, site and app on screen: is this new to the viewer? An
     item shown "as an example of something else" still gets its own row.
   - **Coming / watch list.** Everything the video says is coming. Look each item
     up upstream (PR, issue, release notes, docs) and give the link and its state
     on the lookup date; `not found upstream` is a valid row. With no lookup tool,
     write `not looked up` and the reason, never a guessed state.
   - direct action items
   - claims that need later verification
   - frame evidence references (full-size stills or crops with `pts_s` from frames.tsv)
8. Return text to the parent to run `brain_digest` on the full transcript/note,
   then `brain_store` the
   structured gems with tags like `["video-gems", "<topic>", "<source>"]`.
9. If heavy raw media or transcripts should be kept, route them through
   `/drive-filing` (§ Archive a heavy artifact) and record the Drive location in the note.

## Evidence Rules

SKILL.md § Evidence Rules applies here too; details in
[provenance.md](../references/provenance.md). For gems that means: cite the
full-size still or a `scripts/crop.sh` crop, never a tile alone; log each still
you view with `scripts/inspected.sh` and paste `scripts/coverage-count.sh` as
the coverage line; keep what the speaker says apart from what the screen shows
(a spoken claim about a slide is not proof of the slide). A helper or parser
failure is reported as `TOOLING FAILURE` with the raw output path, never as
"no screenshots".

## Failure Handling

BrainLayer persistence is mandatory. If `brain_digest` or `brain_store` fails:

```text
BRAINLAYER UNAVAILABLE — video gems were not persisted.
Raw output saved to docs.local/qa-video/<date>-<title>.md.
Retry brain_digest/brain_store after the MCP is healthy.
```

Do not silently skip persistence or claim the gems are durable until BrainLayer
or Drive storage has succeeded.

## Notes

- Exa or web search can be used only as a scout for whether a video is worth
  deep extraction, and for the upstream lookups of the Coming / watch list.
  The full gems workflow uses the actual transcript and frames; lookup results
  stay marked as upstream evidence, apart from transcript and frame evidence.
- For batches of 5+ videos, scout first, then run the full workflow on the top
  candidates.
- QA and gems share media tooling, but the analysis target differs: QA looks for
  bugs and UX issues; gems looks for durable knowledge.
