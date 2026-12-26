// Installer step (job-app-program.mjs): golems installers emit the signed app themselves, and a hand
// adoption of an installer-owned job is refused. Synthetic HOME, ad-hoc signing, fake lsregister;
// nothing touches real LaunchAgents, installed apps or signing identities.
import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { context, validateManifest } from './adopt-job-app.mjs';
import { programForInstall } from './job-app-program.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const nativeReason = process.platform !== 'darwin' ? 'macOS plutil/codesign required'
  : spawnSync('/usr/bin/xcrun', ['--find', 'clang']).status !== 0 ? 'Command Line Tools clang missing' : false;

const base = (jobs) => ({
  schema: 1, appsDir: '~/Library/Application Support/Golems/Jobs.noindex', backupsDir: '~/Library/Application Support/Golems Jobs/backups',
  signingIdentity: 'unused', hosts: { test: { localHostName: 'none' } }, icons: { golems: { repo: 'launchd/golems-mascot.png' } }, jobs,
});
const job = (extra = {}) => ({ label: 'com.golems.stream-watcher', name: 'Golems Stream Watcher', owner: 'golems', icon: 'golems', hosts: ['test'], adopted: [], interpreter: false, privacy: 'not-scanned', ...extra });

test('validator: another repo stays deferred until its installer explicitly emits apps', () => {
  assert.throws(() => validateManifest(base([job({ owner_installer: 'brainlayer scripts/launchd/install.sh' })])), /defer it until that installer emits the launcher/);
  assert.doesNotThrow(() => validateManifest(base([job({ owner_installer: 'brainlayer scripts/launchd/install.sh', deferred: 'owner installer must emit the launcher' })])));
  assert.doesNotThrow(() => validateManifest(base([job({ owner_installer: 'golems launchd/install-job.sh' })])));
  assert.throws(() => validateManifest(base([job({ owner_installer: ' ' })])), /owner_installer must name/);
  assert.doesNotThrow(() => validateManifest(base([job({ owner: 'brainlayer', owner_installer: 'brainlayer scripts/launchd/install.sh', installer_emits_app: true })])));
  for (const extra of [{ installer_emits_app: true }, { owner_installer: 'brainlayer installer', installer_emits_app: true }, { owner_installer: 'golems installer', installer_emits_app: 'true' }]) {
    assert.throws(() => validateManifest(base([job(extra)])), /installer_emits_app/);
  }
});

test('external owner CLI refuses wrong owners, missing opt-in and synthetic HOME without touching the candidate', () => {
  mkdirSync(scratch, { recursive: true });
  root ??= mkdtempSync(path.join(scratch, 'proof-'));
  const home = mkdtempSync(path.join(root, 'owner-'));
  const label = 'com.brainlayer.daemon';
  const manifest = path.join(home, 'manifest.json');
  const file = path.join(home, 'candidate.plist');
  const original = `<?xml version="1.0"?><plist version="1.0"><dict><key>Label</key><string>${label}</string><key>ProgramArguments</key><array><string>/bin/true</string></array></dict></plist>`;
  const definition = job({ label, owner: 'brainlayer', owner_installer: 'brainlayer scripts/launchd/install.sh', installer_emits_app: true });
  const env = { ...process.env, HOME: home, JOB_APPS_MANIFEST: manifest };
  const run = args => spawnSync(process.execPath, [path.join(here, 'job-app-program.mjs'), file, ...args], { env, encoding: 'utf8' });
  for (const [extra, args, reason] of [
    [{}, [], /requires --owner brainlayer/],
    [{}, ['--owner', 'voicelayer'], /not an enabled installer owner/],
    [{}, ['--owner', 'BrainLayer'], /not an enabled installer owner/],
    [{ privacy: 'needs-loader' }, ['--owner', 'brainlayer'], /protected loader/],
    [{ installer_emits_app: undefined, deferred: 'installer not wired' }, ['--owner', 'brainlayer'], /not an enabled installer owner/],
    [{ deferred: 'owner hold' }, ['--owner', 'brainlayer'], /deferred: owner hold/],
    [{}, ['--owner', 'brainlayer'], /HOME is not the account home/],
    [{}, ['--owner'], /usage:/],
  ]) {
    writeFileSync(manifest, JSON.stringify(base([{ ...definition, ...extra }])));
    writeFileSync(file, original);
    const result = run(args);
    assert.equal(result.status, 1, result.stderr);
    assert.match(result.stderr, reason);
    assert.equal(readFileSync(file, 'utf8'), original);
    assert.equal(existsSync(path.join(home, '.local/lib/golems')), false);
    assert.equal(existsSync(path.join(home, 'Library/Application Support/Golems')), false);
  }
  writeFileSync(manifest, JSON.stringify(base([definition])));
  for (const options of [{}, { relocate: true }]) {
    assert.throws(() => context({ label, host: 'test', ...options }, env), /reinstall it through that installer/);
  }
  assert.doesNotThrow(() => context({ label, host: 'test', rollback: true }, env));
});

