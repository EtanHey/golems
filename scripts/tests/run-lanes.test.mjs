import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { availableParallelism, tmpdir } from 'node:os';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const runner = fileURLToPath(new URL('../ci/run-lanes.mjs', import.meta.url));
const lanes = Math.min(4, availableParallelism());
const unit = (name, script) => ({ name, seconds: 2, command: ['sh', '-c', script, name] });

function run(units, args = [], preload = '', quietLanes, timeout = 45000) {
  const dir = mkdtempSync(join(tmpdir(), 'lane-test-'));
  after(() => rmSync(dir, { recursive: true, force: true }));
  const path = join(dir, 'manifest.json');
  writeFileSync(path, JSON.stringify({ units, ownHome: true, timeoutSeconds: 30, quietLanes }));
  const flags = [];
  if (preload) {
    writeFileSync(join(dir, 'clock.mjs'), preload);
    flags.push('--import', join(dir, 'clock.mjs'));
  }
  const result = spawnSync(process.execPath, [...flags, runner, path, ...args], {
    encoding: 'utf8', timeout, killSignal: 'SIGKILL',
    env: { PATH: process.env.PATH, DIR: dir, TMPDIR: dir, COUNT: String(lanes) },
  });
  // A runner killed by the outer deadline cannot clean up its detached unit.
  const group = join(dir, 'fixture-group');
  if (result.error?.code === 'ETIMEDOUT' && existsSync(group)) {
    const pid = Number(readFileSync(group, 'utf8'));
    assert.ok(Number.isSafeInteger(pid) && pid > 1);
    try {
      process.kill(-pid, 'SIGKILL');
      assert.fail('runner left the fixture group alive');
    } catch (error) {
      if (error.code !== 'ESRCH') throw error;
    }
  }
  assert.ifError(result.error);
  return { ...result, dir };
}

// The runner arms each deadline synchronously after spawn. Only the hanging
// fixture writes to stderr, after its files or background helper are ready.
const timeoutOnReady = `
  import cp from 'node:child_process';
  import { syncBuiltinESMExports } from 'node:module';
  const spawn = cp.spawn, real = setTimeout;
  let child;
  cp.spawn = (...args) => child = spawn(...args);
  syncBuiltinESMExports();
  globalThis.setTimeout = (fn, ms) => {
    if (ms !== 30000) return real(fn, ms);
    child.stderr.once('data', fn);
  };
`;

for (const [mode, action] of Object.entries({
  success: 'exit 0', failure: 'exit 7', cancel: 'kill -TERM "$PPID"; sleep 30',
  timeout: 'echo ready >&2; sleep 30',
})) {
  test('unit directories disappear after ' + mode, () => {
    const r = run([unit(mode, `
      printf '%s\\n' "$TMPDIR" "$HOME" > "$DIR/paths"
      echo evidence
      echo data > "$TMPDIR/file"
      echo data > "$HOME/file"
      ${action}
    `)], [], mode === 'timeout' ? timeoutOnReady : '');
    assert.equal(r.status, mode === 'success' ? 0 : 1, r.stderr);
    assert.match(r.stdout, /evidence/);
    if (mode === 'timeout') assert.match(r.stderr, /timed out/);
    const paths = readFileSync(join(r.dir, 'paths'), 'utf8').trim().split('\n');
    assert.equal(paths.length, 2);
    assert.deepEqual(paths.filter(path => existsSync(path)), []);
  });
}

test('only the opted-out unit keeps the caller home and both get private temp directories', () => {
  const r = run([
    { ...unit('caller', 'test "$HOME" = "$DIR" && test "$TMPDIR" != "$DIR"'), ownHome: false },
    unit('neighbor', 'test -d "$HOME" && test "$HOME" != "$DIR" && test "$TMPDIR" != "$DIR"'),
  ], [], 'process.env.HOME = process.env.DIR;');
  assert.equal(r.status, 0, r.stderr);
});

test('unit ownHome only accepts false', () => {
  for (const ownHome of [true, null, 0, 'false'])
    assert.match(run([{ ...unit('bad', 'true'), ownHome }], ['--check']).stderr, /Invalid ownHome/);
});

test('unit cleanup warns once and continues after a removal error', () => {
  const r = run([unit('sample', 'echo "$HOME" > "$DIR/home"')], [], `
    import fs from 'node:fs';
    import { syncBuiltinESMExports } from 'node:module';
    const remove = fs.rmSync;
    fs.rmSync = (path, options) => {
      if (path.includes('/checks-')) throw new Error('fixture removal error');
      remove(path, options);
    };
    syncBuiltinESMExports();
  `);
  assert.equal(r.status, 0);
  assert.match(r.stderr.trim(), /^sample: .*fixture removal error$/);
  const [, leftover] = /cannot remove (.+): fixture removal error/.exec(r.stderr);
  assert.ok(leftover.startsWith(join(r.dir, 'checks-')) && existsSync(leftover));
  assert.ok(!existsSync(readFileSync(join(r.dir, 'home'), 'utf8').trim()));
});

