import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, existsSync, readdirSync, utimesSync, lstatSync, rmSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { sweep } from './worktree-sweeper.mjs';
import { execute, run } from './fleet-runtime.mjs';
import { mockGh, rawPR } from './worktree-fixtures.mjs';
const scratch = resolve('docs.local/fleet-tests');
mkdirSync(scratch, { recursive: true });
test('real git fixtures preserve root, dirty, unpushed and recent output', () => {
  const dir = mkdtempSync(join(scratch, 'run-'));
  const oldPath = process.env.PATH, bin = join(dir, 'bin'); mkdirSync(bin);
  const data=join(dir,'prs.json');mockGh(bin,data); process.env.PATH = bin + ':' + oldPath;
  const g = (p, ...args) => run('git', ['-C', p, ...args]);
  try {
    const remote = join(dir, 'remote.git'); run('git', ['init', '--bare', remote]);
    const repo = join(dir, 'repos/main'); mkdirSync(repo, { recursive: true });
    g(repo, 'init', '-b', 'master'); g(repo, 'config', 'user.name', 'Fixture'); g(repo, 'config', 'user.email', 'fixture.invalid');
    writeFileSync(join(repo, '.gitignore'), 'node_modules/\n');
    g(repo, 'add', '.'); g(repo, 'commit', '-m', 'base'); g(repo, 'remote', 'add', 'origin', remote); g(repo, 'push', '-u', 'origin', 'master'); g(repo, 'remote', 'set-head', 'origin', 'master');
    writeFileSync(data,JSON.stringify([rawPR({head:'merged',base:'master',headSha:g(repo,'rev-parse','HEAD')})]));
    const trees = {};
    for (const name of ['idle', 'merged', 'dirty', 'unpushed', 'recent']) {
      const p = join(dir, name); trees[name] = p; g(repo, 'worktree', 'add', '-b', name, p);
      if (name !== 'merged') { writeFileSync(join(p, 'file'), name); g(p, 'add', '.'); g(p, 'commit', '-m', name); }
      if (name !== 'unpushed') g(p, 'push', '-u', 'origin', name);
      mkdirSync(join(p, 'node_modules')); writeFileSync(join(p, 'node_modules/cache'), 'cache');
      if (name === 'dirty') writeFileSync(join(p, 'file'), 'modified dirty content');
    }
    mkdirSync(join(repo, 'node_modules'));
    const now = Date.now(); const old = new Date(now - 72 * 3600000);
    function age(p) { if (lstatSync(p).isDirectory()) for (const n of readdirSync(p)) age(join(p, n)); utimesSync(p, old, old); }
    for (const [name, p] of Object.entries(trees)) if (name !== 'recent') age(p);
    const result = sweep([join(dir, 'repos')], {}, now);
    assert.equal(existsSync(join(trees.idle, 'node_modules')), false);
    assert.equal(existsSync(trees.merged), false);
    for (const name of ['dirty', 'unpushed', 'recent']) assert.ok(existsSync(join(trees[name], 'node_modules')), name);
    assert.ok(existsSync(join(repo, 'node_modules')));
    assert.equal(result.posts.length, 2);
    assert.equal(sweep([join(dir, 'repos')], result.state, now + 1000).posts.length, 0);
  } finally { process.env.PATH = oldPath; rmSync(dir, { recursive: true }); }
});
test('unreadable fleet state preserves the queue for the next run', async t => {
  const { default: fs } = await import('node:fs');
  const { syncBuiltinESMExports } = await import('node:module');
  const dir = mkdtempSync(join(scratch, 'read-'));
  const path = join(dir, 'sweeper.json');
  const saved = JSON.stringify({ pending: ['waiting'] });
  const delivered = [];
  const options = { dir, config: () => ({ localOutbox: join(dir, 'outbox') }), ssh: text => delivered.push(text) };
  const collect = t.mock.fn(state => ({ state, posts: [] }));
  writeFileSync(path, saved);
  const original = fs.readFileSync;
  const read = t.mock.method(fs, 'readFileSync', (file, ...args) => {
    if (file === path) throw Object.assign(Error('read failed'), { code: 'EIO' });
    return original(file, ...args);
  });
  syncBuiltinESMExports();
  try { assert.equal(execute('sweeper', collect, options), 1); }
  finally { read.mock.restore(); syncBuiltinESMExports(); }
  assert.equal(readFileSync(path, 'utf8'), saved);
  assert.match(readFileSync(join(dir, 'outbox'), 'utf8'), /state read failed/);
  assert.equal(collect.mock.callCount(), 0);
  assert.deepEqual(delivered, []);
  assert.equal(existsSync(path + '.lock'), false);
  assert.equal(execute('sweeper', collect, options), 0);
  assert.deepEqual(delivered, ['waiting']);
  assert.deepEqual(JSON.parse(readFileSync(path, 'utf8')).pending, []);
  for (const file of [path, join(dir, 'outbox'), join(dir, 'sweeper.log')]) fs.unlinkSync(file);
  fs.rmdirSync(dir);
});

