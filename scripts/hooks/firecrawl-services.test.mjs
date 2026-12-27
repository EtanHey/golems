import { strict as assert } from 'node:assert';
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { createTailscaleCommand, ensureFirecrawlServe, firecrawlLayout, inspectFirecrawlServe, reportFirecrawlStatus } from './firecrawl-services.mjs';

const hostname = 'm1.example.invalid';
const frontVersion = '3.47.0';
const hostPort = hostname + ':3913';
const proxy = 'http://127.0.0.1:3913';
const mapping = {
  TCP: { 3913: { HTTPS: true } },
  Web: { [hostPort]: { Handlers: { '/': { Proxy: proxy } } } },
};

test('Firecrawl front manifest and lockfile match the installed fixture', () => {
  const read = name => JSON.parse(readFileSync(new URL('./firecrawl-mcp/' + name, import.meta.url), 'utf8'));
  const packages = read('package-lock.json').packages;
  assert.equal(read('package.json').dependencies['firecrawl-mcp'], frontVersion);
  assert.equal(packages[''].dependencies['firecrawl-mcp'], frontVersion);
  assert.equal(packages['node_modules/firecrawl-mcp'].version, frontVersion);
});

test('Firecrawl front install directory and release guide match the installed fixture', () => {
  const layout = firecrawlLayout('/synthetic/home', process.execPath);
  assert.equal(layout.frontRoot, join(layout.root, 'mcp-' + frontVersion));
  const guide = readFileSync(new URL('./README-release-hooks.md', import.meta.url), 'utf8');
  assert.equal(guide.match(/`firecrawl-mcp`\s+(\d+\.\d+\.\d+)/)?.[1], frontVersion);
});

test('Serve chooses the first existing absolute Tailscale candidate with an empty environment', () => {
  const tried = [], calls = [];
  const candidates = ['tailscale', '/synthetic/missing/tailscale', '/synthetic/cli/tailscale', '/synthetic/fallback/tailscale'];
  const choose = createTailscaleCommand({
    candidates,
    exists: file => { tried.push(file); return file === 'tailscale' || file === candidates[2] || file === candidates[3]; },
    spawn: (...args) => { calls.push(args); return { status: 0 }; },
  });
  assert.equal(choose(['status', '--json']).status, 0);
  assert.deepEqual(tried, candidates.slice(1, 3));
  assert.deepEqual(calls, [[candidates[2], ['status', '--json'], { encoding: 'utf8', timeout: 15_000, env: {} }]]);
  const missing = createTailscaleCommand({ candidates, exists: () => false,
    spawn: () => assert.fail('no Tailscale binary was selected') });
  assert.equal(inspectFirecrawlServe(missing).state, 'unavailable');
});

function serveFixture(config) {
  const calls = [];
  const command = args => {
    if (args[0] === 'status') return { status: 0, stdout: JSON.stringify({ Self: { DNSName: hostname + '.' } }) };
    if (args[1] === 'status') return { status: 0, stdout: JSON.stringify(config) };
    calls.push(args);
    assert.deepEqual(args, ['serve', '--bg', '--https=3913', proxy]);
    Object.assign(config.TCP, mapping.TCP);
    Object.assign(config.Web, mapping.Web);
    return { status: 0 };
  };
  return { calls, command };
}

test('Serve adds only the missing HTTPS mapping, preserves other ports and is idempotent', () => {
  const existing = { TCP: { 443: { HTTPS: true } }, Web: { [hostname + ':443']: { Handlers: { '/': { Proxy: 'http://127.0.0.1:8000' } } } } };
  const before = structuredClone(existing);
  const { calls, command } = serveFixture(existing);
  assert.deepEqual(inspectFirecrawlServe(command), {
    hostname, state: 'missing', problem: 'HTTPS port 3913 has no Serve mapping',
  });
  ensureFirecrawlServe(hostname, command);
  ensureFirecrawlServe(hostname, command);
  assert.equal(calls.length, 1);
  assert.deepEqual(inspectFirecrawlServe(command), { hostname, state: 'ready' });
  assert.deepEqual(existing.Web[hostPort], mapping.Web[hostPort]);
  assert.deepEqual(existing.TCP[443], before.TCP[443]);
  assert.deepEqual(existing.Web[hostname + ':443'], before.Web[hostname + ':443']);
});

test('Serve refuses changed, foreground, and Funnel mappings without making a write', () => {
  const configs = [
    { TCP: { 3913: { HTTPS: true } }, Web: { [hostPort]: { Handlers: { '/': { Proxy: 'http://127.0.0.1:8000' } } } } },
    { Foreground: { anotherSession: mapping } },
    { ...mapping, AllowFunnel: { [hostPort]: true } },
  ];
  for (const config of configs) {
    const { calls, command } = serveFixture(config);
    assert.equal(inspectFirecrawlServe(command).state, 'conflict');
    assert.throws(() => ensureFirecrawlServe(hostname, command), /port 3913/);
    assert.deepEqual(calls, []);
  }
});

