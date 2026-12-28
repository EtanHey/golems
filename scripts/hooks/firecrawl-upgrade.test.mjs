import assert from 'node:assert/strict';
import child from 'node:child_process';
import fs from 'node:fs';
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import os from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import { firecrawlDown, firecrawlLayout, prepareFirecrawlConfig } from './firecrawl-services.mjs';

function upgrade(t, { api = false, missing = false, nodeVersion = '24.0.0' } = {}) {
  const scratch = fileURLToPath(new URL('../../docs.local/firecrawl-upgrade/', import.meta.url));
  mkdirSync(scratch, { recursive: true });
  const home = mkdtempSync(join(scratch, 'home-'));
  const node = '/fixture/node';
  const layout = firecrawlLayout(home, node);
  const job = layout.jobs[api ? 0 : 1];
  const current = api ? layout.cargoRoot : layout.frontRoot;
  const old = join(layout.root, api ? 'local-0.0.9' : 'mcp-3.42.0');
  const previous = job.text.replace(current, old);
  function put(file, text = '') {
    mkdirSync(dirname(file), { recursive: true });
    writeFileSync(file, text);
  }
  for (const item of layout.jobs) put(item.path, item === job ? previous : item.text);
  put(layout.local);
  put(layout.front);
  put(join(dirname(layout.front), '../package.json'), JSON.stringify({ version: layout.frontRoot.split('mcp-').at(-1) }));
  if (!missing) put((api ? layout.local : layout.front).replace(current, old), 'original');

  const events = [], errors = [];
  let now = 0, loaded = previous, leaving;
  t.mock.method(Date, 'now', () => now);
  t.mock.method(Atomics, 'wait', (_, index, value, ms) => { now += ms; });
  t.mock.method(console, 'error', message => errors.push(message));
  t.mock.method(os, 'userInfo', () => ({ homedir: home }));
  const ok = { status: 0, stdout: '' };
  const fixture = { layout, old, previous, job, events, errors, put, ready: () => true,
    delay: 400, failures: [], attempts: 0, gone: false };
  t.mock.method(child, 'spawnSync', (file, args, options) => {
    if (file === node) {
      let status = 0;
      runInNewContext(args[1], { process: { versions: { node: nodeVersion }, exit: code => { status = code; } } });
      return { status };
    }
    if (file === layout.local) return { status: 0, stdout: 'firecrawl-local 0.1.0' };
    if (file === 'launchctl') {
      if (fixture.watchFailure && args.at(-1).includes('firecrawl-watch')) {
        if (args[0] === 'print') return { status: 1, stderr: 'Could not find service' };
        events.push(args[0]);
        return { status: 1, stderr: 'watch unavailable' };
      }
      fixture.timeout = options.timeout;
      const timedOut = { status: null, error: Object.assign(Error('timed out'), { code: 'ETIMEDOUT' }) };
      if (now >= leaving) { loaded = null; leaving = undefined; }
      if (args[0] === 'print') {
        if (args[1].endsWith(job.label) && !loaded) return { status: 1, stderr: 'Could not find service' };
        return { status: 0, stdout: 'state = running' };
      }
      assert.ok(args.at(-1).endsWith(job.label) || args.at(-1) === job.path);
      if (args[0] === 'bootout') {
        if (!leaving) { leaving = now + fixture.delay; events.push('stop'); }
        else return { status: 3, stderr: 'Boot-out failed: 3: No such process' };
        if (fixture.gone) {
          loaded = null;
          leaving = undefined;
          return { status: 3, stderr: 'Boot-out failed: 3: No such process' };
        }
        return fixture.stopTimeout ? timedOut : ok;
      }
      fixture.attempts++;
      if (fixture.notApplied && fixture.attempts === 1) return timedOut;
      const status = leaving ? 5 : fixture.failures.shift();
      if (status) return { status, stderr: status === 5 ? 'Bootstrap failed: 5: Input/output error' : 'Permission denied' };
      loaded = readFileSync(job.path, 'utf8');
      events.push(loaded === previous ? 'old' : 'new');
      return fixture.startTimeout ? timedOut : ok;
    }
    if (file === '/usr/bin/curl') {
      if (args.at(-1) !== job.readiness) return ok;
      return { status: fixture.ready(loaded === previous, now) ? 0 : 1 };
    }
    assert.fail('unexpected command ' + file);
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });
  fixture.install = () => prepareFirecrawlConfig({ firecrawl: true, configWithoutFirecrawl: 'unchanged' }, home,
    { home, node, tailscaleCommand: () => ({ status: 1 }) });
  return fixture;
}

