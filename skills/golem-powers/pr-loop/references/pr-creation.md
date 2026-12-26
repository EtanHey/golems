# Branch, commit, and PR creation

Read this when preparing the branch, commit, PR body, size label, or pre-review repository state.

Choose the endpoint before the loop below: [full stop](full-stop.md) overrides its merge commands; the standing grant covers Etan’s repos and supplies no upstream merge authority.

## The Full Loop

1. BRANCH    git checkout main && git pull && git checkout -b feat/name
2. IMPLEMENT Prove it the cheapest real way, with the proof its change kind owes:
             [Pick the proof](../SKILL.md#pick-the-proof) (prompt → eval table, motion UI →
             recording + per-frame measurement, regression → ratchet row or fail-first test,
             race → fail-first race test or TLA+/TLC). Mock-green is not live-green.
3. TEST      Run the relevant fast checks (the repo's required PR suites
             plus tests touching the diff) — ALL must pass. Heavy/e2e
             suites run at the [feature-batch gate](merge-and-verification.md#feature-batch-gate),
             not per PR (now, for a single-PR batch).
4. VERIFY    Invoke /never-fabricate
             ↳ DAEMON GATE: If this PR touches daemon/socket/MCP code, queue
               a real client session for the feature-batch gate (run it now
               for a single-PR batch, or where a live repo hook enforces it).
               See [Daemon Verification Gate](merge-and-verification.md#daemon-verification-gate).
5. COMMIT    git add `<specific files>` → CodeRabbit pre-commit review → commit
             ↳ Codex env: run `coderabbit review --agent` with a ~3 minute
               hard timeout BEFORE committing. If the local CLI hangs or hits
               rate/review limits, stop it, record the limitation, and commit
               on fresh test evidence. After the PR exists, PR-level bots
               are advisory: answer posted findings; never await a bot.
               If CRITICAL issues found → fix first. If minor → proceed.
               Ralph mode: `--story=ID --message=MSG` for atomic commit + criterion.
             ↳ Commit trailer = `Co-Authored-By: <Model>
               <noreply@anthropic.com>` ([Agent Identity Signature](github-identity.md)).
6. PUSH      git push -u origin feat/name
7. PR        Create PR (see "Creating the PR" below) — body ends with the signature line
8. REVIEW    Fetch + read review comments (see [Reading Review Comments](review-loop.md#reading-review-comments))
             ↳ Every comment/reply you POST ends with the signature line
9. FIX       Address real bugs from review
10. MERGE    ~/.golems/current/scripts/merge-preflight <owner/repo> <N> --head <green head>
             gh pr merge `<N>` --merge --match-head-commit `<green head>`
             ↳ No admin by default. See Merge Authority for the up-to-date-only exception.
             ↳ `--body` on `gh pr merge` sets the MERGE COMMIT message, **not** the PR description.
               If the receipt is meant to be read by a human, `gh pr edit <N> --body-file` it onto
               the PR **before** merging.
11. CLEANUP  git checkout main && git pull

<a id="merge-authority"></a>
## Merge Authority (Etan's ruling, 2026-08-04 — mechanism, not prose)

> *"The reason we have branch protection on my own repos is so OTHER PEOPLE don't merge to my
> repo. Our agents are working on things I asked for — that's why the leads are there, they have
> full permission to merge when they see something is really good. It's not GitHub's approval
> you're waiting for, it's my approval, and it's stupid."*

1. **Merge authority does not waive required checks.** Default: `gh pr merge <N> --merge --match-head-commit <green head>` after `~/.golems/current/scripts/merge-preflight <owner/repo> <N> --head <green head>` passes. Read the base branch's ruleset `required_status_checks`, not only the checks that happened to report. Use the latest run per source (app/name/workflow for checks, context for statuses) at the exact head SHA; every surviving source for a required context must pass. SKIPPED, NEUTRAL, queued, pending, cancelled and missing required checks are NOT passed.
2. **`--admin` is allowed only to skip the up-to-date rule**, and only when every required check is reported and green at that exact head. The DONE report carries the preflight OK lines and `ADMIN-ELIGIBLE: BEHIND only`; without that marker admin is not allowed. The marker also requires a strict up-to-date policy on the base (ruleset strict_required_status_checks_policy or classic strict); BEHIND alone is insufficient. Never use it for a review protection, failing suite or an absent run. After `gh pr ready`, wait for ready-triggered suites using the parent-owned watch and rerun preflight; draft skips do not count. Other protection blockers go to the lead with evidence.
3. **The review step above still happens** (independent reviewer ACCEPT per lane contract —
   rules 1–5). What is abolished is the *post-review* stop: once the lane's review is clean,
   MERGE. Do not wait for a human, GitHub, or a permission that already exists.
4. **Never fabricate a missing authority.** "Etan has NOT granted merge" without a verbatim
   Etan statement for THIS lane is the fabricated-authority class (weave-verified specimen).
   Absence of a grant is not a revocation — the standing grant above is the default.
6. **The grant runs past the merge.** Tags, releases, installs, deploys and upgrades ship without
   asking; only one-way doors wait for Etan, and the `human-confirm-gate` token still guards remote
   deletes and force pushes (Etan 2026-10-19, via orc; canonical: [Hard Gates](../SKILL.md#hard-gates)).
5. **Why this is a gate, not advice — measured cost of the opposite:** nine brainlayer PRs sat
   unmerged on the label (one 9 days old; six merged within 15 minutes of using `--admin`), and
   unreleased merge #638 meant enrichment restarted against a 15-day-old binary and **overwrote
   `provenance_class` on 5,137 rows.** Unmerged reviewed work is not neutral; it costs data.

> [!IMPORTANT]
> **R-010 interim merge law (2026-07-10):** merge commits are the default.
> Etan's conditional ruling was: "if we can trace everything back to the commits
> in BrainLayer... then it's fine that we do PR squashes, but we need to make
> sure that's the case." Squash returns only after the commit-traceability gate
> ships and BrainLayer-present detection is verified. Check the canonical
> registry's R-010 row state at
> `$ORCHESTRATOR_ROOT/weave-records/registry/RULES.md` before assuming that condition has been
> discharged.

---

## Git Sanitization Gate (MANDATORY)

- [ ] `git status` is clean (no uncommitted changes, no staged or unstaged work-in-progress)
- [ ] If untracked files exist, each one is explicitly accounted for with:
  - `keeping because X`, or
  - `should be gitignored`, or
  - `committing now`
- [ ] No stale branches are left behind
- [ ] Working directory is on the expected branch for this task

## Codex Worktree Patch Gate

If the assigned worktree differs from the session cwd, every `apply_patch` filename must be an absolute path inside the worktree. `exec_command.workdir` does not apply to `apply_patch`; relative patch paths resolve against the session cwd and can mutate the main checkout silently. If a patch lands unexpectedly, check `git status` in both the main checkout and the assigned worktree before continuing.

## Step 7: Creating the PR

### Prerequisites

- `gh` CLI installed (`brew install gh`)
- Authenticated: `gh auth login`
- On a feature/fix branch (not main/master/dev)
- All changes committed

### PR title

A PR title says in plain words what changes for the user or the fleet. An internal id alone
(a ticket, lane, case or finding number such as `S5`, `I5`, `FV3`, `r76 B1`) is not a title: the
reader has no key for it. A `type(scope):` prefix may stay, but the words after it must make sense to
someone who has not read the plan. An id may sit beside those words (in parentheses, for example) or
in the body; where it goes is the author's choice.

Why: "we really need to work on our ... PR title because I barely understood these." (Etan, 2026-11-13, dashboard card 18)

Before → after, from real golems titles:

| Before | After |
|---|---|
| `fix(ratchet): installed-skill-parity report-only until I5 + M1 run 2 (backstop 2026-11-09)` (#1047) | `ratchet: the installed-skill check stays a warning, not a failure, until 9 Nov` |
| `chore: retire S5 dropped-table reporting and calendar mirror` (#1042) | `cloud worker: stop writing to the deleted status tables and the calendar copy` |
| `fix(shell-parse): recognize prefixed cat heredoc data` (#1248) | `git guard: stop mistaking report text in a cat heredoc for git commands` |

### Create the PR

```bash
# Push branch first
git push -u origin HEAD

# Size it before opening (prints the branch size vs origin/master)
scripts/ci/pr-size-labels.sh suggest

# Create the PR as a DRAFT with a structured body; flip it with `gh pr ready <N>`
# only after the inner reviewer APPROVEs and local checks pass
gh pr create --draft --title "<plain words: what changes for the user or the fleet>" --body-file - <<'EOF'
## Summary
- What changed and why

Fixes #N
<!-- One line per resolved issue; omit when none. Partial work uses Refs #N. -->

## Test plan
- [ ] Tests pass
- [ ] Manual verification done

<!-- UI PR (touches UI files)? Add the "## Design skills" section: see "Design skills template" below. -->
<!-- golems fix PR? Add the "## Defect class" section: see "Defect class template" below. -->

Loop-record: implementer=<vendor/model/effort> reviewer=<vendor/model|none> rounds=<inner>/<remote> defects=<n> role=<lead|worker>

## Bot policy
- Read `<repo>/AGENTS.md` → panel applied: <bots summoned> (<bots excluded, and why>)

🤖 Generated with <live model> in <harness>
EOF
```

For every GitHub issue fully resolved by the PR, put `Fixes #N` (same repo) or `Fixes owner/repo#N` (cross-repo) in the **PR body**, one keyword line per issue. A bare mention does not close an issue. Cross-repo closing keywords work only where GitHub supports them; a non-default base may also leave an issue open. Partial work uses `Refs #N`, never `Fixes`. A change that ships in a released or installed artifact also uses `Refs #N`, because GitHub closes a `Fixes` issue at merge and delivery is proved later; remove an existing closing keyword from the body before merge, and close the issue when the batch receipt proves delivery ([merged and done](merge-and-verification.md#feature-batch-gate)). After merge, verify each issue closed by a `Fixes` line with `gh issue view N --json state` (add `--repo owner/repo` for cross-repo issues); if still open, use `gh issue close N --comment "Resolved by <PR URL>"` with the same repo selector.

#### Same-vendor allowance

On golems the review check refuses a reviewer from the implementer's vendor. The one way through is for a PR whose own diff the other vendor refused to review, for example through its content filter. Send the diff to the other vendor once, by the ordinary review route; only a refusal there can be linked, and it is not retried another way. A refusal of an earlier PR does not count, even on the same files. Then both lines must be on the PR:

1. The first line of a PR conversation comment by an owner or collaborator. Name the refusal's category in one word and never quote its text:

   `Vendor-refusal: pr=<N> vendor=<vendor> category=<word>`
2. One visible line in the PR body (not in a code fence or HTML comment), below Loop-record, once the owner or orc has allowed it for this PR:

   `Same-vendor-allowance: pr=<N> allowed-by=<owner|orc> evidence=<link to that comment> reason=<text>`

Only the owner or orc may allow it, per PR, never per repo, path or author. Without both lines the check refuses; a reason alone is not enough. The verdict, round and head rules stay the same. Known limit: agents share one GitHub account, so the check cannot prove who wrote either line.

#### Loop-record values

Replace the Loop-record placeholders with observed values: rounds and defects are non-negative integers; reviewer is `none` until a review has occurred. The lane-approved Loop-record effort field supersedes the older public-effort restriction for this line only; identity signatures and commit trailers keep their existing schema. Model IDs use letters, digits, dots, underscores, plus or hyphen; no `[`, `:` or `@`. For example, write `claude/model-id`, not `claude-model-id[context]`. No Cursor in the fleet.

Keep a compact finding ledger beside Loop-record: root finding id/link, reviewer, original head,
BLOCKING/NON-BLOCKING classification, disposition, fix or refutation evidence, and rechecked head.
After each repair push, update the ledger and contributor/round totals. A rewrite or revert links
back to the same finding id; it does not count as another closed defect. No findings means no
ledger rows; the review-round cap still applies.

### Size label (canon 9) — apply it at open, not later

The scheme is **colon**: `size:XS` `size:S` `size:M` `size:L`. `size/XS` (slash)
is retired; `ensure` renames it in place so old PRs keep their label.

Immediately after `gh pr create` returns the PR number:

```bash
# creates/normalizes the four labels in the repo (idempotent, safe to re-run)
scripts/ci/pr-size-labels.sh ensure <owner/repo>

# sizes the PR from its hand-written diff and applies exactly one size:* label,
# removing any other size:* or size/* it carries
scripts/ci/pr-size-labels.sh compute <pr> --repo <owner/repo>
```

Sizing is additions over non-generated files (locks, `dist/`,
`node_modules/`, snapshots, fixtures and `testdata/` are excluded — the full
glob list is in the script header). Deletions never count, so a big deletion
stays small:

| label | hand-written lines |
|---|---|
| `size:XS` | 0–50 |
| `size:S` | 51–150 |
| `size:M` | 151–400 |
| `size:L` | over 400 |

Size is information only. Follow canon rule 9: one PR per behaviour the owner
or a real client can try, including its tests, proof and docs. Line and commit
counts do not require a split or a size justification. Fix same-behaviour defects
in the open PR; put unrelated defects in a new PR.

CI (`.github/workflows/pr-size-label.yml`) **fails** on a lying or conflicting
label and **warns** on a missing label. A large PR needs no size justification.

The signature line goes **last** in the body, and the same line ends every PR
comment, review, and issue comment ([Agent Identity Signature](github-identity.md)). Commits use
the `Co-Authored-By: <Model>` trailer instead — never the signature line.

If the PR body or comment contains backticks, use `--body-file` (or stdin).
Shell command substitution will mangle inline code and can silently rewrite the
evidence you meant to preserve — including the attribution line.

### Edge Cases

- **On main/dev/master**: Don't create PR. Switch to a branch first.
- **Uncommitted changes**: Commit first.
- **PR already exists**: Use `gh pr view` to check, don't create duplicate.
- **Custom base branch**: `gh pr create --base dev`

---

## Visual proof template

Include this section for every visual PR. Replace each placeholder with reviewable
GitHub attachment or committed-file Markdown links pinned to the PR head.
Replace OWNER, REPO and HEAD_SHA below with the repository and full PR-head SHA. Include one GIF link per
changed animation/interaction and label each. Only the exact GIF exemption below
is accepted when none changed. A gitignored path alone is not reviewable.

```markdown
## Visual proof
Desktop before: [desktop before](https://github.com/OWNER/REPO/blob/HEAD_SHA/artifacts/desktop-before.png)
Desktop after: [desktop after](https://github.com/OWNER/REPO/blob/HEAD_SHA/artifacts/desktop-after.png)
390 px before: [390 before](https://github.com/OWNER/REPO/blob/HEAD_SHA/artifacts/390-before.png)
390 px after: [390 after](https://github.com/OWNER/REPO/blob/HEAD_SHA/artifacts/390-after.png)
GIF: [interaction name](https://github.com/OWNER/REPO/blob/HEAD_SHA/artifacts/interaction.gif)
E2E screenshot diffs: [diffs](https://github.com/OWNER/REPO/blob/HEAD_SHA/artifacts/e2e-diff.png)
```

If applicable, replace the GIF line with exactly:
`GIF: none: no animation or interaction changed`.

### Four-picture table

Below the field lines, give each capture a bold title and a four-picture table. A
capture is one viewport at one state, for example desktop light or 390 px dark.
The desktop + 390 px rule stays: every PR has at least a desktop table and a
390 px table, plus one table for each state the change is about. The field
lines stay, because `visual-proof-check.mjs` reads only those lines. Link each
field to the matching picture in the tables. `E2E screenshot diffs` links the
diff pictures.

Merge preflight uses the same UI diff detection as the design-skills check.
Under `## Visual proof`, it looks for a bold caption starting with `Desktop` and
one starting with `390 px`. Follow each caption with the table shown below.
Use a numeric tolerance in the fourth header and an inline Markdown image or
link in each cell of the first row. Use GitHub attachments or image files
linked at a full commit SHA. Each table needs four distinct picture URLs. Use
separate picture URLs for desktop and 390 px captures. The reviewer opens the
artifacts and checks the captures, states and commit attribution.

```markdown
**Desktop 1440×900 light: <what this capture shows>**

| Before | After | Diff 0% | Diff tolerance (N%) |
|---|---|---|---|
| ![before](BEFORE_URL) | ![after](AFTER_URL) | ![diff 0%](DIFF0_URL) | ![diff N%](DIFFN_URL) |
| [BASE_SHA](BASE_COMMIT_URL) | [HEAD_SHA](HEAD_COMMIT_URL) | BASE_SHA → HEAD_SHA | BASE_SHA → HEAD_SHA |
```

The second row names the commit behind each picture. Take before and after at the
same viewport, theme and data, from separate checkouts of the two commits. Write
the tolerance you used in the header. Make both diffs with ImageMagick:
`magick compare -metric AE before.png after.png diff-0.png` marks every changed
pixel, and `magick compare -metric AE -fuzz N% before.png after.png diff-N.png`
ignores changes smaller than N%, so only real changes show. `compare` exits 1
when the images differ; that is expected here and is not an error.

Merge preflight also checks added and removed hunk lines in those same UI paths.
It looks for CSS `@keyframes` rules and `animation` and `transition` properties,
JSX `animate`, `transition`, `whileTap`, `whileHover` and `drag` props, and drag,
drop, scroll, gesture, pointer and touch handlers. It also checks Swift
`withAnimation`, common animation, gesture and scroll calls, and named SwiftUI,
AppKit and UIKit gesture recognizers. The heuristic reads changed lines, so an
edit inside a keyframe with no matching line depends on reviewer inspection.
Preflight also asks for evidence when the patch omits changed lines.
For either case, put the recording under `## Visual proof` as an inline Markdown
link on a `GIF:` or `Recording:` line. Preflight accepts GitHub attachments,
direct GIF or video file URLs, and share links from Loom, YouTube, Vimeo or Google
Drive. If the heuristic flagged a change that leaves motion and gestures intact,
add `Gesture/transition: no gesture/transition change — <specific reason>` on its
own line in the same section. The specific reason must have at least six words.
The reviewer checks the explanation against the diff.

## Defect class template

A fix often closes only the reported example while the same defect stays open in a second caller,
input, state or code path. A golems fix PR (head branch `fix/…`, or a title starting with Fix, Fixes
or Fixed, also `fix:` and `fix(scope):`; Dependabot exempt) names the class, the search for sibling
places and two variant tests. `scripts/ci/defect-class.mjs` checks it in `merge-preflight`, so a fix
PR without it is NOT READY.

```markdown
## Defect class
Class: <one sentence: the kind of defect, not the one example>
Search: `<the command that looked for sibling places>`
| Place | State |
|---|---|
| <file or caller> | fixed / not affected: <why> / filed #<number> |

Variant tests: `<test name>`, `<test name>`
```

- One visible section: a copy in an HTML comment, a quote or a code fence does not count.
- At least one table row; each state is `fixed`, `not affected: <reason>` or `filed #<number>`.
- Two different variant tests, each a name on an added line of a test file in the PR's diff. An
  unreadable diff is NOT READY with that reason.

## Design skills template

A builder that builds or changes UI invokes BOTH design skills, `frontend-design:frontend-design`
and `emil-design-eng`, at the start of its session and says so in its first message. The PR body
shows where each one shaped a choice. Golems CI and `merge-preflight` check this section.

When nothing on screen changes, this section can replace design skills and pictures if every UI file
counts solely by Swift source, changes only package versions in `package.json`, or is a sibling
`scripts/` file (.mjs, .cjs, .js, .ts, .sh, .py) beside such a manifest in this PR.
Keep the same keys in `dependencies`, `devDependencies`, `optionalDependencies`,
`peerDependencies`, `overrides` or `resolutions`. Only version strings may change.
Each part of a range on both sides must include a digit, so a bare wildcard does not count.
The reviewer must verify that nothing outside `scripts/` loads the script. Name each file
(full path for duplicate names) and explain why in a sentence of at least six words.
Any other UI file such as `SettingsView.swift` or `.tsx` keeps the usual requirements.

```markdown
## No visible change
Only the background check in ServiceApp.swift gets a different clock.
```

Keep a valid `Loop-record`. CI leaves confirmation pending. An owner or collaborator
posts the other vendor's review as the exact first line of a PR comment after checking
the diff. Merge checks the current head. Every push needs a fresh confirmation.

```text
No-visible-change: confirmed head=<40 hex> reviewer=<vendor>/<model>
```

For visible edits to existing JSON data in UI folders, optionally alongside version-only package
updates, keep the pictures and use the same rules with `## Data change only` and
`Data-change-only: confirmed head=<40 hex> reviewer=<vendor>/<model>` instead of design skills.
The checker excludes paths containing theme, tokens, style, color, colour, palette, typography,
spacing or font, files under `pages/`, and files named `components.json`, `app.json`,
`tailwind.config.json` or `postcss.config.json`. Reviewers still check that the edit is data only.
Both exceptions require readable, valid JSON on both sides of each relevant manifest or data file.
If either side is unavailable, use the usual design skills and pictures.

For other visible changes use the usual section below.

```markdown
## Design skills
- `frontend-design:frontend-design`: <where it shaped a choice, for example: set the Panel.tsx type scale to 14/20 px and the two-column desktop layout>
- `emil-design-eng`: <where it shaped a choice, for example: gave the copy button in Panel.tsx a 150ms ease-out press and exit>
```

Accepted shape, exactly:
- A level-2 heading `## Design skills`. The section runs to the next `#` or `##` heading.
- One bullet per skill (`-` or `*`). The skill name may be in backticks and is followed by `:` or a
  spaced dash, then a sentence of at least 6 words saying where the skill shaped a choice. A Codex
  builder may write `frontend-design`, which is its route to the same skill.
- Each sentence names something a reviewer can check: a changed UI file (its path or file name; a
  capitalised component name such as `BrainBarDriveRetention` may drop the extension), or a concrete
  value (`150ms`, `8px`, `1.5rem`, `cubic-bezier(...)`, `ease-out`, `#1a1a1a`, `oklch(...)`).
- Refused: a bare mention, a placeholder (`<...>`, `[...]`, TODO, TBD), a sentence that says the skill
  was not used, a generic line with no file or value, and anything inside an HTML comment or a code fence.
- The check proves the section's shape and that each line points at something real. It cannot prove a
  skill was loaded at session start or that it caused the choice: the reviewer still judges that.

UI files:
- `.tsx .jsx .vue .svelte .astro .css .scss .sass .less .html .htm`, including `*.stories.*`.
- `tailwind.config.*` and `postcss.config.*` anywhere, and everything under `.storybook/`.
- Any file under a directory named `app`, `site`, `web`, `ui`, `components`, `views`, `pages`,
  `screens` or `dashboard` (an `.mdx` file counts only here: a page, not prose docs).
- Swift: files named `*View.swift` or `*Views.swift` or under a directory whose name ends in `UI` count
  by path. Any other `.swift` file is decided by its source: `import SwiftUI` or `import UIKit`, a
  `: View` conformance, `some View`, or an AppKit/UIKit view, window, colour or font type
  (`NSHostingView`, `NSViewRepresentable`, `NSColor`, `UIViewController`, ...). A modified file is
  read on BOTH sides and counts if either side is UI, so removing the last view from a surviving file
  is a UI change. An added file is read at head, a deleted one at base, and a renamed one under its new
  name at head and its old name at base. merge-preflight and `--repo/--pr` read from GitHub (base = the
  PR's base tip); git mode reads from git (base = the merge base). An unreadable side fails closed.
- Deleted or renamed-away paths count.

Never UI: lock files, generated or vendored output (`dist/`, `build/`, `.next/`, `vendor/`, `*.min.*`,
`*.map`, `*.d.ts`, `*.generated.*`), tests and fixtures (`*.test.*`, `*.spec.*`, `*Tests.swift`, `test/`,
`tests/`, `__tests__/`, any `*Tests/` directory, `fixtures/`, `evals/`), and prose docs (`.md`, `.txt`,
`.rst`, and `.mdx` outside the directories above). The lists live at the top of the checker; the
checker's tests pin them.

Run it before opening the PR: `node <golems>/scripts/ci/ui-skills-check.mjs --base origin/<base> --head HEAD --body-file <body file>`.
It exits 0 (pass or not a UI diff), 1 (names what is missing) or 2 (bad input).
