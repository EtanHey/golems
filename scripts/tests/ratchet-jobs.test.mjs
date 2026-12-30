import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';
import { parse } from 'yaml';
import { runRows } from '../ratchet/run-rows.mjs';
import { evaluate, renderTable } from '../ratchet/table.mjs';

const workflow = parse(readFileSync('.github/workflows/ratchet.yml', 'utf8'));
const { 'ratchet-head': head, 'ratchet-base': base, ratchet: gate } = workflow.jobs;
const step = (job, name) => job.steps.find(s => s.name === name);
const check = step(gate, 'Require successful measurements');
const run = (script, env, cwd) => spawnSync('bash', ['-ec', script], { cwd, encoding: 'utf8', env: { PATH: process.env.PATH, ...env } });
const expr = key => '${{ ' + key + ' }}';

test('ratchet apt cache restores only packages and installs missing tools once', () => {
  for (const job of [head, base]) {
    const caches = job.steps.filter(s => s.uses?.startsWith('actions/cache@'));
    const installs = job.steps.filter(s => s.run?.includes('apt-install.sh'));
    assert.equal(caches.length, 1);
    assert.equal(installs.length, 1);
    const [cache] = caches;
    const [install] = installs;
    assert.equal(install['timeout-minutes'], 10);
    assert.ok(job.steps.indexOf(cache) < job.steps.indexOf(install));
    assert.ok(job.steps.slice(0, job.steps.indexOf(cache)).some(s => s.run?.includes('APT_IMAGE=$ImageOS-$ImageVersion')));
    assert.equal(cache.with.path, expr('runner.temp') + '/apt-archives/*.deb');
    const packages = job === head ? 'ffmpeg bats lsof sqlite3' : 'bats lsof sqlite3';
    assert.equal(cache.with.key, ['runner.os', 'runner.arch', 'env.APT_IMAGE'].map(expr).join('-') +
      '-apt-ratchet-' + packages.replaceAll(' ', '-') + '-v1');
    for (const [missing, expected] of [['', ''], ['ffprobe sqlite3', job === head ? 'ffmpeg sqlite3' : 'sqlite3'],
      ['ffmpeg', job === head ? 'ffmpeg' : ''], ['ffprobe', job === head ? 'ffmpeg' : ''],
      ['ffmpeg ffprobe bats lsof sqlite3', packages]]) {
      const result = run(`command() { [[ " $MISSING " != *" $2 "* ]]; }
        sudo() { echo "$*"; }
        ${install.run}`, { MISSING: missing, RUNNER_TEMP: '/tmp' });
      assert.equal(result.status, 0, result.stderr);
      assert.equal(result.stdout, expected ? 'CI_APT_ARCHIVES_DIR=/tmp/apt-archives bash scripts/ci/apt-install.sh ' + expected + '\n' : '',
        'missing tools: ' + missing);
    }
  }
});

test('independent read-only measurements and an unconditional decision unless the run was cancelled', () => {
  assert.equal(gate.name, 'ratchet');
  assert.deepEqual(gate.needs, ['ratchet-head', 'ratchet-base']);
  assert.equal(gate.if, '${{ !cancelled() }}');
  assert.equal(base.if, "github.event_name == 'pull_request'");
  assert.equal(head.if, undefined);
  for (const job of [head, base]) {
    assert.equal(job.needs, undefined);
    assert.deepEqual(job.permissions, { contents: 'read' });
    assert.doesNotMatch(JSON.stringify(job), /GH_TOKEN|github\.token/);
  }
  assert.deepEqual(gate.permissions, { contents: 'read', 'pull-requests': 'write', issues: 'write' });
  for (const job of [head, base, gate]) {
    const checkout = job.steps.find(s => s.uses?.startsWith('actions/checkout@'));
    assert.equal(Object.hasOwn(checkout.with, 'ref'), false, job.name);
  }
  for (const measure of [step(head, 'Measure this head'), step(gate, 'Measure live rows')]) {
    assert.equal(measure.env.HEAD_SHA, expr('github.event.pull_request.head.sha || github.sha'));
    assert.ok(measure.run.includes('--head "$HEAD_SHA"'));
  }
  const live = step(gate, 'Measure live rows');
  assert.match(live.run, /--only live-tier-freshness,ruleset-strict/);
  assert.equal(live.env.GH_TOKEN, expr('github.token'));
  const join = step(gate, 'Join checked measurements');
  assert.equal(join.run, 'node scripts/ratchet/join-results.mjs');
  assert.equal(join.env.HEAD_SHA, expr('github.event.pull_request.head.sha || github.sha'));
  assert.equal(join.env.BASE_SHA, expr('github.event.pull_request.base.sha'));
  assert.equal(join.env.NO_ROWS, expr('needs.ratchet-base.outputs.no_rows'));
  assert.ok(gate.steps.indexOf(live) < gate.steps.indexOf(join));
  assert.ok(gate.steps.indexOf(join) < gate.steps.indexOf(step(gate, 'Ratchet table')));
  assert.ok(step(gate, 'Mac rows (required on guarded paths)').if.includes('always()'));
  assert.match(step(gate, 'Ratchet table').run, /node scripts\/ratchet\/schedule.mjs/);
});

