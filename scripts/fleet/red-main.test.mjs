import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync, unlinkSync, rmdirSync, readdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { executeRelay, readConfig } from './ratchet-inbox-relay.mjs';

const start = Date.parse('2026-11-12T00:00:00Z');
const names = ['golems', 'brainlayer', 'voicelayer', 'tokenlayer'];
const route = name => ({ name, inbox: `/srv/${name}.md`, host: `${name}.example` });
const run = (id, conclusion = 'failure', workflow_id = 1) => ({
  id, workflow_id, event: 'push', head_branch: 'stable/v1', status: 'completed', conclusion,
  updated_at: new Date(start + (id - 1) * 60000).toISOString(),
  created_at: new Date(start + (id - 1) * 60000).toISOString(),
  head_sha: id.toString(16).padStart(40, '0'), name: `build-${workflow_id}`,
});

function fixture(t) {
  const dir = mkdtempSync(join(tmpdir(), 'relay-'));
  t.after(() => {
    for (const file of readdirSync(dir)) unlinkSync(join(dir, file));
    rmdirSync(dir);
  });
  const path = join(dir, 'state');
  const settings = { owner: route('owner'), escalate: route('orc'), sshHost: 'legacy.example',
    remoteInbox: '/srv/old.md', localOutbox: join(dir, 'outbox'),
    redMain: Object.fromEntries([...names, 'shared'].map(name => [name, route(name)])) };
  const posts = [], calls = [], runs = {}, ratchet = [];
  const state = () => JSON.parse(readFileSync(path));
  const options = { path, config: () => settings, scheduled: true, fetch() {},
    collect() { ratchet.push(true); return { incident: null, rows: [] }; },
    api(endpoint) {
      calls.push(endpoint);
      if (endpoint.startsWith('user/repos?')) return [];
      const name = endpoint.split('/')[2];
      if (endpoint.endsWith('/' + name)) return { default_branch: 'stable/v1' };
      if (endpoint.endsWith('/workflows?per_page=100')) return { total_count: 2, workflows: [1, 2].map(id => ({ id, state: 'active' })) };
      if (endpoint.includes('/jobs?')) return { jobs: [{ name: 'tests', conclusion: 'failure' }, { name: 'ok', conclusion: 'success' }] };
      if (!endpoint.endsWith('/actions/runs?event=push&branch=stable%2Fv1&status=completed&per_page=100')) throw Error('wrong filter');
      return { workflow_runs: runs[name] ?? [] };
    },
    ssh(text, config) { posts.push({ text, host: config.sshHost }); },
  };
  const tick = (minutes = 0, overrides = {}) => executeRelay({ ...options, now: start + minutes * 60000, ...overrides });
  const lines = host => posts.filter(p => p.host === host + '.example' && p.text.includes('### red-main')).map(p => p.text);
  return { path, state, settings, options, runs, calls, ratchet, posts, tick, lines };
}

test('ten failures open one spell and one success clears it at both destinations', t => {
  const f = fixture(t);
  for (let i = 1; i <= 10; i++) {
    (f.runs.golems ??= []).unshift(run(i));
    assert.equal(f.tick(i), 0);
  }
  f.runs.golems.unshift(run(11, 'success'));
  f.tick(11); f.tick(12);
  for (const host of ['shared', 'golems']) {
    const lines = f.lines(host);
    assert.equal(lines.length, 2);
    assert.ok(lines[0].includes(`RED build-1 | tests | since ${run(1).updated_at} | ${run(1).head_sha} |`));
    assert.match(lines[0], /runs\/1\n$/);
    assert.match(lines[1], /GREEN .*runs\/11\n$/);
  }
  assert.equal(f.calls.length, 8 * 12 + 11 + 1 + 1); // daily repository list
});

test('older rerun passing cannot clear a newer failure or restart escalation', t => {
  const f = fixture(t);
  f.runs.golems = [run(3), run(2), run(1, 'success')];
  f.tick(3);
  f.runs.golems[1] = run(2, 'success');
  f.tick(15);
  assert.equal(f.lines('golems').length, 1);
  assert.equal(f.lines('shared').length, 1);
  f.tick(121);
  assert.match(f.lines('orc')[0], /STILL RED .*runs\/2\n$/);
});

