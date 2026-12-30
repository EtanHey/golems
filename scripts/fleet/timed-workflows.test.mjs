import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync, unlinkSync, rmdirSync, readdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { executeRelay, readConfig } from './ratchet-inbox-relay.mjs';
import { repositories } from './red-main.mjs';

const start = Date.parse('2026-01-01T00:00:00Z');
const route = name => ({ name, host: name + '.example', inbox: '/srv/inbox' });
const run = (id, conclusion = 'failure', workflow_id = 1) => ({
  id, workflow_id, event: 'schedule', head_branch: 'stable/v1', status: 'completed', conclusion,
  name: 'Nightly', path: 'night.yml', created_at: new Date(start + id * 1000).toISOString(),
});
const red = () => [run(1), run(3), run(2)];
const repository = name => ({ name, fork: false, archived: false, default_branch: 'stable/v1' });

function fixture(t) {
  const dir = mkdtempSync(join(tmpdir(), 'timed-'));
  t.after(() => {
    for (const file of readdirSync(dir)) unlinkSync(join(dir, file));
    rmdirSync(dir);
  });
  const path = join(dir, 'state');
  const settings = { owner: route('owner'), escalate: route('orc'), sshHost: 'legacy.example',
    remoteInbox: '/srv/old', localOutbox: join(dir, 'outbox'),
    redMain: { ...Object.fromEntries(repositories.map(name => [name, route('push')])),
      shared: route('shared'), pine: route('lead') } };
  const f = { settings, path, repos: [repository('pine')], runs: red(), posts: [], visits: [], lists: [],
    workflows: [{ id: 1, state: 'active' }, { id: 2, state: 'active' }], inventories: [], ratchet: 0, pushes: 0,
    state: () => JSON.parse(readFileSync(path)),
    lines: (host = 'shared') => f.posts.filter(p => p.host === host + '.example').map(p => p.text),
    tick: (minutes = 0, overrides = {}) => executeRelay({ path, now: start + minutes * 60000, scheduled: true,
      config: () => settings, fetch() {},
      collect() { f.ratchet++; return { incident: null, rows: [] }; },
      ssh(text, config) { if (text.includes('### timed-workflow')) f.posts.push({ text, host: config.sshHost }); },
      api(endpoint) {
        const [, account, name] = endpoint.split('/');
        if (endpoint.startsWith('user/repos?')) {
          f.lists.push(endpoint);
          const page = Number(new URLSearchParams(endpoint.split('?')[1]).get('page'));
          if (page === f.failPage) throw Error('offline');
          return f.repos.slice(100 * (page - 1), 100 * page).map(r => ({ owner: { login: f.account }, ...r }));
        }
        if (repositories.includes(name)) {
          f.account = account;
          if (f.pushOffline) throw Error('offline');
          if (endpoint.endsWith('/' + name)) return { default_branch: 'stable/v1' };
          f.pushes++;
          return { workflow_runs: [] };
        }
        if (endpoint.endsWith('/workflows?per_page=100')) {
          f.inventories.push(name);
          if (f.inventoryOffline) throw Error('offline');
          return { total_count: f.total ?? f.workflows.length, workflows: f.workflows };
        }
        f.visits.push(name);
        if (f.offline === name) throw Error('offline');
        if (!endpoint.endsWith('/actions/runs?event=schedule&branch=stable%2Fv1&status=completed&per_page=100'))
          throw Error('wrong filter');
        return { workflow_runs: f.runs, total_count: f.count ?? f.runs.length };
      },
      ...overrides,
    }),
  };
  return f;
}

test('old relay state opens one spell per destination and clears once on newest success', t => {
  const f = fixture(t);
  writeFileSync(f.path, JSON.stringify({ pending: [], warned: ['prior'] }));
  for (let i = 0; i < 8; i++) {
    assert.equal(f.tick(i), 0);
    f.runs.push(run(4 + i));
  }
  f.runs.push(run(12, 'success'));
  f.tick(9); f.tick(10);
  assert.deepEqual(f.state().warned, ['prior']);
  for (const host of ['lead', 'shared']) {
    const lines = f.lines(host);
    assert.equal(lines.length, 2);
    assert.ok(lines[0].startsWith(`\n### timed-workflow → @${host} — pine RED Nightly (night.yml) | 3 runs in a row, last failure | since ${run(1).created_at} | https://github.com/`));
    assert.match(lines[0], /\/pine\/actions\/runs\/3\n$/);
    assert.match(lines[1], /GREEN .*runs\/12\n$/);
  }
});

