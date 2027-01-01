import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, existsSync, linkSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, readlinkSync, renameSync, rmdirSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const cli = path.join(here, 'adopt-job-app.mjs');
const manifestFile = path.join(here, 'job-apps.json');

test('checked-in manifest: 28 active jobs, installer-owned jobs await owner reinstall, no private paths', async () => {
  const { validateManifest } = await import('./adopt-job-app.mjs');
  const text = readFileSync(manifestFile, 'utf8');
  const manifest = validateManifest(JSON.parse(text));
  assert.ok(!manifest.jobs.some(job => job.label === 'com.golems.tts-daemon'), 'VoiceBar owns the speech daemon');
  assert.equal(manifest.jobs.length, 28);
  // The original M4 jobs are adopted. The two cleaning jobs still await installation on both Macs.
  const loader = manifest.jobs.filter(j => j.privacy === 'needs-loader');
  assert.deepEqual(loader.filter(j => j.adopted.length).map(j => j.label), [], 'needs-loader jobs wait for their protected loader');
  // Owner jobs await reinstall; VoiceLayer recordings backup needs a protected loader.
  assert.deepEqual(manifest.jobs.filter(j => j.deferred).map(j => j.label), [
    'com.cmuxlayer.resource-guard', 'com.tokenlayer.ship',
    'com.voicelayer.recordings-backup',
  ]);
  const external = manifest.jobs.filter(j => j.installer_emits_app);
  assert.deepEqual(external.map(j => j.label), [
    'com.brainlayer.daemon', 'com.brainlayer.maintenance', 'com.jobradarcoach.local-analysis',
    'com.voicelayer.f5-to-f18-hidutil',
  ]);
  for (const job of external) assert.deepEqual(job.adopted, [], `${job.label} still awaits owner reinstall`);
  assert.equal(manifest.jobs.find(j => j.label === 'com.voicelayer.f5-to-f18-hidutil').owner_installer, 'voicelayer scripts/install-voicebar-f5-hidutil.sh');
  assert.deepEqual(manifest.jobs.filter(j => j.owner_installer?.startsWith('golems ') && !j.deferred).map(j => j.label),
    ['com.golems.design-skill-updates', 'com.golems.disk-keeper', 'com.golems.google-drive-oauth-guard', 'com.golems.marketplace-gc', 'com.golems.stalker-live-guard', 'com.golems.stream-watcher', 'com.golems.worktree-gc'], 'golems installers emit these apps');
  // Relocation (Dec 2026): out of the Apps view and Spotlight, a real icon each, names that differ early.
  assert.equal(manifest.appsDir, '~/Library/Application Support/Golems/Jobs.noindex');
  assert.deepEqual(manifest.formerAppsDirs, ['~/Applications/Golems Jobs']);
  assert.ok(manifest.jobs.every(j => j.icon !== 'default'));
  assert.ok(manifest.jobs.every(j => /^\S.* \([A-Za-z]+\)$/.test(j.name)), 'names read "<Purpose> (<Owner>)"');
  const rest = manifest.jobs.filter(j => j.privacy !== 'needs-loader' && !j.deferred && !j.installer_emits_app);
  const waiting = rest.filter(j => ['com.golems.disk-keeper', 'com.golems.marketplace-gc'].includes(j.label));
  assert.equal(waiting.length, 2);
  for (const job of waiting) {
    assert.deepEqual(job.hosts, ['m4', 'm1'], job.label);
    assert.deepEqual(job.adopted, [], `${job.label} still awaits installation`);
  }
  for (const job of rest.filter(j => !waiting.includes(j)))assert.deepEqual(job.adopted, ['m4'], job.label);
  assert.doesNotMatch(text, /\/Users\/|\/home\//);
  for (const job of loader) assert.ok(job.note, `${job.label} says why`);
});

test('validator: apps outside ~/Applications in a .noindex folder, a real icon each, names that differ in 14 characters', async () => {
  const { validateManifest } = await import('./adopt-job-app.mjs');
  const base = JSON.parse(readFileSync(manifestFile, 'utf8'));
  const variant = change => { const m = structuredClone(base); change(m); return () => validateManifest(m); };
  assert.doesNotThrow(variant(() => {}));
  assert.throws(variant(m => { m.appsDir = '~/Applications/Golems Jobs'; }), /must not be inside ~\/Applications/);
  assert.throws(variant(m => { m.appsDir = '~/Library/Application Support/Golems/Jobs'; }), /\.noindex folder/);
  assert.throws(variant(m => { m.formerAppsDirs = [m.appsDir]; }), /formerAppsDirs/);
  assert.throws(variant(m => { m.jobs[3].icon = 'default'; }), /needs a real icon/);
  assert.throws(variant(m => { m.jobs.find(j => j.label === 'com.golems.stream-watcher').name = 'Stream Guard (Golems) 2'; }), /first 14 characters: "Stream Guard \(Golems\)"/);
  assert.throws(variant(m => { m.jobs[0].name = 'golems stream guard'; m.jobs[1].name = 'Golems Stream Watcher'; }), /first 14 characters/, 'case-insensitive');
  // Codex r1 of #1441: judge the effective path, not the spelling.
  assert.throws(variant(m => { m.appsDir = '~/Library/../Applications/Jobs.noindex'; }), /must not be inside ~\/Applications/, 'normalized');
  assert.throws(variant(m => { m.appsDir = '~/Library/Gone.noindex/../Indexed'; }), /\.noindex folder/, 'a discarded .noindex component does not count');
  assert.throws(variant(m => { m.appsDir = '~/applications/Jobs.noindex'; }), /must not be inside ~\/Applications/, 'case-insensitive like APFS');
  assert.throws(variant(m => { m.appsDir = '~/../elsewhere/Jobs.noindex'; }), /stay inside ~/);
  assert.throws(variant(m => { m.appsDir = '/opt/Jobs.noindex'; }), /~-relative/, 'absolute control');
  assert.doesNotThrow(variant(m => { m.appsDir = '~/Library/Application Support/Golems/Jobs.noindex/'; }), 'trailing-slash control');
  // P3: a defined icons.default does not re-enable the builder's plain tile.
  assert.throws(variant(m => { m.icons.default = { repo: 'launchd/job-icon.png' }; m.jobs[3].icon = 'default'; }), /needs a real icon/);
});

test('checked-in manifest: repo icons are square PNG/ICNS files that exist', () => {
  const manifest = JSON.parse(readFileSync(manifestFile, 'utf8'));
  for (const [name, icon] of Object.entries(manifest.icons).filter(([, i]) => i.repo)) {
    const file = path.resolve(here, '..', icon.repo);
    assert.match(file, /\.(png|icns)$/i, `${name}: the adopt tool refuses anything but PNG/ICNS`);
    const png = readFileSync(file);
    if (/\.png$/i.test(file)) {
      assert.equal(png.toString('ascii', 1, 4), 'PNG', `${name}: real PNG bytes`);
      assert.equal(png.readUInt32BE(16), png.readUInt32BE(20), `${name}: square (the builder scales to 128x128)`);
    }
  }
});

const nativeReason = process.platform !== 'darwin' ? 'macOS plutil/codesign required'
  : spawnSync('/usr/bin/xcrun', ['--find', 'clang']).status !== 0 ? 'Command Line Tools clang missing' : false;

const scratch = path.resolve(here, '../docs.local/job-apps-test');
let root;
function cleanup(dir) {
  for (const name of readdirSync(dir)) {
    const file = path.join(dir, name);
    if (lstatSync(file).isDirectory()) cleanup(file); else unlinkSync(file);
  }
  rmdirSync(dir);
}
after(() => { if (root) cleanup(root); });

const LABEL = 'com.example.adopt';
function setup() {
  mkdirSync(scratch, { recursive: true });
  root ??= mkdtempSync(path.join(scratch, 'proof-'));
  const home = mkdtempSync(path.join(root, 'home-'));
  const agents = path.join(home, 'Library/LaunchAgents'); mkdirSync(agents, { recursive: true });
  const bin = path.join(home, 'bin'); mkdirSync(bin);
  const program = path.join(bin, 'job program'); writeFileSync(program, '#!/bin/sh\nexit 0\n', { mode: 0o755 });
  const other = path.join(bin, 'other'); writeFileSync(other, '#!/bin/sh\nexit 0\n', { mode: 0o755 });
  // Fake launchctl: a state file of loaded labels plus a call log. Deterministic faults:
  //   FAKE_FAIL_LAUNCHER     bootstrap exits 5 for a plist containing JobLauncher
  //   FAKE_LOCK_AGENTS       bootout makes LaunchAgents read-only, so the next write fails
  //   FAKE_HIDE_MATCH=s      bootstrap of a plist containing s exits 0 but never lists the label
  //   FAKE_LIST_FAIL_MATCH=s bootstrap of a plist containing s makes the next list exit 1
  //   FAKE_LIST_FAIL_AFTER_BOOTOUT  bootout succeeds, then the next list exits 1 (state unknown)
  //   FAKE_STICKY_MATCH=s    bootstrap of a plist containing s exits 5 and every later list exits 1
  //   FAKE_REWRITE_MATCH=s + FAKE_REWRITE_FROM=f  bootstrap of a plist containing s: another
  //                          installer copies f over it, then bootstrap exits 5
  //   FAKE_REWRITE_ON_BOOTOUT=f  bootout: another installer copies f over the installed plist
  //   FAKE_FAIL_APP=s        bootstrap exits 5 while the installed app's Info.plist contains s; with
  //                          FAKE_REWRITE_FROM=f another installer first copies f over the plist
  //   FAKE_LSREGISTER_FAIL_APP=s  lsregister exits 1 while the installed app's Info.plist contains s; with
  //                          FAKE_LOCK_APPS the apps folder is read-only first, so no app can be renamed back;
  //                          with FAKE_LIST_STICKY every later list exits 1 (state unknown)
  //   FAKE_REWRITE_ON_REGISTER=f  lsregister: another installer copies f over the installed plist
  const state = path.join(home, 'loaded'); writeFileSync(state, `${LABEL}\n`);
  const calls = path.join(home, 'calls');
  const listFail = path.join(home, 'list-fail-once');
  const sticky = path.join(home, 'list-fail-sticky');
  const appInfo = path.join(home, 'Library/Application Support/Golems/Jobs.noindex/Example Adopt.app/Contents/Info.plist');
  const launchctl = path.join(bin, 'launchctl');
  writeFileSync(launchctl, `#!/bin/bash
echo "$*" >> '${calls}'
case "$1" in
  dumpstate) if [ -n "$FAKE_DUMPSTATE_AFTER_ARCHIVE" ] && [ -d '${home}/Library/Application Support/Golems/Jobs.noindex/retired' ]; then
      cat "$FAKE_DUMPSTATE_AFTER_ARCHIVE"
    else
      [ -n "$FAKE_DUMPSTATE" ] && cat "$FAKE_DUMPSTATE"
    fi ;;
  list) if [ -e '${sticky}' ]; then exit 1; fi
    if [ -e '${listFail}' ]; then rm '${listFail}'; exit 1; fi
    printf 'PID\\tStatus\\tLabel\\n'; while read -r l; do [ -z "$l" ] || printf -- '-\\t0\\t%s\\n' "$l"; done < '${state}' ;;
  bootout) l="\${2##*/}"; grep -vxF "$l" '${state}' > '${state}.n' || true; mv '${state}.n' '${state}'
    if [ -n "$FAKE_SWAP_APP" ]; then
      mv "$FAKE_SWAP_APP" '${home}/aside' && mv '${home}/arrival' "$FAKE_SWAP_APP" || exit 1
    fi
    if [ -n "$FAKE_LOCK_AGENTS" ]; then chmod 555 '${agents}'; fi
    if [ -n "$FAKE_LIST_FAIL_AFTER_BOOTOUT" ]; then : > '${listFail}'; fi
    if [ -n "$FAKE_REWRITE_ON_BOOTOUT" ]; then cp "$FAKE_REWRITE_ON_BOOTOUT" '${agents}/${LABEL}.plist'; fi ;;
  bootstrap) if [ -n "$FAKE_FAIL_APP" ] && grep -qF "$FAKE_FAIL_APP" '${appInfo}'; then
      [ -z "$FAKE_REWRITE_FROM" ] || cp "$FAKE_REWRITE_FROM" "$3"; exit 5; fi
    if [ -n "$FAKE_FAIL_LAUNCHER" ] && grep -q JobLauncher "$3"; then exit 5; fi
    if [ -n "$FAKE_HIDE_MATCH" ] && grep -qF "$FAKE_HIDE_MATCH" "$3"; then exit 0; fi
    if [ -n "$FAKE_STICKY_MATCH" ] && grep -qF "$FAKE_STICKY_MATCH" "$3"; then : > '${sticky}'; exit 5; fi
    if [ -n "$FAKE_REWRITE_MATCH" ] && grep -qF "$FAKE_REWRITE_MATCH" "$3"; then cp "$FAKE_REWRITE_FROM" "$3"; exit 5; fi
    if [ -n "$FAKE_LIST_FAIL_MATCH" ] && grep -qF "$FAKE_LIST_FAIL_MATCH" "$3"; then : > '${listFail}'; fi
    /usr/bin/plutil -extract Label raw -o - "$3" >> '${state}'; echo >> '${state}' ;;
esac
`, { mode: 0o755 });
  const lsregister = path.join(bin, 'lsregister');
  writeFileSync(lsregister, `#!/bin/sh
echo "lsregister $*" >> '${calls}'
if [ "$FAKE_INTERRUPT" = 1 ]; then kill -INT "$PPID"; exit 130; fi
[ -z "$FAKE_REWRITE_ON_REGISTER" ] || cp "$FAKE_REWRITE_ON_REGISTER" '${agents}/${LABEL}.plist'
if [ "$1" = -u ] && [ -n "$FAKE_REWRITE_ON_UNREGISTER" ]; then cp "$FAKE_REWRITE_ON_UNREGISTER" '${agents}/${LABEL}.plist'; fi
if [ "$1" = -u ] && [ -n "$FAKE_REPLACE_DIR" ]; then
  mv "$FAKE_REPLACE_DIR" "$HOME/original" && ln -s "$HOME/other-folder" "$FAKE_REPLACE_DIR"
fi
if [ -n "$FAKE_LSREGISTER_FAIL_APP" ] && grep -qF "$FAKE_LSREGISTER_FAIL_APP" '${appInfo}'; then
  [ -z "$FAKE_LOCK_APPS" ] || chmod 555 '${path.dirname(path.dirname(path.dirname(appInfo)))}'
  [ -z "$FAKE_LIST_STICKY" ] || : > '${sticky}'
  exit 1
fi
`, { mode: 0o755 });
  const manifest = path.join(home, 'job-apps.json');
  writeFileSync(manifest, JSON.stringify({
    schema: 1, appsDir: '~/Library/Application Support/Golems/Jobs.noindex', formerAppsDirs: ['~/Applications/Golems Jobs'],
    backupsDir: '~/Library/Application Support/Golems Jobs/backups',
    signingIdentity: 'unused', hosts: { test: { localHostName: 'none' } }, icons: { golems: { repo: 'launchd/golems-mascot.png' } },
    jobs: [{ label: LABEL, name: 'Example Adopt', owner: 'golems', icon: 'golems', hosts: ['test'], adopted: [], interpreter: false, privacy: 'none-found' }],
  }));
  const plist = path.join(agents, `${LABEL}.plist`);
  const original = { Label: LABEL, ProgramArguments: [program, 'a & b'], EnvironmentVariables: { KEEP: 'yes' }, StartInterval: 60, AssociatedBundleIdentifiers: ['old'] };
  writeFileSync(plist, JSON.stringify(original));
  spawnSync('/usr/bin/plutil', ['-convert', 'xml1', plist]);
  const originalBytes = readFileSync(plist);
  const env = { PATH: process.env.PATH, HOME: home, JOB_APPS_MANIFEST: manifest, JOB_APPS_LAUNCHCTL: launchctl, JOB_APPS_LSREGISTER: lsregister };
  const run = (args, extra = {}) => spawnSync(process.execPath, [cli, LABEL, '--host', 'test', ...args], { encoding: 'utf8', env: { ...env, ...extra } });
  const app = path.join(home, 'Library/Application Support/Golems/Jobs.noindex/Example Adopt.app');
  const backups = path.join(home, 'Library/Application Support/Golems Jobs/backups');
  const listBackups = kind => existsSync(backups) ? readdirSync(backups).filter(f => f.endsWith(`.${kind}.plist`)) : [];
  const read = file => JSON.parse(spawnSync('/usr/bin/plutil', ['-convert', 'json', '-o', '-', '--', file], { encoding: 'utf8' }).stdout);
  const log = () => readFileSync(calls, 'utf8').split('\n').filter(l => l && l !== 'list');
  const isLoaded = () => readFileSync(state, 'utf8').split('\n').includes(LABEL);
  const mode = file => lstatSync(file).mode & 0o777;
  const stray = () => readdirSync(agents).filter(f => f.includes('.staged-'));
  const clearSticky = () => { if (existsSync(sticky)) unlinkSync(sticky); };
  const newer = path.join(home, 'newer.plist');
  writeFileSync(newer, JSON.stringify({ ...original, StartInterval: 999 }));
  spawnSync('/usr/bin/plutil', ['-convert', 'xml1', newer]);
  return { manifest, home, agents, clearSticky, newer, program, other, plist, original, originalBytes, run, app, listBackups, read, log, calls, isLoaded, mode, stray, launcher: path.join(app, 'Contents/MacOS/JobLauncher'), backups };
}

test('dry run writes nothing', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  const r = t.run(['--dry-run', '--adhoc-for-test']);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /state: build/);
  assert.match(r.stdout, /ProgramArguments\[0\]: .*job program -> .*Example Adopt\.app\/Contents\/MacOS\/JobLauncher/);
  assert.match(r.stdout, /dry run: would build/);
  assert.equal(existsSync(t.app), false);
  assert.deepEqual(readFileSync(t.plist), t.originalBytes);
  assert.deepEqual(t.listBackups('backup'), []);
  assert.equal(existsSync(t.calls) ? t.log().length : 0, 0, 'no launchctl changes or lsregister');
});

