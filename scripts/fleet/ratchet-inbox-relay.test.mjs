import { test } from 'node:test';
import assert from 'node:assert/strict';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { planRelay, deliverPending, executeRelay } from './ratchet-inbox-relay.mjs';
import fs from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import childProcess, { spawnSync } from 'node:child_process';
const now = Date.parse('2026-11-12T00:00:00Z');
const incident = { active: true, causeKey: JSON.stringify(['a'.repeat(40), ['live-tier-freshness']]), firstRunUrl: 'https://github.com/EtanHey/golems/actions/runs/1' };
const input = { incident, now, rows: [], mergedPR: 1200, guardedHead: 'a'.repeat(40) };
test('red, hourly dedupe, daily reminder, changed cause and recovery', () => {
  const first = planRelay(input); assert.equal(first.posts.length, 1); assert.match(first.posts[0], /RED:/);
  assert.equal(planRelay({ ...input, state: first.state, now: now + 3600000 }).posts.length, 0);
  assert.match(planRelay({ ...input, state: first.state, now: now + 25 * 3600000 }).posts[0], /STILL RED since/);
  assert.equal(planRelay({ ...input, state: first.state, incident: { ...incident, causeKey: JSON.stringify(['b'.repeat(40), ['other']]) } }).posts.length, 1);
  const green = planRelay({ ...input, state: first.state, incident: { ...incident, active: false } });
  assert.match(green.posts[0], /GREEN:.*cleared/);
  assert.equal(planRelay({ ...input, state: green.state, incident: { ...incident, active: false } }).posts.length, 0);
});
test('48 hour warning boundary, dedupe and expired fresh receipt', () => {
  const row = hours => ({ id: 'parity', report_only_until: new Date(now + hours * 3600000).toISOString() });
  const first = planRelay({ ...input, rows: [row(47)] }); assert.match(first.posts[1], /WARN:/);
  assert.equal(planRelay({ ...input, rows: [row(47)], state: first.state }).posts.length, 0);
  assert.equal(planRelay({ ...input, rows: [row(49)] }).posts.length, 1);
  assert.equal(planRelay({ ...input, rows: [row(-1)], receiptFresh: true }).posts.length, 1);
  assert.equal(planRelay({ ...input, rows: [row(-1)] }).posts.length, 2);
});
test('failed ssh retains pending and appends OUTBOX; next run drains', () => {
  const state = { pending: ['hello'] }; const outbox = []; let delivered = '';
  deliverPending(state, () => { throw Error('offline'); }, text => outbox.push(text), () => {});
  assert.deepEqual(state.pending, ['hello']); assert.equal(outbox.length, 1);
  deliverPending(state, text => { delivered = text; }, () => {}, () => {});
  assert.match(delivered, /hello/); assert.deepEqual(state.pending, []);
});
test('injected gh reads marker incident and log without network', async () => {
  const { collect } = await import('./ratchet-inbox-relay.mjs');
  const calls = [];
  const head = 'a'.repeat(40);
  const data = collect({ now, git: args => args[0] === 'show'
    ? JSON.stringify({ schema: 1, rows: [{ id: 'live', bug_sha: head, fix_sha: head, kind: 'real', runner: 'live', direction: 'pass', ceiling: true, command: 'true', metric: 'test' }] }) : head,
    gh: args => {
      calls.push(args);
      if (args[0] === 'run') return 'live-tier freshness FAIL: stale receipt';
      const path = args.at(-1);
      if (path.includes('?state=all')) return JSON.stringify([[{ user: { login: 'github-actions[bot]' }, body: `<!-- golems-ratchet-schedule -->\n${JSON.stringify({ schema: 1, ...incident })}` }]]);
      if (path.endsWith('/pulls')) return JSON.stringify([[{ number: 1200, merged_at: '2026-11-01T00:00:00Z', merge_commit_sha: head, base: { ref: 'master' } }]]);
      return '[[]]';
    } });
  assert.equal(data.now, now); assert.equal(data.mergedPR, 1200);
  assert.match(data.reasons['live-tier-freshness'], /stale receipt/);
  assert.equal(calls.length, 4);
});

test('unreadable relay state survives a read failure and drains on retry', async t => {
  const { executeRelay } = await import('./ratchet-inbox-relay.mjs');
  const { default: fs } = await import('node:fs');
  const { syncBuiltinESMExports } = await import('node:module');
  const root = fs.mkdtempSync(join(tmpdir(), 'relay-read-'));
  const path = join(root, 'state');
  const saved = JSON.stringify({ pending: ['waiting'], ownerUnconfiguredNoted: true });
  fs.writeFileSync(path, saved);
  const posts = [];
  const options = { path, now, collect: () => ({ rows: [] }), fetch: () => {},
    config: () => ({ sshHost: 'relay.example', remoteInbox: join(root, 'inbox') }),
    ssh: text => posts.push(text), outbox: () => {} };
  const errors = t.mock.method(console, 'error', () => {});
  const realRead = fs.readFileSync;
  const read = t.mock.method(fs, 'readFileSync', (file, ...args) => {
    if (file === path) throw Object.assign(Error('read failed'), { code: 'EIO' });
    return realRead(file, ...args);
  });
  syncBuiltinESMExports();
  try { assert.equal(executeRelay(options), 1); }
  finally { read.mock.restore(); syncBuiltinESMExports(); }
  assert.match(errors.mock.calls[0].arguments[0], /state read failed/);
  assert.equal(fs.readFileSync(path, 'utf8'), saved);
  assert.deepEqual(posts, []);
  fs.writeFileSync(path, '{');
  assert.equal(executeRelay(options), 1);
  assert.equal(fs.readFileSync(path, 'utf8'), '{');
  fs.writeFileSync(path, saved);
  assert.equal(executeRelay(options), 0);
  assert.equal(posts.at(-1), 'waiting');
  fs.unlinkSync(path);
  fs.rmdirSync(root);
});

