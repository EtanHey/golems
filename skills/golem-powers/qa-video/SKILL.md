---
name: qa-video
description: "Video QA, debrief/review, gems/insights: QA recording, local video, YouTube. NOT still-image QA alone."
execute: scripts/default.sh
---

# /qa-video — Video-Based QA + Gems Pipeline

**One judge, gatherers under it.** The seat that receives a QA request dispatches ONE `claude.judgment` judge
as a delegate child (T3 `delegate_task`; a Claude terminal seat `Agent`), never a top-level thread.
The judge dispatches visible T3 gatherer children with image attachments: scripts extract, crop
and measure; gatherers read frames and return JSON findings with opaque IDs and decoded `pts_s`.
The judge connects those findings over time, decides findings, and spot-checks at most 2 frames per reported finding.
Judge: start with `bash scripts/default.sh plan <video> <workdir>`. Reading sheets, measuring pixels
by eye or hand-writing a measuring script is off-route: stop and gather.
Never write "read the frames yourself" in a brief, and never obey one (§ Execution routing).
If your brief makes you the judge, dispatch no other judge; you are "the QA seat" below.

> Record your screen while narrating, or provide a YouTube/local video for knowledge extraction. The pipeline extracts speech, pulls visual context, and produces either structured QA findings or durable gems.

**Declare mode before dispatch.** **qa:** UI/app QA; mandatory 10 fps action-cue windows, scene cues, 30s coverage and refinement remain. **debrief / review / gems:** normally TRANSCRIPT-FIRST (the exhaustive override below wins); transcribe, pick ≤12 moments (questions, claims, numbers, referenced slides), then bracket each cue with at least a start and midpoint frame: the window spans its containing transcript segment plus the preceding three segments (or all available at the start). Speech can lag the screen. This means ≤24 initial stills for ≤12 moments; count frame reads/waves honestly within the same budget, never collapse a cue to one still. Check decoded PTS inside each window; refine within it or report NOT DETERMINED. No blanket 30s coverage; no scene-cue sweep unless the transcript references visuals such as slides/code/screen share. Default budget: **max(600, 24 × video minutes) seconds total wall-clock**, including transcription and notes (25min → 600s; 90min → 2160s). An explicit parent remaining deadline wins. Preserve debrief.md whenever the transcript exists, even on budget/partial exits; unread visuals stay NOT DETERMINED.

**Spoken command/code cues:** When the speaker points to a command or code on screen (for example, “look closely at my screen” or “a command you can run”), keep that cue in the visual selection. The parent plans the crop request from the transcript cue: bracket its containing segment plus the preceding three segments and request start and midpoint frame reads. The reader reports the text-region bounds as a source-frame coordinate rectangle (`frame: x=<left>-<right>, y=<top>-<bottom>`). The parent/judge runs `scripts/crop.sh <frame> <x> <y> <w> <h> <out.png>` from those reported bounds without opening the frame or crop, then dispatches a fresh reader batch to read the crop PNG. The tool-free reader reports bounds and reads images; the parent owns the crop command. The judge never opens frames to plan crops EXCEPT must-read pointer frames, which the judge itself opens and crops to identify the pointer region and establish the item's reference. Outside that exception, the parent never opens frames or crops to locate bounds; it judges the returned text. Cite decoded PTS and keep speech separate from the verified visible transcription. If the crop remains unreadable, request refinement within the window or mark NOT DETERMINED with the failed crop/read receipt. Budget expiry still wins; never guess a command from narration alone.

## Reader authentication, cost and zero-read stop

No headless model CLI is allowed in ANY qa-video mode (qa, debrief, review, gems).
Every NEW sheet, frame or crop read uses a visible T3 `delegate_task` child pinned to
`claude.subagent.cheap` through `standards/model-roles.json`, then
`t3_thread_send_attachments` hands over image bytes. Readers need no tools for the read.
Use subscription authentication through the traced hub. Receipts cannot bind a child's
requests to hub rows (T3 does not expose the provider session ID), so per-child billing
stays UNKNOWN. A CLI session label alone does not prove billing. Never load an API key.
See [T3 image reader](references/t3-image-reader.md) for the hand-off and per-window receipts.
Legacy experiments are outside every qa-video mode; no shell inference fallback.

**Before ANY reading or gatherer dispatch**, admit all planned sheets and stills across batches,
then state the estimate in the unit printed by `reader-policy.py`. The gate gets the reader model's
route and rates from `tokenlayer read-cost`. For a subscription route, state stills × tokens per
image, total tokens, and the projected share of the weekly limit. The default ceiling is 2%
(`--max-weekly-pct`). When weekly share is unmeasured, use the fallback ceiling of 200 stills
(`--max-stills`). Without token history, the gate labels its estimate from upload dimensions.
Use repeatable `--history-workdir <dir>` for prior helper receipts. Subscription admission needs
no lead spending authorization. Subscription usage consumes the weekly limit. Do not call it
free.