test('adopt patches only argv[0] and the association, backs up, reloads; idempotent; rollback restores; re-adopt reuses the app', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  const r = t.run(['--adhoc-for-test']);
  assert.equal(r.status, 0, r.stderr);
  assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', t.app]).status, 0);
  assert.deepEqual(t.read(t.plist), { ...t.original, ProgramArguments: [t.launcher, 'a & b'], AssociatedBundleIdentifiers: ['old', `${LABEL}.app`] });
  const [backup] = t.listBackups('backup');
  assert.ok(backup, 'backup written');
  assert.deepEqual(readFileSync(path.join(t.backups, backup)), t.originalBytes);
  assert.deepEqual(t.listBackups('candidate'), [], 'candidate cleaned up');
  const calls = t.log();
  assert.deepEqual(calls.map(l => l.split(' ')[0]), ['lsregister', 'bootout', 'bootstrap']);
  assert.match(calls[0], /lsregister -f .*Example Adopt\.app$/);
  assert.ok(t.isLoaded());

  const again = t.run(['--adhoc-for-test']);
  assert.equal(again.status, 0, again.stderr);
  assert.match(again.stdout, /already adopted/);
  assert.equal(t.listBackups('backup').length, 1, 'no new backup');

  const back = t.run(['--rollback']);
  assert.equal(back.status, 0, back.stderr);
  assert.deepEqual(readFileSync(t.plist), t.originalBytes);
  assert.equal(t.listBackups('replaced').length, 1, 'adopted plist kept, not deleted');
  assert.ok(existsSync(t.app), 'rollback leaves the app installed');
  assert.ok(t.isLoaded());

  const reuse = t.run(['--adhoc-for-test']);
  assert.equal(reuse.status, 0, reuse.stderr);
  assert.match(reuse.stdout, /state: reuse-app/);
  assert.equal(t.read(t.plist).ProgramArguments[0], t.launcher);
});

/** Every path under a folder with its kind, mode and bytes: equal snapshots mean nothing was written. */
function snapshot(dir, base = dir) {
  return Object.fromEntries(readdirSync(dir).sort().flatMap(name => {
    const file = path.join(dir, name); const st = lstatSync(file); const key = path.relative(base, file);
    if (st.isDirectory()) return [[key, `dir ${st.mode}`], ...Object.entries(snapshot(file, base))];
    return [[key, st.isSymbolicLink() ? `link ${readlinkSync(file)}` : `${st.mode} ${readFileSync(file).toString('base64')}`]];
  }));
}
/** An adopted job. `state()` is everything but the fake launchctl's call log; `recorded()` is the app's program. */
function adoptedJob() {
  const t = setup();
  const r = t.run(['--adhoc-for-test']);
  assert.equal(r.status, 0, r.stderr);
  const loadedFile = path.join(t.home, 'loaded');
  return {
    ...t, adopted: readFileSync(t.plist),
    unload: () => writeFileSync(loadedFile, ''),
    recorded: () => t.read(path.join(t.app, 'Contents/Info.plist')).JobLauncherProgram,
    signed: () => spawnSync('/usr/bin/codesign', ['--verify', '--strict', t.app]).status === 0,
    state: () => { const { calls, ...rest } = snapshot(t.home); return rest; },
    changes: () => t.log().filter(l => /^(bootout|bootstrap|lsregister) /.test(l)).length,
    leftovers: () => readdirSync(path.dirname(t.app)).filter(f => f.startsWith('.')),
    reprogram: (program, extra = [], env = {}) => t.run(['--reprogram', program, '--adhoc-for-test', ...extra], env),
  };
}

test('reprogram: a loaded job gets a new signed app, the same plist bytes and one reload', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  const marker = path.join(t.home, 'started');
  writeFileSync(t.other, `#!/bin/sh\nprintf '%s' "$1" > '${marker}'\n`);
  const before = t.changes();
  const r = t.reprogram(t.other);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /old program: .*job program\nnew program: .*other\n/);
  assert.equal(t.recorded(), t.other);
  assert.ok(t.signed());
  assert.equal(spawnSync(t.launcher, ['a & b']).status, 0);
  assert.equal(readFileSync(marker, 'utf8'), 'a & b', 'the compiled target is the new program, not only the metadata');
  assert.deepEqual(readFileSync(t.plist), t.adopted, 'plist byte for byte the same');
  assert.ok(t.isLoaded());
  assert.deepEqual(t.log().slice(-3).map(l => l.split(' ')[0]), ['bootout', 'lsregister', 'bootstrap']);
  assert.equal(t.changes() - before, 3, 'exactly one reload');
  assert.deepEqual(t.leftovers(), [], 'no staging folder, so no second copy of the app');
});

test('reprogram: a symlink to an executable is recorded as given', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  const link = path.join(t.home, 'bin/linked');
  symlinkSync(t.other, link);
  const r = t.reprogram(link);
  assert.equal(r.status, 0, r.stderr);
  assert.equal(t.recorded(), link);
});

test('reprogram: an unloaded job stays unloaded', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  t.unload();
  const before = t.log().length;
  const r = t.reprogram(t.other);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /was not loaded; app replaced, left unloaded/);
  assert.equal(t.recorded(), t.other);
  assert.equal(t.isLoaded(), false);
  assert.deepEqual(t.log().slice(before).map(l => l.split(' ')[0]), ['lsregister'], 'no bootout or bootstrap');
});

test('reprogram: the recorded program again changes nothing and restarts nothing', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  const [state, changes] = [t.state(), t.changes()];
  const r = t.reprogram(t.program);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /already records this program; nothing to do, no restart/);
  assert.deepEqual(t.state(), state);
  assert.equal(t.changes(), changes);
});

test('reprogram: dry run prints both programs and whether the job would restart, and writes nothing', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  for (const [prepare, restart] of [[() => {}, /restart: yes, the job is loaded/], [t.unload, /restart: no, the job is not loaded/]]) {
    prepare();
    const [state, changes] = [t.state(), t.changes()];
    const r = t.reprogram(t.other, ['--dry-run']);
    assert.equal(r.status, 0, r.stderr);
    assert.ok(r.stdout.includes(`old program: ${t.program}\n`) && r.stdout.includes(`new program: ${t.other}\n`), r.stdout);
    assert.match(r.stdout, restart);
    assert.deepEqual(t.state(), state, 'nothing written');
    assert.equal(t.changes(), changes, 'no launchd or Launch Services change');
  }
});

/** The real run and the dry run both refuse with `reason` and leave files, launchd and Launch Services alone. */
function refusesReprogram(t, program, reason) {
  const lockDir = existsSync(t.backups);
  for (const extra of [['--dry-run'], []]) {
    const before = snapshot(t.home); delete before.calls;
    const changes = existsSync(t.calls) ? t.log().filter(l => /^(bootout|bootstrap|lsregister) /.test(l)).length : 0;
    const r = t.run(['--reprogram', program, '--adhoc-for-test', ...extra]);
    assert.equal(r.status, 1, `${program}: ${r.stdout}`);
    assert.match(r.stderr, reason);
    const after = snapshot(t.home); delete after.calls;
    // The lock lives in the backups folder, so a first real run may create that (empty) folder.
    if (!lockDir && !extra.includes('--dry-run')) {
      for (let dir = t.backups; dir !== t.home; dir = path.dirname(dir)) {
        const key = path.relative(t.home, dir);
        if (!(key in before) && after[key]?.startsWith('dir ')) delete after[key];
      }
    }
    assert.deepEqual(after, before, `${program}: nothing changed`);
    assert.equal(existsSync(t.calls) ? t.log().filter(l => /^(bootout|bootstrap|lsregister) /.test(l)).length : 0, changes);
  }
}