function lockFixture(t) {
  const root = fs.mkdtempSync(join(tmpdir(), 'relay-lock-'));
  const path = join(root, 'state');
  t.after(() => {
    for (const file of fs.readdirSync(root)) fs.unlinkSync(join(root, file));
    fs.rmdirSync(root);
  });
  const errors = [], posts = [];
  t.mock.method(console, 'error', line => errors.push(line));
  const options = { path, now, collect: () => ({ rows: [] }), fetch() {},
    config: () => ({ sshHost: 'relay.example', remoteInbox: '/srv/inbox' }),
    ssh: text => posts.push(text) };
  return { lock: path + '.lock', options, posts, errors };
}

test('relay owner record distinguishes a live process, reused PID and empty legacy lock', t => {
  const { lock, options, errors, posts } = lockFixture(t);
  let record;
  assert.equal(executeRelay({ ...options, fetch() { record = JSON.parse(fs.readFileSync(lock)); } }), 0);
  assert.equal(record.pid, process.pid);
  assert.ok(record.start);
  for (const text of [JSON.stringify(record), '']) {
    fs.writeFileSync(lock, text);
    assert.equal(executeRelay(options), 0);
    assert.equal(fs.readFileSync(lock, 'utf8'), text);
    assert.match(errors.shift(), /lock.*skipping/);
    assert.deepEqual(errors, []);
  }
  fs.writeFileSync(lock, JSON.stringify({ ...record, start: 'Mon Jan  1 00:00:00 2001' }));
  assert.equal(executeRelay(options), 0);
  assert.equal(fs.existsSync(lock), false);
  assert.match(posts.at(-1), /stale lock recovered/);
  assert.doesNotMatch(posts.at(-1), /90 minutes/);
  fs.writeFileSync(lock, JSON.stringify(record));
  const old = (now - 91 * 60000) / 1000;
  fs.utimesSync(lock, old, old);
  assert.equal(executeRelay(options), 0);
  assert.equal(fs.existsSync(lock), false);
});

test('relay owner race admits one contender after both read the dead owner', t => {
  const { lock, options, errors } = lockFixture(t);
  const child = spawnSync(process.execPath, ['-e', ''], { env: {} });
  assert.equal(child.status, 0);
  fs.writeFileSync(lock, JSON.stringify({ pid: child.pid, start: 'exited' }));
  const entered = [];
  const run = name => executeRelay({ ...options, fetch() { entered.push(name); } });
  // Suspend the first reader with its descriptor open until the second
  // reader has acquired, done the work and released the same pathname.
  const read = fs.readFileSync;
  let second;
  const hook = t.mock.method(fs, 'readFileSync', (file, ...args) => {
    const value = read(file, ...args);
    if (typeof file === 'number') {
      hook.mock.restore();
      syncBuiltinESMExports();
      second = run('second');
    }
    return value;
  });
  syncBuiltinESMExports();
  try { assert.equal(run('first'), 0); }
  finally { hook.mock.restore(); syncBuiltinESMExports(); }
  assert.equal(second, 0);
  assert.deepEqual(entered, ['second']);
  assert.equal(errors.length, 1);
  assert.match(errors[0], /lock.*skipping/);
  assert.equal(fs.existsSync(lock), false);
});

test('relay skips a lock that vanishes before the owner read', t => {
  const { lock, options, errors } = lockFixture(t);
  fs.writeFileSync(lock, '');
  const open = fs.openSync;
  const hook = t.mock.method(fs, 'openSync', (file, ...args) => {
    if (file === lock) fs.unlinkSync(lock);
    return open(file, ...args);
  });
  syncBuiltinESMExports();
  try { assert.equal(executeRelay(options), 0); }
  finally { hook.mock.restore(); syncBuiltinESMExports(); }
  assert.match(errors[0], /lock.*skipping/);
  assert.equal(fs.existsSync(options.path), false);
});

function interceptSpawn(t, intercept) {
  const real = spawnSync;
  const hook = t.mock.method(childProcess, 'spawnSync', (cmd, args, options) =>
    intercept(cmd, args, options) ?? real(cmd, args, options));
  syncBuiltinESMExports();
  t.after(() => { hook.mock.restore(); syncBuiltinESMExports(); });
}

test('relay flock excludes a second open at replacement and release', t => {
  const { lock, options } = lockFixture(t);
  fs.writeFileSync(lock, '');
  fs.utimesSync(lock, 1, 1);
  const observed = [];
  const real = spawnSync;
  interceptSpawn(t, (cmd, args, opts) => {
    if (cmd !== 'python3') return;
    // Ask the kernel at the instant the helper calls replace or unlink.
    const probe = `
import sys, fcntl
def check(event, args):
    if event in ('os.rename', 'os.remove'):
        with open(sys.argv[1]) as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print(event, file=sys.stderr)
sys.addaudithook(check)
`;
    const result = real(cmd, [...args.slice(0, 2), probe + args[2], ...args.slice(3)], opts);
    observed.push(result.stderr.toString().trim());
    return result;
  });
  assert.equal(executeRelay(options), 0);
  assert.deepEqual(observed, ['os.rename', 'os.remove']);
});

