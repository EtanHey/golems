import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { lint, readTree, scanText } from '../ci/wait-cap-lint.mjs';

const lintCli = fileURLToPath(new URL('../ci/wait-cap-lint.mjs', import.meta.url));
const root = fileURLToPath(new URL('../../', import.meta.url));
const skill = 'skills/golem-powers/demo/SKILL.md';
const codex = 'skills/golem-powers/demo/adapters/codex.md';
const over = (path, text) => scanText(path, text).filter(wait => wait.over);
const run = (...args) => spawnSync(process.execPath, [lintCli, ...args], { encoding: 'utf8' });

test('a wait past 50 min fails in every form a reader copies', () => {
  for (const text of [
    'Monitor({ command, timeout_ms: 3600000 })',
    'timeout_ms=3600000',
    'timeout_ms = 3_600_000',
    'timeout_ms: 3,600,000',
    '"timeout_ms": "3600000"',
    'arm it with `timeout_ms`: `3600000`',
    'Monitor on pr-watch, timeout_ms 3600000, TaskStop',
    'timeout_ms: 60 * 60 * 1000',
    'timeout_ms: 1000*60*60',
    'timeoutMs: 3600000',
    'watch_timeout_ms: 3600000',
    'ScheduleWakeup({ delaySeconds: 3600 })',
    'delaySeconds=3600',
    'delay_seconds: 60 × 60',
    'timeout_seconds: 3600',
    'codex-workflows.sh watch --watch-timeout 3600',
    'codex-workflows.sh watch --watch-timeout=3600',
    'codex-workflows.sh watch \\\n  --watch-timeout \\\n  3600',
    'watch_timeout=3600.0',
    'WATCH_TIMEOUT=3600',
    'tool --timeout-ms 3600000',
    '| run | `--watch-timeout "3600"` |',
    'timeout_ms:\n  3600000',
    'timeout_ms: 3000001',
    'delaySeconds: 3001',
  ]) assert.equal(over(skill, text).length, 1, text);
});

test('waits inside the window, process deadlines and unset values pass', () => {
  for (const text of [
    'timeout_ms: 3000000',
    'timeout_ms: 50 * 60 * 1000',
    'delaySeconds: 3000',
    '--watch-timeout 3000',
    'wait_for({ agent_id, timeout_ms: 120000 })',
    'Monitor(command="pr-watch o/r 1 --deadline 2h", timeout_ms=1800000)',
    'schedule_task for 3600 seconds from now, once',
    'timeout_ms: <ms>',
    'run-level `completion_state: watch_timeout` and `watch_timeout_at`',
  ]) assert.deepEqual(over(skill, text), [], text);
});

test('a Codex adapter is held to 25 min; an adapter named for the driven CLI is not', () => {
  assert.equal(over(codex, 'timeout_ms: 1800000').length, 1);
  assert.equal(over(codex, '--watch-timeout 1501').length, 1);
  assert.deepEqual(over(codex, 'timeout_ms: 1500000'), []);
  assert.deepEqual(over(skill, 'timeout_ms: 1800000'), []);
  assert.deepEqual(over('skills/golem-powers/cmux-agents/adapters/codex.md', 'timeout_ms: 1800000'), []);
  assert.equal(over('skills/golem-powers/cmux-agents/adapters/codex.md', 'timeout_ms: 3600000').length, 1);
});

test('a sentence that forbids the wait passes', () => {
  for (const text of [
    'Never arm 3600 s.',
    'Never raise `timeout_ms` past 50 min (3000000).',
    'Never set `timeout_ms` to 3600000.',
    'Never use `timeout_ms: 3600000`.',
    'Do not pass `--watch-timeout 3600`.',
    "- Don't set a ScheduleWakeup `delaySeconds: 3600`.",
    'You must not arm a Monitor `({ timeout_ms: 3600000 })`.',
    'Never arm a Monitor with `timeout_ms: 3600000`.',
    'Never schedule a wakeup with `delaySeconds: 3600`.',
  ]) assert.deepEqual(over(skill, text), [], text);
});

test('a prohibition covers only the wait right after it', () => {
  for (const text of [
    'Never use `timeout_ms: 1000`; use `timeout_ms: 3600000`.',
    'Never poll; arm Monitor with `timeout_ms: 3600000`.',
    'Never forget to pass `timeout_ms: 3600000`.',
    'Never go below `timeout_ms: 3600000`.',
    'Never arm a Monitor without `timeout_ms: 3600000`.',
    'never\ntimeout_ms: 3600000',
    '<!-- wait-cap: ignore -->\ntimeout_ms: 3600000',
    'timeout_ms: 3600000 # wait-cap-lint-disable',
  ]) assert.equal(over(skill, text).length, 1, text);
});