test('reprogram refuses a program that is relative, respelled, missing, not executable, a folder or a job app', { skip: nativeReason, timeout: 90000 }, () => {
  const t = adoptedJob();
  const file = (name, mode) => { const f = path.join(t.home, 'bin', name); writeFileSync(f, '#!/bin/sh\n', { mode }); return f; };
  const link = (name, target) => { const f = path.join(t.home, 'bin', name); symlinkSync(target, f); return f; };
  const inApps = path.join(path.dirname(t.app), 'tool'); writeFileSync(inApps, '#!/bin/sh\n', { mode: 0o755 });
  const former = path.join(t.home, 'Applications/Golems Jobs'); mkdirSync(former, { recursive: true });
  const inFormer = path.join(former, 'tool'); writeFileSync(inFormer, '#!/bin/sh\n', { mode: 0o755 });
  for (const [program, reason] of [
    ['bin/other', /plain absolute path/],
    [`${path.dirname(t.other)}/../bin/other`, /plain absolute path/],
    [`${path.dirname(t.other)}//other`, /plain absolute path/],
    [path.join(t.home, 'bin/absent'), /not an existing executable file/],
    [file('plain', 0o644), /not an existing executable file/],
    [path.join(t.home, 'bin'), /not an existing executable file/],
    [link('dangling', path.join(t.home, 'nowhere')), /not an existing executable file/],
    [t.launcher, /inside a jobs app folder/],
    [link('launcher-alias', t.launcher), /inside a jobs app folder/],
    [inApps, /inside a jobs app folder/],
    [inFormer, /inside a jobs app folder/],
  ]) refusesReprogram(t, program, reason);
});

test('reprogram refuses a job that does not start its own verified app', { skip: nativeReason, timeout: 90000 }, () => {
  const plain = setup();
  refusesReprogram(plain, plain.other, /does not start its own job app .*adopt it first/);

  const tampered = adoptedJob();
  writeFileSync(path.join(tampered.app, 'Contents/Resources/JobIcon.icns'), 'tampered');
  refusesReprogram(tampered, tampered.other, /already adopted with different bytes/);

  const renamed = adoptedJob();
  setArgv0(renamed, renamed.launcher, ['old']);
  refusesReprogram(renamed, renamed.other, /already adopted with different bytes/);

  const wrongHostApp = setup(); withElsewhereHost(wrongHostApp);
  copiedForHostApp(wrongHostApp, wrongHostApp.program, 'elsewhere');
  setArgv0(wrongHostApp, wrongHostApp.launcher, ['old', `${LABEL}.app`]);
  refusesReprogram(wrongHostApp, wrongHostApp.other, /already adopted with different bytes/);

  const linked = adoptedJob();
  const moved = path.join(linked.home, 'moved.app');
  renameSync(linked.app, moved); symlinkSync(moved, linked.app);
  refusesReprogram(linked, linked.other, /is a symlink/);
});

test('reprogram refuses an installer-owned job, a held lock, a missing value and a second mode', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  assert.match(t.run(['--reprogram']).stderr, /missing value: --reprogram/);
  assert.match(t.run(['--reprogram', t.other, '--rollback']).stderr, /choose one of/);
  const lock = path.join(t.backups, `${LABEL}.lock`);
  writeFileSync(lock, '1\n');
  assert.match(t.reprogram(t.other).stderr, /another run holds/);
  unlinkSync(lock);
  const manifest = JSON.parse(readFileSync(t.manifest, 'utf8'));
  manifest.jobs[0].owner_installer = 'golems launchd/install-job.sh';
  writeFileSync(t.manifest, JSON.stringify(manifest));
  refusesReprogram(t, t.other, /reinstall it through that installer/);
  assert.equal(t.recorded(), t.program);
});

test('reprogram rejects a bare interpreter and its alias in both modes', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  const bash = path.join(t.home, 'bin/bash');
  const alias = path.join(t.home, 'bin/tool');
  writeFileSync(bash, '#!/bin/sh\n', { mode: 0o755 });
  symlinkSync(bash, alias);
  for (const program of [bash, alias]) refusesReprogram(t, program, /bare interpreter/);
});

test('reprogram: a failed build changes nothing and leaves no staging folder', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  // The manifest says this job is no interpreter, so the builder refuses a program named like one.
  const bash = path.join(t.home, 'bin/bash'); writeFileSync(bash, '#!/bin/sh\n', { mode: 0o755 });
  const [state, changes] = [t.state(), t.changes()];
  const r = t.reprogram(bash);
  assert.equal(r.status, 1);
  assert.match(r.stderr, /bare interpreter/);
  assert.deepEqual(t.state(), state);
  assert.equal(t.changes(), changes);
});

test('reprogram: a failed reload after the swap restores the old app and reloads it', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  const app = snapshot(t.app);
  const r = t.reprogram(t.other, [], { FAKE_FAIL_APP: t.other });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /bootstrap failed for com\.example\.adopt; previous app and definition restored and reloaded/);
  assert.deepEqual(snapshot(t.app), app, 'the old app, byte for byte');
  assert.equal(t.recorded(), t.program);
  assert.deepEqual(readFileSync(t.plist), t.adopted);
  assert.ok(t.isLoaded());
  assert.deepEqual(t.leftovers(), []);
  assert.equal(t.reprogram(t.other).status, 0, 'a later run works');
});

test('reprogram: a failure after the swap leaves an unloaded job unloaded with its old app', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  t.unload();
  const app = snapshot(t.app);
  const r = t.reprogram(t.other, [], { FAKE_LSREGISTER_FAIL_APP: t.other });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /lsregister -f: exit 1; previous app and definition restored; the job was not loaded and stays unloaded/);
  assert.deepEqual(snapshot(t.app), app);
  assert.equal(t.isLoaded(), false);
  assert.equal(t.log().filter(l => l.startsWith('bootstrap')).length, 1, 'only the adoption bootstrapped');
  assert.deepEqual(t.leftovers(), []);
});

test('reprogram: a newer plist written mid-run is kept, the old app comes back and the message says the job is not loaded', { skip: nativeReason, timeout: 60000 }, () => {
  for (const env of [t => ({ FAKE_REWRITE_ON_BOOTOUT: t.newer }), t => ({ FAKE_FAIL_APP: t.other, FAKE_REWRITE_FROM: t.newer })]) {
    const t = adoptedJob();
    const registered = () => t.log().filter(l => l.startsWith('lsregister')).length;
    const before = registered();
    const r = t.reprogram(t.other, [], env(t));
    assert.equal(r.status, 1);
    if (env(t).FAKE_REWRITE_ON_BOOTOUT) assert.equal(registered(), before, 'seen before the exchange: the app is never touched');
    assert.match(r.stderr, /the newer file was left in place.*com\.example\.adopt is not loaded/);
    assert.deepEqual(readFileSync(t.plist), readFileSync(t.newer));
    assert.equal(t.recorded(), t.program, 'old app in place');
    assert.ok(t.signed());
  }
});

test('job app checks again just before removing', { skip: nativeReason, timeout: 90000 }, () => {
  for (const rollback of [false, true]) {
    const t = adoptedJob();
    if (rollback) assert.equal(t.reprogram(t.other).status, 0);
    const arrival = path.join(t.home, 'arrival');
    mkdirSync(arrival);
    writeFileSync(path.join(arrival, 'marker'), 'new');
    const before = t.log().length;
    const env = { FAKE_SWAP_APP: t.app };
    const r = rollback ? t.run(['--rollback'], env) : t.reprogram(t.other, [], env);
    assert.equal(r.status, 1, r.stdout + r.stderr);
    assert.match(r.stderr, /changed during the exchange/);
    assert.equal(readFileSync(path.join(t.app, 'marker'), 'utf8'), 'new');
    assert.deepEqual(readFileSync(t.plist), t.adopted);
    assert.equal(t.isLoaded(), false);
    assert.deepEqual(t.log().slice(before).map(line => line.split(' ')[0]), ['bootout']);
    const suffix = rollback ? '.replaced.app.zip' : '.reprogram.app.zip';
    const archive = path.join(t.backups, readdirSync(t.backups).find(file => file.endsWith(suffix)));
    const restored = path.join(t.home, 'restored');
    const unpack = spawnSync('/usr/bin/ditto', ['-x', '-k', archive, restored], { env: { HOME: t.home, PATH: process.env.PATH } });
    assert.equal(unpack.status, 0, unpack.stderr.toString());
    const info = t.read(path.join(restored, path.basename(t.app), 'Contents/Info.plist'));
    assert.equal(info.JobLauncherProgram, rollback ? t.other : t.program);
  }
});

test('rollback after a reprogram restores the previous program, says so, and works twice', { skip: nativeReason, timeout: 90000 }, () => {
  const t = adoptedJob();
  const app = snapshot(t.app);
  assert.equal(t.reprogram(t.other).status, 0);
  const dryState = t.state();
  const dry = t.run(['--rollback', '--dry-run']);
  assert.equal(dry.status, 0, dry.stderr);
  assert.ok(dry.stdout.includes(`program: ${t.other} -> ${t.program}\n`), dry.stdout);
  assert.deepEqual(t.state(), dryState, 'dry run leaves nothing behind');
  const back = t.run(['--rollback']);
  assert.equal(back.status, 0, back.stderr);
  assert.ok(back.stdout.includes(`program: ${t.other} -> ${t.program}\n`), back.stdout);
  assert.match(back.stdout, /restore app: .*\.reprogram\.app\.zip/);
  assert.deepEqual(snapshot(t.app), app, 'the old app, byte for byte');
  assert.deepEqual(readFileSync(t.plist), t.adopted, 'not the plist from before the adoption');
  assert.ok(t.isLoaded());
  assert.equal(readdirSync(t.backups).filter(f => f.endsWith('.replaced.app.zip')).length, 1, 'the replaced app is kept');
  assert.deepEqual(t.leftovers(), []);
  assert.equal(t.run(['--rollback']).status, 0, 'again: same result');
  assert.equal(t.recorded(), t.program);
});

test('rollback after a reprogram: a failed reload keeps the new app; an unloaded job stays unloaded', { skip: nativeReason, timeout: 90000 }, () => {
  const t = adoptedJob();
  assert.equal(t.reprogram(t.other).status, 0);
  const r = t.run(['--rollback'], { FAKE_FAIL_APP: t.program });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /previous app and definition restored and reloaded/);
  assert.equal(t.recorded(), t.other);
  assert.ok(t.signed() && t.isLoaded());
  t.unload();
  assert.equal(t.run(['--rollback']).status, 0);
  assert.equal(t.recorded(), t.program);
  assert.equal(t.isLoaded(), false);
});

test('rollback after a reprogram refuses a missing archive or a program that is gone, and recovers a missing app', { skip: nativeReason, timeout: 90000 }, () => {
  const t = adoptedJob();
  assert.equal(t.reprogram(t.other).status, 0);
  const archive = path.join(t.backups, readdirSync(t.backups).find(f => f.endsWith('.reprogram.app.zip')));
  const refused = reason => {
    const [state, changes] = [t.state(), t.changes()];
    const r = t.run(['--rollback']);
    assert.equal(r.status, 1);
    assert.match(r.stderr, reason);
    assert.deepEqual(t.state(), state);
    assert.equal(t.changes(), changes);
  };
  renameSync(archive, `${archive}.aside`);
  refused(/app archive .* is missing; nothing changed/);
  renameSync(`${archive}.aside`, archive);
  renameSync(t.program, `${t.program}.aside`);
  refused(/job program.* is not an existing executable file.*; nothing changed/);
  // Round 2 of #1773: the old path is back, but it leads to the installed launcher, which would start itself.
  symlinkSync(t.launcher, t.program);
  refused(/must not be started: .*job program is inside a jobs app folder .*nothing changed/);
  unlinkSync(t.program); linkSync(t.launcher, t.program);
  refused(/must not be started: .*job program is a hard link to this job's own launcher; nothing changed/);
  unlinkSync(t.program);
  renameSync(`${t.program}.aside`, t.program);
  // A crash between the two renames leaves no app in place.
  cleanup(t.app);
  const r = t.run(['--rollback']);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /program: none \(the app is missing or incomplete\) -> .*job program/);
  assert.equal(t.recorded(), t.program);
  assert.ok(t.signed() && t.isLoaded());
});