for (const [helper, reason, status] of [
  ['python3', 'lock helper failed', null], ['python3', 'lock helper failed', 2],
  ['/bin/ps', 'lock identity failed', 1],
]) test(`relay helper ${helper} status ${status} counts failures and reports once on recovery`, t => {
  const { lock, options, posts, errors } = lockFixture(t);
  let broken = true, visits = 0;
  interceptSpawn(t, cmd => broken && cmd === helper ? { status, stderr: 'private detail' } : undefined);
  options.fetch = () => visits++;
  fs.writeFileSync(lock, '');
  fs.utimesSync(lock, 1, 1);
  for (let count = 1; count <= 4; count++) {
    assert.equal(executeRelay(options), 1);
    assert.equal(fs.existsSync(lock), false);
    assert.deepEqual(JSON.parse(fs.readFileSync(options.path)).failures, { count, since: new Date(now).toISOString(), reason });
  }
  assert.equal(visits, 4);
  assert.doesNotMatch(posts.join(''), /was failing/);
  broken = false;
  assert.equal(executeRelay(options), 0);
  assert.match(posts.at(-1), new RegExp(`was failing for 4 runs since .*: ${reason}`));
  assert.doesNotMatch([...posts, ...errors].join(''), /private detail/);
  assert.equal(JSON.parse(fs.readFileSync(options.path)).failures, undefined);
});

test('relay helper fallback respects young locks and replacement identity', t => {
  const { lock, options } = lockFixture(t);
  interceptSpawn(t, cmd => cmd === 'python3' ? { status: 1 } : undefined);
  fs.writeFileSync(lock, JSON.stringify({ pid: process.pid, start: 'previous owner' }));
  assert.equal(executeRelay(options), 0);
  assert.equal(fs.existsSync(options.path), false);
  fs.unlinkSync(lock);
  executeRelay({ ...options, fetch() { fs.unlinkSync(lock); fs.writeFileSync(lock, 'replacement'); } });
  assert.equal(fs.readFileSync(lock, 'utf8'), 'replacement');
});

test('relay candidate cleanup removes only old regular files with the exact lock UUID while held', t => {
  const { lock, options } = lockFixture(t);
  const id = '01234567-89ab-4cde-8012-3456789abcde';
  const old = lock + '.' + id;
  const keep = [old + '.bak', old.replace('4cde', '1cde'), old.replace('8012', '0012'),
    lock + '.' + id.toUpperCase().replace('0123', '2123'), lock + 'x' + id, options.path + '.' + id, old + '\n'];
  for (const file of [old, ...keep]) {
    fs.writeFileSync(file, '');
    fs.utimesSync(file, 1, 1);
  }
  const boundary = old.slice(0, -1) + 'f', day = now / 1000 - 86400;
  fs.writeFileSync(boundary, '');
  fs.utimesSync(boundary, day, day);
  const link = old.slice(0, -1) + '0';
  fs.symlinkSync(keep[0], link);
  fs.lutimesSync(link, 1, 1);
  fs.writeFileSync(lock, '');
  assert.equal(executeRelay(options), 0);
  assert.ok(fs.existsSync(old));
  fs.unlinkSync(lock);
  assert.equal(executeRelay(options), 0);
  assert.equal(fs.existsSync(old), false);
  for (const file of [...keep, boundary, link]) assert.ok(fs.existsSync(file), file);
});

test('relay owner release preserves a replacement lock', t => {
  const { lock, options } = lockFixture(t);
  assert.equal(executeRelay({ ...options, fetch() {
    fs.unlinkSync(lock);
    fs.writeFileSync(lock, 'replacement');
  } }), 0);
  assert.equal(fs.readFileSync(lock, 'utf8'), 'replacement');
});

test('stale lock recovery, young lock skip, and consecutive failure recovery', async () => {
  const { executeRelay } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, writeFileSync, utimesSync, readFileSync, existsSync, rmSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'ratchet-relay-'));
  const path = `${root}/state.json`; const posts = [];
  const options = { path, now, collect: () => input, fetch: () => {}, config: () => ({ sshHost: 'relay.example', remoteInbox: '/srv/orc.md', localOutbox: '/srv/outbox.md' }),
    ssh: text => posts.push(text), outbox: () => {} };
  try {
    writeFileSync(`${path}.lock`, ''); utimesSync(`${path}.lock`, (now - 2 * 3600000) / 1000, (now - 2 * 3600000) / 1000);
    assert.equal(executeRelay(options), 0); assert.match(posts[1], /stale lock recovered/);
    writeFileSync(`${path}.lock`, ''); utimesSync(`${path}.lock`, (now - 600000) / 1000, (now - 600000) / 1000);
    assert.equal(executeRelay(options), 0); assert.equal(posts.length, 2);
    assert.equal(existsSync(`${path}.lock`), true); rmSync(`${path}.lock`);
    for (let i = 0; i < 3; i++) assert.equal(executeRelay({ ...options, collect: () => { throw Error('SECRET'); } }), 1);
    const state = JSON.parse(readFileSync(path)); assert.equal(state.failures.count, 3);
    assert.equal(JSON.stringify(state).includes('SECRET'), false);
    assert.equal(executeRelay(options), 0); assert.match(posts[2], /RELAY was failing for 3 runs since/);
    executeRelay(options); assert.equal(posts.length, 3);
  } finally { rmSync(root, { recursive: true }); }
});
test('missing config counts failures; SSH failures use OUTBOX and recover with exact count', async () => {
  const { executeRelay, readConfig } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, readFileSync, rmSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'ratchet-relay-')); const path = `${root}/state.json`;
  const posts = []; const outbox = [];
  const options = { path, now, collect: () => input, fetch: () => {}, config: () => readConfig(`${root}/absent`),
    ssh: text => posts.push(text), outbox: text => outbox.push(text) };
  try {
    assert.equal(executeRelay(options), 1); assert.equal(JSON.parse(readFileSync(path)).failures.reason, 'config missing or invalid');
    for (let i = 0; i < 3; i++) assert.equal(executeRelay({ ...options, config: () => ({ sshHost: 'relay.example', remoteInbox: '/srv/orc.md', localOutbox: '/srv/outbox.md' }), ssh: () => { throw Error('SECRET'); } }), 1);
    assert.equal(outbox.length, 3); assert.equal(JSON.stringify(outbox).includes('SECRET'), false);
    assert.equal(executeRelay({ ...options, config: () => ({ sshHost: 'relay.example', remoteInbox: '/srv/orc.md', localOutbox: '/srv/outbox.md' }) }), 0);
    assert.match(posts[1], /RELAY was failing for 4 runs since.*SSH delivery failed/);
    assert.equal((posts[1].match(/RELAY was failing for/g) ?? []).length, 1);
    assert.equal(JSON.parse(readFileSync(path)).failures, undefined);
  } finally { rmSync(root, { recursive: true }); }
});

