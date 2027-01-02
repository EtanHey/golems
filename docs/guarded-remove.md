# Remove a directory or a single file

git-guardian denies `rm -r` outside the few cleanups it can prove safe, and moving a folder
to the Trash or deleting it from an interpreter one-liner is a workaround. When a ruling says a directory
goes, `scripts/guarded-remove` is the one sanctioned route. It removes exact, listed
directories, verified archive members, Drive-verified recordings and eligible worktree scratch under your home after checks,
and logs every verdict. Only an approved old Homebrew keg can be outside your home.

## Which copy to run

One route, the same on both Macs:

1. If `~/.golems/current/scripts/guarded-remove` exists, run that one: the reviewed,
   released copy the golems installer put there.

   ```sh
   ~/.golems/current/scripts/guarded-remove --manifest rollback.json                   # preview, prints an id
   ~/.golems/current/scripts/guarded-remove --manifest rollback.json --apply --preview <id>
   ```

2. Until an installed release carries it, run the golems root checkout's copy, with that
   checkout clean (`git status --porcelain` prints nothing) and its `HEAD` equal to
   `origin/master` after a fetch, using Homebrew's Python:

   ```sh
   /opt/homebrew/bin/python3 <golems root>/scripts/guarded-remove --manifest rollback.json
   ```