// Round 1 of #1773. A preload patches one node:fs call of the real CLI, to act at a point the fakes cannot reach.
function preload(t, name, body) {
  const file = path.join(t.home, `${name}.mjs`);
  writeFileSync(file, `import fs from 'node:fs';\nimport { syncBuiltinESMExports } from 'node:module';\n${body}\nsyncBuiltinESMExports();\n`);
  return { NODE_OPTIONS: `--import=${pathToFileURL(file).href}` };
}
/** SIGKILL the CLI when it is about to rename a path matching `from`: a real crash, lock file and all. */
const crashAtRename = (t, from) => preload(t, 'crash', `const rename = fs.renameSync;
fs.renameSync = (a, b) => { if (${from}.test(a)) process.kill(process.pid, 'SIGKILL'); return rename(a, b); };`);
const pairs = (t, state) => readdirSync(t.backups).filter(f => f.endsWith(`.reprogram.${state}.plist`)).length;
const bootstraps = t => t.log().filter(l => l.startsWith('bootstrap')).length;

test('reprogram: if the old app cannot be put back the job is not started; the message says where it is and how to recover', { skip: nativeReason, timeout: 90000 }, () => {
  for (const [extra, state] of [[{}, /com\.example\.adopt is not loaded \(stopped\)/], [{ FAKE_LIST_STICKY: '1' }, /com\.example\.adopt is in an unknown state/]]) {
    const t = adoptedJob();
    const apps = path.dirname(t.app);
    const before = bootstraps(t);
    let r;
    try { r = t.reprogram(t.other, [], { FAKE_LSREGISTER_FAIL_APP: t.other, FAKE_LOCK_APPS: '1', ...extra }); }
    finally { chmodSync(apps, 0o755); t.clearSticky(); }
    assert.equal(r.status, 1);
    assert.equal(bootstraps(t), before, 'the rejected app is never started');
    assert.equal(t.isLoaded(), false);
    assert.match(r.stderr, state);
    if (extra.FAKE_LIST_STICKY) assert.doesNotMatch(r.stderr, /is not loaded/, 'not claimed when launchctl could not confirm it');
    const previous = r.stderr.match(/the previous app is at (.*?\/previous);/)?.[1];
    assert.equal(t.read(path.join(previous, 'Contents/Info.plist')).JobLauncherProgram, t.program);
    assert.match(r.stderr, /recover with: node '.*adopt-job-app\.mjs' com\.example\.adopt --rollback --host test/);
    const back = t.run(['--rollback']);
    assert.equal(back.status, 0, back.stderr);
    assert.equal(t.recorded(), t.program);
    assert.ok(t.signed());
  }
});

test('reprogram: a plist edited during the build is a conflict, never the new starting point', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  const app = snapshot(t.app);
  const changes = t.changes();
  const env = preload(t, 'edit', `const mkdir = fs.mkdirSync;
fs.mkdirSync = (dir, ...rest) => { if (/\\.reprogram-[0-9a-f]+$/.test(dir)) fs.copyFileSync(${JSON.stringify(t.newer)}, ${JSON.stringify(t.plist)}); return mkdir(dir, ...rest); };`);
  const r = t.reprogram(t.other, [], env);
  assert.equal(r.status, 1, r.stdout);
  assert.match(r.stderr, /conflict: .* changed since it was checked; the newer file was left in place and nothing was replaced/);
  assert.deepEqual(readFileSync(t.plist), readFileSync(t.newer), 'the newer file stays');
  assert.deepEqual(snapshot(t.app), app);
  assert.equal(t.changes(), changes, 'no reload');
  assert.deepEqual(readdirSync(t.backups).filter(f => f.includes('.reprogram.')), [], 'no half pair left');
});

test('reprogram: a plist edited while the new app is registered stops the run before the job starts, loaded or not', { skip: nativeReason, timeout: 60000 }, () => {
  for (const unloaded of [false, true]) {
    const t = adoptedJob();
    if (unloaded) t.unload();
    const before = bootstraps(t);
    const r = t.reprogram(t.other, [], { FAKE_REWRITE_ON_REGISTER: t.newer });
    assert.equal(r.status, 1, r.stdout);
    assert.match(r.stderr, /changed while the app was exchanged; conflict: .*newer file was left in place.*previous app restored; com\.example\.adopt is not loaded/);
    assert.equal(bootstraps(t), before, 'the edited definition is not started');
    assert.deepEqual(readFileSync(t.plist), readFileSync(t.newer));
    assert.equal(t.recorded(), t.program);
  }
});

test('rollback after a failed reprogram goes to the last good change, not to the failed attempt', { skip: nativeReason, timeout: 90000 }, () => {
  const t = adoptedJob();
  const third = path.join(t.home, 'bin/third'); writeFileSync(third, '#!/bin/sh\nexit 0\n', { mode: 0o755 });
  assert.equal(t.reprogram(t.other).status, 0);
  const r = t.reprogram(third, [], { FAKE_FAIL_APP: third });
  assert.equal(r.status, 1);
  assert.equal(t.recorded(), t.other);
  const kept = r.stderr.match(/backup kept at (.*\.plist)\)/)?.[1];
  assert.ok(existsSync(kept), 'the message names a file that exists');
  assert.deepEqual([pairs(t, 'pending'), pairs(t, 'failed'), pairs(t, 'backup')], [0, 1, 1]);
  const back = t.run(['--rollback']);
  assert.equal(back.status, 0, back.stderr);
  assert.equal(t.recorded(), t.program, 'the program before the change that succeeded');
});

test('rollback after a crash in a reprogram finds the pending pair, says so, uses it once and says how to start the job', { skip: nativeReason, timeout: 90000 }, () => {
  for (const [name, from, appMissing] of [
    ['between the two renames', String.raw`/\.reprogram-[0-9a-f]+\/Example Adopt\.app$/`, true],
    ['after the exchange, before it is recorded', String.raw`/\.reprogram\.pending\.plist$/`, false],
  ]) {
    const t = adoptedJob();
    const third = path.join(t.home, 'bin/third'); writeFileSync(third, '#!/bin/sh\nexit 0\n', { mode: 0o755 });
    assert.equal(t.reprogram(t.other).status, 0);
    const crashed = t.reprogram(third, [], crashAtRename(t, from));
    assert.equal(crashed.signal, 'SIGKILL', name);
    assert.equal(existsSync(t.app), !appMissing, name);
    unlinkSync(path.join(t.backups, `${LABEL}.lock`));
    const wasLoaded = t.isLoaded();
    assert.equal(wasLoaded, !appMissing, name);
    const back = t.run(['--rollback']);
    assert.equal(back.status, 0, back.stderr);
    assert.match(back.stdout, /a --reprogram did not finish/);
    assert.equal(t.recorded(), t.other, `${name}: what ran before the crashed run`);
    assert.equal(t.isLoaded(), wasLoaded, 'the load state it found');
    if (appMissing) {
      assert.ok(back.stdout.includes(`com.example.adopt is not loaded (stopped); to start it: launchctl bootstrap gui/${process.getuid()} '${t.plist}'`), back.stdout);
      assert.match(back.stdout, /there was no app to keep/);
      assert.doesNotMatch(back.stdout, /replaced\.app\.zip/, 'no archive claimed that was not made');
    } else assert.match(back.stdout, /com\.example\.adopt is loaded\n/);
    assert.equal(pairs(t, 'pending'), 0, 'used once');
    assert.equal(t.run(['--rollback']).status, 0);
    assert.equal(t.recorded(), t.program, `${name}: a second rollback goes further back`);
  }
});

/**
 * Point `program` at a launcher during the run: `how` is symlinkSync or linkSync, `when` is 'saved' (the plist copy is
 * opened, so the plan has passed and the exchange has not begun) or 'placed' (the staged app has just taken its place).
 */