for (const result of ['cancelled', 'failure', 'timed_out', 'startup_failure', 'action_required']) {
  test('three ' + result + ' runs open a spell', t => {
    const f = fixture(t);
    f.runs = red().map(r => ({ ...r, conclusion: result }));
    f.tick();
    assert.match(f.lines()[0], new RegExp('RED .*3 runs in a row, last ' + result));
  });
}

test('two failures, an older success and another workflow do not count as three', t => {
  const f = fixture(t);
  f.runs = [run(4), run(3), run(2, 'success'), run(1), run(5, 'failure', 2),
    { ...run(6), event: 'push' }, { ...run(7), head_branch: 'topic' }, { ...run(8), status: 'queued' }];
  f.tick();
  assert.deepEqual(f.visits, ['pine']);
  assert.deepEqual(f.inventories, []);
  assert.deepEqual(f.posts, []);
});

test('skipped, neutral and stale neither break nor extend the streak', t => {
  const f = fixture(t);
  f.runs = [run(1), run(2, 'skipped'), run(3), run(4, 'neutral'), run(5), run(6, 'stale')];
  f.tick();
  assert.match(f.lines()[0], /3 runs in a row.*runs\/5/);
});

test('names and file paths cannot introduce markup or recipients', t => {
  const f = fixture(t);
  f.runs = red().map(r => ({ ...r, name: '#@bot\n|', path: '<[file]>' }));
  f.tick();
  assert.match(f.lines()[0], /＃＠bot ｜ \(＜［file］＞\)/);
});

for (const workflows of [[], [{ id: 1, state: 'disabled_manually' }]]) {
  test('historical failures stay silent until active again: ' + (workflows.length ? 'disabled' : 'removed'), t => {
    const f = fixture(t);
    f.workflows = workflows;
    f.tick(); f.tick(1); f.tick(2);
    assert.deepEqual(f.posts, []);
    f.workflows = [{ id: 1, state: 'active' }];
    f.tick(3); f.tick(4);
    assert.equal(f.lines().length, 1);
    assert.match(f.lines()[0], /RED .*3 runs in a row.*runs\/3/);
  });

  test('closes once after a complete ' + (workflows.length ? 'disabled' : 'removed') + ' inventory', t => {
    const f = fixture(t);
    f.tick();
    f.workflows = workflows;
    f.total = 2;
    f.tick(1);
    assert.equal(f.lines().length, 1);
    delete f.total;
    f.tick(2); f.tick(3); f.tick(4);
    assert.equal(f.lines().length, 2);
    assert.match(f.lines()[1], /CLOSED/);
    assert.equal(f.visits.length, 5);
  });
}

test('one inventory covers multiple alerts and clears them on the first successful visit', t => {
  const f = fixture(t);
  f.runs.push(run(4, 'failure', 2), run(5, 'failure', 2), run(6, 'failure', 2));
  f.tick();
  assert.deepEqual(f.inventories, ['pine']);
  f.runs = [run(7, 'success'), run(8, 'success', 2)];
  f.workflows.pop();
  f.tick(1);
  assert.deepEqual(f.inventories, ['pine', 'pine']);
  assert.deepEqual(f.lines().map(line => line.match(/RED|GREEN|CLOSED/)[0]).sort(), ['CLOSED', 'GREEN', 'RED', 'RED']);
});

test('unavailable inventory holds both opening and recovery until a complete read', t => {
  const f = fixture(t);
  f.inventoryOffline = true;
  f.tick();
  assert.deepEqual(f.posts, []);
  f.inventoryOffline = false;
  f.tick(1);
  f.runs = [run(4, 'success')];
  f.inventoryOffline = true;
  f.tick(2); f.tick(3); f.tick(4);
  assert.equal(f.lines('orc').length, 1);
  assert.equal(f.lines().length, 1);
  f.inventoryOffline = false;
  f.tick(5);
  assert.match(f.lines()[1], /GREEN/);
});

test('archive closes once on daily refresh without another repository call', t => {
  const f = fixture(t);
  f.tick();
  f.repos[0].archived = true;
  f.tick(1439);
  assert.equal(f.lists.length, 1);
  f.tick(1440); f.tick(1441);
  assert.equal(f.lists.length, 2);
  assert.deepEqual(f.visits, ['pine', 'pine']);
  assert.equal(f.lines().length, 2);
  assert.match(f.lines()[1], /CLOSED/);
});

