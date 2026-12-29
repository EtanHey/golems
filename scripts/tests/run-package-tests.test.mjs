// `bun run test` (scripts/run-package-tests.sh) takes a heavy slot on a Mac.
// Each case runs the repository's own `test` script with a fake bun, a fake uname, a
// scratch HOME and a scratch copy of the heavy-suite helper: the machine's slots and the
// real package suite are never touched.
import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const source = fileURLToPath(new URL('../../', import.meta.url));
const testScript = JSON.parse(readFileSync(join(source, 'package.json'), 'utf8')).scripts.test;
const which = name => process.env.PATH.split(':').map(dir => join(dir, name)).find(existsSync);
const HELPER = 'Gits/golems/.worktrees/hooks-live/scripts/hooks';
const DELETE_ONLY = `(delete) ${'0'.repeat(40)} refs/heads/gone ${'c'.repeat(40)}\n`;
const REAL_PUSH = `refs/heads/x ${'a'.repeat(40)} refs/heads/x ${'c'.repeat(40)}\n`;
// For Ctrl-C, keep the logged PID. On Linux a sleep forked between scans can
// outlive its shell and correctly be reported as a process without lineage.
const FAKE_BUN = `#!/bin/sh
printf '%s|%s|%s|%s\\n' "$$" "\${GOLEMS_HEAVY_SUITE_HELD:-}" "$*" "$( (ps -o pgid= -p $$ | tr -d ' ') 2>/dev/null)" >> "$RAN"
if [ "\${HANG:-}" = forever ]; then exec sleep 300; fi
if [ -n "$SLEEPER" ]; then
  exec python3 -c '
import os, signal, subprocess
# Keep the parent available to establish lineage and reap the child on both platforms.
for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, lambda *_: None)
child = subprocess.Popen(["sleep", "300"], start_new_session=True,
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    env={k: os.environ[k] for k in ("PATH", "GOLEMS_HEAVY_SUITE_ID")})
ready = os.environ["SLEEPER"]
with open(ready + ".new", "w") as f:
    f.write(str(child.pid))
os.replace(ready + ".new", ready)
child.wait()
'
fi
if [ -n "\${HANG:-}" ]; then while [ ! -f "$HANG" ]; do sleep 0.05; done; fi
exit "\${EXIT:-0}"
`;
const roots = [], started = [], fixtures = [];
after(() => {
  // A failed assertion must not leave a started run behind; an exited one is skipped.
  for (const run of started) if (!run.done) { try { process.kill(-run.child.pid, 'SIGKILL'); } catch {} }
  // A suite the helper started sits in its own session; a broken cleanup can leave it running.
  for (const f of fixtures) for (const row of f.ran()) {
    if (row.held && row.group > 1 && alive(row.pid)) { try { process.kill(-row.group, 'SIGKILL'); } catch {} }
  }
  for (const root of roots) rmSync(root, { recursive: true, force: true });
});