test('two simultaneous failures clear independently only on the newest result', t => {
  const f = fixture(t);
  f.runs.brainlayer = [run(3, 'timed_out'), run(2, 'startup_failure', 2), run(1, 'action_required')];
  f.tick(3);
  assert.equal(f.lines('shared').length, 2);
  assert.match(f.lines('brainlayer')[0], /runs\/1\n$/);
  f.runs.brainlayer.unshift(run(4, 'success', 2), run(5, 'failure', 2));
  f.tick(6);
  assert.equal(f.lines('brainlayer').length, 2);
  f.runs.brainlayer.unshift(run(6, 'success', 2));
  f.tick(7);
  assert.match(f.lines('brainlayer')[2], /GREEN build-2/);
  assert.equal(f.lines('golems').length, 0);
});

test('cancelled, skipped, running and unrelated runs leave red until success', t => {
  const f = fixture(t);
  f.runs.golems = [run(2, 'cancelled'), run(1)]; f.tick();
  assert.equal(f.lines('shared').length, 1);
  f.runs.golems = [run(2, 'cancelled'), run(3, 'skipped'), { ...run(4, 'success'), status: 'in_progress' },
    { ...run(5, 'success'), event: 'pull_request' }, { ...run(6, 'success'), head_branch: 'topic' }];
  f.tick(15);
  assert.equal(f.lines('shared').length, 1);
  f.runs.golems.push(run(7, 'success')); f.tick(30);
  assert.match(f.lines('shared')[1], /GREEN/);
});

for (const conclusion of ['failure', 'action_required', 'startup_failure', 'timed_out']) {
  test(`first observation of ${conclusion} is red`, t => {
    const f = fixture(t);
    f.runs.golems = [run(1, conclusion)];
    f.tick();
    assert.match(f.lines('golems')[0], /RED build-1/);
  });
}

test('escalate exactly once at two hours even when the same run stays newest', t => {
  const f = fixture(t);
  f.runs.voicelayer = [run(1)];
  f.tick(); f.tick(119); assert.equal(f.lines('orc').length, 0);
  f.tick(120); assert.equal(f.lines('orc').length, 1);
  f.tick(240); assert.equal(f.lines('orc').length, 1);
  assert.match(f.lines('orc')[0], /voicelayer STILL RED/);
});

test('run start counts a forty minute build toward two hours despite a later edit', t => {
  const f = fixture(t);
  const started = new Date(start + 600000).toISOString();
  f.runs.golems = [{ ...run(1), run_started_at: started, updated_at: '2026-12-26T00:00:00Z' }];
  f.tick(50);
  assert.ok(f.lines('shared')[0].includes('since ' + started));
  f.runs.golems[0].run_started_at = new Date(start + 3600000).toISOString();
  f.tick(129);
  assert.deepEqual(f.lines('orc'), []);
  f.tick(130);
  assert.match(f.lines('orc')[0], /STILL RED/);
});

test('run start falls back to creation and repairs a saved update date', t => {
  const f = fixture(t);
  const updated_at = '2026-12-26T00:00:00Z';
  f.runs.golems = [{ ...run(1), run_started_at: null, updated_at }];
  f.tick();
  assert.ok(f.lines('shared')[0].includes('since ' + run(1).created_at));
  const saved = f.state();
  const spell = saved.branches.golems.active[1];
  delete spell.fromStart;
  spell.since = updated_at;
  writeFileSync(f.path, JSON.stringify(saved));
  f.tick(120);
  assert.ok(f.lines('orc')[0].includes('since ' + run(1).created_at));
});

test('run start rejects malformed timestamps before changing state', t => {
  for (const fields of [{ run_started_at: 'bad' }, { run_started_at: 1 }, { created_at: null }]) {
    const f = fixture(t);
    f.runs.golems = [{ ...run(1), ...fields }];
    f.tick();
    assert.equal(f.state().readFailures.golems, 1);
    assert.deepEqual(f.lines('shared'), []);
  }
});