Never run a worktree's or a feature branch's copy. Preview and apply with the same copy: a
preview records the sha256 of the remover that made it, and apply refuses a preview made by
other remover bytes (see [Preview, then apply](#preview-then-apply)).

It needs Python 3.11 or newer (the removal goes through directory file descriptors) and
refuses to run on anything older. The shebang is `/usr/bin/env python3`, which is Homebrew's
3.14 on both Macs; macOS's own `/usr/bin/python3` is 3.9 and is refused.

The release ships its lists beside the script, including `scripts/lib/drive-raw-roots.txt`,
`scripts/lib/listed-places.txt`, `scripts/lib/trim-build-output-names.txt`,
`scripts/lib/retired-checkouts.txt`, `scripts/lib/ruled-folders.txt`, `scripts/lib/store-work-copies.txt`,
`scripts/lib/published-package-files.txt`
and `scripts/lib/kept-models.txt` (`scripts/release/shipped-paths.json`). It finds them
through its resolved path, so `~/.golems/current/scripts/guarded-remove` reads them from the
release directory `current` points at.

Exit 0: every entry ELIGIBLE (preview) or REMOVED (apply). Exit 1: at least one entry
refused, skipped (apply: refused at preview) or failed. Exit 2: the manifest, the preview or
the run itself was refused; nothing was removed.

## The home

The home is the passwd entry's home directory for the user running the tool, never `$HOME`
alone. If `$HOME` is unset or names anything else, the tool refuses the run (exit 2), so a
harness that moves `$HOME` cannot move the protected roots or the receipt log.

## Manifest

A JSON list. Each entry names one directory, except for `drive-verified-raw` (one recording with an optional twin), `verified-archive` and
`model-graph` (one file each) and `worktree-scratch`, `ignored-eval-run`, `listed-output` and `archive-work-copy` (one directory or one
regular file each).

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

`path`, `kind`, `reason` and `authority` are non-empty strings. Only `runtime-copy` may omit `reason`. Unknown fields are
refused. Paths are literal and absolute: no `~`, `$`, glob characters, `..` or trailing
slash. Every component must be spelled exactly as it is stored on disk: APFS opens
`.CODEX` or a differently normalised `café` as the real folder, so a spelling that differs
from the stored name (case or Unicode normalisation) is refused. An entry that is a
duplicate of, or nests inside, another entry is refused, compared the way APFS compares
names (case-folded, NFC), so a parent folder can never sweep the entries below it.

A manifest may mix kinds. Some rows keep proof files, including every [owner list](#listed-output), a `retired-checkout` row's bundles and
patches, a `verified-archive` or `archive-work-copy` row's six receipt files and its `receipt_dir`, an
`unreleased-bundle` row's `authority_file`, and the `ruling_file` of any `ruled-folder`, `ignored-eval-run`,
`drive-verified-raw`, `hub-model`, `store-work-copy` or `archive-work-copy` row. A `store-work-copy`
row also protects its `live_store` and `backup`. A `runtime-copy` row protects its shared executable.
Before any row's own checks, one pass over the whole
manifest compares every target with every other row's proofs: a target that is another row's
proof file (the same device and inode, so a hard link counts), contains one or that row's
`receipt_dir`, or is a file inside another row's `receipt_dir` is a conflict. Every row in every
conflict is refused, in preview and again in apply, and each refusal names the other row. A row
refused for another reason still refuses the rows it conflicts with.

## Kinds (closed list)

| Kind | Eligible when |
|---|---|
| `app-bundle-with-release` | The path ends in `.app` and is not under `~/Applications` (an installed app is the installer's job); `Contents/Info.plist` has the entry's `CFBundleIdentifier` and `CFBundleShortVersionString`; the tag is the version or `v` + version; the GitHub release is published (not a draft) and has exactly one asset with that name and a `sha256:` digest; the downloaded asset matches the digest; and the bundle on disk equals the `.app` inside the zip: the same paths, file types, symlink targets, file contents (sha256) and executable bits. |
| `build-output` | The directory is a [Cargo target](#cargo-target) or its name is in `scripts/lib/trim-build-output-names.txt` (the `trim-builds` list): `.build`, `DerivedData`, `dist`, `.venv`, `node_modules`, `.next` and the rest. The folder sits in a Git checkout, and no checkout around it tracks a file in it. A `node_modules` or `.next` must also [prove it can be made again](#node_modules-and-next-must-be-regenerable): Git ignores it, with a manifest or lockfile beside it. Names inside are judged [by place](#names-judged-by-place-build-output-and-cache), so a package file such as `tokenize.js` is accepted. In a `.venv`, installation records can also prove packaged models, backup scripts, files with secret-like names and credential examples. Under `~/.t3`, only `.next` inside a registered worktree qualifies. Use `scripts/trim-builds` for other worktree builds. A SwiftPM build folder below `<checkout>/.build.noindex` follows [its own rule](#build-output-inside-buildnoindex) instead, and `.build.noindex` itself is always refused. |
| `cache` | The path, relative to the home, is on the closed list in the script: `.cache/pip`, `.cache/uv`, `Library/Caches/pip`, `Library/Caches/uv`, `.cache/uv/archive-v0`, `Library/Caches/uv/archive-v0`, `.npm/_cacache`, `.bun/install/cache`, `Library/Caches/Homebrew` or one of its `downloads`, `npm_cache`, `pip_cache/http-v2` and `cargo_cache` folders, `Library/Caches/org.swift.swiftpm`, `Library/Developer/Xcode/DerivedData`, `Library/pnpm/store/v11`. See [the pnpm store](#the-pnpm-store-v11-only). Names inside are judged [by place](#names-judged-by-place-build-output-and-cache), except in the uv caches and the pnpm store, which keep their own proofs. The SwiftPM cache allows its two regular indexes `manifests/manifest.db` and `package-collection.db` and their `-wal` and `-shm` files at those exact paths only. The collection sidecars require the main index. |
| `hub-model` | Exactly `~/.cache/huggingface/hub/models--<org>--<name>`, not on `scripts/lib/kept-models.txt`, named by a `ruling_file`. Every file is [proven public by content](#hub-model-a-downloaded-hugging-face-model) against the hub's public listing for its snapshot's commit, and downloadable with no login (not private, gated or disabled). Its shared files in the hub's `blobs/` go with it when nothing else links them. |
| `ignored-eval-run` | One Git-ignored file or directory at `docs.local/evals/<set>/<name>` in a registered linked worktree. The [ruling file](#ignored-eval-run) must name the exact target, and the scratch checks apply. |
| `release-asset-copy` | The directory contains at least one file and only regular files directly inside it. Each file's exact name matches a single asset on the published GitHub release, and its SHA-256 matches that asset's `sha256:` digest. A missing digest, extra local file, subfolder or symlink refuses the whole directory. All deny lists apply. |
| `runtime-copy` | One unused Node or Bun file outside the shared Vite+ folder matches the same version there by SHA-256. [Runtime copies](#runtime-copies) |
| `old-keg` | One unused older Homebrew release with a newer rollback version still installed. [Old kegs](#old-kegs) |
| `retired-checkout` | The exact home-relative root appears in `scripts/lib/retired-checkouts.txt`. All local commits, edits and stashes pass the archive checks below. No linked worktrees, matching open PRs, untracked files or unexpected ignored paths. All deny lists apply. |
| `released-clone` | One [finished stand-alone clone](#released-clone) under `Gits/<repo>-worktrees/` with the owner's written release, a matching main checkout and live proof of its history on origin. The tree must be clean unless `saved_to` proves copies of loose files. |
| `review-clone` | A [finished review clone](#review-clone) in an ignored build folder, directly under `~/.t3/worktrees/<repo>/` or beside the keeper with a local or missing origin. Name the checkout that stays and any bundles that preserve local history. |
| `listed-output` | One file or folder in a listed home location, ignored build output or ignored notes area. The owner releases the [exact inventory](#listed-output) by hash. |
| `ruled-folder` | One directory outside Git whose exact home-relative path is in `scripts/lib/ruled-folders.txt`. The [ruling file](#ruled-folder) names the exact directory and binds each accepted web asset by path and SHA-256. |
| `store-work-copy` | One [listed database rehearsal folder](#store-work-copy) in Library/Caches or a checkout's .build.noindex, with an exact ruling, a live SQLite store and a newer, finished backup. |
| `unreleased-bundle` | An app bundle with no release (a local candidate build). All five checks below pass. |
| `verified-archive` | One regular file with one link under a Git checkout's ignored `docs.local/`. A clear scanner result, pack, Brain Drive verification, downloaded member and manifest must agree. The file must still match the recorded size and SHA-256 through its open descriptor. |
| `drive-verified-raw` | One approved recording with matching local hashes and fresh Drive metadata, optionally with a local twin. See [raw recordings](#raw-recordings). |
| `archive-work-copy` | One copy an archive job left behind: its stage, its verification download folder or a pack file. The receipts agree, Drive has the archive now, and every byte in the copy is in it. See [its section](#archive-work-copy). |
| `moved-aside-app` | One signed VoiceBar copy that an update set aside. It equals a published release, or it was moved in more than 7 full days ago and holds only files its signature lists. See [its section](#moved-aside-app). |
| `model-graph` | One Git-ignored `.dot` or `.json` file below `<checkout>/.build.noindex/` whose content is a state graph the TLA+ model checker TLC wrote. See [its section](#model-graph). |
| `codeql-database` | One [idle CodeQL database](#codeql-database) below a checkout's ignored `.build.noindex/`, with a language marker and its matching database folder. |
| `source-copy` | One ignored [unpacked copy of known commits](#source-copy) below a checkout's `.build.noindex/` or `.build/`. Every file is in a listed commit, is bytecode of such a file or has an identical saved copy. |
| `identical-copy` | One ignored [folder of duplicates](#identical-copy) directly under `docs.local/` or `.build.noindex/`. Every file has an identical copy in a folder you keep. |
| `worktree-scratch` | One untracked directory or regular file in a registered linked worktree, with no tracked children and with HEAD reachable from the local remote default ref. The common refusals, scratch limits and link checks apply. |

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
  - a file or folder with one of these key and credential names: `.env*`, `.netrc`,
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

For directory kinds that permit hard links, the remover
unlinks the names inside the tree. A file also linked from outside the tree keeps its other name
and its data. The preview counts its bytes only when every one of its links is inside the tree.
Single-file targets must have a link count of one.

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

## `build-output` inside `.build.noindex`

VoiceLayer keeps `<checkout>/.build.noindex` as a mixed parent: SwiftPM build folders sit beside QA
evidence (captures, stills, review shots), Git bundles, scripts and model files. So:

- **The parent never goes as one row.** A `build-output` row for `.build.noindex` is refused, and the
  refusal names what it holds: the entries that are not proven SwiftPM build folders (up to five,
  with a count), the model files found anywhere inside, and the build folders that can go one row each.
  This holds even when every entry is a build folder; list those folders instead.
- **A folder at any depth below it goes as its own `build-output` row** when it is a proven SwiftPM build folder.
  Every step must be a plain directory, with no link, enclosing app bundle or intervening Git checkout.
  The selected folder must meet all of these conditions.
  - its top level holds only names SwiftPM writes, each as the one entry type SwiftPM gives it, or Finder's
    `.DS_Store` file. One other name, such as a capture, a log, an `.app` or a suffixed triple
    (`arm64-apple-macosx.app`, `arm64-apple-macosx-release.zip`), refuses it and is named, and so does a known
    name of the wrong type (a `debug.yaml/` folder, an `out` file), with both types in the reason:

    | Type | Names |
    |---|---|
    | file | `.lock`, `workspace-state.json`, `debug.yaml`, `release.yaml`, `plugin-tools.yaml`, `build.db`, `manifest.pif`, `.buildSystem_debug`, `.buildSystem_release`, `CACHEDIR.TAG`, `.DS_Store` |
    | directory | `artifacts`, `checkouts`, `repositories`, `index-build`, `out`, `plugins`, `prebuilts`, `arm64-apple-macosx`, `x86_64-apple-macosx` |
    | symlink | `debug`, `release` (SwiftPM points them at the products; they are unlinked, never followed) |

  - **Triples are exact.** The native build system names its products folder
    `Triple.platformBuildPathComponent`, which on Darwin is the triple without its OS version
    (swift-package-manager `Sources/SPMBuildCore/Triple+Extensions.swift`). The real native builds on the M4
    match it: `arm64-apple-macosx/` holding `debug/` and `release/`. So only `arm64-apple-macosx` and
    `x86_64-apple-macosx` count, as directories, and a triple folder holds only `debug/` and `release/`
    directories (plus `.DS_Store`). Any other triple, such as `x86_64-unknown-linux-gnu`, refuses the folder;
  - `workspace-state.json` reads as SwiftPM workspace state (a JSON object with an integer `version` and an
    `object` object);
  - it has a build plan or build products: `debug.yaml` or `release.yaml` (the native build system), a triple
    folder holding a `debug/` or `release/` folder, or `manifest.pif` with an `out/` folder (the Swift Build
    backend). An empty triple folder is not products;
  - `.build.noindex` is at the top of a Git checkout (`git rev-parse --show-toplevel` from the checkout is
    exactly its parent), which lists no unignored file in the folder and ignores it, and no checkout around the
    folder tracks a file in it.
- **Closed worktrees.** The same Git checks apply under `docs.local/worktrees-closed/<name>/` and
  `docs.local/worktree-archive/<name>/`, with an optional `files/` before `.build.noindex`. No nested archives.
  An archived release without workspace state needs the Swift Build marker, cache signature, workspace PIF,
  release products and link, and build database. Generated files must match a known directory, filename
  and format. A resource bundle directly inside a test bundle can carry its generated signature files
  and an `Info.plist` with known build keys and simple values. Resource files at every depth, including
  media, and all other files without a build rule need identical bytes under the same
  name in Git history reachable from `HEAD`, a tag or a remote-tracking branch.
  Apps, nested `docs.local` and unknown files refuse the row.
  Archived build databases must have the three llbuild tables. Live builds keep their existing file rules.
- In `DerivedData/Build/` and Swift Build's `out/`, only `Intermediates.noindex/XCBuildData/build.db`
  and its `-journal`, `-wal` and `-shm` companions get the Xcode database exception.
- **Name lists inside a proven build folder.** Every deny list stays on, with three exceptions for files whose
  whole path is one SwiftPM writes:
  - `build.db` at the folder top, in `index-build/`, or in `…/Intermediates.noindex/XCBuildData/` is not a
    database for the database list;
  - an index-store record `…/v5/records/<BB>/<source name>-<hash>` (the hash 8–16 upper-case letters and digits,
    `<BB>` its last two characters) or unit `…/v5/units/<name>-<hash>` is exempt from the database, backup and
    secret name lists. Those files are named after the SDK headers the compiler indexed
    (`NSURLCredential.h-…`, `BackupCore.h-…`, `CKServerChangeToken.o-…`);
  - a compiler product, named after its source file (`GlyphTokenTests.swift` gives `GlyphTokenTests.o`), is exempt
    from the same three name lists when all of these hold:
    - it is a regular file directly in
      `out/Intermediates.noindex/<project>.build/<Debug or Release>/<target>.build/Objects-normal/<arm64 or x86_64>/`,
      where the Swift Build backend writes it;
    - Git tracks, in the checkout around the folder, a regular source file with that name and an ending that
      compiles to this one. A `.swift` file gives `.d`, `.dia`, `.o`, `.swiftconstvalues` and `.swiftdeps`; a `.c`,
      `.cc`, `.cpp`, `.cxx`, `.m` or `.mm` file gives `.d`, `.dia`, `.o` and `.o.scan`.
      Names and endings match in exact case. An untracked source, a tracked link and a source with an unresolved
      merge conflict do not count, and a Git error refuses the row;
    - it is not a never-exempt name (`.env*`, `id_rsa*`, … [below](#names-judged-by-place-build-output-and-cache)).

    A `.d` flagged only for “token” can also pass there without a tracked source. Each rule must name the matching
    object and Swift input with absolute paths. This extra check applies only when the tracked-source rule
    did not already clear the live product.

    Such a file also gets the credential scan of the name rules and is bound from preview to unlink like any file
    they clear. Right before the removal Git is asked again whether it tracks the source. Sources in package checkouts
    inside the folder do not count: a clone there has a `.git`, which refuses the row by itself.

  Outside `.build.noindex`, the [package build rules](#names-judged-by-place-build-output-and-cache)
  determine which of these exceptions apply to a `.build`.

  The model and session-history lists are never lifted, and every structural refusal still applies, so a
  build folder holding `silero_vad.onnx`, a `.env` or a file in `records/` without the record shape is refused.
  On this M4 the real `swift` build folder (1.0 GiB, 10,188 files) holds 13 index records with such names and one
  `build.db`.
- **Deeper folders** such as `.build.noindex/run/x/build` need the same proof. Select the build folder itself,
  leaving its parents and siblings in place. Deeper names already on the trim list keep their own rules.
  The SwiftPM rule refuses a deeper target if its own name ends in `.app` or the path to it passes through
  `docs.local/worktrees-closed/` or `docs.local/worktree-archive/`.
  The closed-worktree exception still applies only to direct children of `.build.noindex`.

The rule lives in the remover, not in `scripts/lib/trim-build-output-names.txt`. That file also feeds
`trim-builds` (which protects `.build.noindex` and every `.build*` name but `.build`) and
`scripts/lib/worktree-archive.py`, whose strict close drops a listed name whole when it sits at the checkout
top. Listing `.build.noindex` there would drop a mixed parent, evidence included. A test keeps the name off that file.

## `node_modules` and `.next` must be regenerable

The remover asks Git about every `build-output` folder at preview, and again as its last question before the removal.
The folder's parent must be inside a Git checkout (`git rev-parse --show-toplevel`); a folder outside any checkout is
refused. Every checkout around the folder is asked, the nearest and each one that encloses it, from its own top with
the folder's full path in any upper or lower case, and none may track a file in the folder. A `.git` on the way up
that Git cannot use, or a checkout set up to sit somewhere below its own folder, refuses the row. For `.build`,
`dist`, `.venv` and the other names, that is all it asks. A folder in `.build.noindex` follows
[its own rule](#build-output-inside-buildnoindex) at both times.

A `node_modules` or `.next` must also be one that an install or build makes again (owner ruling, 23 Dec 2026):

- Git lists no unignored file in the folder, and it ignores the folder;
- a manifest or lockfile sits beside it as a regular file: `package.json`, `package-lock.json`,
  `npm-shrinkwrap.json`, `yarn.lock`, `pnpm-lock.yaml`, `bun.lock` or `bun.lockb`.

Under `~/.t3`, only a `.next` directory can use this rule. At preview and again before removal,
the remover checks both directions of the [worktree registration](#worktree-scratch) in either
supported T3 layout. The checkout containing the build must be that same linked worktree.
A main checkout, an intervening checkout or a symlink in the path fails the check.
The remover also scans every regular file in this output for credentials and binds the contents
to the preview. A `.next` directly under `.build.noindex` cannot qualify through the SwiftPM rule.

## Cargo target

Only the remover accepts a directory named exactly `target`. The shared trim list stays unchanged.
Git must ignore the directory and everything in it. No enclosing checkout may track anything
there in its index or HEAD. A regular `Cargo.toml` must sit beside it. Inside it, a regular
`CACHEDIR.TAG` must start with this exact line.

```text
Signature: 8a477f597d28d172789f06886806bc55
```

There must be a real `debug` or `release` directory directly inside `target` or one level down
under a target triple such as `aarch64-apple-darwin`. Links cannot supply this evidence.
The usual build checks for names, credentials, databases, models and open files still apply.

## Names judged by place (`build-output` and `cache`)

A real `node_modules`, `.next`, `.venv`, SwiftPM `.build` or tool cache holds hundreds of package files whose
names contain `token`, `secret`, `credential` or `password` (`postcss/lib/tokenize.js`,
`@ai-sdk/gateway/src/redact-gateway-request-credentials.ts`, `cc-1.11.3/src/parallel/job_token.rs`,
`NSURLCredential.h-…` index records) and certifi's public `cacert.pem`. In these two kinds a name is judged by where
it sits and what kind of file it is, not by the word alone (owner ruling, 23 Dec 2026). The uv caches and the pnpm
store keep their own proofs instead ([uv](#refusals-the-whole-entry-nothing-removed), [pnpm](#the-pnpm-store-v11-only)),
and no other kind changes.

- **A file** whose name hits only the place patterns `*token*`, `*secret*`, `*credential*`, `*password*`, `*backup*`
  or `id_*` is cleared of them when both hold (`*backup*` and `id_*` by a second owner ruling, 23 Dec 2026, for
  package files such as `lucide-react/…/cloud-backup.js` or `google/oauth2/id_token.py`):
  - its name ends in a source, declaration, map, bytecode, header or documentation ending from a closed list
    (`.js`, `.mjs`, `.cjs`, `.jsx`, `.ts`, `.mts`, `.cts`, `.tsx`, `.flow`, `.vue`, `.svelte`, `.css`, `.scss`,
    `.less`, `.py`, `.pyi`, `.pyx`, `.pxd`, `.pyc`, `.rs`, `.go`, `.swift`, `.c`, `.h`, `.hh`, `.hpp`, `.hxx`, `.cc`,
    `.cpp`, `.cxx`, `.m`, `.mm`, `.java`, `.kt`, `.rb`, `.php`, `.lua`, `.zig`, `.map`, `.md`, `.mdx`, `.rst`), so
    `.d.ts` and `.js.map` count;
  - it sits in a dependency folder known by its structure. Only the innermost marker above the file counts:
    `node_modules/<pkg>` or `node_modules/@scope/<pkg>` holding a `package.json` (npm, bun's
    `node_modules/.bun/…/node_modules/<pkg>`, pnpm's `node_modules/.pnpm/<id>/node_modules/<pkg>`); a bun cache
    folder `<pkg>@<version>@@@<n>` holding a `package.json`; a crate `registry/src/<index>/<crate>` holding a
    `Cargo.toml`; or `site-packages/<top>` in a `site-packages` holding a `*.dist-info`. The package root must sit
    inside the folder being removed: a `package.json` above it proves nothing. Or it is in a `chunks` folder of the
    `.next` being removed (the row's own path ends in `.next`), where the bundler names chunks after the modules in
    them.

  For `build-output`, the remover can check a regular package file under `.venv/lib/python3.N/site-packages/`
  against that site's `*.dist-info/RECORD`. The exact path, whole-file SHA-256 and any stated size
  must match. A packaged model or `*backup*` file also needs a clean credential scan. A packaged model,
  a secret-like name, data in a folder named like a secret, or a credential hit such as `test.key` requires
  exactly one matching row, one owner and no `direct_url.json` beside its RECORD. A `*backup*` file
  relying on RECORD needs that proof too, unless it ends in `.sh`, `.bash`, `.zsh` or `.plist`.
  Every file in a namespace such as `tiktoken_ext/` needs that proof. Apply rechecks the file and
  its owning RECORD against the preview. This trusts local installation records. Links,
  never-exempt names, certificates, bytecode hits, model stores and unrelated refusals keep
  their checks. The model and secret exceptions exclude `node_modules`.

  A regular file matching only `*.db-*` gets the same scan and binding with one of those endings
  inside a proven dependency folder. A chunk alone does not qualify. Database sidecars still refuse.

  When the `build-output` row removes a proven `.next`, regular files below `server/app/` or
  `server/pages/` ending in `.html`, `.rsc`, `.body` or `.meta` get the same full credential scan,
  preview digest and removal check if they match only `*token*`, `*secret*`, `*credential*` or `*password*`.
  The same checks apply below `server/route-cache/<kind>/<hash>/$/` for those four lowercase endings.
  The kind must be `APP_PAGE` or `PAGES`, the hash must be exactly 64 lowercase hexadecimal digits,
  and `$` is a literal directory name.
  Neither page rule applies inside a package subfolder cleared by name, such as `pkg/tokens/` in `node_modules`.

  A SwiftPM index record `…/index/store/v<N>/records/<BB>/<name>-<hash>` or unit `…/index/store/v<N>/units/<name>-<hash>`
  (the shape [above](#build-output-inside-buildnoindex)) is cleared the same way when that index store sits inside a
  `.build`, wherever the `.build` sits: at a checkout root or in a package subfolder.
  An ignored `.build` that passes the [SwiftPM layout checks](#build-output-inside-buildnoindex) gets the same build database, index and compiler product rules, including a full scan of native token-named products matched to tracked Swift sources.
  When an editor has only built the index, `.build` can contain just the directory `index-build/`.
  In that case the remover checks the SwiftPM layout inside that directory, including workspace state
  and a plan or products. A sibling entry or a symlink in place of the directory prevents this shortcut.
- **A folder** with such a name is cleared when it is a package folder: a package slot (`node_modules/<pkg>`,
  `node_modules/@scope/<pkg>`) or a bun cache package holding a `package.json`; a package with its own
  `package.json` vendored inside another (`next/dist/compiled/jsonwebtoken`, `effect/Secret`); a crate holding a
  `Cargo.toml`; a `site-packages` top folder holding `__init__.py`, or a `*.dist-info` holding `RECORD` or
  `METADATA`; a pnpm entry `node_modules/.pnpm/<id>` holding nothing but `node_modules`; a `@scope` folder holding
  nothing but package folders; or a bun cache folder holding nothing but `<version>@@@<n>` links. A `@scope` folder
  counts only directly in a `node_modules` or at the root of the bun cache (`~/.bun/install/cache`), and a bun
  `<name>@<v>@@@<n>` package or a folder of `<version>@@@<n>` links only at the bun cache root or in a `@scope` folder
  there: the same shapes in a `dist` are not cleared. The previous rule refused the whole folder by its name, so
  every entry below it now goes only because of these rules: every file, whatever its own name (`js-tokens/index.js`
  included), gets the credential scan below and is bound like any cleared file, and every link is checked in Git and
  bound by its target text, never followed.
- **A deeper folder inside a package** with such a name (`css-tree/lib/tokenizer`, a crate's
  `src/…/Security/Credentials`) is cleared too, and every file below it, whatever its own name, must then be a file
  the first rule clears. It needs a listed ending or the Python proof above, and its bytes get the scan below.
  Other data refuses (`contains secret (css-tree/lib/tokenizer): a folder named like a secret is cleared …`).
  A folder in a package slot
  that is not a package (no `package.json`) is not cleared, and neither is a folder named exactly `Backup` or
  `backups` (any case), wherever it sits.
- **A link** with such a name in a package slot (pnpm's and bun's `node_modules/js-tokens -> …`) is cleared: a link
  holds no bytes and the remover unlinks it without following it. Its target text is bound in the preview digest and
  Git must not track it.
- **A certificate file** (`*.pem`, `*.crt`, `*.cer`), wherever it sits in these two kinds, passes only when it holds
  certificates alone. `*.pem` is on the deny list and is cleared by this; `*.crt` and `*.cer` are not on it, and are
  held to the same rule here all the same. The file is at most 4 MiB, gets the credential scan below, and:
  - the words `PRIVATE KEY` appear nowhere in it, in any armor or case (a five-dash armor line in lower case, an RFC 4716
    `---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----`, `PRIVATE_KEY`);
  - with PEM armor: no NUL byte, one or more `-----BEGIN CERTIFICATE-----` blocks, no other block and no `-----BEGIN`
    outside a complete block, and outside the blocks only blank lines and lines starting with `#` (certifi's
    `# Issuer:` lines). A bundle with other text between its blocks refuses, and the message says why. A `#` line is
    allowed as it is and is not decoded, so the shape check never sees what it holds; only the `PRIVATE KEY` words and
    the credential scan apply to it;
  - each block, or the whole file when it has no armor (a DER `.cer`), decodes to bytes that start like a
    certificate: a SEQUENCE of tbsCertificate, signature algorithm and a non-empty signature BIT STRING, where the
    tbsCertificate opens (after an optional `[0]` version) with an INTEGER serial and five SEQUENCEs, and the
    algorithm with an OID. This is a shape check, not a full X.509 parse; a private key opens with an INTEGER and
    fails at once.
- **The credential scan.** Every file cleared by these rules is read in full, with no size limit, in 1 MiB pieces
  that overlap by 64 KiB, so a match across a piece edge is found. It refuses on the scratch
  credential forms (a PEM, PGP or PuTTY private key, a JSON `private_key` field, a provider token starting `sk-`,
  `ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`, `github_pat_`, `sbp_`, `xoxb-`, `xoxa-`, `xoxp-`, `xoxr-`, `xoxs-`, `AKIA` or
  `ASIA`) and, for these files only, on three more shapes: Stripe live keys `sk_live_` and `rk_live_`, npm tokens
  `npm_` (36 characters) and Hugging Face tokens `hf_`. The other kinds keep their scan as it was. `secret-read-guard`
  also masks `glpat-`, `sb_secret_`, `AIza`, `pk_` keys, JWTs (`eyJ…`) and long random words; those shapes live in
  that skill's script, which the remover does not ship, and JWT and random-word shapes match ordinary minified code
  and test fixtures, so they are not added.
- **Published example.** The remover's `lib/published-package-files.txt` never starts a scan. When the
  credential scan already finds a hit in a proven ignored `node_modules` of a `build-output` or
  `released-clone` row, the remover reads to the end and checks the regular file's exact path after the
  last `node_modules/` and its whole-file SHA-256. The list pins the two published versions of
  `bun-types/docs/runtime/secrets.mdx` from 1.3.11 and 1.4.5. In the Bun install cache the same
  hashes qualify only at `bun-types@<version>@@@<number>/docs/runtime/secrets.mdx` directly
  under the cache root in a package with a manifest. Preview and unlink checks still apply. A missing or
  empty list, a malformed line or a duplicate refuses the run.
- **Bound from preview to unlink.** The preview records a digest over every cleared file's path and sha512 and every
  cleared link's path and target text (`proof_sha256`); apply scans again and refuses when the digest differs, so a
  cleared file with other bytes, even with the same size and its time stamp put back, or a retargeted link, stops the
  apply before anything goes. Apply then unlinks each
  cleared file only while its stat still matches what its own scan read, ctime included, as in
  [the pnpm store](#the-pnpm-store-v11-only). Hard links are normally read once. Inside a proven `node_modules`, the
  credential scan reads two of them separately when their paths after the last `node_modules/` differ.
  Both names stay bound, so apply counts the names it unlinks. A link into a package manager's store
  outside the tree stays allowed and keeps the store's copy.
- **Untracked.** A build folder may hold no tracked file at all ([above](#node_modules-and-next-must-be-regenerable)).
  In a cache, Git must track none of the files and links these rules newly clear: the remover asks every checkout
  around the cache the same way, and a tracked one refuses (`Git tracks <path>, which only the name rules would clear`).
  Outside any Git checkout nothing in a cache is tracked.
- **The exact-path exception ends the same way.** The collection index needs a SQLite header. It and its
  sidecars must each have one link. As with the manifest index, the path identifies the purpose of the
  database. The remover cannot distinguish a different SQLite database put there before preview.
  Each SwiftPM index and its sidecars are read in full, scanned, put in the
  digest, bound at unlink and checked in Git like every cleared file. A size limit (the certificates' 4 MiB) refuses;
  nothing is ever skipped for its size.

What is lost: a package-shaped folder goes whole, as a build folder always has for files with ordinary names. Hand edits to package files
and files of your own placed inside a package folder go with it, `file:` and `workspace:` packages and patched
packages included. This is a stated limit, not a refusal (owner ruling, 23 Dec 2026).

Still refused without the Python proof above: a file with such a name but no listed ending (`token.json`, `credentials.yml`,
`secrets.txt`, `backup.sql`, `x.backup`, `backup.tar.gz`, `id_rsa`, a name with no ending), any such name outside a
dependency folder, the never-exempt names even with a code ending (`.env*`, `.netrc`, `.npmrc`, `.pypirc`,
`auth.json`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*`, `id_dsa*`, `*.keychain*`, `*.kdbx`, `*.p12`, `*.pfx`, and a
database name such as `backup.db`), a folder named `Backup` or `backups`, the other backup and secret patterns
(`*.bak`, `*.sparsebundle`, `*.key`, …), and the database, model and session-history classes. A `Backup` folder in
the Homebrew cache refuses with advice: look at what it holds and have the owner remove that one folder by hand
before the cache goes.

## Old kegs

Use one row per `/opt/homebrew/Cellar/<formula>/<version>` with the usual `reason` and `authority`.
Only `brainlayer`, `voicelayer` and `cmuxlayer` qualify. Versions have three numeric parts.
The path from the prefix must be owned by the caller and contain no links. Both `opt` and
`var/homebrew/linked` must select the same newer version. Another installed version must
lie strictly between them so a rollback stays available. Both survivors need readable receipts.

Preview and apply check pins, running programs, open files and prefix links, including those in
`include` and `Frameworks`. The walk skips `var` because it can contain databases, checking
`var/homebrew/linked` and `var/homebrew/pinned` separately.
Links in user and system LaunchAgents and system LaunchDaemons are checked regardless of
their suffix, and property lists are checked for references to the release.
An executable inside the folder or a command line naming that release counts as running.
For a target such as `1.6.8`, a plain path naming that number with one more part (`.1`)
or with a revision (`_1`) refers to a different release. Links and ambiguous suffixes still stop removal.
The formula name anywhere in a command line or a whole word matching an entry in the release's
`bin` or `sbin` counts if the program started before the later of the two
link updates, with five seconds added for clock precision. It may still use the old
release. Restart the program through the current link or restart the Mac to clear that
uncertainty. A command that still names the old release continues to block removal.
Unreadable evidence stops removal. The modification time of `INSTALL_RECEIPT.json` must
fall between the recorded install start and now, within one hour of the start. Regular files must be no newer
than the receipt, except that top-level `sbom.spdx.json` may be up to five seconds newer
and `.pyc` files directly in `__pycache__` have no age limit.
Hard links, special files and Git metadata stop removal. Read-only files are fine.
The owner needs write and search permission on the formula folder and every folder in the release.
The remover never invokes Homebrew.

The remover keeps the install receipt until it has cleared the payload and checked that
only the receipt remains. If removal stops after a name was removed, the next preview of
the same folder names the unfinished preview. Inspect what remains and preview again.
Every check still applies, including the receipt check. If the final directory removal
fails after the receipt goes, the empty folder needs manual inspection.

## Runtime copies

Use up to 200 `runtime-copy` rows per manifest. Each names one file under a folder called
`vite-plus`, either `js_runtime/node/<version>/bin/node` or
`package_manager/bun/<version>/bun/bin/bun.native`. A version has three decimal parts separated by dots.
The matching path under `~/.local/share/vite-plus` must be readable. Both files must be regular,
owned by the caller and reached without symlinks. The target must have one hard link and be outside
the shared folder even by directory identity. Only the target must be unused.
Under `~/.t3`, the `vite-plus` folder must be below `worktrees/<project>/<id>/`.

Preview and apply compare full SHA-256 hashes. Apply checks the target again before unlinking it.
The shared hash can be reused within a run while the file identity is unchanged. Neither file may
change since preview. This frees disk space only. To prevent new copies, put the real Node and Bun
programs ahead of the Vite+ shims in `PATH` before launching tests with an empty home.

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

## Raw recordings

Use `drive-verified-raw` for a recording uploaded unchanged. This invented example uses
the three fixture bytes `abc`. Use the actual byte count and lowercase digests of the recording.

```json
[{
  "kind": "drive-verified-raw",
  "path": "/fixture/home/qa-inbox/session/clip.mov",
  "reason": "Recording uploaded unchanged",
  "authority": "owner ruling, 23 Dec 2026",
  "ruling_file": "/fixture/home/decisions/recordings.txt",
  "drive_id": "example_file_1",
  "parent_id": "example_folder_2",
  "size": 3,
  "md5": "900150983cd24fb0d6963f7d28e17f72",
  "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
}]
```

The ruling file must contain the exact absolute path on its own line. Its entire SHA-256
is bound to the preview. Keep it outside all removal targets. The recording must be a
regular file owned by the current user below a folder in `scripts/lib/drive-raw-roots.txt`.
A folder outside Git must stay outside Git down to the file. For a folder inside a checkout,
Git must ignore the recording and no enclosing checkout may track anything at or below the
listed folder in the index or HEAD. A checkout nested inside the folder refuses the row.
Allowed extensions are .mov, .mp4, .m4v, .m4a, .wav and .mp3, ignoring case. A .ts main file
qualifies only under `Gits/golems/docs.local/stalker-golem`. No symlink in the
path, extra hard link, mount crossing or open file is allowed.

Preview, apply's initial check and the final check before unlink each stream the file
to verify its positive size, MD5 and SHA-256. Each makes a fresh GET by ID through the
ledger verifier's OAuth client. Node and the existing OAuth guard must be available.
Drive must return that ID, the exact filename, size, MD5, exactly the listed parent and
`trashed: false`. Missing fields, errors and timeouts refuse the file. No cached ledger
entry can substitute for this check. The tool closes its read handle before running
`lsof`, and asks Drive after it. Then it reopens the path without following links, asks Git that
whether the folder still qualifies, and checks the ruling, device, inode, size, mode,
modification and change times and link count again. The [limits](#limits)
on concurrent changes still apply. Drive is read only.

### Two forms of one recording

When the same recording is also present in a second container, put the copy on Drive in
`path` and add a `twin` object with exactly `path`, `size` and `sha256` for the local copy.
Use its absolute path, positive byte length and lowercase SHA-256. The pair must be a .ts
and an .mp4 with the same stem in the same folder. The ruling must name both paths on
separate lines. Both get the same checks for ownership, links, open files and changes.

Preview and apply read both files and run `ffprobe -count_packets` to the end with a one-hour
limit per invocation. Only `/opt/homebrew/bin/ffprobe` and `/usr/local/bin/ffprobe` qualify.
A missing tool, probe error or missing audio or video refuses both files. Both files must
have the same video, audio and subtitle streams in the same order, with matching codecs and
exact packet counts for every stream. Only `data` streams (Twitch timed metadata) are ignored.
The twin may be up to half a second longer or three seconds shorter than the copy on Drive.
The remover also compares the picture data in the first three packets of the first video
stream, allowing for H.264 and HEVC container framing.
**A matching sample cannot establish that the rest of the film is identical.** Only list
a pair known to come from the same recording.

Apply removes the twin first. It checks the main file for open handles, asks Drive again
and checks the ruling, Git location and original file identity again before removing it.
If that check fails, the main file stays. The receipt records the twin path and whether
its removal completed.
If the second Drive lookup fails, preview and apply the row again without `twin`.

### Reading Drive from another Mac

On a Mac with no Drive sign-in, pass `--drive-host <ssh host>` to both preview and apply. The lookup then runs
over ssh in that Mac's own `~/Gits/golems` checkout. Only the metadata comes back, and it gets the same checks.
The preview binds the host and each receipt records it. With or without a host, preview and apply's first pass
ask once per Drive id; the check right before each removal always asks again. The answer is trusted as far as
that Mac's own golems checkout is: its version is not checked or recorded.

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
Apply repeats the checks right before the removal: it reads the receipts and hashes the file,
then checks that no process has it open. After that it reads the receipts and asks Git once
more, and both must give the same answer. It rechecks the name and identity through the held
parent descriptor and unlinks only that file. Empty directories stay in place. Local packs and verification
downloads are outside this kind.

### Staged receipts (a packed copy, split into units)

Some receipts did not pack the source itself. They copied it to a stage first, packed
the stage, and split the files into units. The remover treats a receipt as staged when
`MANIFEST.json` has both `stage` and `units`. It decides this from those fields alone,
never from folder names. A receipt without them is checked exactly as described above.

A staged receipt looks like this (synthetic names):

- `source` is the repository's whole `docs.local`, for example
  `/Users/<you>/Gits/sample/docs.local`, and `unit` is `docs.local`.
- `stage` is the copy that was packed, for example
  `/Users/<you>/w46/stage/sample/docs.local`.
- `units` lists folders under `docs.local`, such as `notes` or `weave/deep/x`.
- `files` lists each file once by its path under both `source` and `stage`.

Each staged file is eligible only when every link in this chain holds. If any link
breaks, the remover refuses every target in that unit and names the unit, not the file:

1. **The receipt describes the stage.** The stage is an absolute, clean path with the
   same last name as the source, and it is not the source. The pack's `local_path` and
   the scanner's `root` must both equal `stage`. The source must still lie inside the
   repository's `docs.local`, and the receipt folder must have the repository's name.
2. **The units split the files cleanly.** Every unit is a clean relative path. No unit
   appears twice, compared as APFS compares names. Every file lies under exactly one unit.
3. **`MANIFEST.json` matches what was packed.** `pack.json` `manifest_sha256` binds it. If
   that is the SHA-256 of `MANIFEST.json` itself, those bytes are enough. Otherwise it is
   the SHA-256 of the manifest that the pack step wrote. BrainLayer's `drive_archive`
   pack step writes that file at `pack.json` `manifest`. The remover reads that file
   without following symlinks and checks its hash. It must name the stage, this archive,
   the pack's SHA-256 and the pack's holds. Its files must equal `MANIFEST.json` exactly,
   by path, size and SHA-256, and it must list no symlinks. The stage must still be the
   directory it recorded: the same path and the same inode. The recorded device number
   is not compared, because macOS assigns `st_dev` when a volume mounts, so it changes
   after a reboot, and the pack manifest records no volume id that stays the same. The
   risk this leaves: a different volume mounted at the stage's path whose directory
   there happens to have the same inode number. Every member's staged copy must still
   match `MANIFEST.json` by size and SHA-256 (check 5). Each run opens the stage and
   the source once to bind them and records each one's device and inode. Every later
   member read opens the root again and is refused unless the new descriptor has that
   same device and inode, then walks to the member from that descriptor. One directory
   can therefore never prove the inode while a different one, even on the same volume,
   supplies the bytes. Both stats come from the same run, so a reboot does not matter.
   The bound source must also be the directory that holds the bound target: the remover
   climbs `..` from the target's own parent descriptor and must land on the source's
   device and inode. A copy swapped in at the source path cannot vouch for the unit.
4. **The pack matches the Drive download.** The same verify, recovery and pack checks as
   above apply. Recovery lists every file as `docs.local/<path>`.
5. **Each unit holds together.** The first time a target in a unit is checked, the
   remover checks every member of that unit. Each original and each staged copy must
   exist and be a regular file reached without symlinks. Each must have the size and
   SHA-256 recorded in `MANIFEST.json`. A staged copy must not be the original itself
   through a hard link. One changed or missing file refuses the whole unit, including
   its unchanged files. The verdict is cached for each receipt folder and unit, so a
   large unit is hashed once in each run.
6. **Each target is checked again.** The target keeps the size, SHA-256 and identity
   checks above.

Some paths are never eligible: the stage, the receipt folder, the folder holding the
verification download, the download itself, the archive, its listing, the pack
manifest, and the repository's `docs.local/collab/`, which holds active collab files
that no receipt may authorize removing. A target equal to one of them or inside one is
refused. This is checked by path and by identity. A unit that contains any of them or
lies inside one refuses as a whole. This matters when the proof tree lives inside the
repository's own `docs.local`.

All of these except `docs.local/collab/` also join the manifest-conflict proofs, so a
row of any kind that would remove them is refused. A row conflicts with the stage in
both directions: when its target contains the stage, and when it lies inside the stage
(a subtree such as `stage/dist`), because the stage's files are the copies that prove
the originals. The same holds for the folder holding the verification download.

The manifest-conflict pass reads each receipt file on its own. A missing or unreadable
file or field drops only the proof paths it names; the rest stay protected. Every
readable source of the stage path is protected, even when they disagree:
`MANIFEST.json` `stage`, `pack.json` `local_path`, the pack manifest's `local_path`
and the scanner's `root`. A stale `MANIFEST.json` `stage` therefore cannot hide the
stage the pack and the scanner still name. A row equal to, inside or above any of
those paths conflicts. If nothing readable names the stage of a
receipt that is or may be staged, the remover cannot tell which rows would touch it,
so it fails closed: every other row in the manifest is refused, and so are the rows
naming that receipt. A receipt whose `MANIFEST.json` is readable and has neither
`stage` nor `units` is the direct shape and names no staged proofs.

Apply checks every unit again in its own preview pass, before it removes anything.
The removal of each file then repeats that file's checks, and as its last hash before
the unlink it checks that file's own staged copy again: the copy must still exist, be
a regular file that is not the original, and have the size and SHA-256 recorded in
`MANIFEST.json`. After that hash and the open-file check, the receipts, the pack manifest,
the paths that are never eligible and Git are checked once more, and then the staged copy and
the file must still be the ones it hashed. It does not read the other files of the unit, so removing a file
cannot make the rest of its unit fail. An apply that stops partway leaves its unit
incomplete. Every later preview of that unit is refused. Restore the missing files
from the archive or repack that unit.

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

## `released-clone`

One row names one finished clone. Give the absolute path to `Gits/<repo>-worktrees/<name>` under
the home. In `authority`, quote the owner's written release between double quotation marks.
The receipt records the quotation and `authority_checked: quotation-present` when the
manifest row passes validation. This checks only for a nonempty quotation. The caller checks
who wrote it and that it releases this clone.

- **Two checkouts.** The clone and `Gits/<repo>` must be separate real folders with real
  `.git` directories and the same single GitHub origin. SSH and HTTPS spellings of the same
  repository agree, including differences in owner or repository capitalization.
  The clone must stand outside every other checkout. The metadata and
  configuration checks for a [retired checkout](#retired-checkout) apply. A linked worktree,
  a submodule, an unfinished operation, a link inside Git metadata or even an empty
  `.git/objects/info/alternates` refuses it. For a symlink under `.git/hooks`, the refusal
  shows the hook path and the link text without opening its target.
- **Git's file watcher.** A clone may have an idle `.git/fsmonitor--daemon.ipc` socket and
  `.git/fsmonitor--daemon/cookies/` containing only empty regular files. No other entries
  belong in the daemon folder. If the watcher is running, stop it before previewing again.

  ```sh
  git -C "$HOME/Gits/sample-worktrees/finished" fsmonitor--daemon stop
  ```
- **Separate removals for shared files.** If two eligible clone rows share a hard link,
  preview refuses both. Removing either name would change the link count and change time
  recorded for the other clone. Remove one clone at a time, with a fresh preview for each.
- **No known borrower.** The tool walks the home’s `Gits` and `.t3/worktrees` trees for
  `objects` directories, including bare repositories. It checks the directory itself and
  each path in `objects/info/alternates` by folder identity, resolving relative names from
  the borrowing object directory. It simplifies `..` before checking whether the path exists.
  Preview and receipt count missing destinations as `dangling_alternates`. The walk skips
  folders that disappear. Other read errors refuse and name the file or folder.
  One search took about 2½ minutes on a Mac with two million folders.
  For deep trees the tool tries at startup to raise the open-file limit to 10,240
  or the hard limit, whichever is lower, and leaves any higher limit alone.
  Preview shares one search across rows with the same main checkout. Apply searches again
  for each clone after the final GitHub lookup and before the final open-file check.
  It searches `.build` and `.build.noindex` at any depth under the main checkout and
  `~/.t3/worktrees`. Build folders of other checkouts in `Gits` are not searched.
  It skips `node_modules` and other `.build*` names. Inside `.git` it checks only the
  object store, `modules` and `worktrees`. It never follows folder links on the walk,
  searches other roots or inspects object paths supplied to other processes in their environment.
- **History on origin.** Each check uses `gh` to read all pages of GitHub branches and tags
  for the checked origin, public or private. Sign in to `gh` with access to that repository.
  An origin with no branches, a rename, a changed or missing page, or a failed or unreadable
  answer refuses. Retry a changed listing once it settles. Only tips
  the clone holds count. Git follows an annotated tag from its local object to its commit.
  Every ref, including tags and tracking refs, HEAD even when detached, and every stash entry
  must lead to a commit in that history. A tracking ref alone proves nothing. The preview
  counts unpublished commits reachable only through reflogs. A missing proof for a ref
  or any ancestor refuses the clone and names the commit. To release reflog-only commits, give that
  exact integer in `reflog_only`. Omit it for zero. An unpublished commit outside even the
  reflogs always refuses.
- **What goes with the clone.** Preview and receipt list local tag names and object IDs
  (`tags`), those missing or different on origin (`tags_not_on_origin`), non-sample hook
  names (`hooks`) and the count of local non-commit objects outside the proven history
  (`unpublished_noncommits`). For each tag list longer than 20, the terminal shows the count
  and the first 20 names in sorted order. The receipt and saved preview keep every name and
  object ID. An annotated tag can carry a message or signature. If origin
  lacks that exact name and object, list its short name in `release_tags`, for example
  `"release_tags": ["trial"]`, or the row refuses. Its commit still needs proof. Local
  lightweight tag names, unreferenced blobs and trees, hooks, config and exclude rules
  go with the clone without separate approval.
- **Clean and unused.** The index must match HEAD. By default each tracked file or link must
  match its Git blob and any untracked file refuses. Apart from [listed paths](#listed-paths-in-a-clone), the only ignored paths allowed are
  real folders on the build-output list that pass the [build checks](#node_modules-and-next-must-be-regenerable),
  including the manifest or lockfile beside `node_modules` and `.next`. Only inside a proven
  ignored `node_modules` does the [build-output name rule](#names-judged-by-place-build-output-and-cache)
  apply. For example, a package's `basic-credentials.d.mts` needs a package manifest and a
  full credential scan. An open file or a process running from the clone refuses it.
- **Tracked names.** A tracked file or link can have any name, including `backup/SessionTest.py`.
  The index, Git mode and raw bytes or link text must match that exact path in HEAD. Origin
  must prove HEAD, or a review clone's keeper or verified bundle must preserve it. A denied folder
  needs proof for every child, including nested folders. A [listed path](#listed-paths-in-a-clone)
  can supply proof for loose output. Git metadata keeps its checks.
  The old media rule still covers a loose regular copy of a demo when its bytes match a
  regular blob in HEAD on origin. A Git LFS pointer cannot prove a recording's bytes.
  A regular bytecode file such as `src/__pycache__/session_data.cpython-312.pyc` can
  pass the name checks when the tracked `src/session_data.py` matches HEAD. This uses
  the [source-copy](#source-copy) naming rule. It does not verify the bytecode body.
- **Optional saved copies.** To release unstaged edits or untracked files, first save them
  yourself. Set `saved_to` to the absolute, normalized path of the folder holding those copies.
  For example, `logs/run.log` in the clone needs `logs/run.log` under that folder. Use a
  permanent folder outside the entire sibling `-worktrees` directory. No manifest target may
  contain that folder or sit inside it. Links anywhere in the copy path refuse.
  Each loose file and its copy must be regular files with one link. The remover opens both
  without following links, scans their contents for credentials and compares their SHA-512
  digests. A missing or different copy refuses by name. The preview binds the copies' identities
  and contents. The receipt records `saved_to` and the relative paths in `saved_files`.
  The tool never creates copies. Denied names, ignored paths outside approved build output,
  staged changes, deleted tracked files, mode changes, hidden or unmerged entries and
  unfinished Git operations still refuse. With `saved_to`, any stash also refuses.
  The last check of the copies runs just before the removal starts. Leave the copies alone until
  it ends, and keep them on a normal folder, not on a mount that shows the clone itself.

Except for the borrower walk, preview, apply's first pass and the last check before removal
each repeat the proof.
The receipt records `origin`, `head`, `branches` (each local branch name and commit),
`reflog_only` and allocated `bytes`. As for other rows, snapshots can reduce the space recovered.

Apply flushes a `STARTED` receipt to disk before the final checks and removal. If that write
fails, the clone stays put. If a run stops without a matching `REMOVED` or `FAILED` row,
the next preview of that path flags the unfinished removal and names the earlier preview.
Ctrl-C during the final checks for a clone or store work copy writes `FAILED` with “nothing removed”, stops at that folder and exits with code 1.
A hard kill can leave only `STARTED`, even before any file was removed. Inspect the clone before retrying.
If the remaining clone cannot pass the checks, save any files you need and finish cleanup
by hand. Manual cleanup leaves the receipt history unchanged. A later successful removal
of the same path by this tool on this host clears the warning. Its new `STARTED` replaces
the earlier one and its `REMOVED` closes it.

Apply removes files in place through the same checked directory descriptors as the other
directory kinds. It needs no space for a second copy. If removal stops partway, the error
and receipt name the original path. What remains stays there, including any surviving Git
metadata. Files already removed are gone. Keep writers stopped throughout.

## `review-clone`

Name the clone itself and the main checkout you keep. Quote the owner's written release.

```json
[{
  "kind": "review-clone",
  "path": "/Users/<you>/Gits/sample/.build.noindex/run/finished",
  "kept": "/Users/<you>/Gits/sample",
  "bundles": ["/Users/<you>/archives/trial-merge.bundle"],
  "reason": "Review finished and the test merge is saved",
  "authority": "Example decision: \"Release the finished review clone.\""
}]
```

Use `~/.t3/worktrees/<repo>/<name>` or a clone below the keeper's top-level ignored
`.build.noindex` or `.build`. In a build folder, the keeper must be the nearest checkout.
No enclosing checkout may track the clone. Both the clone and `Gits/<repo>` need real `.git`
directories. The clone's origin can be the keeper's GitHub repository, any absolute local
path, or absent. It may borrow objects only from the keeper. The keeper may set
`core.hooksPath`. The proof disables hooks. The same setting in the clone still refuses.

A sibling such as `Gits/sample-worktrees/finished` can use this kind when its origin is
an absolute path or absent. Use `released-clone` for a sibling with a GitHub origin. The
tool never opens a local origin path. For example, the original bundle may be gone.
To use a bundle as proof, list it separately in `bundles`.

The [released-clone](#released-clone) checks apply, including `saved_to`, `release_tags` and the
exact `reflog_only` count. The live listing comes from the keeper's GitHub origin. Either
repository can supply the objects needed to walk a GitHub tip. A commit also survives
if the keeper's HEAD, a branch, a tracking ref or a tag reaches it. The keeper's stash,
reflogs and loose objects give no such proof. An annotated tag needs no `release_tags`
entry if the keeper has the same tag name and object. The preview binds the keeper's
ref names and IDs. If they change, preview again. The tool reads them again just before
removal. The receipt counts commits kept only there in `kept_in_keeper`.

A shallow keeper gives no credit for its own refs or tags. GitHub can still prove the
clone. The tool follows actual parents past shallow boundaries in either checkout and
refuses an incomplete walk. Only while following GitHub tips in the keeper does Git
also read the clone's objects to fill gaps, without changing either repository.

For any remaining local commits, supply [verified bundles](#retired-checkout) outside every target.
Omit `bundles` when none are needed. An ignored symlink with a build-output name such as `.venv`
is unlinked without following it, even if its destination is missing. The receipt names these
links in `unlinked_links`. Preview and receipt count unpublished commits held in the borrowed
store that no ref or reflog in either checkout reaches (`unreferenced_in_keeper`). Git may prune them.

## `listed-output`

Choose one regular file or folder **below** the nearest checkout's top-level `.build.noindex`,
`.build` or `.test-tmp`. Git must ignore it. No enclosing checkout may track it in the
index or HEAD. The build or test folder itself stays.

Two other locations qualify for the same inventory checks.

- Outside Git, choose a folder in `scripts/lib/listed-places.txt` or anything below one.
  The names are exact and relative to the home. Directly under `.config`, a folder with
  prefix `cmux-m-`, `cmux-c-` or `cmux-instance-` followed by one or more hexadecimal
  digits also qualifies, along with its contents. Git metadata still refuses the list.
  Use a clone rule for a checkout.
- In a checkout, choose `docs.local/<area>/<name>` or deeper. Git must ignore both
  `docs.local` and the target. The same tracking checks apply. The quotation containing
  the list digest must also contain the word **notes**. The folders `huddle`, `secrets`,
  `dashboards`, `collab`, `handoffs` and `answers` stay protected regardless of case.
  The remover checks every part of the path from home, including folders above a nested checkout.

The [borrower search](#released-clone) includes the surrounding checkout, even outside
the usual search roots. Listed rows in one checkout share one search at preview and
one fresh search at the start of apply, with a separate Git store check before each removal.

Write the inventory outside every removal target. This command reads the target and prints
JSON. It makes no preview or receipt.

```sh
guarded-remove --list "$HOME/Gits/sample/.test-tmp/run" > "$HOME/run-list.json"
shasum -a 256 "$HOME/run-list.json"
```

Read the summary and entries before asking the owner to release them. The summary groups
files and links by first folder and ending. It reports `logical_bytes` for their lengths and
`allocated_bytes` for disk blocks counted once per inode. A sparse image can occupy far less
than its length. The summary shows the ten largest
regular files and gives the oldest and newest change times in Unix nanoseconds. A dot
means the root. Each entry gives its type, size and SHA-256. A link contributes its text.
A directory has zero data bytes and the empty digest. Its children have their own entries.
An idle Unix socket such as `test/fixture.sock` has type `socket`, size zero and no hash.
The remover checks open socket names with `lsof -U` as well as checking the directory.
It unlinks a dead socket by name. FIFOs and devices refuse.

```json
[{
  "kind": "listed-output",
  "path": "/Users/<you>/Gits/sample/.test-tmp/run",
  "list": "/Users/<you>/run-list.json",
  "large": ["trial/results.db"],
  "media": ["trial/screen.mp4"],
  "reason": "Finished test run",
  "authority": "\"Release the test output and recordings in list <full lowercase SHA-256>\""
}]
```

Use the owner's actual quotation with the full digest of the final list file. The tool
checks the digest inside the quotation. The caller checks who wrote it. Name every
regular file of 1 GiB or more in `large`, relative to the target. For a single file use
its basename. Omit `large` when none qualify. Each list covers at most 50,000 entries
and 10 GiB of logical data. For the exact folders in `scripts/lib/listed-places.txt` and
their descendants the limit rises to 64 GiB. The list itself must fit in 32 MiB.
A complete short file with only a partial compression header can pass. A Git object under
any name still refuses, as does a possible Git header cut short by the sample size.

### Listed paths in a clone

Add `listed` to a review or released clone row. Each key is an exact untracked or ignored
path relative to the clone. Generate one list for each path. Quote every digest in
`authority` and give any `large` names relative to the clone.

```json
{
  "listed": {".build.noindex/tests": "/Users/<you>/test-list.json"},
  "large": [".build.noindex/tests/seed.db"],
  "authority": "\"Release this clone and the files in list <full lowercase SHA-256>\""
}
```

This cannot release a tracked edit. A listed recording or archive in a clone can pass
when its file bytes match a blob in the live GitHub history, even in an older commit.
For example, a copy of an old demo in `.build.noindex/tests/demo.mp3` can qualify.
Keeper-only history and bundles do not prove publication.

For other recordings and archives, give every exact path in `media` and include the word
`recordings` in the quotation with that list's digest. Paths are relative to the clone
or the standalone target folder, as for `large`. A standalone zip as the entire target
needs only its normal list and release.

### What a list can release

Both listing and verification refuse Git stores, including a `HEAD` file beside an
`objects` folder, any `info/alternates` file, loose Git object names (38 or 62 hex
digits directly inside a folder named with two hex digits) and
`.pack`, `.idx` or `.midx` files under `objects` or `pack`. Case does not matter.
They also check the first bytes of every file for Git objects, packs and pack indexes, even under other names.

Database, backup, model and session names can pass. Names containing token, secret,
credential or password, such as `tokenizer.json`, require a clean scan. The tool reads
every regular file to the end and checks link text. Strict names such as `.env*`,
`auth.json`, `id_*`, `*.pem`, `*.key`, keychains and certificate names still refuse.
For a provider-token example only, add a top-level field such as
`"accept": {"assets/demo.js": "<file SHA-256>"}` to the list before hashing it.
Only the [ruled-folder](#ruled-folder) web endings and Mach-O binaries qualify. A private key, a denied
credential name, an unnecessary acceptance or a mismatched hash refuses the row.

Some programs and virtual disks contain private key text, provider tokens or both.
On a `listed-output` row outside Git, in or below a folder in `scripts/lib/listed-places.txt`,
name each such file once in `key_text`. Use exact paths relative to the target folder, or the basename
for a single file. The owner's quotation with the full list SHA-256 must say **key text**.

Only a regular Mach-O program (thin or universal) or a disk at
`~/.local/state/terminal-mac-tmac-m4/machines/<machine>/disk.img` qualifies.
The tool reads each slice's load commands to check for an entry point, `__TEXT`
at offset zero and a final segment ending exactly at the slice boundary.
It also rejects overlapping slices, nonzero padding and trailing bytes in universal
files, but these structural checks cannot prove who made the program.

The disk must be at least 1 GiB and appear in `large` too. This example releases one test machine.

```json
{
  "kind": "listed-output",
  "path": "/Users/<you>/.local/state/terminal-mac-tmac-m4/machines/test",
  "list": "/Users/<you>/test-list.json",
  "large": ["disk.img"],
  "key_text": ["disk.img"],
  "reason": "Retired test machine",
  "authority": "\"Release the disk with key text in list <full lowercase SHA-256>\""
}
```

The tool reads each file to the end. Each file in `key_text` must contain at least
one key or token match. A provider token alone qualifies. Naming the same file
in both `key_text` and `accept` refuses the row. A key or token match in an
unnamed file also refuses the row. Denied names, text, JSON,
archives, databases, links, Git stores and anything in `docs.local` stay excluded
from this exception. Clone rows cannot use it. Preview and receipts show the paths
and every class of key or token found. Apply checks them again and stops if they differ.

`application_default_credentials.json` always refuses. In text and JSON files up to
1 MiB, a quoted string of at least eight characters assigned to `client_secret`, `refresh_token`,
`private_key` or `aws_secret_access_key` refuses the row unless it is blank, a placeholder
such as `<example>` or the key's own name. In unquoted `key = value` or `key: value` lines,
code such as `creds.refresh_token` passes, but a bare value of at least 20 characters
containing a digit, slash or dash refuses the row.

The tool checks for open files, running programs, links outside the hard-link group,
other owners, mount points, unsupported file types and Git metadata. It never follows listed
links. A matching size and first page of a SQLite database directly in `~/.local/share` or
`~/.t3/userdata` refuses the row. Both files must start with the SQLite header.
The comparison skips `-shm`, `-wal` and `-journal` files. A changed first page can hide
a copy. Stop writers before preview.

Preview and apply each scan contents and compare the complete tree and summary to
the list. The last check before removal compares file metadata and the list's
SHA-256 again. Keep the list as a
regular file with one link. Preview and receipts record its path and SHA-256 in
`list_sha256`. A changed entry needs a fresh list and release.

## `worktree-scratch`

Use this for the worker's own scratch after the worker has settled and the owner or lead
has authorized its removal. In case C, W70 left two untracked directories and four
untracked files after its commit reached the default branch. List each path separately.
For example:

```json
[
  {
    "path": "/Users/<you>/.t3/worktrees/golems/w70/.w70_scratch_master",
    "kind": "worktree-scratch",
    "reason": "Settled W70 worker's scratch directory",
    "authority": "Example owner cleanup ruling"
  },
  {
    "path": "/Users/<you>/.t3/worktrees/golems/w70/.w70_receipt.txt",
    "kind": "worktree-scratch",
    "reason": "Settled W70 worker's scratch file",
    "authority": "Example owner cleanup ruling"
  }
]
```

- Git must list the containing checkout as a linked worktree. Its root and the main
  checkout are refused.
- Under protected `~/.t3`, this kind (and `ignored-eval-run`) accepts only paths strictly
  inside a worktree at one of T3's two places: `~/.t3/worktrees/<project>/<t3-id>` or
  `~/.t3/worktrees/<project>/<t3-id>/<repo>`. Walking down from `~/.t3/worktrees`, the
  first folder with a `.git` entry is the only candidate, and a fake `.git` refuses. A
  checkout directly in `~/.t3/worktrees`, or deeper than these two places, refuses. The worktree's
  regular `.git` file must point to a worktree record in a real main checkout's
  `.git/worktrees` directory. The record must point back to the worktree, and the main
  checkout must list it. Symlinks in the path and targets belonging to a nested checkout
  refuse.
- Git's index must have no tracked or staged path at or below the target, including a
  clean tracked child. Git status must report an untracked path (`??`). The only
  ignored entries (`!!`) allowed are real directories strictly below the target whose
  names are in the shared `scripts/lib/trim-build-output-names.txt` list, such as
  `__pycache__`. Their contents must pass the same checks as the rest of the scratch.
  A refusal names any ignored path outside this rule.
- One ignored file may be the target itself: a `.pyc` directly inside a `__pycache__` that
  Git ignores as a folder. It must be a regular file with one hard link and no tracked or
  staged path, and its contents are read like any other scratch. A `__pycache__` folder
  as the target still refuses.
- Local `origin/HEAD` must select `origin/main` or `origin/master`, and the worktree's
  commit must be reachable from that ref. The preview names the ref it used. It uses
  the tracking ref already on disk and makes no fetch.
- A directory may hold up to 10,000 entries including the root, with at most 100 MiB
  of logical file and link bytes. Every symlink below it must resolve inside it. The
  common protected paths and deny lists apply, including nested Git metadata and
  secret names. A single-file target must be regular and have one hard link.
- The same 100 MiB limit bounds the content check for both directory and single-file
  targets. The remover reads each regular file in full without following symlinks,
  including binary files. If a file exceeds the size limit, cannot be read in full,
  or changes during the read, the entry is refused. Any PEM, PGP or PuTTY private
  key header or key-shaped `sk-` text triggers a refusal, even in source code,
  documentation or CSS. The `sk-` check requires at least 16 letters, digits,
  underscores, periods, slashes, plus signs or hyphens after the prefix. The
  check also looks for JSON `private_key` fields and token forms for
  GitHub (`gh[pousr]_`, `github_pat_`), Supabase (`sbp_`), Slack (`xox[baprs]-`),
  and AWS (`AKIA`, `ASIA`), including after JSON and percent escapes. Refusals
  name the file and the kind of credential so a person can inspect the named
  file. The remover omits its contents from the report.

The remover closes its own target descriptors for the busy check and verifies the target's
identity when reopening it. It repeats the scratch checks immediately before removal.
For each regular file it checks the full file stat again just before unlinking. For a file
already unlinked under another name in the same tree, it accounts for that unlink and
compares the bytes to the earlier read. A changed file stops the removal at that file.
POSIX leaves a window for changes between the last stat and the unlink.
Keep writers and Git operations stopped while applying a preview.

After removing the scratch, run plain `git worktree remove <worktree>` without `--force`.

## `ignored-eval-run`

List each file or directory separately at `<worktree>/docs.local/evals/<set>/<name>`.
Git must report the exact path as ignored, and the index and HEAD must have no tracked
or staged paths at or below it. The main checkout is refused. The linked worktree must
have matching Git registration in both directions and a HEAD reachable from the local
remote default ref. The scratch deny lists, size and entry caps, link checks and
credential scan apply at preview and immediately before removal.

Set `ruling_file` to the absolute path of a regular file outside every removal target.
The file must be at most 16 MiB, reached without symlinks, and contain the exact absolute
target path on a line by itself. The preview record and receipt store its SHA-256 as
`ruling_sha256`. Apply refuses if the ruling bytes change. Reports omit the ruling's
contents.

## `archive-work-copy`

An archive job leaves its own copies behind. Once the originals are gone, `verified-archive`
has nothing left to check, and this kind clears the copies. One row names one copy, its
`receipt_dir` and a `ruling_file` with the exact target path on its own line.

```json
[{
  "kind": "archive-work-copy",
  "path": "/Users/<you>/Gits/lab/docs.local/job/verify/sample",
  "receipt_dir": "/Users/<you>/Gits/lab/docs.local/job/receipts/sample",
  "ruling_file": "/Users/<you>/decisions/archive-copies.txt",
  "reason": "The archive is on Drive and was read back",
  "authority": "Example owner decision, row 2"
}]
```

The target must be exactly one of these, as the receipts name them:

- the `stage` in `MANIFEST.json`, or its parent when that holds nothing but the stage;
- the folder of the `download` in `recovery.json`, holding only the archive and
  `extracted/<last folder of source>`;
- the archive in `pack.json`, or the `.listing.txt` or `.sha256` file beside it.

Preview, apply's first pass and the last step before removal each check that:

- **The receipts agree.** These are the [`verified-archive`](#verified-archive-files) receipt
  checks, staged or direct, with an equal MD5 in the pack and verify records. Three of them
  change because the originals are gone. The repository comes from the recorded source path.
  The source is not opened, so no original is compared. A stage that is gone is not opened
  either. One that exists must still be the directory the pack read, when a separate pack
  manifest recorded that directory. When `MANIFEST.json` is itself the pack manifest, nothing
  recorded it, so only the files are proven.
- **Drive has the archive now.** A fresh GET by the receipt's Drive id must return that id,
  the archive's name, size and MD5, exactly the recorded folder as parent and
  `trashed: false`. Any error, timeout or missing field refuses.
  See [reading Drive from another Mac](#reading-drive-from-another-mac) when this one has no
  Drive sign-in.
- **Every byte is accounted for.** Each file must be in the manifest at its own path with the
  same size and SHA-256, or be the archive itself. One extra, changed or moved file refuses
  the row, including a `.DS_Store`. A missing file or an empty folder inside the tree does not.
  Only folders and single-link files of the current user on one device are allowed, with no
  symlinks and no Git metadata.
- **The pack's two text files are proven.** The listing must name exactly the manifest's
  files, and only folders above them or in the pack manifest. The `.sha256` file must be the
  one line for this archive.
- **Git does not hold it.** Inside a checkout, the target must be ignored, with no tracked
  file in it, in any upper or lower case. A target outside every checkout passes; a `.git` file
  above it that leads nowhere refuses.
- **Nothing has it open**, as for the other kinds.

Hashing, the open-file check and the Drive lookup are slow, and run in that order. After the last
of them, the receipts, pack manifest, recorded source and Git are all checked again, the target is
listed, the ruling is read, and every entry must still be what was hashed. Removal follows at once.

The deny lists do not refuse a proven file, because its exact bytes are in the archive just
seen on Drive. Preview prints how many files and folders each deny class would have matched. The
caps are 4 GiB of file data and 20,000 entries including the root for each row.

A target that is or holds the receipt folder, the pack manifest or the recorded source is
refused. The receipts, ruling file and pack manifest also join the manifest-conflict proofs.
One manifest can hold all of a job's copies, but not a staged `verified-archive` row that
still needs them.

## `moved-aside-app`

Each VoiceBar update moves stray copies of the app into
`~/.voicelayer/voicebar-dedupe-backup/<YYYYMMDD-HHMMSS>/bundles/`, and nothing empties that folder. One row clears one
copy. It never touches anything else there: the stamp folder's plist and `LaunchAgents` backups stay, and so does an
emptied `bundles` folder.

```json
[{
  "kind": "moved-aside-app",
  "path": "/Users/<you>/.voicelayer/voicebar-dedupe-backup/20260105-093000/bundles/_work_dist_VoiceBar.app",
  "release": {"repo": "EtanHey/voicelayer", "tag": "v2.2.41", "asset": "VoiceBar.zip"},
  "reason": "An update set this copy aside",
  "authority": "Example owner decision, row 3"
}]
```

`release` is optional; without it a copy can only go by age. Name one only when it is published: a named release that
cannot be read or checked (a timeout, no network, no such release, a tag that is not the bundle's version) refuses the
row, however old the copy is. Every copy must pass these:

- **The path** is one `.app` folder directly inside that `bundles` folder, and the stamp folder's name is a real time.
- **The signature** passes `codesign --verify --deep --strict`, was made with a certificate Apple issued to VoiceBar's
  team, and is for VoiceBar's bundle id, `com.voicelayer.voicebar`, which `Info.plist` must also name. An ad-hoc or
  broken signature refuses.
- **The tree** holds only folders, files and symlinks of the current user, with no Git metadata, no hard link and no
  symlink that leaves the bundle or leads nowhere.
- **Extended attributes** are only the ones macOS adds itself: `com.apple.quarantine`, `com.apple.provenance`,
  `com.apple.macl` and `com.apple.lastuseddate#PS`. `codesign` does not look at them, so any other name refuses.
  `com.apple.FinderInfo` is allowed only on a `.DS_Store` file of at most 64 KiB, and only at 32 bytes.
- **Nothing uses it**: no file open under it and no process running from it.

Then one of two rules lets it go, and the verdict says which:

- **It equals a published release.** This is the `app-bundle-with-release` proof: same tag rule, same download, same
  byte-for-byte comparison. Such a copy may go at once.
- **It was moved in more than 7 full days ago.** Two times are read: the stamp folder's name (local time) and the change
  time of the bundle's own folder, which a move sets. The younger one decides, by this Mac's clock. When a release was
  named and the copy differs from it, the verdict says so. On this route every file must be on the signature's own file
  list (`Contents/_CodeSignature/CodeResources`). Besides those, only the main executable, `Info.plist`, the list
  itself, Apple's notarization ticket and a `.DS_Store` file of at most 64 KiB are accepted. The verdict and the receipt
  name each such `.DS_Store`. A recording, a database or any other extra file at any depth refuses the copy.

If either time is in the future, the copy is refused, whatever the release proof says. The preview records which rule
applied, and apply refuses when another one applies by then.

The deny lists do not apply to this kind. The update names a copy after the path it came from, so a copy from a
`backups` folder carries that word. Inside, each file is on the signature's list or in the release.

Apply repeats all of this. Right before the removal, every entry must still have the change time it had before apply's
proofs were read, so an edit that puts the old time stamp back is caught, and the process list is read once more.

## `codeql-database`

Name the database directory itself. For a run that saved its database in `db`,
this row leaves the run's logs, results and source copy beside it intact.
CodeQL also keeps `src.zip`, `log/` and `results/` inside the database, and
those go with it. Copy out any results you still need first.

```json
[{
  "kind": "codeql-database",
  "path": "/Users/<you>/work/project/.build.noindex/analysis/run-1/db",
  "reason": "Finished analysis, results saved beside the database",
  "authority": "Owner approved removing this run's database"
}]
```

- The nearest Git checkout must ignore its top-level `.build.noindex` and the
  database below it. No enclosing checkout may track the target or anything
  inside it in its index or current commit.
- A regular `codeql-database.yml` at the database root must name a single
  `primaryLanguage`. For example, `primaryLanguage: python` requires exactly
  one `db-python` directory and no other `db-*` entries at that level.
  The remover accepts up to 64 KiB of simple generated UTF-8 metadata.
  If present, `finalised` or `finalized` must be `true`. Any `inProgress` key
  means the database is unfinished. A file with neither key is accepted,
  because older CodeQL versions write neither. Ambiguous metadata, links,
  other owners and denied names stop the row. So does a value that starts with
  `{`, `[`, `&` or `!`, except the empty `{}` and `[]`.
- CodeQL names a relation file after its table, and some of those names contain
  the word token. Only these are allowed, and only for a regular file directly in
  `db-<language>/default/`: `tokeninfo`, `next_token`, `token_trees` and
  `modtokens`, each also with lower-case words and underscores before it
  (`ruby_tokeninfo`), then `.rel` or `.rel.meta`. The file is not read. Every
  other name with token in it stops the row, and so does any name with secret,
  credential or password in it. GitHub does not document this format. The
  endings come from public reports:
  [`.rel`](https://github.com/github/codeql/issues/12406) and
  [`.rel.meta`](https://github.com/StarGazerM/codeql-ascent).
- If a removal stops part way, preview the same row again and apply it. The
  language folder and then the marker go last, so the rest can still be checked.
  If only `codeql-database.yml` is left, look at it, then remove the folder by
  hand. If only the empty folder is left, remove it by hand.
- Wait for the analysis to finish and close any programs using the database.
  Preview and apply check open files and running programs. They bind the metadata
  and file identities to the preview and repeat the checks before removal.
  If the evidence changes, inspect the folder and preview again.

## `source-copy`

A review often unpacks whole commits with `git archive` to compare them. Git can
make every byte of such a copy again. Name the copy's own top folder and the
commits its files come from.

```json
[{
  "kind": "source-copy",
  "path": "/Users/<you>/work/project/.build.noindex/review/run-1/mix",
  "commits": ["0123456789abcdef0123456789abcdef01234567"],
  "saved_to": "/Users/<you>/work/project/docs.local/review-edits",
  "reason": "Finished review, only two files were edited by hand",
  "authority": "Example owner decision, row 5"
}]
```

- **The place.** The copy is below `.build.noindex` or `.build` at the top of its nearest Git
  checkout. Select the copy itself. Neither parent qualifies as a copy. That checkout ignores the copy,
  and no checkout around it tracks anything in
  it. The current user owns every entry. A `.git` file or folder anywhere inside
  refuses, so a clone or a worktree is never a source copy.
- **`commits`.** One to five full 40-character commit ids of that checkout. A tag or
  a remote-tracking branch must reach each one. This reads local refs and does not
  fetch: it proves that Git can make the file again here, not that a server has it.
  Git must also give back the bytes of every matched file, so a checkout with a
  missing or damaged object refuses. A copy may mix files of several listed commits.
- **The files.** Each regular file must have the same bytes as the file at the same
  path in one of the commits. A symlink must have the same target text as the
  tracked symlink there. It is never followed. Git's own object id over the raw
  bytes decides, and no Git filter runs. File modes are not compared. A missing
  file is fine, and an empty folder is too.
- **Files in no commit.** Two sorts of regular file are allowed. One is bytecode in
  the `__pycache__` beside a `.py` that a commit proves, with exactly the name CPython
  or pytest gives it. For `token.py` that is `token.cpython-314.pyc`, the same with
  `.opt-1` or `.opt-2` before `.pyc`, or `token.cpython-314-pytest-9.0.2.pyc`. The other
  is a file with an identical copy at the same relative path under `saved_to`.
  Anything else refuses the row, which names the first five paths and the count.
  For a link in no commit, list its commit or move it out. Saving it does not help.
- **`saved_to`** is optional. It is a folder outside every manifest target and every
  temporary folder. The remover reads it and never writes there. Edits by hand are in
  no commit, so their saved copies are all that is left of them. Each one is read again
  right before its original goes, and the removal stops if it is gone or changed.
- **Forks and attributes.** A resource fork, or any extended attribute other than
  macOS's own quarantine, provenance, privacy and last-used marks, refuses the row,
  because no commit holds it.
- **Names.** The [name lists](#refusals-the-whole-entry-nothing-removed), including session history,
  do not apply to a file that a commit proves, such as `sessions/sample.jsonl`. A denied
  folder must be in a listed commit and contain only proven entries. The lists apply to the copy's
  own name and to files in no commit, except the bytecode described above. If its `.py`
  is missing or edited, the lists apply.
- **Links and use.** A file with a second hard link refuses. Preview and apply check
  open files and running programs. Every entry must be unchanged from the preview
  until its removal.
- **After a stop.** Preview the same row again and apply it. Within a folder the
  bytecode goes before the sources that prove it, so the rest can still be checked.

Receipts add `commits` and `saved_to`, which say how to make the copy again.

## `identical-copy`

Use this when you keep one build and want to remove an older one. A file can
change names between builds. If a file exists only in the older build, save it
yourself first, keeping its relative path.

```json
[{
  "kind": "identical-copy",
  "path": "/Users/<you>/work/project/docs.local/old",
  "kept": "/Users/<you>/work/project/docs.local/current",
  "saved_to": "/Users/<you>/work/project/docs.local/edits/old",
  "reason": "The current build and saved edits cover the old build",
  "authority": "Example owner decision, row 6"
}]
```

- **Choose one folder.** `path` must be a direct child of `docs.local` or
  `.build.noindex` at the top of its nearest Git checkout. That checkout must
  ignore the folder. No enclosing checkout may track anything in it. You must
  own the whole tree on one device. Git metadata, special files and second
  hard links refuse the row.
- **Name what stays.** `kept` must be a real folder below either of those two
  parents in the same checkout. Omit `saved_to` if you have no separate edits.
  When present it must be a real folder outside temporary storage. Neither
  proof folder can be a manifest target, contain one or sit inside one.
  A conflict between rows refuses both. The remover writes to neither folder.
- **Check the files.** A regular file must match a different inode by size
  and SHA-256 anywhere in `kept`, or at the same relative path in `saved_to`.
  A symlink needs a symlink with exactly the same target text at the same
  relative path in either folder. Links are never followed. File modes and
  modification times are not compared between copies. An empty folder is
  fine too. A refusal gives the count and first five paths without a match.
- **Names.** The database, backup, model and secret name lists apply to the
  names of `path` and `kept` and to files proven only by `saved_to`. A match
  in `kept` lifts those lists for the file, even if it also has a saved copy.
  Session history always refuses.
- **Limits.** The old folder and the kept folder each allow up to 50,000
  entries and 8 GiB of regular file contents. Rows can share `kept`. The
  remover hashes it once per run. Open files and running programs still
  refuse the row. The [source-copy](#source-copy) rules for extended
  attributes apply here too.
- **After a stop.** Just before removing each file or link, the remover
  checks the proof and the original again by device, inode, type, size,
  modification time, change time and link count. A missing or changed file
  stops the run. Restore the proof if needed, then preview and apply what
  remains. Stop writers first. The [usual gap before unlink](#limits) applies.

Receipts count files and symlinks together. When both folders have a match,
the file counts once under `kept_files`.

## `model-graph`

TLC, the TLA+ model checker, writes its whole state graph to disk when it runs with `-dump dot`. One file can reach
5 GB, and running the model again makes it again. One row removes one such file, never a folder; its log, `run.json`,
`.tla` and `.cfg` files stay.

```json
[{
  "kind": "model-graph",
  "path": "/Users/<you>/work/project/.build.noindex/formal/run-1/Fixed.dot",
  "reason": "State graph of a finished model check",
  "authority": "Example owner decision, row 4"
}]
```

- **The place.** The file is at any depth below `.build.noindex` at the top of its nearest Git checkout or linked
  worktree, or at either [closed worktree location](#build-output-inside-buildnoindex).
  Git ignores it, and no checkout around it tracks it. It is a regular file of the current user with one
  link, and no symlink leads to it.
- **The name.** A `.json` is named `graph.json` or ends in `-graph.json`; `run.json`, a states list or a trace refuses
  whatever it holds. A `.dot` may have any name, because whoever runs TLC picks it. The [name
  lists](#refusals-the-whole-entry-nothing-removed) apply to both, so a graph named after a `Token` model refuses.
- **The content.** Each check reads at most 1 MiB from the start, and 128 bytes from the end of a `.json`. Apply checks
  again, so it reads them again.
  - `.dot`: the exact header TLC writes, then a first state with a numeric id and `/\ variable = value` text. The
    `_liveness.dot` graph TLC writes beside it for temporal properties has its own first-state form, which is
    accepted too. Any other Graphviz file refuses. A dump from a run that was stopped is accepted when its first state
    is complete within that first 1 MiB.
  - `.json`: that graph as a script saves it with Python's `json.dumps`: `{"nodes": {id: text}, "edges": [[id, id]]}`,
    with numeric ids and the same text, and nothing after the edges. A plain list of states refuses, because the trace
    of a failed check looks the same, and a trace is evidence.
- **Not in use, not changing.** lsof runs last of the slow checks, after Git, and must find no process with the file
  open. That is a snapshot: a process that opens the file just after it is not seen. Right after lsof, the inode, size,
  modification time and change time must be the ones the content check read, and at apply the preview's too.

The graph of a model that fails its check is accepted too. The counterexample stays in the run's log, not in the graph.
A model with one variable may start with `variable = value` alone. The middle of the file is not read: a
file that starts as a graph and holds something else later is not noticed.

## `ruled-folder`

Set `ruling_file` to the absolute path of a regular file outside all removal targets, as
for `ignored-eval-run`. Put the exact absolute target path on its own line. Each optional
`accept` line gives a lowercase SHA-256 followed by the exact path relative to that target.

```text
/Users/<you>/.cache/t3speak/proof-v0.1.15-nightly.20261206.5799
accept e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855 assets/stream-tokenizer.js
```

Only `.js`, `.js.map`, `.mjs` and `.css` files can be accepted for names containing token, secret,
credential, password or session, or for provider-token content matches. A script and its source
map each need their own path and hash. An `accept` line cannot lift a name containing `.env.`
such as `.env.js` or `prod.env.mjs`. All other deny checks apply, including
private keys, environment files, certificates, databases, backups and denied directory
names. A missing, changed or unnecessary acceptance refuses the folder.

The directory must be unused and outside all Git checkouts and worktrees. It may hold
only directories and single-link regular files owned by the current user on the same
device. Nested Git metadata is refused. The caps are 512 MiB of file data and 10,000
entries including the root. Preview reports the accepted file count and records the ruling
hash in the preview and receipt. Apply repeats the checks before deletion and requires the
same ruling bytes and tree as preview. After the content scan it checks for open files once more,
asks Git, lists the folder and reads the ruling, and last compares every entry with the one it scanned.

## `store-work-copy`

Use one row for each finished database rehearsal folder. Set `path` to its absolute path.
Its exact home-relative name must appear in `scripts/lib/store-work-copies.txt`.
It must sit directly under `Library/Caches` in the home or directly under `.build.noindex`
at the root of a checkout below `Gits/` or a registered T3 worktree below `.t3/worktrees/`.
For the checkout layout, Git must ignore the folder and its contents. No enclosing
checkout may track anything in it in the index or HEAD. A worktree lock stays in place.

The ordinary `reason` and `authority` fields
are required. Supply three distinct regular files by absolute path, without symlinks,
outside all removal targets.

- Put the exact absolute directory path on its own line in `ruling_file`, as for
  [ruled-folder](#ruled-folder). The preview binds the ruling's SHA-256.
- Set `live_store` to the original database. It may be open. The remover reads only its
  first 16 bytes to check the SQLite signature. Its size must be at least 90% of the
  largest regular `*.db` file anywhere in the copy. A first removal requires such a file.
  Writes to the same live store are allowed. The remover checks its latest size again
  and refuses a different file at that path during verification.
- Set `backup` to a finished backup. It must be nonempty, closed, and have a modification
  time strictly later than every file and symlink in the copy, including sidecars.
  These checks cannot establish whether a backup will restore successfully.

The directory must belong to the current user, have mode `0700` and be on the home
volume. The path may contain no symlink. Inside, symlinks must resolve within the
directory. Mounts, Git metadata, bare repositories, special files and extra hard links
are refused. The remover checks for open files and running programs and refuses if it
cannot inspect a process. Apply repeats the process checks after the last listing,
then reopens the same directory and rechecks the external files before removal.

The remover never reads the contents of files in this directory. Only this kind permits
database and secret names together without a content scan. A rehearsal may leave
an empty regular file named exactly `.backup.lock` or regular Python files such as
`backup_daily.py`. Only this kind allows that lock and skips the `*backup*` pattern
for regular files ending in `.py`. The backup must still be newer than all of them.
Other backup patterns and all model and session history checks still apply.
Preview reports the regular file count,
their total size by name and allocated bytes. Shared blocks and snapshots can reduce
the space actually recovered.

The preview ID binds the relative names, sizes, modification and change times and
file identities. Apply repeats the checks and writes a synced `STARTED` receipt before
the final checks and removal in place. It records `REMOVED` or `FAILED` afterwards.
If the run stops, inspect the remaining files and preview again. The `STARTED` row
records the directory's device, inode and birth time where available. Only that same
directory at the same path on the same host can continue an unfinished removal.
An older receipt without the birth time field requires all the usual database checks.
On systems without a birth time, new receipts record an explicit `null` and the
device and inode must still match. A stop during deletion can
leave just `STARTED` or a `FAILED` row marked `during_removal`. A failed check before
deletion cannot start a retry. A `REMOVED` row closes it.

The next preview names the unfinished removal by its earlier preview ID, even if
an open file still blocks it. On a retry the last database may already be gone.
The remover skips the requirement
for a regular `*.db` and the 90% comparison. It still checks the live header, the
backup against every remaining file, the new preview's listing and all other conditions.

## `hub-model`: a downloaded Hugging Face model

A model the Hugging Face client downloaded lives in two places: its own folder,
`~/.cache/huggingface/hub/models--<org>--<name>`, and, for newer downloads, shared files in the hub's
`blobs/` folder. Removing only the folder frees almost nothing, because the bytes are in the shared files.
This kind removes both, and only when every byte can be downloaded again by anyone.

```json
[{
  "path": "/Users/<you>/.cache/huggingface/hub/models--<org>--<name>",
  "kind": "hub-model",
  "reason": "<why this model can go>",
  "authority": "<who ruled, where>",
  "ruling_file": "/Users/<you>/<path to the file the model's owner wrote>"
}]
```

The row is eligible only when all of these hold. Anything the tool cannot judge refuses, with the reason.

1. **The path** is exactly `.cache/huggingface/hub/models--<org>--<name>` under the home, a real
   directory, not a link (`datasets--*`, `spaces--*`, a nested folder and `models--gpt2` without an org are
   refused). `<org>` and `<name>` hold letters, digits, `.`, `_` and `-`, never `--` or `..`.
2. **A ruling**: `ruling_file` names the exact path on a line by itself, as for
   [`ruled-folder`](#ruled-folder). The preview and the receipt record its sha256; apply refuses if it changed.
3. **Not kept**: `<org>/<name>` (compared case-insensitively) is not on `scripts/lib/kept-models.txt`, a
   tracked list that ships with the remover. A live service has each model on it open.
4. **Every file proven public.** The folder may hold only what the hub client writes:
   - `blobs/<name>`: a regular file, or a link whose text is exactly `../../blobs/<2 hex>/<64 hex>` (a
     shared file). The name is the file's sha256 (a large, LFS file) or its git blob sha1 (`sha1` of
     `blob <size>\0` and the bytes; a small file). The content, read in full, must hash to that name; for a
     link, the shared file's content must. A name ending in `.incomplete` is a partial download and refuses.
   - `snapshots/<commit>/<path>`: only folders and relative links that land in this folder's `blobs/`
     (`../` once per level, then `blobs/<name>`). Any other link text, an absolute link or a regular file
     refuses.
   - `refs/<name>`: small files holding a 40-hex commit. `trees/<commit>.json`: the client's copy of a
     listing, at most 16 MiB. `.no_exist/<commit>/...`: folders and empty marker files, one for each file
     the hub said does not exist (their names, such as `added_tokens.json`, hold nothing).
   - Anything else refuses (`unknown entry`), and so does a link out of the folder or the hub.

   For each `snapshots/<commit>`, the tool reads
   `https://huggingface.co/api/models/<org>/<name>/tree/<commit>?recursive=true` with no token, cookie or
   login header, follows every `Link: <...>; rel="next"` page (at most 100), and refuses a next page it
   cannot read. Only a 200 with a JSON list counts: a 401 or 403 (gated, private or gone), a 404 (a local,
   renamed or deleted model), a redirect, a 500, a time-out (30 s) or a malformed row refuses. Every link in
   the snapshot must be a row of that listing that names the same blob (`lfs.oid` for a large file, else
   `oid`), the same size and, for a shared file, the same `xetHash`. A file that is not in the listing (a
   local fine-tune, an edit) refuses. A blob that no snapshot reaches must fit a row of a listed commit.

   Listed is not downloadable: a gated model answers its listing with 200 and no token, while its files
   need a login that accepted its terms. So, also with no login, the tool reads
   `https://huggingface.co/api/models/<org>/<name>/revision/<commit>` for each commit and requires
   `private`, `gated` and `disabled` to be exactly `false` (missing, `"auto"`, `"manual"` or anything else
   refuses). Then it proves the download itself, file by file: a GET of
   `https://huggingface.co/<org>/<name>/resolve/<commit>/<path>` for byte 0 only (`Range: bytes=0-0`), with
   no login header at any hop, following redirects itself (at most 5, each with a `Location`, https only).
   - The hub's own first answer must name the commit (`X-Repo-Commit`) and the file (`X-Linked-Etag`: the
     git oid of a small file, the sha256 of a large one; `ETag` when the hub serves the file itself).
   - The last answer must be 200 or 206 and state the file's exact full size: the total of `Content-Range`
     (`bytes 0-0/<size>`), or `Content-Length` on a 200.
   - An empty file is settled by the hub's etag (the empty git blob) and a stated size of 0; a 416 with
     `bytes */0` is the right answer for byte 0 of nothing.
   - A 401, 403 or 404, a missing `Location`, a redirect to plain http, a sixth redirect, a login page or
     another host's page (which do not state the file's size), another commit or another etag all refuse.
     A copy that only a login can fetch again stays.

   As measured on a public model (23 Dec 2026): a small file's resolve answers 307 to the hub's own
   `/api/resolve-cache/...`, which answers 206 with `ETag` = the git oid; a large file's answers 302 to a
   CDN host, which answers 206 with `ETag` = its Xet hash (not the sha256, so the CDN's etag is not
   compared; the hub's `X-Linked-Etag` is). Each answer reads no body beyond what the server sends for one
   byte.

   The client's own small files are read before they go. `trees/<commit>.json` must parse as
   `{"format_version": 1, "files": {...}}`, with no key twice in any object at any depth (a reader could
   take either copy), and hold only rows that are objects for a path of the public listing for that commit
   and match it: `size` and `blob_id` (the `oid`), plus `lfs_sha256`, `lfs_size` and `xet_hash` for a large
   file, and no other field, compared with their JSON types (`true` is not `1`). A `null` row, or a row for
   a path the listing does not have, refuses. A tree cache for a commit with no snapshot is checked against that commit's
   listing. A shared file's `.lock` must be empty, and every line of its `.refs` must be
   `<models|datasets|spaces>--<name>/blobs/<blob name>`, each ending in a newline. Anything else refuses the
   row and names the file.
5. **Shared files.** A shared file is `<hub>/blobs/<2 hex>/<64 hex>`, named by its Xet hash (not a
   sha256), with an empty `<hash>.lock` and a `<hash>.refs` beside it. The tool scans every link in every
   other `models--*`, `datasets--*` and `spaces--*` folder under the hub and asks the kernel where each one
   lands (judged by device and inode, never by the link text). A shared file goes only when no folder
   outside this manifest's `hub-model` rows links it and it has one link. If another folder uses it, it
   STAYS and the row is still eligible; the reason says how many shared files and bytes stay and for whom.
   When two rows in one manifest share a file, it goes with the last of them, and only when every one of
   them is eligible (and, at apply, removed first). The preview lists each deferred file by its Xet hash
   beside the row that will remove it. Its `.lock` and `.refs` go with it.
   The same scan resolves each link from another folder name by name, as the kernel does (each link met
   spliced in, `..` taken from the real folder reached): a link whose chain passes this model's folder or
   any name in it (a folder, a link, a file: `snapshots/<commit>`, `refs/main`, a blob, the folder itself)
   refuses the row (`... links into this model's folder and would dangle`), because that link would break
   when this folder goes. A link to a shared file in the hub's own `blobs/` passes no name of the folder:
   that use is the shared-file rule above, and the row stays eligible.
   - What `.refs` means: one line per link that uses the file, as `<folder>/blobs/<name>`. It is not
     trusted alone: on the M4, three `.refs` files name folders that no longer exist (their shared files are
     gone too), so it can be stale in both directions.
   - When the file stays, its `.refs` is left as it is. A stale line naming the removed folder can only make
     the client keep the file longer, never remove bytes another model still needs, and the remover never
     writes into a file it does not remove.
6. **Unused**: `lsof` finds no open file under the folder, nor any of its shared files (going or staying)
   or their `.lock` and `.refs`. A process using this model through a shared file has that file open, not
   anything under the folder. Checked at preview and again at apply.
7. **All the usual safety**: bound descriptors, the spelling and mount checks, no link is ever followed out
   of the hub, preview and apply with the same identity checks, receipts and the drift refusal.

Names: the model and backup name rules, `*token*` (`tokenizer.json`) and the rest of the name deny lists
are lifted inside the folder, because every file is proven by content. The key and login names that are
never exempt (`.env*`, `.netrc`, `.npmrc`, `.pypirc`, `auth.json`, `id_rsa*` and the rest listed under
[the pnpm store](#store-files-are-proven-by-hash-not-by-name)) and a file name ending in a database suffix
still refuse, even when the hub lists them. `refs/` names keep the full deny lists. `.locks/models--<org>--<name>`
(empty lock files) is left alone.

Bytes: the preview counts the folder's allocated blocks plus every shared file that goes with the row and
its `.lock` and `.refs`, so the number can be compared with `df` after apply. A shared file that stays, or
that goes with a later row, is not counted on this row.

Apply reruns everything in its own preview pass (the listings, the revision and the download proofs are read
again and every file is hashed again), and refuses the whole apply if any row is no longer eligible (a
model that turned gated or private after the preview) or its proof, or the set of shared files that go with
it, changed: a new user of a shared file that appeared after the preview keeps it. Then, per row: the busy
check, the bound folder against the preview (root, ruling hash, the hub folder's identity, the tree
identity), the folder's removal with each regular file unlinked only while its stat still equals the one
the proof hashed, then a fresh scan for users before each shared file. The tool keeps a shared file if
any of those scans finds a user, if it has a new hard link or if it changed since its proof. The receipt
says so (`1 shared file kept: ...`).
Each shared file and its `.lock` and `.refs` are unlinked through held descriptors. If a later scan fails,
the receipt counts the folder and only the shared files and sidecars already removed.

Cost: every file is read once per run, in 8 MiB blocks, and a shared file used by two rows is hashed once.
The download proof is one ranged GET per hop (two for most files), one file at a time. On the M4 (23 Dec
2026), a preview of five rows (three eligible models of 4.6 GiB with 70 files, two refused) took 39 s, nearly
all of it network round trips; hashing the 4.3 GiB model takes a few seconds of that.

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
   directly and resolved. An executable inside the bundle or a command line naming the
   folder counts as running. A calling system shell started with command text does not count.
   If `ps` cannot print the folder name back exactly, removal is refused.
   End the program or restart the computer and preview again. A process
   that exits mid-listing is skipped; any other unreadable process refuses. The `lsof` busy
   check below runs as for every kind.
5. **`rollback_store`, inside a rollback store or ignored build folder.** The target must sit inside a folder on
   `ROLLBACK_STORES` in the script (relative to the home, exact spelling), today only
   `VoiceBar-rollback.noindex`, or below `.build.noindex` at the top of its Git checkout.
   In the latter case Git must ignore both the build folder and the app, and no enclosing checkout
   may track anything in the app. Neither location allows another enclosing `.app` (the extension compared in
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
  and CloudStorage folders, Group Containers, MobileSync, `~/.cache/cc-usage`),
  compared case-folded and NFC.
  Exceptions under `~/.t3` include eligible [worktree scratch](#worktree-scratch),
  [`.next` builds](#node_modules-and-next-must-be-regenerable) and
  [runtime copies](#runtime-copies) under `worktrees/<project>/<id>/`, plus a [review clone](#review-clone) at that exact root.
- Inside Git metadata (any component that folds to `.git`); a Git repository root, or any `.git`
  inside (only `retired-checkout`, `released-clone` and `review-clone` permit their own root and immediate `.git` directory);
  a mount point, or a mount inside; a special file inside (FIFO, socket, device).
- A process has a file open under the path (`lsof -nP +D` for directories, `lsof -nP --` for
  individual files). An lsof warning, error or timeout also refuses.
- For released clones, review clones, store work copies, unreleased bundles, moved-aside apps, CodeQL databases, source copies and old kegs,
  a command line naming the folder counts as running. Both spellings of a path count.
  A calling system shell started with
  command text does not count. End the program or restart the computer and preview again.
  Removal is also refused if `ps` cannot print the folder name back exactly.
  For a non-ASCII folder, ambiguous character rendering on a process row stops
  the check. The message identifies the PID and omits the command text.
  For apps, clones and store work copies, a target name embedded in another
  absolute path can be an independent archive copy. The remover discounts
  it only when the path exists, is unambiguous and leads outside the target.
  Links, unresolved paths and arguments that also name the target still block removal.
- Any name inside (and the entry's own name) matching a deny list, compared case-insensitively (an
  [`archive-work-copy`](#archive-work-copy) counts these names instead, because it proves every file by content, and
  [`moved-aside-app`](#moved-aside-app) goes by the signature or the release):
  - database: `*.sqlite*`, `*.db`, `*.db-*`, `*-wal`, `*-shm`, `*-journal`, `*.realm`, `*.duckdb`, `*.lmdb`
  - model: `*.gguf`, `*.ggml`, `*.safetensors`, `*.onnx`, `*.mlmodel*`, `*.mlpackage*`, `*.pt`, `*.pth`,
    `*.ckpt`, `*.h5`, `*.tflite`; `*.bin` under a `models`/`model`/`huggingface`/`hub`/`weights`
    directory or over 100 MiB. Two narrow exceptions below: path files, and package files.
  - backup: `*backup*`, `*.bak`, `Backups.backupdb`, `*.backupbundle`, `*.sparsebundle`,
    `.com.apple.timemachine*`, `*.inProgress`, `.timemachine`
  - session history: `*.jsonl` under a `sessions` or `projects` directory
  - secret: `.env*`, `*secret*`, `*token*`, `*credential*`, `*password*`, `*.pem`, `*.key`, `id_*`,
    `*.p12`, `*.pfx`, `*.keychain*`, `*.kdbx`, `.netrc`, `.npmrc`, `.pypirc`, `auth.json`

The `*` patterns are real wildcards: `state.sqlite4`, `state.sqlite.tmp`, `x.mlmodelc` and
`x.mlpackage` are all refused.

Two exceptions take a regular file out of deny classes. A file that meets neither keeps every
check (apart from the SwiftPM names [inside `.build.noindex`](#build-output-inside-buildnoindex),
pnpm's own index files and hash-proven store files in [the pnpm store](#the-pnpm-store-v11-only), and the
[names judged by place](#names-judged-by-place-build-output-and-cache) in `build-output` and `cache`).

- **A Python site path file is not a model.** `*.pth` is PyTorch's weights suffix and also the
  suffix of the path files Python's `site` reads (`_editable_impl_<pkg>.pth` from an editable
  install, `_virtualenv.pth`, `distutils-precedence.pth`). Every cache or venv with an editable
  install has one. A `*.pth` counts as a path file only when all of these hold:
  - it is at most 64 KiB (real path files are 18–151 bytes; the bound fits hundreds of path lines
    and leaves no room for weights stored as text);
  - it decodes as UTF-8 and holds no NUL byte;
  - it does not start with a zip signature (`PK\x03\x04`, the container `torch.save` writes) or a
    pickle protocol byte (`\x80`, the legacy `torch.save` format at pickle protocol 2 or later);
  - it does not hold the legacy `torch.save` magic number `119547037146038801333356` anywhere. At
    pickle protocols 0 and 1 the legacy format writes it as printable text first
    (`L119547037146038801333356L`), so a loadable checkpoint can pass the line test below. Nothing
    is unpickled to check this;
  - every non-blank line is a comment (`#`), an `import ` line (which `site` runs), or a printable
    path (no control characters).

  This applies wherever the model list does (`build-output`, `cache`, `retired-checkout`,
  `release-asset-copy`). The file's name is still checked against every other deny pattern, so
  `token.pth` is refused as a secret.
- **A package file is exempt from the name deny classes, in kind `cache` on a uv cache only.**
  The uv paths are `.cache/uv`, `Library/Caches/uv` and their `archive-v0` folders. Under
  `archive-v0/<id>/` each entry is one unpacked wheel or one environment. A file there is a
  **package file** when a `*.dist-info/RECORD` in the same entry lists it with a `sha256=` hash
  (urlsafe base64) and a size that both match the file. The RECORD can sit at the entry's top (a
  wheel) or in `lib/python3.*/site-packages/` (an environment). Each row's path is resolved
  against that dist-info's parent folder, so an environment's `../../../bin/<script>` row names
  `<id>/bin/<script>`. Every RECORD, folder and file is read without following links.
  - A package file is exempt from the model, backup and secret name patterns, so
    `credentials.py`, `token.py`, `brainlayer/launchd/backup-daily.sh`, certifi's `cacert.pem`, a
    `test.key` and a test `.onnx` no longer refuse the cache.
  - **Never exempt, even when a RECORD proves them.** These stay refused, and a named, `models` or
    `sessions` folder holding one is not proven either:
    - a regular file whose name ends in a database suffix: `.sqlite`, `.sqlite3`, `.db`, `.realm`,
      `.duckdb` or `.lmdb`, alone or followed by `-wal`, `-shm` or `-journal` (`state.db`,
      `x.sqlite3`, `y.db-wal`, `Z.SQLITE`), matched case-insensitively;
    - a file or folder with one of these key and credential names, matched case-insensitively:
      `.env*` (so `.env`, `.envrc`, `.env-prod`, `.env.local` and `.ENV`), `.netrc`, `.npmrc`,
      `.pypirc`, `auth.json`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*`, `id_dsa*`, `*.kdbx`,
      `*.keychain*`, `*.p12`, `*.pfx`.

    Why: these are where live state and credentials sit, under names a package has no reason to
    ship, so the hardening costs nothing on a real cache (0 such names in the owner's two uv
    caches). Broad patterns such as `*token*`, `*secret*`, `*credential*`, `*password*`, `*.pem`,
    `*.key` and `id_*` match hundreds of ordinary package files (`tokenizers/`, `cacert.pem`,
    `id_<n>` dataset folders), so they stay exempt when proven.
  - Only the ending of a file name counts for the database rule. A proven file with a database word
    mid-name (`expo.modules.sqlite-58.0.18.pom`), or a proven `store-shm` or `store-journal` with no
    database suffix before it, is exempt like any other proven name. A folder named like a database
    (`cache.db/`, `expo.modules.sqlite/`) follows the folder rule below: proven when every file
    below it is, and the files inside are still judged by their own names.
  - The large-binary rule still applies: a package `*.bin` over 100 MiB refuses. Every structural
    check (links, mounts, special files, Git metadata, open files) applies as before.
  - The folder rules (`*.bin` under a `models`/`model`/`huggingface`/`hub`/`weights` folder,
    `*.jsonl` under a `sessions`/`projects` folder) lift only when every file under that folder is
    a package file. One unproven file or symlink in the folder keeps the rule for all of them.
  - Two more kinds of file count as proven, alongside a RECORD row's file:
    - **The RECORD itself**, when it parsed and its own row is exactly `<name>.dist-info/RECORD,,`
      (three fields, empty hash and empty size), listed once, with no other RECORD stating anything
      else for that path. A self-row with any hash or size, or with two or four fields, is not a
      self-row and leaves the RECORD unproven. It must be the same file (inode, size, mtime) that
      was read as proof.
    - **Bytecode for a package file.** A regular file at `<dir>/__pycache__/<stem>.<tag>.pyc`
      (also `.opt-1.pyc` and `.opt-2.pyc`) that no RECORD lists at all counts when all of these hold:
      - `<dir>/<stem>.py` is a package file;
      - the file starts with a 16-byte pyc header: a 4-byte magic ending in `\r\n`, then the
        flags word;
      - with flags 0 (timestamp-based), the header's source-size field equals the `.py` file's
        size;
      - with flags 1 or 3 (hash-based), the header's 8-byte source hash equals CPython's keyed
        hash of the `.py` bytes, keyed by the pyc's own magic (`_imp.source_hash`, which gives
        the same answer on Pythons 3.12 to 3.14 for 3.11 to 3.14 bytecode). Without `_imp.source_hash`,
        a hash-based pyc stays unproven.

      Anything else under `__pycache__` (another name, a bad magic, other flags, a size or
      hash that differs, a `.py` that is missing or unproven) stays unproven, and so does a pyc
      outside `__pycache__`.
  - A folder under `archive-v0/<id>/` whose own name hits a deny pattern (`tokenizers/`,
    `secrets_engines/`, `tokenizers-0.23.3.dist-info/`) is exempt from every name class when every
    file under it, at any depth, is proven. One unproven file or symlink anywhere under it
    refuses it (`contains secret (<id>/tokenizers): its folder holds a file no RECORD proves`).
    An empty folder holds no bytes and passes. The entry folder `<id>` itself, and every
    folder outside an entry, is still checked by name.
  - Listed is not proven. A path that a RECORD lists is judged by its rows alone: when a row has no
    usable `sha256=` hash (`,,`, `,,999`, a malformed hash), or a size that does not match the file,
    the file is listed and unproven. It is refused where a deny rule applies, and it never takes the
    bytecode rule above, which is only for files no RECORD lists.
  - A file is not a package file when no RECORD row lists it, or when its hash or size differs.
    It is not one either when its path is listed twice in one RECORD, or when two rows for it (in
    any RECORDs of the entry) state anything different: every stated hash and size is compared,
    including rows with no usable hash, so `credentials.py,,900` in one RECORD refuses a
    `credentials.py` another RECORD proves at 5 bytes. Nor is it one when it sits outside an
    `archive-v0/<id>/` entry.
  - **A RECORD that fails to parse leaves its whole entry unproven.** Its unread rows might have
    contradicted the others (a different size, or listing a `.pyc` that would then look unlisted).
    So no file in that `archive-v0/<id>/` entry is proven, whether by a row, a self-row or the
    bytecode rule, and every protected name in it refuses. Other entries are unaffected. A RECORD
    fails when it:
    - is not a regular file reached without links, cannot be read, or is over 16 MiB (a
      `*.dist-info` with no RECORD at all lists nothing and is not a failure);
    - is not UTF-8, or holds a byte-order mark anywhere (pip and uv never write one; it is not
      stripped);
    - has any strict CSV error anywhere (an unterminated quoted field at the end, text after a
      closing quote);
    - has a row whose raw path field is invalid. The field is checked before it is joined, so no
      folder spelling (`RECORD/`, `RECORD/.`, `RECORD/x/..`) can become a file's path. Invalid means
      absolute, ending in `/`, an empty or `.` component, a backslash, a NUL, or a `..` anywhere
      except a leading run. A leading run climbs from the dist-info's parent through real folders
      (an environment's `../../../bin/<script>`), and it must stay inside the entry. A correctly
      quoted `"tokens.dist-info/RECORD","",""` is still the self-row.

  Why this is safe: every exempt file is hash-proven to match a row in a RECORD that came with a
  package wheel, or is that RECORD, or is bytecode whose header is bound to such a file; uv
  fetches the package from its index again when it is next needed, and Python rewrites the
  bytecode. A pyc's body after its header is not hashed: the proof is that the file has a pyc's
  name, place and header for a proven source, not that its body is that source's bytecode. A RECORD
  is a consistency proof against accidents, not against someone who forges it: it is not signed, so
  a RECORD written to match the files clears them. An accident cannot produce matching size and
  sha256 rows, and anyone able to forge one can delete the files directly; the never-exempt names
  above are the defence in depth for that case. It also does not show that the index still serves
  that version. A file the owner put there by hand has no RECORD row, so it keeps every check. Any other kind, a pip cache, a venv (`build-output` `.venv`) and a
  checkout never get this exception.

The deny lists apply in full, apart from the two exceptions above, to `build-output` (except also the SwiftPM
build-database and index-store names [inside `.build.noindex`](#build-output-inside-buildnoindex) and the
[names judged by place](#names-judged-by-place-build-output-and-cache)), `cache`
(except also pnpm's own index files and hash-proven store files in [the pnpm store](#the-pnpm-store-v11-only),
never for a file ending in a database suffix or the key and credential names listed there, the SwiftPM cache's
`manifests/manifest.db`, and the names judged by place),
`retired-checkout`, `released-clone` and `review-clone` (except [proven tracked names](#released-clone),
[listed paths](#listed-paths-in-a-clone) and names judged by place inside proven ignored
`node_modules`) and `release-asset-copy`. A `node_modules` tree with
a file such as `token.js` directly in it (outside any package) is refused. For `app-bundle-with-release` the content lists are
replaced by the exact release comparison: a VoiceBar bundle ships `silero_vad.onnx` and
`node_modules` files named `*token*`, and every one of those bytes is in the public release
asset, so removing the copy loses nothing that cannot be downloaded again. One extra,
missing or changed file refuses the bundle. The structural refusals above still apply to it.

## Preview, then apply

Preview evaluates every entry and prints `verdict, bytes, kind, path, why`. It writes
`~/.golems/guarded-remove/previews/<id>.json`, binding the sha256 of the exact manifest bytes,
the host, the sha256 of the remover script's own bytes (`script_sha256`), and for each
eligible entry the root directory's device and inode plus a digest of its tree identity (the
root's device, and every entry's inode, mtime, size and mode). The id is a hash of that
record. At startup the remover reads its script once and checks that it compiles to the running
code. If it cannot verify that match, it refuses before evaluating any entry. Preview and apply
use that startup hash and look up helper files in the same release directory throughout the run.
A preview from an earlier version of the tool is refused.

The previews and receipts live in the home, not in a release, so a `~/.golems/current` flip
leaves them in place. A preview made by one copy of the remover applies only with a copy
whose bytes are the same: after `current` flips to a release whose remover differs, or when
switching between the checkout copy and the release copy, apply refuses with
`preview was made by a different guarded-remove`; preview again with the copy you will apply
with. A preview with no `script_sha256` (made before this check existed) is refused the same way.

`--apply --preview <id>` refuses unless the preview exists on this host, is under 24 hours old,
the manifest bytes are unchanged and the remover's bytes match the preview's. It then reruns every check (including the release
download and comparison). If any entry that was eligible at preview is no longer eligible, or
its root or tree identity moved, nothing is removed. Entries refused at preview are skipped
(and the run exits 1).

Directory removals then run in this order, with nothing slow between the checks and the removal.
Verified archive members, [raw recordings](#raw-recordings) and [model graphs](#model-graph) each have their own sequence. A
worktree scratch file gets the same scratch and identity checks as a scratch directory,
then the bound file's identity is verified again before it is unlinked through its
parent descriptor.

1. The lsof busy check (it can take minutes on a large tree).
2. The path is opened from `/` one component at a time with `O_NOFOLLOW` and the spelling
   check, keeping file descriptors for the parent and the target. The structural and bundle
   checks run on those descriptors.
3. The root's device and inode, read from the open descriptor, must equal the preview's, and
   the tree identity, read through the descriptor, must equal the preview's digest. The same
   walk records every entry's device, inode and file type by relative path; because the digest
   matched, that set is exactly the previewed tree. After it, Git is asked about a
   `build-output` folder once more.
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
`GIT_*` variable removed and the C locale, and only git's own answer that neither the folder nor
any folder above it is a repository (exit 128) counts. Any other exit or output refuses, such as
the one for a `.git` file that leads nowhere, and so does a work tree, a bare
repository or Git metadata at or above the directory.

Preview writes one row per entry, including refusals. Apply writes `STARTED` before
the final checks for each eligible **directory** it reaches, including a cache.
An ordinary finish adds `REMOVED` or `FAILED`. A lone `STARTED` proves neither
that a file was removed nor that the attempt finished. Inspect what remains before
retrying. Single-file targets have no `STARTED` row. Skipped entries get `SKIPPED`,
and a failure can leave later entries without any apply row.

For example, a successful apply of a cache directory followed by one runtime file
produces these rows in order.

| Kind | Verdict |
| --- | --- |
| `cache` | `STARTED` |
| `cache` | `REMOVED` |
| `runtime-copy` | `REMOVED` |

Each entry's JSON row records the time, host, caller (`T3CODE_THREAD_ID` when set, the user and
parent pid), mode, preview id, path, kind, reason, authority, bytes, verdict and why.
`unreleased-bundle` rows add `authority_file`, `authority_line`, `authority_line_number`,
`authority_sha256` and `checks` (each of the five checks and its result).
Once the final bundle checks start, the terminal row reports that round.
Checks it never reached say `not evaluated`. The line number and digest stay
empty unless that round found the exact authority line in the record.
`drive-verified-raw` adds `drive_id`, `md5`, `ruling_file` and `ruling_sha256`;
`archive-work-copy` adds `drive_id`, `receipt_dir`, `ruling_file` and `ruling_sha256`;
`source-copy` adds `commits` and `saved_to`;
`identical-copy` adds `kept`, `saved_to`, `kept_files` and `saved_files`.
`moved-aside-app` adds `route` (`release` or `age`) and `ds_store` (each unlisted `.DS_Store`). A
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
place. Run it after producers have stopped (quit the app first). The last questions before a
removal (the ruling, the receipts, Git, the listing) are quick, and each is asked once, one after
the other. A change made after its question and before the removal is not seen. Network access to GitHub (`gh`, logged in) is
needed for `app-bundle-with-release`, `release-asset-copy` and the release rule of `moved-aside-app`. `moved-aside-app`
needs macOS (`codesign` and `libproc`). It looks at the names of extended attributes, not at what they hold.
`unreleased-bundle` needs macOS (`osascript` and `libproc`); elsewhere its `not_installed` and `no_process` checks cannot be evaluated and the entry is
refused. A process started from a symlink inside the bundle that points outside it runs the
outside executable. It counts if its command line still names the bundle. The identity check reads the build's own stamps and
cannot prove a bundle's files were not edited after the build. The path-file and package-file exceptions read
file contents at preview and again in apply's checks; the removal itself compares the tree by
inode, size and mtime, so a rewrite that keeps the size and restores the mtime in between is not
seen.

`hub-model` needs network access to `huggingface.co` and a Python that can verify its certificate. A
python.org framework build with no CA file installed cannot; the refusal then names the interpreter
(`cannot verify the TLS certificate ... with the Python at <path>`). Homebrew's
`/opt/homebrew/bin/python3` can. A link to a shared file or into a model's folder from outside the hub's
`models--*`, `datasets--*` and `spaces--*` folders (for example an old `local_dir` download that linked into
the cache) is not scanned. A folder that
starts to link a shared file in the instant between the last scan and the unlink is not seen.