test('invalid fleet state remains available for recovery', async t => {
  const fs = await import('node:fs');
  const dir = mkdtempSync(join(scratch, 'invalid-'));
  const path = join(dir, 'sweeper.json');
  const collect = t.mock.fn(() => ({ state: {}, posts: [] }));
  for (const saved of ['{', 'null', '[]', '1', '{"pending":"waiting"}']) {
    writeFileSync(path, saved);
    const config = () => ({ localOutbox: join(dir, 'outbox') });
    assert.equal(execute('sweeper', collect, { dir, config, ssh: () => assert.fail('unexpected delivery') }), 1);
    assert.equal(collect.mock.callCount(), 0);
    assert.equal(readFileSync(path, 'utf8'), saved);
  }
  for (const file of [path, join(dir, 'outbox'), join(dir, 'sweeper.log')]) fs.unlinkSync(file);
  fs.rmdirSync(dir);
});

test('missing config and failed SSH persist pending and OUTBOX with unhealthy exit', () => {
  const dir = mkdtempSync(join(scratch, 'delivery-'));
  try {
    const collect = s => ({ state: s, posts: ['alert\n'] });
    assert.equal(execute('fixture', collect, { dir, config() { throw Error('missing'); } }), 1);
    assert.match(readFileSync(join(dir, 'OUTBOX.md'), 'utf8'), /alert/);
    const config = () => ({ localOutbox: join(dir, 'outbox'), sshHost: 'fixture', remoteInbox: '/inbox' });
    assert.equal(execute('fixture', collect, { dir, config, ssh() { throw Error('offline'); } }), 1);
    assert.match(readFileSync(join(dir, 'outbox'), 'utf8'), /alert/);
    assert.equal(execute('fixture', () => ({ state: {}, posts: [] }), { dir, config, ssh() {} }), 0);
  } finally { rmSync(dir, { recursive: true }); }
});
test('stale lock recovery and consecutive failures are reported once on recovery', () => {
  const dir = mkdtempSync(join(scratch, 'health-'));
  const now = Date.now(); const path = join(dir, 'sweeper.json');
  const config = () => ({ localOutbox: join(dir, 'outbox') });
  const collect = s => ({ state: s, posts: [] }); const delivered = [];
  try {
    writeFileSync(path + '.lock', '');
    assert.equal(execute('sweeper', collect, { dir, config, now, ssh: t => delivered.push(t) }), 0);
    assert.equal(delivered.length, 0);
    const old = new Date(now - 91 * 60000); utimesSync(path + '.lock', old, old);
    assert.equal(execute('sweeper', collect, { dir, config, now, ssh: t => delivered.push(t) }), 0);
    assert.match(delivered[0], /stale lock recovered/);
    for (let i = 0; i < 3; i++) assert.equal(execute('sweeper', collect, { dir, now, config() { throw Error('missing'); } }), 1);
    assert.equal(execute('sweeper', collect, { dir, config, now, ssh: t => delivered.push(t) }), 0);
    assert.match(delivered[1], /SWEEPER was failing for 3 runs/);
    assert.equal(execute('sweeper', collect, { dir, config, now, ssh: t => delivered.push(t) }), 0);
    assert.equal(delivered.length, 2);
  } finally { rmSync(dir, { recursive: true }); }
});

test('other fleet jobs retain the legacy config when the relay has its own config', async () => {
  const { spawnSync } = await import('node:child_process');
  const dir = mkdtempSync(join(scratch, 'config-isolation-'));
  const home = resolve(dir); const capture = join(home, 'delivered.json');
  const config = { sshHost: 'legacy.example', remoteInbox: '/srv/legacy.md', localOutbox: join(home, 'outbox.md') };
  try {
    mkdirSync(join(home, '.config/golems'), { recursive: true }); mkdirSync(join(home, '.golems/ratchet'), { recursive: true });
    writeFileSync(join(home, '.config/golems/ratchet-relay.json'), JSON.stringify(config));
    writeFileSync(join(home, '.golems/ratchet/relay.json'), JSON.stringify({ ...config, sshHost: 'relay-only.example' }));
    const code = `import { execute } from ${JSON.stringify(new URL('./fleet-runtime.mjs', import.meta.url).href)};
      import { writeFileSync } from 'node:fs';
      process.exitCode = execute('fixture', state => ({ state, posts: ['alert'] }), {
        ssh: (text, settings) => writeFileSync(${JSON.stringify(capture)}, JSON.stringify(settings)) });`;
    const result = spawnSync(process.execPath, ['--input-type=module', '-e', code], { env: { ...process.env, HOME: home }, encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    assert.equal(JSON.parse(readFileSync(capture)).sshHost, 'legacy.example');
  } finally { rmSync(dir, { recursive: true }); }
});