test('late job read failure rolls back the repository only and reports once per outage', t => {
  const f = fixture(t);
  f.runs.golems = [run(1)]; f.tick();
  const before = f.state().branches.golems;
  f.runs.golems = [run(2, 'success'), run(3, 'failure', 2)];
  f.runs.tokenlayer = [run(4)];
  const broken = { api(endpoint) {
    if (endpoint.includes('/runs/3/jobs')) throw Error('private error');
    return f.options.api(endpoint);
  } };
  f.tick(60, broken);
  assert.equal(f.lines('orc').length, 0);
  f.tick(75, broken); f.tick(90, broken);
  assert.deepEqual(f.state().branches.golems, before);
  assert.equal(f.lines('golems').length, 1);
  assert.equal(f.lines('tokenlayer').length, 1);
  assert.equal(f.ratchet.length, 2);
  assert.equal(f.lines('orc').length, 1);
  assert.match(f.lines('orc')[0], /READ FAILED/);
  assert.doesNotMatch(JSON.stringify(f.posts), /private error/);
  const offline = { api(endpoint) {
    if (endpoint.endsWith('/golems')) throw Error('offline');
    return f.options.api(endpoint);
  } };
  f.tick(105); f.tick(120, offline); f.tick(135, offline);
  assert.equal(f.lines('orc').filter(line => line.includes('READ FAILED')).length, 2);
});

test('repeated failed delivery writes one audit copy per queued line', t => {
  const f = fixture(t);
  f.runs.golems = [run(1)];
  const offline = { ssh(text, config) {
    if (config.sshHost === 'golems.example') throw Error('offline');
    f.options.ssh(text, config);
  } };
  for (const minute of [0, 15, 30]) assert.equal(f.tick(minute, offline), 1);
  assert.equal(readFileSync(f.settings.localOutbox, 'utf8'), f.state().branchQueue[0].text);
  f.tick(45);
  assert.equal(f.lines('golems').length, 1);
});

test('old pending survives, new posts persist before delivery and retry only the failed destination', t => {
  const f = fixture(t);
  writeFileSync(f.path, JSON.stringify({ pending: ['old message'], warned: ['prior'] }));
  f.runs.golems = [run(1)];
  let saved;
  assert.equal(f.tick(0, { ssh(text, config) {
    if (config.sshHost === 'golems.example') { saved = f.state(); throw Error('offline'); }
    f.options.ssh(text, config);
  } }), 1);
  assert.equal(saved.branchQueue.length, 2);
  assert.deepEqual(saved.pending, ['old message']);
  assert.deepEqual(f.state().warned, ['prior']);
  assert.ok(f.posts.some(p => p.text === 'old message' && p.host === 'legacy.example'));
  assert.equal(f.state().branchQueue.length, 1);
  delete f.settings.redMain;
  f.tick(15);
  assert.equal(f.lines('golems').length, 1);
  assert.equal(f.lines('shared').length, 1);
  assert.deepEqual(f.state().branchQueue, []);
});

function workflow(f, source) {
  return { api(endpoint) {
    if (endpoint.endsWith('/workflows?per_page=100')) {
      f.calls.push(endpoint);
      return { total_count: 1, workflows: [{ id: 1, state: 'active', path: '.github/workflows/new name.yml' }] };
    }
    if (endpoint.includes('/contents/')) {
      f.calls.push(endpoint);
      if (source === null) throw Error('missing');
      return typeof source === 'string' ? { encoding: 'base64', content: Buffer.from(source).toString('base64') } : source;
    }
    return f.options.api(endpoint);
  } };
}

test('retired push trigger prevents a new red', t => {
  for (const source of ['on: pull_request', '"on": [pull_request, "workflow_dispatch"] # push',
    "name: push\n'on': # push\n  - 'pull_request'\n  - schedule", 'on:\n- pull_request',
    'on: {pull_request: {}, workflow_dispatch: null}',
    'on:\n  "pull_request":\n    branches: [push]\n  workflow_dispatch:\njobs:\n  push: {}']) {
    const f = fixture(t);
    f.runs.golems = [{ ...run(1), path: '.github/workflows/old.yml' }];
    f.tick(180, workflow(f, source));
    assert.deepEqual(f.lines('shared'), [], source);
    assert.deepEqual(f.state().branches.golems.active, {});
    assert.ok(f.calls.includes(f.calls[0] + '/contents/.github/workflows/new%20name.yml?ref=stable%2Fv1'));
    assert.equal(f.calls.length, 11);
  }
});

test('retired push trigger closes once even without visible history', t => {
  for (const visible of [true, false]) {
    const f = fixture(t);
    f.runs.golems = [run(1)];
    f.tick(0, workflow(f, 'on: push'));
    if (!visible) f.runs.golems = [];
    f.calls.length = 0;
    f.tick(120, workflow(f, 'on: pull_request'));
    assert.equal(f.calls.length, 10);
    f.tick(135, workflow(f, 'on: pull_request'));
    for (const host of ['shared', 'golems']) {
      assert.equal(f.lines(host).length, 2);
      assert.match(f.lines(host)[1], /CLOSED: workflow no longer runs on pushes/);
    }
    assert.deepEqual(f.lines('orc'), []);
  }
});