const owner = { name: 'skillcreator-lead', inbox: '/srv/owner.md', host: 'local' };
test('owner transitions and overdue escalation are separate, daily, and recover together', () => {
  const first = planRelay({ ...input, owner });
  assert.match(first.posts[0], /→ @skillcreator-lead/);
  const boundary = planRelay({ ...input, owner, state: first.state, now: now + 24 * 3600000 });
  assert.equal(boundary.posts.some(p => p.includes('→ @orc')), false);
  const escalated = planRelay({ ...input, owner, state: boundary.state, now: now + 25 * 3600000 });
  assert.match(escalated.posts.at(-1), /→ @orc.*RED for 25 h/);
  assert.equal(planRelay({ ...input, owner, state: escalated.state, now: now + 26 * 3600000 }).posts.length, 0);
  assert.match(planRelay({ ...input, owner, state: escalated.state, now: now + 49 * 3600000 }).posts.at(-1), /→ @orc/);
  const green = planRelay({ ...input, owner, state: escalated.state, incident: { ...incident, active: false } });
  assert.equal(green.posts.length, 2);
  assert.match(green.posts[0], /→ @skillcreator-lead.*GREEN/);
  assert.match(green.posts[1], /→ @orc.*GREEN/);
});
test('config accepts owner local and escalation remote, rejects unsafe routing', async () => {
  const { readConfig } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, writeFileSync, rmSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'ratchet-config-'));
  try {
    const path = join(root, 'config.json');
    const config = { sshHost: 'relay.example', remoteInbox: '/srv/orc.md', owner, escalate: { name: 'orc', host: 'relay.example', inbox: '/srv/orc.md' }, localOutbox: '/srv/outbox.md' };
    writeFileSync(path, JSON.stringify(config)); assert.deepEqual(readConfig(path), config);
    writeFileSync(path, JSON.stringify({ ...config, owner: { ...owner, name: 'bad\nheading' } }));
    assert.throws(() => readConfig(path), /invalid config/);
  } finally { rmSync(root, { recursive: true }); }
});
test('local owner append and remote escalation use independent pending delivery', async () => {
  const { executeRelay } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, readFileSync, rmSync, writeFileSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'ratchet-owner-'));
  const path = join(root, 'state.json'); const inbox = join(root, 'inbox.md');
  const settings = { owner: { ...owner, inbox }, escalate: { name: 'orc', host: 'relay.example', inbox: '/srv/orc.md' }, localOutbox: join(root, 'outbox.md') };
  const options = { path, now, config: () => settings, collect: () => input, fetch: () => {}, ssh: () => {} };
  try {
    assert.equal(executeRelay(options), 0);
    assert.match(readFileSync(inbox, 'utf8'), /→ @skillcreator-lead.*RED/);
    const before = readFileSync(inbox, 'utf8');
    assert.equal(executeRelay({ ...options, now: now + 25 * 3600000, ssh: () => { throw Error('TOKEN_secret'); } }), 1);
    const after = readFileSync(inbox, 'utf8'); assert.ok(after.length > before.length);
    const pending = JSON.parse(readFileSync(path)).pending;
    assert.equal(pending.length, 1); assert.equal(pending[0].target, 'escalate');
    let remote = '';
    assert.equal(executeRelay({ ...options, now: now + 26 * 3600000, ssh: text => { remote += text; } }), 0);
    assert.equal(readFileSync(inbox, 'utf8'), after); assert.match(remote, /→ @orc.*RED for 25 h/);
    assert.equal(remote.includes('TOKEN_secret'), false);
    writeFileSync(path, JSON.stringify({ pending: ['legacy queued post'] }));
    assert.equal(executeRelay({ ...options, collect: () => ({ ...input, incident: null }), ssh: text => { remote += text; } }), 0);
    assert.match(remote, /legacy queued post/);
  } finally { rmSync(root, { recursive: true }); }
});
test('a missing owner route retains its post while legacy delivery continues', async t => {
  const { executeRelay } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, readFileSync, writeFileSync, unlinkSync, rmdirSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'relay-queue-'));
  const path = join(root, 'state');
  const legacy = { sshHost: 'legacy.example', remoteInbox: join(root, 'legacy'), localOutbox: join(root, 'outbox') };
  const settings = { ...legacy, owner: { ...owner, host: 'owner.example', inbox: join(root, 'owner') },
    escalate: { name: 'orc', host: legacy.sshHost, inbox: legacy.remoteInbox } };
  const calls = [], outbox = [];
  const options = { path, now, config: () => settings, fetch: () => {}, collect: () => input,
    ssh: (text, cfg) => calls.push([text, cfg.sshHost]), outbox: text => outbox.push(text) };
  const errors = t.mock.method(console, 'error', () => {});
  const read = () => JSON.parse(readFileSync(path));
  assert.equal(executeRelay({ ...options, ssh(text, cfg) {
    if (cfg.sshHost === settings.owner.host) throw Error('hidden detail');
  } }), 1);
  const state = read();
  const [waiting] = state.pending;
  assert.equal(waiting.target, 'owner');
  state.pending.push('later legacy post');
  writeFileSync(path, JSON.stringify(state));
  errors.mock.resetCalls();
  assert.equal(executeRelay({ ...options, config: () => legacy }), 1);
  assert.ok(calls.some(([text, host]) => text.includes('later legacy post') && host === legacy.sshHost));
  assert.ok(calls.every(([text]) => !text.includes(waiting.text)));
  assert.deepEqual(read().pending, [waiting]);
  assert.equal(read().failures.count, 2);
  const output = errors.mock.calls.map(call => call.arguments.join(' ')).join('\n');
  assert.match(output, /pending.*owner/);
  assert.ok(!output.includes(waiting.text));
  assert.equal(outbox.at(-1), waiting.text);
  assert.equal(executeRelay(options), 0);
  assert.deepEqual(read().pending, []);
  assert.deepEqual(calls.filter(([text]) => text === waiting.text), [[waiting.text, settings.owner.host]]);
  assert.equal(calls.filter(([text]) => text.includes('later legacy post')).length, 1);
  unlinkSync(path);
  rmdirSync(root);
});

