# Remove a directory or a verified archive member

git-guardian denies `rm -r` outside the few cleanups it can prove safe, and moving a folder
to the Trash or deleting it from an interpreter one-liner is a workaround. When a ruling says a directory
goes, `scripts/guarded-remove` is the one sanctioned route. It removes exact, listed
directories and individually verified archived files under your home after checks, and logs every verdict.

```sh
scripts/guarded-remove --manifest rollback.json                    # preview, prints an id
scripts/guarded-remove --manifest rollback.json --apply --preview <id>
```

It needs Python 3.11 or newer (the removal goes through directory file descriptors) and
refuses to run on anything older. The shebang is `/usr/bin/env python3`, which is Homebrew's
3.14 on both Macs; macOS's own `/usr/bin/python3` is 3.9 and is refused.

Exit 0: every entry ELIGIBLE (preview) or REMOVED (apply). Exit 1: at least one entry
refused, skipped (apply: refused at preview) or failed. Exit 2: the manifest, the preview or
the run itself was refused; nothing was removed.

## The home

The home is the passwd entry's home directory for the user running the tool, never `$HOME`
alone. If `$HOME` is unset or names anything else, the tool refuses the run (exit 2), so a
harness that moves `$HOME` cannot move the protected roots or the receipt log.

## Manifest

A JSON list. Each entry names one directory, except for `verified-archive`, which names one file.

```json
[{
  "path": "/Users/<you>/VoiceBar-rollback.noindex/VoiceBar-2.4.12-before-2.4.13.app",
  "kind": "app-bundle-with-release",
  "reason": "old VoiceBar rollback copy; the release asset stays downloadable",
  "authority": "owner ruling 2026-12-11, orc RULINGS row 55",
  "bundle_id": "com.voicelayer.voicebar",
  "version": "2.4.12",
  "release": {"repo": "EtanHey/voicelayer", "tag": "v2.4.12", "asset": "VoiceBar.zip"}
}]
```

`path`, `kind`, `reason` and `authority` are required non-empty strings; unknown fields are
refused. Paths are literal and absolute: no `~`, `$`, glob characters, `..` or trailing
slash. Every component must be spelled exactly as it is stored on disk: APFS opens
`.CODEX` or a differently normalised `café` as the real folder, so a spelling that differs
from the stored name (case or Unicode normalisation) is refused. An entry that is a
duplicate of, or nests inside, another entry is refused, compared the way APFS compares
names (case-folded, NFC), so a parent folder can never sweep the entries below it.

A manifest may mix kinds. Some rows keep proof files: a `retired-checkout` row's bundles and
patches, a `verified-archive` row's six receipt files and its `receipt_dir`, and an
`unreleased-bundle` row's `authority_file`. Before any row's own checks, one pass over the whole
manifest compares every target with every other row's proofs: a target that is another row's
proof file (the same device and inode, so a hard link counts), contains one or that row's
`receipt_dir`, or is a file inside another row's `receipt_dir` is a conflict. Every row in every
conflict is refused, in preview and again in apply, and each refusal names the other row. A row
refused for another reason still refuses the rows it conflicts with.

## Kinds (closed list)

