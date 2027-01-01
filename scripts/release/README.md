# Golems release artifact

Build from committed Git objects (dirty and untracked files never enter a build):

```sh
node scripts/release/build-release.mjs --commit HEAD --out dist/release
```

Version is `YYYY.MM.DD-<sha7>`, using the commit's **UTC committer date**,
not the build date. The tag is `v<version>`. Outputs are
`golems-<version>.tar.gz`, `MANIFEST.json`, and `SHA256SUMS`.
The archive has no enclosing directory; extract into a dedicated version directory.

The archive preserves these repo-relative paths:

- `skills/golem-powers/`: skills and runtime supporting files, including `_shared`
- `skills/catalog.json`: the canonical per-client set to link (shared helpers are payload only)
- `scripts/pr-watch` and `scripts/pr-watch-lib/` (including vendor license/notice)
- `scripts/repogolem/`: config generator, schema/example, runtime and dispatch modules
- `packages/golem-skills/`: golems-cli source and package metadata
- `scripts/hooks/`: installers, public gate implementations and hook manifest
- `launchd/named-program.mjs`: shared named-wrapper dependency of the shipped
  fleet hook installer. The other launchd/design/OAuth entrypoints remain
  checkout-only tools; their local imports are not release entrypoints.
- `.claude/hooks/block-dangerous-commands.py`, `hooks/daemon-gate-precheck.py`:
  additional sources named by the hook manifest
- `scripts/model-roles.mjs`, its `scripts/ci/check-model-role-drift.mjs` loader,
  `standards/model-roles.{json,schema.json}`, `.bun-version`, `LICENSE`
- Generated root `package.json`: only repoGolem's `ajv`, `yaml`, `varlock`
  dependencies, taken from the commit's root package metadata
- `scripts/release/install.sh` and `release-gate.json`: bootstrap/update and
  the wizard's artifact classification
- `scripts/guarded-remove` with the lists it reads next to itself,
  `scripts/lib/trim-build-output-names.txt`, `scripts/lib/retired-checkouts.txt`,
  `scripts/lib/ruled-folders.txt` and `scripts/lib/kept-models.txt`,
  so agents run `~/.golems/current/scripts/guarded-remove` (`docs/guarded-remove.md`)
- `scripts/fleet/disk-keeper.py`, which launchd starts from the installed release
  (`scripts/fleet/README.md` § Disk keeper)

Tests, evals, fixtures, docs.local, private directories, environment/secret files,
keys, caches and node_modules are excluded. Public code such as
`private-regression-gate.py` is shipped; private regression data is not.
Symlinks and submodules in selected paths are rejected. Files retain their Git
executable bit as `0755` or `0644`. USTAR entries have fixed ownership/mtime,
UTF-8 byte order, and a gzip header without clock/platform metadata.

`build-release.test.mjs` statically checks every selected script's literal local
dependencies against the shipping policy. It covers shell source/interpreter
paths and `SCRIPT_DIR`/`HERE`, relative JS/TS imports and `import.meta.url` URLs,
and Python `__file__` sibling/parent joins and local imports. The worktree GC
payload includes its remote timeout helper and census JSON schema. The scanner
does not evaluate computed paths or arbitrary language expressions; add a
focused scanner case when introducing another dependency form. Checkout-only
exceptions must name an exact source/target pair with a reason; none are needed
for the currently recognized forms. To reproduce against committed baseline
objects and their shipping policy, run:

```sh
RELEASE_CLOSURE_BASE=cb8e5fd3 bun test scripts/tests/build-release.test.mjs -t 'every shipped script'
```

`MANIFEST.json` contains `{version, commit, files:[{path, sha256, mode}]}`;
mode is an octal string. It lists every payload file, including the generated
package metadata, and excludes itself to avoid a circular hash. `SHA256SUMS`
checks the tarball and the standalone manifest. CI independently checks the
archive's per-file hashes, modes and metadata, and compares two whole builds.

PRs validate without publishing. Every master merge publishes immutable assets to
the **nightly** channel as a GitHub prerelease, explicitly never marked Latest.
The **stable** channel will come later through promotion of a tested nightly.
Reruns compare existing assets instead of replacing them. Interrupted draft
uploads are replaced on rerun. Publication jobs are serialized, and both jobs
pin Node to 22.22.0.