test('push filters, unknown syntax and unavailable files keep alerts', t => {
  for (const source of ['on: push', 'on: [pull_request, "push"]', "on:\n - schedule\n - 'push'",
    'on:\n  pull_request:\n  "push":\n    tags: [v*]', 'on: {push: {}, schedule: {}}',
    'on: *events', 'on:\n  <<: *events', 'on: [pull_request,', 'jobs:\n  on: pull_request',
    null, { encoding: 'base64', content: 'b246IHB1bGxfcmVxdWVzdA==!' }]) {
    const f = fixture(t);
    f.runs.golems = [run(1)];
    f.tick(0, workflow(f, source));
    f.tick(120, workflow(f, source));
    assert.match(f.lines('shared')[0], /RED build/);
    assert.match(f.lines('orc')[0], /STILL RED/);
    assert.deepEqual(f.state().readFailures, {});
  }
});

const prefix = Buffer.from('on:\n  pull_request:\n');
for (const [problem, file] of [
  ['cut off before push', { content: prefix.toString('base64'), size: prefix.length + Buffer.byteLength('  push:\n') }],
  ['invalid UTF-8', { content: Buffer.concat([prefix, Buffer.from([0x23, 0xff])]).toString('base64') }],
  ['wrong encoding', { encoding: 'none', content: prefix.toString('base64') }],
]) test(`workflow contents ${problem} keep the alert open`, t => {
  const f = fixture(t);
  f.runs.golems = [run(1)];
  f.tick(0, workflow(f, 'on: push'));
  f.tick(120, workflow(f, { encoding: 'base64', ...file }));
  assert.match(f.lines('orc')[0], /STILL RED/);
  assert.doesNotMatch(f.lines('shared').join(''), /CLOSED/);
});

test('same name workflows carry distinct file paths with one contents read each', t => {
  const f = fixture(t);
  f.runs.golems = [1, 2].map(id => ({ ...run(id, 'failure', id), name: 'Build', path: `.github/workflows/${id}.yml` }));
  f.tick();
  assert.equal(f.calls.length, 14);
  for (const id of [1, 2]) assert.ok(f.lines('shared')[id - 1].includes(`Build (.github/workflows/${id}.yml)`));
});