const redirect = (t, program, how, when) => preload(t, 'redirect', `const [open, rename] = [fs.openSync, fs.renameSync];
const swap = () => { fs.unlinkSync(${JSON.stringify(program)}); fs.${how}(${JSON.stringify(t.launcher)}, ${JSON.stringify(program)}); };
let done = false;
fs.openSync = (file, ...rest) => { if ('${when}' === 'saved' && !done && /\\.(?:reprogram\\.(?:pending|writing)|replaced)\\.plist$/.test(file)) { done = true; swap(); } return open(file, ...rest); };
fs.renameSync = (a, b) => { rename(a, b); if ('${when}' === 'placed' && !done && /\\.(?:reprogram|restore)-[0-9a-f]+\\/Example Adopt\\.app$/.test(a)) { done = true; swap(); } };`);
const redirects = [
  ['symlinkSync', 'saved', /inside a jobs app folder/],
  ['linkSync', 'saved', /hard link to this job's own launcher/], // the old launcher, held aside after the exchange
  ['linkSync', 'placed', /hard link to this job's own launcher/], // the new launcher, in place
];

test('reprogram: a program redirected to a launcher during the run is caught before the job starts, and the old app comes back', { skip: nativeReason, timeout: 90000 }, () => {
  for (const [i, [how, when, reason]] of redirects.entries()) {
    const t = adoptedJob();
    if (i === 0) t.unload();
    const [app, before] = [snapshot(t.app), bootstraps(t)];
    const r = t.reprogram(t.other, [], redirect(t, t.other, how, when));
    assert.equal(r.status, 1, `${how} ${when}: ${r.stdout}`);
    assert.match(r.stderr, /the program changed while the app was exchanged/);
    assert.match(r.stderr, reason);
    assert.match(r.stderr, i === 0 ? /restored; the job was not loaded and stays unloaded/ : /previous app and definition restored and reloaded/);
    assert.deepEqual(snapshot(t.app), app, 'the old app, byte for byte');
    assert.equal(t.isLoaded(), i !== 0);
    assert.equal(bootstraps(t) - before, i === 0 ? 0 : 1, 'only the old app is started');
    assert.deepEqual([pairs(t, 'pending'), pairs(t, 'failed'), pairs(t, 'backup')], [0, 1, 0]);
  }
});

test('rollback after a reprogram: an old program redirected to a launcher during the run is caught, and the new app stays', { skip: nativeReason, timeout: 90000 }, () => {
  for (const [how, when, reason] of redirects) {
    const t = adoptedJob();
    assert.equal(t.reprogram(t.other).status, 0);
    const [app, before] = [snapshot(t.app), bootstraps(t)];
    const r = t.run(['--rollback'], redirect(t, t.program, how, when));
    assert.equal(r.status, 1, `${how} ${when}: ${r.stdout}`);
    assert.match(r.stderr, /the program changed while the app was exchanged/);
    assert.match(r.stderr, reason);
    assert.deepEqual(snapshot(t.app), app);
    assert.ok(t.isLoaded());
    assert.equal(bootstraps(t) - before, 1, 'only the app that was there is started');
  }
});

test('rollback after a reprogram killed while saving its plist ignores the empty file and uses the earlier backup', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  const third = path.join(t.home, 'bin/third'); writeFileSync(third, '#!/bin/sh\nexit 0\n', { mode: 0o755 });
  assert.equal(t.reprogram(t.other).status, 0);
  const crashed = t.reprogram(third, [], preload(t, 'crash-open', `const open = fs.openSync;
fs.openSync = (file, ...rest) => { const fd = open(file, ...rest); if (/\\.reprogram\\.(?:pending|writing)\\.plist$/.test(file)) process.kill(process.pid, 'SIGKILL'); return fd; };`));
  assert.equal(crashed.signal, 'SIGKILL');
  const left = readdirSync(t.backups).filter(f => /\.reprogram\.(?:pending|writing)\.plist$/.test(f));
  assert.equal(left.length, 1);
  assert.equal(lstatSync(path.join(t.backups, left[0])).size, 0, 'the empty leftover');
  unlinkSync(path.join(t.backups, `${LABEL}.lock`));
  const back = t.run(['--rollback']);
  assert.equal(back.status, 0, back.stderr);
  assert.doesNotMatch(back.stdout, /did not finish/);
  assert.equal(t.recorded(), t.program);
  assert.ok(t.isLoaded());
});

test('reprogram refuses a hard link to the installed launcher', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  const hard = path.join(t.home, 'bin/hard'); linkSync(t.launcher, hard);
  refusesReprogram(t, hard, /hard link to this job's own launcher; nothing changed/);
});

test('a rollback without a saved app still rewrites the plist when the bytes are equal (as before --reprogram existed)', { skip: nativeReason, timeout: 60000 }, () => {
  const t = adoptedJob();
  assert.equal(t.run(['--rollback']).status, 0);
  const inode = lstatSync(t.plist).ino;
  const acl = 'everyone allow read';
  assert.equal(spawnSync('/bin/chmod', ['+a', acl, t.plist]).status, 0);
  assert.equal(t.run(['--rollback']).status, 0);
  assert.notEqual(lstatSync(t.plist).ino, inode);
  assert.deepEqual(aclLines(t.plist), []);
});

/** An adoption from before the relocation: an app in the former apps folder under an older name, plist pointing at it. */
function oldLayout(t) {
  const former = path.join(t.home, 'Applications/Golems Jobs');
  const builder = path.join(here, 'build-job-app.mjs');
  const build = spawnSync(process.execPath, [builder, '--label', LABEL, '--name', 'Example Old Name', '--program', t.program, '--out', former, '--adhoc-for-test'], { encoding: 'utf8' });
  assert.equal(build.status, 0, build.stderr);
  const patched = spawnSync(process.execPath, [builder, '--label', LABEL, '--name', 'Example Old Name', '--program', t.program, '--out', former, '--plist-patch', t.plist], { encoding: 'utf8' });
  assert.equal(patched.status, 0, patched.stderr);
  writeFileSync(t.plist, patched.stdout);
  const oldApp = path.join(former, 'Example Old Name.app');
  return { former, oldApp, oldLauncher: path.join(oldApp, 'Contents/MacOS/JobLauncher'), oldBytes: readFileSync(t.plist) };
}
const retiredDir = t => path.join(t.home, 'Library/Application Support/Golems/Jobs.noindex/retired');

function retirementFixture() {
  const t = setup();
  const adopted = t.run(['--adhoc-for-test']);
  assert.equal(adopted.status, 0, adopted.stderr);
  const manifest = JSON.parse(readFileSync(t.manifest, 'utf8'));
  manifest.jobs = [];
  const activeManifest = path.join(t.home, 'active-manifest.json');
  writeFileSync(activeManifest, readFileSync(t.manifest));
  writeFileSync(t.manifest, JSON.stringify(manifest));
  const snapshot = path.join(t.home, 'launchd-snapshot');
  const domains = ['system', `gui/${process.getuid()}`, `user/${process.getuid()}`];
  const snapshotWith = (...services) => writeFileSync(snapshot, [
    ...domains.map(domain => `${domain} = {\n\ttype = example\n\tservice count = 1\n}`),
    'system/com.example.unrelated = {\n\tpath = /some.plist\n\tstate = not running\n\tprogram = /usr/bin/true\n\tdomain = system\n}',
    ...services,
  ].join('\n') + '\n');
  snapshotWith();
  const service = (target, program, extra = '') =>
    `${target} = {\n\tpath = /example.plist\n\tstate = not running\n\tprogram = ${program}\n\tdomain = ${target.slice(0, target.lastIndexOf('/'))}\n${extra}}`;
  const retire = (args = [], env = {}) => t.run(['--retire', path.basename(t.app), ...args], {
    FAKE_DUMPSTATE: snapshot, ...env,
  });
  return { ...t, retire, snapshot, snapshotWith, service, activeManifest };
}

for (const level of ['bundle', 'Contents', 'Contents/MacOS']) {
  test(`retire refuses a replaced ${level} during unregister`, { skip: nativeReason, timeout: 60000 }, () => {
    const t = retirementFixture();
    const folder = path.join(t.home, 'other-folder');
    const file = path.join(folder, 'keep');
    mkdirSync(folder);
    writeFileSync(file, 'untouched');
    chmodSync(folder, 0o555);
    try {
      const changed = level === 'bundle' ? t.app : path.join(t.app, level);
      const result = t.retire([], { FAKE_REPLACE_DIR: changed });
      assert.equal(readFileSync(file, 'utf8'), 'untouched');
      assert.equal(result.status, 1, result.stdout);
      assert.ok(result.stderr.includes(`${changed} was replaced`), result.stderr);
      if (level === 'Contents/MacOS') assert.ok(existsSync(path.join(t.app, 'Contents/Info.plist')));
      assert.equal(readlinkSync(changed), folder);
      const [archive] = readdirSync(retiredDir(t));
      assert.match(archive, /\.zip$/);
      assert.ok(result.stderr.includes(path.join(retiredDir(t), archive)), result.stderr);
    } finally { chmodSync(folder, 0o755); }
  });
}

test('retire: dry run and archive a signed app after its job leaves the manifest, with or without its unloaded plist', { skip: nativeReason, timeout: 90000 }, () => {
  for (const removePlist of [false, true]) {
    const t = retirementFixture();
    const plist = readFileSync(t.plist);
    const backups = t.listBackups('backup');
    const launchdWrites = () => t.log().filter(line => /^(bootout|bootstrap) /.test(line));
    const before = launchdWrites();
    if (removePlist) unlinkSync(t.plist);
    const dry = t.retire(['--dry-run']);
    assert.equal(dry.status, 0, dry.stderr);
    assert.match(dry.stdout, /dry run: would .*archive/);
    assert.ok(existsSync(t.launcher));
    assert.equal(existsSync(retiredDir(t)), false);
    const result = t.retire();
    assert.equal(result.status, 0, result.stderr);
    assert.match(result.stdout, /retired .*Example Adopt\.app -> .*\.zip/);
    assert.equal(existsSync(t.app), false);
    const [archive] = readdirSync(retiredDir(t));
    const restored = path.join(t.home, 'restored');
    assert.equal(spawnSync('/usr/bin/ditto', ['-x', '-k', path.join(retiredDir(t), archive), restored]).status, 0);
    assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', path.join(restored, path.basename(t.app))]).status, 0);
    if (removePlist) assert.equal(existsSync(t.plist), false);
    else assert.deepEqual(readFileSync(t.plist), plist);
    assert.deepEqual(t.listBackups('backup'), backups);
    assert.deepEqual(launchdWrites(), before);
    const again = t.retire();
    assert.equal(again.status, 0, again.stderr);
    assert.match(again.stdout, /already absent/);
    assert.deepEqual(readdirSync(retiredDir(t)), [archive]);
    assert.equal(t.log().filter(line => line.startsWith('lsregister -u')).length, 1);
  }
});

test('retire refuses active jobs, loaded labels and app references, unreadable launchd state, and an altered bundle', { skip: nativeReason, timeout: 90000 }, () => {
  const t = retirementFixture();
  const refuse = (result, reason) => {
    assert.equal(result.status, 1, result.stderr);
    assert.match(result.stderr, reason);
    assert.ok(existsSync(t.launcher));
    assert.equal(existsSync(retiredDir(t)), false);
    assert.equal(t.log().some(line => line.startsWith('lsregister -u')), false);
  };
  refuse(t.retire([], { JOB_APPS_MANIFEST: t.activeManifest }), /still in the job-apps manifest/);
  refuse(t.run(['--retire', '../Example Adopt.app']), /app basename/);
  t.snapshotWith(t.service(`gui/${process.getuid()}/${LABEL}`, t.program));
  refuse(t.retire(), /com\.example\.adopt.*loaded/);
  t.snapshotWith(t.service('system/com.example.other', '/usr/bin/true', `\targuments = {\n\t\t${t.launcher}\n\t}\n`));
  refuse(t.retire(), /com\.example\.other.*references/);
  const alias = path.join(t.home, 'launcher-alias');
  symlinkSync(t.launcher, alias);
  t.snapshotWith(t.service(`user/${process.getuid()}/com.example.alias`, alias));
  refuse(t.retire(), /com\.example\.alias.*references/);
  refuse(t.retire([], { FAKE_DUMPSTATE: '' }), /cannot verify loaded launchd jobs/);
  writeFileSync(t.snapshot, 'unrecognized inventory\n');
  refuse(t.retire(), /cannot verify loaded launchd jobs/);
  t.snapshotWith();
  symlinkSync(t.home, retiredDir(t));
  assert.match(t.retire(['--dry-run']).stderr, /is a symlink/);
  unlinkSync(retiredDir(t));
  writeFileSync(path.join(t.app, 'Contents/Info.plist'), '{}');
  refuse(t.retire(), /not a complete, signed job app/);
});

test('retire keeps the unchanged app and the archive if launchd reports a new reference after archiving', { skip: nativeReason, timeout: 90000 }, () => {
  const t = retirementFixture();
  const later = path.join(t.home, 'second-launchd-snapshot');
  writeFileSync(later, readFileSync(t.snapshot, 'utf8') + t.service('system/com.example.late', t.launcher) + '\n');
  const result = t.retire([], { FAKE_DUMPSTATE_AFTER_ARCHIVE: later });
  assert.equal(result.status, 1, result.stderr);
  assert.match(result.stderr, /com\.example\.late.*references/);
  assert.ok(existsSync(t.launcher));
  assert.equal(readdirSync(retiredDir(t)).length, 1);
  assert.equal(t.log().some(line => line.startsWith('lsregister -u')), false);
});

test('relocate: new app at appsDir with the manifest name, plist re-pointed and reloaded, old app retired, former folder removed; idempotent; rollback brings the old app back', { skip: nativeReason, timeout: 90000 }, () => {
  const t = setup();
  const o = oldLayout(t);
  const plain = t.run(['--adhoc-for-test']);
  assert.equal(plain.status, 1);
  assert.match(plain.stderr, /former apps folder .*use --relocate/, 'a plain adopt points at --relocate');
  const dry = t.run(['--relocate', '--dry-run', '--adhoc-for-test']);
  assert.equal(dry.status, 0, dry.stderr);
  assert.match(dry.stdout, /state: build/);
  assert.equal(existsSync(t.app), false);
  assert.deepEqual(readFileSync(t.plist), o.oldBytes, 'dry run writes nothing');

  const r = t.run(['--relocate', '--adhoc-for-test']);
  assert.equal(r.status, 0, r.stderr);
  assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', t.app]).status, 0);
  assert.equal(t.read(path.join(t.app, 'Contents/Info.plist')).CFBundleName, 'Example Adopt', 'rebuilt under the manifest name');
  assert.deepEqual(t.read(t.plist), { ...t.original, ProgramArguments: [t.launcher, 'a & b'], AssociatedBundleIdentifiers: ['old', `${LABEL}.app`] }, 'only argv[0] moved');
  assert.equal(existsSync(o.oldApp), false);
  assert.equal(existsSync(o.former), false, 'the emptied former folder is removed');
  const retired = readdirSync(retiredDir(t));
  assert.equal(retired.length, 1);
  assert.match(retired[0], /^Example Old Name\..*\.zip$/, 'archived, not kept as a bundle Login Items could follow');
  const calls = t.log();
  assert.deepEqual(calls.map(l => l.split(' ').slice(0, 2).join(' ')), ['lsregister -f', 'bootout gui/' + process.getuid() + '/' + LABEL, 'bootstrap gui/' + process.getuid(), 'lsregister -u', 'lsregister -f'], 'the new app is re-registered after the old one is retired');
  assert.ok(t.isLoaded());

  const again = t.run(['--relocate', '--adhoc-for-test']);
  assert.equal(again.status, 0, again.stderr);
  assert.match(again.stdout, /state: already-relocated/);
  assert.equal(t.listBackups('backup').length, 1, 'no second swap');

  const back = t.run(['--rollback']);
  assert.equal(back.status, 0, back.stderr);
  assert.deepEqual(readFileSync(t.plist), o.oldBytes, 'old plist restored');
  assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', o.oldApp]).status, 0, 'old app back in place, signature intact');
  assert.deepEqual(readdirSync(retiredDir(t)), []);
  assert.ok(t.isLoaded());
});

test('relocate preserves a replacement program installed during registration', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  const old = oldLayout(t);
  writeFileSync(t.newer, JSON.stringify({ ...t.original, ProgramArguments: [t.other] }));
  const replacement = readFileSync(t.newer);
  const result = t.run(['--relocate', '--adhoc-for-test'], { FAKE_REWRITE_ON_REGISTER: t.newer });
  assert.equal(result.status, 1, result.stdout);
  assert.match(result.stderr, /conflict:/);
  assert.deepEqual(readFileSync(t.plist), replacement);
  assert.ok(existsSync(old.oldLauncher));
  assert.ok(!t.log().some(line => line.startsWith('bootout ')));
});

// The installer has already selected the new app. Only registration and
// retirement remain. No compiler or signing identity needed for this race.
function relocationRetry() {
  const t = setup();
  const old = path.join(t.home, 'Applications/Golems Jobs/Former.app');
  const id = LABEL + '.app';
  for (const app of [old, t.app]) {
    mkdirSync(path.join(app, 'Contents/MacOS'), { recursive: true });
    writeFileSync(path.join(app, 'Contents/MacOS/JobLauncher'), '#!/bin/sh\nexit 0\n', { mode: 0o755 });
    writeFileSync(path.join(app, 'Contents/Info.plist'), JSON.stringify({
      CFBundleIdentifier: id, CFBundleName: path.basename(app, '.app'), JobLauncherProgram: t.program,
    }));
  }
  const oldLauncher = path.join(old, 'Contents/MacOS/JobLauncher');
  const definition = launcher => JSON.stringify({ ...t.original, ProgramArguments: [launcher], AssociatedBundleIdentifiers: [id] });
  writeFileSync(t.plist, definition(t.launcher));
  writeFileSync(t.newer, definition(oldLauncher));
  const fixture = path.join(t.home, 'fixture-signatures.mjs');
  writeFileSync(fixture, `
    import child from 'node:child_process';
    import { syncBuiltinESMExports } from 'node:module';
    const run = child.spawnSync;
    child.spawnSync = (file, args, options) => {
      if (file !== '/usr/bin/codesign') return run(file, args, options);
      const known = ${JSON.stringify([old, t.app])}.includes(args[2]);
      return { status: known && args[0] === '--verify' && args[1] === '--strict' ? 0 : 1 };
    };
    syncBuiltinESMExports();
  `);
  const retry = extra => t.run(['--relocate'], { NODE_OPTIONS: '--import=' + pathToFileURL(fixture).href, ...extra });
  return { ...t, oldLauncher, retry };
}

