# Archive Procedure — Brain Drive as Source of Truth

> Formerly the `/google-drive-archive` skill; `../SKILL.md` § Archive a heavy artifact is the summary.

> **Pattern:** Brain Drive holds **forever**. `docs.local/` holds **latest only**. BrainLayer **indexes both**. A `_DRIVE-LEDGER.md` per `docs.local/` subdir maps local → Drive.

This procedure is for **putting things INTO Drive**. To **query Drive content** via Gemini, use `/braindrive`. To **research the web** with Drive sources, use `/gemini-research`.

---

## Credential gate before every upload run

Classify the entire source run read-only and save stdout to a receipt OUTSIDE
that source folder (otherwise the receipt itself changes the inventory):

```bash
node "$GOLEMS_ROOT/skills/golem-powers/drive-filing/scripts/classify.mjs" "$ARCHIVE_RUN" > "$SCAN_RECEIPT"
```

Require a successful command and every report to say status CLEAR, heldMembers 0.
Before EACH upload step, rehash/verify every member against that receipt:

```bash
node "$GOLEMS_ROOT/skills/golem-powers/drive-filing/scripts/classify.mjs" --verify "$SCAN_RECEIPT"
```

Exit 1 refuses upload eligibility on any hash/inventory mismatch, invalid receipt,
new hit or unreadable member; never upload after a refusal. The caller must invoke
this preflight and stop on failure. The verifier does not perform an upload and is
not an atomic upload transaction; do not mutate the source between verify and upload.
Any hit, scan failure or limit holds the entire run; report paths and rules only,
never values. All members, including regenerable directories, receive checks.
Name rules, extended patterns, magic-byte handling and bounds are in
[the skill](../SKILL.md#docslocal-lifecycle). Classification is not remote proof.

## Source-of-Truth Hierarchy

```
┌──────────────────────────────────────────────────────────────┐
│  BRAIN DRIVE                                                 │
│  ────────────                                                │
│  • Forever storage (free up to 15GB; user has the quota)     │
│  • All versions, heavy assets, raw research outputs          │
│  • Path: Brain Drive/06_ARCHIVE/<area>/<topic>/<YYYY-MM-DD>/ │
│  • Source of truth — if it's only in docs.local/, it isn't   │
│    durable                                                   │
└──────────────────────────────────────────────────────────────┘
                         ▲
                         │  upload + update ledger
                         │
┌──────────────────────────────────────────────────────────────┐
│  docs.local/  (git-ignored)                                  │
│  ───────────                                                 │
│  • Local cache — only the LATEST versions                    │
│  • Lightweight markdown only (no >100KB media)               │
│  • Per-dir `_DRIVE-LEDGER.md` lists every Drive copy + URL   │
│  • Local deletion requires Machine hygiene rules 2 and 5     │
└──────────────────────────────────────────────────────────────┘
                         ▲
                         │  brain_digest extracts entities/relations
                         │
┌──────────────────────────────────────────────────────────────┐
│  BRAINLAYER                                                  │
│  ──────────                                                  │
│  • Searchable index over text content (transcripts, docs)    │
│  • Chunks link back to Drive URLs                            │
│  • Use brain_search before brain_store — dedupe the index    │
└──────────────────────────────────────────────────────────────┘
```

**One-line rule:** Heavy or forever → Drive + ledger entry + (if textual) brain_digest. Local copies are caches, not archives.

---

## Triggers

Run this procedure when:

1. **Pre-write hint:** about to save anything >100KB to `docs.local/research/`, `docs.local/audits/`, or `docs.local/plans/` — especially if it contains transcripts, audio, video, or large logs.
2. **Explicit user request:** "save this to Drive", "archive this", "this should be in Brain Drive", "put this in the archive".
3. **Post-digest:** a research output has been `brain_digest`'d into BrainLayer and the raw file is a candidate for archival (BrainLayer indexes it; Drive holds the original).
4. **/tmp cleanup:** about to `rm -rf /tmp/<heavy-stuff>` — if any of it is forever-knowledge, route it through this procedure first; removing the rest still requires § Machine hygiene rule 5.

**Skip this procedure** when:
- The artifact is genuinely ephemeral (CLI test output, throwaway diff, audit prompt that's already digested).
- The content is already covered by another archive flow (e.g. PR merges live in git, not Drive).
- File is <100KB markdown that's the canonical doc kept in `docs.local/` (no need to upload markdown notes).

Skipping the archive grants no deletion authority; § Machine hygiene rules 2 and 5 remain the gate.

---

## Workflow

### Big files and whole folders: `brainlayer drive-archive`

Pick the route before step 3. For a whole `docs.local` folder, use `brainlayer drive-archive`
pack → upload → verify → finalize in place of steps 3 and 4 and the MCP route's proof in steps 6
and 7; the MCP `createFolder` + `uploadFile` route stays for small files. Step 1's forever check
still comes first, every step leaves a ledger row, and nothing is removed without verification.
The CLI's docs (brainlayer `docs/drive-archive.md`) hold the detail; every subcommand takes
`--json` and prints one result object.

**Credential gate first.** Run § Credential gate before every upload run on the folder (receipt
outside it), and `--verify` the receipt before pack and again before upload. The route runs only
for a folder the classifier clears: one member over its 64 MiB input bound (`scan-size-limit`), or
in an unsupported encoding, HOLDs the whole run. Report the hold (paths and rules only) and
escalate it to the owner; scanning beyond that bound needs separately proven work. Pack's
secret-like name exclusions and a successful upload never replace the gate.

**A single file over about 100 MB** is over that bound, so it HOLDs too. Never pack or finalize its
parent (or a new folder made around it) to move it: pack refuses anything but a directory, and
finalize needs that packed directory's pack record and source manifest. If scanning that covers
the file is proven separately, its CLI path is `upload` + `verify` only, and removing the local
file is a separately authorized cleanup through step 7's gate.

1. `brainlayer drive-archive pack <repo>/docs.local/<folder>` writes a deterministic
   `<folder>.tar.zst`, a `.listing.txt` and a sha256 beside the folder, and a source manifest
   (every entry's identity and sha256) bound to the pack's ledger row. It refuses anything modified
   in the last 14 days unless `--allow-recent`; secret-like names are excluded and stay.
2. `brainlayer drive-archive upload <archive> --folder "Brain Drive/06_ARCHIVE/<area>/<topic>/<YYYY-MM-DD>"`
   is resumable (re-run the same command), runs one at a time, and creates missing deeper folders
   (the root must exist).
3. `brainlayer drive-archive verify <archive>` checks the live Drive name, size, md5, not-trashed
   and parent.
4. `brainlayer drive-archive finalize <folder> --archive <archive>` is this route's verified
   deletion step, and it never runs without a same-session `verify` that passed. It does a live
   re-verify, needs exclusive access to the folder, writes `ARCHIVED.md` (Drive id, size, sha256,
   md5, restore steps), and removes each archived entry only after a byte-identical re-hash
   against the source manifest. Outcomes:
   - ok (exit 0): every archived entry and the local archive are gone; excluded names stay.
   - REFUSED, exit 2, nothing removed: a safety rule stopped it first, for example the folder
     changed after pack, caught before the live check.
   - PARTIAL, exit 1: entries that changed or appeared during finalize stay and are listed under
     *Still here*; matching entries are still removed; the local archive, listing and sha256 are
     kept. If exclusive access fails, nothing is removed.
   finalize is the mechanism, not the authority: an identified owner and step 7's authorization
   (Etan's, or a door he already opened for this work, quoted) are required before it runs.

**Proof on this route.** Step 6's `_DRIVE-LEDGER.md` + `verify-ledger.mjs` and step 7's uploaded
`MANIFEST.json` + one-file restore drill apply to the MCP route only. This route replaces them:
the ledger is `~/.local/share/brainlayer/drive-archive/ledger.jsonl` (every step, refusals
included) plus `ARCHIVED.md` as the local pointer, and the proof is the live name, size, md5 and
parent verify, the pack-bound source manifest and finalize's byte-identical per-entry re-hash.

Scope is `~/Gits/*/docs.local/**` only; protected names (handoffs, collab, plans, briefs, reports,
scratch, ...) are refused. The installed CLI (brainlayer 1.6.17) does not have `drive-archive`;
until a release ships it, run it from a brainlayer checkout at or after `7de5f4e8`:
`PYTHONPATH=<checkout>/src <brainlayer venv python> -c "from brainlayer.cli import app; app()" drive-archive ...`.

**Hold rules (pack and finalize).** Both call orchestrator drive-offload's `holds()` (one hold
list, called, never copied): set `BRAINLAYER_DRIVE_ARCHIVE_HOLDS_PLANNER` to
`<orchestrator checkout>/scripts/drive-offload/planner.mjs` and have `node` on PATH (or name it in
`BRAINLAYER_DRIVE_ARCHIVE_NODE`), and set `BRAINLAYER_DRIVE_ARCHIVE_HOLDS_PROTECT` to the protect
file the offload runs use (it has no built-in default). A missing node or planner, or a failed run,
refuses both steps; a held folder refuses; held entries and symlinks are never packed, uploaded or
removed, and stay listed in the manifest and stub. finalize asks again before removing anything.

**Live references (finalize).** Before removing anything, finalize searches `~/.golems`,
`~/.config`, `~/Library/LaunchAgents`, `~/.claude`, `~/.codex` and the tracked files of every
`~/Gits` checkout for the folder's path (about 8.5 minutes on the M4). A named file stays in place
(it is still in the archive); a reference to the folder itself, an unreadable directory or a failed
git command refuses. Full rules: brainlayer `docs/drive-archive.md`.

### 1. Decide: ephemeral or forever?

Ask: **"Will future-Etan or another agent want to re-read this raw artifact a month from now?"**

| Answer | Action |
|---|---|
| Yes (transcripts, audits, plans, research outputs, media) | Forever → continue to step 2. |
| No (intermediate processing files, throwaway logs, regeneratable derivatives) | Not archived. Own current-lane ephemeral or regeneratable files remain subject to [§ Machine hygiene rule 5](../SKILL.md#machine-hygiene-no-ad-hoc-home-folders), including its authorization requirement; ownership alone grants no deletion authority. Record disposition and regeneration in the ledger or CLEANUP RECEIPT. Anything else goes to its owner or through the step 7 deletion gate. |
| Mixed (e.g. `audio.wav` keep, `audio-16k.wav` derivative skip) | Upload only the originals. Document which derivatives are regeneratable + how. |

### 2. Resolve the Drive archive path

Default convention: the date level is always `YYYY-MM-DD`, with a tag only as its suffix.
Older layouts are precedent for topic placement, not date shape. The sole exception is the
`YYYY-MM` month rollup in [§ docs.local lifecycle](../SKILL.md#docslocal-lifecycle); undated mtime
units get `<unitName>/<YYYY-MM-DD>/` at upload, using the newest-file date in the ledger and manifest:

```
Brain Drive/06_ARCHIVE/<area>/<topic>/<YYYY-MM-DD>[-<tag>]/<artifact-folder>/
```

| `<area>` | When |
|---|---|
| `research` | Web research, deep research, video gems, audits-as-research |
| `audits` | Code audits, security reviews, compliance reports |
| `plans` | Multi-phase plans (`large-plan` outputs), architecture proposals |
| `repos` | Whole-repo snapshots (e.g. before a destructive refactor) |
| `voice` | Voice session transcripts + audio |

Use `mcp__google-drive__search` to find existing parent folders before creating new ones — match existing topic placement while keeping the date convention above.

### 3. Create the folder tree

```
mcp__google-drive__createFolder(name=<level>, parent=<parent-id>)
```

Capture the returned folder ID at every level. You will need them in the ledger.

### 4. Upload the artifacts

Set `GOLEMS_ROOT` to the absolute golems checkout (normally `$HOME/Gits/golems`); these commands work from any repo. Lint new standalone filenames with `node "$GOLEMS_ROOT/scripts/drive/lint-name.mjs" <basename>` before upload, per [Naming convention](../SKILL.md#naming-convention); preserve existing archive member names unchanged.

Write the unit's `MANIFEST.json` before upload, upload it with the unit, and link it from the ledger.
Use the [manifest schema](archiving-convention.md#manifestjson-one-per-archive-unit); a rollup plan
is not a manifest.

```
mcp__google-drive__uploadFile(localPath=<absolute>, parentFolderId=<id>)
```

- Parallel for files in the same folder is safe.
- Whole folders: use [§ Big files and whole folders](#big-files-and-whole-folders-brainlayer-drive-archive), not the MCP. A single file over the credential gate's 64 MiB bound holds there; it is not uploaded by either route.
- Capture `id`, `link`, and `size` from each upload return.

### 5. brain_digest text content

For every `transcript.txt`, `report.md`, `audit.md`, `plan.md` you upload:

```
mcp__brainlayer__brain_digest(content=<file content>)
```

Capture the returned `chunk_id`. This makes the *full text* searchable — gem extractions and structured chunks cover the highlights, but `brain_digest` is what catches phrases the gem extractor missed.

For files >150KB, an inner agent with `brain_digest` loaded can do this in the background (large content blows up the orchestrator's context).

### 6. Write / update the local ledger

MCP route. (The drive-archive route's ledger is its `ledger.jsonl` plus `ARCHIVED.md`; see
§ Big files and whole folders.)

Path: `docs.local/<area>/<topic>/_DRIVE-LEDGER.md`

```markdown
# Drive Ledger — <topic>

> Source of truth for these artifacts is Brain Drive. Local files are caches.

- <local transcript path> → Brain Drive/06_ARCHIVE/<area>/<topic>/<YYYY-MM-DD>/<name>.txt | bytes=<exact integer> | SHA256=<manifest hash> | account=<expected-email> | cloud=pending | id=<file-id> | url=<link> | manifest=<Drive manifest pointer>

## Skipped (regeneratable derivatives)
- `audio-16k.wav` — 16kHz mono downsample of `audio.wav` for whisper-cli. Regenerate via `ffmpeg -i audio.wav -ar 16000 -ac 1 audio-16k.wav`.
```

Run `node "$GOLEMS_ROOT/scripts/drive/verify-ledger.mjs" <ledger.md>` after the upload, inspect pending reasons, then `--apply` to mark only verified rows. Do not flip cloud state by hand. See [Verify the ledger](../SKILL.md#verify-the-ledger-after-uploads) for exact schema, authentication and exit codes. Legacy tables remain historical; new verification rows use the bullet schema.

The ledger is what lets a future agent answer **"where is the original?"** without spelunking through Drive.

### 7. (Optional) Delete the local heavy copy

Apply [§ Machine hygiene rules 2 and 5](../SKILL.md#machine-hygiene-no-ad-hoc-home-folders)
as the single deletion gate. On the MCP route, write the ledger first, then require all of:

- The uploaded `MANIFEST.json` is linked from the ledger; every payload file is present at its
  manifest byte count, and every local file being deleted hashes to its manifest SHA-256.
- Manifest hashes match verified Drive or iCloud archive bytes.
- A one-file restore test passes.
- Etan explicitly instructs the deletion, or already opened that door for this
  work (quote his authorization). A lead's own call is insufficient.

On the `drive-archive` route, the MANIFEST.json and restore-test items above do not apply:
the proof is the same-session `verify`, the pack-bound source manifest and `finalize`'s
byte-identical per-entry re-hash, and `finalize` does the removal. An identified owner and the
authorization item above are still required before it runs.

A folder listing, matching size/name or ledger entry alone is insufficient;
archive proof alone grants no deletion authority. Keep preservation proof outside
any retiring scope and follow the linked lifecycle contract's additional gates.
Reviewed empty directories may be removed with `rmdir` under rule 5.
Markdown notes <100KB stay in `docs.local/` as the latest cache. Heavy media
(>10MB audio/video) is eligible for local removal only through this same gate.

### 8. brain_store the decision (optional, for non-trivial archives)

```
brain_store(
  content="Archived <topic> to Brain Drive at <path>. Rationale: <why forever>. Skipped: <derivatives + how to regenerate>.",
  tags=["google-drive-archive", "<area>", "<topic>", "milestone"],
  importance=6-8
)
```

Skip for routine archives (one transcript, one report). Store for unusual decisions: large batches, format choices, retention policy edges.

---

## Anti-patterns

| Anti-pattern | Why it's wrong | Do instead |
|---|---|---|
| Saving 1.5GB transcripts to `docs.local/` and committing | Bloats the working dir, hits git ignore edges, no durable copy | Drive + ledger; `docs.local/` keeps the markdown summary only |
| `rm -rf /tmp/extract/` without checking forever-value | Loses raw audio/video that's expensive to regenerate (yt-dlp re-downloads, whisper re-runs) | This skill: route through "ephemeral or forever?" decision first |
| brain_digest a transcript but NOT upload to Drive | BrainLayer has the index but the raw file is gone — citations break, full text unrecoverable | Upload to Drive AND brain_digest. Both. |
| Upload to Drive but skip the ledger | Drive becomes a junk drawer; future agents can't find the URL | Always update `_DRIVE-LEDGER.md` |
| Re-uploading something that's already in Drive | Wastes quota, confuses search | `mcp__google-drive__search` first; match existing folder if precedent exists |
| Committing `_DRIVE-LEDGER.md` to git | Ledger is a per-machine cache; the source of truth is Drive | Keep in `docs.local/` (which is git-ignored) |

---

## Composability

- **`/research-lifecycle`** — when condensing/archiving stale research files, use this procedure to push originals to Drive before deleting locally.
- **`/qa-video`** — video gems and QA processing produce transcripts, frames, and heavy media; this procedure is where they land long-term. The qa-video gems output is in `/tmp/` by default; route to Drive on completion.
- **`/large-plan`** — when a plan completes, archive the full plan folder to `Brain Drive/06_ARCHIVE/plans/<name>/<YYYY-MM-DD>/`.
- **Nightly sweep** — scan `docs.local/` for >100KB files lacking ledger entries and prompt to archive.

---

## Related Tools (reference, not re-document)

- `mcp__google-drive__*` — `search`, `createFolder`, `uploadFile`, `listFolder`. The braindrive MCP is already authenticated; for auth drift run `nlm login switch <profile> && mcp__google-drive__refresh_auth` (this is the repo's established remediation, used by `skills/golem-powers/_shared/research/verify-account.sh`). `authGetStatus` is a status check, not a fix.
- `mcp__brainlayer__brain_digest` — for textual content >2KB.
- `mcp__brainlayer__brain_store` — for decisions about archives.
- `mcp__brainlayer__brain_search` — to find existing chunks before re-digesting.

---

## Output Format (when reporting an archive operation)

```
## Archived: <topic>
- Drive: Brain Drive/06_ARCHIVE/<path> (folder ID: <id>)
- Files: N text + M media (X MB / Y GB total)
- BrainLayer chunks: <chunk_id_1>, <chunk_id_2>
- Ledger: docs.local/<area>/<topic>/_DRIVE-LEDGER.md
- Local cleanup: deleted <path> after the step 7 gate (X GB freed, diskutil container free) | retained markdown (<size>)
- Skipped derivatives: <list> (regenerate via <command>)
```

Keep it ≤10 lines. Detail goes in the ledger.