const f5Label = 'com.voicelayer.f5-to-f18-hidutil';
const backupLabel = 'com.voicelayer.recordings-backup';
const manifestPath = path.join(here, 'job-apps.json');

test('the manifest enables the VoiceLayer F5 installer and keeps recordings backup deferred', () => {
  const { jobs } = validateManifest(JSON.parse(readFileSync(manifestPath, 'utf8')));
  const f5 = jobs.find(j => j.label === f5Label);
  assert.equal(f5.privacy, 'none-found');
  assert.equal(f5.installer_emits_app, true);
  assert.equal(f5.deferred, undefined);
  assert.equal(f5.owner_installer, 'voicelayer scripts/install-voicebar-f5-hidutil.sh');
  assert.deepEqual(f5.adopted, []);
  const backup = jobs.find(j => j.label === backupLabel);
  assert.equal(backup.privacy, 'needs-loader');
  assert.match(backup.deferred, /protected loader/);
  assert.equal(backup.installer_emits_app, undefined);
  assert.deepEqual(backup.adopted, []);
});

test('every golems installer builds its app through job-app-program, so the manifest appsDir (Jobs.noindex) is the default', () => {
  const manifest = JSON.parse(readFileSync(path.join(here, 'job-apps.json'), 'utf8'));
  assert.equal(manifest.appsDir, '~/Library/Application Support/Golems/Jobs.noindex');
  for (const installer of ['launchd/install-job.sh', 'launchd/install.sh', 'launchd/install-design-skill-updates.mjs', 'scripts/install-google-drive-oauth-guard.mjs']) {
    const source = readFileSync(path.resolve(here, '..', installer), 'utf8');
    assert.match(source, /job-app-program\.mjs/, `${installer} builds through job-app-program`);
    assert.doesNotMatch(source, /Applications\/Golems|Golems Jobs(?!\/backups)/, `${installer} names no apps folder of its own`);
  }
});

test('the synthetic-HOME wrapper route runs no native plist command (portable, also on Linux CI)', () => {
  mkdirSync(path.resolve(here, '../docs.local/job-app-program-test'), { recursive: true });
  const dir = mkdtempSync(path.resolve(here, '../docs.local/job-app-program-test/portable-'));
  try {
    const home = path.join(dir, 'home'); mkdirSync(home);
    const file = path.join(dir, 'com.golems.worktree-gc.plist.candidate');
    // Hand-written XML: rendering it needs no plutil either.
    writeFileSync(file, '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0">\n<dict>\n\t<key>Label</key>\n\t<string>com.golems.worktree-gc</string>\n\t<key>ProgramArguments</key>\n\t<array>\n\t\t<string>/bin/bash</string>\n\t\t<string>/x/worktree-gc-nightly.sh</string>\n\t</array>\n</dict>\n</plist>\n');
    const log = path.join(dir, 'native.log');
    const preload = pathToFileURL(path.resolve(here, '../scripts/tests/lib/no-native-plist.mjs')).href;
    // The checked-in manifest gives this label to a golems installer, so only the HOME gate keeps it on the wrapper.
    const r = spawnSync(process.execPath, ['--import', preload, path.join(here, 'job-app-program.mjs'), file], { encoding: 'utf8', env: { ...process.env, HOME: home, NO_NATIVE_LOG: log } });
    assert.equal(r.status, 0, r.stderr);
    assert.match(r.stderr, /com\.golems\.worktree-gc skipped \(HOME is not the account home\)/);
    assert.equal(existsSync(log) ? readFileSync(log, 'utf8') : '', '', 'no native plist command was attempted');
    assert.match(readFileSync(file, 'utf8'), /<string>[^<]*\/\.local\/lib\/golems\/Golems Worktree Cleanup<\/string>/);
  } finally { cleanup(dir); }
});