for (const shared of [false, true]) test(`a failed post holds later posts for the same inbox across ${shared ? 'shared targets' : 'one target'}`, async t => {
  const { executeRelay } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, readFileSync, writeFileSync, unlinkSync, rmdirSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'relay-retry-'));
  const path = join(root, 'state');
  const inbox = join(root, 'inbox');
  const settings = { sshHost: 'relay.example', remoteInbox: inbox,
    owner: { ...owner, host: 'relay.example', inbox: join(root, 'other') },
    escalate: { name: 'orc', host: 'relay.example', inbox } };
  const waiting = ['RED', shared ? { target: 'escalate', text: 'GREEN' } : 'GREEN'];
  const pending = [waiting[0], { target: 'owner', text: 'other' }, waiting[1]];
  writeFileSync(path, JSON.stringify({ pending }));
  const posts = [], audited = [];
  const errors = t.mock.method(console, 'error', () => {});
  const options = { path, now, fetch: () => {}, collect: () => ({ rows: [] }),
    config: () => settings, outbox: text => audited.push(text),
    ssh(text, cfg) {
      if (text.includes('ROUTING:')) return;
      if (text === 'RED' && !audited.length) throw Error('offline');
      posts.push([cfg.remoteInbox, text]);
    } };
  assert.equal(executeRelay(options), 1);
  assert.deepEqual(posts, [[settings.owner.inbox, 'other']]);
  assert.deepEqual(JSON.parse(readFileSync(path)).pending, waiting);
  assert.deepEqual(audited, ['RED']);
  assert.match(errors.mock.calls[0].arguments[0], /pending post #1 for legacy/);
  assert.equal(errors.mock.calls.filter(call => /pending post #/.test(call.arguments[0])).length, 1);
  assert.equal(executeRelay(options), 0);
  assert.deepEqual(posts.slice(1), [[inbox, 'RED'], [inbox, 'GREEN']]);
  assert.deepEqual(JSON.parse(readFileSync(path)).pending, []);
  unlinkSync(path);
  rmdirSync(root);
});

test('owner WARN and health never expose injected log secrets; legacy config is accepted', async () => {
  const planned = planRelay({ ...input, owner, reasons: { 'live-tier-freshness': 'TOKEN_secret bearer SECRET' },
    rows: [{ id: 'parity', report_only_until: new Date(now + 3600000).toISOString() }] });
  assert.ok(planned.posts.every(p => p.includes('→ @skillcreator-lead')));
  assert.match(planned.posts[1], /WARN:/);
  assert.doesNotMatch(planned.posts.join(''), /TOKEN_secret|SECRET|bearer/);
  const { executeRelay, readConfig } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, readFileSync, writeFileSync, rmSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'ratchet-health-')); const path = join(root, 'state.json');
  const legacy = { sshHost: 'relay.example', remoteInbox: '/srv/orc.md', localOutbox: join(root, 'outbox.md') };
  try {
    const configPath = join(root, 'config.json'); writeFileSync(configPath, JSON.stringify(legacy));
    assert.deepEqual(readConfig(configPath), legacy);
    const settings = { owner: { ...owner, host: 'owner.example' }, escalate: { name: 'orc', host: 'relay.example', inbox: '/srv/orc.md' }, localOutbox: legacy.localOutbox };
    writeFileSync(path, JSON.stringify({ pending: [], failures: { count: 3, since: new Date(now).toISOString(), reason: 'git fetch failed' } }));
    const posts = [];
    assert.equal(executeRelay({ path, now, config: () => settings, fetch: () => {}, collect: () => input,
      ssh: (text, config) => posts.push({ text, config }) }), 0);
    assert.equal(posts.length, 2); assert.equal(posts[0].config.sshHost, 'relay.example');
    assert.match(posts[0].text, /ROUTING:/); assert.equal(posts[1].config.sshHost, 'owner.example');
    assert.match(posts[1].text, /→ @skillcreator-lead.*RELAY was failing/);
    assert.equal(JSON.parse(readFileSync(path)).pending.length, 0);
  } finally { rmSync(root, { recursive: true }); }
});
test('receipt expiry uses the real validator deadline, warns once per receipt, never invents TTL', async () => {
  const { liveReceiptExpiry } = await import('./ratchet-inbox-relay.mjs');
  const { PARITY_UNTIL } = await import('../ratchet/table.mjs');
  const deadline = Date.parse(PARITY_UNTIL); const before = deadline - 24 * 3600000;
  const head = 'a'.repeat(40);
  const receipt = report_only => ({ user: { login: 'EtanHey' }, body: `<!-- ratchet-table: golems-ratchet-live -->\n<!-- ratchet-verdict: ${JSON.stringify({ head, ok: true, real_pass: 1, real_total: 1, bootstrap: false, report_only })} -->` });
  const rows = { rows: [{ id: 'installed-skill-parity', kind: 'real', runner: 'live', report_only: 'until-i5-run2', report_only_until: PARITY_UNTIL }] };
  const options = { guardedHead: head, pulls: [{ number: 1200, merged_at: '2026-11-01T00:00:00Z', merge_commit_sha: head, base: { ref: 'master' } }],
    comments: [receipt([{ id: 'installed-skill-parity', until: PARITY_UNTIL }])], rows, now: before };
  const expiry = liveReceiptExpiry(options); assert.equal(Date.parse(expiry.at), deadline);
  const args = { ...input, incident: null, owner, now: before, receiptExpiry: expiry };
  const first = planRelay(args); assert.equal(first.posts.length, 1);
  assert.match(first.posts[0], /→ @skillcreator-lead.*WARN: live receipt for #1200 goes stale at/);
  assert.equal(planRelay({ ...args, state: first.state }).posts.length, 0);
  assert.equal(planRelay({ ...args, now: before - 1 }).posts.length, 0);
  assert.equal(planRelay({ ...args, now: deadline }).posts.length, 0);
  assert.equal(liveReceiptExpiry({ ...options, now: deadline }), undefined);
  assert.equal(liveReceiptExpiry({ ...options, comments: [receipt([])], rows: { rows: [{ kind: 'real', runner: 'live' }] } }), undefined);
});

test('legacy ssh host named local remains SSH rather than a local append', async () => {
  const { executeRelay } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, existsSync, rmSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'ratchet-legacy-local-')); const inbox = join(root, 'inbox.md');
  let delivered = '';
  try {
    assert.equal(executeRelay({ path: join(root, 'state.json'), now, fetch: () => {}, collect: () => input,
      config: () => ({ sshHost: 'local', remoteInbox: inbox, localOutbox: join(root, 'outbox.md') }),
      ssh: text => { delivered += text; } }), 0);
    assert.match(delivered, /owner is not configured/);
    assert.match(delivered, /→ @orc.*RED/);
    assert.equal(existsSync(inbox), false);
  } finally { rmSync(root, { recursive: true }); }
});

