# Remove a directory you were told to remove

git-guardian denies `rm -r` outside the few cleanups it can prove safe, and moving a folder
to the Trash or deleting it from an interpreter one-liner is a workaround. When a ruling says a directory
goes, `scripts/guarded-remove` is the one sanctioned route. It removes exact, listed
directories under `$HOME` after checks, and logs every verdict.

```sh
scripts/guarded-remove --manifest rollback.json                    # preview, prints an id
scripts/guarded-remove --manifest rollback.json --apply --preview <id>
```

Exit 0: every entry ELIGIBLE (preview) or REMOVED (apply). Exit 1: at least one entry
refused or failed. Exit 2: the manifest or the preview itself was refused; nothing was removed.

## Manifest

A JSON list. Each entry names one directory:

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
slash. An entry that is a duplicate of, or nests inside, another entry is refused, so a
parent folder can never sweep the entries below it.

## Kinds (closed list)

| Kind | Eligible when |
|---|---|
| `app-bundle-with-release` | The path ends in `.app`; `Contents/Info.plist` has the entry's `CFBundleIdentifier` and `CFBundleShortVersionString`; the tag is the version or `v` + version; the GitHub release is published (not a draft) and has exactly one asset with that name and a `sha256:` digest; the downloaded asset matches the digest; and the bundle on disk equals the `.app` inside the zip: the same paths, file types, symlink targets, file contents (sha256) and executable bits. |
| `build-output` | The directory name is in `scripts/lib/trim-build-output-names.txt` (the `trim-builds` list). For build output inside a worktree, prefer `scripts/trim-builds`, which also proves it is Git-ignored. |
| `cache` | The path, relative to `$HOME`, is on the closed list in the script: `.cache/pip`, `.cache/uv`, `Library/Caches/pip`, `Library/Caches/uv`, `.npm/_cacache`, `.bun/install/cache`, `Library/Caches/Homebrew`, `Library/Caches/org.swift.swiftpm`, `Library/Developer/Xcode/DerivedData`. |

Anything else is refused. The release rule reads the zip without extracting it. `ditto`
packs extended attributes as AppleDouble members (`._name` beside `name`); those become
attributes on extraction, not files, so a `._name` member is ignored only when `name` is
also in the zip. Extended attributes are not compared on either side.

## Refusals (the whole entry; nothing removed)

- The path, or any directory on the way to it, is a symlink; the path is missing or not a directory.
- Outside `$HOME`; `$HOME` itself or a top-level home directory; inside a protected root
  (`~/.claude`, `~/.codex`, `~/.t3`, `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.config`, `~/.golems`,
  `~/.gemini`, `~/.docker`, `~/.kube`, keyrings, `Library/Keychains`, Mail, Messages, iCloud
  and CloudStorage folders, Group Containers, MobileSync).
- A Git repository root, or any `.git` inside; a mount point, or a mount inside; a special file inside (FIFO, socket, device).
- A process has a file open under the path (`lsof -nP +D`); an lsof warning, error or timeout also refuses.
- Any name inside (and the entry's own name) matching a deny list, compared case-insensitively:
  - database: `*.sqlite*`, `*.db`, `*.db-*`, `*-wal`, `*-shm`, `*-journal`, `*.realm`, `*.duckdb`, `*.lmdb`
  - model: `*.gguf`, `*.ggml`, `*.safetensors`, `*.onnx`, `*.mlmodel*`, `*.mlpackage`, `*.pt`, `*.pth`,
    `*.ckpt`, `*.h5`, `*.tflite`; `*.bin` under a `models`/`model`/`huggingface`/`hub`/`weights`
    directory or over 100 MiB
  - backup: `*backup*`, `*.bak`, `Backups.backupdb`, `*.backupbundle`, `*.sparsebundle`,
    `.com.apple.timemachine*`, `*.inProgress`, `.timemachine`
  - session history: `*.jsonl` under a `sessions` or `projects` directory
  - secret: `.env*`, `*secret*`, `*token*`, `*credential*`, `*password*`, `*.pem`, `*.key`, `id_*`,
    `*.p12`, `*.pfx`, `*.keychain*`, `*.kdbx`, `.netrc`, `.npmrc`, `.pypirc`, `auth.json`

The deny lists apply to `build-output` and `cache` entries in full; a `node_modules` tree with
a file such as `token.js` is refused. For `app-bundle-with-release` the content lists are
replaced by the exact release comparison: a VoiceBar bundle ships `silero_vad.onnx` and
`node_modules` files named `*token*`, and every one of those bytes is in the public release
asset, so removing the copy loses nothing that cannot be downloaded again. One extra,
missing or changed file refuses the bundle. The structural refusals above still apply to it.

## Preview, then apply

Preview evaluates every entry and prints `verdict, bytes, kind, path, why`. It writes
`~/.golems/guarded-remove/previews/<id>.json`, binding the sha256 of the exact manifest bytes,
the host, and for each eligible entry a digest of its tree identity (every entry's inode,
mtime, size and mode). The id is a hash of that record.

`--apply --preview <id>` refuses unless the preview exists on this host, is under 24 hours old,
and the manifest bytes are unchanged. It then reruns every check (including the release
download and comparison). If any entry that was eligible at preview is no longer eligible or
its tree identity moved, nothing is removed. Entries refused at preview are skipped. Right
before each deletion the path, bundle identity, tree identity and lsof checks run again.

Deletion is `shutil.rmtree` with the platform's symlink-safe implementation (the tool refuses
to run without it), stopping at the first error. It never calls `rm`, `trash` or `mv`, and
never uses the Trash. A failure stops the run; later entries are not touched. Bytes are
allocated blocks counted once per inode, as `trim-builds` counts them; APFS clones and
snapshots mean the volume may gain less.

## Receipts

`~/.golems/guarded-remove/receipts.jsonl` (directory 700, file 600, append-only, outside every
repository: the tool refuses if the directory is inside a Git work tree). One JSON row per
entry per run, previews and refusals included: time, host, caller (`T3CODE_THREAD_ID` when
set, the user and parent pid), mode, preview id, path, kind, reason, authority, bytes,
verdict and why. A refused manifest or preview is logged as a row with no path.

## Limits

These checks are not filesystem fencing: a process that starts writing after the last check
can race the deletion. Run it after producers have stopped (quit the app first). Network
access to GitHub (`gh`, logged in) is needed for the release kind.
