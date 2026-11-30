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
  assert.notEqual(run(args).status, 0, 'must refuse replacing an existing app');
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