test('rotation visits all 25 in three ticks, excludes archives and forks and respects pagination', t => {
  const f = fixture(t);
  f.repos = Array.from({ length: 105 }, (_, i) => ({ ...repository('tree' + i), fork: i < 50, archived: i >= 50 && i < 80 }));
  for (let i = 1; i <= 3; i++) {
    f.tick(i);
    assert.equal(f.visits.length, i * 10);
  }
  assert.deepEqual([...new Set(f.visits)], f.repos.slice(80).map(r => r.name));
  assert.equal(f.lists.length, 2);
  assert.match(f.lists[0], /affiliation=owner/);
  assert.equal(f.posts.length, 25);
});

test('retry discovery next tick and escalate once after three consecutive list failures', t => {
  const f = fixture(t);
  f.failPage = 1;
  f.tick();
  assert.deepEqual(f.visits, []);
  delete f.failPage;
  f.tick(1);
  assert.equal(f.lists.length, 2);
  assert.deepEqual(f.visits, ['pine']);
  assert.match(f.lines()[0], /pine RED/);
  f.failPage = 1;
  f.tick(1441); f.tick(1442);
  assert.deepEqual(f.lines('orc'), []);
  f.tick(1443); f.tick(1444);
  assert.equal(f.lines('orc').length, 1);
  assert.match(f.lines('orc')[0], /repository list READ FAILED three times/);
});

test('incomplete daily refresh retains the prior list and cursor', t => {
  const f = fixture(t);
  f.tick();
  f.repos = Array.from({ length: 100 }, (_, i) => repository('tree' + i));
  f.failPage = 2;
  f.tick(1440); f.tick(1441);
  assert.deepEqual(f.visits, ['pine', 'pine', 'pine']);
  assert.equal(f.lists.length, 5);
});

test('failed reads preserve the spell, escalate once per outage and let the next repository run', t => {
  const f = fixture(t);
  f.tick();
  f.repos.push(repository('birch'));
  f.offline = 'pine';
  f.tick(1440); f.tick(1441);
  assert.equal(f.lines('orc').length, 0);
  assert.match(f.lines()[1], /birch RED/);
  f.tick(1442); f.tick(1443);
  assert.equal(f.lines('orc').length, 1);
  delete f.offline;
  f.tick(1444);
  f.runs = [run(8, 'success')];
  f.tick(1445);
  assert.match(f.lines('lead')[1], /GREEN/);
  f.offline = 'pine';
  f.tick(1446); f.tick(1447); f.tick(1448);
  assert.equal(f.lines('orc').length, 2);
});

test('partial runs and a late invalid workflow roll back earlier posts', t => {
  const f = fixture(t);
  f.count = 4;
  f.tick();
  delete f.count;
  f.runs.push(...red().map(r => ({ ...r, id: r.id + 3, workflow_id: 2, name: null })));
  f.tick(1);
  assert.deepEqual(f.posts, []);
  f.runs = red();
  f.tick(2);
  assert.equal(f.lines().length, 1);
});

test('push and timed failures leave the other watcher and ratchet running', t => {
  const f = fixture(t);
  f.pushOffline = true;
  f.tick();
  assert.equal(f.lines().length, 1);
  f.pushOffline = false;
  f.offline = 'pine';
  f.tick(60);
  assert.equal(f.pushes, repositories.length);
  assert.equal(f.ratchet, 2);
});

test('uncaught timed watcher error returns 1 but delivers push and ratchet alerts', t => {
  const f = fixture(t);
  // A malformed cached list throws before the per-repository catch.
  writeFileSync(f.path, JSON.stringify({ timed: { checked: start, repos: null } }));
  const sent = [];
  const result = f.tick(0, {
    collect: () => ({ rows: [], incident: { active: true, firstRunUrl: 'https://example.org/run',
      causeKey: JSON.stringify(['a'.repeat(40), ['row-one']]) } }),
    ssh(text, config) { sent.push([config.sshHost, text]); },
    api(endpoint) {
      if (endpoint.endsWith('/workflows?per_page=100')) return { total_count: 1, workflows: [{ id: 1, state: 'active' }] };
      if (endpoint.includes('/jobs?')) return { jobs: [] };
      if (endpoint.includes('event=push')) return { workflow_runs: [
        { ...run(1), event: 'push', path: undefined, head_sha: 'b'.repeat(40) },
      ] };
      return { default_branch: 'stable/v1' };
    },
  });
  assert.equal(result, 1);
  assert.ok(sent.some(([host, text]) => host === 'push.example' && /### red-main .* RED Nightly/.test(text)));
  assert.ok(sent.some(([host, text]) => host === 'owner.example' && /RED: row-one/.test(text)));
});

test('extra lead routes must pass the same validation', t => {
  const f = fixture(t);
  f.settings.redMain.pine.host = '-bad';
  writeFileSync(f.path, JSON.stringify(f.settings));
  assert.throws(() => readConfig(f.path), /invalid config/);
});