Resolve nightly as the newest published release by `created_at`, **including
prereleases** and excluding drafts. GitHub's `/releases/latest` endpoint omits
prereleases. The installer requests pages of 100 until an empty or short page,
then selects the newest non-draft by `created_at` across all pages. It refuses
to select a potentially stale release if page 10 is still full; pin an exact
`--channel <tag>` in that case. The equivalent authenticated CLI query is:

```sh
gh api --paginate --slurp 'repos/EtanHey/golems/releases?per_page=100' | \
  jq -er 'add | map(select(.draft == false)) | max_by(.created_at) | .tag_name'
```

The `github-release` gate support requires a published release with all three
assets. Local installation detection reads `~/.golems/release.json` and compares the full
version, including the SHA suffix. When no client receipt exists, the golems owner
installation is selected only by the installer's `golems-hooks-live.sha` marker.
The gate verifies that pin against the hooks-live worktree, its shared repository,
and both catalog skill-link sets into the inspected checkout. It reports both
installed commits. The installed tag is the nearest pattern-matching tag on the
first-parent history of `merge-base(skills HEAD, hooks-live HEAD)`. When that
history has no matching tag, the installed version is
`checkout:<skills SHA>+hooks-live:<hooks SHA>`; `--sha` returns UNKNOWN because
that identity has no installed release tag to verify against origin.
The latest released commit must be an ancestor of both installed commits to pass,
even when the hook files have not changed. If hooks-live lags, JSON and human
output name the owner update command:
`bash scripts/hooks/install-hooks.sh --host mbp --update --apply`.
Use the installer's `--status` for wiring and worktree-integrity checks.
A missing marker retains the client detector's UNKNOWN behavior; invalid owner
evidence fails closed. JSON and text output name `owner-checkout` or
`release-json` as the detection method. A client `release.json` and the owner
`golems-hooks-live.sha` marker together return UNKNOWN with both named in the
reason, including explicit receipt paths and invalid or dangling receipts.
Receipt-only clients keep their existing verdicts. `--release-only` skips local
installation.
Prereleases are accepted only for manifest entries with `channel:nightly`;
drafts and missing assets remain refused, including in the `--sha` gate.
Golems is `kind:github-release` in `release-gate.json`; workspace and daemon-host
wizards return INSTALL with the public bootstrap command.

## Installation and updates

```sh
curl -fsSL https://raw.githubusercontent.com/EtanHey/golems/master/scripts/release/install.sh | sh -s -- --channel nightly
# Or pin an exact release tag:
sh scripts/release/install.sh --channel v2026.10.11-abcdef0
# Offline/test path (both files come from the same release):
sh scripts/release/install.sh --from-file golems-2026.10.11-abcdef0.tar.gz --sums SHA256SUMS
```