test('Python counts only what a seat gets when it leaves --watch-timeout out', () => {
  const py = 'skills/golem-powers/demo/scripts/cli.py';
  const option = value => `p.add_argument(\n    "--timeout",\n    "--watch-timeout",\n    type=float,\n    default=${value},\n)`;
  assert.equal(over(py, option('3600.0')).length, 1);
  assert.equal(over(py, 'p.add_argument("--watch-timeout", type=float, default=60 * 60)').length, 1);
  assert.deepEqual(over(py, option('3000.0')), []);
  assert.deepEqual(over(py, 'def watch(timeout_seconds=7200): pass'), []);
});

const verdict = text => scanText(skill, text).filter(wait => wait.over || wait.unreadable)
  .map(wait => (wait.unreadable ? 'unreadable' : 'over'));

test('the whole literal expression is read, not its first factor', () => {
  for (const text of [
    'Monitor({ timeout_ms: (60 * 60) * 1000 })',
    'ScheduleWakeup({delaySeconds: 60 * (60)})',
    'timeout_ms: 60 *\n60 * 1000',
    '--watch-timeout "$((60 * 60))"',
    "--watch-timeout ' 3600 '",
    // held out
    'timeout_ms: ((60) * (60)) * (1000)',
    'timeout_ms: (\n  60 *\n  60 *\n  1000\n)',
    'delaySeconds: 60\n  * 60',
    'timeout_ms: 60 × (60 × 1000)',
    '--watch-timeout $((60*60))',
    '--watch-timeout $(( 2 * (30 * 60) ))',
    '--watch-timeout \\\n  "$((60 * \\\n  60))"',
    '"timeout_ms": " 3600000 "',
    "timeout_ms: '60 * 60 * 1000'",
    'timeout_ms=$((60 * 60 * 1000))',
    'delaySeconds: **3600**',
    '**timeout_ms**: 3600000',
    'Monitor with timeout_ms (3600000)',
    'timeout_ms: 1800000 * 2',
  ]) assert.deepEqual(verdict(text), ['over'], text);
});

test('a number that goes on in a way the check cannot work out fails', () => {
  for (const text of [
    'delaySeconds: 3000 + 600',
    'timeout_ms: 1800000 +\n  1800000',
    'timeout_ms: 1800000\n  + 1800000',
    'timeout_ms: 1800000\n  + extra',
    'timeout_ms: 60 * MINUTE',
    'timeout_ms: (60 * minutes) * 1000',
    '--watch-timeout $((60 * N))',
    '--watch-timeout "60 * ${HOUR}"',
    'delaySeconds: 1h',
    'delaySeconds: 60s',
    'timeout_ms: 36e5',
    'timeout_ms: 0x36EE80',
    'delaySeconds: 2 ** 12',
    'delaySeconds: 7200 / 2',
    'delaySeconds: 1200-N',
    'timeout_ms: 1800000-slack',
    'timeout_ms: 1800000/DIVISOR',
    'timeout_ms: 1800000 || 3600000',
    'timeout_ms: 1800000 ?? 3600000',
    'delaySeconds: 1 << 12',
    'timeout_ms: (3600000',
    '--watch-timeout "3600 0"',
    'delaySeconds: 60 x 60',
    'delaySeconds: 1 hour',
    'delaySeconds: 60 minutes',
    'delaySeconds: 60* MINUTE',
    'delaySeconds: 60 × the factor',
    'delaySeconds: 60 * # minutes\n  60',
    'timeout_ms: 1000\n  * MINUTE',
  ]) assert.deepEqual(verdict(text), ['unreadable'], text);
});

