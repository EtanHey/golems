// `bun run test` (scripts/run-package-tests.sh) takes a heavy slot on a Mac.
// Each case runs the repository's real test command, bun and heavy-suite helper on a tiny
// package suite in a scratch HOME, so the machine's own slots are never touched.
import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const source = fileURLToPath(new URL('../../', import.meta.url));
const testCommand = JSON.parse(readFileSync(join(source, 'package.json'), 'utf8')).scripts.test;
const bun = spawnSync('bun', ['--print', 'process.execPath'], { encoding: 'utf8' }).stdout.trim();
const which = name => process.env.PATH.split(':').map(dir => join(dir, name)).find(existsSync);
const HELPER = 'Gits/golems/.worktrees/hooks-live/scripts/hooks';
const DELETE_ONLY = `(delete) ${'0'.repeat(40)} refs/heads/gone ${'c'.repeat(40)}\n`;
const REAL_PUSH = `refs/heads/x ${'a'.repeat(40)} refs/heads/x ${'c'.repeat(40)}\n`;
const roots = [], started = [];
after(() => {
  // A failed assertion must not leave a started run behind; an exited one is skipped.
  for (const run of started) if (!run.done) { try { process.kill(-run.child.pid, 'SIGKILL'); } catch {} }
  for (const root of roots) rmSync(root, { recursive: true, force: true });
});

function fixture({ os = 'Darwin', helper = true, python = true } = {}) {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'package-slot-')));
  roots.push(root);
  const home = join(root, 'home'), repo = join(root, 'repo'), bin = join(root, 'bin');
  for (const dir of [home, bin, join(repo, 'scripts/ci'), join(repo, 'scripts/ratchet'), join(repo, 'packages/a')]) mkdirSync(dir, { recursive: true });
  writeFileSync(join(repo, 'package.json'), JSON.stringify({ scripts: { test: testCommand } }));
  writeFileSync(join(repo, '.env'), 'FIXTURE_SECRET=leaked\n');
  // Absent on the old code, where the command is a bare `bun test`.
  const runner = join(source, 'scripts/run-package-tests.sh');
  if (existsSync(runner)) copyFileSync(runner, join(repo, 'scripts/run-package-tests.sh'));
  writeFileSync(join(repo, 'packages/a/a.test.ts'), `import { test } from 'bun:test';
import { appendFileSync, existsSync } from 'node:fs';
const { RAN, HANG, EXIT, FIXTURE_SECRET, GOLEMS_HEAVY_SUITE_HELD: held } = process.env;
const ran = (name: string) => appendFileSync(RAN!, JSON.stringify({ name, pid: process.pid, held, secret: FIXTURE_SECRET }) + '\\n');
test('alpha one', async () => {
  ran('alpha one');
  if (EXIT) process.exit(Number(EXIT));
  while (HANG && !existsSync(HANG)) await Bun.sleep(20);
}, 60_000);
test('beta two', () => ran('beta two'));
`);
  writeFileSync(join(bin, 'uname'), `#!/bin/sh\necho ${os}\n`, { mode: 0o755 });
  if (helper) {
    mkdirSync(join(home, HELPER), { recursive: true });
    for (const file of ['heavy-suite.py', 'heavy_queue.py', 'proc_identity.py']) copyFileSync(join(source, 'scripts/hooks', file), join(home, HELPER, file));
  }
  // The real binary: a version-manager shim would set itself up again in the scratch HOME.
  symlinkSync(bun, join(bin, 'bun'));
  if (!python) for (const name of ['bash', 'sh']) symlinkSync(which(name), join(bin, name));
  const log = join(root, 'ran');
  // An allow-list: this process may itself run inside a heavy slot.
  const env = {
    PATH: python ? `${bin}:${process.env.PATH}` : bin, HOME: home, TMPDIR: root, RAN: log,
    GOLEMS_HEAVY_SUITE_SLOTS: '1', GOLEMS_HEAVY_MIN_FREE_GB: '0', GOLEMS_HEAVY_MAX_LOAD: '99999',
    GOLEMS_HEAVY_POLL_SECONDS: '0.02', GOLEMS_HEAVY_MAX_WAIT_SECONDS: '20',
  };
  return {
    root, home, repo, env, helper: join(home, HELPER, 'heavy-suite.py'),
    slot: join(home, '.local/state/golems/heavy-suite.slot0.lock'),
    ran: () => existsSync(log) ? readFileSync(log, 'utf8').trim().split('\n').map(line => JSON.parse(line)) : [],
    run(command, { input = '', ...extra } = {}) {
      const result = spawnSync(command[0], command.slice(1), { cwd: repo, input, encoding: 'utf8', timeout: 60_000, env: { ...env, ...extra } });
      return { status: result.status, output: result.stdout + result.stderr };
    },
    start(command, extra = {}) {
      const child = spawn(command[0], command.slice(1), { cwd: repo, detached: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...env, ...extra } });
      const state = { child, output: '', done: false };
      started.push(state);
      for (const stream of [child.stdout, child.stderr]) stream.on('data', chunk => { state.output += chunk; });
      state.exit = new Promise(resolve => child.on('close', (code, signal) => { state.done = true; resolve({ code, signal }); }));
      return state;
    },
  };
}
const TEST = [bun, 'run', 'test'];
const count = (text, pattern) => text.match(new RegExp(pattern, 'g'))?.length ?? 0;
const names = f => f.ran().map(row => row.name);
async function until(condition, what) {
  for (const deadline = Date.now() + 30_000; !condition(); await new Promise(resolve => setTimeout(resolve, 20)))
    assert.ok(Date.now() < deadline, `timed out: ${what}`);
}
const alive = pid => { try { process.kill(pid, 0); return true; } catch { return false; } };