function shellLock(t, extra = {}) {
  const script = 'set -eu; source "$1"; lock_install "$2"; echo "$$"; ls -1 "$HOME/Library/LaunchAgents/$2.plist.install-lock"';
  return spawnSync('/bin/bash', ['-c', script, 'fixture', path.join(here, 'unload-label.sh'), LABEL], {
    encoding: 'utf8', env: { HOME: t.home, NODE_BIN: process.execPath, PATH: process.env.PATH, ...extra },
  });
}

test('install lock records the shell PID and start time, and reclaims a dead owner', { skip: process.platform !== 'darwin' }, () => {
  const t = setup(), lock = t.plist + '.install-lock';
  const dead = spawnSync('/usr/bin/true').pid;
  mkdirSync(path.join(lock, `owner-${dead}-1-aaaaaaaa`), { recursive: true });
  const before = Date.now();
  const r = shellLock(t);
  assert.equal(r.status, 0, 'dead installer still blocks a new install');
  const [pid, marker] = r.stdout.trim().split('\n');
  assert.match(marker, new RegExp(`^owner-${pid}-[0-9]+-[a-f0-9]+$`));
  assert.ok(Number(marker.split('-')[2]) >= before && Number(marker.split('-')[2]) <= Date.now());
  assert.ok(r.stderr.includes(`PID ${dead}`) && r.stderr.includes('taking over'));
  assert.ok(!existsSync(lock));
});

test('install lock identifies a live owner to both the installer and relocation', { skip: process.platform !== 'darwin' }, () => {
  const t = relocationRetry(), lock = t.plist + '.install-lock';
  const owner = path.join(lock, `owner-${process.pid}-${Date.now()}-aaaaaaaa`);
  mkdirSync(owner, { recursive: true });
  const shell = shellLock(t), relocation = t.retry();
  const message = `another install holds ${LABEL} (PID ${process.pid} since `;
  assert.ok(shell.stderr.includes(message), 'installer omitted the live owner');
  assert.ok(relocation.stderr.includes(message), 'relocation omitted the live owner');
  assert.equal(shell.status, 1);
  assert.equal(relocation.status, 1);
  assert.ok(existsSync(owner) && !existsSync(t.calls));
});

test('install lock takeover cannot rename a newer owner after both contenders observed the dead PID', { skip: process.platform !== 'darwin' }, () => {
  const t = setup(), lock = t.plist + '.install-lock';
  mkdirSync(path.join(lock, `owner-${spawnSync('/usr/bin/true').pid}-1-aaaaaaaa`), { recursive: true });
  // Pause A at rename. Let B run the same acquisition to completion with
  // A's still-live helper as parent, then let A try its original rename.
  const race = path.join(t.home, 'race.mjs');
  writeFileSync(race, `
    import fs from 'node:fs';
    import { syncBuiltinESMExports } from 'node:module';
    import { spawnSync } from 'node:child_process';
    const rename = fs.renameSync;
    fs.renameSync = (from, to) => {
      const b = spawnSync(process.execPath, process.argv.slice(1), { encoding: 'utf8', env: { HOME: process.env.HOME, PATH: process.env.PATH } });
      if (b.status !== 0) throw Error(b.stderr);
      fs.writeFileSync(${JSON.stringify(t.newer)}, b.stdout.trim());
      rename(from, to);
    };
    syncBuiltinESMExports();
  `);
  const r = shellLock(t, { NODE_OPTIONS: '--import=' + pathToFileURL(race).href });
  const winner = readFileSync(t.newer, 'utf8');
  assert.ok(winner.startsWith(lock + '/owner-') && existsSync(winner), 'takeover failed to preserve the winning owner');
  assert.equal(r.status, 1);
  assert.deepEqual(readdirSync(lock), [path.basename(winner)]);
});

test('install lock and adoption lock are released on Ctrl-C during relocation', { skip: process.platform !== 'darwin' }, () => {
  const t = relocationRetry();
  const r = t.retry({ FAKE_INTERRUPT: '1' });
  assert.ok(!existsSync(t.plist + '.install-lock'), 'interrupted relocation stranded the install lock');
  assert.ok(!existsSync(path.join(t.backups, LABEL + '.lock')));
  assert.notEqual(r.status, 0);
  assert.ok(existsSync(t.oldLauncher));
});

test('failed install lock setup leaves the label available for retry', { skip: process.platform !== 'darwin' }, () => {
  const t = setup(), fault = path.join(t.home, 'fault.mjs');
  writeFileSync(fault, `
    import fs from 'node:fs';
    import { syncBuiltinESMExports } from 'node:module';
    const mkdir = fs.mkdirSync;
    fs.mkdirSync = (dir, ...args) => {
      if (dir.includes('.install-lock/owner-')) throw Error('fixture write failed');
      return mkdir(dir, ...args);
    };
    syncBuiltinESMExports();
  `);
  const result = shellLock(t, { NODE_OPTIONS: '--import=' + pathToFileURL(fault).href });
  assert.match(result.stderr, /fixture write failed/);
  assert.ok(!existsSync(t.plist + '.install-lock'), 'failed owner write left a blocking lock');
  assert.equal(shellLock(t).status, 0);
});

for (const stage of ['REGISTER', 'UNREGISTER']) {
  test(`relocation retry preserves a launcher selected during ${stage}`, { skip: process.platform !== 'darwin' }, () => {
    const t = relocationRetry();
    const result = t.retry({ ['FAKE_REWRITE_ON_' + stage]: t.newer });
    assert.deepEqual(readFileSync(t.plist), readFileSync(t.newer));
    assert.ok(existsSync(t.oldLauncher), 'relocation removed the selected launcher');
    assert.ok(existsSync(t.launcher));
    assert.equal(result.status, 1, result.stdout);
    assert.match(result.stderr, /conflict: .*changed during relocation/);
    assert.ok(!t.log().some(line => /^(bootout|bootstrap) /.test(line)));
    if (stage === 'REGISTER') assert.ok(!t.log().some(line => line.startsWith('lsregister -u')));
  });
}

test('relocation retry respects an active installer and retires only after it finishes', { skip: process.platform !== 'darwin' }, () => {
  const t = relocationRetry();
  const lock = t.plist + '.install-lock';
  mkdirSync(lock);
  const blocked = t.retry();
  assert.ok(existsSync(t.oldLauncher), 'relocation retired an app during an install');
  assert.equal(blocked.status, 1);
  assert.match(blocked.stderr, /install-lock/);
  assert.ok(!existsSync(t.calls));
  rmdirSync(lock);
  const result = t.retry();
  assert.equal(result.status, 0, result.stderr);
  assert.ok(!existsSync(t.oldLauncher));
  assert.ok(existsSync(t.launcher));
  assert.ok(!existsSync(lock));
});

for (const fail of [false, true]) {
  test(`relocation with both launchers present preserves ${fail ? 'rollback' : 'activation'}`, { skip: process.platform !== 'darwin' }, () => {
    const t = relocationRetry();
    writeFileSync(t.plist, readFileSync(t.newer));
    const result = t.retry(fail ? { FAKE_HIDE_MATCH: 'Jobs.noindex' } : {});
    assert.equal(result.status, fail ? 1 : 0, result.stderr);
    if (fail) assert.match(result.stderr, /previous definition restored and reloaded/);
    assert.equal(t.read(t.plist).ProgramArguments[0], fail ? t.oldLauncher : t.launcher);
    assert.equal(existsSync(t.oldLauncher), fail);
    assert.ok(existsSync(t.launcher));
    assert.ok(t.isLoaded());
    assert.ok(!existsSync(t.plist + '.install-lock'));
  });
}

test('relocate: a failed reload restores the old plist, keeps the old app where it was and exits nonzero', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  const o = oldLayout(t);
  const r = t.run(['--relocate', '--adhoc-for-test'], { FAKE_HIDE_MATCH: 'Jobs.noindex' });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /previous definition restored and reloaded/);
  assert.deepEqual(readFileSync(t.plist), o.oldBytes);
  assert.ok(existsSync(o.oldLauncher), 'old app not retired');
  assert.equal(existsSync(retiredDir(t)), false);
  assert.ok(t.isLoaded());
});

/** A relocated job, then something placed in the recreated former folder. */
function relocated(t) {
  const o = oldLayout(t);
  const r = t.run(['--relocate', '--adhoc-for-test']);
  assert.equal(r.status, 0, r.stderr);
  mkdirSync(o.former, { recursive: true });
  return o;
}
const appIntact = t => spawnSync('/usr/bin/codesign', ['--verify', '--strict', t.app]).status === 0 && existsSync(t.launcher);

test('relocate refuses a former-folder Alias.app symlinked to the active app, and never touches the active app (Codex r1 P1)', { skip: nativeReason, timeout: 90000 }, () => {
  const t = setup();
  const o = relocated(t);
  const alias = path.join(o.former, 'Alias.app');
  symlinkSync(t.app, alias);
  const r = t.run(['--relocate', '--adhoc-for-test']);
  assert.equal(r.status, 1);
  assert.match(r.stderr, /Alias\.app is a symlink/);
  assert.ok(appIntact(t), 'the active app keeps every file and its signature');
  assert.ok(lstatSync(alias).isSymbolicLink(), 'the alias itself is left for a human');
});

test('relocate refuses a former-folder symlink to an app outside the approved folders, and a symlinked former folder (Codex r1 P1)', { skip: nativeReason, timeout: 90000 }, () => {
  const t = setup();
  const o = relocated(t);
  const outsideDir = path.join(t.home, 'elsewhere');
  const built = spawnSync(process.execPath, [path.join(here, 'build-job-app.mjs'), '--label', LABEL, '--name', 'Outside', '--program', t.program, '--out', outsideDir, '--adhoc-for-test'], { encoding: 'utf8' });
  assert.equal(built.status, 0, built.stderr);
  const outsideLauncher = path.join(outsideDir, 'Outside.app/Contents/MacOS/JobLauncher');
  symlinkSync(path.join(outsideDir, 'Outside.app'), path.join(o.former, 'Outside.app'));
  const r = t.run(['--relocate', '--adhoc-for-test']);
  assert.equal(r.status, 1);
  assert.match(r.stderr, /Outside\.app is a symlink/);
  assert.ok(existsSync(outsideLauncher), 'the outside app is untouched');
  // The former folder itself a symlink to a folder holding a real app of this job.
  unlinkSync(path.join(o.former, 'Outside.app'));
  rmdirSync(o.former);
  symlinkSync(outsideDir, o.former);
  const r2 = t.run(['--relocate', '--adhoc-for-test']);
  assert.equal(r2.status, 1);
  assert.match(r2.stderr, /is a symlink/);
  assert.ok(existsSync(outsideLauncher) && appIntact(t));
});

/** Relocate while removal of the old bundle fails midway (read-only Resources): the old app is left partial. */
function partialRetire(t) {
  const o = oldLayout(t);
  const resources = path.join(o.oldApp, 'Contents/Resources');
  chmodSync(resources, 0o555);
  const r = t.run(['--relocate', '--adhoc-for-test']);
  assert.equal(r.status, 1);
  assert.match(r.stderr, /EACCES/);
  assert.ok(existsSync(o.oldApp) && !existsSync(o.oldLauncher), 'old app left partial: launcher already removed');
  assert.ok(appIntact(t) && t.isLoaded(), 'the job keeps running the new app');
  const [archive] = readdirSync(retiredDir(t)).filter(f => f.endsWith('.zip'));
  assert.ok(archive, 'the old app was archived before removal began');
  return { ...o, archive: path.join(retiredDir(t), archive), resources };
}
// Restore write permission on whatever read-only directory the partial copy left, so cleanup can remove it.
function unlockPartials(t, o) {
  const dirs = [o.resources, ...(existsSync(retiredDir(t)) ? readdirSync(retiredDir(t)).filter(f => f.endsWith('.partial')).map(f => path.join(retiredDir(t), f, 'Contents/Resources')) : [])];
  for (const dir of dirs) if (existsSync(dir)) chmodSync(dir, 0o755);
}

