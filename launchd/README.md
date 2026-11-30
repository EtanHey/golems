# Golems LaunchAgents

gui-path retired 2026-10-31; T3 providers use absolute binaryPath.

`install.sh` installs worktree cleanup and the Drive OAuth guard. Design skill
updates and the morning digest have dedicated installers. To install an adopted
stream watcher/guard, ComfyUI, or the ratchet relay explicitly, run from the
persistent root checkout (`~/Gits/golems`), never a scratch worktree. The stream
watcher wrapper pins that checkout path; a later install from a different
checkout is refused as differing bytes.

```sh
cd "$HOME/Gits/golems"
launchd/install-job.sh com.golems.stream-watcher
# Render, create/verify the named executable, and lint without activation:
launchd/install-job.sh com.golems.stream-watcher --skip-launchctl
```

The guarded hook installer owns fleet disk guard and worktree sweeper activation;
its existing host-admission policy still applies. `render-plist.sh` stays a pure
renderer, so rendering alone does not create wrappers or change installed jobs.
Do not install a raw rendered plist: use an installer above.

## Naming a job in Login Items

macOS derives a script job's Login Items name from its executable filename.
Use `named-program.mjs` after rendering and before replacing or loading a plist.
It changes only `ProgramArguments[0]`, leaving the remaining plist bytes intact.
The owned mode-0755 file under `~/.local/lib/golems/` looks like:

```sh
#!/bin/sh
set -eu
exec '/absolute/path/to/the/original/interpreter' "$@"
```

1. Name the wrapper for humans: `Golems <Plain Purpose>` (see `jobNames`).
2. `exec` the exact original program and forward `"$@"`; keep the original plist
   arguments, label, schedule, environment and log paths. Shell-quote the program
   and XML-escape the wrapper path, including paths with spaces and apostrophes.
3. Never overwrite differing wrapper bytes. Reinstallation accepts only an
   owned regular file with identical bytes and mode 0755. Symlinked wrappers or
   directories and group/world-writable directories are refused. An intentional
   interpreter-path change needs explicit operator reconciliation first.

Wrappers stay on uninstall so an uninstall never deletes a modified executable.
TTS belongs to VoiceLayer and has no installer here. Ecosystem health and storage
cleanup have no tracked golems plist/installer and are outside this installation.

`install-job.sh` keeps a uniquely named `.prev.*` plist backup until bootstrap
succeeds. It waits for the old label to leave launchd before activating the new
plist. On bootstrap failure it restores and reloads the previous definition,
returns nonzero, and retains the backup for diagnosis. Wrappers are never
replaced, so the old executable remains available throughout rollback.

## Signed identity for an individual job

`build-job-app.mjs` builds a separate native app for any launchd label. Unlike
`named-program.mjs`, it stays alive while supervising the original program;
its fixed absolute target is in the signed Info.plist. It forwards arguments
without a shell, inherits environment, cwd and stdio, relays TERM/INT/HUP to
its immediate child, and returns its exit code (128 + signal for signal death).
It does not manage the child's descendants or grant privacy permissions.

Build on the M4 with Command Line Tools and the Developer ID Application identity:

```sh
node launchd/build-job-app.mjs --label com.example.worker --name 'Example Worker' \
  --program /absolute/path/to/original/program --out "$HOME/Applications/Golems Jobs" \
  --sign 'Developer ID Application: Etan Heyman (PPN23G925Y)'
# Optional: --icon /absolute/path/to/icon.png (or .icns).
```

The builder emits `<Name>.app`, a universal arm64/x86_64 launcher, a bundled
icon (default: plain blue placeholder), LSUIElement=true and bundle id
`<label>.app`. It signs with hardened runtime and verifies `codesign --verify
--strict`. No entitlements are added. Existing apps are refused, including
partial failed builds; choose a fresh output directory to rebuild and review
before replacing an installed artifact. Compiler scratch is kept next to the
bundle in `.job-build-<pid>` for diagnosis. This helper never activates jobs.
An ad-hoc signature requires `--adhoc-for-test` instead of `--sign`; use it only
in a synthetic output directory, never for an installed job.

Copy the sealed app from the M4 to M1; keep the signing key on the M4. Preserve
the bundle bytes, verify the signature after transport, and ensure its fixed
program path exists on that host. Different absolute interpreter paths require
separate signed builds. Signing is not notarization: this helper does not
notarize, staple, register with Launch Services or prove Gatekeeper acceptance.

Lane adoption, after that job's app exists: replace `ProgramArguments[0]` with
`/absolute/path/Example Worker.app/Contents/MacOS/JobLauncher` and set
`AssociatedBundleIdentifiers` to `["com.example.worker.app"]`.
Print the complete proposed plist with only those two fields changed:

```sh
node launchd/build-job-app.mjs --label com.example.worker --name 'Example Worker' \
  --program /absolute/path/to/original/program --out "$HOME/Applications/Golems Jobs" \
  --sign 'Developer ID Application: Etan Heyman (PPN23G925Y)' \
  --plist-patch /absolute/path/to/rendered.plist
```

Patch mode verifies the existing app and matching sealed target; it never builds,
signs or writes a plist. It refuses mismatched labels/targets and `Program` or
`BundleProgram` overrides. All other plist values/types, remaining arguments,
environment, schedules, cwd and logs survive; XML formatting may change. The
job's owner reviews and installs the printed definition through its own guarded
installer. If adopting an env-loader wrapper, keep that loader as the fixed
target to retain its environment setup.

Proof: `node --test launchd/build-job-app.test.mjs` builds an ad-hoc app under
`docs.local/item17/`, exercises the actual native binary and checks sealing,
arguments, env/cwd/stdin/stdout, exit status, signals and print-only patching.
Native proof skips with a named reason off macOS or without CLT clang.
The tests do not touch real LaunchAgents, installed apps or signing identities.
System Settings rendering and attribution of spawned interpreters remain
**UNPROVEN**, as do TCC consent, update persistence and installed launchd
behavior on either Mac. A separate authorized rollout must test those surfaces.