test('a Mac run takes a slot in the push hook\'s own namespace, with CI set too', () => {
  for (const extra of [{}, { CI: 'true' }]) {
    const f = fixture(), r = f.run(TEST, extra);
    assert.equal(r.status, 0, r.output);
    assert.equal(count(r.output, 'SUITE START .*slot=0'), 1, r.output);
    assert.match(r.output, /SUITE DONE .*exit=0 .*cleanup=ok/);
    assert.deepEqual(names(f), ['alpha one', 'beta two']);
    assert.ok(f.ran()[0].held, 'the suite ran inside the slot');
    assert.equal(JSON.parse(readFileSync(f.slot, 'utf8')).state, 'done');
  }
});

test('it waits while every slot is busy, then runs', async () => {
  const f = fixture(), release = join(f.root, 'release');
  const holder = f.start(['python3', f.helper, '--', 'bash', '-c', 'while [ ! -f "$1" ]; do sleep 0.05; done', '_', release]);
  await until(() => holder.output.includes('SUITE START') || holder.done, 'holder start');
  const waiter = f.start(TEST);
  await until(() => /WAIT slot=0/.test(waiter.output) || waiter.done, 'waiter notice');
  const early = names(f);
  writeFileSync(release, '');
  const result = await waiter.exit;
  assert.deepEqual(early, [], 'no test ran while the slot was held');
  assert.match(waiter.output, /WAIT slot=0/);
  assert.equal(result.code, 0, waiter.output);
  assert.deepEqual(names(f), ['alpha one', 'beta two']);
  assert.equal((await holder.exit).code, 0);
});

test('the real push hook reuses its own slot and really runs the suite', () => {
  const f = fixture();
  copyFileSync(join(source, '.githooks/pre-push'), join(f.root, 'pre-push'));
  writeFileSync(join(f.repo, 'scripts/ratchet/pre-push.mjs'), '');
  writeFileSync(join(f.repo, 'scripts/ci/prepush-touched.sh'), 'exit 0\n');
  // One slot and a short patience: waiting for itself would end in exit 75.
  const r = f.run(['bash', join(f.root, 'pre-push')], { input: REAL_PUSH, GOLEMS_HEAVY_MAX_WAIT_SECONDS: '5' });
  assert.equal(r.status, 0, r.output);
  assert.equal(count(r.output, 'SUITE START'), 1, r.output);
  assert.doesNotMatch(r.output, /WAIT|SKIP/);
  assert.deepEqual(names(f), ['alpha one', 'beta two']);
  assert.equal(f.ran()[0].secret, undefined, '--no-env-file still applies');
});