**On the M1 (the fleet's second Mac), do not run `install.sh` directly.** Releases
reach it through the authorized ratchet sync, `scripts/ratchet/live-rows.sh --sync-m1`,
which calls `scripts/ratchet/sync-m1.py` (Etan #32; standards/ratchet.md § M1 sync).
That path backs up the skill roots, verifies the assets, installs with
`--from-file --sums` (so it keeps three releases, as below), repoints the links and writes the success
marker under `~/.golems/m1-sync/`. A direct install writes no marker; unless an earlier
sync to that same commit already left one, a later `--sync-m1` to it stops with
"needs attention: no success marker".

Pass `--preserve-releases` to keep every previously installed release directory
when activating an update. The default keeps the current release and two prior
versions, plus releases pinned by the client hook receipt or by a client pin.

To pin an installed release, put one regular `*.pin` file per client and release
in `release-pins/` under the install prefix. Each file has one tab-separated
line with the release directory name (without `v`), the client ID (letters,
digits, dot, underscore and hyphen, starting with a letter or digit), and a
reason in printable ASCII with at least one non-space character. The installer
drops non-printable and non-ASCII bytes from the reason. For example:

```sh
prefix="$HOME/.golems" # Use the same prefix as the installer.
mkdir -p "$prefix/release-pins"
printf '%s\t%s\t%s\n' '2026.10.11-abcdef0' 'audio-dashboard' 'Stable scripts_dir' \
  > "$prefix/release-pins/audio-dashboard.pin"
```

Register the pin before starting an update and remove it once the client no
longer needs the release. A missing pins directory means there are no pins.
A valid pin naming an uninstalled release only produces a warning. If the
directory or a pin is unreadable, invalid or a symlink, installation continues
but all old releases stay. The installer records the full history and cancels
any pending cleanup. After the pins are repaired, repeating the current version
keeps that history. The next version change makes a fresh cleanup plan.
Valid pins appear with their reasons on `keep` rows in the prune
plan. On a retry, the installer honors those rows and checks current pins before
replaying a pending deletion. If a pin lookup fails, replay stops before deleting
any release and keeps the plan for the next attempt.
If the current release predates pin support, use the bootstrap command above
for the first pin-aware update. `golems-cli update` runs the installer bundled
in the current release.

The installer needs POSIX sh, standard macOS/Linux utilities (including awk,
xargs and mktemp), curl, tar and shasum. A fresh bootstrap needs no Git, Node,
Bun or Python. Updates with an existing client hook receipt also need Node and
Python >= 3.11 to reverify and reinstall the policy hooks.
JSON parsing is embedded so the one-liner downloads only the installer script.
The body is enclosed in `main()` so a truncated piped download cannot execute
installation steps. `GITHUB_TOKEN` optionally authenticates API requests; HTTP
403 reports a possible rate limit and the token option. Downloads and every
redirect require HTTPS and a GitHub host (`api.github.com`, `github.com`,
`objects.githubusercontent.com`, or `release-assets.githubusercontent.com`).
The API token is never forwarded to asset hosts.
It verifies the tarball and standalone manifest checksums, rejects unsafe archive
entries, and verifies every payload file before activating the release.
Checksums establish integrity against SHA256SUMS fetched over HTTPS; they are
not release signatures. Payload paths use P1's ASCII path layout.

`--prefix PATH` defaults to `~/.golems`. Releases are stored under
`releases/<version>/`; `current` is replaced atomically using GNU mv -T or BSD
mv -h. An install lock refuses overlapping runs. Same-version runs verify the
installed manifest and payload hashes, reconcile skill links, print "already current", and leave metadata untouched. They skip
asset downloads, extraction and hook reinstallation; expected hashes come from
the local `release.json`, not downloaded checksums. Nightly still resolves the
current tag through the API. Offline retries also verify the supplied tarball
and checksums. The current release and
two previous installed versions are retained; pruning follows the install history,
not lexical SHA order. A release referenced by the client hook receipt is also
retained in the history until a later update no longer needs it. Untracked
release directories are left alone.
Cleanup commits a `release-prune-plan` before deleting directories and replays
it on the next invocation, including a same-version retry, if pins are readable.
Otherwise the installer restores surviving generations from the plan to history
before removing the plan. Pruned versions leave
history only after all planned deletions succeed. Already-absent directories are safe
to replay. The installed generation at entry and the generation executing the
installer are also retained.

Only the entries in `skills/catalog.json` are linked into `~/.claude/skills`
and `~/.agents/skills`, using their separate lists; `~/.codex/skills` is linked
to the latter only if absent. An existing real Codex skills directory uses the
agents catalog: missing entries are linked through `~/.agents/skills/<name>`,
release-owned links are refreshed, and checkout links are migrated with
`--replace-checkout-links`. Foreign links, real entries and dot-entries are
reported and kept. Names outside the catalog are also kept, except for non-dot
Codex symlinks whose target is exactly `$HOME/.agents/skills/<name>` and which
are broken or resolve into this prefix's `releases/` directory. Those retired links are removed;
other targets (including direct release links) stay untouched. Each created or
re-pointed Codex catalog link prints `Linked <path> -> <target>`, including swaps
to custom agents content. Existing Codex root symlinks are preserved. Each
catalog entry must have `SKILL.md`.
The catalog was derived from the owner's readable golems-owned links in these
two roots on 2026-10-12, following golem-install's installed-skill scan. That scan
is the source chosen for the curated installed set: the library checker counts
all available skills, and `scripts/sync/reconcile-profile.json` does not declare
per-client subsets. Update the catalog deliberately when changing the installed
set; the release manifest verifies its bytes along with the payload.
Existing files/directories and foreign links are reported and kept. Links that
resolve into a golems checkout's `skills/` (including relative and worktree links)
are replaced only with `--replace-checkout-links`; links resolving into another
repo stay untouched even when reached through a golems symlink. The flag also
works on a same-version run. Installers with link-phase
protocol 1 run the verified new payload's reconciliation rules under the existing
install lock, without a second install or download. Without a client hook receipt,
activation and release metadata follow successful reconciliation and CLI wrapper
creation. Older payloads use the launching installer's rules. Installers released before this protocol need one
run of the new installer to gain the handoff behaviour. Updates refresh
release-owned links and remove
retired entries from the Claude and agents roots only when they resolve into
this prefix's `releases/` directory.
Links resolving under this prefix's `skills/golem-powers/` sync tree are adopted for catalog names.
Retired sync links in the Claude and agents roots are removed; their targets are kept.
The installer writes `release.json` with version,
commit, channel, installation time, tarball SHA256 and `manifest_sha256`
(the standalone manifest hash verified against SHA256SUMS). A successful install
prints the version, full commit and tarball SHA256. It never writes the
sync script's `installed.json`.
Symlinked client parent directories and release/bin directories are refused
to avoid writing through aliases into a checkout or another installation.

Add `<prefix>/bin` to PATH. `pr-watch` wraps the shipped Python script (Python 3
and gh are runtime requirements). `golems-cli` wraps the shipped Bun source;
its `update` command reruns the shipped installer and accepts installer flags,
including offline assets, without requiring Bun. Other CLI commands require Bun.
Updates default to nightly; pass `--channel <tag>` to keep a pinned tag.
repoGolem's dependency setup and the first client hook installation are separate
from this bootstrap. Once `~/.claude/hooks/golems-hooks-release.json` exists,
updates activate the verified candidate and rerun its client hook installer
before pruning. Hooks remain pinned to the verified release directory. Failed
applies restore hook links, registrations and modes; the updater restores the
previous `current` and `release.json` and leaves history unpruned. Candidate
releases without client rollback protocol 1 are refused before activation.
This includes downgrades to releases predating that protocol. Native Codex
`/hooks` trust still needs review after definitions change. Owner hooks-live
installations do not enter this client update path.

Client Codex registrations point at the activated release's real, versioned
`scripts/hooks/codex-policy-hook.py` path. An update can therefore change the
registered command even when the policy source is unchanged; a native trust
review may be required. Check client wiring with
`node ~/.golems/current/scripts/hooks/install-hooks.mjs --host client --source ~/.golems/current --status`,
then inspect `/hooks` from plain `codex` without `--profile`. Status verifies
wiring, not native trust.

For a former M1 owner install, install the release with `--replace-checkout-links`,
then run `node ~/.golems/current/scripts/hooks/install-hooks.mjs --host client
--source ~/.golems/current --migrate-owner-install --apply`. Verify the same command
with `--status` instead of `--migrate-owner-install --apply` reports `drift=0`.
The migration archives the old pin and hooks-live links with a receipt under
`~/.golems/archive/owner-install-<timestamp>-<id>/` and rolls back failed writes;
without the flag, an owner-shaped HOME is refused. The MBP always refuses client
installation, including migration. Status verifies wiring; native Codex `/hooks`
trust review is still required. Archive/retire the old checkout only after installed
parity and live verification pass.

Run the scratch-HOME suite with:

```sh
bun test scripts/tests/install-release.test.mjs
```

Each successful release install event emits a `golems` / `skills-sync` receipt via
the shared builder and `scripts/install-receipt.mjs`. It snapshots the three
Claude/Agents/Codex skills roots, optional Gemini root, and `<prefix>/bin` CLI
wrappers. LIVE additionally requires clean client hook status and live parity.
Missing node/writer or receipt failure is reported and preserves the successful
install. The validator ships without requiring node_modules. An already-current
reconciliation creates no install event; W10 retries its receipt separately after
verified sync. W10 remains default-off behind `--sync-m1` and Etan's #32 authorization.