for (const phase of ['exit', 'timeout']) {
  test('unit stop error on ' + phase + ' keeps the summary', () => {
    const r = run([unit('sample', 'true')], [], `
      process.kill = () => { throw new Error('fixture stop error'); };
      if ('${phase}' === 'timeout') {
        const real = setTimeout;
        globalThis.setTimeout = (fn, ms) => ms === 30000 ? queueMicrotask(fn) : real(fn, ms);
      }
    `);
    assert.equal(r.status, phase === 'timeout' ? 1 : 0, r.stderr);
    assert.match(r.stderr, /sample: Failed to stop process group \d+: fixture stop error/);
    assert.equal(r.stderr.match(/fixture stop error/g).length, phase === 'timeout' ? 2 : 1);
    if (phase === 'timeout') assert.match(r.stderr, /timed out/);
    assert.match(r.stdout, /checks: units=1/);
  });
}

test('timeout survives a failed first group stop while a helper holds both pipes', () => {
  const result = run([unit('stuck', `
    printf '%s\\n' "$TMPDIR" "$HOME" > "$DIR/paths"
    sleep 30 &
    echo ready
    wait
  `)], [], `
    import cp from 'node:child_process';
    import { writeFileSync } from 'node:fs';
    import { syncBuiltinESMExports } from 'node:module';
    const spawn = cp.spawn, kill = process.kill, timer = setTimeout;
    let expire;
    globalThis.setTimeout = (fn, ms) => {
      if (ms === 30000) expire = fn;
      else return timer(fn, ms);
    };
    cp.spawn = (...args) => {
      const child = spawn(...args);
      writeFileSync(process.env.DIR + '/fixture-group', String(child.pid));
      child.once('exit', (_, signal) => console.error('leader exited:', signal));
      child.stdout.once('data', () => {
        process.kill = (pid, signal) => {
          if (pid !== -child.pid || signal !== 'SIGKILL') return kill(pid, signal);
          process.kill = kill;
          throw new Error('first stop failed');
        };
        expire();
      });
      return child;
    };
    syncBuiltinESMExports();
  `, undefined, 8000);
  assert.equal(result.status, 1, result.stderr);
  assert.match(result.stderr, /stuck: Failed to stop process group \d+: first stop failed/);
  assert.match(result.stderr, /leader exited: SIGKILL/);
  assert.doesNotMatch(result.stderr, /leftover child kept the output open/);
  assert.match(result.stderr, /FAIL stuck: timed out after 30s/);
  assert.match(result.stderr, /Failed suites: stuck$/m);
  assert.match(result.stdout, /checks: units=1/);
  const paths = readFileSync(join(result.dir, 'paths'), 'utf8').trim().split('\n');
  assert.equal(paths.length, 2);
  assert.deepEqual(paths.filter(path => existsSync(path)), []);
});

test('longest units meet at a barrier, output stays whole and exclusive work runs last', () => {
  const script = `
    cd "$DIR" || exit 1
    echo "+ $0 $HOME $TMPDIR" >> events
    echo "start $0"
    touch "ready-$0"
    for i in $(seq 1 "$COUNT"); do
      until test -f "ready-$i"; do sleep 0.05; done
    done
    echo "end $0"
    echo "- $0" >> events
  `;
  const units = Array.from({ length: lanes }, (_, i) => unit(String(i + 1), script));
  units.unshift({ ...unit('short', script), seconds: 1 });
  for (const name of ['only', 'last']) units.unshift({ ...unit(name, script), alone: 'exclusive' });
  const r = run(units);
  assert.equal(r.status, 0, r.stderr);
  const events = readFileSync(join(r.dir, 'events'), 'utf8').trim().split('\n');
  const homes = new Set(), temps = new Set(), active = new Set();
  let peak = 0;
  for (const [i, event] of events.entries()) {
    const [action, name, home, temp] = event.split(' ');
    if (action === '-') { assert.ok(active.delete(name)); continue; }
    if (['only', 'last'].includes(name)) {
      assert.ok(i >= (lanes + 1) * 2);
      assert.equal(active.size, 0);
    }
    if (name === 'short') assert.ok(i > lanes);
    active.add(name);
    peak = Math.max(peak, active.size);
    homes.add(home);
    temps.add(temp);
    assert.ok(r.stdout.includes(`=== ${name} ===\nstart ${name}\nend ${name}\n`));
  }
  assert.equal(peak, lanes);
  assert.equal(homes.size, units.length);
  assert.equal(temps.size, units.length);
  assert.match(r.stdout.trim(), new RegExp('checks: units=' + units.length + ' lanes=' + lanes + ' sum=[0-9]+s elapsed=[0-9]+s$'));
});