const scratch = path.resolve(here, '../docs.local/job-app-program-test');
let root;
function cleanup(dir) {
  for (const name of readdirSync(dir)) {
    const file = path.join(dir, name);
    if (lstatSync(file).isDirectory()) cleanup(file); else unlinkSync(file);
  }
  rmdirSync(dir);
}
after(() => { if (root) cleanup(root); });

function setup(jobs) {
  mkdirSync(scratch, { recursive: true });
  root ??= mkdtempSync(path.join(scratch, 'proof-'));
  const home = mkdtempSync(path.join(root, 'home-'));
  const bin = path.join(home, 'bin'); mkdirSync(bin);
  const program = path.join(bin, 'stream watcher.sh'); writeFileSync(program, '#!/bin/sh\nexit 0\n', { mode: 0o755 });
  const calls = path.join(home, 'calls');
  const lsregister = path.join(bin, 'lsregister'); writeFileSync(lsregister, `#!/bin/sh\necho "lsregister $*" >> '${calls}'\n`, { mode: 0o755 });
  const manifest = path.join(home, 'job-apps.json'); writeFileSync(manifest, JSON.stringify(base(jobs)));
  const env = { PATH: process.env.PATH, HOME: home, JOB_APPS_MANIFEST: manifest, JOB_APPS_LSREGISTER: lsregister };
  let renders = 0;
  const render = (label = 'com.golems.stream-watcher', args = [program, 'theo', 'best']) => {
    const file = path.join(home, `${label}.${++renders}.candidate.plist`);
    writeFileSync(file, JSON.stringify({ Label: label, ProgramArguments: args, KeepAlive: true, EnvironmentVariables: { KEEP: 'yes' } }));
    spawnSync('/usr/bin/plutil', ['-convert', 'xml1', file]);
    return file;
  };
  const read = file => JSON.parse(spawnSync('/usr/bin/plutil', ['-convert', 'json', '-o', '-', '--', file], { encoding: 'utf8' }).stdout);
  const app = path.join(home, 'Library/Application Support/Golems/Jobs.noindex/Golems Stream Watcher.app');
  return { home, env, program, render, read, app, calls, launcher: path.join(app, 'Contents/MacOS/JobLauncher') };
}

test('first disk keeper install on m1 uses the named wrapper without building an app', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup([]);
  const label = 'com.golems.disk-keeper';
  const file = t.render(label, [t.program, '-B', 'keeper.py']);
  const env = { ...t.env, JOB_APPS_MANIFEST: manifestPath };
  const route = programForInstall(file, { env, host: 'm1', adhocForTest: true, log: () => {} });
  assert.equal(route, 'wrapper');
  const wrapper = path.join(t.home, '.local/lib/golems/Golems Disk Keeper');
  assert.deepEqual(t.read(file).ProgramArguments, [wrapper, '-B', 'keeper.py']);
  assert.ok(readFileSync(wrapper, 'utf8').includes(t.program));
  assert.equal(existsSync(t.calls), false);
  assert.equal(existsSync(path.dirname(t.app)), false);
});

