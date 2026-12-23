import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync, spawn } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, existsSync, copyFileSync, readdirSync, lstatSync, unlinkSync, rmdirSync, symlinkSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const scratch = path.resolve(here, '../docs.local/item17');
mkdirSync(scratch, { recursive: true });
const root = mkdtempSync(path.join(scratch, 'proof-'));
function cleanup(dir) {
  for (const name of readdirSync(dir)) {
    const file = path.join(dir, name);
    if (lstatSync(file).isDirectory()) cleanup(file); else unlinkSync(file);
  }
  rmdirSync(dir);
}
after(() => cleanup(root));
const cli = path.join(here, 'build-job-app.mjs');
const run = args => spawnSync(process.execPath, [cli, ...args], { encoding: 'utf8' });
const base = ['--label', 'com.example.job', '--name', 'Test & Job', '--program', '/bin/echo', '--out', root];
const nativeReason = process.platform !== 'darwin' ? 'macOS codesign/CoreFoundation required' : spawnSync('/usr/bin/xcrun', ['--find', 'clang']).status !== 0 ? 'Command Line Tools clang missing' : false;
for (const [name, args, reason] of [
  ['missing identity', base, /signing identity/],
  ['missing program flag', ['--label', 'com.example.job', '--name', 'Absent', '--out', root, '--adhoc-for-test'], /program must be an absolute/],
  ['relative program', [...base, '--program', 'relative', '--adhoc-for-test'], /absolute/],
  ['missing program file', [...base, '--program', path.join(root, 'absent'), '--adhoc-for-test'], /program/],
  ['ad-hoc via identity', [...base, '--sign', '-'], /adhoc-for-test/],
  ['unsafe name', [...base, '--name', '../escape', '--adhoc-for-test'], /invalid name/],
  ['bare interpreter', [...base, '--program', '/bin/sh', '--adhoc-for-test'], /bare interpreter.*--allow-interpreter/],
]) test(`refuses ${name}`, () => {
  const result = run(args);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, reason);
  assert.equal(existsSync(path.join(root, 'Test & Job.app')), false);
});

const plist = file => JSON.parse(spawnSync('/usr/bin/plutil', ['-convert', 'json', '-o', '-', '--', file], { encoding: 'utf8' }).stdout);
function signingFixture() {
  const dir = mkdtempSync(path.join(root, 'signing-'));
  const out = path.join(dir, 'apps');
  const icon = path.join(dir, 'fixture.icns');
  writeFileSync(icon, 'icon');
  const app = path.join(out, 'Test & Job.app');
  const launcher = path.join(app, 'Contents/MacOS/JobLauncher');
  const preload = path.join(here, '../scripts/tests/lib/fake-job-signing.mjs');
  const args = ['--label', 'com.example.job', '--name', path.basename(app, '.app'), '--program', '/bin/echo',
    '--out', out, '--icon', icon];
  const build = (version, failure = '', extra = []) => spawnSync(process.execPath,
    ['--import', preload, cli, ...args, ...extra,
      ...(extra.includes('--adhoc-for-test') || extra.includes('--sign') ? [] : ['--sign', 'synthetic'])], {
      encoding: 'utf8', env: { ...process.env, HOME: dir, TEST_BUILD: version, TEST_FAIL: failure },
    });
  const snapshot = () => readdirSync(app, { recursive: true }).sort()
    .map(name => [name, lstatSync(path.join(app, name)).isFile() ? readFileSync(path.join(app, name)) : null]);
  return { out, app, launcher, build, snapshot };
}

test('job signing failure leaves a clean output and identical arguments can retry', { skip: nativeReason }, () => {
  const { out, app, launcher, build } = signingFixture();
  const failed = build('first', 'sign');
  assert.equal(failed.status, 1);
  assert.match(failed.stderr, /synthetic signing failure/);
  const leftovers = readdirSync(out);
  const retry = build('first');
  assert.equal(retry.status, 0, retry.stderr);
  assert.deepEqual(leftovers, []);
  assert.deepEqual(readdirSync(out), [path.basename(app)]);
  assert.ok(retry.stdout.includes(JSON.stringify(launcher)));
  assert.equal(readFileSync(launcher, 'utf8'), 'first');
});