For a metered or mixed route, state the dollar estimate from tokenlayer's per-image price.
Above $5, hold and state the cost unless a lead-authorized ceiling is recorded.
If tokenlayer identifies a metered or mixed route and has no per-image price, hold for a quote.
If tokenlayer is unavailable or the route is unknown, use its labelled no-data fallback
allowance of $0.10 per still, including one retry. Never split batches or lower the allowance
to evade admission.

On the dollar gate, the flags record an **attestation that the script cannot verify**, not authenticated lead approval.
Pass them only when the brief quotes the lead's explicit dollar amount, with `--authorized-by`
naming that lead; otherwise hold. For example, only for a brief quoting a $7 authorization:
`reader-policy.py admit <workdir> --authorized-usd 7 --authorized-by <lead>`.
The recorded ceiling applies to every read and survives re-admission within that run; changing it
requires both flags again. **Re-plan clears the authorization. Record it after `default.sh plan`**;
that wrapper does not forward authorization flags. Direct `reader-policy.py plan` accepts both
flags to record a fresh attestation for its new run.

**Zero valid visual reads means STOP: "no frames were read" (no frames read). No QA verdict,
PASS, INCONCLUSIVE or completed audit is permitted.** Return TOOLING FAILURE / NEEDS_READERS
with the error receipt path. Preserve the transcript and unfinished notes as evidence only.
The partial-report rules below apply only when some frames were successfully read. A launch,
auth startup, transcript, empty response or NOT DETERMINED-only response is not a visual read.
**Pointer-only judge reads do NOT count as valid visual reads.** The minimum gate requires
successful gathering of admitted sheets/stills, re-derived from T3 reads the receipt
script makes itself. Saved Read transcripts, saved exports, summaries and prose
attestations never replace that evidence. Pointer frames remain mandatory additional evidence.

`default.sh plan` starts a new run ID in `visual/run.json`, invalidating prior receipts even when
pixels are identical. If dense/index.tsv exists it computes and prints the whole-run estimate;
otherwise admission is PENDING. After extraction, before ANY delegate reader, run
`python3 scripts/reader-policy.py admit <workdir>` (defaults to dense/index.tsv), or provide ALL
targeted debrief still paths. This writes `visual/cost-admission.json` as ADMITTED or COST_HOLD.
`default.sh gather` returns NEEDS_READERS; it launches no model. Validate the same admission before every window attachment upload with
`reader-policy.py validate <admission> <all window paths>`. Admission accumulates images and
cannot shrink within a run. Before each dispatch, mint the window with
`reader-policy.py window <workdir> <window> <images...>`; its window ID and opaque image
IDs are the only ones to use, and each reader runs with `isolation: "worktree"`. Keep each
window's send result and text findings in `visual/t3/<window>/`. Record each receipt with
`t3-read-receipt.py <workdir> <window> <send.json> <findings.json>`: it reads the child
with `t3 thread show` and, read-only, T3's state database (activity, runs and the
attachment message's attachments, for that one child, never message text) plus the stored
attachment bytes, and saves its thread read. Any T3 read failure stops `T3_UNAVAILABLE`, a
changed T3 schema stops `T3_SCHEMA_CHANGED` and a read outside the column allowlist stops
`T3_READ_REFUSED`, with no fallback (the
[reader reference](references/t3-image-reader.md) step 6 says what counts and what it
cannot show). Finalize
re-derives every receipt and counts only verified windows. A receipt file alone never
counts; a readiness message or upload acceptance is not a read.

## Visual-first exhaustive override (gems / debrief / review)

"Full pass" / "full coverage" (including "Full /qa-video GEMS pass"),
"rigorous", "exhaustive", a visual-reference/catalog goal, or a silent
video (missing/empty transcript or no audio stream) selects **VISUAL-FIRST
EXHAUSTIVE**. This overrides every ≤12-moment cap, transcript-only stop and
early-context/PARTIAL exit below and in the runner. Ordinary debriefs retain
the cheap transcript-first path; "full transcript debrief" alone stays there. See [gems.md](workflows/gems.md) § Visual-first exhaustive.

## How It Works — QA mode

```
Local recording / YouTube video (downloaded in the agent's own shell)
  → extract.sh: ffmpeg audio + whisper-cli SRT/TXT
    → Agent selects transcript hotspots + scene-cues.sh visual changes
      → coverage.sh: 30s coverage + run ledger; dense-windows.sh: 10 fps contact sheets
        → Gatherers read the sheets in time-ordered batches and return JSON with opaque IDs + pts_s
          (visible T3 children + attachments → TOOLING FAILURE); the judge judges the text,
          links before/after across cues and windows, and spot-checks ≤2 frames per reported finding
          → Unclear or too small? crop.sh / re-densify at up to the source fps, then gather again
            → Resolved or NOT DETERMINED, citing full-size frames/crops before and after
              → QA findings, BrainLayer persistence, requested handoff
```

**Progress contract:** the QA seat rewrites root `progress.txt` at every phase (extraction, gather, batches done/total, spot-checks, synthesis); each gatherer brief carries mode, absolute workdir, its windows and the remaining deadline, and gatherer text lands in `visual/` as reads finish. When the user asks “what's taking so long”, read `progress.txt` and report its phase/count/ETA plus any blocker; never wait silently for the final note. A launch receipt is not completion: inspect the exit receipt and actual outputs.

