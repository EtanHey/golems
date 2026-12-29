import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, copyFileSync, readFileSync, readdirSync, rmdirSync, unlinkSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';

function fixture(t, manifest) {
  const root = mkdtempSync(join(tmpdir(), 'bats-coverage-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, 'scripts/ci'), { recursive: true });
  mkdirSync(join(root, 'scripts/tests'));
  for (const file of ['run-bats-suites.mjs', 'run-lanes.mjs'])
    copyFileSync(new URL('../ci/' + file, import.meta.url), join(root, 'scripts/ci', file));
  writeFileSync(join(root, 'scripts/ci/bats-suites.json'), JSON.stringify(manifest));
  writeFileSync(join(root, 'scripts/tests/a.bats'), '');
  return (mode = '--check', env = { PATH: process.env.PATH }) => spawnSync(process.execPath,
    [join(root, 'scripts/ci/run-bats-suites.mjs'), mode], { encoding: 'utf8', env });
}

test('unregistered suites fail coverage', t => {
  const result = fixture(t, { run: [], skip: {} })();
  assert.equal(result.status, 1);
  assert.match(result.stderr, /Uncovered suite: a.bats/);
});

test('run entries and reasoned skips cover suites', t => {
  assert.equal(fixture(t, { run: ['a.bats'], skip: {} })().status, 0);
  assert.equal(fixture(t, { run: [], skip: { 'a.bats': 'Requires macOS' } })().status, 0);
});

test('stale entries, duplicates, and invalid skip reasons fail', t => {
  for (const manifest of [
    { run: ['a.bats', 'gone.bats'], skip: {} },
    { run: ['a.bats', 'a.bats'], skip: {} },
    { run: ['a.bats'], skip: { 'a.bats': 'Requires macOS' } },
    { run: [], skip: { 'a.bats': '' } },
    { run: [], skip: { 'a.bats': 'two\nlines' } },
  ]) assert.equal(fixture(t, manifest)().status, 1);
});

test('a missing bats fails in CI even without TAP failure lines', t => {
  const result = fixture(t, { run: ['a.bats'], skip: {} })('--run', { PATH: '' });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /FAIL a.bats:.*ENOENT/);
});

test('requested Bats suites run once; unknown or skipped selections fail', t => {
  const root = mkdtempSync(join(tmpdir(), 'bats-selection-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  for (const dir of ['scripts/ci', 'scripts/tests', 'bin']) mkdirSync(join(root, dir), { recursive: true });
  for (const file of ['run-bats-suites.mjs', 'run-lanes.mjs'])
    copyFileSync(new URL('../ci/' + file, import.meta.url), join(root, 'scripts/ci', file));
  writeFileSync(join(root, 'scripts/ci/bats-suites.json'), JSON.stringify({ run: ['a.bats', 'b.bats'], skip: { 'c.bats': 'Unavailable' } }));
  for (const name of ['a', 'b', 'c']) writeFileSync(join(root, `scripts/tests/${name}.bats`), '');
  writeFileSync(join(root, 'bin/bats'), '#!/bin/sh\nprintf "EXEC %s\\n" "$@"\n', { mode: 0o755 });
  const invoke = names => spawnSync(process.execPath, [join(root, 'scripts/ci/run-bats-suites.mjs'), '--run', ...names],
    { encoding: 'utf8', env: { PATH: `${root}/bin` } });
  const selected = invoke(['a.bats', 'a.bats']);
  assert.equal(selected.status, 0, selected.stderr);
  assert.equal(selected.stdout.match(/EXEC scripts\/tests\/a.bats/g)?.length, 1);
  assert.doesNotMatch(selected.stdout, /EXEC scripts\/tests\/b.bats/);
  for (const name of ['missing.bats', 'c.bats']) assert.notEqual(invoke([name]).status, 0);
});

const manifest = JSON.parse(readFileSync(new URL('../ci/bats-suites.json', import.meta.url)));

function schedule(t, scenario = '', fail = '', config = manifest) {
  const root = mkdtempSync(join(tmpdir(), 'bats-schedule-'));
  t.after(() => {
    for (const dir of ['scripts/tests', 'scripts/ci', 'scripts', '']) {
      const path = join(root, dir);
      for (const entry of readdirSync(path)) unlinkSync(join(path, entry));
      rmdirSync(path);
    }
  });
  for (const dir of ['scripts/ci', 'scripts/tests']) mkdirSync(join(root, dir), { recursive: true });
  for (const file of ['run-bats-suites.mjs', 'run-lanes.mjs'])
    copyFileSync(new URL('../ci/' + file, import.meta.url), join(root, 'scripts/ci', file));
  const run = [...manifest.run, 'unreviewed.bats'];
  const [first, second, third, fourth] = manifest.parallel;
  // Exercise a four-core runner even on smaller development hosts.
  writeFileSync(join(root, 'cores.mjs'), `
    import os from 'node:os';
    import cp from 'node:child_process';
    import { syncBuiltinESMExports } from 'node:module';
    os.availableParallelism = () => 4;
    const spawn = cp.spawn;
    let active = 0;
    cp.spawn = (...args) => {
      const child = spawn(...args);
      console.log('lanes', args[1].at(-1).split('/').pop(), ++active);
      child.on('close', () => active--);
      return child;
    };
    syncBuiltinESMExports();
  `);
  writeFileSync(join(root, 'scripts/ci/bats-suites.json'), JSON.stringify({ ...config, run }));
  for (const name of [...run, ...Object.keys(manifest.skip)]) writeFileSync(join(root, 'scripts/tests', name), '');
  // Fire only the first worker's actual deadline callback, once its peer
  // has advanced to another file. No wall-clock race against a short timer.
  writeFileSync(join(root, 'clock.mjs'), `
    import { existsSync } from 'node:fs';
    const real = globalThis.setTimeout;
    globalThis.setTimeout = (callback, ms, ...args) => {
      if (ms !== 180000) return real(callback, ms, ...args);
      globalThis.setTimeout = real;
      const poll = setInterval(() => {
        if (existsSync('advanced') && existsSync(process.env.FIRST)) {
          clearInterval(poll);
          callback();
        }
      }, 25);
      return poll;
    };
  `);
  writeFileSync(join(root, 'bats'), `#!/bin/sh
name=\${2##*/}
echo "start $name" >> events
echo "begin $name"
if [ "$SCENARIO" = leftover ] && [ "$name" = "$FIRST" ]; then
  node -e 'require("node:child_process").spawn("/bin/sleep", ["30"], {
    detached: true, stdio: ["ignore", "inherit", "ignore"], env: {}
  }).unref()' || exit 83
fi
if [ -z "$SCENARIO" ]; then
  case "$name" in
    "$FIRST"|"$SECOND"|"$THIRD"|"$FOURTH")
      : > "$name"
      i=0
      until [ -f "$FIRST" ] && [ -f "$SECOND" ] && [ -f "$THIRD" ] && [ -f "$FOURTH" ]; do
        i=$((i+1))
        [ "$i" -lt 300 ] || exit 82
        sleep 0.05
      done ;;
  esac
elif [ "$SCENARIO" != leftover ] && { [ "$name" = "$FIRST" ] || [ "$name" = "$SECOND" ]; }; then
  : > "$name"
  i=0
  until [ -f "$FIRST" ] && [ -f "$SECOND" ]; do
    i=$((i+1))
    [ "$i" -lt 300 ] || exit 82
    sleep 0.05
  done
fi
if [ "$SCENARIO" = cancel ] && [ "$name" = "$SECOND" ]; then sleep 30; fi
if [ "$name" = "$FIRST" ]; then
  case "$SCENARIO" in
    timeout) sleep 30 & wait ;;
    signal) kill -TERM "$$" ;;
    cancel) kill -TERM "$PPID" ; sleep 30 ;;
  esac
fi
if [ "$name" = "$THIRD" ]; then : > advanced; fi
echo "end $name"
echo "finish $name" >> events
if [ "$name" = "$FAIL" ]; then exit 17; fi
exit 0
`, { mode: 0o755 });
  const args = scenario === 'timeout' ? ['--import', './clock.mjs'] : [];
  args.push('--import', './cores.mjs', 'scripts/ci/run-bats-suites.mjs', '--run');
  if (scenario === 'leftover') args.push('unreviewed.bats', first);
  else if (scenario === 'cancel') args.push(first, second, 'unreviewed.bats');
  else if (scenario) args.push(first, second, third);
  const result = spawnSync(process.execPath, args, {
    cwd: root, encoding: 'utf8',
    ...(scenario === 'leftover' ? { timeout: 15000, killSignal: 'SIGKILL' } : { timeout: 45000 }),
    env: { PATH: root + ':' + process.env.PATH, FIRST: first, SECOND: second, THIRD: third, FOURTH: fourth, FAIL: fail, SCENARIO: scenario },
  });
  assert.ifError(result.error);
  return { ...result, run, events: readFileSync(join(root, 'events'), 'utf8').trim().split('\n') };
}

test('Bats schedule rejects malformed or misplaced pair restrictions', t => {
  for (const pairOnly of ['a.bats', ['a.bats'], [['a.bats']]]) {
    const result = fixture(t, { run: ['a.bats'], skip: {}, parallel: ['a.bats'], pairOnly })();
    assert.equal(result.status, 1);
    assert.match(result.stderr, typeof pairOnly === 'string' ? /Expected pairOnly array/ : /Invalid pairOnly suite/);
  }
});

test('Bats schedule fills three quiet lanes then caps sensitive suites at two', t => {
  const { run, stdout, status, stderr } = schedule(t);
  assert.equal(status, 0, stderr);
  const starts = [...stdout.matchAll(/^lanes (\S+) (\d+)$/gm)];
  assert.deepEqual(starts.map(m => m[1]).sort(), run.sort());
  const pairs = ['test-apt-install.bats', 'test-process-stream-agy-cli.bats',
    'test-stalker-durable-failures.bats', 'test-stream-helpers.bats'];
  const quiet = starts.filter(m => Object.hasOwn(manifest.quiet, m[1]));
  assert.equal(quiet.length, 8);
  assert.deepEqual(quiet.slice(-4).map(m => m[1]).sort(), pairs);
  assert.equal(Math.max(...quiet.map(m => Number(m[2]))), 3);
  assert.ok(quiet.slice(-4).every(m => Number(m[2]) <= 2));
  assert.equal(quiet[1][1], 'test-worktree-gc-lock.bats');
  assert.ok(starts.slice(-2).every(m => m[2] === '1'));
});

test('scheduler runs every file once, overlaps reviewed files and isolates all others', t => {
  // Exercise the default two-lane contract independently of the reviewed schedule.
  const { run, events, status, stdout, stderr } = schedule(t, '', '', { ...manifest, quietLanes: undefined });
  assert.equal(status, 0, stderr);
  const active = new Set();
  const starts = [];
  let peak = 0;
  for (const event of events) {
    const [action, name] = event.split(' ');
    if (action === 'finish') {
      assert.ok(active.delete(name));
      continue;
    }
    starts.push(name);
    active.add(name);
    peak = Math.max(peak, active.size);
    assert.ok(active.size <= 4);
    if (active.size > 1) {
      if ([...active].some(file => Object.hasOwn(manifest.quiet, file))) assert.ok(active.size <= 2);
      for (const file of active)
        assert.ok(Object.hasOwn(manifest.quiet, file) || manifest.parallel.includes(file), file);
    }
    assert.ok(stdout.includes(`=== ${name} ===\nbegin ${name}\nend ${name}\n`), name);
  }
  assert.equal(active.size, 0);
  assert.equal(peak, 4);
  // The final pool child may log its start after its quiet peer.
  assert.ok(starts.findIndex(name => Object.hasOwn(manifest.quiet, name)) >= manifest.parallel.length - 1);
  assert.deepEqual(starts.slice(-2), [...Object.keys(manifest.alone), 'unreviewed.bats']);
  assert.equal(starts.at(-1), 'unreviewed.bats');
  assert.deepEqual(starts.sort(), run.sort());
});

test('each registered suite has a duration and an explicit isolation decision', () => {
  assert.deepEqual(Object.keys(manifest.seconds).sort(), [...manifest.run].sort());
  assert.deepEqual([...manifest.parallel, ...Object.keys(manifest.quiet), ...Object.keys(manifest.alone)].sort(), [...manifest.run].sort());
  assert.ok(manifest.parallel.length >= 4);
  for (const name of manifest.run) assert.ok(manifest.seconds[name] > 0);
});

test('quiet Bats entries require a reason and cannot join another phase', t => {
  const base = { run: ['a.bats'], skip: {}, quiet: { 'a.bats': 'Deadline' } };
  assert.equal(fixture(t, base)().status, 0);
  for (const change of [{ quiet: { 'a.bats': '' } }, { quiet: { 'gone.bats': 'Deadline' } },
    { parallel: ['a.bats'] }, { alone: { 'a.bats': 'Shared' } }])
    assert.equal(fixture(t, { ...base, ...change })().status, 1);
});

test('scheduler rejects conflicting parallel and exclusive entries', t => {
  const result = fixture(t, { run: ['a.bats'], skip: {}, parallel: ['a.bats'], alone: { 'a.bats': 'Exclusive' } })();
  assert.equal(result.status, 1);
  assert.match(result.stderr, /Invalid parallel suite/);
});

for (const name of manifest.parallel.slice(0, 2)) {
  test('scheduler propagates failure in ' + name + ' and finishes later files', t => {
    const result = schedule(t, 'failure', name);
    assert.equal(result.status, 1);
    assert.ok(result.stderr.includes('FAIL ' + name + ': exit 17'));
    assert.ok(result.stderr.trim().endsWith('Failed suites: ' + name));
    assert.ok(result.events.includes('finish ' + manifest.parallel[2]));
  });
}

test('scheduler times out one group while the other lane advances', t => {
  const result = schedule(t, 'timeout');
  assert.equal(result.status, 1);
  assert.ok(result.stderr.includes('FAIL ' + manifest.parallel[0] + ': timed out'));
  assert.ok(result.events.includes('finish ' + manifest.parallel[2]));
  assert.ok(!result.events.includes('finish ' + manifest.parallel[0]));
});

test('scheduler continues after a leftover child holds stdout open', t => {
  const result = schedule(t, 'leftover');
  assert.equal(result.status, 0, result.stderr);
  assert.ok(result.stdout.includes(`begin ${manifest.parallel[0]}\nend ${manifest.parallel[0]}\n`));
  assert.ok(result.stderr.includes(manifest.parallel[0] + ': a leftover child kept the output open'));
  assert.ok(result.events.includes('finish unreviewed.bats'));
});

test('scheduler reports a signalled file and continues', t => {
  const result = schedule(t, 'signal');
  assert.equal(result.status, 1);
  assert.match(result.stderr, /signal SIGTERM/);
  assert.ok(result.events.includes('finish ' + manifest.parallel[2]));
});

test('scheduler stops both workers on cancellation', t => {
  const result = schedule(t, 'cancel');
  assert.equal(result.status, 1);
  assert.equal(result.stderr.match(/signal SIGKILL/g)?.length, 2);
  assert.equal(result.events.length, 2);
});