test('final readiness retries a busy listener within one shared deadline', t => {
  const f = upgrade(t);
  f.ready = (_, now) => now >= 12000;
  assert.equal(firecrawlDown(dirname(dirname(f.layout.root))), false);
  const start = Date.now();
  f.ready = () => false;
  assert.equal(firecrawlDown(dirname(dirname(f.layout.root))), true);
  assert.ok(Date.now() - start >= 12000 && Date.now() - start <= 15000);
});

test('watch bootstrap failure comes after service startup and leaves migration enabled', t => {
  const f = upgrade(t);
  f.watchFailure = true;
  assert.equal(f.install().firecrawl, true);
  assert.deepEqual(f.events, ['stop', 'new', 'bootstrap']);
  assert.match(f.errors[0], /firecrawl-watch drift: .*watch unavailable/);
});

test('front waits for departure before loading the replacement', t => {
  const f = upgrade(t);
  assert.equal(f.install().firecrawl, true, f.errors.join('\n'));
  assert.equal(f.attempts, 1);
});

test('timed out launch requests are checked against the label', t => {
  const f = upgrade(t);
  f.stopTimeout = f.startTimeout = true;
  assert.equal(f.install().firecrawl, true, f.errors.join('\n'));
  assert.equal(f.timeout, 15000);
  assert.deepEqual(f.events, ['stop', 'new']);
});

test('a timed out bootstrap with no label still restores the previous job', t => {
  const f = upgrade(t);
  f.notApplied = true;
  f.install();
  assert.match(f.errors[0], /timed out.*restored/);
  assert.deepEqual(f.events, ['stop', 'old']);
});

test('front retries transient bootstrap errors after departure', t => {
  const f = upgrade(t);
  f.delay = 0;
  f.failures.push(5, 5);
  assert.equal(f.install().firecrawl, true);
  assert.equal(f.attempts, 3);
});

test('front tolerates a concurrent departure', t => {
  const f = upgrade(t);
  f.gone = true;
  assert.equal(f.install().firecrawl, true);
});

test('a slow departure still loads the replacement', t => {
  const f = upgrade(t);
  f.delay = 10000;
  assert.equal(f.install().firecrawl, true);
  assert.deepEqual(f.events, ['stop', 'new']);
});

test('an unfinished rollback departure cannot pass on a still answering listener', t => {
  const f = upgrade(t);
  f.ready = () => { f.delay = 60000; return false; };
  assert.equal(f.install().departureUnconfirmed, true);
  assert.match(f.errors[0], /no replacement confirmed/);
});

test('front stops at a bounded departure and a bounded bootstrap deadline', t => {
  const f = upgrade(t);
  f.delay = 60000;
  assert.equal(f.install().departureUnconfirmed, true);
  assert.match(f.errors[0], /still loaded/);
  assert.equal(f.attempts, 0);
  assert.equal(readFileSync(f.job.path, 'utf8'), f.previous);
});

test('front gives up on persistent error five and tries the installed plist once more', t => {
  const f = upgrade(t);
  f.failures = Array(100).fill(5);
  f.install();
  assert.match(f.errors[0], /could not restore.*final load/);
  assert.ok(f.attempts > 3 && f.attempts < 100);
});

test('front makes one last load after two permanent errors without retrying either', t => {
  const f = upgrade(t);
  f.delay = 0;
  f.failures.push(1, 1);
  f.install();
  assert.match(f.errors[0], /could not restore/);
  assert.deepEqual(f.events, ['stop', 'old']);
  assert.equal(f.attempts, 3);
});

test('front rejects Node below the locked minimum before stopping a job', t => {
  const lock = JSON.parse(readFileSync(new URL('./firecrawl-mcp/package-lock.json', import.meta.url)));
  const minimum = lock.packages['node_modules/firecrawl-mcp'].engines.node;
  assert.equal(minimum, '>=22.18.0');
  const f = upgrade(t, { nodeVersion: '22.17.9' });
  assert.equal(f.install().configNext, 'unchanged');
  assert.ok(f.errors[0].includes('Node >= 22.18.0'));
  assert.deepEqual(f.events, []);
});

test('front rejects an older Node major even with a high minor', t => {
  const f = upgrade(t, { nodeVersion: '21.19.0' });
  assert.equal(f.install().configNext, 'unchanged');
  assert.deepEqual(f.events, []);
});

test('front accepts the minimum Node release', t => {
  const f = upgrade(t, { nodeVersion: '22.18.0' });
  assert.equal(f.install().firecrawl, true);
  assert.deepEqual(f.events, ['stop', 'new']);
});