function fixture({ os = 'Darwin', helper = true, python = true } = {}) {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'package-slot-')));
  roots.push(root);
  const home = join(root, 'home'), repo = join(root, 'repo'), bin = join(root, 'bin');
  for (const dir of [home, bin, join(repo, 'scripts/ci'), join(repo, 'scripts/ratchet')]) mkdirSync(dir, { recursive: true });
  // Absent on the old code, where the script is a bare `bun test`.
  const runner = join(source, 'scripts/run-package-tests.sh');
  if (existsSync(runner)) copyFileSync(runner, join(repo, 'scripts/run-package-tests.sh'));
  writeFileSync(join(bin, 'uname'), `#!/bin/sh\necho ${os}\n`, { mode: 0o755 });
  writeFileSync(join(bin, 'bun'), FAKE_BUN, { mode: 0o755 });
  if (helper) {
    mkdirSync(join(home, HELPER), { recursive: true });
    for (const file of ['heavy-suite.py', 'heavy_queue.py', 'proc_identity.py']) copyFileSync(join(source, 'scripts/hooks', file), join(home, HELPER, file));
  }
  if (!python) for (const name of ['bash', 'sh', 'sleep']) symlinkSync(which(name), join(bin, name));
  const log = join(root, 'ran');
  // An allow-list: this process may itself run inside a heavy slot.
  const env = {
    PATH: python ? `${bin}:${process.env.PATH}` : bin, HOME: home, TMPDIR: root, RAN: log,
    GOLEMS_HEAVY_SUITE_SLOTS: '1', GOLEMS_HEAVY_MIN_FREE_GB: '0', GOLEMS_HEAVY_MAX_LOAD: '99999',
    GOLEMS_HEAVY_POLL_SECONDS: '0.02', GOLEMS_HEAVY_MAX_WAIT_SECONDS: '20',
  };
  const runs = file => existsSync(file) ? readFileSync(file, 'utf8').trim().split('\n').map(line => {
    const [pid, held, args, group] = line.split('|');
    return { pid: Number(pid), held, args, group: Number(group) };
  }) : [];
  const f = {
    root, repo, env, helper: join(home, HELPER, 'heavy-suite.py'),
    slot: join(home, '.local/state/golems/heavy-suite.slot0.lock'),
    ran: (file = log) => runs(file),
    run(command, { input = '', ...extra } = {}) {
      const result = spawnSync(command[0], command.slice(1), { cwd: repo, input, encoding: 'utf8', timeout: 60_000, env: { ...env, ...extra } });
      return { status: result.status, output: result.stdout + result.stderr };
    },
    start(command, extra = {}) {
      const child = spawn(command[0], command.slice(1), { cwd: repo, detached: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...env, ...extra } });
      const state = { child, output: '', done: false };
      started.push(state);
      for (const stream of [child.stdout, child.stderr]) stream.on('data', chunk => { state.output += chunk; });
      // A run that never ends fails its test instead of hanging the file.
      state.exit = new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error(`run did not exit: ${state.output}`)), 30_000);
        child.on('close', (code, signal) => { clearTimeout(timer); state.done = true; resolve({ code, signal }); });
      });
      return state;
    },
  };
  fixtures.push(f);
  return f;
}
// What `bun run test [args]` does: the package's test script through a shell, args appended.
const TEST = (...args) => ['sh', '-c', `${testScript} "$@"`, 'test', ...args];
const count = (text, pattern) => text.match(new RegExp(pattern, 'g'))?.length ?? 0;
async function until(condition, what) {
  for (const deadline = Date.now() + 30_000; !condition(); await new Promise(resolve => setTimeout(resolve, 20)))
    assert.ok(Date.now() < deadline, `timed out: ${what}`);
}
const alive = pid => { try { process.kill(pid, 0); return true; } catch { return false; } };

test('two runs with one slot go one after the other on a Mac, also with CI set', async () => {
  for (const extra of [{}, { CI: '1' }, { CI: 'true' }]) {
    const f = fixture(), release = join(f.root, 'release'), label = JSON.stringify(extra);
    const first = f.start(TEST(), { ...extra, HANG: release });
    await until(() => f.ran().length || first.done, `first start ${label}`);
    const second = f.start(TEST(), extra);
    await until(() => /WAIT slot=0/.test(second.output) || second.done, `second waits ${label}`);
    assert.equal(f.ran().length, 1, `the second run did not start while the slot was held ${label}`);
    writeFileSync(release, '');
    assert.equal((await first.exit).code, 0, first.output);
    assert.equal((await second.exit).code, 0, second.output);
    assert.equal(f.ran().length, 2, label);
    assert.ok(f.ran().every(row => row.held), `both ran inside a slot ${label}`);
    assert.match(f.ran()[0].args, /^test --no-env-file \.\/packages$/);
  }
});

test('a run inside a push that holds the slot reuses it instead of waiting for itself', () => {
  const f = fixture();
  copyFileSync(join(source, '.githooks/pre-push'), join(f.root, 'pre-push'));
  writeFileSync(join(f.repo, 'scripts/ratchet/pre-push.mjs'), '');
  writeFileSync(join(f.repo, 'scripts/ci/prepush-packages.mjs'), ''); // the install check, before any slot
  // A push whose own suite runs `bun run test`.
  writeFileSync(join(f.repo, 'scripts/ci/prepush-touched.sh'), `cat >/dev/null\n${testScript}\n`);
  // One slot and a short patience: waiting for itself would end in exit 75.
  const r = f.run(['bash', join(f.root, 'pre-push')], { input: REAL_PUSH, GOLEMS_HEAVY_MAX_WAIT_SECONDS: '3' });
  assert.equal(r.status, 0, r.output);
  assert.equal(count(r.output, 'SUITE START'), 1, r.output);
  assert.doesNotMatch(r.output, /WAIT|SKIP/);
  assert.equal(f.ran().length, 1, r.output);
});

test('an inherited pre-push flag never turns the suite into a delete-only skip', () => {
  for (const nested of [false, true]) {
    const f = fixture();
    const r = nested
      ? f.run(['python3', f.helper, '--', 'bash', '-c', `printf "%s\\n" "$1" | ${testScript}`, '_', DELETE_ONLY.trim()], { GOLEMS_HEAVY_PRE_PUSH: '1' })
      : f.run(TEST(), { input: DELETE_ONLY, GOLEMS_HEAVY_PRE_PUSH: '1' });
    assert.equal(r.status, 0, r.output);
    assert.doesNotMatch(r.output, /SKIP/, `nested=${nested}`);
    if (!nested) assert.equal(count(r.output, 'SUITE START .*slot=0'), 1, r.output);
    assert.equal(f.ran().length, 1, `nested=${nested}: ${r.output}`);
  }
});

