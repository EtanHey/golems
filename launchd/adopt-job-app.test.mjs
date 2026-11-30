import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const cli = path.join(here, 'adopt-job-app.mjs');
const manifestFile = path.join(here, 'job-apps.json');

test('checked-in manifest: 16 jobs, valid, only com.tokenlayer.usage adopted, no private paths', async () => {
  const { validateManifest } = await import('./adopt-job-app.mjs');
  const text = readFileSync(manifestFile, 'utf8');
  const manifest = validateManifest(JSON.parse(text));
  assert.equal(manifest.jobs.length, 16);
  assert.deepEqual(manifest.jobs.filter(j => j.adopted.length).map(j => [j.label, j.adopted]), [['com.tokenlayer.usage', ['m4']]]);
  assert.doesNotMatch(text, /\/Users\/|\/home\//);
  for (const job of manifest.jobs.filter(j => j.privacy === 'needs-loader')) assert.ok(job.note, `${job.label} says why`);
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
  // Fake launchctl: a state file of loaded labels plus a call log; bootstrap can be told to fail on adopted plists.
  const state = path.join(home, 'loaded'); writeFileSync(state, `${LABEL}\n`);
  const calls = path.join(home, 'calls');
  const launchctl = path.join(bin, 'launchctl');
  writeFileSync(launchctl, `#!/bin/bash
echo "$*" >> '${calls}'
case "$1" in
  list) printf 'PID\\tStatus\\tLabel\\n'; while read -r l; do [ -z "$l" ] || printf -- '-\\t0\\t%s\\n' "$l"; done < '${state}' ;;
  bootout) l="\${2##*/}"; grep -vxF "$l" '${state}' > '${state}.n' || true; mv '${state}.n' '${state}' ;;
  bootstrap) if [ -n "$FAKE_FAIL_LAUNCHER" ] && grep -q JobLauncher "$3"; then exit 5; fi
    /usr/bin/plutil -extract Label raw -o - "$3" >> '${state}'; echo >> '${state}' ;;
esac
`, { mode: 0o755 });
  const lsregister = path.join(bin, 'lsregister');
  writeFileSync(lsregister, `#!/bin/sh\necho "lsregister $*" >> '${calls}'\n`, { mode: 0o755 });
  const manifest = path.join(home, 'job-apps.json');
  writeFileSync(manifest, JSON.stringify({
    schema: 1, appsDir: '~/Applications/Golems Jobs', backupsDir: '~/Library/Application Support/Golems Jobs/backups',
    signingIdentity: 'unused', hosts: { test: { localHostName: 'none' } }, icons: {},
    jobs: [{ label: LABEL, name: 'Example Adopt', owner: 'golems', icon: 'default', hosts: ['test'], adopted: [], interpreter: false, privacy: 'none-found' }],
  }));
  const plist = path.join(agents, `${LABEL}.plist`);
  const original = { Label: LABEL, ProgramArguments: [program, 'a & b'], EnvironmentVariables: { KEEP: 'yes' }, StartInterval: 60, AssociatedBundleIdentifiers: ['old'] };
  writeFileSync(plist, JSON.stringify(original));
  spawnSync('/usr/bin/plutil', ['-convert', 'xml1', plist]);
  const originalBytes = readFileSync(plist);
  const env = { ...process.env, HOME: home, JOB_APPS_MANIFEST: manifest, JOB_APPS_LAUNCHCTL: launchctl, JOB_APPS_LSREGISTER: lsregister };
  const run = (args, extra = {}) => spawnSync(process.execPath, [cli, LABEL, '--host', 'test', ...args], { encoding: 'utf8', env: { ...env, ...extra } });
  const app = path.join(home, 'Applications/Golems Jobs/Example Adopt.app');
  const backups = path.join(home, 'Library/Application Support/Golems Jobs/backups');
  const listBackups = kind => existsSync(backups) ? readdirSync(backups).filter(f => f.endsWith(`.${kind}.plist`)) : [];
  const read = file => JSON.parse(spawnSync('/usr/bin/plutil', ['-convert', 'json', '-o', '-', '--', file], { encoding: 'utf8' }).stdout);
  const log = () => readFileSync(calls, 'utf8').split('\n').filter(l => l && l !== 'list');
  const isLoaded = () => readFileSync(state, 'utf8').split('\n').includes(LABEL);
  return { home, program, other, plist, original, originalBytes, run, app, listBackups, read, log, calls, isLoaded, launcher: path.join(app, 'Contents/MacOS/JobLauncher'), backups };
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

test('failed bootstrap restores the backup, reloads it and exits nonzero', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup();
  const r = t.run(['--adhoc-for-test'], { FAKE_FAIL_LAUNCHER: '1' });
  assert.notEqual(r.status, 0);
  assert.match(r.stderr, /bootstrap failed; previous definition restored and reloaded/);
  assert.deepEqual(readFileSync(t.plist), t.originalBytes);
  assert.ok(t.isLoaded(), 'previous definition loaded again');
  assert.equal(t.listBackups('backup').length, 1, 'backup retained for diagnosis');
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