test('the VoiceLayer owner route builds a signed F5 app and refuses recordings backup', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup([]);
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  // Use a checked-in icon so this fixture does not depend on a VoiceBar installation.
  manifest.icons.voicebar = manifest.icons.golems;
  writeFileSync(t.env.JOB_APPS_MANIFEST, JSON.stringify(manifest));
  const f5 = t.render(f5Label, ['/bin/sh', '-c', 'exit 0']);
  const backup = t.render(backupLabel);
  const original = readFileSync(backup);
  const cli = path.join(here, 'job-app-program.mjs');
  const run = file => spawnSync(process.execPath, [cli, file, '--owner', 'voicelayer'], { env: t.env, encoding: 'utf8' });
  const refused = run(backup);
  assert.equal(refused.status, 1, refused.stderr);
  assert.match(refused.stderr, /voicelayer is not an enabled installer owner for com\.voicelayer\.recordings-backup/);
  assert.deepEqual(readFileSync(backup), original);
  const admitted = run(f5);
  assert.equal(admitted.status, 1, admitted.stderr);
  assert.match(admitted.stderr, /HOME is not the account home/);
  assert.equal(existsSync(path.join(t.home, 'Library')), false);
  // The CLI enforces account HOME. Exercise its implementation using the existing ad-hoc test seam.
  const opts = { env: t.env, owner: 'voicelayer', host: 'm1', adhocForTest: true, log: () => {} };
  assert.equal(programForInstall(f5, opts), 'app');
  const app = path.join(t.home, 'Library/Application Support/Golems/Jobs.noindex/F5 Key Remap (VoiceLayer).app');
  const launcher = path.join(app, 'Contents/MacOS/JobLauncher');
  assert.deepEqual(t.read(f5).ProgramArguments, [launcher, '-c', 'exit 0']);
  assert.deepEqual(t.read(f5).AssociatedBundleIdentifiers, [`${f5Label}.app`]);
  assert.equal(t.read(path.join(app, 'Contents/Info.plist')).JobLauncherProgram, '/bin/sh');
  assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', app]).status, 0);
});

test('a golems-installed job gets its app as argv[0] plus the association; a second install reuses the app', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup([job({ owner_installer: 'golems launchd/install-job.sh' })]);
  const logs = [];
  const opts = { env: t.env, host: 'test', accountHome: '/nonexistent-account', adhocForTest: true, log: m => logs.push(m) };
  const first = t.render();
  assert.equal(programForInstall(first, opts), 'app');
  const patched = t.read(first);
  assert.deepEqual(patched.ProgramArguments, [t.launcher, 'theo', 'best'], 'only argv[0] changes');
  assert.deepEqual(patched.AssociatedBundleIdentifiers, ['com.golems.stream-watcher.app']);
  assert.deepEqual(patched.EnvironmentVariables, { KEEP: 'yes' });
  assert.equal(patched.KeepAlive, true);
  const info = t.read(path.join(t.app, 'Contents/Info.plist'));
  assert.equal(info.JobLauncherProgram, t.program, 'the app targets the original program, never a wrapper');
  assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', t.app]).status, 0);
  // The launcher really runs the original program with the plist's arguments.
  assert.equal(spawnSync(t.launcher, ['theo']).status, 0);
  assert.equal(existsSync(path.join(t.home, '.local/lib/golems')), false, 'no sh wrapper written');
  const second = t.render();
  assert.equal(programForInstall(second, opts), 'app');
  assert.deepEqual(readFileSync(second), readFileSync(first), 'reinstall renders the same bytes');
  assert.match(logs.at(-1), /reused/);
  assert.equal(readFileSync(t.calls, 'utf8').trim().split('\n').length, 2, 'lsregister -f on each install');
  // An already-patched candidate is refused rather than double-wrapped.
  assert.throws(() => programForInstall(second, opts), /render from source/);
});

