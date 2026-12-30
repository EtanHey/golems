import { realNode } from './lib/node-home.mjs';
import { afterAll, afterEach, beforeAll, expect, setDefaultTimeout, test } from 'bun:test';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { cpSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readlinkSync, readdirSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { buildRelease, shipped } from '../release/build-release.mjs';

setDefaultTimeout(60_000);
const repo = path.resolve(import.meta.dir, '../..');
const scratch = path.join(repo, 'docs.local');
let buildRoot, sharedRelease;
const roots = [];
afterEach(() => roots.splice(0).forEach(root => rmSync(root, { recursive: true, force: true })));
function command(bin, args, options = {}) {
  const r = spawnSync(bin, args, { encoding: 'utf8', env: { PATH: process.env.PATH }, ...options });
  if (r.status !== 0) throw new Error(r.stderr || r.stdout);
  return r.stdout.trim();
}
beforeAll(() => {
  mkdirSync(scratch, { recursive: true });
  buildRoot = mkdtempSync(path.join(scratch, 'release-build-'));
  const candidate = path.join(buildRoot, 'candidate');
  mkdirSync(candidate);
  const paths = command('git', ['-C', repo, 'ls-files', '-z']).split('\0').filter(file => shipped(file) || file === 'package.json');
  for (const file of paths) {
    mkdirSync(path.dirname(path.join(candidate, file)), { recursive: true });
    cpSync(path.join(repo, file), path.join(candidate, file), { recursive: true, filter: p => !p.includes('__pycache__') });
  }
  command('git', ['init', '-q', candidate]);
  command('git', ['-C', candidate, 'add', '.']);
  command('git', ['-C', candidate, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost', '-c', 'core.hooksPath=/dev/null', 'commit', '-qm', 'release fixture']);
  sharedRelease = buildRelease({ repo: candidate, out: path.join(buildRoot, 'assets') });
}, 60_000);
afterAll(() => {
  if (buildRoot) rmSync(buildRoot, { recursive: true, force: true });
});
function fixture() {
  const root = mkdtempSync(path.join(scratch, 'client-')); roots.push(root);
  const source = path.join(root, 'release'), home = path.join(root, 'home');
  mkdirSync(source); mkdirSync(home);
  const release = { ...sharedRelease };
  command('tar', ['-xzf', release.tarball, '-C', source]);
  // The installer gets only node/python/sh on PATH; neither git nor scutil is available.
  const bin = path.join(root, 'bin'); mkdirSync(bin);
  for (const name of ['node', 'python3', 'sh']) symlinkSync(name === 'node' ? realNode : command('sh', ['-c', `command -v ${name}`]), path.join(bin, name));
  const env = { HOME: home, CODEX_HOME: path.join(home, '.codex'), PATH: bin, TMP_BLOCK_LEDGER: path.join(root, 'ledger.jsonl') };
  return { root, source, home, env, release };
}
test('release fixtures isolate extracted files and metadata', () => {
  const first = fixture();
  const archive = readFileSync(first.release.tarball);
  const manifest = readFileSync(path.join(first.source, 'MANIFEST.json'));
  writeFileSync(path.join(first.source, 'MANIFEST.json'), '{}');
  writeFileSync(path.join(first.home, 'marker'), 'first');
  first.release.commit = 'changed';
  const next = fixture();
  expect(next.release.tarball).toBe(first.release.tarball);
  expect(readFileSync(next.release.tarball)).toEqual(archive);
  expect(readFileSync(path.join(next.source, 'MANIFEST.json'))).toEqual(manifest);
  expect(next.release.commit).toBe(JSON.parse(manifest).commit);
  expect(readdirSync(next.home)).toEqual([]);
});
function run(f, ...args) {
  const r = spawnSync('node', [path.join(f.source, 'scripts/hooks/install-hooks.mjs'), '--host', 'client', '--source', f.source, ...args], { env: f.env, encoding: 'utf8' });
  return { status: r.status, out: r.stdout + r.stderr };
}
function pretendAccountHome(f, tailscaleFixture = null) {
  const preload = path.join(f.root, 'fixture-home.cjs');
  writeFileSync(preload, `
const os = require('node:os'), fs = require('node:fs'), child = require('node:child_process');
const fixture = ${JSON.stringify(tailscaleFixture)};
const exists = fs.existsSync, spawn = child.spawnSync;
const binary = '/usr/local/bin/tailscale';
os.userInfo = () => ({ homedir: process.env.HOME });
fs.existsSync = file => file === binary || exists(file);
// No listener answers here, whatever runs on this machine, and waiting for one takes no real time.
let waited = 0;
const now = Date.now;
Date.now = () => now() + waited;
Atomics.wait = (array, index, value, timeout) => { waited += timeout; return 'timed-out'; };
child.spawnSync = (file, ...args) => file === '/usr/bin/curl' ? { status: 7 } : file === 'tailscale' || file === binary
  ? fixture ? spawn(fixture, ...args) : { status: null }
  : spawn(file, ...args);
require('node:module').syncBuiltinESMExports();
`);
  f.env.NODE_OPTIONS = '--require=' + preload;
}
function rehash(f, relative, text) {
  writeFileSync(path.join(f.source, relative), text);
  const at = path.join(f.source, 'MANIFEST.json'), m = JSON.parse(readFileSync(at));
  m.files.find(row => row.path === relative).sha256 = createHash('sha256').update(text).digest('hex');
  writeFileSync(at, JSON.stringify(m));
}
function snapshot(at) {
  if (!existsSync(at)) return null;
  return readdirSync(at).sort().map(name => {
    const file = path.join(at, name), st = lstatSync(file);
    return [name, st.mode, st.isSymbolicLink() ? readlinkSync(file) : st.isDirectory() ? snapshot(file) : readFileSync(file).toString('base64')];
  });
}
for (const signal of ['pin', 'pin-and-link', 'link', 'dangling-link', 'indirect-link', 'nested-link']) test(`R1: client refuses owner ${signal} without changing HOME`, () => {
  const f = fixture(), hooks = path.join(f.home, '.claude/hooks'); mkdirSync(hooks, { recursive: true });
  writeFileSync(path.join(f.home, '.claude/settings.json'), JSON.stringify({ hooks: { PreToolUse: [{ matcher: 'Task', hooks: [{ type: 'command', command: 'node /old/model-pin-gate-hook.mjs' }] }] } }, null, 2) + '\n');
  if (signal === 'pin' || signal === 'pin-and-link') writeFileSync(path.join(hooks, 'golems-hooks-live.sha'), 'a'.repeat(40) + '\n');
  if (signal !== 'pin') {
    const live = path.join(f.home, 'Gits/golems/.worktrees/hooks-live/skills/golem-powers/tmp-block');
    if (signal !== 'dangling-link') mkdirSync(live, { recursive: true });
    const alias = path.join(f.root, 'alias');
    if (signal === 'indirect-link') symlinkSync(live, alias);
    if (signal === 'nested-link') mkdirSync(path.join(hooks, 'nested'));
    const at = path.join(hooks, signal === 'nested-link' ? 'nested/tmp-block' : 'tmp-block');
    symlinkSync(signal === 'indirect-link' ? alias : path.relative(path.dirname(at), live), at);
  }
  const before = snapshot(f.home);
  for (const args of [[], ['--apply'], ['--status']]) {
    const result = run(f, ...args);
    expect(snapshot(f.home)).toEqual(before);
    expect(result.status, result.out).not.toBe(0);
    expect(result.out).toContain('owner install');
    expect(result.out).not.toContain('client host');
  }
});
for (const name of ['MacBook-Pro']) test(`R1: client refuses owner hostname ${name} before writes`, () => {
  const f = fixture();
  writeFileSync(path.join(f.env.PATH, 'scutil'), `#!/bin/sh\nprintf '%s\\n' '${name}'\n`, { mode: 0o755 });
  for (const args of [[], ['--apply'], ['--status']]) {
    const result = run(f, ...args);
    expect(readdirSync(f.home)).toEqual([]);
    expect(result.status, result.out).not.toBe(0);
    expect(result.out).toContain('owner host');
    expect(result.out).not.toContain('client host');
  }
});
for (const hostname of ['Third-Party-Mac', 'Locals-MacBook-Pro']) test(`P5: ${hostname} is a release client`, () => {
  const f = fixture();
  writeFileSync(path.join(f.env.PATH, 'scutil'), `#!/bin/sh\nprintf '%s\\n' '${hostname}'\n`, { mode: 0o755 });
  expect(run(f, '--apply').status).toBe(0);
});
test('R1: a receipt manifest hash rejects a rewritten manifest before writes', () => {
  const f = fixture(), manifest = path.join(f.source, 'MANIFEST.json');
  mkdirSync(path.join(f.home, '.golems'));
  writeFileSync(path.join(f.home, '.golems/release.json'), JSON.stringify({ manifest_sha256: createHash('sha256').update(readFileSync(manifest)).digest('hex') }));
  // All file hashes still match; only the trusted manifest bytes changed.
  writeFileSync(manifest, readFileSync(manifest, 'utf8') + '\n');
  const before = snapshot(f.home), result = run(f, '--apply');
  expect(snapshot(f.home)).toEqual(before);
  expect(result.status, result.out).not.toBe(0);
  expect(result.out).toContain('manifest_sha256');
});
for (const hashed of [false, true]) test(`R1: release receipt ${hashed ? 'matching hash' : 'without hash'} permits installation`, () => {
  const f = fixture(); mkdirSync(path.join(f.home, '.golems'));
  writeFileSync(path.join(f.home, '.golems/release.json'), JSON.stringify(hashed ? { manifest_sha256: createHash('sha256').update(readFileSync(path.join(f.source, 'MANIFEST.json'))).digest('hex') } : { version: 'legacy' }));
  expect(run(f, '--apply').status).toBe(0);
});
test('P1 tarball installs on an unknown client without git, skips owner-only hooks, and reports drift zero without claiming trust', () => {
  const f = fixture(), installed = run(f, '--apply');
  expect(installed.out).toContain('private_gate: skipped (client host)');
  expect(installed.status, installed.out).toBe(0);
  expect(installed.out).toContain('public hook self-tests: PASS');
  expect(installed.out).toContain('owner-only');
  const skipped = installed.out.split('\n').filter(line => line.startsWith('skipped '));
  expect(skipped.length).toBeGreaterThan(0);
  expect(new Set(skipped).size).toBe(skipped.length);
  expect(existsSync(path.join(f.home, 'Gits'))).toBe(false);
  expect(existsSync(path.join(f.source, '.git'))).toBe(false);
  expect(readlinkSync(path.join(f.home, '.claude/hooks/tmp-block'))).toBe(path.join(f.source, 'skills/golem-powers/tmp-block'));
  const settings = readFileSync(path.join(f.home, '.claude/settings.json'), 'utf8');
  expect(settings).not.toContain('daemon-gate-precheck');
  const codex = readFileSync(path.join(f.home, '.codex/hooks.json'), 'utf8');
  expect(codex).toContain(f.source + '/scripts/hooks/codex-gate.sh');
  expect(codex).not.toContain('hooks-live');
  const status = run(f, '--status');
  expect(status.status).toBe(0);
  expect(status.out).toContain('drift=0');
  expect(status.out).toContain('trust=missing');
  expect(Bun.TOML.parse(readFileSync(path.join(f.home, '.codex/config.toml'), 'utf8')).shell_environment_policy.ignore_default_excludes).toBe(false);
  expect(status.out).toContain('codex env-scrub=ok');
});
test('client installer adds env-scrub to an existing policy and refuses an explicit override', () => {
  const f = fixture(), config = path.join(f.home, '.codex/config.toml');
  mkdirSync(path.dirname(config));
  const original = 'model = "synthetic"\n[shell_environment_policy]\ninherit = "core"\n';
  writeFileSync(config, original);
  const missing = run(f, '--status');
  expect(missing.status).toBe(1);
  expect(missing.out).toContain('codex env-scrub=missing');
  const installed = run(f, '--apply');
  expect(installed.status, installed.out).toBe(0);
  const parsed = Bun.TOML.parse(readFileSync(config, 'utf8'));
  const target = JSON.parse(readFileSync(path.join(f.source, 'standards/model-roles.json'))).roles['codex.implement'].model;
  expect(parsed).toEqual({ model: target, shell_environment_policy: { inherit: 'core', ignore_default_excludes: false } });
  const overridden = original + 'ignore_default_excludes = true\n';
  writeFileSync(config, overridden);
  const status = run(f, '--status');
  expect(status.status).toBe(1);
  expect(status.out).toContain('codex env-scrub=overridden');
  const before = snapshot(f.home);
  const refused = run(f, '--apply');
  expect(refused.status).toBe(1);
  expect(refused.out).toContain('shell_environment_policy.ignore_default_excludes = true');
  expect(snapshot(f.home)).toEqual(before);
});

test('M1 release installer status identifies both absent Firecrawl services and restored stdio', () => {
  const f = fixture();
  writeFileSync(path.join(f.env.PATH, 'scutil'), '#!/bin/sh\nprintf "%s\\n" Locals-MacBook-Pro\n', { mode: 0o755 });
  const config = path.join(f.home, '.codex/config.toml');
  mkdirSync(path.dirname(config));
  const stdio = '[mcp_servers.firecrawl-local]\ncommand = "firecrawl-local"\nargs = ["mcp", "--public-only"]\n';
  writeFileSync(config, stdio);
  const status = run(f, '--status');
  expect(status.status).toBe(1);
  expect(status.out).toContain('codex firecrawl=stdio');
  expect(status.out).toContain('firecrawl-serve drift:');
  expect(status.out).toContain('firecrawl-mcp drift:');
  const applied = run(f, '--apply');
  expect(applied.status, applied.out).toBe(0);
  expect(readFileSync(config, 'utf8')).toBe('[mcp_servers.firecrawl]\nurl = "http://127.0.0.1:3913/mcp"\n'
    + '\n[shell_environment_policy]\nignore_default_excludes = false\n');
  expect(run(f, '--status').out).toContain('codex firecrawl=ok');
});

test('M1 installs hooks and env-scrub when Cargo fails, leaving Firecrawl stdio in place', () => {
  const f = fixture(), config = path.join(f.home, '.codex/config.toml');
  writeFileSync(path.join(f.env.PATH, 'scutil'), '#!/bin/sh\nprintf "%s\\n" Locals-MacBook-Pro\n', { mode: 0o755 });
  mkdirSync(path.dirname(config));
  const legacy = '[mcp_servers.firecrawl]\ncommand = "/synthetic/.cargo/bin/firecrawl-local"\nargs = ["mcp", "--public-only"]\n';
  writeFileSync(config, legacy);
  // Treat only this scratch home as the account home. Cargo exits before launchd.
  pretendAccountHome(f);
  const cargo = path.join(f.home, '.cargo/bin/cargo');
  mkdirSync(path.dirname(cargo), { recursive: true });
  writeFileSync(cargo, '#!/bin/sh\nexit 1\n', { mode: 0o755 });
  const applied = run(f, '--apply');
  expect(applied.out).toContain('firecrawl drift: Firecrawl: cargo install firecrawl-local@0.1.0 failed (1); Codex config migration skipped');
  // The hooks stay installed; 78 says that no Firecrawl listener answers.
  expect(applied.status, applied.out).toBe(78);
  expect(applied.out).toContain('Hooks installed, but Firecrawl is down');
  expect(readFileSync(config, 'utf8')).toBe(legacy + '\n[shell_environment_policy]\nignore_default_excludes = false\n');
  expect(existsSync(path.join(f.home, '.claude/hooks/golems-hooks-release.json'))).toBe(true);
  expect(existsSync(path.join(f.home, '.codex/hooks.json'))).toBe(true);
  const status = run(f, '--status');
  expect(status.status).toBe(1);
  expect(status.out).toContain('codex firecrawl=stdio');
  expect(status.out).toContain('settings-drift=1');
});

test('M1 installs hooks and env-scrub despite a conflicting Firecrawl Serve mapping', () => {
  const f = fixture(), config = path.join(f.home, '.codex/config.toml');
  writeFileSync(path.join(f.env.PATH, 'scutil'), '#!/bin/sh\nprintf "%s\\n" Locals-MacBook-Pro\n', { mode: 0o755 });
  mkdirSync(path.dirname(config));
  const legacy = '[mcp_servers.firecrawl]\ncommand = "firecrawl-local"\nargs = ["mcp", "--public-only"]\n';
  writeFileSync(config, legacy);
  const tailFixture = path.join(f.root, 'tailscale-stub');
  pretendAccountHome(f, tailFixture);
  const mutation = path.join(f.root, 'serve-mutated');
  writeFileSync(tailFixture, `#!/bin/sh
case "$*" in
  "status --json") printf '%s\\n' '{"Self":{"DNSName":"m1.example.invalid."}}';;
  "serve status --json") printf '%s\\n' '{"TCP":{"3913":{"HTTPS":true}},"Web":{"m1.example.invalid:3913":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:8000"}}}}}';;
  *) : > "${mutation}"; exit 1;;
esac
`, { mode: 0o755 });
  const installed = run(f, '--apply');
  expect(installed.status, installed.out).toBe(78);
  expect(installed.out).toContain('Hooks installed, but Firecrawl is down');
  expect(installed.out).toContain('firecrawl-tailnet drift: port 3913 already has a different Serve mapping');
  expect(readFileSync(config, 'utf8')).toBe(legacy + '\n[shell_environment_policy]\nignore_default_excludes = false\n');
  expect(existsSync(path.join(f.home, '.claude/hooks/golems-hooks-release.json'))).toBe(true);
  expect(existsSync(path.join(f.home, '.codex/hooks.json'))).toBe(true);
  expect(existsSync(path.join(f.home, '.golems/firecrawl'))).toBe(false);
  expect(existsSync(path.join(f.home, 'Library/LaunchAgents'))).toBe(false);
  const status = run(f, '--status');
  expect(status.status).toBe(1);
  expect(status.out).toContain('firecrawl-tailnet drift: port 3913 already has a different Serve mapping');
  expect(status.out).toContain('codex firecrawl=stdio');
  expect(existsSync(mutation)).toBe(false);
});
test('client Codex hooks name the current link in place; status says which approvals Codex skips', async () => {
  const f = fixture(), at = path.join(f.home, '.codex/hooks.json'), config = path.join(f.home, '.codex/config.toml');
  expect(run(f, '--apply').status).toBe(0);  // an earlier install named the release folder
  const settings = readFileSync(path.join(f.home, '.claude/settings.json'), 'utf8'), before = JSON.parse(readFileSync(at, 'utf8')).hooks;
  const link = path.join(f.home, '.golems/current');
  mkdirSync(path.dirname(link)); symlinkSync(path.relative(path.dirname(link), f.source), link);
  const viaLink = (...args) => {
    const r = spawnSync('node', [path.join(f.source, 'scripts/hooks/install-hooks.mjs'), '--host', 'client', '--source', link, ...args], { env: f.env, encoding: 'utf8' });
    return { status: r.status, out: r.stdout + r.stderr };
  };
  expect(viaLink('--apply').status).toBe(0);
  const text = readFileSync(at, 'utf8'), after = JSON.parse(text).hooks;
  expect(text).not.toContain(f.source);
  for (const event of Object.keys(before)) {
    expect(after[event].map(g => g.hooks[0].command)).toEqual(before[event].map(g => g.hooks[0].command.replaceAll(f.source, link)));
  }
  expect(readFileSync(path.join(f.home, '.claude/settings.json'), 'utf8')).toBe(settings);  // Claude hooks unchanged
  expect(readlinkSync(path.join(f.home, '.claude/hooks/tmp-block'))).toBe(path.join(f.source, 'skills/golem-powers/tmp-block'));
  expect(viaLink('--apply').status).toBe(0);
  expect(readFileSync(at, 'utf8')).toBe(text);  // a second install changes nothing
  const { codexHookHash } = await import(path.join(f.source, 'scripts/hooks/codex-hooks-install.mjs'));
  const snake = event => event.replace(/[A-Z]/g, (c, i) => (i ? '_' : '') + c.toLowerCase());
  const approve = hooks => Object.entries(hooks).flatMap(([event, groups]) => groups.map((g, i) =>
    `[hooks.state.${JSON.stringify(`${at}:${snake(event)}:${i}:0`)}]\ntrusted_hash = ${JSON.stringify(codexHookHash(event, g.matcher, g.hooks[0]))}\n`)).join('\n');
  const installed = readFileSync(config, 'utf8');
  writeFileSync(config, installed + approve(before));  // approvals given for the release-folder commands
  let status = viaLink('--status');
  expect(status.status).not.toBe(0);
  expect(status.out).toContain('trust=outdated');
  const names = Object.values(after).flat().map(g => /' '([\w-]+)' /.exec(g.hooks[0].command)[1]);
  expect(status.out).toContain(`codex trust outdated: Codex skips ${names.join(', ')} until they are approved again in /hooks`);
  writeFileSync(config, installed + approve(after));
  status = viaLink('--status');
  expect(status.status, status.out).toBe(0);
  expect(status.out).toContain('trust=present-unverified');
  expect(status.out).not.toContain('outdated');
  // One approval missing and another outdated: the word stays missing, the skipped hook is still drift.
  const pre = hooks => ({ ...after, PreToolUse: hooks });
  const mixed = approve(pre([after.PreToolUse[0], before.PreToolUse[1], ...after.PreToolUse.slice(2)]))
    .split('\n[hooks.state.').filter((_, i) => i !== 0).map(r => '[hooks.state.' + r).join('\n');
  writeFileSync(config, installed + approve({ PreToolUse: [] }) + mixed);
  status = viaLink('--status');
  expect(status.out).toContain('trust=missing');
  expect(status.out).toContain(`codex trust outdated: Codex skips ${/' '([\w-]+)' /.exec(after.PreToolUse[1].hooks[0].command)[1]} until`);
  expect(status.status, status.out).not.toBe(0);
  // Missing alone stays report-only on a client, as before.
  writeFileSync(config, installed + approve(after).split('\n[hooks.state.').slice(1).map(r => '[hooks.state.' + r).join('\n'));
  status = viaLink('--status');
  expect([status.status, status.out.includes('trust=missing')]).toEqual([0, true]);
  // A link that points at another release is not the one verified: commands keep the release folder.
  const other = path.join(f.root, 'other'); mkdirSync(other); rmSync(link); symlinkSync(other, link);
  expect(run(f, '--apply').status).toBe(0);
  expect(readFileSync(at, 'utf8')).toContain(f.source + '/scripts/hooks/codex-gate.sh');
});
test('a dangling current link with a valid release source installs with the release folder', () => {
  const f = fixture(), link = path.join(f.home, '.golems/current');
  mkdirSync(path.dirname(link)); symlinkSync(path.join(f.root, 'gone'), link);
  const result = run(f, '--apply');
  expect(result.status, result.out).toBe(0);
  expect(readFileSync(path.join(f.home, '.codex/hooks.json'), 'utf8')).toContain(f.source + '/scripts/hooks/codex-gate.sh');
});
test('R1: client Claude and Codex shell fallbacks give release repair instructions', () => {
  const f = fixture(), python = path.join(f.root, 'pinned-python');
  symlinkSync(command('sh', ['-c', 'command -v python3']), python);
  expect(run(f, '--apply', '--python', python).status).toBe(0);
  const settings = JSON.parse(readFileSync(path.join(f.home, '.claude/settings.json')));
  const claude = settings.hooks.PreToolUse.flatMap(g => g.hooks).find(h => h.command.includes('human-confirm-pretooluse')).command;
  const codex = JSON.parse(readFileSync(path.join(f.home, '.codex/hooks.json'))).hooks.PreToolUse[0].hooks[0].command;
  rmSync(python);
  for (const hook of [claude, codex]) {
    const result = spawnSync('/bin/sh', ['-c', hook], { env: f.env, input: '{}', encoding: 'utf8' });
    expect(result.status).toBe(2);
    const output = result.stdout + result.stderr;
    expect(output).toContain(hook === codex
      ? "Blocked: a golems safety check could not start. Ask the lead to reinstall the hooks."
      : "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks.");
    expect(output).not.toContain('~/Gits');
  }
});
test('client launcher missing-hook denial gives the release repair hint', () => {
  const f = fixture(); expect(run(f, '--apply').status).toBe(0);
  const hook = JSON.parse(readFileSync(path.join(f.home, '.claude/settings.json'))).hooks.PreToolUse.flatMap(g => g.hooks).find(h => h.command.includes('human-confirm-pretooluse')).command;
  rmSync(path.join(f.source, 'skills/golem-powers/human-confirm-gate/hooks/human-confirm-pretooluse.py'));
  rmSync(path.join(f.home, '.claude/hooks/golems-hooks-release.json'));
  const r = spawnSync('/bin/sh', ['-c', hook], { env: f.env, input: '{}', encoding: 'utf8' });
  expect(r.status).toBe(2);
  expect(JSON.parse(r.stdout).reason).toBe("Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks.");
  expect(r.stdout).not.toContain('~/Gits');
});
test('client worker PermissionRequest hook denies a delegated worker and fails open (exit 0, silent) when its launcher or file is gone', () => {
  const f = fixture(); expect(run(f, '--apply').status).toBe(0);
  const hook = JSON.parse(readFileSync(path.join(f.home, '.claude/settings.json'))).hooks.PermissionRequest.flatMap(g => g.hooks).find(h => h.command.includes('claude-worker-permission.py')).command;
  const env = { ...f.env, T3CODE_THREAD_ID: 'thread:delegated-task:fixture', GOLEMS_T3_STATE_DB: path.join(f.root, 'absent.sqlite') };
  const request = () => spawnSync('/bin/sh', ['-c', hook], { env, input: JSON.stringify({ hook_event_name: 'PermissionRequest', tool_name: 'Bash', tool_input: { command: 'x' } }), encoding: 'utf8' });
  const denied = request();
  expect(denied.status).toBe(0);
  expect(JSON.parse(denied.stdout).hookSpecificOutput.decision.behavior).toBe('deny');
  const lead = spawnSync('/bin/sh', ['-c', hook], { env: { ...env, T3CODE_THREAD_ID: 'lead-not-in-db' }, input: '{}', encoding: 'utf8' });
  expect([lead.status, lead.stdout]).toEqual([0, '']);
  rmSync(path.join(f.home, '.claude/hooks/golems-fail-open.py'));
  const lost = request();
  expect([lost.status, lost.stdout]).toEqual([0, '']);
});
test('installed Claude and Codex human-confirm deny a no-token lease and allow an ordinary command', () => {
  const f = fixture(); expect(run(f, '--apply').status).toBe(0);
  const claude = JSON.parse(readFileSync(path.join(f.home, '.claude/settings.json'))).hooks.PreToolUse.flatMap(g => g.hooks).find(h => h.command.includes('human-confirm-pretooluse')).command;
  const codex = JSON.parse(readFileSync(path.join(f.home, '.codex/hooks.json'))).hooks.PreToolUse.flatMap(g => g.hooks).find(h => h.command.includes('human-confirm')).command;
  for (const hook of [claude, codex]) for (const denied of [false, true]) {
    const payload = { tool_name: 'Bash', cwd: f.home, session_id: 'fixture', tool_input: { command: denied ? `git push --force-with-lease=refs/heads/topic:${'a'.repeat(40)} origin HEAD:refs/heads/topic` : 'pwd' } };
    const r = spawnSync('/bin/sh', ['-c', hook], { env: f.env, input: JSON.stringify(payload), encoding: 'utf8' });
    expect(r.stderr).toBe('');
    expect(r.status).toBe(denied && hook === claude ? 2 : 0);
    expect(JSON.parse(r.stdout).hookSpecificOutput?.permissionDecision).toBe(denied ? 'deny' : undefined);
  }
});
test('dry-run writes nothing; re-applying preserves configuration bytes and creates no backups', () => {
  const f = fixture(); expect(run(f).status).toBe(0); expect(readdirSync(f.home)).toEqual([]);
  expect(run(f, '--apply').status).toBe(0);
  const paths = ['.claude/settings.json', '.codex/hooks.json'];
  const before = paths.map(p => readFileSync(path.join(f.home, p)));
  expect(run(f, '--apply').status).toBe(0);
  paths.forEach((p, i) => expect(readFileSync(path.join(f.home, p))).toEqual(before[i]));
  expect(readdirSync(path.join(f.home, '.claude')).filter(n => n.includes('bak'))).toEqual([]);
  expect(run(f, '--status').status).toBe(0);
});
test('tampered bytes and symlinked source files refuse before configuration writes', () => {
  let previous;
  for (const link of [false, true]) {
    const f = fixture(), at = path.join(f.source, 'scripts/hooks/codex-policy-hook.py');
    if (previous) {
      expect(f.release.tarball).toBe(previous.release.tarball);
      expect(f.source).not.toBe(previous.source);
      expect(readFileSync(at)).toEqual(previous.bytes);
    }
    previous = { ...f, bytes: readFileSync(at) };
    if (link) { rmSync(at); symlinkSync('/etc/passwd', at); } else writeFileSync(at, '# tampered');
    const result = run(f, '--apply'); expect(result.status).not.toBe(0); expect(result.out).toContain('release integrity');
    expect(readdirSync(f.home)).toEqual([]);
  }
});
test('a manifest-matching broken policy fails public self-tests before writes', () => {
  const f = fixture(); rehash(f, 'scripts/hooks/codex-policy-hook.py', "print('{}')\n");
  const result = run(f, '--apply'); expect(result.status).not.toBe(0); expect(result.out).toContain('public hook self-tests');
  expect(readdirSync(f.home)).toEqual([]);
});
test('status catches registration and release-content drift; checkout-only options cannot enter the source path', () => {
  const f = fixture(); expect(run(f, '--apply').status).toBe(0);
  const at = path.join(f.home, '.claude/settings.json'), value = JSON.parse(readFileSync(at));
  value.hooks.PreToolUse[0].hooks[0].timeout = 100;
  writeFileSync(at, JSON.stringify(value, null, 2) + '\n');
  expect(run(f, '--status').status).not.toBe(0);
  expect(run(f, '--update', '--apply').status).not.toBe(0);
  expect(run(f, '--restore-live', '--apply').status).not.toBe(0);
  writeFileSync(path.join(f.source, 'skills/golem-powers/_shared/shell_parse.py'), '# tampered');
  expect(run(f, '--status').out).toContain('release integrity');
});
test('release links and registered commands handle spaces and quotes in the source path', () => {
  const f = fixture(), renamed = path.join(f.root, "release with 'quote'");
  renameSync(f.source, renamed); f.source = renamed;
  const installed = run(f, '--apply'); expect(installed.status, installed.out).toBe(0);
  expect(run(f, '--status').status).toBe(0);
});
test('release retires only the listed local hook in a mixed group', () => {
  const f = fixture(), dir = path.join(f.home, '.claude/hooks'), settings = path.join(f.home, '.claude/settings.json');
  mkdirSync(dir, { recursive: true });
  const name = 'cmux_session_start.py', file = path.join(dir, name);
  writeFileSync(file, 'keep');
  const keep = ['python3 /foreign.py', `echo ${file}`, `python3 /other/${name}`].map(command => ({ type: 'command', command }));
  const group = { matcher: 'startup', hooks: [...keep, { type: 'command', command: `python3 ${file}` }] };
  writeFileSync(settings, JSON.stringify({ hooks: { SessionStart: [group] } }, null, 2) + '\n');
  const before = snapshot(f.home);
  expect(run(f).out).toContain(`would remove retired registration: ${name}`);
  expect(run(f, '--status').out).toContain(`retired-registered: ${name}`);
  expect(snapshot(f.home)).toEqual(before);
  const applied = run(f, '--apply');
  expect(applied.status, applied.out).toBe(0);
  expect(applied.out).toContain(`removing retired registration: ${name}`);
  expect(JSON.parse(readFileSync(settings)).hooks.SessionStart).toContainEqual({ ...group, hooks: keep });
  expect(readFileSync(file, 'utf8')).toBe('keep');
});
test('release refuses malformed retired hooks before writing', () => {
  const f = fixture();
  rehash(f, 'standards/retired-layers.json', JSON.stringify({ layers: [{ hooks: null }] }));
  const result = run(f, '--apply');
  expect(result.status).not.toBe(0);
  expect(result.out).toContain('retired-layers.json');
  expect(readdirSync(f.home)).toEqual([]);
});
test('client migration removes skipped golems registrations while preserving externally owned hooks', () => {
  const f = fixture(), at = path.join(f.home, '.claude/settings.json');
  mkdirSync(path.dirname(at));
  const external = { command: 'python3 /foreign/brainlayer-session-start.py', type: 'command' };
  writeFileSync(at, JSON.stringify({ hooks: { PreToolUse: [{ matcher: 'Task', hooks: [{ type: 'command', command: 'node /old/model-pin-gate-hook.mjs' }] }], SessionStart: [{ hooks: [external] }] } }, null, 2) + '\n');
  const installed = run(f, '--apply'); expect(installed.status, installed.out).toBe(0);
  const settings = JSON.parse(readFileSync(at));
  expect(JSON.stringify(settings)).not.toContain('model-pin-gate-hook');
  expect(settings.hooks.SessionStart[0].hooks).toEqual([external]);
  expect(run(f, '--status').status).toBe(0);
});

function formerOwner(f) {
  const hooks = path.join(f.home, '.claude/hooks'); mkdirSync(hooks, { recursive: true });
  writeFileSync(path.join(f.env.PATH, 'scutil'), "#!/bin/sh\nprintf '%s\\n' 'Locals-MacBook-Pro'\n", { mode: 0o755 });
  writeFileSync(path.join(hooks, 'golems-hooks-live.sha'), 'a'.repeat(40) + '\n');
  for (const name of ['tmp-block', 'model-pin-gate', 'nested/old']) {
    const at = path.join(hooks, name); mkdirSync(path.dirname(at), { recursive: true });
    symlinkSync(path.relative(path.dirname(at), path.join(f.home, 'Gits/golems/.worktrees/hooks-live', name)), at);
  }
  symlinkSync('/foreign/external.py', path.join(hooks, 'external.py'));
  writeFileSync(path.join(f.home, '.claude/settings.json'), JSON.stringify({ hooks: { PreToolUse: [{ matcher: 'Task', hooks: [{ type: 'command', command: 'node /old/model-pin-gate-hook.mjs' }] }] } }, null, 2) + '\n');
  mkdirSync(path.join(f.home, '.codex'));
  writeFileSync(path.join(f.home, '.codex/hooks.json'), '{"hooks":{}}\n');
  return hooks;
}
test('P5: explicit former-owner migration archives pin/links, installs both clients, and denies no-token leases', () => {
  const f = fixture(), hooks = formerOwner(f);
  const oldPin = readFileSync(path.join(hooks, 'golems-hooks-live.sha'));
  const result = run(f, '--migrate-owner-install', '--apply'); expect(result.status, result.out).toBe(0);
  expect(existsSync(path.join(hooks, 'golems-hooks-live.sha'))).toBe(false);
  expect(existsSync(path.join(hooks, 'model-pin-gate'))).toBe(false);
  expect(readlinkSync(path.join(hooks, 'tmp-block'))).toBe(path.join(f.source, 'skills/golem-powers/tmp-block'));
  expect(readlinkSync(path.join(hooks, 'external.py'))).toBe('/foreign/external.py');
  const archive = path.join(f.home, '.golems/archive', readdirSync(path.join(f.home, '.golems/archive'))[0]);
  const receipt = JSON.parse(readFileSync(path.join(archive, 'receipt.json')));
  expect(receipt.source).toBe(f.source); expect(receipt.commit).toBe(f.release.commit);
  expect(receipt.archived.sort()).toEqual(['golems-hooks-live.sha', 'model-pin-gate', 'nested/old', 'tmp-block']);
  expect(readFileSync(path.join(archive, 'hooks/golems-hooks-live.sha'))).toEqual(oldPin);
  expect(readlinkSync(path.join(archive, 'hooks/nested/old'))).toContain('hooks-live');
  const status = run(f, '--status');
  expect(status.status, status.out).toBe(1);
  expect(status.out).toMatch(/release=.* drift=4\nsettings-drift=0/);
  expect(status.out).toContain('codex firecrawl=ok');
  expect(status.out).toContain('firecrawl-serve drift: launch agent missing or changed');
  expect(status.out).toContain('firecrawl-mcp drift: launch agent missing or changed');
  expect(status.out).toContain('firecrawl-watch drift: launch agent missing or changed');
  expect(status.out).toContain('firecrawl-tailnet drift: synthetic home');
  for (const client of ['.claude/settings.json', '.codex/hooks.json']) {
    const groups = JSON.parse(readFileSync(path.join(f.home, client))).hooks.PreToolUse;
    const hook = groups.flatMap(g => g.hooks).find(h => h.command.includes('human-confirm')).command;
    const payload = { tool_name: 'Bash', cwd: f.home, session_id: 'P5', tool_input: { command: `git push --force-with-lease=refs/heads/topic:${'a'.repeat(40)} origin HEAD:refs/heads/topic` } };
    const r = spawnSync('/bin/sh', ['-c', hook], { env: f.env, input: JSON.stringify(payload), encoding: 'utf8' });
    expect(r.status).toBe(client.startsWith('.claude') ? 2 : 0);
    expect(JSON.parse(r.stdout).hookSpecificOutput.permissionDecision).toBe('deny');
  }
});
for (const mode of ['without-flag', 'dry-run', 'mbp']) test(`P5: ${mode} preserves former-owner HOME`, () => {
  const f = fixture(); formerOwner(f);
  if (mode === 'mbp') writeFileSync(path.join(f.env.PATH, 'scutil'), "#!/bin/sh\nprintf '%s\\n' 'MacBook-Pro'\n", { mode: 0o755 });
  const before = snapshot(f.home), args = mode === 'without-flag' ? ['--apply'] : ['--migrate-owner-install', ...(mode === 'dry-run' ? [] : ['--apply'])];
  const r = run(f, ...args); expect(snapshot(f.home)).toEqual(before);
  expect(r.status, r.out).toBe(mode === 'dry-run' ? 0 : 1);
});
for (const destination of ['settings.json', 'hooks.json']) test(`P5: failure replacing ${destination} rolls back pin, links, both configurations and backups`, () => {
  const f = fixture(); formerOwner(f);
  const inject = path.join(f.root, 'fault.mjs');
  writeFileSync(inject, `import fs from 'node:fs'; import { syncBuiltinESMExports } from 'node:module'; const rename = fs.renameSync; let fired = false; fs.renameSync = (a, b) => { if (!fired && b.endsWith('/${destination}')) { fired = true; throw new Error('P5 injected install failure'); } return rename(a, b); }; syncBuiltinESMExports();`);
  f.env.NODE_OPTIONS = `--import=${inject}`;
  const before = snapshot(f.home), r = run(f, '--migrate-owner-install', '--apply');
  expect(r.status, r.out).not.toBe(0); expect(r.out).toContain('P5 injected install failure');
  expect(snapshot(f.home)).toEqual(before);
});

for (const script of [null, '#!/bin/sh\nexit 1\n', '#!/bin/sh\nexit 0\n']) test('P5: migration refuses unavailable machine identity without writes', () => {
  const f = fixture(); formerOwner(f); const at = path.join(f.env.PATH, 'scutil');
  if (script) writeFileSync(at, script, { mode: 0o755 }); else rmSync(at);
  const before = snapshot(f.home), r = run(f, '--migrate-owner-install', '--apply');
  expect(r.status, r.out).not.toBe(0); expect(r.out).toContain('machine identity unavailable'); expect(snapshot(f.home)).toEqual(before);
});
for (const name of ['golems-fail-open.py', 'golems-hooks-release.json']) test(`P5: migration refuses foreign writable alias ${name}`, () => {
  const f = fixture(), hooks = formerOwner(f), foreign = path.join(f.root, 'foreign');
  writeFileSync(foreign, 'foreign bytes'); symlinkSync(foreign, path.join(hooks, name));
  const before = snapshot(f.home), r = run(f, '--migrate-owner-install', '--apply');
  expect(r.status, r.out).not.toBe(0); expect(r.out).toContain('non-regular file');
  expect(snapshot(f.home)).toEqual(before); expect(readFileSync(foreign, 'utf8')).toBe('foreign bytes');
});

test('legacy release without boundary files applies loudly and status reports drift', () => {
  const f = fixture();
  const missing = ['scripts/ci/boundary-clones.mjs', 'scripts/ci/boundary-prepush.mjs', 'scripts/ci/identity-precommit.mjs', 'scripts/publish-boundary-policy.yaml', '.publish-boundary-allow'];
  const at = path.join(f.source, 'MANIFEST.json'), manifest = JSON.parse(readFileSync(at));
  for (const file of missing) rmSync(path.join(f.source, file));
  manifest.files = manifest.files.filter(row => !missing.includes(row.path));
  writeFileSync(at, JSON.stringify(manifest));
  const applied = run(f, '--apply');
  expect(applied.status, applied.out).toBe(0);
  expect(applied.out).toContain('boundary-prepush sync SKIPPED: release lacks boundary files');
  const status = run(f, '--status');
  expect(status.status).toBe(1);
  expect(status.out).toContain('boundary-prepush drift: release lacks boundary files');
  expect(status.out).not.toContain('ERR_MODULE_NOT_FOUND');
});

test('release declaring boundary files still refuses a missing file', () => {
  const f = fixture();
  rmSync(path.join(f.source, 'scripts/ci/boundary-clones.mjs'));
  for (const flag of ['--apply', '--status']) {
    const result = run(f, flag);
    expect(result.status).not.toBe(0);
    expect(result.out).toContain('release integrity: mismatch scripts/ci/boundary-clones.mjs');
  }
});