test('rollback after a partial retirement restores the old app from its archive before switching the plist (Codex r1 P2)', { skip: nativeReason, timeout: 90000 }, () => {
  const t = setup();
  const o = partialRetire(t);
  try {
    const back = t.run(['--rollback']);
    assert.equal(back.status, 0, back.stderr);
    assert.match(back.stdout, /incomplete copy is moved aside/);
    assert.deepEqual(readFileSync(t.plist), o.oldBytes, 'old plist restored');
    assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', o.oldApp]).status, 0, 'restored app complete and signed');
    assert.ok(existsSync(o.oldLauncher));
    assert.equal(existsSync(o.archive), false, 'archive discarded only after the restored app verified');
    assert.equal(readdirSync(retiredDir(t)).filter(f => f.endsWith('.partial')).length, 1, 'the partial copy is kept aside, not deleted');
    assert.ok(t.isLoaded());
  } finally { unlockPartials(t, o); }
});

test('rollback refuses a partial old app with no archive and leaves the working definition loaded (Codex r1 P2)', { skip: nativeReason, timeout: 90000 }, () => {
  const t = setup();
  const o = partialRetire(t);
  try {
    unlinkSync(o.archive);
    const current = readFileSync(t.plist);
    const back = t.run(['--rollback']);
    assert.equal(back.status, 1);
    assert.match(back.stderr, /incomplete and has no archive/);
    assert.deepEqual(readFileSync(t.plist), current, 'plist untouched');
    assert.equal(t.read(t.plist).ProgramArguments[0], t.launcher);
    assert.ok(appIntact(t) && t.isLoaded());
  } finally { unlockPartials(t, o); }
});

test('context refuses an apps folder whose canonical path breaks the policy (a symlinked Jobs.noindex into ~/Applications)', { skip: nativeReason, timeout: 30000 }, () => {
  const t = setup();
  mkdirSync(path.join(t.home, 'Applications/Indexed'), { recursive: true });
  mkdirSync(path.join(t.home, 'Library'), { recursive: true });
  symlinkSync(path.join(t.home, 'Applications/Indexed'), path.join(t.home, 'Library/Jobs.noindex'));
  const manifest = JSON.parse(readFileSync(t.manifest, 'utf8'));
  manifest.appsDir = '~/Library/Jobs.noindex';
  const variantFile = path.join(t.home, 'symlinked-apps.json');
  writeFileSync(variantFile, JSON.stringify(manifest));
  const r = t.run(['--dry-run', '--adhoc-for-test'], { JOB_APPS_MANIFEST: variantFile });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /must not be inside ~\/Applications/);
  assert.equal(existsSync(path.join(t.home, 'Applications/Indexed/Example Adopt.app')), false);
});

test('relocate refuses a job not running one of its own apps outside appsDir', { skip: nativeReason, timeout: 30000 }, () => {
  const t = setup();
  const r = t.run(['--relocate', '--adhoc-for-test']);
  assert.equal(r.status, 1);
  assert.match(r.stderr, /adopt it instead/);
  assert.deepEqual(readFileSync(t.plist), t.originalBytes);
});

test('failed bootstrap restores the backup, reloads it and exits nonzero', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  const r = t.run(['--adhoc-for-test'], { FAKE_FAIL_LAUNCHER: '1' });
  assert.notEqual(r.status, 0);
  assert.match(r.stderr, /bootstrap failed for com\.example\.adopt; previous definition restored and reloaded/);
  assert.deepEqual(readFileSync(t.plist), t.originalBytes);
  assert.ok(t.isLoaded(), 'previous definition loaded again');
  assert.equal(t.listBackups('backup').length, 1, 'backup retained for diagnosis');
});

test('a private 0600 plist stays 0600 through adopt and rollback; backups are private', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  chmodSync(t.plist, 0o600);
  const r = t.run(['--adhoc-for-test']);
  assert.equal(r.status, 0, r.stderr);
  assert.equal(t.mode(t.plist).toString(8), '600', 'adopted plist keeps 0600');
  assert.equal(t.mode(t.backups).toString(8), '700');
  for (const f of t.listBackups('backup')) assert.equal(t.mode(path.join(t.backups, f)).toString(8), '600');
  assert.equal(t.run(['--rollback']).status, 0);
  assert.equal(t.mode(t.plist).toString(8), '600', 'rolled-back plist keeps 0600');
  assert.deepEqual(readFileSync(t.plist), t.originalBytes);
});

test('every failure after bootout restores and reloads the previous definition (adopt)', { skip: nativeReason, timeout: 90000 }, () => {
  for (const [name, env, reason] of [
    ['write failure', { FAKE_LOCK_AGENTS: '1' }, /EACCES|permission denied/i],
    ['bootstrapped but not listed', { FAKE_HIDE_MATCH: 'JobLauncher' }, /bootstrapped but is not listed/],
    ['listing fails after bootstrap', { FAKE_LIST_FAIL_MATCH: 'JobLauncher' }, /launchctl list: exit 1/],
  ]) {
    const t = setup();
    const r = t.run(['--adhoc-for-test'], env);
    chmodSync(t.agents, 0o755);
    assert.notEqual(r.status, 0, name);
    assert.match(r.stderr, reason, name);
    assert.match(r.stderr, /previous definition restored and reloaded/, name);
    assert.deepEqual(readFileSync(t.plist), t.originalBytes, `${name}: original bytes`);
    assert.ok(t.isLoaded(), `${name}: previous job loaded again`);
    assert.deepEqual(t.stray(), [], `${name}: no staged files left`);
  }
});

test('every failure after bootout restores and reloads the previous definition (rollback)', { skip: nativeReason, timeout: 90000 }, () => {
  for (const [name, env, reason] of [
    ['write failure', { FAKE_LOCK_AGENTS: '1' }, /EACCES|permission denied/i],
    ['bootstrapped but not listed', { FAKE_HIDE_MATCH: 'job program' }, /bootstrapped but is not listed/],
    ['listing fails after bootstrap', { FAKE_LIST_FAIL_MATCH: 'job program' }, /launchctl list: exit 1/],
  ]) {
    const t = setup();
    assert.equal(t.run(['--adhoc-for-test']).status, 0);
    const adopted = readFileSync(t.plist);
    const r = t.run(['--rollback'], env);
    chmodSync(t.agents, 0o755);
    assert.notEqual(r.status, 0, name);
    assert.match(r.stderr, reason, name);
    assert.match(r.stderr, /previous definition restored and reloaded/, name);
    assert.deepEqual(readFileSync(t.plist), adopted, `${name}: adopted bytes back`);
    assert.ok(t.isLoaded(), `${name}: adopted job loaded again`);
  }
});

test('a failed recovery reports both errors; rollback refuses an unsafe current plist', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  const r = t.run(['--adhoc-for-test'], { FAKE_HIDE_MATCH: '<key>Label</key>' });
  assert.notEqual(r.status, 0);
  assert.match(r.stderr, /bootstrapped but is not listed; recovery problems: verify: the restored job is not listed; backup kept at /);

  const u = setup();
  assert.equal(u.run(['--adhoc-for-test']).status, 0);
  spawnSync('/usr/bin/plutil', ['-insert', 'Program', '-string', '/bin/echo', u.plist]);
  const before = readFileSync(u.plist);
  const refused = u.run(['--rollback']);
  assert.notEqual(refused.status, 0);
  assert.match(refused.stderr, /Program overrides ProgramArguments/);
  assert.deepEqual(readFileSync(u.plist), before);
  assert.equal(u.listBackups('replaced').length, 0);
});

// Each round-2 case runs in adopt mode and in rollback mode. In rollback mode the job starts
// adopted, `old` is the adopted bytes and `match` selects the restored (original) plist.
function bothModes(name, fn) {
  test(name, { skip: nativeReason, timeout: 120000 }, () => {
    // ADOPT_TEST_MODES=adopt|rollback runs one leg alone (fail-first evidence per mode).
    const only = process.env.ADOPT_TEST_MODES;
    for (const rollback of [false, true].filter(r => !only || only === (r ? 'rollback' : 'adopt'))) {
      const t = setup();
      if (rollback) assert.equal(t.run(['--adhoc-for-test']).status, 0);
      const old = readFileSync(t.plist);
      const run = env => { const r = t.run(rollback ? ['--rollback'] : ['--adhoc-for-test'], env); chmodSync(t.agents, 0o755); return r; };
      fn({ t, old, run, rollback, mode: rollback ? 'rollback' : 'adopt', match: rollback ? 'job program' : 'JobLauncher' });
    }
  });
}
const aclLines = file => spawnSync('/bin/ls', ['-led', file], { encoding: 'utf8' }).stdout.split('\n').slice(1).filter(l => /^\s*\d+:/.test(l));

bothModes('a failed listing right after bootout means unknown state: the previous job is restored and reloaded', ({ t, old, run, mode }) => {
  const r = run({ FAKE_LIST_FAIL_AFTER_BOOTOUT: '1' });
  assert.notEqual(r.status, 0, mode);
  assert.match(r.stderr, /launchctl list: exit 1; previous definition restored and reloaded/, mode);
  assert.deepEqual(readFileSync(t.plist), old, mode);
  assert.ok(t.isLoaded(), `${mode}: previous job loaded`);
});

bothModes('bootstrap fails AND every recovery listing fails: bytes are still restored and the bootstrap attempted', ({ t, old, run, mode, match }) => {
  const r = run({ FAKE_STICKY_MATCH: match });
  t.clearSticky();
  assert.notEqual(r.status, 0, mode);
  assert.match(r.stderr, /bootstrap failed for com\.example\.adopt; recovery problems: list: launchctl list: exit 1; verify: launchctl list: exit 1; backup kept at /, mode);
  assert.deepEqual(readFileSync(t.plist), old, `${mode}: previous bytes restored`);
  assert.ok(t.isLoaded(), `${mode}: restored plist bootstrapped`);
});

bothModes('a newer plist written during a failed bootstrap is left in place and reported, never overwritten', ({ t, run, mode, match }) => {
  const newer = readFileSync(t.newer);
  const r = run({ FAKE_REWRITE_MATCH: match, FAKE_REWRITE_FROM: t.newer });
  assert.notEqual(r.status, 0, mode);
  assert.match(r.stderr, /conflict: .* changed during this run; the newer file was left in place; previous definition kept at .*\.plist/, mode);
  assert.deepEqual(readFileSync(t.plist), newer, `${mode}: newer file kept`);
});

bothModes('a newer plist written before the swap stops the swap; the newer file stays', ({ t, run, mode }) => {
  const newer = readFileSync(t.newer);
  const r = run({ FAKE_REWRITE_ON_BOOTOUT: t.newer });
  assert.notEqual(r.status, 0, mode);
  assert.match(r.stderr, /conflict: .* changed during this run; the newer file was left in place; previous definition kept at .*; com\.example\.adopt is not loaded/, mode);
  assert.deepEqual(readFileSync(t.plist), newer, `${mode}: newer file kept`);
  assert.deepEqual(t.stray(), [], `${mode}: no staged file left`);
});

bothModes('an inheritable ACL on LaunchAgents or the backups folder never reaches a written plist', ({ t, run, mode }) => {
  const backupsAcl = existsSync(t.backups) ? t.backups : undefined;
  for (const dir of [t.agents, backupsAcl].filter(Boolean)) {
    assert.equal(spawnSync('/bin/chmod', ['+a', 'everyone allow read,file_inherit', dir]).status, 0);
  }
  const r = run({});
  assert.equal(r.status, 0, `${mode}: ${r.stderr}`);
  assert.deepEqual(aclLines(t.plist), [], `${mode}: installed plist has no ACL`);
  assert.deepEqual(aclLines(t.backups), [], `${mode}: backups folder ACL stripped`);
  for (const f of readdirSync(t.backups)) assert.deepEqual(aclLines(path.join(t.backups, f)), [], `${mode}: ${f} has no ACL`);
  spawnSync('/bin/chmod', ['-N', t.agents]);
});

bothModes('a held per-label lock refuses a second run before anything changes', ({ t, old, run, mode }) => {
  mkdirSync(t.backups, { recursive: true });
  const lock = path.join(t.backups, 'com.example.adopt.lock');
  writeFileSync(lock, '1\n');
  const r = run({});
  assert.notEqual(r.status, 0, mode);
  assert.match(r.stderr, /another run holds .*com\.example\.adopt\.lock/, mode);
  assert.deepEqual(readFileSync(t.plist), old, mode);
  assert.ok(existsSync(lock), `${mode}: someone else's lock is not removed`);
  unlinkSync(lock);
  assert.equal(run({}).status, 0, `${mode}: runs once the lock is released`);
  assert.equal(existsSync(lock), false, `${mode}: own lock released`);
});