test('config prefers its own path, falls back only when absent, and requires orc escalation', async () => {
  const { readConfig } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, mkdirSync, writeFileSync, rmSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'relay-config-path-'));
  const fresh = join(root, '.golems/ratchet/relay.json'); const old = join(root, '.config/golems/ratchet-relay.json');
  const config = { sshHost: 'relay.example', remoteInbox: '/srv/orc.md', localOutbox: '/srv/outbox.md', owner,
    escalate: { name: 'orc', host: 'relay.example', inbox: '/srv/orc.md' } };
  try {
    mkdirSync(join(root, '.config/golems'), { recursive: true }); mkdirSync(join(root, '.golems/ratchet'), { recursive: true });
    writeFileSync(old, JSON.stringify(config));
    assert.equal(readConfig(undefined, root).configPath, old);
    writeFileSync(fresh, JSON.stringify({ ...config, owner: { ...owner, name: 'new-owner' } }));
    assert.equal(readConfig(undefined, root).owner.name, 'new-owner');
    assert.equal(readConfig(undefined, root).configPath, fresh);
    writeFileSync(fresh, '{'); assert.throws(() => readConfig(undefined, root));
    writeFileSync(fresh, JSON.stringify({ ...config, escalate: undefined })); assert.throws(() => readConfig(undefined, root), /invalid config/);
    writeFileSync(fresh, JSON.stringify({ ...config, owner: undefined, escalate: { ...config.escalate, name: 'other' } }));
    assert.throws(() => readConfig(undefined, root), /invalid config/);
  } finally { rmSync(root, { recursive: true }); }
});

test('routing notices precede all posts, dedupe, retry only undelivered routes, and pin prior targets', async () => {
  const { executeRelay } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, readFileSync, rmSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'relay-routing-')); const path = join(root, 'state.json');
  let settings = { owner: { ...owner, host: 'owner.example' }, escalate: { name: 'orc', host: 'old.example', inbox: '/srv/old.md' },
    sshHost: 'legacy.example', remoteInbox: '/srv/legacy.md', localOutbox: join(root, 'outbox.md'), configPath: '/routing/relay.json', secret: 'TOKEN_secret' };
  const calls = []; let failHost;
  const options = { path, now, config: () => settings, fetch: () => {}, collect: () => input, outbox: () => {},
    ssh: (text, cfg) => { if (cfg.sshHost === failHost) throw Error('TOKEN_secret'); calls.push({ text, host: cfg.sshHost }); } };
  const state = () => JSON.parse(readFileSync(path));
  try {
    assert.equal(executeRelay(options), 0);
    assert.match(calls[0].text, /→ @orc.*ROUTING: warnings now go to @skillcreator-lead/);
    assert.equal(calls[0].host, 'old.example'); assert.match(calls[1].text, /RED:/);
    assert.doesNotMatch(JSON.stringify(calls), /TOKEN_secret/);
    const initial = state().routing.fingerprint;
    calls.length = 0; assert.equal(executeRelay(options), 0); assert.equal(calls.length, 0);
    settings = { ...settings, owner: { ...settings.owner, name: 'new-owner' }, escalate: { name: 'orc', host: 'new.example', inbox: '/srv/new.md' } };
    failHost = 'new.example'; assert.equal(executeRelay(options), 1);
    assert.equal(state().routing.fingerprint, initial); assert.equal(calls.length, 1); assert.equal(calls[0].host, 'old.example');
    const beforeDry = readFileSync(path, 'utf8'); const printed = []; const log = console.log;
    try {
      console.log = text => printed.push(text);
      assert.equal(executeRelay({ ...options, dry: true }), 0);
      assert.equal((printed.join('').match(/ROUTING:/g) ?? []).length, 1);
      assert.equal(readFileSync(path, 'utf8'), beforeDry); assert.equal(calls.length, 1);
    } finally { console.log = log; }
    failHost = undefined; assert.equal(executeRelay(options), 0);
    assert.equal(calls.length, 2); assert.equal(calls[1].host, 'new.example'); assert.notEqual(state().routing.fingerprint, initial);
    calls.length = 0; settings = { ...settings, configPath: '/routing/other.json' };
    assert.equal(executeRelay(options), 0); assert.equal(calls.length, 1); assert.match(calls[0].text, /config \/routing\/other.json/);
    calls.length = 0; settings = { ...settings, owner: { ...settings.owner, inbox: '/srv/new-owner.md' } };
    failHost = 'new.example'; assert.equal(executeRelay(options), 1); assert.equal(calls.length, 0);
    settings = { ...settings, escalate: { name: 'orc', host: 'third.example', inbox: '/srv/third.md' } };
    failHost = undefined; assert.equal(executeRelay(options), 0);
    assert.deepEqual(calls.map(c => c.host), ['new.example', 'new.example', 'third.example']);
  } finally { rmSync(root, { recursive: true }); }
});

