import { nodePath } from './lib/node-home.mjs';
import { test, expect } from 'bun:test';
import { mkdtempSync, mkdirSync, writeFileSync, copyFileSync, readFileSync, rmSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { spawnSync } from 'node:child_process';

// hooks-live HEAD c0ffee1… at 1795910399 is 2026-11-28 23:59:59Z. liveTarget() formats that
// the same way live-rows.sh does: UTC date, a dot, the 7-char sha.
const TARGET = '2026.11.28-c0ffee1';
const BEHIND = '2026.12.16-03d8055';
const RERUN = 'scripts/ratchet/post-merge-live.sh --merged-pr 42 --lease-pr 7';

function realPython() {
  const found = spawnSync('python3', ['-c', 'import sys; print(sys.executable)'], { encoding: 'utf8' });
  if (found.status !== 0 || !found.stdout.trim()) throw new Error('python3 unavailable for the release.json fixture');
  return found.stdout.trim();
}

// Synthetic HOME plus the same faked gh/git the other post-merge tests use. python3 is faked only
// so sync-m1.py is never the real script; --installed-release is handed to the real interpreter
// and the copied installed-skills.py, which reads HOME/.golems/release.json.
function sandbox(prefix) {
  mkdirSync(resolve('docs.local/l3-tests'), { recursive: true });
  const dir = mkdtempSync(resolve('docs.local/l3-tests/' + prefix));
  const home = join(dir, 'home');
  mkdirSync(join(dir, 'scripts/ratchet'), { recursive: true });
  mkdirSync(join(dir, 'bin'), { recursive: true });
  mkdirSync(join(home, '.golems'), { recursive: true });
  copyFileSync(resolve('scripts/ratchet/post-merge-live.mjs'), join(dir, 'scripts/ratchet/post-merge-live.mjs'));
  copyFileSync(resolve('scripts/ratchet/installed-skills.py'), join(dir, 'scripts/ratchet/installed-skills.py'));
  const fake = `#!/usr/bin/env node
const fs = require('fs'), a = process.argv.slice(2), e = process.env;
const name = require('path').basename(process.argv[1]);
fs.appendFileSync(e.CALL_LOG, name + ' ' + a.join(' ') + '\\n');
if (name === 'bash') {
  if (a[0].endsWith('install-hooks.sh') && a.includes('--status')) { console.log('codex wiring=ok trust=ok'); process.exit(0); }
  if (a[0].endsWith('install-hooks.sh')) process.exit(0);
  if (a[0].endsWith('live-rows.sh')) process.exit(0);
  process.exit(8);
}
if (name === 'python3' && a.includes('--installed-release')) {
  const r = require('child_process').spawnSync(e.REAL_PYTHON, a, { encoding: 'utf8', env: process.env });
  process.stdout.write(r.stdout || '');
  process.stderr.write(r.stderr || '');
  process.exit(r.status === 0 ? 0 : 1);
}
if (name === 'python3') {
  if (a[1] && a[1].endsWith('sync-m1.py') && a[2] === '--check-authorization' && e.M1_AUTH === 'valid') process.exit(0);
  process.exit(1);
}
if (name === 'gh' && a[0] === 'pr') console.log(JSON.stringify([{number:7,headRefName:'lease',headRefOid:'abc'}]));
else if (name === 'gh' && a[0] === 'api' && a[1] === 'repos/EtanHey/golems/pulls/42') console.log(JSON.stringify({body:''}));
else if (name === 'gh' && a[0] === 'api') console.log(JSON.stringify([[{user:{login:'EtanHey'},body:'<!-- ratchet-table: golems-ratchet-live -->',html_url:'https://example.invalid/comment'}]]));
else if (name === 'gh' && a[0] === 'release') {
  console.log(JSON.stringify({ isDraft: false, assets: ['golems-' + a[2].slice(1) + '.tar.gz', 'MANIFEST.json', 'SHA256SUMS'].map(n => ({ name: n, state: 'uploaded' })) }));
}
else if (a[0] === 'worktree') process.stdout.write('worktree /lease\\0HEAD abc\\0branch refs/heads/lease\\0\\0');
else if (a.includes('--git-common-dir')) console.log('.git');
else if (a[2] === 'rev-parse' && String(a[1]).endsWith('/.worktrees/hooks-live')) console.log('c0ffee1' + '0'.repeat(33));
else if (a[2] === 'show' && a.includes('--format=%ct')) console.log('1795910399');
else if (a[2] === 'rev-parse') console.log('abc');
else if (a[2] === 'status') { /* clean lease */ }
else process.exit(9);
`;
  for (const name of ['bash', 'gh', 'git', 'python3']) writeFileSync(join(dir, 'bin', name), fake, { mode: 0o755 });
  writeFileSync(join(dir, 'scripts/ratchet/live-freshness.mjs'),
    `export function batchDeclaration() { return null; } if (process.argv[1].endsWith('/live-freshness.mjs')) console.log('freshness PASS');`);
  writeFileSync(join(dir, 'scripts/ratchet/prune-runs.mjs'),
    `console.log('Apply: 0/0 entries');`);
  const log = join(dir, 'calls');
  const releasePath = join(home, '.golems', 'release.json');
  const run = (auth, args) => {
    writeFileSync(log, '');
    return spawnSync('node', [join(dir, 'scripts/ratchet/post-merge-live.mjs'), '--merged-pr', '42', '--lease-pr', '7', ...args], {
      encoding: 'utf8',
      env: {
        PATH: join(dir, 'bin') + ':' + nodePath,
        HOME: home,
        CALL_LOG: log,
        REAL_PYTHON: realPython(),
        M1_AUTH: auth,
        RELEASE: 'ready',
      },
    });
  };
  return {
    dir,
    releasePath,
    run: (auth = 'valid', args = []) => {
      const r = run(auth, args);
      return { ...r, calls: readFileSync(log, 'utf8') };
    },
  };
}

for (const [scenario, auth, args, suffix] of [
  ['without M1 authorization', 'denied', [], ''],
  ['with --no-sync-m1', 'valid', ['--no-sync-m1', 'm1 offline'], ' --no-sync-m1'],
]) {
  test(`post-merge runs read-only rows ${scenario} when the M4 release differs from the target`, () => {
    const { dir, releasePath, run } = sandbox('m4-read-only-');
    try {
      writeFileSync(releasePath, JSON.stringify({ version: BEHIND }) + '\n');
      const r = run(auth, args);
      expect(r.status).toBe(0);
      expect(r.calls).toContain(`live-rows.sh --merged-pr 42 --lease-pr 7 --lease-repo /lease${suffix}\n`);
      expect(r.calls).not.toContain('--installed-release');
      expect(r.calls).not.toContain('gh release view');
    } finally { rmSync(dir, { recursive: true, force: true }); }
  });
}

function stoppedBeforeSync(r, line) {
  expect(r.status).toBe(1);
  expect(r.stderr.trim().split('\n')).toEqual([line]);
  expect(r.calls).toContain('install-hooks.sh --host mbp --update --apply');
  expect(r.calls).toContain('sync-m1.py --check-authorization');
  expect(r.calls).toContain('--installed-release');
  expect(r.calls).not.toContain('gh release view');
  expect(r.calls).not.toContain('live-rows.sh');
}

test('post-merge stops before the M1 sync when the M4 release.json lags the receipt target', () => {
  const { dir, releasePath, run } = sandbox('m4-behind-');
  try {
    writeFileSync(releasePath, JSON.stringify({ version: BEHIND }) + '\n');
    const r = run();
    stoppedBeforeSync(r, `post-merge-live: M4 release.json is ${BEHIND}, receipt target is ${TARGET}. Install ${TARGET} on the M4, then rerun: ${RERUN}`);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('post-merge proceeds when the M4 release.json matches the receipt target', () => {
  const { dir, releasePath, run } = sandbox('m4-equal-');
  try {
    writeFileSync(releasePath, JSON.stringify({ version: TARGET }) + '\n');
    const r = run();
    const calls = r.calls.trim().split('\n');
    const at = text => calls.findIndex(line => line.includes(text));
    expect(r.status).toBe(0);
    expect(r.stderr).not.toContain('M4 release.json');
    expect(at('sync-m1.py --check-authorization')).toBeGreaterThan(at('install-hooks.sh --host mbp --status'));
    expect(at('--installed-release')).toBeGreaterThan(at('sync-m1.py --check-authorization'));
    expect(at('gh release view v' + TARGET)).toBeGreaterThan(at('--installed-release'));
    expect(at('live-rows.sh')).toBeGreaterThan(at('gh release view v' + TARGET));
    expect(calls[at('live-rows.sh')].split(' ')).toContain('--sync-m1');
    expect(r.stdout).toContain('post-merge-live: release v' + TARGET + ' published for c0ffee10');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('post-merge stops before the M1 sync when the M4 release.json is missing', () => {
  const { dir, releasePath, run } = sandbox('m4-missing-');
  try {
    rmSync(releasePath, { force: true });
    const r = run();
    stoppedBeforeSync(r, `post-merge-live: M4 release.json is missing. Install ${TARGET} on the M4, then rerun: ${RERUN}`);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('post-merge stops before the M1 sync when the M4 release.json is unreadable', () => {
  const { dir, releasePath, run } = sandbox('m4-unreadable-');
  try {
    writeFileSync(releasePath, '{\n');
    const r = run();
    stoppedBeforeSync(r, `post-merge-live: M4 release.json is unreadable. Install ${TARGET} on the M4, then rerun: ${RERUN}`);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