// Runs the three real measuring steps against the real row IDs. Each command is replaced by a
// harmless one, so this shows which rows each job selects without measuring them.
test('every CI row is measured exactly once per pull request, and other events are unchanged', t => {
  const dir = mkdtempSync('scripts/tests/.ratchet-split-');
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  mkdirSync(dir + '/scripts/ratchet', { recursive: true });
  for (const file of ['run-rows.mjs', 'table.mjs', 'python-env.mjs'])
    copyFileSync('scripts/ratchet/' + file, dir + '/scripts/ratchet/' + file);
  const real = JSON.parse(readFileSync('scripts/ratchet/rows.json', 'utf8'));
  const store = extra => writeFileSync(dir + '/scripts/ratchet/rows.json', JSON.stringify({ ...real,
    rows: [...real.rows, ...extra].map(row => ({ ...row, command: row.direction === 'pass' ? 'true' : 'echo 0' })) }));
  const live = ['live-tier-freshness', 'ruleset-strict'];
  const measured = (job, name, file, event) => {
    const producer = step(job, name);
    const pr = event === 'pull_request';
    const refs = {
      [expr('github.event.pull_request.head.sha')]: pr ? 'pr-head' : '',
      [expr('github.event.pull_request.base.sha')]: pr ? 'pr-base' : '',
      [expr('github.sha')]: 'event-sha',
      [expr('github.event.pull_request.head.sha || github.sha')]: pr ? 'pr-head' : 'event-sha',
    };
    const out = run(producer.run, { ...workflow.env, GITHUB_EVENT_NAME: event, HEAD_SHA: refs[producer.env.HEAD_SHA],
      RUNNER_TEMP: '.', HOME: resolve(dir), PYTHON_BIN: 'python3' }, dir);
    assert.equal(out.status, 0, out.stderr);
    const measurement = JSON.parse(readFileSync(dir + '/' + file, 'utf8'));
    assert.equal(measurement.head_sha, pr ? 'pr-head' : 'event-sha', file + ' head_sha');
    return Object.keys(measurement.results);
  };
  const added = { ...real.rows.find(row => row.runner === 'ci' && row.direction === 'pass' && !row.overlap), id: 'brand-new-row' };
  for (const extra of [[], [added]]) {
    store(extra);
    const all = [...real.rows, ...extra].filter(row => row.runner === 'ci').map(row => row.id);
    const first = measured(head, 'Measure this head', 'results.json', 'pull_request');
    const second = measured(base, 'Measure the rest of this head', 'second.json', 'pull_request');
    const third = measured(gate, 'Measure live rows', 'live.json', 'pull_request');
    assert.ok(second.length > 0);
    assert.deepEqual(third, live);
    assert.deepEqual([...first, ...second, ...third].sort(), [...all].sort());
    if (extra.length) assert.ok(first.includes(added.id));
    for (const event of ['push', 'schedule', 'workflow_dispatch'])
      assert.deepEqual(measured(head, 'Measure this head', 'results.json', event).sort(), all.filter(id => !live.includes(id)).sort(), event);
  }
});