test('routing announcement appends locally and dry run leaves state and inbox unchanged', async () => {
  const { executeRelay } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, readFileSync, existsSync, rmSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'relay-local-routing-')); const path = join(root, 'state.json');
  const inbox = join(root, 'orc.md'); const settings = { owner, sshHost: 'legacy.example', remoteInbox: '/srv/legacy.md',
    escalate: { name: 'orc', host: 'local', inbox }, localOutbox: join(root, 'outbox.md') };
  const options = { path, now, config: () => settings, fetch: () => {}, collect: () => ({ ...input, incident: null }) };
  const original = console.log; const printed = [];
  try {
    console.log = text => printed.push(text);
    assert.equal(executeRelay({ ...options, dry: true }), 0);
    assert.match(printed[0], /ROUTING:/); assert.equal(existsSync(inbox), false); assert.equal(existsSync(path), false);
    assert.equal(executeRelay(options), 0);
    assert.equal((readFileSync(inbox, 'utf8').match(/ROUTING:/g) ?? []).length, 1);
    const before = readFileSync(path, 'utf8');
    settings.owner = { ...owner, name: 'new-owner' };
    assert.equal(executeRelay({ ...options, dry: true }), 0);
    assert.equal(readFileSync(path, 'utf8'), before);
    assert.equal((readFileSync(inbox, 'utf8').match(/ROUTING:/g) ?? []).length, 1);
  } finally { console.log = original; rmSync(root, { recursive: true }); }
});

// A home for the real CLI, with a legacy config and stand-ins for git and gh.
function cliHome() {
  const { mkdtempSync, mkdirSync, writeFileSync } = fs;
  const root = mkdtempSync(join(tmpdir(), 'relay-cli-')); const bin = join(root, 'bin');
  const oldInbox = join(root, 'old-orc.md');
  const config = { owner: { ...owner, inbox: join(root, 'owner.md') }, escalate: { name: 'orc', host: 'local', inbox: oldInbox },
    sshHost: 'unused.example', remoteInbox: '/srv/legacy.md', localOutbox: join(root, 'outbox.md') };
  mkdirSync(bin); mkdirSync(join(root, '.config/golems'), { recursive: true }); mkdirSync(join(root, '.golems/ratchet'), { recursive: true });
  writeFileSync(join(root, '.config/golems/ratchet-relay.json'), JSON.stringify(config));
  const head = 'a'.repeat(40);
  const rows = { schema: 1, rows: [{ id: 'live', bug_sha: head, fix_sha: head, kind: 'real', runner: 'live', direction: 'pass', ceiling: true, command: 'true', metric: 'test' }] };
  writeFileSync(join(bin, 'git'), `#!${process.execPath}\nconst a=process.argv.slice(2); if(a[0] !== 'fetch') console.log(a[0] === 'show' ? ${JSON.stringify(JSON.stringify(rows))} : ${JSON.stringify(head)});\n`, { mode: 0o700 });
  const issue = { user: { login: 'github-actions[bot]' }, body: `<!-- golems-ratchet-schedule -->\n${JSON.stringify({ schema: 1, ...incident, active: false })}` };
  const pull = { number: 1200, merged_at: '2026-11-01T00:00:00Z', merge_commit_sha: head, base: { ref: 'master' } };
  writeFileSync(join(bin, 'gh'), `#!${process.execPath}\nconst p=process.argv.at(-1); console.log(JSON.stringify([p.includes('?state=all') ? [${JSON.stringify(issue)}] : p.endsWith('/pulls') ? [${JSON.stringify(pull)}] : []]));\n`, { mode: 0o700 });
  return { root, bin, oldInbox, config };
}