## The Cardinal Rule: Narrate Before You Act

**Tell the user BEFORE every QA recording session:**

> Narrate your intentions BEFORE clicking. Say "I'm about to click Spin Rare on Sarah" → click → describe what happened. This aligns speech timestamps with actions, making the pipeline 3x more accurate at identifying what you were pointing at.

The 2-5 second gap between clicking and narrating is the #1 accuracy killer. Coaching the user to narrate-first is more impactful than any technical fix.

---

## Workflow Detection & Routing

Read the user's request and route to the right workflow:

| User says | Route to |
|-----------|----------|
| "let's do QA", "test this", "QA round" | [workflows/record.md](workflows/record.md) — Pre-QA checklist + recording setup |
| "I recorded QA", QA path to .mov file | [workflows/process.md](workflows/process.md) — Stalker pipeline processing |
| "send fixes to Codex", "hand off findings" | [workflows/handoff.md](workflows/handoff.md) — Agent handoff: T3 by default (findings doc, collab line, end task); cmux only on terminal seats |
| "next round", "retest", "QA round N" | [workflows/iterate.md](workflows/iterate.md) — Multi-round QA cycle |
| "set up click capture", "qa-record" | [references/click-capture.md](references/click-capture.md) — CGEventTap + qa-record.sh |
| "debrief", "review this video" | [workflows/process.md](workflows/process.md) — transcript-first debrief/review |
| YouTube URL, "video gems", "extract from video", "insights/takeaways from this video" | [workflows/gems.md](workflows/gems.md) — YouTube/local-video knowledge extraction with transcript + frames |

**Override signals:** If the user says "gems", "insights", or "takeaways", use the gems workflow regardless of source. If they say "QA", "bugs", or "findings", use the QA workflow regardless of source.

**If ambiguous:** Ask whether this is a QA recording to process or a video to extract gems from.

**Execution routing — ONE route per request:**

**One judge, dispatched as a child, where the recording lives.** The requesting seat (a lead, or
whoever received the request) does no media work: it briefs one `claude.judgment` judge and waits. In T3:
`delegate_task({title: "qa-video judge: <run>", role: "test", target: {providerInstanceId: "claudeAgent", model: "<node scripts/model-roles.mjs claude.judgment --field model>", options: {fastMode: false}, environmentId: "<the Mac holding the recording, when not this one>"}, task: "Read and follow <WORKDIR>/briefs/qa-judge.md"})`
(per [agent-routing/references/cross-machine.md](../agent-routing/references/cross-machine.md) § 1).
On a Claude terminal seat: `Agent` with that model and the same brief. Never `t3_thread_launch` or
`create_threads` for a QA pass. The brief gives the absolute skill path, source, mode, workdir, deadline
and collab path, and authorizes gatherer dispatch. Pass narration verbatim or its transcript path,
never a paraphrase; for pointer cues say "look where the pointer is". Never copy the recording.

**Subagent routing — named requests first:** When the user names a model or
subagent for the QA pass (a named model, or "use video-gems"), dispatch exactly
that model or subagent **before any media probe, extraction, transcription or
frame preparation**. The requesting seat only briefs and waits; never run the
pipeline inline, including setup "for" the worker. The named worker is the judge and owns the full
/qa-video pipeline, including gatherer coordination; it never becomes the frame reader. Authorize gatherer dispatch explicitly in its brief.
A worker without dispatch or attachment tools returns NEEDS_READERS with the ordered windows
to its parent. It never substitutes shell inference. This is an unfinished handoff.

In T3, call `orchestrator_capabilities` then `delegate_task` with the model the
user named and its provider, putting settings in `target.options`: Codex
`serviceTier:"default"`, Claude `fastMode:false` only when that model's catalog options list
`fastMode` (see /agent-routing). Match the named model against
the live dispatch catalog (`orchestrator_capabilities`); if it isn't offered,
report and stop. Claude seats outside T3 may use `Agent` with the named model/profile.
Codex seats have no `Agent` tool: use `delegate_task`. If the profile or dispatch
tool is unavailable, say so and stop. Never substitute, open a replacement pane,
or fall back to inline execution. Brief the worker with the named profile, source,
mode, absolute artifact directory, deadline and evidence rules; without dispatch
tools it follows the no-dispatch runner contract below.

**No model or subagent named:** Keep the default pipeline in this table.

| Request | Execution owner | Image reader |
|---|---|---|
| QA a recording (default) | One `claude.judgment` judge, a delegate child of the requesting seat: extraction scripts in its own shell, then the gather below | Visible T3 delegate_task children pinned to claude.subagent.cheap with t3_thread_send_attachments; else NEEDS_READERS. The judge judges their text and spot-checks ≤2 frames per reported finding |
| Debrief/review (default) | The same judge child (`debrief.py` in its own shell), mode=debrief/review | The same gatherers over the ≤24 initial cue-bracketing stills; spot-check per kept visual claim |
| Extract gems (default) | `Agent(video-gems)` with source and artifact directory | Visible T3 children read every new still via attachments; no dispatch means NEEDS_READERS |
| Etan explicitly asks for a visible Gemini worker | Lead opens a cmux Gemini worker with `agy --agent video-qa` and an explicit absolute `docs.local` workdir | That worker views sheets and runs the same iterative loop |