test('the base numbers are uploaded before any row of the pull request runs beside them', () => {
  const at = match => { const i = base.steps.findIndex(match); assert.notEqual(i, -1); return i; };
  const own = at(s => s.run?.includes('--rows scripts/ratchet/rows.json'));
  assert.equal(base.steps[own].name, 'Measure the rest of this head');
  assert.equal(base.steps.filter(s => s.run?.includes('run-rows.mjs')).length, 2);
  const order = [at(s => s.id === 'measure'), at(s => s.id === 'upload'), at(s => s.name === 'Remove the base tree'),
    at(s => s.name === 'Compile guard hooks'), own, at(s => s.id === 'upload-second')];
  assert.deepEqual(order, [...order].sort((a, b) => a - b));
  // Without base rows there is no base tree or upload, yet the PR's own rows are still owed.
  assert.equal(base.steps[order[2]].if, "steps.measure.outputs.no_rows != 'true'");
  for (const i of [order[3], own, order[5]]) assert.equal(base.steps[i].if, undefined);
  for (const s of base.steps) assert.equal(s['continue-on-error'] ?? false, false);
});

test('failed, skipped or cancelled measurements cannot skip the required check', () => {
  const setup = gate.steps[0];
  assert.match(setup.uses, /^actions\/setup-node@[a-f0-9]{40}$/);
  assert.equal(gate.steps[1], check);
  for (const item of [gate, setup, check]) assert.equal(item['continue-on-error'] ?? false, false);
  assert.equal(setup.if, undefined);
  assert.equal(check.if, undefined);
  assert.equal(check.env.HEAD_RESULT, expr('needs.ratchet-head.result'));
  assert.equal(check.env.BASE_RESULT, expr('needs.ratchet-base.result'));
  for (const event of ['pull_request', 'schedule', 'push', 'workflow_dispatch']) {
    const pr = event === 'pull_request';
    for (const h of ['success', 'failure', 'skipped', 'cancelled'])
      for (const b of ['success', 'failure', 'skipped', 'cancelled']) {
        const env = { HEAD_RESULT: h, BASE_RESULT: b, GITHUB_EVENT_NAME: event, HEAD_ID: '1', BASE_ID: pr ? '2' : '', SECOND_ID: pr ? '3' : '', NO_ROWS: '' };
        assert.equal(run(check.run, env).status === 0, h === 'success' && b === (pr ? 'success' : 'skipped'),
          `${event} head=${h} base=${b}`);
      }
  }
  const ok = { HEAD_RESULT: 'success', BASE_RESULT: 'success', GITHUB_EVENT_NAME: 'pull_request', HEAD_ID: '1', BASE_ID: '2', SECOND_ID: '3' };
  for (const change of [{ HEAD_ID: '' }, { BASE_ID: '' }, { SECOND_ID: '' }, { SECOND_ID: 'x' }, { NO_ROWS: 'true' },
    { BASE_ID: '', NO_ROWS: 'true', SECOND_ID: '' }])
    assert.notEqual(run(check.run, { ...ok, ...change }).status, 0);
  assert.equal(run(check.run, { ...ok, BASE_ID: '', NO_ROWS: 'true' }).status, 0);
});

