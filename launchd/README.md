# Golems LaunchAgents

gui-path retired 2026-10-31; T3 providers use absolute binaryPath.

`install.sh` installs worktree cleanup, marketplace cleanup, the
[disk keeper](../scripts/fleet/README.md#disk-keeper) and the Drive OAuth guard.
`install.sh --status` changes nothing and exits 1 when one of the first three is missing, not
loaded, differs from what this checkout would install, or starts a file that is not there, and
when a retired job is still there. It shows each job's last log time and last exit status. It ignores the program path and app association, which the installer swaps. Design skill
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

The guarded hook installer owns worktree sweeper activation;
its existing host-admission policy still applies. `render-plist.sh` stays a pure
renderer (it asks the disk keeper for its interval), so rendering alone does not create wrappers or change installed jobs.
Do not install a raw rendered plist: use an installer above.

Before replacing the disk keeper, the installers check the installed release's
interval and require readable, nonempty `scripts/guarded-remove` and
`scripts/lib/worktree-gc-state.py` files. This check runs neither helper.

On the M1, a first disk keeper install uses the named wrapper because the host has no
signing identity. A matching signed app already on that host is still verified and reused.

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

Both installers and `--relocate` claim `<label>.plist.install-lock` in `~/Library/LaunchAgents`
before staging or moving a job. A competing install of that label exits before changing
its candidate or loaded job. The message gives the holder's PID and when it
took the lock. Retry after it finishes. If that process died, a new installer
can take over by renaming its unique owner marker. For an empty lock left by
an older installer, confirm no install or relocation is active before using `rmdir`.
Both entrypoints let a running finite job finish before replacing it. If it
is still running after 120 seconds, they exit with the job loaded and the
installed definition intact. An untimed ComfyUI server or stream watcher
can run indefinitely even when `KeepAlive` is false or absent. The installer
replaces those services without waiting for them to finish.

The batch, single-job and morning digest installers keep a uniquely named
`.prev.*` plist backup until bootstrap succeeds. They wait for the old label
to leave launchd before activating the new plist. On bootstrap failure they
restore the previous definition, reload it if it was loaded, return nonzero
and retain the backup for diagnosis. Wrappers are never
replaced, so the old executable remains available throughout rollback.

## Signed identity for an individual job

`build-job-app.mjs` builds a separate native app for any launchd label. Unlike
`named-program.mjs`, it stays alive while supervising the original program;
the builder compiles the absolute target path into each signed binary. The native
launcher never reads Info.plist to select a target, so editing that plist or
copying the binary beside another plist cannot redirect it. It forwards arguments
without a shell, inherits environment, cwd and stdio, relays TERM/INT/HUP to
its immediate child, and returns its exit code or re-raises its terminating signal.
It observes child exit with waitid(WNOWAIT), disables relay while the zombie
still pins the pid, then reaps it; this avoids relaying to a reused pid.
It does not manage the child's descendants or grant privacy permissions.

Arguments after argv[0] come from the LaunchAgent plist and remain user-editable.
Grant Full Disk Access, Accessibility or other privacy access only to an app
whose compiled target is a dedicated, non-writable script or loader, with its
containing directories protected against replacement. That loader must validate
its arguments; it must not turn them into arbitrary commands or paths. The
compiled path does not pin the target file's contents. NEVER grant privacy
access to an app targeting a bare interpreter (bash, sh, python, bun, node, etc.).
The builder refuses recognized interpreter names, including symlink targets,
unless `--allow-interpreter` is passed; the override prints the same warning.
A renamed copy of a shell cannot be detected by name. The dedicated, protected
loader and its argument validation are the privacy boundary; the name check is
only a guardrail. env, xargs and awk are also refused as command dispatchers.

Build on the M4 with Command Line Tools and the Developer ID Application identity:

```sh
node launchd/build-job-app.mjs --label com.example.worker --name 'Example Worker' \
  --program /absolute/path/to/original/program --out "$HOME/Library/Application Support/Golems/Jobs.noindex" \
  --sign 'Developer ID Application: Etan Heyman (PPN23G925Y)'
# Optional: --icon /absolute/path/to/icon.png (or .icns).
```

The builder emits `<Name>.app`, a universal arm64/x86_64 launcher, a bundled
icon (default: plain blue placeholder), LSUIElement=true and bundle id
`<label>.app`. It signs with hardened runtime and verifies `codesign --verify
--strict`. No entitlements are added. The builder compiles, signs and verifies
in a unique sibling `.job-build-*` directory, then renames the verified bundle
into place only if the destination is still absent. After a signing failure,
fix the cause and retry the same command. Normal exits clean up staging.
A hard kill can leave staging behind, but the next build uses a fresh directory.
The builder refuses existing apps, including partial bundles from older builds.
Inspect them before moving anything, or use a fresh `--out` directory for comparison.
If cleanup also fails, both errors are reported and the original build error
is preserved.
This helper never activates jobs.
An ad-hoc signature requires `--adhoc-for-test` instead of `--sign`; use it only
in a synthetic output directory, never for an installed job.

Copy the sealed app from the M4 to M1; keep the signing key on the M4. Preserve
the bundle bytes, verify the signature after transport, and ensure its fixed
program path exists on that host. Different absolute target paths require
separate signed builds. Signing is not notarization: this helper does not
notarize, staple, register with Launch Services or prove Gatekeeper acceptance.

When the program exists only on the other Mac (the M1 has no signing identity),
build on the M4 with `--for-host <host>`: a build-only mode that never registers,
adopts or loads anything. It takes the literal absolute path from that host's
plist (no `..`, no `//` or trailing slash; no symlink resolution and no check that
it exists here), requires a manifest job listed for that host under its manifest
name (not deferred, not installer-owned, not needing a protected loader), embeds
the path, signs as usual, and records the host in Info.plist as
`JobLauncherTargetHost` (sealed by the signature). A manifest `interpreter` job
needs `--allow-interpreter` whatever the file name, since the real target cannot
be resolved here; the no-privacy-grant rule above applies unchanged.

```sh
node launchd/build-job-app.mjs --for-host m1 --label com.example.worker --name 'Example Worker' \
  --program /literal/path/on/m1/program --out "$HOME/Library/Application Support/Golems/Jobs.noindex/.m1-staging" \
  --sign 'Developer ID Application: Etan Heyman (PPN23G925Y)'
```

On the target Mac, place the copied app at its manifest location and run
`adopt-job-app.mjs <label> --host <host>`. It reuses the app only when the
signature, bundle id, name and target host match and the embedded target equals
the plist's `ProgramArguments[0]` and is an existing executable file there; it
refuses otherwise before registering or changing anything, dry run included.

Lane adoption, after that job's app exists: replace `ProgramArguments[0]` with
`/absolute/path/Example Worker.app/Contents/MacOS/JobLauncher` and append
`"com.example.worker.app"` to `AssociatedBundleIdentifiers`, preserving existing
associations without duplicating this id.
Print the complete proposed plist with only those two fields changed:

```sh
node launchd/build-job-app.mjs --label com.example.worker --name 'Example Worker' \
  --program /absolute/path/to/original/program --out "$HOME/Library/Application Support/Golems/Jobs.noindex" \
  --plist-patch /absolute/path/to/rendered.plist
```

Patch mode requires no signing flag. It verifies the existing app and matching
target metadata (the runtime target is compiled into the binary); it never builds,
signs or writes a plist. It refuses mismatched labels/targets and `Program` or
`BundleProgram` overrides. All other plist values/types, remaining arguments,
environment, schedules, cwd and logs survive; XML formatting may change. The
job's owner reviews and installs the printed definition through its own guarded
installer. If adopting an env-loader wrapper, keep that loader as the fixed
target to retain its environment setup.

## Adopting an installed job

`adopt-job-app.mjs` does the whole adoption for ONE label on this host, using
`job-apps.json` (label, app name, owner, icon, hosts, which hosts are adopted,
and whether the job will ever need a privacy grant):

```sh
node launchd/adopt-job-app.mjs com.tokenlayer.usage --dry-run   # prints the plan, writes nothing
node launchd/adopt-job-app.mjs com.tokenlayer.usage             # build, register, patch, reload
node launchd/adopt-job-app.mjs com.tokenlayer.usage --rollback  # restore the newest backup
```

It reads `~/Library/LaunchAgents/<label>.plist`, builds `~/Library/Application
Support/Golems/Jobs.noindex/<Name>.app` (the manifest's `appsDir`) with the manifest's Developer ID identity (or reuses an existing
app whose signature, bundle id, name and compiled program all match), runs
`lsregister -f` on it, and saves a uniquely named backup under `~/Library/Application
Support/Golems Jobs/backups/`, outside LaunchAgents so launchd never loads a copy.
Only `ProgramArguments[0]` and `AssociatedBundleIdentifiers` change. Because a
plist can carry EnvironmentVariables, every file the tool writes (staged plist,
candidate, backup, lock) is created 0600, has its ACL removed with `chmod -N`
and checked empty before any byte is written, and then gets its final mode: the
installed plist keeps the mode bits it had, with no ACL. The backups directory
is set to 0700 and its ACL removed. Access is never wider than that, though an
original plist that had its own ACL comes back without it.

One cooperating run per label: an `O_EXCL` lock file in the backups directory
(`<label>.lock`); a held lock refuses the run before anything changes. A lock
left by a crashed run must be removed by hand. Writers that ignore the lock are
detected, not prevented: before the swap and before any restore the tool checks
that the installed file still holds the bytes it expects (the backed-up bytes,
then the bytes it published). If not, it leaves the newer file in place, reports
the conflict and the backup path, and exits nonzero; the job may then be left
unloaded. The check and the rename are separate steps, so a writer racing that
gap is not caught.

A loaded job is booted out, waited on until it leaves `launchctl list`, and
bootstrapped again. From bootout on it is one transaction: if the bootout wait,
the write or rename, the bootstrap or the follow-up listing fails, the tool
unloads whatever may be loaded (a failed listing counts as unknown, not as
loaded or gone), restores the previous bytes, bootstraps them if the job was
loaded before, and exits nonzero. Each recovery step runs even if an earlier one
failed, and every error is reported. Recovery cannot fix launchd itself: if
launchctl keeps failing, the previous bytes are back in place but the job's
loaded state is reported as unverified. A bootout that leaves the job listed
changes nothing and says so. A job that was not loaded stays unloaded. A label already adopted with
different bytes (an unsigned or edited app, a mismatched app, a missing
association) is refused, and so is an existing app built for another program.
Rollback keeps the replaced plist beside the backups and leaves the app installed.
Every job names a real icon; the validator refuses the builder's plain default
tile, which reads as "no icon". Icons come from the owner's app (VoiceBar, BrainBar),
read from its installed bundle at build time, or from `launchd/icons/<owner>.png`:
owner colour plus a monogram, generated by `node launchd/icons/make-icons.mjs`
(needs `rsvg-convert`) for owners without an app. Golems jobs use
`launchd/golems-mascot.png`, a 256 px square render of the README mascot. Its
source, `launchd/golems-mascot-square.svg`, crops the mascot to a square and pins
Menlo with `xml:space="preserve"` so the block art lines up. To regenerate it:
`rsvg-convert -w 256 -h 256 launchd/golems-mascot-square.svg -o launchd/golems-mascot.png`.

### Where the apps live, and moving them

The apps live in `~/Library/Application Support/Golems/Jobs.noindex/`. macOS 27
lists every app under an Applications folder in its Apps view, so they first sat
next to the real apps: "brain" picked a job app ahead of BrainBar. Spotlight also
indexes app bundles in `~/Library/Application Support`. A probe app there was found
by `mdfind 'kMDItemContentType == "com.apple.application-bundle"'`, while the same
app inside a `.noindex` folder was not, and neither showed in the Apps view (Dec
2026). The validator refuses an `appsDir` under `~/Applications` or outside a
`.noindex` folder. Launch Services registration (`lsregister -f`) still names the
Login Items row. Names read `<Purpose> (<Owner>)` and must differ in their first
14 characters, because narrow views cut "Golems Stream Guard" and "Golems Stream
Watcher" to the same "Golems Stream…".

`--relocate` moves an adopted job onto the manifest's `appsDir`, name and icon.
It builds the app there (or reuses one that matches), then re-points
`ProgramArguments[0]` inside the same backup, lock and recovery transaction as an
adoption, and reloads. Only after that succeeds does it unregister this job's apps
found in `formerAppsDirs` (or at `appsDir` under an older name) and move them to
`appsDir/retired/`. A former folder left empty is removed. If the reload fails, the
old plist is restored and the old app is never touched. Retirement refuses, before anything changes, any symlink on the way: a symlinked
`.app` entry, or a symlinked folder from `~` down. It also refuses any path that
resolves to the active app. It removes only a complete, signed bundle of this job,
directly inside an apps folder, and never follows a symlink. `--rollback` checks
the definition it restores before touching the plist. If the old app is missing,
or was left partial by a removal that failed midway, rollback extracts its archive
into a staging folder. It verifies the staged copy, moves any partial copy aside
to `retired/*.partial`, and puts the staged copy in place. The archive is
discarded only after that copy verifies. Without an archive it refuses and leaves
the working definition loaded. The `appsDir` checks apply to the normalized,
case-insensitive path in the manifest and again to the canonical path on the host,
so `..`, `~/applications` or a symlinked `Jobs.noindex` cannot get around them. For a job that
a golems installer owns, rerunning that installer builds the app at `appsDir`;
`--relocate` then only retires the old one. The M1 had no converted jobs at the
time of the move, so the new default covers it.

Rolling it out, one label at a time: run `--dry-run`, adopt, then check that job's
own health signal before starting the next. For a periodic job, look for exit 0
after one `launchctl kickstart` and a fresh output file. For a service, check that
its port answers on localhost again. Adopt a job that runs every minute in the gap
between runs, so the reload doesn't cut a run short. A job that is installed but
not loaded gets its plist adopted and stays unloaded. On the M4 every job without
an owner installer was adopted this way (Dec 2026), except the `needs-loader` ones
and the deferred `com.tokenlayer.ship`.

### Change the program an adopted job starts

The program is compiled into the signed launcher, so an owner's plist template
that names a new program does not reach an adopted job. `--reprogram` does it:

```sh
node launchd/adopt-job-app.mjs com.example.worker --reprogram /opt/homebrew/bin/bun --dry-run
node launchd/adopt-job-app.mjs com.example.worker --reprogram /opt/homebrew/bin/bun
```

It works only on a job whose plist already starts its own verified app. The path
must be absolute and name an existing executable file outside the jobs app
folders. A symlink is fine and is recorded as given. The dry run prints the old
program, the new program and whether the job would restart. The same program again
changes nothing.

The new app is built, signed and checked in a staging folder beside the old one.
Then the apps are exchanged in the same transaction as an adoption: a loaded job is
reloaded, an unloaded one stays unloaded, and a failure puts the old app and the
old loaded state back and says so. The launcher path does not change, so the plist
is never rewritten. Two failures leave the job stopped, with that in the message:

- Another writer changed the plist after the run first read it and before the job
  was started again. The old app comes back and the newer plist stays. (If the
  edit is seen before the job is stopped, nothing changes at all.)
- The old app could not be put back. The job is not started with an app that was
  just rejected. The message names where the old app is and the `--rollback`
  command that restores it.

The old app and the plist are saved first in the backups folder, as
`<label>.<stamp>.reprogram.app.zip` and `<label>.<stamp>.reprogram.<state>.plist`.
The state is `pending` until the exchange settles, then `backup` if it succeeded,
or `failed` if the old app came back. `--rollback` never chooses a `failed` pair,
nor a `writing` one, which a crash during the save can leave (delete it by hand).

`--rollback` afterwards restores the app saved by the newest reprogram. It prints
both programs, and refuses if the archive is missing. The old program must pass the
same rules as a new one: an existing executable file, outside the jobs app folders,
and not this job's own launcher. Both directions check the program again after the
exchange, just before the job is started or left unloaded. If it fails, the exchange
is undone.
The replaced app, if there was one, is archived beside the replaced plist.
Rollback keeps the load state it finds, says which it is, and prints the
`launchctl bootstrap` command if the job is not loaded.

If the Mac dies during the exchange, the app can be missing and the job stopped.
Remove the stale lock by hand and run `--rollback`: it finds the `pending` pair,
says the reprogram did not finish, restores it and removes the pair. Start the job
with the printed command, then remove the leftover `.reprogram-*` folder in the
apps folder. The same applies after the "could not be put back" failure, which
leaves no lock.

### Retire a job's launcher app

VoiceBar supervises its speech daemon on port 8880, so
`com.golems.tts-daemon` has been removed from the job-apps manifest. After
unloading the job, preview the retirement from the checkout on that Mac:

```bash
node launchd/adopt-job-app.mjs com.golems.tts-daemon \
  --retire 'Speech Daemon (VoiceLayer).app' --dry-run
```

Run the same command without `--dry-run` to archive the bundle to
`appsDir/retired/` as a ZIP, unregister it, and remove the installed copy.
Pass the exact app basename in `appsDir`. The tool requires a complete,
signed JobLauncher bundle with the label's bundle ID. It leaves the plist
and backups in place and works when the plist is already gone. Repeating
the command after the bundle is gone reports that it is already absent.

Retirement checks launchd's reported jobs across domains before archiving and
again before removing the bundle. A loaded label, a reported reference to the
bundle, or an unreadable inventory stops retirement. Keep installers and
manual launchd changes paused during this operation. The inventory is a
snapshot and launchd does not lock out concurrent changes.

### Jobs an installer renders

`owner_installer` in the manifest names the installer that renders a job's plist.
A hand patch of such a job would be reverted by that installer's next run, so:

- `"golems <installer>"`: the golems installer emits the app itself. `install-job.sh`
  and `install.sh` call `job-app-program.mjs` instead of `named-program.mjs` on the
  rendered candidate. For a manifest job listed for this host, it builds or reuses
  the signed app with the original program (never the sh wrapper) as its fixed
  target, then patches `ProgramArguments[0]` and `AssociatedBundleIdentifiers`.
  Every other job keeps its named wrapper. `adopt-job-app.mjs` refuses these jobs,
  except `--rollback`. An installer run with a HOME other than the account's keeps
  the wrapper, so the installer tests never sign. That wrapper route runs no
  macOS-only command (the Label is read from the XML), so the installer lifecycle
  suite runs on Linux; `scripts/tests/lib/no-native-plist.mjs` makes those commands
  fail in that suite on every OS to keep it so. On the M4 (Dec 2026) Golems Stream
  Watcher, Golems Stream Guard and Golems Worktree Cleanup were converted this way,
  from a worktree with `GOLEMS_ROOT=$HOME/Gits/golems` so the rendered paths match
  the root checkout's. Design Skill Updates (`install-design-skill-updates.mjs`) and
  the Drive OAuth Guard (`scripts/install-google-drive-oauth-guard.mjs`) have their
  own installers. They hand the raw rendered plist to `job-app-program.mjs` the same
  way, so `NODE_BIN` is the app's fixed target. Both were converted on the M4 this
  way (Dec 2026).
- Any other owner (brainlayer, cmuxlayer, jobRadarCoach, voicelayer): the job stays
  `deferred` until that repo's installer emits the launcher itself. A wired
  installer is recorded with `installer_emits_app: true` and invokes
  `node "$GOLEMS_ROOT/launchd/job-app-program.mjs" CANDIDATE.plist --owner REPO`.
  The owner must match both `owner` and the prefix of `owner_installer`. The
  validator accepts the explicit opt-in; unmarked external installers still
  require deferral. Wrong or different-case owners, deferred jobs, jobs marked
  `needs-loader`, synthetic HOME and unavailable
  host apps fail without changing the candidate. External installers retain
  their original plist and print one warning if Golems is missing, old or fails.
  Hand adoption (including `--relocate`) is refused for external installer jobs;
  use their owner installer. Rollback remains available. Keep `adopted` empty
  for newly enabled jobs until installation is verified. VoiceLayer's F5 Key
  Remap uses `/usr/bin/hidutil` to read and set `UserKeyMapping`. Its `osascript`
  and Node paths only parse and merge JSON. The job needs no Automation grant.
  VoiceLayer Recordings Backup stays deferred until it has a protected loader
  for iCloud Drive. The owner route refuses `needs-loader` jobs even with an
  installer opt-in.

A job with `"deferred": "<reason>"` in the manifest is refused, even with
`--dry-run`, until the reason is resolved and the field removed; `--rollback`
still works. `com.tokenlayer.ship` is deferred: after the 29 Nov reboot it
re-shipped duplicate rows, so it is not reloaded until a restart is shown not to
re-ship.

A job marked `"interpreter": true` runs a bare runtime, so its app is built with
`--allow-interpreter`: fine for the name and icon, and never for a privacy
grant. `"interpreter": false` jobs target a script or binary, which is still no
protected loader. Jobs marked `needs-loader` reach a protected surface (iCloud Drive,
Apple Events) and must first get a dedicated, protected loader as their target.

System Settings caches background items: after a rollback the pane can keep
showing the app's name until macOS refreshes it, so check `launchctl list` and the
plist itself, not the pane, for the rolled-back state.

Proof: `node --test launchd/adopt-job-app.test.mjs` runs adopt, dry run,
idempotence, rollback, re-adopt and the refusals against a synthetic HOME with a
fake `launchctl` and `lsregister`, plus fault cases in both adopt and rollback
mode: write failure, hidden or failing listings after bootout and after
bootstrap, a double failure, newer plists written mid-run, inheritable ACLs, a
held lock and a 0600 plist. `ADOPT_TEST_MODES=adopt|rollback` runs one mode's legs.

Proof: `node --test launchd/job-app-program.test.mjs` runs the installer step
against a synthetic HOME with ad-hoc signing: the patch, app reuse on reinstall,
the wrapper fallbacks, the synthetic-HOME refusal and the ownership refusals.

Proof: `node --test launchd/build-job-app.test.mjs` builds an ad-hoc app under
`docs.local/item17/`, exercises the actual native binary and checks sealing,
arguments, env/cwd/stdin/stdout, exit status, signals and print-only patching.
The suite removes its generated apps and scratch after each run. CI runs the
refusal tests on Linux; native proof skips with a named reason off macOS or
without CLT clang.
The tests do not touch real LaunchAgents, installed apps or signing identities.
The M4 rollout (Dec 2026) showed named rows in Login Items and showed that each
adopted job kept running under launchd. Still **UNPROVEN**: attribution of
spawned interpreters, TCC consent, persistence across updates, and anything on
the M1.

## Actions minutes (M4 only)

`launchd/install-job.sh com.golems.actions-minutes` installs the daily 09:10 meter
from the merged root checkout. Host admission refuses the M1; never install a second
copy there. The lead owns post-merge installation and verifies the dashboard freshness.
See [private-repo-ci](../standards/private-repo-ci.md) for local config and UNKNOWN states.
