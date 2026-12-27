import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import test from 'node:test';
import { parse } from 'yaml';
import { runRows } from '../ratchet/run-rows.mjs';
import { evaluate } from '../ratchet/table.mjs';

const workflow = parse(readFileSync('.github/workflows/ratchet.yml', 'utf8'));
const { 'ratchet-head': head, 'ratchet-base': base, ratchet: gate } = workflow.jobs;
const step = (job, name) => job.steps.find(s => s.name === name);
const check = step(gate, 'Require successful measurements');
const run = (script, env) => spawnSync('bash', ['-ec', script], { encoding: 'utf8', env: { PATH: process.env.PATH, ...env } });
const expr = key => '${{ ' + key + ' }}';

test('independent read-only measurements and an unconditional decision unless the run was cancelled', () => {
  assert.equal(gate.name, 'ratchet');
  assert.deepEqual(gate.needs, ['ratchet-head', 'ratchet-base']);
  assert.equal(gate.if, '${{ !cancelled() }}');
  assert.equal(base.if, "github.event_name == 'pull_request'");
  assert.equal(head.if, undefined);
  for (const job of [head, base]) {
    assert.equal(job.needs, undefined);
    assert.ok(Object.values(job.permissions).every(v => v === 'read'));
    assert.equal(job.permissions.contents, 'read');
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
  assert.match(step(head, 'Measure this head').run, /--exclude live-tier-freshness,ruleset-strict/);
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
        const env = { HEAD_RESULT: h, BASE_RESULT: b, GITHUB_EVENT_NAME: event, HEAD_ID: '1', BASE_ID: pr ? '2' : '', NO_ROWS: '' };
        assert.equal(run(check.run, env).status === 0, h === 'success' && b === (pr ? 'success' : 'skipped'),
          `${event} head=${h} base=${b}`);
      }
  }
  const ok = { HEAD_RESULT: 'success', BASE_RESULT: 'success', GITHUB_EVENT_NAME: 'pull_request', HEAD_ID: '1', BASE_ID: '2' };
  for (const change of [{ HEAD_ID: '' }, { BASE_ID: '' }, { NO_ROWS: 'true' }])
    assert.notEqual(run(check.run, { ...ok, ...change }).status, 0);
  assert.equal(run(check.run, { ...ok, BASE_ID: '', NO_ROWS: 'true' }).status, 0);
});

test('reruns consume the retained or replaced producer IDs, never a guessed attempt', () => {
  for (const [job, kind, file] of [[head, 'head', 'results'], [base, 'base', 'baseline']]) {
    const upload = job.steps.find(s => s.id === 'upload');
    assert.match(upload.uses, /^actions\/upload-artifact@[a-f0-9]{40}$/);
    assert.equal(upload.with.name, 'ratchet-' + kind + '-${{ github.run_attempt }}');
    assert.equal(upload.with.path, '${{ runner.temp }}/' + file + '.json');
    assert.equal(upload.with['if-no-files-found'], 'error');
    assert.equal(job.outputs.artifact, expr('steps.upload.outputs.artifact-id'));
    const id = expr('needs.ratchet-' + kind + '.outputs.artifact');
    const download = gate.steps.find(s => s.with?.['artifact-ids'] === id);
    assert.match(download.uses, /^actions\/download-artifact@[a-f0-9]{40}$/);
    assert.equal(download.with.path, '${{ runner.temp }}/' + kind);
    assert.equal(check.env[kind.toUpperCase() + '_ID'], id);
  }
  assert.equal(base.outputs.no_rows, expr('steps.measure.outputs.no_rows'));
  assert.equal(base.steps.find(s => s.id === 'upload').if, "steps.measure.outputs.no_rows != 'true'");
  assert.equal(gate.steps.find(s => s.with?.path === '${{ runner.temp }}/base').if,
    "github.event_name == 'pull_request' && needs.ratchet-base.outputs.no_rows != 'true'");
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
  for (const name of ['head', 'base']) mkdirSync(dir + '/' + name);
  const doc = { runner: 'ci', head_sha: 'HEAD', results: {} };
  for (const file of ['head/results.json', 'base/baseline.json', 'live.json'])
    writeFileSync(dir + '/' + file, JSON.stringify(doc));
  const invoke = NO_ROWS => run('node scripts/ratchet/join-results.mjs', {
    RUNNER_TEMP: dir, HEAD_SHA: 'HEAD', BASE_SHA: 'HEAD', GITHUB_EVENT_NAME: 'pull_request', NO_ROWS,
  });
  const ok = invoke('');
  assert.equal(ok.status, 0, ok.stderr);
  assert.deepEqual(JSON.parse(readFileSync(dir + '/results.json', 'utf8')), doc);
  const mismatch = invoke('true');
  assert.notEqual(mismatch.status, 0);
  assert.match(mismatch.stderr, /base row file disagrees with measurement/);
});