for (const owner of ['brainlayer', 'voicelayer', 'jobRadarCoach']) {
  test(`${owner} installer emits and reuses its signed launcher, preserving existing associations`, { skip: nativeReason, timeout: 60000 }, () => {
    const t = setup([job({ owner, owner_installer: `${owner} installer`, installer_emits_app: true })]);
    const opts = { env: t.env, owner, host: 'test', accountHome: '/nonexistent-account', adhocForTest: true, log: () => {} };
    const file = t.render();
    assert.equal(spawnSync('/usr/bin/plutil', ['-insert', 'AssociatedBundleIdentifiers', '-json', '["existing.owner"]', file]).status, 0);
    const before = t.read(file);
    assert.equal(programForInstall(file, opts), 'app');
    assert.deepEqual(t.read(file), { ...before, ProgramArguments: [t.launcher, ...before.ProgramArguments.slice(1)], AssociatedBundleIdentifiers: ['existing.owner', 'com.golems.stream-watcher.app'] });
    assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', t.app]).status, 0);
    assert.equal(spawnSync(t.launcher, ['forwarded']).status, 0);
    assert.equal(programForInstall(t.render(), opts), 'app');
  });
}

test('an explicit owner on an unlisted host refuses without changing the candidate or writing an app', { skip: nativeReason }, () => {
  const t = setup([job({ owner: 'brainlayer', owner_installer: 'brainlayer installer', installer_emits_app: true })]);
  const file = t.render(), before = readFileSync(file);
  assert.throws(() => programForInstall(file, { env: t.env, owner: 'brainlayer', host: 'unlisted', accountHome: '/nonexistent-account', adhocForTest: true }), /no app for host unlisted/);
  assert.deepEqual(readFileSync(file), before);
  assert.equal(existsSync(t.app), false);
  assert.equal(existsSync(t.calls), false);
  assert.equal(existsSync(path.join(t.home, '.local/lib/golems')), false);
});

test('jobs the manifest does not give to a golems installer keep the named wrapper', { skip: nativeReason, timeout: 60000 }, () => {
  for (const jobs of [[], [job({ owner_installer: 'brainlayer x', deferred: 'owner installer must emit the launcher' })], [job()]]) {
    const t = setup(jobs);
    const file = t.render();
    assert.equal(programForInstall(file, { env: t.env, host: 'test', accountHome: '/nonexistent-account', adhocForTest: true, log: () => {} }), 'wrapper');
    assert.equal(t.read(file).ProgramArguments[0], path.join(t.home, '.local/lib/golems/Golems Stream Watcher'));
    assert.equal(existsSync(t.app), false);
  }
});

test('a synthetic HOME without the test flag, or an unlisted host, keeps the wrapper (installer tests never sign)', { skip: nativeReason, timeout: 60000 }, () => {
  for (const [host, adhocForTest, reason] of [['test', false, /HOME is not the account home/], ['m1', true, /no app for host m1/]]) {
    const t = setup([job({ owner_installer: 'golems launchd/install-job.sh' })]);
    const logs = [];
    const file = t.render();
    assert.equal(programForInstall(file, { env: t.env, host, accountHome: '/nonexistent-account', adhocForTest, log: m => logs.push(m) }), 'wrapper');
    assert.match(logs.join('\n'), reason);
    assert.equal(existsSync(t.app), false);
  }
  const t = setup([job({ owner_installer: 'golems launchd/install-job.sh' })]);
  assert.throws(() => programForInstall(t.render(), { env: t.env, host: 'test', accountHome: t.home, adhocForTest: true }), /synthetic HOME/);
});

test('adopt-job-app refuses to hand-patch a golems-installed job (the next install would revert it); rollback still runs', { skip: nativeReason, timeout: 60000 }, () => {
  const t = setup([job({ owner_installer: 'golems launchd/install-job.sh' })]);
  const agents = path.join(t.home, 'Library/LaunchAgents'); mkdirSync(agents, { recursive: true });
  writeFileSync(path.join(agents, 'com.golems.stream-watcher.plist'), readFileSync(t.render()));
  const cli = path.join(here, 'adopt-job-app.mjs');
  const run = args => spawnSync(process.execPath, [cli, 'com.golems.stream-watcher', '--host', 'test', ...args], { encoding: 'utf8', env: t.env });
  const r = run(['--dry-run', '--adhoc-for-test']);
  assert.equal(r.status, 1);
  assert.match(r.stderr, /installed by launchd\/install-job\.sh; reinstall it through that installer/);
  const rb = run(['--rollback', '--dry-run']);
  assert.match(rb.stderr, /no backup/, 'rollback is not refused for ownership');
});