test('job signing and verification failures preserve the old app until a successful rebuild', { skip: nativeReason }, () => {
  const { out, app, launcher, build, snapshot } = signingFixture();
  const first = build('original');
  assert.equal(first.status, 0, first.stderr);
  const before = snapshot();
  for (const failure of ['sign', 'verify']) {
    const result = build('replacement', failure);
    assert.equal(result.status, 1);
    assert.match(result.stderr, failure === 'sign' ? /synthetic signing failure/ : /synthetic verification failure/);
    assert.deepEqual(snapshot(), before);
    assert.deepEqual(readdirSync(out), [path.basename(app)]);
  }
  const replacement = build('replacement');
  assert.equal(replacement.status, 0, replacement.stderr);
  assert.equal(readFileSync(launcher, 'utf8'), 'replacement');
  assert.equal(readFileSync(path.join(app, 'Contents/test-signature'), 'utf8'), 'replacement');
  assert.deepEqual(readdirSync(out), [path.basename(app)]);
});

test('job signing preserves a Developer ID app on signer changes and accepts the same signer', { skip: nativeReason }, () => {
  const { out, app, launcher, build, snapshot } = signingFixture();
  const first = build('original');
  assert.equal(first.status, 0, first.stderr);
  const before = snapshot();
  for (const extra of [['--adhoc-for-test'], ['--sign', 'other-team'], ['--sign', 'other-authority'], ['--sign', 'unknown']]) {
    const result = build('replacement', '', extra);
    assert.equal(result.status, 1, `expected refusal for ${extra.join(' ')}`);
    assert.match(result.stderr, /signing identity/);
    assert.deepEqual(snapshot(), before);
    assert.deepEqual(readdirSync(out), [path.basename(app)]);
  }
  // Another selector for the same signer should work.
  const replacement = build('replacement', '', ['--sign', 'alias']);
  assert.equal(replacement.status, 0, replacement.stderr);
  assert.equal(readFileSync(launcher, 'utf8'), 'replacement');
  assert.deepEqual(readdirSync(out), [path.basename(app)]);
});

test('job signing refuses a rebuild when neither signature identifies its signer', { skip: nativeReason }, () => {
  const { build, snapshot } = signingFixture();
  const args = ['--sign', 'unknown'];
  const first = build('original', '', args);
  assert.equal(first.status, 0, first.stderr);
  const before = snapshot();
  const result = build('replacement', '', args);
  assert.equal(result.status, 1);
  assert.match(result.stderr, /cannot determine signing identity/);
  assert.deepEqual(snapshot(), before);
});

test('job signing refuses to replace a different job or a symlink', { skip: nativeReason }, () => {
  const { out, app, launcher, build } = signingFixture();
  const first = build('original');
  assert.equal(first.status, 0, first.stderr);
  for (const extra of [['--program', '/bin/ls'], ['--label', 'com.example.other']]) {
    const result = build('replacement', '', extra);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /existing app metadata differs/);
  }
  const alias = path.join(out, 'Alias.app');
  symlinkSync(app, alias);
  const result = build('replacement', '', ['--name', 'Alias']);
  assert.equal(result.status, 1);
  assert.match(result.stderr, /symlink/);
  assert.ok(lstatSync(alias).isSymbolicLink());
  assert.equal(readFileSync(launcher, 'utf8'), 'original');
});

test('job signing never clobbers a destination created or replaced during verification', { skip: nativeReason }, () => {
  for (const rebuild of [false, true]) {
    const { out, app, build } = signingFixture();
    if (rebuild) {
      const first = build('original');
      assert.equal(first.status, 0, first.stderr);
    }
    const result = build('replacement', 'collision');
    assert.equal(result.status, 1);
    assert.match(result.stderr, rebuild ? /existing app changed/ : /publish job app/);
    assert.deepEqual(readdirSync(app), []);
    assert.deepEqual(readdirSync(out), [path.basename(app)]);
  }
});