test('the worker setup check runs after a scheduled relay and changes nothing about it', () => {
  const relay = new URL('./ratchet-inbox-relay.mjs', import.meta.url).href;
  const run = (argv, body, { limit = 30000, broken = false, own = false } = {}) => {
    const { root, bin, oldInbox } = cliHome();
    const check = join(root, 'check.mjs'), seen = join(root, 'seen.json'), state = join(root, '.golems/ratchet/inbox-relay-state.json');
    const read = file => fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : null;
    try {
      if (broken) fs.writeFileSync(join(root, '.golems/ratchet/relay.json'), '{');
      // The check records its arguments and what the relay had finished by then.
      if (body !== undefined) fs.writeFileSync(check, `import fs from 'node:fs';
        const read = file => fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : null;
        fs.writeFileSync(${JSON.stringify(seen)}, JSON.stringify({ argv: process.argv.slice(2), posts: read(${JSON.stringify(oldInbox)}),
          state: read(${JSON.stringify(state)}), locked: fs.existsSync(${JSON.stringify(state + '.lock')}) }));
        ${body}`);
      const result = spawnSync(process.execPath, ['--input-type=module', '-e',
        `import { main } from ${JSON.stringify(relay)}; process.exitCode = main(${JSON.stringify(argv)}, ${JSON.stringify({ check: own ? undefined : check, limit })});`],
      { env: { HOME: root, PATH: `${bin}:${process.env.PATH}` }, encoding: 'utf8', timeout: 50000 });
      return { status: result.status, stderr: result.stderr, stdout: result.stdout, posts: read(oldInbox), state: read(state), seen: JSON.parse(read(seen)) };
    } finally { fs.rmSync(root, { recursive: true }); }
  };
  for (const argv of [[], ['--dry-run'], ['--dry-run', '--scheduled']]) assert.equal(run(argv, '').seen, null, argv.join(' '));

  const cases = {
    good: run(['--scheduled'], 'console.log("one line");'),
    failing: run(['--scheduled'], 'console.log("one line"); process.exit(2);'),
    hanging: run(['--scheduled'], 'process.on("SIGTERM", () => {}); setInterval(() => {}, 1000);', { limit: 2000 }),
    missing: run(['--scheduled']),
  };
  for (const [name, { status, posts, state, seen }] of Object.entries(cases)) {
    assert.equal(status, 0, name);
    assert.equal((posts.match(/### /g) ?? []).length, 1, name); assert.match(posts, /ROUTING:/);
    assert.deepEqual(JSON.parse(state).pending, [], name); assert.equal(JSON.parse(state).failures, undefined, name);
    if (seen) assert.deepEqual(seen, { argv: ['--daily'], posts, state, locked: false }, name);
  }
  assert.ok(cases.good.seen && cases.failing.seen); assert.equal(cases.missing.seen, null);
  assert.match(cases.good.stdout, /one line/); assert.match(cases.hanging.stderr, /worker setup check: ETIMEDOUT/);

  // The default path is the real check, which is silent in a home without its config.
  assert.equal(run(['--scheduled'], undefined, { own: true }).stderr, '');
  const broken = run(['--scheduled'], '', { broken: true });
  assert.equal(broken.status, 1); assert.deepEqual(broken.seen.argv, ['--daily']); assert.equal(broken.state, broken.seen.state);
});

test('real CLI uses the selected config and persists notices before an unchanged rerun', async () => {
  const { writeFileSync, readFileSync, rmSync } = fs;
  const { root, bin, oldInbox, config } = cliHome();
  const newInbox = join(root, 'new-orc.md');
  try {
    const run = () => {
      const result = spawnSync(process.execPath, [new URL('./ratchet-inbox-relay.mjs', import.meta.url).pathname],
        { env: { HOME: root, PATH: `${bin}:${process.env.PATH}` }, encoding: 'utf8' });
      assert.equal(result.status, 0, result.stderr);
    };
    run(); assert.match(readFileSync(oldInbox, 'utf8'), /config .*\.config\/golems\/ratchet-relay.json/);
    writeFileSync(join(root, '.golems/ratchet/relay.json'), JSON.stringify({ ...config, escalate: { ...config.escalate, inbox: newInbox } }));
    run(); assert.equal((readFileSync(oldInbox, 'utf8').match(/ROUTING:/g) ?? []).length, 2);
    assert.equal((readFileSync(newInbox, 'utf8').match(/ROUTING:/g) ?? []).length, 1);
    run(); assert.equal((readFileSync(newInbox, 'utf8').match(/ROUTING:/g) ?? []).length, 1);
    const state = JSON.parse(readFileSync(join(root, '.golems/ratchet/inbox-relay-state.json')));
    assert.equal(state.routing.configPath, join(root, '.golems/ratchet/relay.json')); assert.equal(state.routingChange, undefined);
  } finally { rmSync(root, { recursive: true }); }
});

test('legacy SSH alias local and explicit local append are distinct notice destinations', async () => {
  const { executeRelay } = await import('./ratchet-inbox-relay.mjs');
  const { mkdtempSync, readFileSync, writeFileSync, existsSync, rmSync } = await import('node:fs');
  const root = mkdtempSync(join(tmpdir(), 'relay-local-mode-')); const inbox = join(root, 'orc.md');
  let settings = { sshHost: 'local', remoteInbox: inbox, localOutbox: join(root, 'outbox.md') };
  const remote = [];
  const options = { path: join(root, 'state.json'), now, config: () => settings, fetch: () => {},
    collect: () => ({ ...input, incident: null }), ssh: text => remote.push(text) };
  try {
    assert.equal(executeRelay(options), 0); assert.equal(existsSync(inbox), false);
    remote.length = 0;
    settings = { ...settings, owner: { name: 'orc', host: 'local', inbox }, escalate: { name: 'orc', host: 'local', inbox } };
    assert.equal(executeRelay(options), 0);
    assert.equal(remote.length, 1); assert.match(remote[0], /ROUTING:/);
    assert.equal((readFileSync(inbox, 'utf8').match(/ROUTING:/g) ?? []).length, 1);
    assert.equal(executeRelay(options), 0); assert.equal(remote.length, 1);
    const state = JSON.parse(readFileSync(options.path));
    state.pending = ['remote alert', { target: 'owner', text: 'local alert' }];
    writeFileSync(options.path, JSON.stringify(state));
    assert.equal(executeRelay({ ...options, ssh() { throw Error('offline'); } }), 1);
    assert.match(readFileSync(inbox, 'utf8'), /local alert$/);
    assert.deepEqual(JSON.parse(readFileSync(options.path)).pending, ['remote alert']);
  } finally { rmSync(root, { recursive: true }); }
});
