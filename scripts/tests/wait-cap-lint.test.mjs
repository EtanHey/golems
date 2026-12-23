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