test('native sealed bundle, execution, signals and print-only adoption', { skip: nativeReason, timeout: 30000 }, async () => {
  const dir = path.join(root, 'native'); mkdirSync(dir);
  const fake = path.join(dir, 'fake program');
  writeFileSync(fake, `#!/bin/sh\nif [ "$1" = signal ]; then kill -"$2" $$; fi\nif [ "$1" = wait ]; then\n trap 'echo relayed; exit 23' TERM INT HUP\n echo ready\n while :; do sleep 0.1; done\nfi\nprintf '%s\\n' "$@" "$JOB_TEST" "$PWD"\ncat\nexit 37\n`, { mode: 0o755 });
  const args = ['--label', 'com.example.native', '--name', 'Test & Job', '--program', fake, '--out', dir, '--adhoc-for-test'];
  const built = run(args); assert.equal(built.status, 0, built.stderr);
  assert.equal(readdirSync(dir).some(name => name.startsWith('.job-build-')), false);
  const app = path.join(dir, 'Test & Job.app');
  const launcher = path.join(app, 'Contents/MacOS/JobLauncher');
  const info = plist(path.join(app, 'Contents/Info.plist'));
  assert.equal(info.CFBundleIdentifier, 'com.example.native.app');
  assert.equal(info.CFBundleName, 'Test & Job'); assert.equal(info.CFBundleDisplayName, 'Test & Job');
  assert.equal(info.LSUIElement, true);
  const icon = readFileSync(path.join(app, 'Contents/Resources', info.CFBundleIconFile));
  assert.equal(icon.subarray(0, 4).toString(), 'icns');
  assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', app]).status, 0);
  const rebuilt = run(args);
  assert.equal(rebuilt.status, 0, rebuilt.stderr);
  const executed = spawnSync(launcher, ['one space', '$(no shell)', ''], { cwd: dir, env: { ...process.env, JOB_TEST: 'kept' }, input: 'stdin survives\n', encoding: 'utf8' });
  assert.equal(executed.status, 37, executed.stderr);
  assert.equal(executed.stdout, `one space\n$(no shell)\n\nkept\n${dir}\nstdin survives\n`);
  for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP']) {
    const child = spawn(launcher, ['wait']); let output = '';
    try {
      await new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(Error('no child readiness')), 5000);
        child.stdout.on('data', b => { output += b; if (output.includes('ready')) { clearTimeout(timer); resolve(); } });
        child.on('error', reject);
      });
      const ended = new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(Error(`${signal} not relayed`)), 5000);
        child.once('exit', code => { clearTimeout(timer); resolve(code); });
      });
      child.kill(signal); assert.equal(await ended, 23); assert.match(output, /relayed/);
    } finally { if (child.exitCode === null) child.kill('SIGKILL'); }
  }
  for (const signal of ['TERM', 'INT', 'HUP', 'KILL']) {
    const signalled = spawnSync(launcher, ['signal', signal], { encoding: 'utf8' });
    assert.equal(signalled.status, null); assert.equal(signalled.signal, `SIG${signal}`);
  }
  const input = path.join(dir, 'source.plist');
  const original = { Label: 'com.example.native', ProgramArguments: [fake, 'x & y'], EnvironmentVariables: { KEEP: 'yes' }, StartInterval: 42, KeepAlive: false, Nested: { Program: 'unrelated' }, AssociatedBundleIdentifiers: ['old'] };
  const raw = JSON.stringify(original); writeFileSync(input, raw);
  const patched = run([...args.filter(x => x !== '--adhoc-for-test'), '--plist-patch', input]); assert.equal(patched.status, 0, patched.stderr);
  const patchFile = path.join(dir, 'printed.plist'); writeFileSync(patchFile, patched.stdout);
  assert.deepEqual(plist(patchFile), { ...original, ProgramArguments: [launcher, 'x & y'], AssociatedBundleIdentifiers: ['old', 'com.example.native.app'] });
  assert.equal(readFileSync(input, 'utf8'), raw);
  delete original.AssociatedBundleIdentifiers;
  writeFileSync(input, JSON.stringify(original));
  const absent = run([...args, '--plist-patch', input]); assert.equal(absent.status, 0, absent.stderr);
  writeFileSync(patchFile, absent.stdout);
  assert.deepEqual(plist(patchFile).AssociatedBundleIdentifiers, ['com.example.native.app']);
  writeFileSync(input, absent.stdout);
  const twice = run([...args.filter(x => x !== '--adhoc-for-test'), '--plist-patch', input]);
  assert.equal(twice.status, 0, twice.stderr); writeFileSync(patchFile, twice.stdout);
  assert.deepEqual(plist(patchFile).AssociatedBundleIdentifiers, ['com.example.native.app']);
  for (const key of ['Program', 'BundleProgram']) {
    writeFileSync(input, JSON.stringify({ ...original, [key]: '/bin/echo' }));
    const refused = run([...args, '--plist-patch', input]);
    assert.notEqual(refused.status, 0); assert.match(refused.stderr, /overrides/);
  }
  // Native editing must preserve XML-only plist value types as well.
  const typed = absent.stdout.replace('</dict>', '<key>When</key><date>2026-01-01T00:00:00Z</date><key>Bytes</key><data>YWJj</data></dict>');
  writeFileSync(input, typed);
  const preserved = run([...args, '--plist-patch', input]); assert.equal(preserved.status, 0, preserved.stderr);
  assert.match(preserved.stdout, /<date>2026-01-01T00:00:00Z<\/date>/);
  assert.match(preserved.stdout, /YWJj/);
  const mismatch = run([...args, '--label', 'com.example.unrelated']);
  assert.notEqual(mismatch.status, 0, 'must refuse replacing another job');
  assert.match(mismatch.stderr, /existing app metadata differs/);
  // Metadata is covered by the signature, rather than a mutable sidecar.
  writeFileSync(path.join(app, 'Contents/Info.plist'), 'tampered');
  assert.notEqual(spawnSync('/usr/bin/codesign', ['--verify', '--strict', app]).status, 0);
});