test('placeholders, prose after a number and shell syntax are not arithmetic', () => {
  for (const text of [
    'timeout_ms: (50 * 60) * 1000',
    '--watch-timeout "$((50 * 60))"',
    "--watch-timeout ' 3000 '",
    'timeout_ms: 50 *\n60 * 1000',
    'timeout_ms: 1800000 (30 min)',
    'timeout_ms: 1800000, then re-arm',
    'timeout_ms: 1800000 and no persistent field',
    'timeout_ms: **1800000**',
    'arm with timeout_ms: 1800000.',
    'delaySeconds: <seconds>',
    'delaySeconds: $DELAY',
    'delaySeconds: {{delay}}',
    '--watch-timeout "$WATCH_TIMEOUT"',
    'timeout_ms: $((MINUTES * 60000))',
    '--watch-timeout 3000 -v',
    '--watch-timeout 3000 && echo ok',
    '--watch-timeout 3000 2>&1 | tee log',
    'timeout_ms: 1800000\n- 5 retries at most',
    'timeout_ms: 1800000\n* Re-arm on expiry',
    'delaySeconds: 300 - then check again',
    '| `timeout_ms: 1800000` | cap |',
    'Monitor({ timeout_ms: 1800000 }))',
    '*arm with timeout_ms: 1800000* and wait',
    '**arm with timeout_ms: 1800000** and wait',
    'timeout_ms: 1800000* (see below)',
    '--watch-timeout 3000 *.log',
    '--watch-timeout 3000 && $NEXT_STEP',
  ]) assert.deepEqual(verdict(text), [], text);
});

test('a verb that governs a span, call or command forbids the wait inside it', () => {
  for (const text of [
    'Do not call ScheduleWakeup({delaySeconds: 3600}).',
    'Never run `codex-workflows.sh watch --run-id demo --watch-timeout 3600`.',
    // held out
    'Never run codex-workflows.sh watch --run-id demo --watch-timeout 3600.',
    'Never run python3 scripts/codex_workflows.py watch --run-id demo --watch-timeout 3600',
    "Don't start `codex-workflows.sh pipeline --spec s.json --watch-timeout 3600`.",
    'Do not invoke Monitor({ command, timeout_ms: 3600000 }).',
    'Never call `ScheduleWakeup({delaySeconds: 3600})` for a PR.',
    'Never add `timeout_ms: 3600000` to a Monitor.',
    'Never run `codex-workflows.sh watch` with `--watch-timeout 3600`.',
    'You must not launch a Monitor with timeout_ms=3600000.',
    'Do not ever call ScheduleWakeup({\n  delaySeconds: 3600,\n}).',
    'Do not execute `wait_for({ agent_id, timeout_ms: 3600000 })`.',
    'Never issue `--watch-timeout=3600`.',
    'Don’t call ScheduleWakeup({delaySeconds: 3600}).',
    'Never use --timeout-ms 3600000.',
    'Never call `ScheduleWakeup` with `delaySeconds: 3600`.',
    'Do not pass the flag `--watch-timeout 3600`.',
  ]) assert.deepEqual(verdict(text), [], text);
});

test('the exemption ends with that span or call', () => {
  for (const text of [
    'Do not call ScheduleWakeup({delaySeconds: 3600}), call ScheduleWakeup({delaySeconds: 3600}).',
    'Never run `a.sh --watch-timeout 3600`; run `a.sh --watch-timeout 3600`.',
    'Never call Monitor({ timeout_ms: 3600000 }); use timeout_ms: 3600000 instead.',
    'Never use `timeout_ms: 1000`, use `timeout_ms: 3600000` instead.',
    'Never call Monitor({ timeout_ms: 3600000, delaySeconds: 3600 }).',
    'Never forget to run `x.sh --watch-timeout 3600`.',
    'Never run `codex-workflows.sh watch` without `--watch-timeout 3600`.',
    'Never run codex-workflows.sh watch without --watch-timeout 3600.',
    'Never run codex-workflows.sh watch; pass --watch-timeout 3600.',
    'Never run codex-workflows.sh watch then pass --watch-timeout 3600.',
    'Never call `stop()` and use `timeout_ms: 3600000`.',
    'Never call Monitor() twice; timeout_ms: 3600000 is the value.',
    'Never set it below `timeout_ms: 3600000`.',
    'Never use less than `timeout_ms: 3600000`.',
    'Always call ScheduleWakeup({delaySeconds: 3600}).',
    'Never stop. Call ScheduleWakeup({delaySeconds: 3600}).',
    'Never run `x.sh --watch-timeout 3600` without a lead.',
    'Never call ScheduleWakeup({delaySeconds: 3600}) unless asked.',
    'Never run x.sh --watch-timeout 3600 without a lead.',
    'Never call Monitor({ timeout_ms: 3600000 }) before a push.',
    'Never call `ScheduleWakeup` with anything but `delaySeconds: 3600`.',
    'Never run `x.sh`, then run `x.sh --watch-timeout 3600`.',
    'Never run x.sh watch --run-id demo. Use --watch-timeout 3600.',
  ]) assert.deepEqual(verdict(text), ['over'], text);
});