test('join checks both identities, provenance, duplicate keys and real bootstrap', async () => {
  const { joinResults, parseMeasurement } = await import('../ratchet/join-results.mjs');
  const fixed = { runner: 'ci', head_sha: 'h', results: { fixed: true } };
  const live = { ...fixed, results: { 'live-tier-freshness': true, 'ruleset-strict': true } };
  const baseline = { ...fixed, head_sha: 'b', results: { ...fixed.results, ...live.results } };
  const join = change => joinResults({ rows, head: 'h', base: 'b', baseRows: rows, fixed, live, baseline, ...change });
  assert.deepEqual(join().results, baseline.results);
  assert.equal(evaluate({ rows, results: join(), head: 'h', baseRows: rows, runner: 'ci' }).ok, true);
  assert.deepEqual(parseMeasurement(JSON.stringify(fixed)), fixed);
  assert.deepEqual(join({ baseRows: null, baseline: null }), join());
  for (const change of [{ baseline: null }, { baseRows: null }, { baseline: { ...baseline, head_sha: 'h' } },
    { baseline: { ...baseline, results: { unknown: true } } }, { baseline: { ...baseline, runner: 'mac' } },
    { fixed: { ...fixed, head_sha: 'b' } },
    { live: { ...live, head_sha: 'b' } }, { fixed: { ...fixed, results: baseline.results } },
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

test('a missing base number leaves the table free to judge the repair and ordinary PRs', async () => {
  const { joinResults } = await import('../ratchet/join-results.mjs');
  const numeric = { schema: 1, rows: [{ ...rows.rows[0], direction: 'max', ceiling: 5 }, ...rows.rows.slice(1)] };
  const live = { runner: 'ci', head_sha: 'h', results: { 'live-tier-freshness': true, 'ruleset-strict': true } };
  const baseline = { ...live, head_sha: 'b' };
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

test('Mac post chooses the final job only with both successful measurements', () => {
  const script = readFileSync('scripts/ratchet/local-run.sh', 'utf8').split('# A comment does not re-trigger')[1].split('\n').slice(1).join('\n').split('\nfi\n')[0];
  const jobs = ['ratchet-head', 'ratchet-base', 'ratchet'].map((name, i) => ({ name, databaseId: 90 + i, conclusion: 'success' }));
  for (const [list, partial] of [[jobs, true], [jobs.slice(1), false], [jobs.slice(0, 2), false],
    [jobs.map((j, i) => i === 1 ? { ...j, conclusion: 'failure' } : j), false]]) {
    const out = run(`gh() {
      case "$2" in
        list) [[ " $* " == *" --event pull_request "* ]] && echo 88 ;;
        view) echo "$JOBS" ;;
        rerun) echo "$*" ;;
      esac
    }
    ${script}`, { JOBS: JSON.stringify({ jobs: list }), REPO_SLUG: 'org/repo', HEAD: 'h' });
    assert.equal(out.status, 0, out.stderr);
    assert.match(out.stdout, /run rerun/);
    assert.equal(out.stdout.includes('--job 92'), partial);
  }
});