test('an inherited pre-push flag never turns the suite into a delete-only skip', () => {
  for (const nested of [false, true]) {
    const f = fixture();
    const r = nested
      ? f.run(['python3', f.helper, '--', 'bash', '-c', 'printf "%s\\n" "$1" | "$2" run test', '_', DELETE_ONLY.trim(), bun], { GOLEMS_HEAVY_PRE_PUSH: '1' })
      : f.run(TEST, { input: DELETE_ONLY, GOLEMS_HEAVY_PRE_PUSH: '1' });
    assert.equal(r.status, 0, r.output);
    assert.equal(count(r.output, 'SUITE START'), 1, r.output);
    assert.deepEqual(names(f), ['alpha one', 'beta two'], `nested=${nested}: ${r.output}`);
  }
});

test('a stale or forged slot marker is refused, not trusted', () => {
  const id = 'ab'.repeat(16);
  for (const extra of [
    { GOLEMS_HEAVY_SUITE_HELD: '999999', GOLEMS_HEAVY_SUITE_ID: id },
    { GOLEMS_HEAVY_SUITE_HELD: String(process.pid), GOLEMS_HEAVY_SUITE_ID: id },
    { GOLEMS_HEAVY_SUITE_HELD: '1' },
  ]) {
    const f = fixture(), r = f.run(TEST, extra);
    assert.equal(r.status, 75, r.output);
    assert.match(r.output, /unverified nested admission; refusing START/);
    assert.deepEqual(names(f), []);
  }
});

test('a Mac without the helper or without python3 says which, and still tests', () => {
  for (const [options, line] of [
    [{ helper: false }, /^heavy-suite: helper missing; running unqueued \(no .*heavy-suite\.py\)$/m],
    [{ python: false }, /^heavy-suite: python3 missing; running unqueued$/m],
  ]) {
    const f = fixture(options), r = f.run(TEST);
    assert.equal(r.status, 0, r.output);
    assert.match(r.output, line);
    assert.equal(count(r.output, 'heavy-suite:'), 1, r.output);
    assert.deepEqual(names(f), ['alpha one', 'beta two']);
    assert.equal(f.run(TEST, { EXIT: '7' }).status, 7, 'an unqueued failure still fails');
  }
});

test('Linux runs the suite directly, even with the helper installed', () => {
  const f = fixture({ os: 'Linux' }), r = f.run(TEST);
  assert.equal(r.status, 0, r.output);
  assert.doesNotMatch(r.output, /heavy-suite/);
  assert.deepEqual(names(f), ['alpha one', 'beta two']);
  assert.ok(!existsSync(f.slot));
});

test('exit codes and extra arguments pass through on both paths', () => {
  for (const os of ['Darwin', 'Linux']) {
    assert.equal(fixture({ os }).run(TEST, { EXIT: '7' }).status, 7, os);
    const f = fixture({ os }), r = f.run([...TEST, '--timeout', '9000', '-t', 'alpha one']);
    assert.equal(r.status, 0, r.output);
    assert.deepEqual(names(f), ['alpha one'], os);
    assert.equal(count(r.output, 'SUITE START'), os === 'Darwin' ? 1 : 0, 'a filtered run queues as well');
  }
});

test('Ctrl-C stops a running suite and frees the slot; Ctrl-C while waiting starts nothing', async () => {
  const f = fixture();
  const running = f.start(TEST, { HANG: join(f.root, 'never') });
  await until(() => names(f).length || running.done, 'suite start');
  const [{ pid }] = f.ran();
  const waiting = f.start(TEST, { RAN: join(f.root, 'waiter-ran') });
  await until(() => /WAIT slot=0/.test(waiting.output) || waiting.done, 'waiter notice');
  // The terminal sends SIGINT to the whole foreground process group.
  process.kill(-waiting.child.pid, 'SIGINT');
  const waited = await waiting.exit;
  assert.ok(waited.code === 130 || waited.signal === 'SIGINT', JSON.stringify(waited) + waiting.output);
  assert.ok(!existsSync(join(f.root, 'waiter-ran')));
  assert.ok(alive(pid), 'the other run is untouched');
  process.kill(-running.child.pid, 'SIGINT');
  const stopped = await running.exit;
  assert.ok(stopped.code === 130 || stopped.signal === 'SIGINT', JSON.stringify(stopped) + running.output);
  await until(() => !alive(pid), 'suite process exit');
  assert.match(running.output, /SUITE DONE .*exit=130 reason=cancelled cleanup=ok/);
  assert.equal(f.run(TEST).status, 0, 'the slot is free again');
});