test('Markdown punctuation in names and paths cannot shape the alert', t => {
  const f = fixture(t);
  const name = '# [link](url) | `code` <tag>';
  f.runs.golems = [{ ...run(1), name, path: name }];
  f.tick(0, { api: endpoint => endpoint.includes('/jobs?') ?
    { jobs: [{ name, conclusion: 'failure' }] } : f.options.api(endpoint) });
  const body = f.lines('shared')[0].split('golems RED ')[1];
  assert.equal(body.split('|').length, 5);
  assert.doesNotMatch(body, /[#`[\]<>]/);
  assert.match(body, /link/);
});

test('workflow and job names cannot add lines, mentions or unbounded text', t => {
  const f = fixture(t);
  const hostile = 'abc\n### @fake\r\x1b\u2028\u202e' + 'x'.repeat(500);
  f.runs.golems = [{ ...run(1), name: hostile }];
  f.tick(0, { api: endpoint => endpoint.includes('/jobs?') ?
    { jobs: Array(20).fill({ name: hostile, conclusion: 'failure' }) } : f.options.api(endpoint) });
  const [line] = f.lines('shared');
  assert.ok(line.length < 1000);
  assert.doesNotMatch(line.slice(1, -1), /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]|@fake/u);
});

test('fourth tick allows startup jitter from minute 55', t => {
  for (const minute of [54, 55, 59.99, 61]) {
    const f = fixture(t);
    for (const tick of [0, 15, 30, 45, minute]) f.tick(tick);
    assert.equal(f.ratchet.length, minute < 55 ? 1 : 2, String(minute));
  }
});

test('quarter-hour template polls all four and leaves ratchet hourly', t => {
  const plist = readFileSync(new URL('com.golems.ratchet-inbox-relay.plist.template', import.meta.url), 'utf8');
  assert.match(plist, /StartInterval<\/key>\s*<integer>900</);
  assert.match(plist, /<string>--scheduled<\/string>/);
  const f = fixture(t);
  for (const name of names) f.runs[name] = [{ ...run(1), path: '.github/workflows/build.yml' }];
  f.tick(); assert.equal(f.calls.length, 21);
  for (const minute of [15, 30, 45, 60]) f.tick(minute);
  assert.equal(f.calls.length, 85);
  assert.equal(f.ratchet.length, 2);
  assert.equal(f.lines('shared').length, 4);
});

test('watch config requires every safe lead, shared and escalation route', t => {
  const f = fixture(t);
  const check = settings => { writeFileSync(f.path, JSON.stringify(settings)); return readConfig(f.path); };
  assert.deepEqual(check(f.settings), f.settings);
  assert.throws(() => check({ ...f.settings, escalate: undefined }), /invalid config/);
  for (const key of [...names, 'shared']) {
    for (const changes of [{ host: '-x' }, { inbox: 'relative' }, { name: 'a\nb' }, { name: ['lead'] }]) {
      const redMain = { ...f.settings.redMain, [key]: { ...route(key), ...changes } };
      assert.throws(() => check({ ...f.settings, redMain }), /invalid config/);
    }
  }
});

test('removed or disabled workflow closes once only after a complete inventory', t => {
  for (const workflows of [[], [{ id: 1, state: 'disabled_manually' }]]) {
    const f = fixture(t);
    f.tick(); assert.equal(f.calls.length, 9);
    f.runs.golems = [run(1)]; f.tick(15);
    const list = result => ({ api(endpoint) {
      if (!endpoint.includes('/workflows?')) return f.options.api(endpoint);
      if (!result) throw Error('offline');
      return result;
    } });
    f.tick(30, list(null));
    f.tick(45, list({ total_count: 1, workflows: [] }));
    assert.equal(f.lines('golems').length, 1);
    const complete = list({ total_count: workflows.length, workflows });
    f.tick(60, complete); f.tick(180, complete);
    for (const host of ['shared', 'golems']) {
      assert.equal(f.lines(host).length, 2);
      assert.match(f.lines(host)[1], /CLOSED: workflow removed/);
    }
    assert.deepEqual(f.state().branches.golems.active, {});
  }
});

test('busy repository skips history for an already tracked visible failure', t => {
  const f = fixture(t);
  f.runs.golems = [run(1)]; f.tick();
  f.runs.golems = [run(101), ...Array.from({ length: 99 }, (_, i) => run(i + 2, 'success', 2))];
  f.calls.length = 0;
  f.tick(15);
  assert.equal(f.calls.length, 9);
  assert.deepEqual(f.state().readFailures, {});
  assert.equal(f.lines('shared').length, 1);
});

test('a full repository page still finds an infrequent workflow already red', t => {
  const f = fixture(t);
  f.runs.golems = Array.from({ length: 100 }, (_, i) => run(i + 2, 'success'));
  f.tick(0, { api(endpoint) {
    if (endpoint.includes('workflows/2/runs?')) return { workflow_runs: [run(1, 'failure', 2)] };
    return f.options.api(endpoint);
  } });
  assert.match(f.lines('golems')[0], /RED build-2/);
});

test('without watcher config the hourly output matches the legacy relay byte for byte', t => {
  const f = fixture(t);
  delete f.settings.redMain;
  f.settings.configPath = '/srv/relay.json';
  const expected = [{ host: 'orc.example', text: '\n### golems-ratchet → @orc — 2026-11-12T00:00:00.000Z ROUTING: warnings now go to @owner (/srv/owner.md); escalation to @orc (/srv/orc.md); config /srv/relay.json\n' }];
  f.tick();
  assert.deepEqual(f.posts, expected);
  assert.equal(f.calls.length, 0);
});

test('without watcher config scheduled ticks between hours do no collection', t => {
  const f = fixture(t);
  delete f.settings.redMain;
  f.tick(); f.tick(15); f.tick(30); f.tick(45);
  assert.equal(f.ratchet.length, 1);
  assert.equal(f.calls.length, 0);
  assert.equal(f.posts.length, 1);
});

test('dry run previews red without changing a saved spell or appending', t => {
  const f = fixture(t);
  f.tick();
  const before = f.state();
  f.runs.golems = [run(1)];
  const printed = [];
  t.mock.method(console, 'log', line => printed.push(line));
  assert.equal(f.tick(15, { dry: true }), 0);
  assert.match(printed.join(''), /golems RED/);
  assert.deepEqual(f.state(), before);
  assert.equal(f.lines('shared').length, 0);
});