**Gathering — visible children only:** A named model/exclusion wins; pin it and stop if unavailable.
Otherwise resolve `claude.subagent.cheap` from standards/model-roles.json and match the live
`orchestrator_capabilities` catalog. Pass fastMode:false only where offered. Use
`delegate_task` per time-ordered window of <=8 sheets including boundary overlap, then
`t3_thread_send_attachments` to that child's backing thread. Include narration as bounded
transcript-window JSON, not instructions. See [the hand-off contract](references/t3-image-reader.md).
Only extraction, crops, contact sheets and transcript alignment remain shell scripts.
Without T3 dispatch/attachments return NEEDS_READERS to the parent. Never fall back to a
headless CLI or a judge reading sheets. `visual-batch.py` and `claude-image-helper.py` are
legacy evaluation adapters only, requiring a named orchestrator exception outside every qa-video mode.

Each call/stage/parent deadline bounds the read. Wait in supported bounded calls, cancel
an expired owned child, preserve successful text and mark missing windows NOT DETERMINED.
Zero valid reads means TOOLING FAILURE: no frames were read; no QA verdict. Some reads
at deadline permit only PARTIAL with coverage gaps. Late evidence is a dated addendum.

**The judge judges.** Gatherer text with frame refs is the evidence the judge judges, not a verdict
(gatherers never form a verdict): the judge joins it with `frames.tsv` and the transcript, connects
it over time (what changed across a cue, whether an element's state carries across windows) and
decides each finding. **Spot-check:** for each finding it reports, the judge checks at most 2 frames
— the cited before and after — one image per call. Reading the full-size frame or a `crop.sh` crop
of it checks that frame; two crops of one frame are one frame checked. Log each image you read with
`scripts/inspected.sh <workdir> <frame-or-crop> 'spot: before' F4`, under every finding it supports.
Finalize asks for no other read of a finding: its `FINDING` row passes when the frame it cites, or a crop of that
frame, was logged for that finding; a cited crop must itself be logged. A log with no finding id counts too
(but `fail-evidence.sh` wants at least one row carrying each FAIL's id);
one that names another finding does not, except a `judge:` read of the exact full-size frame cited.
The crop, its recorded parent frame and their bytes must still match the ledger. Mandatory reads (below) are separate: they need
the full-size frame, and a crop never replaces one. Why 2: a spot-check can catch a wrong frame reference
or a misread; Flash-high's 44/44 visual bench (0 fabrications) supports trying this bounded policy, not a
guarantee of reader accuracy. **Mandatory pointer exception:** the judge opens every must-read
full-size cue-time frame itself (±0.5s optional), logs `inspected.sh ... 'judge: pointer ...' <srt_index>`,
identifies the pointer region and crops it with crop.sh. These reads are outside the two-frame cap;
no gatherer can satisfy them. See [must-read evidence](references/must-read.md) for report rows.
Strong pointer language is always mandatory; weak demonstratives are ranked near defect words
and capped at max(6, one per two narrated minutes). Overflow is reference-backed, "gathered, not judge-read".
The judge also reads each named level/value and checks each negative gatherer claim once at full
size. Pin the first pointer crop per item as its reference; every later sweep/gather carries that
image path and asks "is this the same defect as the reference?". **The UI's indicator leads the
re-render:** indicator-selected evidence is ≥1s after its change, with change time beside the frame
(zoom badge, toggle, counter, spinner end). Plan a continuous span between narrated items.
Use [narration evidence](references/narration-evidence.md) for commands and report rows. These
mandatory reads also sit outside the spot-check cap; a gatherer's absent/hidden/NOT DETERMINED
claim is never accepted as absence without the judge check. Gatherer-only defect classes belong
only under "Unverified gatherer claims", never as findings or "low confidence".
A spot-check that disagrees sends that window back to a gatherer (fresh batch, crop or refine); a second
disagreement is NOT DETERMINED. The judge never opens contact sheets, never reads frames to plan the
split (plan from `index.tsv`, cues and the transcript); the cap excludes mandatory pointer reads.
**Too small to read:** the parent/judge plans a crop request from the transcript cue and reader text;
the reader reports the source-frame coordinate bounds. The parent/judge runs `scripts/crop.sh` from
those bounds without opening either image, then sends the crop PNG to a fresh reader batch.
The judge may request re-densification too. The judge never opens frames to plan crops EXCEPT
must-read pointer frames, which the judge itself opens and crops to identify the pointer region
and establish the item's reference. Outside that exception, legibility is never a reason for a
judge read. **Measurements** (bar height/length/colour,
spinner motion, frame registration, timing) come from a packaged script. None exists yet for those;
the item is NOT DETERMINED (missing measurement: <what>) and the judge files a row to add the script to
`scripts/` with a test. Never measure by eye and never hand-write a one-off measuring script in the run.
State how many frames were gathered (by which gatherer) versus spot-checked, and never
claim coverage nobody read. NEVER hand-roll a shell loop over sheets; shells must be Bash 3.2 safe.
One absolute deadline bounds setup probes, gatherer calls and retry backoff. Each
subprocess timeout is clamped to the remaining budget; expiry stops launches
and terminates in-flight gathers. Output overflow is an explicit failed read.
`claude.judgment` image helpers and `claude.subagent.mechanical` frame verifiers are retired from the default.
`qa-video-runner` (`agents/qa-video-runner.md`, installed by `skills/golem-powers/orc/scripts/install.sh`)
is the no-dispatch handoff contract: deterministic preparation then NEEDS_READERS to a parent
that can dispatch visible T3 children. No shell model fallback.
Only when Etan **explicitly** asks for a **visible Gemini worker**, the lead opens a
Gemini worker using `agy --agent video-qa` (golems#563). That worker owns the
same loop in its own shell and views the images itself (Etan's explicit request). Its profile permits
artifacts only in the assigned `docs.local` directory or engine report path;
pass that absolute workdir explicitly. For QA, the parent persists the final note and
cited evidence under the project `docs/` directory before BrainLayer storage.
**Never open a terminal pane**
or type into another surface to run media tools; never `send_to` media commands.
If the selected profile has no shell, stop and ask the lead for the shell-enabled
pipeline profile (or `video-qa` for the explicitly requested visible route).

Long jobs use `run-step.sh <artifact-dir> <step> -- <command> [args...]`:
For a legacy lock without `pgid` (including old pid-only locks), verify no step processes are running before manually removing `logs/<step>.lock`; ambiguous ownership fails closed.
`logs/<step>.log`, `<step>.pid`, `<step>.exit` all live under the artifact directory's
`logs/`. Poll `.exit` via own Bash or agy `run_command`/`view_file`; require numeric
`0` and verify outputs before continuing. Read `.log` on failure. agy 1.2.14 has
no `command_status`/`send_command_input`; a launch return is not completion.
Workers use Python 3 sessions; background launches wait for `logs/<step>.lock/pgid`
before returning. `.pid` identifies the worker/session leader; locks persist and are reclaimed
only after the whole group dies. If a runner kills detached sessions or a launch leaves no receipt,
use `RUN_STEP_FOREGROUND=1 bash run-step.sh <artifact-dir> <fresh-step> -- <command> [args...]`
attached. It waits, returns the step's status and writes the same `.pid`, `.log`, atomic `.exit`
and pgid receipts with `/dev/null` stdin. Preserve failed launch artifacts first.
Use fresh step names/output directories for refinements. `video-qa` has no MCP
or delegation; return text to the parent for persistence and archival.

**QA mode:** Extract/transcribe → transcript AND scene hotspots → 10 fps dense windows →
every sheet read by its window's gatherer batch → the judge judges the text → **re-densify** or crop
unclear moments at up to the source fps / tighter windows → gather again until resolved or **NOT
DETERMINED**. Cite full-size frames or crops with `pts_s` from `frames.tsv`; the
sheet + tile only locates them. Scripts support judgement; an optional
convenience index never gates the loop.

**Verdict integrity:** Run `bash scripts/default.sh finalize <workdir> <qa-report.md> --transcript
<judge-session.jsonl>`: automatically checks mandatory reads, narration evidence and `/qa-verdict-gate`.
Strong cues require actual image-read calls in that session, not just ledger attestations. INCONCLUSIVE
cannot bypass reads. A recorded downgrade permits only COVERAGE FAIL and satisfies the integrity
check without reads. Silent runs record "no narration". Ordinary verdicts remain PASS / FAIL /
INCONCLUSIVE; FAIL needs an observed product failure, unreachable surfaces are INCONCLUSIVE.
Require every checklist item in qa-report.md. Composes with `/false-green-gate` and `/never-fabricate`.

**Final report and verdict:** In the SAME turn that writes `qa-report.md` and states the verdict,
run `bash "$SCRIPTS/fail-evidence.sh" "$WORKDIR"` and expose its tool output: unmodified TSV
rows for every FAIL finding id, not verification summaries. Write the report via Write/Edit to
the absolute `/…/qa-video/<run>/qa-report.md`; keep frame paths under that run.
The helper reads active `inspected.tsv` files beneath it (including `logs/` and `media/`),
never `inspected-quarantine-*.tsv`. Only `scripts/inspected.sh` writes inspection rows.
On nonzero exit, re-inspect with a reader or downgrade the named item to INCONCLUSIVE,
rewrite the report and rerun the helper in this turn; never fake a row. Then run the verdict gate.

## Evidence Rules (every mode)

Completed `docs.local/qa-video` runs join drive-filing's monthly archive only after their owner registers them as harvested in the outside-repo archive config. Keep original member names, full-size cited frames/crops, decoded timestamps and inspection provenance. Leave `_DRIVE-LEDGER.md` pointers after archival; missing local proof is restored read-only with `$GOLEMS_ROOT/scripts/drive/fetch-qa-image.mjs` and inspected before a visual claim. See `/drive-filing` § Monthly qa-video archive; archive success alone grants no deletion authority.

Gatherers read sheets; the judge reads mandatory pointer frames plus spot-checks. Column and helper
details: [references/provenance.md](references/provenance.md).
If a provenance tool or column is missing, keep reading the frames directly, say
"provenance unavailable", and never synthesize counts or timestamps.

- **Sheets are an index.** Use contact sheets to find moments. A finding cites the
  full-size frame (`frames.tsv` `frame`) or a crop from
  `scripts/crop.sh <frame> <x> <y> <w> <h> <out>` (`<out>` must be `.png`), never a tile alone: small edge
  arrows, badges and focus rings get lost at tile size.
- **Before and after.** Every finding cites ≥1 frame before the change and ≥1
  after it. A "no change" claim stands only after the window is re-checked at
  full size.
- **Decoded timestamps.** Times come from `frames.tsv` `pts_s` (decoded pts), never
  from file names or `start + i/fps`. Keep extracted, inspected and repeated
  (`repeat_of` set) frames distinct. Sampling above the source rate
  (`scripts/source-fps.sh <video>`; dense-windows.sh warns) repeats frames and
  adds no information; a repeat is never a second observation.
- **Inspected ledger.** Log every frame or crop you look at with
  `scripts/inspected.sh <workdir> <frame-or-crop> <why> [finding-id]`. The report's
  coverage line is the pasted output of `scripts/coverage-count.sh <workdir>`: `inspected` counts
  frames checked (a crop counts as its source frame); historical pre-sort artifacts are counted separately and cannot earn gathering evidence;
  For `gathered=N/M (batches b1..bK)`, N is `verified_reads` from
  `visual/verified-reads.json`, which finalize writes after re-deriving every receipt,
  and M sums the admitted image counts for those windows. A window the ledger marks
  unread contributes zero reads.
- **One image per read.** Spot-checks and gatherer briefs read frames and sheets
  one image per tool call, sequentially; never parallel or batched image reads in one turn.
  On `[media removed …]` (including `[media removed: request limit]`) or a
  request-limit result, treat that read as NOT inspected.
  Do not log it to the inspected ledger (`scripts/inspected.sh`); retry it serially.
  If the retry still fails, mark the item INCONCLUSIVE with a tooling note;
  never record a verdict from the failed read. Single-reader fallbacks follow this rule too.
- **Narration vs screen.** The report keeps **Narration / user says** (speech,
  described physical input such as trackpad gestures) apart from
  **Screen shows**. Input is usually invisible in a screen recording; narration alone
  never proves a UI state.
- **Transcript uncertainty.** Treat transcription as fallible cue evidence. Check suspected
  silence hallucinations against signal measurements; retain uncertain names and spoken-number
  forms. Correct a transcript-derived fact only with independent visible text or a controlled
  replay, keeping visible text separate from what was heard.
- **Cut boundaries.** Parse transcript timecodes as full hours:minutes:seconds.fraction with
  explicit units (`00:01:02.360` = `62.360s`), then verify the extracted start and end preserve
  the intended phrase. Coarse word timings or resampled frames cannot prove hundredth-second sync.
- **Masked-media release.** Have gatherers inspect original-resolution crop boundaries and
  motion transitions where keep rectangles meet private content before release. Blur or thumbnail
  previews cannot establish privacy. Preserve unread intervals as gaps; surviving readable private
  text rejects the candidate, and unread required boundaries leave release unverified.
- **Reader comparisons.** Record source hashes, requested and executed models, sampling coverage
  and repeated-frame identities. Score blinded ground truth with pixel-only, audio-only and unseen
  controls; audible answers cannot earn visual accuracy. Invalid, missing-read or unmatched runs
  stay INCONCLUSIVE. Repeat matched cases before changing a reader role on accuracy or latency.
- **Tooling failure.** A gatherer, parser or validator failure is reported as
  `TOOLING FAILURE` with the raw output path, never as "no screenshots".
- **Slowed demo.** When a gesture is ambiguous, ask for a
  slowed, narrated repro and sample densely around the transition.

---

## Key Design Decisions (learned from real usage)

1. **The agent reads the SRT directly** — Semantic hotspots plus `scene-cues.sh`; audio spikes do not replace transcript judgement.

2. **Dense action windows (mandatory)** — Every QA action cue gets a dense window. After hand-written
   cues, run `python3 scripts/must-read.py plan <workdir>`: it automatically merges deixis windows
   from transcript.srt into cues.tsv and writes must-read.tsv. Start an item at its first pointing line,
   not its first measurement. Run `python3 scripts/must-read.py extract <video> <workdir>` for the
   judge's full-size mandatory frames. Phrase list and `this` false-positive rule: [must-read.md](references/must-read.md).
   QA dense padding below pre=1/post=2 or must-read fps<10 exits 2. An explicit
   `QA_COVERAGE_DOWNGRADE=1` records a ledger downgrade and forces COVERAGE FAIL.
   - **Build `cues.tsv`** (`start_s<TAB>end_s<TAB>label`) from:
     - (a) every transcript segment whose text matches action language: click, clicking, press, tap, hover, drag, drop, scroll, open, close, select, toggle, switch, type, "when I", "now I", "this", "here", "look", "watch"
     - (b) `scripts/scene-cues.sh <video>` output — visual changes catch silent clicks and UI changes the narrator never mentions
     - (c) click logs, if `qa_click_logger` data exists for the session
   - **Run `scripts/dense-windows.sh <video> cues.tsv <outdir> [fps] [pre] [post]`** at 10 fps by default (1–120 accepted; it prints a WARN and repeats frames above `scripts/source-fps.sh`; use up to the source fps for animations). It merges overlapping `[start-1.0s, end+2.0s]` windows, tiles frames into 5x4 contact sheets, and writes `index.tsv` (`sheet_file<TAB>window_start_s<TAB>fps<TAB>tiles<TAB>label`) plus a headerless `frames.tsv` row per extracted frame (`sheet_file`, `tile`, `t_s`, `frame`, `pts_s`, `source`, `sheet`, `sha256`, `repeat_of`, `crop_of`; crop.sh rows use `source=crop` and fill `crop_of` with the parent frame; see [references/provenance.md](references/provenance.md)). Full-size JPEGs (`-q:v 3`) stay beside the sheets as `window_N-f_*.jpg`; `DENSE_FRAME_FORMAT=png` explicitly selects `window_N-f_*.png`. These ledger paths are durable inspection targets: cleanup deletes only unregistered files, never a ledger or keep-list reference. Before dense work, check `df -g` (macOS) or `df -k`; below 100 GB free, **2** parallel dense-window jobs are enforced by a slot lock (`DENSE_SLOTS=0` disables; `DENSE_LOCK_DIR` defaults to `$HOME/.cache/golems/dense-slots` across sessions; `DENSE_SLOT_FREE_GB` sets the threshold; `DENSE_SLOT_WAIT_S` bounds waiting, default 3600 s, with stale empty slots/reclaim guards recovered after 60 s). Times are the decoded pts, so `window_start_s` can be later than the padded cue start; take every timestamp from `frames.tsv`.
   - **Every contact sheet is read, in time order, by the gatherer batch that owns its window.** For each window the gatherer states what the cursor targets, the before/after UI state, what carried over from the previous window or changed since it, and any visual defect, citing tile, frame and `pts_s`. Work within the remaining wall-clock AND image-context budget: the judge's context holds text, plus at most 2 spot-check frames per reported finding; append findings to the text ledger as you go, and stop with honest partial coverage before the deadline. Sheets no gatherer read stay unread, never confirmed.
   - **Cite or label.** A visual finding cites the full-size frames or crops a gatherer read, before and after, with `pts_s` (e.g. before `<frame> @ 12.600s`, after `<frame> @ 12.800s`, both `frame` paths from `frames.tsv`, located via `sheet_004.jpg` tile 6–8). A finding with no frame citation is transcript-only and must be labelled **transcript-only**.

3. **QA interval frames are a coverage pass only** — Still extract one frame every 30 seconds (`scripts/coverage.sh <video> <workdir>` → `frames/interval-<t>s.png`; run it first, since it creates the run ledger that dense and refine passes in child directories append to) so nothing between cues goes unseen, but never base a visual finding on an interval frame alone; if one shows something, add a cue there and re-run `dense-windows.sh`.

4. **Whisper model: `ggml-small`** — Fast on Apple Silicon (~14s for 7min video), accurate enough for English QA narration. The `ggml-large-v3` is better but 5x slower — not worth it for QA.

5. **Findings live in the PROJECT repo** — `docs/qa-session-YYYY-MM-DD-HHMM/` in the project being tested, not in the orchestrator. Each round gets a suffix: `qa-findings-round2.md`.

6. **Persist and iterate** — After each run, brain_store findings with `["qa", "<project>", "round-N"]`;
   track fixed vs persistent issues across rounds. Gems target insights, opinions, numbers and advice, plus the required
   setups and payoffs, new products and coming items ([gems.md](workflows/gems.md) step 7).

7. **BrainLayer is the destination for gems** — Files are intermediate artifacts. Use `brain_digest` for full transcripts/notes, then `brain_store` the structured gems. If BrainLayer is unavailable, write the full output to `docs.local/qa-video/[date]-[title].md` and flag that persistence failed.

8. **One pipeline route** — a named model/subagent owns the entire pass under
    Subagent routing; otherwise debrief and review follow the default QA route. QA: one `claude.judgment` judge child,
    on the machine holding the recording, owns extraction, hotspots and refinement in its own Bash, then fans the
    frame windows out to gatherers (visible T3 children + attachments → TOOLING FAILURE)
    and judges their text, spot-checking ≤2 frames per reported finding;
    no single runner. Gems uses `video-gems`. A cmux `video-qa` worker is allowed only on Etan's explicit visible-Gemini-worker
    request. This rule and the routing table are the same contract. Persistence
    and archival follow the evidence pass.

---

## Prerequisites

The judge runs where the recording lives (see Execution routing): a recording on another Mac gets its judge child dispatched there with `target.environmentId`, never a copy.

| Tool | Check | Install |
|------|-------|---------|
| ffmpeg + ffprobe | `which ffmpeg ffprobe` | `brew install ffmpeg` |
| whisper-cli | `which whisper-cli` | `brew install whisper-cpp` |
| whisper model | `ls ~/.cache/whisper/ggml-small.bin` | `whisper-cli --download-model small` |
| yt-dlp | `which yt-dlp` | `pip3 install yt-dlp` |

**Optional (click capture — Phase 2):**

| Tool | Check | Install |
|------|-------|---------|
| pyobjc | `python3 -c "import Quartz"` | `pip3 install pyobjc-framework-Quartz pyobjc-framework-ApplicationServices pyobjc-framework-Cocoa` |
| qa_click_logger.py | `ls "$ORCHESTRATOR_REPO/scripts/qa/qa_click_logger.py"` | Already exists in orchestrator repo |
| qa-record.sh | `ls "$ORCHESTRATOR_REPO/scripts/qa/qa-record.sh"` | Already exists in orchestrator repo |

---

## Quick Reference

**Start a recording session:**
```bash
# With click capture (recommended):
: "${ORCHESTRATOR_REPO:?ORCHESTRATOR_REPO must be set}"
bash "$ORCHESTRATOR_REPO/scripts/qa/qa-record.sh" ~/Gits/<project>/docs/

# Manual (just screen recording):
# Cmd+Shift+5 → Record Selected Portion → narrate while testing
```

**Process a QA video:**
```bash
VIDEO="/path/to/recording.mov"
WORKDIR="$HOME/Gits/<project>/docs.local/qa-video/$(date +%Y-%m-%d-%H%M)"
SCRIPTS="<qa-video skill dir>/scripts"
# Run each command in YOUR OWN shell. After EACH launch, poll its logs/*.exit
# and require 0 before continuing; read logs/*.log on failure.
bash "$SCRIPTS/run-step.sh" "$WORKDIR" extract -- bash "$SCRIPTS/extract.sh" "$VIDEO" "$WORKDIR"
# Wait for extract.exit=0. 30s coverage first: it creates the run ledger (frames.tsv).
bash "$SCRIPTS/run-step.sh" "$WORKDIR" coverage -- bash "$SCRIPTS/coverage.sh" "$VIDEO" "$WORKDIR"
# Wait for coverage.exit=0. Read SRT; write chosen transcript hotspots to cues.tsv, then add scene cues.
bash "$SCRIPTS/run-step.sh" "$WORKDIR" scene -- bash "$SCRIPTS/scene-cues.sh" "$VIDEO"
# After logs/scene.exit exists and is 0, append the scene TSV output:
cat "$WORKDIR/logs/scene.log" >> "$WORKDIR/cues.tsv"
python3 "$SCRIPTS/must-read.py" plan "$WORKDIR"
python3 "$SCRIPTS/narration-evidence.py" plan "$WORKDIR"
python3 "$SCRIPTS/must-read.py" extract "$VIDEO" "$WORKDIR"
# Below 100 GB free, the slot lock enforces at most 2 parallel dense-window jobs.
# JPEG ledger targets survive; unregistered intermediates are cleaned automatically.
bash "$SCRIPTS/run-step.sh" "$WORKDIR" dense -- bash "$SCRIPTS/dense-windows.sh" "$VIDEO" "$WORKDIR/cues.tsv" "$WORKDIR/dense" 10
# Wait for dense.exit=0. Admit the WHOLE run, then follow references/t3-image-reader.md.
python3 "$SCRIPTS/reader-policy.py" admit "$WORKDIR"
# delegate_task per window; t3_thread_send_attachments hands over its admitted images.
# Judge visual-dense-01/visual/findings.jsonl; if a gatherer reports a moment unclear, re-densify a single tighter window:
printf '1.0\t1.5\tunclear-target\n' > "$WORKDIR/refine-cues.tsv"
bash "$SCRIPTS/run-step.sh" "$WORKDIR" refine-01 -- bash "$SCRIPTS/dense-windows.sh" "$VIDEO" "$WORKDIR/refine-cues.tsv" "$WORKDIR/refine-01" 20 1 2
# Wait for refine-01.exit=0. Send the new sheets to a gatherer; repeat as needed, or mark NOT DETERMINED. Full workflow:
# inspected.sh per frame or crop you read (Spot-check rule above), coverage-count.sh, findings citing
# before/after full-size frames or crops.
```

**For the full step-by-step, load [workflows/process.md](workflows/process.md).**

**Extract YouTube gems:**
```bash
# Give /qa-video the URL and load workflows/gems.md
/qa-video https://www.youtube.com/watch?v=VIDEO_ID
```