test('reruns consume the retained or replaced producer IDs, never a guessed attempt', () => {
  for (const [job, kind, file, output, uploadId] of [[head, 'head', 'results', 'artifact', 'upload'],
    [base, 'base', 'baseline', 'artifact', 'upload'], [base, 'second', 'second', 'second', 'upload-second']]) {
    const upload = job.steps.find(s => s.id === uploadId);
    assert.match(upload.uses, /^actions\/upload-artifact@[a-f0-9]{40}$/);
    assert.equal(upload.with.name, 'ratchet-' + kind + '-${{ github.run_attempt }}');
    assert.equal(upload.with.path, '${{ runner.temp }}/' + file + '.json');
    assert.equal(upload.with['if-no-files-found'], 'error');
    assert.equal(job.outputs[output], expr('steps.' + uploadId + '.outputs.artifact-id'));
    const id = expr('needs.' + job.name + '.outputs.' + output);
    const download = gate.steps.find(s => s.with?.['artifact-ids'] === id);
    assert.match(download.uses, /^actions\/download-artifact@[a-f0-9]{40}$/);
    assert.equal(download.with.path, '${{ runner.temp }}/' + kind);
    assert.equal(check.env[kind.toUpperCase() + '_ID'], id);
  }
  assert.equal(base.outputs.no_rows, expr('steps.measure.outputs.no_rows'));
  assert.equal(base.steps.find(s => s.id === 'upload').if, "steps.measure.outputs.no_rows != 'true'");
  assert.equal(gate.steps.find(s => s.with?.path === '${{ runner.temp }}/base').if,
    "github.event_name == 'pull_request' && needs.ratchet-base.outputs.no_rows != 'true'");
  assert.equal(gate.steps.find(s => s.with?.path === '${{ runner.temp }}/second').if, "github.event_name == 'pull_request'");
  assert.equal(check.env.NO_ROWS, expr('needs.ratchet-base.outputs.no_rows'));
  assert.doesNotMatch(step(base, 'Measure the base').run, /\|\| true/);
  assert.doesNotMatch(step(gate, 'Ratchet table').run, /-f .*baseline/);
  assert.ok(step(gate, 'Ratchet table').run.includes('--baseline "$RUNNER_TEMP/base/baseline.json"'));
});

test('only an empty successful base tree lookup declares bootstrap', t => {
  const script = step(base, 'Measure the base').run;
  const dir = mkdtempSync('scripts/tests/.ratchet-jobs-');
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const probe = code => run(`git() { [[ "$1" == ls-tree ]] || return 2; return ${code}; }\n${script}`,
    { BASE_SHA: 'b', GITHUB_OUTPUT: dir + '/output' });
  assert.notEqual(probe(1).status, 0);
  assert.equal(probe(0).status, 0);
  assert.equal(readFileSync(dir + '/output', 'utf8'), 'no_rows=true\n');
});

const ids = ['fixed', 'live-tier-freshness', 'ruleset-strict'];
const rows = { schema: 1, rows: ids.map(id => ({ id, runner: 'ci', kind: 'real', metric: id, direction: 'pass',
  bug_sha: 'a'.repeat(40), fix_sha: 'b'.repeat(40), ceiling: true, command: 'true' })) };
test('row filters are strict and complementary', () => {
  const measure = opts => Object.keys(runRows({ rows, runner: 'ci', head: 'h', ...opts }).results);
  assert.deepEqual(measure({ only: ids.slice(1) }), ids.slice(1));
  assert.deepEqual(measure({ exclude: ids.slice(1) }), ['fixed']);
  assert.throws(() => measure({ only: ['fixed'], exclude: ids.slice(1) }), /choose either --only or --exclude/);
  for (const key of ['only', 'exclude']) assert.throws(() => measure({ [key]: ['absent'] }), /unknown/);
});