test('unit seconds appear on one line sorted by measured duration', () => {
  const result = run(['short', 'long'].map(name => ({ ...unit(name, 'true'), alone: 'serial' })), [], `
    const times = [0, 0, 1250, 1250, 4750, 4750];
    Object.defineProperty(performance, 'now', { value: () => times.shift() });
  `);
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /^unit seconds: long=3\.50 short=1\.25$/m);
});

test('quiet units join the last pool unit then overlap in pairs before exclusive work', () => {
  const meet = `
    cd "$DIR" || exit 1
    touch "$0"
    until test -f first && test -f second; do sleep 0.05; done
  `;
  const quiet = 'short deadline';
  const r = run([
    { ...unit('exclusive', 'true'), alone: 'shared', seconds: 10 },
    { ...unit('short', 'true'), quiet, seconds: 3 },
    { ...unit('second', meet), quiet, seconds: 4 },
    { ...unit('first', meet), quiet, seconds: 5 },
    unit('tail', 'until test -f "$DIR/first"; do sleep 0.05; done'),
    ...['a', 'b', 'c', 'queued'].map(name => unit(name, 'true')),
  ], [], `
    import os from 'node:os';
    import cp from 'node:child_process';
    import { appendFileSync } from 'node:fs';
    import { syncBuiltinESMExports } from 'node:module';
    os.availableParallelism = () => 4;
    // Observe actual spawn/close order, including children scheduled before
    // the OS gives them time to execute their first instruction.
    const spawn = cp.spawn;
    cp.spawn = (...args) => {
      const child = spawn(...args);
      const record = sign => appendFileSync(process.env.DIR + '/events', sign + args[1].at(-1) + ' ');
      record('+');
      child.on('close', () => record('-'));
      return child;
    };
    syncBuiltinESMExports();
  `);
  assert.equal(r.status, 0, r.stderr);
  const events = readFileSync(join(r.dir, 'events'), 'utf8').trim().split(' ');
  const starts = events.filter(event => event.startsWith('+'));
  assert.deepEqual(starts, ['+tail', '+a', '+b', '+c', '+queued', '+first', '+second', '+short', '+exclusive']);
  const active = new Set();
  for (const event of events) {
    const name = event.slice(1);
    if (event === '+first') assert.deepEqual([...active], ['tail']);
    if (event === '+second') assert.deepEqual([...active], ['first']);
    if (event[0] === '+') active.add(name);
    else assert.ok(active.delete(name));
    if (['first', 'second', 'short'].some(n => active.has(n))) assert.ok(active.size <= 2);
  }
  assert.deepEqual(events.slice(-2), ['+exclusive', '-exclusive']);
  assert.equal(active.size, 0);
});

test('quiet limits reject invalid counts and misplaced pair restrictions', () => {
  const task = unit('sample', 'true');
  for (const n of [null, '3', 2.5, 0, 4])
    assert.match(run([task], ['--check'], '', n).stderr, /Invalid quietLanes/);
  for (const extra of [{ pairOnly: true }, { quiet: 'deadline', pairOnly: 1 }])
    assert.match(run([{ ...task, ...extra }], ['--check']).stderr, /Invalid pairOnly/);
});

test('quiet limits cap actual simultaneous children and protect pairs through close', () => {
  const tasks = Array.from({ length: 7 }, (_, i) => ({
    ...unit(String(i), 'true'), quiet: 'deadline', ...(i < 3 ? { pairOnly: true } : {}),
  }));
  for (const [cores, count, expected] of [[4, undefined, 2], [4, 3, 3], [3, 3, 2], [2, 3, 1], [1, 3, 1]]) {
    const result = run(tasks, [], `
      import os from 'node:os';
      import cp from 'node:child_process';
      import { syncBuiltinESMExports } from 'node:module';
      os.availableParallelism = () => ${cores};
      const spawn = cp.spawn;
      let active = 0;
      cp.spawn = (...args) => {
        const child = spawn(...args);
        console.log('start', args[1].at(-1), ++active);
        child.on('close', () => active--);
        return child;
      };
      syncBuiltinESMExports();
    `, count);
    assert.equal(result.status, 0, result.stderr);
    const starts = [...result.stdout.matchAll(/^start (\d+) (\d+)$/gm)];
    assert.deepEqual(starts.map(m => Number(m[1])), [3, 4, 5, 6, 0, 1, 2]);
    assert.equal(Math.max(...starts.map(m => Number(m[2]))), expected);
    assert.ok(starts.slice(-3).every(m => Number(m[2]) <= 2));
  }
});