test('a value joined to the name by a small word or a table cell is read', () => {
  for (const text of [
    'Set `timeout_ms` to 3600000.',
    'Use a `timeout_ms` of 3600000.',
    '| `timeout_ms` | 3600000 |',
    // held out
    '`timeout_ms` is 3600000',
    'Keep `delaySeconds` at 3600.',
    'Raise **timeout_ms** to **3600000**.',
    'Set **`timeout_ms`** to **`3600000`**.',
    '"delaySeconds" is "3600"',
    '| delaySeconds | `3600` |',
    '| `--watch-timeout` | **3600** |',
    'Set `delaySeconds` to\n3600.',
    'Set `timeout_ms` to 60 * 60 * 1000.',
    'Never set timeout_ms to 3600000 without a lead.',
    'Never set `timeout_ms` to 3600000 unless asked.',
    'Never set timeout_ms to 1000; set timeout_ms to 3600000.',
    'Never forget to set `timeout_ms` to 3600000.',
    'The `timeout_ms` should be 3600000.',
    'delaySeconds must be 3600',
    'const timeout_ms: number = 3600000;',
    'timeout: float; timeout_seconds: float = 3600',
    'watch_timeout: int = 3600',
    '<parameter name="timeout_ms">3600000</parameter>',
    "<parameter name='delaySeconds'>\n3600\n</parameter>",
  ]) assert.deepEqual(verdict(text), ['over'], text);
  for (const text of [
    'Set `timeout_ms` to 1800000.',
    'Use a `timeout_ms` of 3000000.',
    '| `timeout_ms` | 3000000 |',
    'Never set timeout_ms to 3600000.',
    'Never set `timeout_ms` to 3600000.',
    'Never set **timeout_ms** to 3600000.',
    'Never use a `timeout_ms` of 3600000.',
    'Never raise `timeout_ms` to 3600000.',
    'never raise timeout_ms past 50 min (3000000)',
    '| `timeout_ms` | ms to wait |',
    '`timeout_ms` is the cap',
    '### delaySeconds\n\nAt 3600 s the cache is cold.',
    'delaySeconds: **1800** (30 min)',
    'delaySeconds: *1800* (30 min)',
    'Never run codex-workflows.sh watch with --watch-timeout 3600.',
    '`timeout_ms` should be 3000000.',
    '`timeout_ms` must be at most 3000000.',
    'const timeout_ms: number = 3000000;',
    'watch_timeout: float = 3000.0',
    '<parameter name="delaySeconds">1800</parameter>',
    '"delaySeconds" > 3600 is refused',
  ]) assert.deepEqual(verdict(text), [], text);
});

test('a range is read as its upper end', () => {
  for (const text of [
    'delaySeconds: 1200-3600',
    'delaySeconds: 1200–3600',
    'delaySeconds: 1200 to 3600',
    'delaySeconds: 1200..3600',
    // held out
    'delaySeconds: 1200 - 3600',
    'delaySeconds: 1200—3600',
    'delaySeconds: `1200`-`3600`',
    'delaySeconds: **1200**–**3600**',
    'delaySeconds: **1200-3600**',
    'delaySeconds (1200–3600)',
    'delaySeconds: 60 * 20 to 60 * 60',
    'delaySeconds: 1200 to\n3600',
    'delaySeconds: 3600 - 0',
    'delaySeconds: 600-1200-3600',
    'timeout_ms: 1200000-3600000',
    'Set `delaySeconds` to 1200-3600.',
    '| `delaySeconds` | 1200–3600 |',
  ]) assert.deepEqual(verdict(text), ['over'], text);
  for (const text of [
    'delaySeconds: 1200-1800',
    'delaySeconds: 1200–1800',
    'delaySeconds: 1200 to 1800',
    'delaySeconds: 1200..1800',
    // held out
    'delaySeconds: 1200 - 1800',
    'delaySeconds: **1200-1800**',
    'delaySeconds: `1200`–`1800`',
    'delaySeconds (1200–1800)',
    'delaySeconds: 60 * 20 to 60 * 30',
    'timeout_ms: 1200000..1800000.',
    'Set `delaySeconds` to 1200-1800.',
    'delaySeconds: 1800 - then 5 retries',
    'timeout_ms: 1800000... then stop',
  ]) assert.deepEqual(verdict(text), [], text);
  assert.equal(over(codex, 'delaySeconds: 1200-1800').length, 1);
  assert.deepEqual(verdict('delaySeconds: 1200 to 60 minutes'), ['unreadable']);
});