test('join CLI reads both artifacts and rejects a false no-rows declaration', t => {
  const dir = mkdtempSync('scripts/tests/.ratchet-join-');
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  for (const name of ['head', 'base', 'second']) mkdirSync(dir + '/' + name);
  const doc = { runner: 'ci', head_sha: 'HEAD', results: {} };
  const store = (file, results = {}) => writeFileSync(dir + '/' + file, JSON.stringify({ ...doc, results }));
  for (const file of ['head/results.json', 'base/baseline.json', 'second/second.json', 'live.json']) store(file);
  const invoke = (NO_ROWS, change = {}) => run('node scripts/ratchet/join-results.mjs', {
    ...workflow.env, RUNNER_TEMP: dir, HEAD_SHA: 'HEAD', BASE_SHA: 'HEAD', GITHUB_EVENT_NAME: 'pull_request', NO_ROWS, ...change,
  });
  const ok = invoke('');
  assert.equal(ok.status, 0, ok.stderr);
  assert.deepEqual(JSON.parse(readFileSync(dir + '/results.json', 'utf8')), doc);
  const mismatch = invoke('true');
  assert.notEqual(mismatch.status, 0);
  assert.match(mismatch.stderr, /base row file disagrees with measurement/);
  // The workflow's own list decides which file a row may come from.
  const [listed] = workflow.env.RATCHET_BASE_JOB_ROWS.split(',');
  store('second/second.json', { [listed]: true });
  assert.equal(invoke('').status, 0);
  assert.deepEqual(JSON.parse(readFileSync(dir + '/results.json', 'utf8')).results, { [listed]: true });
  assert.match(invoke('', { RATCHET_BASE_JOB_ROWS: '' }).stderr, /MISSING: RATCHET_BASE_JOB_ROWS/);
  store('head/results.json', { [listed]: true });
  assert.match(invoke('').stderr, /unexpected head row/);
  // Other events have one measuring job, which may hold every fixed row. No second file is read.
  rmSync(dir + '/second', { recursive: true });
  assert.notEqual(invoke('').status, 0);
  assert.equal(invoke('', { GITHUB_EVENT_NAME: 'push' }).status, 0);
});

test('join checks both identities, provenance, duplicate keys and real bootstrap', async () => {
  const { joinResults, parseMeasurement } = await import('../ratchet/join-results.mjs');
  const fixed = { runner: 'ci', head_sha: 'h', results: { fixed: true } };
  const live = { ...fixed, results: { 'live-tier-freshness': true, 'ruleset-strict': true } };
  const baseline = { ...fixed, head_sha: 'b', results: {} };
  const joined = { ...fixed.results, ...live.results };
  const join = change => joinResults({ rows, head: 'h', base: 'b', baseRows: rows, fixed, live, baseline, ...change });
  assert.deepEqual(join().results, joined);
  assert.equal(evaluate({ rows, results: join(), head: 'h', baseRows: rows, runner: 'ci' }).ok, true);
  assert.deepEqual(parseMeasurement(JSON.stringify(fixed)), fixed);
  assert.deepEqual(join({ baseRows: null, baseline: null }), join());
  for (const change of [{ baseline: null }, { baseRows: null }, { baseline: { ...baseline, head_sha: 'h' } },
    { baseline: { ...baseline, results: { unknown: true } } }, { baseline: { ...baseline, runner: 'mac' } },
    { fixed: { ...fixed, head_sha: 'b' } },
    { live: { ...live, head_sha: 'b' } }, { fixed: { ...fixed, results: joined } },
    { fixed: live, live: fixed }, { live: { ...live, results: { fixed: true } } }])
    assert.throws(() => join(change));
  assert.throws(() => parseMeasurement('{"results":{"fixed":false,"fi\\u0078ed":true}}'), /MISSING/);
  for (const key of ['fixed', 'live']) {
    const results = join({ [key]: { ...fixed, results: {} } });
    const verdict = evaluate({ rows, results, head: 'h', baseRows: rows, runner: 'ci' });
    assert.equal(verdict.ok, false);
    assert.ok(verdict.rows.some(r => r.status === 'MISSING'));
  }
});