test('a Mac without the helper or python3 prints the push hook\'s one line and still tests', () => {
  for (const options of [{ helper: false }, { python: false }]) {
    const f = fixture(options), r = f.run(TEST());
    assert.equal(r.status, 0, r.output);
    assert.equal(r.output, 'heavy-suite: helper missing; running unqueued\n', JSON.stringify(options));
    assert.equal(f.ran().length, 1);
    assert.ok(!existsSync(f.slot));
  }
});

test('Linux takes no slot, even with the helper installed', () => {
  const f = fixture({ os: 'Linux' }), r = f.run(TEST());
  assert.equal(r.status, 0, r.output);
  assert.equal(r.output, '');
  assert.deepEqual(f.ran().map(row => row.held), ['']);
  assert.ok(!existsSync(f.slot));
});

test('the suite\'s exit code and extra arguments come back unchanged on every path', () => {
  for (const options of [{}, { os: 'Linux' }, { helper: false }]) {
    const queued = !options.os && options.helper !== false;
    for (const code of ['1', '7', '42']) {
      const r = fixture(options).run(TEST(), { EXIT: code });
      assert.equal(r.status, Number(code), JSON.stringify(options) + r.output);
      assert.equal(count(r.output, `SUITE DONE .*exit=${code} `), queued ? 1 : 0, r.output);
    }
    const f = fixture(options), r = f.run(TEST('-t', 'alpha one'));
    assert.equal(r.status, 0, r.output);
    assert.equal(f.ran()[0].args, 'test --no-env-file ./packages -t alpha one');
  }
});

test('Ctrl-C accounts for a newly started sleeper outside the suite group', async () => {
  const f = fixture(), ready = join(f.root, 'sleeper');
  const run = f.start(TEST(), { SLEEPER: ready });
  try {
    await until(() => existsSync(ready) || run.done, 'sleeper started');
    assert.ok(existsSync(ready), run.output);
    const pid = Number(readFileSync(ready, 'utf8'));
    assert.ok(pid > 1 && alive(pid));
    process.kill(-run.child.pid, 'SIGINT');
    const stopped = await run.exit;
    assert.ok(stopped.code === 130 || stopped.signal === 'SIGINT', run.output);
    if (alive(pid)) {
      assert.match(run.output, /SUITE DONE .*exit=130 reason=cancelled cleanup=failed/);
      assert.ok(run.output.includes(`unattributed marker process (not signalled):${pid}`), run.output);
    } else {
      assert.match(run.output, /SUITE DONE .*exit=130 reason=cancelled cleanup=ok/);
    }
  } finally {
    if (existsSync(ready)) {
      const pid = Number(readFileSync(ready, 'utf8'));
      if (pid > 1 && alive(pid)) { try { process.kill(pid, 'SIGKILL'); } catch {} }
    }
  }
});

test('Ctrl-C stops a running suite and frees the slot; Ctrl-C while waiting starts nothing', async () => {
  const f = fixture();
  const running = f.start(TEST(), { HANG: 'forever' });
  await until(() => f.ran().length || running.done, 'suite start');
  const [{ pid }] = f.ran();
  const waiterLog = join(f.root, 'waiter-ran');
  const waiting = f.start(TEST(), { RAN: waiterLog });
  await until(() => /WAIT slot=0/.test(waiting.output) || waiting.done, 'waiter notice');
  // The terminal sends SIGINT to the whole foreground process group.
  process.kill(-waiting.child.pid, 'SIGINT');
  const waited = await waiting.exit;
  assert.ok(waited.code === 130 || waited.signal === 'SIGINT', JSON.stringify(waited) + waiting.output);
  assert.deepEqual(f.ran(waiterLog), []);
  assert.ok(alive(pid), 'the other run is untouched');
  process.kill(-running.child.pid, 'SIGINT');
  const stopped = await running.exit;
  assert.ok(stopped.code === 130 || stopped.signal === 'SIGINT', JSON.stringify(stopped) + running.output);
  await until(() => !alive(pid), 'suite process exit');
  assert.match(running.output, /SUITE DONE .*exit=130 reason=cancelled cleanup=ok/);
  const again = f.run(TEST());
  assert.equal(again.status, 0, again.output);
  assert.doesNotMatch(again.output, /WAIT/, 'the slot is free again');
});