test('the report says when a value cannot be read', () => {
  const tree = [{ path: skill, text: 'timeout_ms: 60 * MINUTE\n' }];
  const [hit] = lint(tree).violations;
  assert.deepEqual([hit.unreadable, hit.value, hit.line], [true, '60 * MINUTE', 1]);
  const py = 'skills/golem-powers/demo/scripts/cli.py';
  for (const value of ['3000 + 600', '3000 if quick else 7200']) {
    const [wait] = scanText(py, `p.add_argument("--watch-timeout", type=float, default=${value})`);
    assert.equal(wait.unreadable, true, value);
  }
});

test('the report names file, line, value and limit', () => {
  const { violations } = lint([{ path: codex, text: '# Codex\n\ntimeout_ms: 1800000\n' }]);
  assert.deepEqual(violations.map(({ path, line, seconds, limit }) => [path, line, seconds, limit]), [[codex, 3, 1800, 1500]]);
});

test('zero files or zero waits is a failure, not a clean tree', () => {
  assert.equal(lint([]).empty, 'no files under skills/golem-powers');
  assert.equal(lint([{ path: 'docs/a.md', text: 'timeout_ms: 1' }]).empty, 'no files under skills/golem-powers');
  assert.equal(lint([{ path: skill, text: 'no waits here' }]).empty, 'no timer waits found');
  // A root without the skills folder, as after a move.
  const moved = run('--root', join(root, 'scripts'));
  assert.equal(moved.status, 1, moved.stderr);
  assert.match(moved.stdout, /FAIL files=0 waits=0/);
});

test('the command fails on a planted wait and ignores evals, tests and fixtures', () => {
  const tree = mkdtempSync(join(tmpdir(), 'wait-cap-'));
  const put = (file, text) => {
    mkdirSync(dirname(join(tree, file)), { recursive: true });
    writeFileSync(join(tree, file), text);
  };
  try {
    assert.equal(spawnSync('git', ['-C', tree, 'init', '-q']).status, 0);
    put(skill, 'timeout_ms: 1800000\n');
    for (const folder of ['evals', 'tests', '__tests__', 'fixtures']) {
      put(`skills/golem-powers/demo/${folder}/case.md`, 'timeout_ms: 3600000\n');
    }
    const clean = run('--root', tree);
    assert.equal(clean.status, 0, clean.stdout + clean.stderr);
    assert.match(clean.stdout, /PASS files=1 waits=1 over=0/);
    put('skills/golem-powers/demo/workflows/new.md', 'delaySeconds: 3600\n');
    const planted = run('--root', tree);
    assert.equal(planted.status, 1, planted.stderr);
    assert.match(planted.stdout, /demo\/workflows\/new\.md:1: delaySeconds 3600 is 3600 s/);
  } finally {
    rmSync(tree, { recursive: true, force: true });
  }
});

test('a bad argument is an error, not a pass', () => {
  assert.equal(run('--rot', root).status, 2);
});

test('this repository passes, and the check really reads its waits', () => {
  const result = run();
  assert.equal(result.status, 0, result.stdout + result.stderr);
  const waits = readTree(root).flatMap(file => scanText(file.path, file.text));
  for (const path of [
    'skills/golem-powers/collab-monitor/SKILL.md',
    'skills/golem-powers/pr-loop/references/review-loop.md',
    'skills/golem-powers/codex-workflows/workflows/pipeline.md',
    'skills/golem-powers/codex-workflows/scripts/codex_workflows_impl/cli.py',
  ]) assert.ok(waits.some(wait => wait.path === path), path);
});

test('CI runs the check and this suite', async () => {
  const { readFileSync } = await import('node:fs');
  const workflow = readFileSync(join(root, '.github/workflows/golem-powers-skill-tests.yml'), 'utf8');
  assert.match(workflow, /^\s+run: node scripts\/ci\/wait-cap-lint\.mjs$/m);
  assert.match(workflow, /node --test scripts\/tests\/wait-cap-lint\.test\.mjs/);
});