test('failed front waits for the restored version and skips migration', t => {
  const f = upgrade(t);
  let last;
  f.ready = (old, now) => { last = now; return old && now >= 12_000; };
  assert.equal(f.install().configNext, 'unchanged');
  assert.deepEqual(f.events, ['stop', 'new', 'stop', 'old']);
  assert.equal(readFileSync(f.job.path, 'utf8'), f.previous);
  assert.ok(last >= 12_000);
  assert.match(f.errors[0], /mcp-3\.47\.0.*restored mcp-3\.42\.0/);
});

test('failed API restores its previous launch agent', t => {
  const f = upgrade(t, { api: true });
  f.ready = old => old;
  f.install();
  assert.deepEqual(f.events, ['stop', 'new', 'stop', 'old']);
  assert.match(f.errors[0], /local-0\.1\.0.*restored local-0\.0\.9/);
});

test('final API probe restores the previous launch agent', t => {
  const f = upgrade(t, { api: true });
  let probes = 0;
  f.ready = old => old || ++probes === 1;
  assert.equal(f.install().configNext, 'unchanged');
  assert.deepEqual(f.events, ['stop', 'new', 'stop', 'old']);
  assert.equal(readFileSync(f.job.path, 'utf8'), f.previous);
  assert.match(f.errors[0], /API unavailable after front startup.*restored local-0\.0\.9/);
});

test('final API probe reports a failed restore alongside the outage', t => {
  const f = upgrade(t, { api: true });
  let probes = 0;
  f.ready = () => ++probes === 1;
  f.install();
  assert.deepEqual(f.events, ['stop', 'new', 'stop', 'old']);
  assert.match(f.errors[0], /API unavailable after front startup.*could not restore local-0\.0\.9.*did not become ready/);
});

test('missing previous package reports both versions without loading a broken path', t => {
  const f = upgrade(t, { missing: true });
  f.ready = () => false;
  f.install();
  assert.deepEqual(f.events, ['stop', 'new']);
  assert.match(f.errors[0], /mcp-3\.47\.0.*could not restore mcp-3\.42\.0.*missing/);
});

test('failed rollback readiness is reported separately', t => {
  const f = upgrade(t);
  f.ready = () => false;
  f.install();
  assert.match(f.errors[0], /could not restore mcp-3\.42\.0: .*did not become ready/);
});

test('delayed front prunes only stale packages after readiness and leaves links alone', t => {
  const f = upgrade(t);
  const { root, front, local } = f.layout;
  const stale = join(root, 'mcp-3.40.0');
  const link = join(root, 'mcp-3.39.0');
  const kept = [front, local, join(f.old, 'keep'), join(root, 'mcp-3.40.0.previous-x/data'),
    join(root, 'mcp-3.40/data'), join(root, 'local-0.0.8/data'), join(root, 'mcp-3.41.0')];
  for (const path of kept) f.put(path);
  f.put(join(stale, 'lib/package/file'));
  fs.symlinkSync(f.old, link);
  fs.symlinkSync(f.old, join(stale, 'lib/link'));
  let last = 0;
  f.ready = (_, now) => {
    assert.ok(fs.existsSync(stale));
    last = now;
    return now >= 3000;
  };
  assert.equal(f.install().firecrawl, true);
  assert.ok(last >= 3000);
  assert.ok(!fs.existsSync(stale));
  f.ready = () => true;
  assert.equal(f.install().firecrawl, true);
  assert.deepEqual(f.events, ['stop', 'new']);
  assert.ok(fs.lstatSync(link).isSymbolicLink());
  for (const path of kept) assert.ok(fs.existsSync(path), path);
});

test('API removes obsolete local versions only after a successful change', t => {
  const f = upgrade(t, { api: true });
  const stale = join(f.layout.root, 'local-0.0.1');
  f.put(join(stale, 'bin/tool'));
  f.ready = old => old;
  f.install();
  assert.ok(fs.existsSync(stale));
  f.ready = () => true;
  assert.equal(f.install().firecrawl, true);
  assert.ok(!fs.existsSync(stale));
  assert.ok(fs.existsSync(f.old));
  assert.ok(fs.existsSync(f.layout.local));
});

test('one removal failure warns once and does not fail the install', t => {
  const f = upgrade(t);
  const file = join(f.layout.root, 'mcp-1.0.0/file');
  f.put(file);
  t.mock.method(fs, 'unlinkSync', () => { throw Object.assign(new Error(), { code: 'EACCES' }); });
  syncBuiltinESMExports();
  assert.equal(f.install().firecrawl, true);
  assert.deepEqual(f.errors.filter(line => line.includes('remove')), ['Firecrawl: could not remove mcp-1.0.0 (EACCES)']);
});