for (const mode of ['edited plist', 'copied binary']) {
  test(`compiled target survives ${mode}`, { skip: nativeReason }, () => {
    const dir = path.join(root, mode); mkdirSync(dir);
    const target = path.join(dir, 'dedicated "quote" \\ café');
    writeFileSync(target, '#!/bin/sh\necho compiled-only\n', { mode: 0o755 });
    const result = run(['--label', 'com.example.sealed', '--name', 'Sealed', '--program', target, '--out', dir, '--adhoc-for-test']);
    assert.equal(result.status, 0, result.stderr);
    const app = path.join(dir, 'Sealed.app');
    let binary = path.join(app, 'Contents/MacOS/JobLauncher');
    let info = path.join(app, 'Contents/Info.plist');
    if (mode === 'copied binary') {
      const copy = path.join(dir, 'Copy/Contents/MacOS'); mkdirSync(copy, { recursive: true });
      copyFileSync(binary, path.join(copy, 'JobLauncher'));
      binary = path.join(copy, 'JobLauncher'); info = path.join(copy, '../Info.plist');
    }
    writeFileSync(info, '<?xml version="1.0"?><plist version="1.0"><dict><key>JobLauncherProgram</key><string>/usr/bin/whoami</string></dict></plist>');
    const executed = spawnSync(binary, [], { encoding: 'utf8' });
    assert.equal(executed.status, 0, executed.stderr);
    assert.equal(executed.stdout, 'compiled-only\n');
  });
}

test('explicit interpreter override warns', { skip: nativeReason }, () => {
  const dir = path.join(root, 'override');
  const result = run([...base, '--program', '/bin/sh', '--out', dir, '--adhoc-for-test', '--allow-interpreter']);
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stderr, /WARNING: bare interpreter.*NEVER grant/);
  assert.equal(readdirSync(dir).some(name => name.startsWith('.job-build-')), false);
});

test('interpreter symlink is refused by its resolved name', () => {
  const alias = path.join(root, 'dedicated-looking-alias'); symlinkSync('/bin/sh', alias);
  const result = run([...base, '--program', alias, '--adhoc-for-test']);
  assert.notEqual(result.status, 0); assert.match(result.stderr, /bare interpreter/);
});
test('failed icon conversion removes compiler scratch', { skip: nativeReason }, () => {
  const dir = path.join(root, 'failed-icon');
  const icon = path.join(root, 'broken.png'); writeFileSync(icon, 'not a PNG');
  const result = run([...base, '--out', dir, '--icon', icon, '--adhoc-for-test']);
  assert.notEqual(result.status, 0);
  assert.equal(readdirSync(dir).some(name => name.startsWith('.job-build-')), false);
});