test('join refuses a doubled, swapped, foreign or missing second file and a pass row in the baseline', async () => {
  const { joinResults } = await import('../ratchet/join-results.mjs');
  const split = { schema: 1, rows: [...rows.rows, { ...rows.rows[0], id: 'other' }, { ...rows.rows[0], id: 'size', direction: 'max', ceiling: 5 }] };
  const doc = (results, head_sha = 'h') => ({ runner: 'ci', head_sha, results });
  const parts = { fixed: doc({ fixed: true, size: 4 }), second: doc({ other: true }),
    live: doc({ 'live-tier-freshness': true, 'ruleset-strict': true }), baseline: doc({ size: 3 }, 'b') };
  const join = change => joinResults({ rows: split, baseRows: split, head: 'h', base: 'b', secondIds: ['other'], ...parts, ...change });
  const judge = results => evaluate({ rows: split, baseRows: split, results, baseline: parts.baseline, head: 'h', runner: 'ci' });
  assert.deepEqual(Object.keys(join().results).sort(), split.rows.map(r => r.id).sort());
  assert.equal(judge(join()).ok, true);
  for (const [change, message] of [
    [{ fixed: doc({ fixed: true, size: 4, other: true }) }, /unexpected head row other/],
    [{ second: doc({ other: true, fixed: true }) }, /unexpected second head row fixed/],
    [{ fixed: parts.second, second: parts.fixed }, /unexpected head row other/],
    [{ second: doc({ other: true }, 'b') }, /invalid second head measurement/],
    [{ second: null }, /invalid second head measurement/],
    [{ second: { ...parts.second, runner: 'mac' } }, /invalid second head measurement/],
    [{ secondIds: [] }, /unexpected second head row other/],
    [{ secondIds: ['other', 'ruleset-strict'], second: doc({ 'ruleset-strict': true }) }, /unexpected second head row ruleset-strict/],
    [{ baseline: doc({ size: 3, fixed: true }, 'b') }, /unexpected base row fixed/],
  ]) assert.throws(() => join(change), message);
  const verdict = judge(join({ second: doc({}) }));
  assert.equal(verdict.ok, false);
  assert.equal(verdict.rows.find(r => r.id === 'other').status, 'MISSING');
});

test('a baseline without pass rows changes no verdict, status or delta', () => {
  const perf = { id: 'speed', kind: 'perf', runner: 'ci', metric: 'latency_p50_ms', direction: 'max', ceiling: 100, repeats: 1, status: 'enforced', command: 'echo 5' };
  const mixed = { schema: 1, rows: [...rows.rows, { ...rows.rows[0], id: 'size', direction: 'max', ceiling: 5 }, perf] };
  const good = { fixed: true, 'live-tier-freshness': true, 'ruleset-strict': true, size: 4, speed: { samples: [5] } };
  const numbers = { size: 3, speed: { samples: [5] } };
  const judge = (results, baseline) => evaluate({ rows: mixed, baseRows: mixed, head: 'h', runner: 'ci',
    results: { head_sha: 'h', results }, baseline: { head_sha: 'b', results: baseline } });
  const strip = verdict => ({ ...verdict, rows: verdict.rows.map(({ baseline, ...row }) => row) });
  for (const change of [{}, { fixed: false }, { fixed: undefined }, { fixed: { cannot_run: 'python3' } }, { size: 6 }]) {
    const values = { ...good, ...change };
    const bare = judge(values, numbers);
    assert.equal(bare.ok, !Object.keys(change).length);
    for (const value of [true, false]) {
      const full = judge(values, { ...numbers, fixed: value, 'live-tier-freshness': value, 'ruleset-strict': value });
      assert.deepEqual(strip(full), strip(bare));
    }
    assert.match(renderTable(bare, { marker: 'm' }), /\| `fixed` fixed \| real \| — \|/);
  }
  const unbanded = judge(good, { size: 3 });
  assert.equal(unbanded.ok, false);
  assert.equal(unbanded.rows.find(r => r.id === 'speed').status, 'FAIL');
});

test('the title says what the baseline measured, only where there is one', t => {
  const dir = mkdtempSync('scripts/tests/.ratchet-title-');
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const title = (event, NO_ROWS = '') => {
    const out = run('node() { printf "%s\\n" "$@"; }\n' + step(gate, 'Ratchet table').run, { RUNNER_TEMP: dir, HEAD_SHA: 'h',
      BASE_SHA: 'b', GITHUB_EVENT_NAME: event, NO_ROWS, SAME_REPO: 'false', GITHUB_STEP_SUMMARY: dir + '/summary' });
    assert.equal(out.status, 0, out.stderr);
    const lines = out.stdout.split('\n');
    return [lines[lines.indexOf('--title') + 1], lines.includes('--baseline')];
  };
  assert.deepEqual(title('pull_request'), ['Ratchet table (CI rows; baseline measures numbers only)', true]);
  for (const args of [['pull_request', 'true'], ['push'], ['workflow_dispatch']])
    assert.deepEqual(title(...args), ['Ratchet table (CI rows)', false]);
});