test('the front plist uses the stable Homebrew Node path for an existing keg', t => {
  const scratch = fileURLToPath(new URL('../../docs.local/firecrawl-status/', import.meta.url));
  mkdirSync(scratch, { recursive: true });
  const home = mkdtempSync(join(scratch, 'keg-'));
  t.after(() => rmSync(home, { recursive: true, force: true }));
  const keg = join(home, 'Cellar/node/26.14.0/bin/node'), opt = join(home, 'opt/node/bin/node');
  for (const binary of [keg, opt]) {
    mkdirSync(dirname(binary), { recursive: true });
    writeFileSync(binary, '#!/bin/sh\nexit 0\n', { mode: 0o700 });
  }
  const plist = firecrawlLayout(home, keg).jobs[1].text;
  assert.ok(plist.includes('<string>' + opt + '</string>'));
  assert.ok(!plist.includes(keg));
});

test('Firecrawl watcher runs every five minutes without KeepAlive', () => {
  const watch = firecrawlLayout('/synthetic/home', process.execPath).jobs[2];
  assert.match(watch.text, /<key>StartInterval<\/key><integer>300<\/integer>/);
  assert.doesNotMatch(watch.text, /KeepAlive|RunAtLoad/);
  assert.ok(watch.text.includes('/current/scripts/fleet/firecrawl-watch.py'));
  assert.doesNotMatch(watch.text, /<string>-i<\/string>/);
  assert.ok(watch.text.includes('<key>Nice</key><integer>10</integer>'));
  assert.ok(watch.text.includes('<key>LowPriorityIO</key><true/>'));
  assert.ok(watch.text.includes('<key>ProcessType</key><string>Background</string>'));
  for (const job of firecrawlLayout('/synthetic/home', process.execPath).jobs.slice(0, 2)) {
    assert.ok(job.text.includes('<string>-i</string>'));
  }
});

test('status detects each stopped Firecrawl service independently', t => {
  const scratch = fileURLToPath(new URL('../../docs.local/firecrawl-status/', import.meta.url));
  mkdirSync(scratch, { recursive: true });
  const home = mkdtempSync(join(scratch, 'home-'));
  t.after(() => rmSync(home, { recursive: true, force: true }));
  const node = process.execPath;
  const layout = firecrawlLayout(home, node, hostname);
  const tailscaleCommand = serveFixture(structuredClone(mapping)).command;
  assert.ok(layout.jobs[1].text.includes('<string>FIRECRAWL_MCP_ALLOWED_HOSTS=' + hostname + '</string>'));
  for (const job of layout.jobs) {
    mkdirSync(dirname(job.path), { recursive: true });
    writeFileSync(job.path, job.text);
  }
  mkdirSync(dirname(layout.local), { recursive: true });
  writeFileSync(layout.local, '#!/bin/sh\nprintf "%s\\n" "firecrawl-local 0.1.0"\n', { mode: 0o700 });
  mkdirSync(dirname(layout.front), { recursive: true });
  writeFileSync(layout.front, '');
  writeFileSync(join(dirname(layout.front), '../package.json'), JSON.stringify({ version: frontVersion }));

  const messages = [];
  t.mock.method(console, 'log', message => messages.push(message));
  const watch = layout.jobs[2];
  mkdirSync(dirname(watch.args.at(-1)), { recursive: true });
  writeFileSync(watch.args.at(-1), '');
  for (const stopped of layout.jobs.filter(job => job.readiness)) {
    messages.length = 0;
    const command = ([, service]) => service.endsWith(stopped.label) ? '\tstate = waiting\n' : '\tstate = running\n';
    assert.equal(reportFirecrawlStatus({ home, node, activate: true, command, tailscaleCommand, probe: () => true }), 1);
    assert.ok(messages.includes(stopped.name + ' drift: service down'));
    const healthy = layout.jobs.find(job => job !== stopped);
    assert.ok(messages.includes(healthy.name + ' ok'));
  }
  assert.equal(reportFirecrawlStatus({ home, node, activate: true,
    command: () => '\tstate = running\n', tailscaleCommand, probe: () => true }), 0);
  assert.equal(reportFirecrawlStatus({ home, node, activate: true,
    command: ([, label]) => label.endsWith(watch.label) ? 'state = waiting' : 'state = running',
    tailscaleCommand, probe: () => true }), 0);
  assert.equal(reportFirecrawlStatus({ home, node, activate: true,
    command: ([, label]) => {
      if (label.endsWith(watch.label)) throw Object.assign(Error(), { code: 'LAUNCHD_NOT_LOADED' });
      return 'state = running';
    }, tailscaleCommand, probe: () => true }), 1);
  for (const config of [{}, { ...mapping, AllowFunnel: { [hostPort]: true } }]) {
    messages.length = 0;
    assert.equal(reportFirecrawlStatus({ home, node, activate: true, command: () => '\tstate = running\n',
      tailscaleCommand: serveFixture(config).command, probe: () => true }), 1);
    assert.ok(messages.some(message => message.startsWith('firecrawl-tailnet drift:')));
  }
});