test('refuses differing bytes: tampered adopted app, or an existing app for another program', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  assert.equal(t.run(['--adhoc-for-test']).status, 0);
  const adopted = readFileSync(t.plist);
  writeFileSync(path.join(t.app, 'Contents/Resources/JobIcon.icns'), 'tampered');
  const tampered = t.run(['--adhoc-for-test']);
  assert.notEqual(tampered.status, 0);
  assert.match(tampered.stderr, /already adopted with different bytes/);
  assert.deepEqual(readFileSync(t.plist), adopted);

  const u = setup();
  assert.equal(u.run(['--adhoc-for-test']).status, 0);
  assert.equal(u.run(['--rollback']).status, 0);
  const pointedElsewhere = { ...u.original, ProgramArguments: [u.other, 'a & b'] };
  writeFileSync(u.plist, JSON.stringify(pointedElsewhere));
  const before = readFileSync(u.plist);
  const differs = u.run(['--adhoc-for-test']);
  assert.notEqual(differs.status, 0);
  assert.match(differs.stderr, /existing .*Example Adopt\.app differs/);
  assert.deepEqual(readFileSync(u.plist), before);
});

test('refuses unknown labels, unlisted hosts, rollback without a backup and ad-hoc with the real HOME', { skip: nativeReason, timeout: 30000 }, () => {
  const t = setup();
  const env = { ...process.env, HOME: t.home, JOB_APPS_MANIFEST: path.join(t.home, 'job-apps.json') };
  const unknown = spawnSync(process.execPath, [cli, 'com.example.absent', '--host', 'test'], { encoding: 'utf8', env });
  assert.match(unknown.stderr, /not in the job-apps manifest/);
  assert.match(t.run(['--host', 'm1']).stderr, /not listed for host m1/);
  assert.match(t.run(['--rollback']).stderr, /no backup/);
  const real = spawnSync(process.execPath, [cli, LABEL, '--host', 'test', '--adhoc-for-test'], { encoding: 'utf8', env: { ...env, HOME: process.env.HOME } });
  assert.notEqual(real.status, 0);
  assert.deepEqual(readFileSync(t.plist), t.originalBytes);
});

test('a deferred job is refused before anything changes, dry run included', { skip: nativeReason, timeout: 30000 }, () => {
  const t = setup();
  const manifestPath = path.join(t.home, 'job-apps.json');
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  manifest.jobs[0].deferred = 'confirm a reload does not re-ship';
  writeFileSync(manifestPath, JSON.stringify(manifest));
  for (const args of [['--adhoc-for-test'], ['--dry-run']]) {
    const r = t.run(args);
    assert.notEqual(r.status, 0);
    assert.match(r.stderr, /is deferred: confirm a reload does not re-ship/);
  }
  assert.deepEqual(readFileSync(t.plist), t.originalBytes);
  assert.ok(!existsSync(t.app), 'no app built');
  assert.deepEqual((existsSync(t.calls) ? t.log() : []).filter(l => /bootout|bootstrap|lsregister/.test(l)), [], 'no reload, no registration');
  // A deferred job cannot also claim an adopted host.
  manifest.jobs[0].adopted = ['test'];
  writeFileSync(manifestPath, JSON.stringify(manifest));
  assert.match(t.run(['--dry-run']).stderr, /deferred must be a reason, with no adopted hosts/);
});

// A --for-host app built on another Mac and copied here: reuse it only when its embedded target exists, is executable,
// equals the plist's ProgramArguments[0] and was built for this host (with signature, label and name already checked).
function copiedForHostApp(t, program, host = 'test') {
  const r = spawnSync(process.execPath, [path.join(here, 'build-job-app.mjs'), '--label', LABEL, '--name', 'Example Adopt', '--program', program,
    '--out', path.dirname(t.app), '--for-host', host, '--adhoc-for-test'], { encoding: 'utf8', env: { ...process.env, JOB_APPS_MANIFEST: t.manifest } });
  assert.equal(r.status, 0, r.stderr);
}
const untouched = (t, r, reason) => {
  assert.notEqual(r.status, 0); assert.match(r.stderr, reason);
  assert.deepEqual(readFileSync(t.plist), t.originalBytes);
  assert.deepEqual((existsSync(t.calls) ? t.log() : []).filter(l => /bootout|bootstrap|lsregister/.test(l)), [], 'no reload, no registration');
};
test('copied --for-host app: adopted by reuse when its target exists and matches', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  copiedForHostApp(t, t.program);
  const r = t.run(['--adhoc-for-test']);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /state: reuse-app/);
  assert.deepEqual(t.read(t.plist).ProgramArguments, [t.launcher, 'a & b']);
});
test('copied --for-host app: refuses a target that differs from ProgramArguments[0]', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  copiedForHostApp(t, t.other);
  for (const args of [['--adhoc-for-test'], ['--dry-run']]) untouched(t, t.run(args), /existing .*Example Adopt\.app differs/);
});
test('copied --for-host app: refuses a missing or non-executable target, dry run included', { skip: nativeReason, timeout: 60000 }, () => {
  for (const make of [() => {}, file => writeFileSync(file, '#!/bin/sh\n', { mode: 0o644 })]) {
    const t = setup();
    const target = path.join(t.home, 'remote/bin/worker');
    mkdirSync(path.dirname(target), { recursive: true }); make(target);
    copiedForHostApp(t, target);
    writeFileSync(t.plist, JSON.stringify({ ...t.original, ProgramArguments: [target, 'a & b'] }));
    spawnSync('/usr/bin/plutil', ['-convert', 'xml1', t.plist]);
    t.originalBytes = readFileSync(t.plist);
    for (const args of [['--adhoc-for-test'], ['--dry-run']]) untouched(t, t.run(args), /is not an existing executable file on this host/);
  }
});
test('copied --for-host app: refuses an app built for another host', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  const manifest = JSON.parse(readFileSync(t.manifest, 'utf8'));
  manifest.hosts.elsewhere = { localHostName: 'none-2' }; manifest.jobs[0].hosts.push('elsewhere');
  writeFileSync(t.manifest, JSON.stringify(manifest));
  copiedForHostApp(t, t.program, 'elsewhere');
  untouched(t, t.run(['--adhoc-for-test']), /differs \(signature, identifier, name, program or target host\)/);
});

// Codex r1 of #1450: every relocation and rollback path that would reuse, register or restore an app applies the same
// host check as adoption, before the dry-run return and before any registration, plist write or retirement.
function withElsewhereHost(t) {
  const manifest = JSON.parse(readFileSync(t.manifest, 'utf8'));
  manifest.hosts.elsewhere = { localHostName: 'none-2' }; manifest.jobs[0].hosts.push('elsewhere');
  writeFileSync(t.manifest, JSON.stringify(manifest));
}
function setArgv0(t, argv0, associations = ['old']) {
  writeFileSync(t.plist, JSON.stringify({ ...t.original, ProgramArguments: [argv0, 'a & b'], AssociatedBundleIdentifiers: associations }));
  spawnSync('/usr/bin/plutil', ['-convert', 'xml1', t.plist]);
  return readFileSync(t.plist);
}
const wrongHost = /was built for host elsewhere, not test; refusing to use it/;
function refusedUntouched(t, args, bytes, apps) {
  const r = t.run(args);
  assert.notEqual(r.status, 0, r.stdout); assert.match(r.stderr, wrongHost);
  assert.deepEqual(readFileSync(t.plist), bytes, 'plist unchanged');
  for (const app of apps) assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', app]).status, 0, `${app} still in place`);
  assert.deepEqual((existsSync(t.calls) ? t.log() : []).filter(l => /bootout|bootstrap|lsregister/.test(l)), [], 'no reload, no registration');
  assert.deepEqual(existsSync(retiredDir(t)) ? readdirSync(retiredDir(t)) : [], [], 'nothing retired');
}
test('relocate refuses to reuse an app at appsDir built for another host (dry run included)', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup(); withElsewhereHost(t);
  const o = oldLayout(t);
  copiedForHostApp(t, t.program, 'elsewhere');
  for (const args of [['--relocate', '--dry-run', '--adhoc-for-test'], ['--relocate', '--adhoc-for-test']]) refusedUntouched(t, args, o.oldBytes, [o.oldApp, t.app]);
});
test('relocate refuses a source app built for another host before rebuilding from it', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup(); withElsewhereHost(t);
  const former = path.join(t.home, 'Applications/Golems Jobs');
  const built = spawnSync(process.execPath, [path.join(here, 'build-job-app.mjs'), '--label', LABEL, '--name', 'Example Adopt', '--program', t.program,
    '--out', former, '--for-host', 'elsewhere', '--adhoc-for-test'], { encoding: 'utf8', env: { ...process.env, JOB_APPS_MANIFEST: t.manifest } });
  assert.equal(built.status, 0, built.stderr);
  const oldApp = path.join(former, 'Example Adopt.app');
  const bytes = setArgv0(t, path.join(oldApp, 'Contents/MacOS/JobLauncher'), ['old', `${LABEL}.app`]);
  for (const args of [['--relocate', '--dry-run', '--adhoc-for-test'], ['--relocate', '--adhoc-for-test']]) refusedUntouched(t, args, bytes, [oldApp]);
  assert.equal(existsSync(t.app), false, 'nothing built');
});
test('relocate refuses an already-relocated job whose app was built for another host', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup(); withElsewhereHost(t);
  copiedForHostApp(t, t.program, 'elsewhere');
  const bytes = setArgv0(t, t.launcher, ['old', `${LABEL}.app`]);
  for (const args of [['--relocate', '--dry-run', '--adhoc-for-test'], ['--relocate', '--adhoc-for-test']]) refusedUntouched(t, args, bytes, [t.app]);
});
test('rollback refuses to restore a definition whose intact app was built for another host', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup(); withElsewhereHost(t);
  copiedForHostApp(t, t.program, 'elsewhere');
  const backup = path.join(t.backups, `${LABEL}.20261201T000000000Z.backup.plist`);
  mkdirSync(t.backups, { recursive: true });
  writeFileSync(backup, JSON.stringify({ ...t.original, ProgramArguments: [t.launcher, 'a & b'] }));
  spawnSync('/usr/bin/plutil', ['-convert', 'xml1', backup]);
  for (const args of [['--rollback', '--dry-run'], ['--rollback']]) refusedUntouched(t, args, t.originalBytes, [t.app]);
});

// Codex r2 of #1450: an archive-backed rollback verifies the archived copy's host while planning, so the dry run
// refuses a wrong-host archive exactly as the real run does, and neither run restores, retires or registers anything.
for (const shape of ['absent', 'partial']) {
  test(`rollback refuses a wrong-host archive for a ${shape} old app, dry run included`, { skip: nativeReason, timeout: 60000 }, () => {
    const t = setup(); withElsewhereHost(t);
    const former = path.join(t.home, 'Applications/Golems Jobs');
    const built = spawnSync(process.execPath, [path.join(here, 'build-job-app.mjs'), '--label', LABEL, '--name', 'Example Adopt', '--program', t.program,
      '--out', former, '--for-host', 'elsewhere', '--adhoc-for-test'], { encoding: 'utf8', env: { ...process.env, JOB_APPS_MANIFEST: t.manifest } });
    assert.equal(built.status, 0, built.stderr);
    const oldApp = path.join(former, 'Example Adopt.app');
    const launcher = path.join(oldApp, 'Contents/MacOS/JobLauncher');
    mkdirSync(retiredDir(t), { recursive: true });
    const archiveName = 'Example Adopt.20261201T000000000Z.zip';
    assert.equal(spawnSync('/usr/bin/ditto', ['-c', '-k', '--keepParent', oldApp, path.join(retiredDir(t), archiveName)]).status, 0);
    if (shape === 'absent') cleanup(oldApp); else unlinkSync(launcher);
    const backup = path.join(t.backups, `${LABEL}.20261201T000000000Z.backup.plist`);
    mkdirSync(t.backups, { recursive: true });
    writeFileSync(backup, JSON.stringify({ ...t.original, ProgramArguments: [launcher, 'a & b'] }));
    spawnSync('/usr/bin/plutil', ['-convert', 'xml1', backup]);
    for (const args of [['--rollback', '--dry-run'], ['--rollback']]) {
      const r = t.run(args);
      assert.notEqual(r.status, 0, r.stdout);
      assert.match(r.stderr, /does not hold a complete, signed com\.example\.adopt\.app for host test; nothing changed/);
      assert.deepEqual(readFileSync(t.plist), t.originalBytes, 'plist unchanged');
      assert.deepEqual(readdirSync(retiredDir(t)), [archiveName], 'archive kept; no scratch, partial or restored copy left');
      assert.equal(existsSync(oldApp), shape === 'partial', 'old app neither restored nor moved aside');
      assert.equal(existsSync(launcher), false);
      assert.deepEqual((existsSync(t.calls) ? t.log() : []).filter(l => /bootout|bootstrap|lsregister/.test(l)), [], 'no reload, no registration');
    }
  });
}