test('all failures reach the summary including a hanging process group', () => {
  const r = run([unit('bad', 'exit 7'), unit('dead', 'kill -TERM $$'),
    { ...unit('missing', ''), command: ['no-such-lane-executable'] },
    unit('hang', 'sleep 60 & echo ready >&2; wait')], [], timeoutOnReady);
  assert.equal(r.status, 1);
  const summary = r.stderr.trim().split('\n').at(-1);
  for (const name of ['bad', 'dead', 'missing', 'hang']) assert.ok(summary.includes(name), r.stderr);
  assert.match(r.stderr, /bad: exit 7/);
  assert.match(r.stderr, /dead: .*SIGTERM/);
  assert.match(r.stderr, /missing: .*ENOENT/);
  assert.match(r.stderr, /hang: timed out/);
});

test('cancellation reports a stop error and still tries the next group', { skip: lanes < 2 }, () => {
  const r = run([unit('first', 'exit 0'), unit('second', 'exit 0')], [], `
    process.on('newListener', signal => {
      if (signal !== 'SIGHUP') return;
      // Both workers start synchronously before the first await yields.
      queueMicrotask(() => {
        const kill = process.kill;
        const groups = new Set();
        process.kill = (pid, signal) => {
          if (pid < 0 && signal === 'SIGKILL') groups.add(pid);
          if (groups.size === 1) throw new Error('fixture stop error');
          return true;
        };
        try { process.emit('SIGTERM'); }
        finally {
          process.kill = kill;
          console.error('groups attempted=' + groups.size);
        }
      });
    });
  `);
  assert.equal(r.status, 1, r.stderr);
  assert.match(r.stderr, /first: Failed to stop process group \d+: fixture stop error/);
  assert.match(r.stderr, /groups attempted=2/);
  assert.match(r.stdout, /checks: units=2/);
});

test('cancellation kills every active group and starts no more units', () => {
  const units = Array.from({ length: lanes }, (_, i) => unit(String(i + 1), `
    cd "$DIR" || exit 1
    touch "ready-$0"
    if [ "$0" = 1 ]; then
      for i in $(seq 1 "$COUNT"); do
        until test -f "ready-$i"; do sleep 0.05; done
      done
      kill -TERM "$PPID"
    fi
    sleep 60 & wait
  `));
  const r = run([...units, unit('later', 'echo unexpected')]);
  assert.equal(r.status, 1);
  assert.equal(r.stderr.match(/signal SIGKILL/g)?.length, lanes);
  assert.match(r.stderr, /later: no result/);
  assert.doesNotMatch(r.stdout, /unexpected/);
});

test('check resolves unittest patterns in the discovery directory', () => {
  const check = file => run([{ name: 'sync', seconds: 1,
    command: ['python', '-B', '-m', 'unittest', 'discover', '-s', 'scripts/tests', '-p', file] }],
    ['--check']).status;
  assert.equal(check('test_m1_sync.py'), 0);
  assert.equal(check('missing.py'), 1);
});

test('check validates metadata and file references without executing', () => {
  const good = unit('good', 'exit 9');
  assert.equal(run([good], ['--check']).status, 0);
  for (const extra of [good, { ...good, name: 'x', alone: 'a\nb' },
    { ...good, name: 'x', quiet: 'a\nb' },
    { ...good, name: 'x', quiet: 'deadline', alone: 'shared' },
    { ...good, name: 'x', command: ['node', 'missing.test.mjs'] }])
    assert.equal(run([good, extra], ['--check']).status, 1);
});

test('stopping a group whose process has ended but is not collected yet is no error', async () => {
  const { stopGroup } = await import('../ci/run-lanes.mjs');
  const child = spawn(process.execPath, ['-e', ''], { detached: true, stdio: 'ignore' });
  const exited = new Promise(resolve => child.on('exit', resolve));
  // Node collects a child only between turns, so it stays uncollected here.
  const deadline = performance.now() + 30000;
  while (true) {
    const state = spawnSync('ps', ['-o', 'stat=', '-p', String(child.pid)], { encoding: 'utf8' });
    assert.equal(state.status, 0, state.stderr);
    if (state.stdout.trim().startsWith('Z')) break;
    assert.ok(performance.now() < deadline, 'child never reached zombie state');
  }
  assert.doesNotThrow(() => stopGroup(child.pid));
  await exited;
});
