import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync, spawn } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const scratch = path.resolve(here, '../docs.local/item17');
mkdirSync(scratch, { recursive: true });
const root = mkdtempSync(path.join(scratch, 'proof-'));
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
  writeFileSync(fake, `#!/bin/sh\nif [ "$1" = signal ]; then kill -TERM $$; fi\nif [ "$1" = wait ]; then\n trap 'echo relayed; exit 23' TERM INT HUP\n echo ready\n while :; do sleep 0.1; done\nfi\nprintf '%s\\n' "$@" "$JOB_TEST" "$PWD"\ncat\nexit 37\n`, { mode: 0o755 });
  const args = ['--label', 'com.example.native', '--name', 'Test & Job', '--program', fake, '--out', dir, '--adhoc-for-test'];
  const built = run(args); assert.equal(built.status, 0, built.stderr);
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
  const signalled = spawnSync(launcher, ['signal'], { encoding: 'utf8' });
  assert.equal(signalled.status, 128 + 15);
  const input = path.join(dir, 'source.plist');
  const original = { Label: 'com.example.native', ProgramArguments: [fake, 'x & y'], EnvironmentVariables: { KEEP: 'yes' }, StartInterval: 42, KeepAlive: false, Nested: { Program: 'unrelated' }, AssociatedBundleIdentifiers: ['old'] };
  const raw = JSON.stringify(original); writeFileSync(input, raw);
  const patched = run([...args, '--plist-patch', input]); assert.equal(patched.status, 0, patched.stderr);
  const patchFile = path.join(dir, 'printed.plist'); writeFileSync(patchFile, patched.stdout);
  assert.deepEqual(plist(patchFile), { ...original, ProgramArguments: [launcher, 'x & y'], AssociatedBundleIdentifiers: ['com.example.native.app'] });
  assert.equal(readFileSync(input, 'utf8'), raw);
  delete original.AssociatedBundleIdentifiers;
  writeFileSync(input, JSON.stringify(original));
  const absent = run([...args, '--plist-patch', input]); assert.equal(absent.status, 0, absent.stderr);
  writeFileSync(patchFile, absent.stdout);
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