test('env dispatcher and its alias are refused', () => {
  for (const program of ['/usr/bin/env', path.join(root, 'env-alias')]) {
    if (program !== '/usr/bin/env') symlinkSync('/usr/bin/env', program);
    const result = run([...base, '--program', program, '--adhoc-for-test']);
    assert.notEqual(result.status, 0); assert.match(result.stderr, /bare interpreter.*--allow-interpreter/);
  }
});
test('cleanup failure preserves and reports the original build error', async () => {
  const { withBuildCleanup } = await import('./build-job-app.mjs');
  const original = Error('original build failure');
  const secondary = Error('secondary cleanup failure');
  const messages = [];
  const saved = console.error;
  console.error = message => messages.push(message);
  try {
    assert.throws(() => withBuildCleanup('unused', () => { throw original; }, () => { throw secondary; }), error => error === original);
    assert.match(messages[0], /secondary cleanup failure.*original build failure/);
    assert.throws(() => withBuildCleanup('unused', () => 'built', () => { throw secondary; }), error => error === secondary);
  } finally { console.error = saved; }
});

// --for-host: build-only for another Mac whose program path does not exist here (synthetic paths only).
const hostManifest = path.join(root, 'for-host-manifest.json');
const hostJob = { label: 'com.example.remote', name: 'Remote Job (Example)', owner: 'example', icon: 'golems', hosts: ['m4', 'm1'], adopted: [], interpreter: true, privacy: 'not-scanned' };
writeFileSync(hostManifest, JSON.stringify({
  schema: 1, appsDir: '~/Library/Application Support/Golems/Jobs.noindex', backupsDir: '~/Library/Application Support/Golems Jobs/backups',
  signingIdentity: 'unused', hosts: { m4: { localHostName: 'a' }, m1: { localHostName: 'b' } }, icons: { golems: { repo: 'launchd/golems-mascot.png' } },
  jobs: [
    hostJob,
    { ...hostJob, label: 'com.example.m4only', name: 'M4 Only (Example)', hosts: ['m4'] },
    { ...hostJob, label: 'com.example.deferred', name: 'Deferred (Example)', deferred: 'not yet' },
    { ...hostJob, label: 'com.example.installer', name: 'Installer (Example)', owner: 'golems', owner_installer: 'golems launchd/install.sh' },
    { ...hostJob, label: 'com.example.loader', name: 'Loader (Example)', privacy: 'needs-loader' },
    { ...hostJob, label: 'com.example.plain', name: 'Plain (Example)', interpreter: false },
  ],
}));
const absentTarget = '/opt/remote-example/.example/venv/bin/python';
const runForHost = args => spawnSync(process.execPath, [cli, ...args], { encoding: 'utf8', env: { ...process.env, JOB_APPS_MANIFEST: hostManifest } });
const forHost = (out, extra = {}) => {
  const o = { '--label': hostJob.label, '--name': hostJob.name, '--program': absentTarget, '--out': out, '--for-host': 'm1', ...extra };
  return [...Object.entries(o).filter(([, v]) => v !== null).flat(), '--adhoc-for-test', '--allow-interpreter'];
};
test('--for-host builds a program path absent on this Mac, embeds it and records the target host; never adopts', { skip: nativeReason, timeout: 30000 }, () => {
  assert.equal(existsSync(absentTarget), false, 'synthetic target must be absent here');
  const dir = path.join(root, 'for-host');
  // Default mode still refuses the same path.
  const local = runForHost(forHost(dir, { '--for-host': null }));
  assert.notEqual(local.status, 0); assert.match(local.stderr, /program must be an existing executable file/);
  const built = runForHost(forHost(dir));
  assert.equal(built.status, 0, built.stderr);
  assert.match(built.stderr, /WARNING: bare interpreter/);
  assert.match(built.stdout, /Target host: m1 \(Info\.plist JobLauncherTargetHost\)/);
  assert.match(built.stdout, /Build only: copy the sealed app to m1/);
  assert.doesNotMatch(built.stdout, /Adoption: ProgramArguments/);
  const app = path.join(dir, `${hostJob.name}.app`);
  assert.equal(spawnSync('/usr/bin/codesign', ['--verify', '--strict', app]).status, 0);
  const info = plist(path.join(app, 'Contents/Info.plist'));
  assert.equal(info.CFBundleIdentifier, 'com.example.remote.app');
  assert.equal(info.JobLauncherProgram, absentTarget);
  assert.equal(info.JobLauncherTargetHost, 'm1');
  const strings = spawnSync('/usr/bin/strings', ['-a', path.join(app, 'Contents/MacOS/JobLauncher')], { encoding: 'utf8' }).stdout;
  assert.equal(strings.split('\n').filter(s => s === absentTarget).length, 2, 'compiled into both architectures');
  assert.equal(readdirSync(dir).some(name => name.startsWith('.job-build-')), false);
});
test('a default build records no target host', { skip: nativeReason, timeout: 30000 }, () => {
  const dir = path.join(root, 'default-no-host');
  const built = run([...base, '--out', dir, '--adhoc-for-test']);
  assert.equal(built.status, 0, built.stderr);
  assert.equal(Object.hasOwn(plist(path.join(dir, 'Test & Job.app/Contents/Info.plist')), 'JobLauncherTargetHost'), false);
  assert.match(built.stdout, /^Bundle identifier: com\.example\.job\.app\nAdoption: /);
});
for (const [name, extra, reason] of [
  ['relative path', { '--program': 'venv/bin/python' }, /literal absolute path/],
  ['.. component', { '--program': '/opt/remote-example/../other/bin/python' }, /literal absolute path/],
  ['double slash', { '--program': '/opt/remote-example//bin/python' }, /literal absolute path/],
  ['trailing slash', { '--program': '/opt/remote-example/bin/' }, /literal absolute path/],
  ['unknown host', { '--for-host': 'm9' }, /m9 is not a manifest host/],
  ['job not listed for the host', { '--label': 'com.example.m4only', '--name': 'M4 Only (Example)' }, /not listed for host m1/],
  ['label outside the manifest', { '--label': 'com.example.absent' }, /not in the job-apps manifest/],
  ['name differing from the manifest', { '--name': 'Other Name' }, /must be the manifest name/],
  ['deferred job', { '--label': 'com.example.deferred', '--name': 'Deferred (Example)' }, /is deferred: not yet/],
  ['installer-owned job', { '--label': 'com.example.installer', '--name': 'Installer (Example)' }, /emits its app itself/],
  ['job needing a protected loader', { '--label': 'com.example.loader', '--name': 'Loader (Example)' }, /protected loader first/],
  ['plist patch', { '--plist-patch': '/opt/remote-example/job.plist' }, /--for-host builds only/],
]) test(`--for-host refuses ${name}`, () => {
  const dir = path.join(root, `refused-${name.replace(/\W+/g, '-')}`);
  const result = runForHost(forHost(dir, extra));
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, reason);
  assert.equal(existsSync(dir), false, 'nothing created');
});
test('--for-host needs --allow-interpreter for a manifest interpreter job even when its name hides it', () => {
  const dir = path.join(root, 'for-host-hidden-interpreter');
  const args = forHost(dir, { '--program': '/opt/remote-example/bin/dedicated-name' }).filter(a => a !== '--allow-interpreter');
  const result = runForHost(args);
  assert.notEqual(result.status, 0); assert.match(result.stderr, /bare interpreter target requires --allow-interpreter/);
  const plain = runForHost(forHost(dir, { '--label': 'com.example.plain', '--name': 'Plain (Example)', '--program': '/opt/remote-example/bin/python3' }).filter(a => a !== '--allow-interpreter'));
  assert.notEqual(plain.status, 0); assert.match(plain.stderr, /bare interpreter/, 'an interpreter name is still caught');
  assert.equal(existsSync(dir), false);
});