test('a missing base number leaves the table free to judge the repair and ordinary PRs', async () => {
  const { joinResults } = await import('../ratchet/join-results.mjs');
  const numeric = { schema: 1, rows: [{ ...rows.rows[0], direction: 'max', ceiling: 5 }, ...rows.rows.slice(1)] };
  const live = { runner: 'ci', head_sha: 'h', results: { 'live-tier-freshness': true, 'ruleset-strict': true } };
  const baseline = { ...live, head_sha: 'b', results: {} };
  const inputs = { rows: numeric, baseRows: numeric, head: 'h', runner: 'ci', baseline };
  for (const [values, status] of [[{ fixed: 4 }, 'PASS'], [{}, 'MISSING'], [{ fixed: 6 }, 'FAIL']]) {
    const fixed = { ...live, results: values };
    const original = evaluate({ ...inputs, results: { ...live, results: { ...values, ...live.results } } });
    const results = joinResults({ ...inputs, base: 'b', fixed, live });
    const verdict = evaluate({ ...inputs, results });
    assert.deepEqual(verdict, original);
    assert.equal(verdict.rows[0].status, status);
    assert.equal(verdict.rows[0].delta, null);
    assert.equal(verdict.ok, status === 'PASS');
  }
});

function macRetry(runs, jobs) {
  const script = readFileSync('scripts/ratchet/local-run.sh', 'utf8').split('# A comment does not re-trigger')[1].split('\n').slice(1).join('\n').split('\nfi\n')[0];
  return run(`gh() {
    case "$1 $2" in
      'run list') echo 88 ;;
      'api repos/org/repo/actions/workflows/ratchet.yml/runs?event=pull_request&head_sha=h'*) echo "$RUNS" ;;
      'run view') if [ -n "$JOBS" ]; then echo "$JOBS"; else
        printf '{"jobs":[{"name":"ratchet-head","conclusion":"success"},{"name":"ratchet-base","conclusion":"success"},{"name":"ratchet","databaseId":%s}]}' "$3"
        fi ;;
      'run rerun') echo "$*" ;;
      *) return 1 ;;
    esac
  }
  ${script}`, { PR: '31', HEAD: 'h', REPO_SLUG: 'org/repo', RUNS: JSON.stringify({ workflow_runs: runs }),
    JOBS: jobs ? JSON.stringify({ jobs }) : '' });
}
const measurement = (id, ...numbers) => ({ id, event: 'pull_request', head_sha: 'h', pull_requests: numbers.map(number => ({ number })) });

test('Mac post retries only the measured PR sharing a head', () => {
  const out = macRetry([measurement(88, 30), { ...measurement(89, 31), head_sha: 'previous' },
    { ...measurement(90, 31), event: 'push' }, measurement(91, 31), measurement(92, 31)]);
  assert.equal(out.status, 0, out.stderr);
  assert.equal(out.stdout.trim(), 'run rerun --job 91 --repo org/repo');
});

test('Mac post skips a shared head without an unambiguous PR', () => {
  for (const row of [measurement(88, 30, 31), measurement(88), measurement(88, 30)]) {
    const out = macRetry([row]);
    assert.equal(out.status, 0, out.stderr);
    assert.doesNotMatch(out.stdout, /run rerun/);
    assert.match(out.stderr, /PR #31.*skipping/i);
  }
});

test('Mac post chooses the final job only with both successful measurements', () => {
  const jobs = ['ratchet-head', 'ratchet-base', 'ratchet'].map((name, i) => ({ name, databaseId: 90 + i, conclusion: 'success' }));
  for (const [list, partial] of [[jobs, true], [jobs.slice(1), false], [jobs.slice(0, 2), false],
    [jobs.map((j, i) => i === 1 ? { ...j, conclusion: 'failure' } : j), false]]) {
    const out = macRetry([measurement(88, 31)], list);
    assert.equal(out.status, 0, out.stderr);
    assert.match(out.stdout, /run rerun/);
    assert.equal(out.stdout.includes('--job 92'), partial);
  }
});