| Kind | Eligible when |
|---|---|
| `app-bundle-with-release` | The path ends in `.app` and is not under `~/Applications` (an installed app is the installer's job); `Contents/Info.plist` has the entry's `CFBundleIdentifier` and `CFBundleShortVersionString`; the tag is the version or `v` + version; the GitHub release is published (not a draft) and has exactly one asset with that name and a `sha256:` digest; the downloaded asset matches the digest; and the bundle on disk equals the `.app` inside the zip: the same paths, file types, symlink targets, file contents (sha256) and executable bits. |
| `build-output` | The directory name is in `scripts/lib/trim-build-output-names.txt` (the `trim-builds` list). In practice this kind fits `.build`, `DerivedData`, `dist` and `.venv`; a real `node_modules` almost always holds a package named `*token*` (`js-tokens`, `gtoken`) and is refused by the secret deny list. For build output inside a worktree, including `node_modules`, use `scripts/trim-builds`, which also proves it is Git-ignored. |
| `cache` | The path, relative to the home, is on the closed list in the script: `.cache/pip`, `.cache/uv`, `Library/Caches/pip`, `Library/Caches/uv`, `.npm/_cacache`, `.bun/install/cache`, `Library/Caches/Homebrew`, `Library/Caches/org.swift.swiftpm`, `Library/Developer/Xcode/DerivedData`, `Library/pnpm/store/v11`. See [the pnpm store](#the-pnpm-store-v11-only). |
| `release-asset-copy` | The directory contains at least one file and only regular files directly inside it. Each file's exact name matches a single asset on the published GitHub release, and its SHA-256 matches that asset's `sha256:` digest. A missing digest, extra local file, subfolder or symlink refuses the whole directory. All deny lists apply. |
| `retired-checkout` | The exact home-relative root appears in `scripts/lib/retired-checkouts.txt`. All local commits, edits and stashes pass the archive checks below. No linked worktrees, matching open PRs, untracked files or unexpected ignored paths. All deny lists apply. |
| `unreleased-bundle` | An app bundle with no release (a local candidate build). All five checks below pass. |
| `verified-archive` | One regular file with one link under a Git checkout's ignored `docs.local/`. A clear scanner result, pack, Brain Drive verification, downloaded member and manifest must agree. The file must still match the recorded size and SHA-256 through its open descriptor. |

Anything else is refused. The `app-bundle-with-release` rule reads the zip without extracting it. `ditto`
packs extended attributes as AppleDouble members (`._name` beside `name`); those become
attributes on extraction, not files, so a `._name` member is ignored only when `name` is
also in the zip. Extended attributes are not compared on either side. A release asset that
cannot be read (for example a broken zip) refuses the entry.

## The pnpm store: v11 only

Only `Library/pnpm/store/v11` is on the list. pnpm 11 writes it. Removing it does not repair
itself: each project that used it needs its own `pnpm install` afterwards, and so does each global
install (`pnpm add -g`). The store is refused while a link the walk can reach still points into
it: registered projects and the global install folders, including symlinked `node_modules`
folders and the package links inside them; see [projects that use the store](#projects-that-use-the-store) for what the
walk does not reach. The other folders stay off: `v10` is the store that pnpm 10 uses, and
almost every file in `v3` also has another hard link outside it. The store root would sweep both.

pnpm 11 keeps its content index in SQLite at `v11/index.db`, in WAL mode, so `index.db-wal`
and `index.db-shm` sit beside it while pnpm runs. These three exact names, as regular files
directly in `v11`, are the only database names the deny list lets through, and only for this
cache path. They are pnpm's regenerable index, not the owner's data. Any other database file
in the store refuses: a second `.db`, an `index.db-journal`, or an `index.db` in a subfolder,
proven or not. The same names in any other cache still refuse.

### Store files are proven by hash, not by name

`v11/links` holds unpacked packages, so their names hit the deny lists all the time
(`RunnerListenerToken.swift`, `credentials.js`, a `tokenizers` folder, a test `.onnx`). For this
one cache entry, the preview proves which files are pnpm's own copies of package content before
it applies the deny lists:

- A regular file at `files/<hh>/<rest>` is a **store file** when the sha512 hex of its content is
  `<hh><rest>` (2 + 126 hex characters, with a trailing `-exec` removed first). A wrong hash, a
  wrong name length, a file in a subfolder or anything that is not a regular file is unproven.
- A regular file under `links/` is a store file when its sha512 **and** size equal those of a
  proven `files/` entry. Its name and place say nothing.
- A folder under `files/` or `links/` is proven when every file below it, at any depth, is a store
  file. A symlink or one unproven file anywhere below it leaves it unproven. An empty folder holds
  no bytes and counts as proven.

What the proof shows: an entry is a content-addressed copy that pnpm (or anything else) wrote into
the store, consistent with its own name. It does not show where the bytes came from. They are not
verified as published packages: `pnpm store add ./private.tgz` and pnpm's side-effects cache put
local tarballs and build output there too, and the store copy may be the only one.

What the proof exempts:

- A store file and a proven folder are exempt from the name deny lists (model, backup and most
  secret names: `*token*`, `*secret*`, `*credential*`, `*.pem`, `*.key` and the rest), except
  the names below.
- Never exempt, even when proven:
  - a regular file whose name ends in a database suffix: `.sqlite`, `.sqlite3`, `.db`, `.realm`,
    `.duckdb` or `.lmdb`, alone or followed by `-wal`, `-shm` or `-journal` (`state.db`,
    `x.sqlite3`, `y.db-wal`, `Z.SQLITE`), matched case-insensitively;
  - a file or folder with one of these key and credential names: `.env`, `.env.*`, `.netrc`,
    `.npmrc`, `.pypirc`, `auth.json`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*`, `id_dsa*`, `*.kdbx`,
    `*.keychain*`, `*.p12`, `*.pfx`.

  Packages almost never ship them, and a local tarball or build output that holds one may hold a
  real secret or the owner's data. Such an entry counts as unproven, and so does every folder above
  it, so it refuses the store.
- Only the ending of a file name counts. A proven file with a database word mid-name
  (`expo.modules.sqlite-58.0.18.pom` and its `.aar`, `.module` and checksum files, from
  `expo-sqlite`) is exempt like any other proven name. A folder named like a database
  (`expo.modules.sqlite/`, a Java package folder in that package) follows the folder rule: proven
  when every file below it is, and the files inside are still judged by their own names.
- The folder rules (a `.bin` under a `models`-type folder, a `.jsonl` under `sessions` or
  `projects`) are dropped only for a folder that is proven.
- The large-binary rule (`.bin` over 100 MiB) and every check that is not about a name (special
  files, mount points, Git metadata, the stat identity) still apply to store files.
- An unproven file keeps every check, so a file the owner put in the store (an `.env`, a
  `.safetensors`) has no matching hash and still refuses it.

Why this is acceptable: every exempt byte is a content-addressed copy inside pnpm's own store, and
the names most likely to be the owner's secrets or data are never exempt. The proof is not on any
other path: `v10`, the store root, another cache, another kind and a store layout nested deeper
in `v11` keep the plain deny lists.

Cost: the preview reads every file under `files/` and `links/` once (a hard-linked copy once).
`--apply` runs the whole proof again before it removes anything. The preview record keeps a
sha256 over every proven file's sha512, and apply refuses if its own proof differs, even when
the stat identity of the tree is unchanged. Apply's proof also keeps each regular file's stat
(device, inode, type, size, mtime, ctime and link count) and, for files under `files/` and
`links/`, the sha512 it read. The removal compares the stat again right before each unlink. A
file rewritten in place after the proof (any write changes the ctime, even one that keeps the
size and puts the mtime back) stops the removal at that file.

Hard links inside the store: unlinking one name of a file changes the ctime and lowers the link
count of its other names. So before the first unlink, the removal groups the planned files by
inode. A name whose inode this run already unlinked under another name passes when its device,
inode, type, size and mtime are unchanged, its link count is lower by exactly the number of names
already removed, and its bytes, read again, have the sha512 the proof read. Anything else (a
same-size rewrite with the mtime put back, a new hard link) stops the removal before that name.
A hard-linked group with a name the proof did not hash (outside `files/` and `links/`, such as
`index.db`) refuses before the first unlink, with nothing removed.

Hard links in general: no directory kind refuses a file with more than one link. The remover
unlinks the names inside the tree. A file also linked from outside the tree keeps its other name
and its data. The preview counts its bytes only when every one of its links is inside the tree.
Only `verified-archive` requires a link count of one.

### Projects that use the store

`v11/links` is pnpm's global virtual store. A project that uses it (`virtualStoreType: global`,
or `enableGlobalVirtualStore`) and a global install (`pnpm add -g`) have a `node_modules` made of
symlinks into `links/`. Removing the store leaves those links dangling, and the in-use check
(`lsof +D`) only sees open files. So before the store can be eligible, the preview looks for them:

- **Registered projects.** `projects/` holds pnpm's symlinks to the projects that use the store.
  When it exists it must be a real folder (not a symlink or a file), even when `links/` is
  missing, and it may hold only symlinks: a regular file or folder in it refuses the store. Each
  link's target is resolved from the link's own folder. A target that does not exist is a stale
  registration and is skipped.
- **Global installs.** `~/Library/pnpm/global` and, when `$PNPM_HOME` is set, `$PNPM_HOME/global`
  are checked too, when they exist.
- **The roots themselves.** Before a project or global folder is opened, its own path is resolved
  one symlink at a time. If any of those symlinks sits in the store, or the path ends in it, the
  store refuses: `in use: <root> resolves into the store`.
- **The walk.** Each live root is walked without following symlinks: every folder outside
  `node_modules` (so nested workspace packages are found), except `.git`, and 5 levels inside
  each `node_modules`, counted again from each nested `node_modules` (enough for
  `.pnpm/<pkg>/node_modules/@scope/<name>`, and for a scoped link inside a nested install such as
  `a/node_modules/b/node_modules/@scope/pkg`). A `node_modules` that is itself a symlink is
  resolved and, unless it resolves into the store (a hit), walked as a `node_modules`. A folder
  reached again (by such a symlink, or as a nested root) is walked again whenever the new visit
  goes further down than every earlier one, so a folder first listed deep inside one install is
  listed in full when a symlinked `node_modules` points straight at it.
- **What the walk does not reach.** Any other symlinked folder, such as a symlinked workspace
  package folder, is checked as a link (a hit if it resolves into the store) but not walked into.
  An install reachable only through it, outside every registered project and global folder (for
  example `proj/packages/app -> ~/external-app` with `~/external-app/node_modules` linking into
  the store), is not scanned unless that folder is registered itself.
- **What counts.** Every symlink met is resolved the way the kernel does, one hop at a time. It
  counts when any hop passes through the store: a symlink followed on the way sits in the store
  (anywhere in `v11`, not only `links/`), a `..` steps back out of a store folder, or the path
  ends in it. A link whose end is outside the
  store but whose chain passes through `v11/links/alias` breaks when the store goes, so it counts.
  Any spelling counts too (case, a symlinked alias, or an alias such as a firmlink), because
  membership is judged by folder identity, not by path text. A chain of more than 40 symlinks is
  a loop that resolves nowhere; only its hops so far are judged.

Any hit refuses the store: `in use: <n> links from <project, home shortened> into the store`,
naming the first two projects. Reinstall those projects (or remove their `node_modules`) first.
The walk fails closed: more than 2,000,000 entries in all (each registration counts as one), a
folder more than 64 levels below its project, a folder it cannot read or `$PNPM_HOME` that is not
an absolute path refuses, naming why. `--apply` runs the check again during its own preview, and
once more right before the removal, before its last tree identity walk, so a project that starts
linking in after the preview refuses then. The remover unlinks the `projects/` symlinks and never
follows them, so the projects they point at are untouched.

## `release-asset-copy`: copies of published files

Give only the repository and tag in `release`. The tool looks up each local file by name
and checks its bytes without downloading or opening the remote asset. The release may
have other assets you didn't copy. Any extra hidden file in the folder, including Finder's
`.DS_Store`, causes the tool to refuse the entire entry.

For example, this folder holds `VoiceBar.zip`.

```json
[{
  "path": "/Users/<you>/Gits/voicelayer/.build.noindex/voicebar-release/2.4.18",
  "kind": "release-asset-copy",
  "reason": "The published release keeps the same VoiceBar.zip",
  "authority": "<who authorized removing this copy and where>",
  "release": {"repo": "EtanHey/voicelayer", "tag": "v2.4.18"}
}]
```

## `verified-archive` files

Give the original file in `path` and the absolute receipt folder in `receipt_dir`.
The folder name must match the checkout name. For example, a synthetic entry is

```json
[{
  "kind": "verified-archive",
  "path": "/Users/<you>/Gits/sample/docs.local/chapter/notes/page.txt",
  "receipt_dir": "/Users/<you>/archive-receipts/sample",
  "reason": "The downloaded archive contains this exact file",
  "authority": "Example owner decision, row 1"
}]
```

Git must identify the checkout from the file's parent and report both `docs.local/`
and the file as ignored. All deny lists apply. The six proof files below must be regular
files without symlinks, each at most 16 MiB. These are local receipts. The remover does
not contact Drive or authenticate who wrote them.

- `pack.json` and `verify.json` must record successful pack and verify steps for the
  same archive. Verification must record upload and verification times and no removal.
  `recovery.json` must say `VERIFIED` for the same Drive ID. Its `archive_bytes` and
  SHA-256 must match both pack and verify records. Its `bytes` counts unpacked files.
- `MANIFEST.json` ties the local archive to the source directory. The pack's
  `local_path`, scanner root and manifest source must agree exactly. Verification can
  have a null `local_path` because its `archive` identifies the pack. A populated source
  must agree. For the example, if the source ends in `chapter`, the manifest and scanner
  list `notes/page.txt` and recovery lists `chapter/notes/page.txt`. The lists must
  agree on every path, size and SHA-256, with no duplicate members.
- `receipt.json` must contain one `CLEAR` scan with zero `heldMembers`, no held rows
  and no reasons. The pack must have no holds and `held.tsv` must contain only the
  `path` and `reasons` header. Any hold refuses the unit.

Preview binds the file identity, content hash and hashes of all six proof files.
Apply repeats the checks, including a fresh read of the receipts and file immediately
before removal. It rechecks the name and identity through the held parent descriptor
and unlinks only that file. Empty directories stay in place. Local packs and verification
downloads are outside this kind.

## `retired-checkout`

The list takes one exact home-relative path per line. `#` starts a comment. Only
`Gits/cmux` is listed. This synthetic example shows a working patch and a stash patch.

```json
[{
  "path": "/Users/<you>/Gits/cmux",
  "kind": "retired-checkout",
  "reason": "The checkout has been archived",
  "authority": "Example retirement record, row 7",
  "bundles": ["/Users/<you>/archives/history.bundle"],
  "patches": ["/Users/<you>/archives/work.patch", "/Users/<you>/archives/stash0.patch"]
}]
```

- Give at least one bundle and a list of patches (empty for a clean checkout without
  stashes). Use absolute paths to regular files outside all removal targets, without symlinks.
  Each bundle must pass `git bundle verify` and unpack in a fresh bare repository. List
  prerequisite bundles first. Git checks the imported objects and walks the bundle heads.
- Every local ref, including `refs/remotes/*`, tags and `refs/stash`, plus HEAD and each
  older stash, must resolve to a commit reachable from those heads or a live
  `git ls-remote` tip present locally. A tracking ref itself needs proof of coverage.
- Use a non-bare main checkout with its own `.git` directory. Its top level permits only
  the files `HEAD`, `config`, `description`, `index`, `packed-refs`, `FETCH_HEAD`, `ORIG_HEAD`
  and `COMMIT_EDITMSG`, the directories `info`, `logs`, `objects`, `refs` and `hooks`, and
  empty `branches` or `worktrees` directories. Unknown entries, operation state, linked
  worktrees, populated submodules, `.git/modules` even after deinit, and `.git/lfs` refuse.
- Git runs with system and global configuration disabled. Before inspecting the checkout,
  the guard reads the local config without following includes. It refuses `filter.*`,
  `diff.*.textconv`, `diff.*.command`, `diff.external`, `core.sshCommand`, `core.fsmonitor`,
  `core.hooksPath`, `credential.*`, `url.*`, `gpg.*`, `merge.*.driver`, `include.*` and
  `includeIf.*`. A `filter=` or `diff=` assignment in any `.gitattributes` or
  `.git/info/attributes` also refuses the checkout.
- The guard refuses any `.git/info/grafts` file, even an empty one, and disables grafts.
  It refuses any ref under `refs/replace/` and disables replacement objects.
  Git ignores the commit-graph so cached parent links cannot distort the remote proof.
- The guard checks raw GitHub fetch and push URLs before any rewriting. It converts
  accepted GitHub SSH and HTTPS forms to HTTPS for live advertisements, runs outside
  the checkout and permits only the HTTPS transport.
- Supply the exact bytes of `git diff --binary HEAD` and `git diff --cached --binary HEAD`
  for each nonempty result. One patch covers identical diffs. The tool disables external
  diff and text conversion. Each stash needs the SHA-256 match of
  `git stash show -p --binary --include-untracked stash@{N}` or
  `git show --format=oneline -p --binary stash@{N}`. A combined diff can omit files,
  so the stash commit and its parents must survive independently.
- Untracked non-ignored files always refuse. Git lists ignored paths with `--directory`,
  counting a collapsed directory once. Only directories named in
  `scripts/lib/trim-build-output-names.txt` and the exact cache paths above relative to
  the checkout can hold ignored output. The content checks still inspect every descendant,
  including Git metadata.
- The tool queries open PRs with `gh` for all GitHub fetch and push repositories. A PR
  from EtanHey or a configured owner matching a local branch name or commit refuses.
  Unknown remote formats, failed queries, incomplete results and reaching the 1,000-PR
  query limit refuse. Archive and PR checks repeat before removal.

## `unreleased-bundle`: five checks

There is no release asset to compare against, so the owner's ruling, the build identity and
the bundle's place on disk stand in for it. Every check runs on every preview and apply, and
all five run once more right before the deletion, in an order that keeps the answers that can
change at any moment fresh: first the slow ones (`identity`, then `not_installed`, whose
LaunchServices lookup can take up to 60 s, then `rollback_store`), then the tree identity walk,
and last `authority` (the record's bytes and line) and `no_process`. Only the root
re-confirmation sits between those two and the removal, so a record edited or a process started
during a slow check is still seen. Each check's result (`pass`, `fail: <why>` or
`not evaluated`) goes into the receipt row; any failure, or any check that cannot be
evaluated, refuses the entry. When the path itself is refused (a symlink, missing), the five
are not evaluated.

```json
[{
  "path": "/Users/<you>/<rollback store>/<App>-<version>-candidate.app",
  "kind": "unreleased-bundle",
  "reason": "<why this candidate build can go>",
  "authority": "<who ruled, where>",
  "authority_file": "/Users/<you>/<path to the record file holding the ruling>",
  "authority_line": "<the ruling line, verbatim; names <version> and this bundle>",
  "bundle_id": "<CFBundleIdentifier>",
  "version": "<version>",
  "identity": {"commit": "<40-character commit SHA>"}
}]
```

1. **`authority`, owner authority pinned to a record.** `authority_file` (an absolute path)
   and `authority_line` are required; the free-text `authority` alone is refused for this
   kind. The record is opened without following a symlink, must be a regular UTF-8 file under
   16 MiB reached by no symlink, and must hold `authority_line` as one whole line, verbatim
   (a trailing `\r` is ignored). The line must contain the entry's `version` and name this
   bundle, not just its version: the bundle's file name, at least 8 leading hex digits of the
   `identity` commit, or the `identity` tag, each as a whole token. A token ends where no name
   character follows, so `2.4.0.` ending a sentence counts and `2.4.0.x`, `v2.4.0-rc1`,
   `x01234567`, `name_01234567_x`, `01234567.app.old`, `<other>-01234567.app` or `<name>.app.old`
   do not. `authority_file` must not lie inside the bundle (the removal would delete its own
   record), judged by climbing `..` from the record's folder and comparing each folder's device and
   inode with the bundle's, so another spelling of the same folder (a firmlink such as
   `/System/Volumes/Data/Users/...`) is still caught; a folder that cannot be read refuses. There is
   no allow-list of record folders. If the ruling line fails its one-line, version or bundle-name
   checks, one refusal lists every failing line check and prints a JSON-quoted
   `example authority_line` built from this entry's bundle file name and version. The existing
   checks still apply: the example is a wording aid, and the owner's record must contain the
   chosen line verbatim before preview can pass. The receipt row
   records `authority_file`, `authority_line`, the line number and the record's sha256. The
   preview binds that sha256: if the record's bytes change before apply, even with the line
   kept, nothing is removed.
2. **`identity`, tied to a commit or a tag.** `identity` holds exactly one of `commit` (a full
   40-character lowercase SHA) or `tag` (which must be `version` or `v` + `version`).
   `Contents/Info.plist` must carry the entry's `CFBundleIdentifier` and
   `CFBundleShortVersionString` and the build stamps VoiceLayer's `flow-bar/build-app.sh`
   writes: for a commit, `GitCommit` must be a full SHA equal to it and `GitDescribe` must not
   end in `-dirty` and must be what `git describe --tags --dirty --always` prints for that
   commit: the version tag (`version` or `v` + `version`) or `<tag>-<n>-g<abbrev>` with
   `<abbrev>` a prefix of the commit. A bare abbreviated SHA (no tag reachable, or
   `build-app.sh`'s `rev-parse --short` fallback when `describe` fails) never carries `-dirty`,
   so it cannot say the tree was clean and is refused. For a tag, `GitDescribe` must equal the
   tag exactly (a build made after the tag reads `<tag>-<n>-g<sha>` and is refused). A missing
   or short stamp refuses: the tool cannot tell what the bundle is.
3. **`not_installed`, not the installed app.** LaunchServices is asked which app the system
   launches for `bundle_id` (`osascript -l JavaScript`, `NSWorkspace
   URLForApplicationWithBundleIdentifier`, the bundle id passed as an argument). If that app
   is the target, resolves to it through symlinks, or is the same directory, the entry is
   refused. Every `.app` anywhere under `/Applications` and `~/Applications` is checked the
   same way: the scan walks every folder below them, follows symlinked folders (each folder
   once, so a link cycle ends), matches the `.app` extension in any case (`Fixture.APP`), and
   does not descend into a `.app`. A folder it cannot list, or a link it cannot read for any
   reason but "gone" or "dangling", refuses, and so does a scan deeper than 32 folders or larger
   than 50,000 folders: a scan that stops early cannot rule anything out. (On the M4 the real
   scan is 743 folders, 11 deep, 66 `.app`s, under 0.1 s.) No answer from LaunchServices (no
   `osascript`, an error, an unreadable answer) refuses; an explicit "no app registered" passes.
4. **`no_process`, nothing running from inside.** The kernel's executable path for every
   process (`libproc`: `proc_listallpids`, `proc_pidpath`) is compared with the target,
   directly and resolved; any process whose executable is inside the bundle refuses. A process
   that exits mid-listing is skipped; any other unreadable process refuses. The `lsof` busy
   check below runs as for every kind.
5. **`rollback_store`, inside a rollback store.** The target must sit inside a folder on
   `ROLLBACK_STORES` in the script (relative to the home, exact spelling), today only
   `VoiceBar-rollback.noindex`, and not inside another `.app` there (the extension compared in
   any case, so `Outer.APP/Contents/<target>.app` is refused).

The content deny lists stay on for this kind for user data a build never produces
(`database`, `backup`, `session history`) and for secrets, minus three name patterns: `*token*`,
`*secret*` and `*credential*` are dropped, because a real VoiceBar bundle holds hundreds of
`node_modules` files named that way (type definitions such as `credentials.d.ts`), all build
products. The rest of the secret list (`.env*`, `*password*`, `*.pem`, `*.key`, `id_*`, `*.p12`,
`*.pfx`, `*.keychain*`, `*.kdbx`, `.netrc`, `.npmrc`, `.pypirc`, `auth.json`) still refuses; the
real rollback store has no file matching any of them. The `model` list is off: an app bundle
ships models (`silero_vad.onnx`), and the commit or tag rebuilds them. All the structural
refusals below still apply.

## Refusals (the whole entry; nothing removed)

- The path, or any directory on the way to it, is a symlink; the path is missing or has the wrong type;
  a component is not spelled as stored on disk.
- Outside the home; the home itself or a top-level home directory; inside a protected root
  (`~/.claude`, `~/.codex`, `~/.t3`, `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.config`, `~/.golems`,
  `~/.gemini`, `~/.docker`, `~/.kube`, keyrings, `Library/Keychains`, Mail, Messages, iCloud
  and CloudStorage folders, Group Containers, MobileSync), compared case-folded and NFC.
- Inside Git metadata (any component that folds to `.git`); a Git repository root, or any `.git`
  inside (only `retired-checkout` permits its own root and immediate `.git` directory);
  a mount point, or a mount inside; a special file inside (FIFO, socket, device).
- A process has a file open under the path (`lsof -nP +D` for directories, `lsof -nP --` for
  individual files). An lsof warning, error or timeout also refuses.
- Any name inside (and the entry's own name) matching a deny list, compared case-insensitively:
  - database: `*.sqlite*`, `*.db`, `*.db-*`, `*-wal`, `*-shm`, `*-journal`, `*.realm`, `*.duckdb`, `*.lmdb`
  - model: `*.gguf`, `*.ggml`, `*.safetensors`, `*.onnx`, `*.mlmodel*`, `*.mlpackage*`, `*.pt`, `*.pth`,
    `*.ckpt`, `*.h5`, `*.tflite`; `*.bin` under a `models`/`model`/`huggingface`/`hub`/`weights`
    directory or over 100 MiB
  - backup: `*backup*`, `*.bak`, `Backups.backupdb`, `*.backupbundle`, `*.sparsebundle`,
    `.com.apple.timemachine*`, `*.inProgress`, `.timemachine`
  - session history: `*.jsonl` under a `sessions` or `projects` directory
  - secret: `.env*`, `*secret*`, `*token*`, `*credential*`, `*password*`, `*.pem`, `*.key`, `id_*`,
    `*.p12`, `*.pfx`, `*.keychain*`, `*.kdbx`, `.netrc`, `.npmrc`, `.pypirc`, `auth.json`

The `*` patterns are real wildcards: `state.sqlite4`, `state.sqlite.tmp`, `x.mlmodelc` and
`x.mlpackage` are all refused.

The deny lists apply in full to `build-output`, `cache`, `retired-checkout` and `release-asset-copy`,
except pnpm's own index files and hash-proven store files in [the pnpm store](#the-pnpm-store-v11-only)
(never for a file ending in a database suffix or the key and credential names listed there).
A `node_modules` tree with
a file such as `token.js` is refused. For `app-bundle-with-release` the content lists are
replaced by the exact release comparison: a VoiceBar bundle ships `silero_vad.onnx` and
`node_modules` files named `*token*`, and every one of those bytes is in the public release
asset, so removing the copy loses nothing that cannot be downloaded again. One extra,
missing or changed file refuses the bundle. The structural refusals above still apply to it.

## Preview, then apply

Preview evaluates every entry and prints `verdict, bytes, kind, path, why`. It writes
`~/.golems/guarded-remove/previews/<id>.json`, binding the sha256 of the exact manifest bytes,
the host, and for each eligible entry the root directory's device and inode plus a digest of
its tree identity (the root's device, and every entry's inode, mtime, size and mode). The id
is a hash of that record. A preview from an earlier version of the tool is refused.

`--apply --preview <id>` refuses unless the preview exists on this host, is under 24 hours old,
and the manifest bytes are unchanged. It then reruns every check (including the release
download and comparison). If any entry that was eligible at preview is no longer eligible, or
its root or tree identity moved, nothing is removed. Entries refused at preview are skipped
(and the run exits 1).

Directory removals then run in this order, with nothing slow between the checks and the removal.
The single-file sequence is under [verified archive files](#verified-archive-files).

1. The lsof busy check (it can take minutes on a large tree).
2. The path is opened from `/` one component at a time with `O_NOFOLLOW` and the spelling
   check, keeping file descriptors for the parent and the target. The structural and bundle
   checks run on those descriptors.
3. The root's device and inode, read from the open descriptor, must equal the preview's, and
   the tree identity, read through the descriptor, must equal the preview's digest. The same
   walk records every entry's device, inode and file type by relative path; because the digest
   matched, that set is exactly the previewed tree.
4. The path is opened from `/` again and must still reach the same parent and root inodes.
5. The tool's own walk removes the contents through open directory descriptors, starting at
   the root descriptor. Each entry is stat'ed through its directory's descriptor and must be
   the recorded entry at that path (same device, inode and type); anything else, including a
   new entry, stops the run with `tree changed during removal` and removes nothing more. A
   directory is opened with `O_NOFOLLOW` through its parent's descriptor, its descriptor must
   be the recorded directory, the walk recurses on that descriptor, and the emptied directory
   is `rmdir`-ed by name only after the name is confirmed once more to be it. A file or
   symlink is `unlink`-ed through its directory's descriptor right after its stat. Then, only if
   the name in the held parent is still that root, `rmdir` removes the empty root. The
   standard-library tree removal is not used.

So the deletion is bound to the directories that were checked, not to the path. A directory
renamed into the path, or into any directory below it, after step 4 is never opened: its
contents are not touched, the run stops (exit 1, verdict FAILED), and an `rmdir` could only
ever remove an empty directory. A parent replaced after step 4 changes nothing either,
because the work goes through the held descriptors. The tool
never calls `rm`, `trash` or `mv`, and never uses the Trash. A failure stops the run; later
entries are not touched. Bytes are allocated blocks counted once per inode, as `trim-builds`
counts them; APFS clones and snapshots mean the volume may gain less.

## Receipts

`~/.golems/guarded-remove/receipts.jsonl` (directory 700, file 600, append-only). The
directory must be outside every repository: the tool runs `git rev-parse` there with every
`GIT_*` variable removed and the C locale, and only git's own `not a git repository` answer
(exit 128) counts. Any other exit or output refuses, and so does a work tree, a bare
repository or Git metadata at or above the directory. One JSON row per entry per run,
previews and refusals included: time, host, caller (`T3CODE_THREAD_ID` when set, the user and
parent pid), mode, preview id, path, kind, reason, authority, bytes, verdict and why;
`unreleased-bundle` rows add `authority_file`, `authority_line`, `authority_line_number`,
`authority_sha256` and `checks` (each of the five checks and its result). A
refused manifest, preview or run, including an unexpected error, is logged as a row with no
path and exits 2.

## Limits

These checks are not filesystem fencing. POSIX cannot unlink through a file handle, so each
file and symlink is unlinked by name a fraction of a millisecond after its stat: a file
swapped in at that name inside that window is lost. Only a file can be lost this way;
directories cannot, since every directory is opened and checked through a descriptor and
`rmdir` removes only an empty one. An empty directory swapped in just before its `rmdir` is
the only by-name directory removal left, and it holds nothing. A process already inside the
checked tree can also make the run stop partway, leaving the rest of the checked tree in
place. Run it after producers have stopped (quit the app first). Network access to GitHub (`gh`, logged in) is
needed for `app-bundle-with-release` and `release-asset-copy`. `unreleased-bundle` needs macOS (`osascript` and `libproc`);
elsewhere its `not_installed` and `no_process` checks cannot be evaluated and the entry is
refused. A process started from a symlink inside the bundle that points outside it runs the
outside executable and is not counted; the identity check reads the build's own stamps and
cannot prove a bundle's files were not edited after the build.
