import { nodePath } from './lib/node-home.mjs';
import { test, expect } from 'bun:test';
import { mkdtempSync, mkdirSync, writeFileSync, copyFileSync, readFileSync, rmSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { spawnSync } from 'node:child_process';

function fakeHome(dir) {
  const home = join(dir, 'home');
  mkdirSync(join(home, '.golems'), { recursive: true });
  writeFileSync(join(home, '.golems/release.json'), JSON.stringify({ version: '2026.11.28-c0ffee1' }));
  return home;
}

test('post-merge wrapper requires --lease-pr and picks only that PR\'s clean exact-head worktree', () => {
  mkdirSync(resolve('docs.local/l3-tests'), { recursive: true }); // absent in a fresh CI checkout
  const dir = mkdtempSync(resolve('docs.local/l3-tests/post-merge-'));
  try {
    const home = fakeHome(dir);
    mkdirSync(join(dir, 'scripts/ratchet'), { recursive: true });
    mkdirSync(join(dir, 'bin'));
    copyFileSync(resolve('scripts/ratchet/post-merge-live.mjs'), join(dir, 'scripts/ratchet/post-merge-live.mjs'));
    const fake = `#!/usr/bin/env node
const a = process.argv.slice(2), e = process.env;
const name = require('path').basename(process.argv[1]);
if (name === 'bash') {
  if (a[0].endsWith('install-hooks.sh') && a.slice(1).join(' ') === '--host mbp --update --apply') process.exit(0);
  if (a[0].endsWith('install-hooks.sh') && a.includes('--status')) { console.log('codex wiring=ok trust=ok'); process.exit(0); }
  if (a[0].endsWith('live-rows.sh') && a.slice(1).join(' ') === '--merged-pr 42 --lease-pr 7 --lease-repo ' + e.EXPECT_PATH
    && e.RATCHET_SKILL_CONFIG === e.HOME + '/.golems/ratchet/installed-skills.json') process.exit(0);
  process.exit(8);
}
if (name === 'gh') {
  if (a[0] === 'api' && a[1] === 'repos/EtanHey/golems/pulls/42') { console.log(JSON.stringify({body:''})); process.exit(0); }
  if (a[0] === 'pr') console.log(JSON.stringify([{number:7,headRefName:'lease',headRefOid:'abc'}]));
  else console.log(JSON.stringify([[{user:{login:'EtanHey'},body:'<!-- ratchet-table: golems-ratchet-live -->',html_url:'https://example.invalid/comment'}]]));
} else if (name === 'python3' && a.includes('--installed-release')) {
  console.log(JSON.parse(require('fs').readFileSync(e.HOME + '/.golems/release.json', 'utf8')).version);
  process.exit(0);
} else if (a[0] === 'worktree') {
  const paths = ['/ordinary',e.HOME+'/.t3/worktrees/golems/dirty',e.HOME+'/.t3/worktrees/golems/mismatch',e.HOME+'/.t3/worktrees/golems/valid'];
  process.stdout.write(paths.map(p => 'worktree '+p+'\\0HEAD '+(p.endsWith('mismatch')?'old':'abc')+'\\0branch refs/heads/lease\\0\\0').join(''));
} else if (a.includes('--git-common-dir')) console.log('.git');
else if (a[2] === 'rev-parse' && String(a[1]).endsWith('/.worktrees/hooks-live')) console.log('c0ffee1' + '0'.repeat(33));
else if (a[2] === 'show' && a.includes('--format=%ct')) console.log('1795910399');
else if (a[2] === 'rev-parse') console.log('abc');
else if (a[2] === 'status') { if (e.NO_LEASE || a[1].endsWith('dirty')) console.log(' M dirty'); }
else process.exit(9);
`;
    for (const name of ['git', 'gh', 'bash', 'python3']) writeFileSync(join(dir, 'bin', name), fake, { mode: 0o755 });
    writeFileSync(join(dir, 'scripts/ratchet/live-freshness.mjs'), `export { batchDeclaration } from ${JSON.stringify(new URL('../ratchet/live-freshness.mjs', import.meta.url).href)}; if(process.argv[1].endsWith('/live-freshness.mjs')) console.log('freshness PASS');`);
    const run = (extra = {}, args = []) => spawnSync('node', [join(dir, 'scripts/ratchet/post-merge-live.mjs'), '--merged-pr', '42', ...args],
      { encoding: 'utf8', env: { PATH: join(dir, 'bin') + ':' + nodePath,
        HOME: home, EXPECT_PATH: home + '/.t3/worktrees/golems/valid', ...extra } });
    // Never auto-pick (#1007; FV3 TLA+ LiveReceiptIsolated): no --lease-pr fails closed with the fix in the message.
    const unpinned = run();
    expect(unpinned.status).toBe(1);
    expect(unpinned.stderr).toContain('--lease-pr is required');
    expect(unpinned.stderr).toContain('docs/architecture/post-merge-live-lease.md');
    const valid = home + '/.t3/worktrees/golems/valid';
    const picked = run({}, ['--lease-pr', '7', '--lease-repo', valid]);
    expect(picked.status).toBe(0);
    expect(picked.stdout).toContain('https://example.invalid/comment\nfreshness PASS');
    // R14: retention runs here (master's code, after the receipt), and a refusal never fails the receipt.
    const lease = ['--lease-pr', '7', '--lease-repo', valid];
    const pruneLog = join(dir, 'prune-calls');
    writeFileSync(join(dir, 'scripts/ratchet/prune-runs.mjs'),
      `import { appendFileSync } from 'node:fs'; appendFileSync(${JSON.stringify(pruneLog)}, process.argv.slice(2).join(' ') + '\\n'); console.log('Apply: 0/0 entries'); process.exit(Number(process.env.PRUNE_EXIT || 0));`);
    const pruned = run({}, lease);
    expect(pruned.status).toBe(0);
    expect(readFileSync(pruneLog, 'utf8')).toBe('--apply\n');
    expect(pruned.stdout.indexOf('freshness PASS')).toBeLessThan(pruned.stdout.indexOf('Apply: 0/0 entries'));
    const refused = run({ PRUNE_EXIT: '2' }, lease);
    expect(refused.status).toBe(0);
    expect(refused.stderr).toContain('retention refused (non-fatal)');
    rmSync(join(dir, 'scripts/ratchet/prune-runs.mjs'));
    expect(run({ EXPECT_PATH: '/ordinary' }, ['--lease-pr', '7', '--lease-repo', '/ordinary']).status).toBe(0);
    for (const bad of ['dirty', 'mismatch']) {
      const r = run({}, ['--lease-pr', '7', '--lease-repo', home + '/.t3/worktrees/golems/' + bad]);
      expect(r.status).toBe(1);
      expect(r.stderr).toContain('no valid lease: PR #7');
    }
    const none = run({ NO_LEASE: '1' }, ['--lease-pr', '7']);
    expect(none.status).toBe(1);
    expect(none.stderr).toContain('no valid lease');
    expect(run({}, ['--lease-pr', '8']).status).toBe(1);
    expect(run({}, ['--lease-pr', 'x']).stderr).toContain('PR numbers must be positive integers');
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 20_000);


// One fake for gh, git and bash that logs every call. A valid lease exists (PR #7, clean worktree at its head)
// unless NO_LEASE is set; LIVE_ROWS_EXIT and STICKY steer the live-rows run and the posted receipt.
function sandbox(prefix) {
  mkdirSync(resolve('docs.local/l3-tests'), { recursive: true });
  const dir = mkdtempSync(resolve('docs.local/l3-tests/' + prefix));
  const home = fakeHome(dir);
  mkdirSync(join(dir, 'scripts/ratchet'), { recursive: true });
  mkdirSync(join(dir, 'bin'));
  copyFileSync(resolve('scripts/ratchet/post-merge-live.mjs'), join(dir, 'scripts/ratchet/post-merge-live.mjs'));
  const fake = `#!/usr/bin/env node
const fs = require('fs'), a = process.argv.slice(2), e = process.env;
const name = require('path').basename(process.argv[1]);
fs.appendFileSync(e.CALL_LOG, name + ' ' + a.join(' ') + '\\n');
if (name === 'bash') {
  if (a[0].endsWith('install-hooks.sh') && a.includes('--status')) {
    console.log('codex wiring=ok enabled=true registered=true source=true trust=' + (e.HOOK_TRUST || 'ok'));
    process.exit(1);
  }
  if (a[0].endsWith('install-hooks.sh')) process.exit(Number(e.INSTALL_EXIT || 0));
  if (a[0].endsWith('live-rows.sh')) { if (e.STICKY_AFTER) require('fs').writeFileSync(e.CALL_LOG + '.posted', ''); process.exit(Number(e.LIVE_ROWS_EXIT || 0)); }
  process.exit(8);
}
if (name === 'gh' && a[0] === 'pr') console.log(JSON.stringify([{number:7,headRefName:'lease',headRefOid:'abc'}]));
else if (name === 'gh' && a[0] === 'api' && a[1] === 'repos/EtanHey/golems/pulls/42') console.log(JSON.stringify({body:e.NULL_BODY ? null : e.TARGET_BODY || ''}));
else if (name === 'gh' && a[0] === 'api') { const fs = require('fs'); if (e.GH_FAIL_FIRST && !fs.existsSync(e.CALL_LOG + '.looked')) { fs.writeFileSync(e.CALL_LOG + '.looked', ''); process.exit(1); } const s = e.STICKY_AFTER && require('fs').existsSync(e.CALL_LOG + '.posted') ? e.STICKY_AFTER : e.STICKY; console.log(JSON.stringify([s ? [JSON.parse(s)] : []])); }
else if (name === 'gh' && a[0] === 'release') {
  if (e.RELEASE === 'stall') setInterval(() => {}, 1e6);
  else if (e.RELEASE === 'ready') console.log(JSON.stringify({ isDraft: false, assets: ['golems-' + a[2].slice(1) + '.tar.gz', 'MANIFEST.json', 'SHA256SUMS'].map(name => ({ name, state: 'uploaded' })) }));
  else { console.error('release not found'); process.exit(1); }
}
else if (name === 'python3' && a.includes('--installed-release')) {
  console.log(JSON.parse(fs.readFileSync(e.HOME + '/.golems/release.json', 'utf8')).version);
  process.exit(0);
}
else if (name === 'python3') {
  if (a[0] === '-B' && a[1].endsWith('scripts/ratchet/sync-m1.py') && a[2] === '--check-authorization' && e.M1_AUTH === 'valid') process.exit(0);
  console.error('M1 sync not authorized (Etan #32)'); process.exit(1);
}
else if (a[0] === 'worktree') process.stdout.write('worktree /lease\\0HEAD abc\\0branch refs/heads/lease\\0\\0');
else if (a.includes('--git-common-dir')) console.log('.git');
else if (a[2] === 'rev-parse' && a[1].endsWith('/.worktrees/hooks-live')) console.log('c0ffee1' + '0'.repeat(33));
else if (a[2] === 'show' && a.includes('--format=%ct')) console.log('1795910399');
else if (a[2] === 'rev-parse') console.log('abc');
else if (a[2] === 'status') { if (e.NO_LEASE) console.log(' M dirty'); }
else process.exit(9);
`;
  for (const name of ['bash', 'gh', 'git', 'python3']) writeFileSync(join(dir, 'bin', name), fake, { mode: 0o755 });
  writeFileSync(join(dir, 'scripts/ratchet/live-freshness.mjs'),
    `export { batchDeclaration } from ${JSON.stringify(new URL('../ratchet/live-freshness.mjs', import.meta.url).href)}; import { appendFileSync } from 'node:fs'; if(process.argv[1].endsWith('/live-freshness.mjs')) { appendFileSync(process.env.CALL_LOG, 'freshness\\n'); console.log('live-tier freshness abc12345: FAIL: receipt ok:false'); process.exit(1); }`);
  writeFileSync(join(dir, 'scripts/ratchet/prune-runs.mjs'),
    `import { appendFileSync } from 'node:fs'; appendFileSync(process.env.CALL_LOG, 'prune ' + process.argv.slice(2).join(' ') + '\\n'); console.log('Apply: 0/0 entries');`);
  const log = join(dir, 'calls');
  const run = (env = {}, args = ['--lease-pr', '7']) => {
    writeFileSync(log, ''); rmSync(log + '.posted', { force: true }); rmSync(log + '.looked', { force: true });
    const r = spawnSync('node', [join(dir, 'scripts/ratchet/post-merge-live.mjs'), '--merged-pr', '42', ...args],
      { encoding: 'utf8', env: { HOME: home, PATH: join(dir, 'bin') + ':' + nodePath, CALL_LOG: log, ...env } });
    return { ...r, calls: readFileSync(log, 'utf8') };
  };
  return { dir, run };
}

test('post-merge wrapper changes nothing on the machine without a valid lease', () => {
  const { dir, run } = sandbox('post-merge-nolease-');
  try {
    for (const [env, args] of [[{ NO_LEASE: '1' }, ['--lease-pr', '7']], [{}, ['--lease-pr', '8']], [{}, ['--lease-pr', '7', '--lease-repo', '/elsewhere']]]) {
      const r = run(env, args);
      expect(r.status).toBe(1);
      expect(r.stderr).toContain('no valid lease');
      expect(r.calls).toContain('gh pr list');
      expect(r.calls).not.toContain('install-hooks.sh');
      expect(r.calls).not.toContain('live-rows.sh');
    }
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('an install that never got a heavy slot ends the receipt with 75, before any row; a refused one stays 1', () => {
  const { dir, run } = sandbox('post-merge-waited-');
  try {
    const waited = run({ INSTALL_EXIT: '75' });
    expect(waited.status).toBe(75); expect(waited.stderr).toContain('hooks NOT INSTALLED and no live receipt posted');
    const refused = run({ INSTALL_EXIT: '1' });
    expect(refused.status).toBe(1); expect(refused.stderr).toContain('bash failed (exit 1)');
    for (const r of [waited, refused]) { expect(r.calls).not.toContain('--status'); expect(r.calls).not.toContain('live-rows.sh'); }
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('post-merge wrapper reports a failed live-rows run: receipt URL, freshness, prune, exit non-zero', () => {
  const { dir, run } = sandbox('post-merge-rowsfail-');
  try {
    const url = 'https://example.invalid/receipt';
    const sticky = updated => JSON.stringify({ user: { login: 'EtanHey' }, body: '<!-- ratchet-table: golems-ratchet-live -->', html_url: url, updated_at: updated });
    // Rows failed after posting (#1366, 2026-11-26): the URL is printed, freshness and prune still run.
    const posted = run({ LIVE_ROWS_EXIT: '1', STICKY: sticky('2026-11-26T08:42:00Z'), STICKY_AFTER: sticky('2026-11-26T08:53:54Z') });
    expect(posted.status).toBe(1);
    expect(posted.stdout).toContain('receipt posted: ' + url + '\nlive-tier freshness abc12345: FAIL');
    expect(posted.calls).toContain('freshness\nprune --apply\n');
    expect(posted.stderr).toContain('post-merge-live: live rows FAILED (exit 1); receipt posted: ' + url
      + '; freshness: live-tier freshness abc12345: FAIL: receipt ok:false');
    expect(posted.stderr).not.toContain('null');
    // Rows died before posting: an older sticky is not this run's receipt, and none at all says so.
    // Codex r1: an unchanged sticky updated seconds ago (a prior run's, or clock skew) is still not this run's receipt.
    const stale = run({ LIVE_ROWS_EXIT: '2', STICKY: sticky(new Date().toISOString()) });
    expect(stale.status).toBe(1);
    expect(stale.stderr).toContain('live rows FAILED (exit 2); no receipt posted by this run (last receipt ' + url);
    expect(stale.calls).toContain('prune --apply');
    // Codex r2: a failed pre-run lookup must not crash; it says it cannot tell and still shows the URL.
    const unknown = run({ LIVE_ROWS_EXIT: '1', GH_FAIL_FIRST: '1', STICKY: sticky('2026-11-26T08:53:54Z') });
    expect(unknown.status).toBe(1);
    expect(unknown.stderr).toContain('live rows FAILED (exit 1); receipt ' + url + ' (cannot tell if this run posted it: pre-run lookup failed)');
    expect(unknown.stderr).not.toContain('TypeError');
    const none = run({ LIVE_ROWS_EXIT: '2' });
    expect(none.status).toBe(1);
    expect(none.stderr).toContain('live rows FAILED (exit 2); no receipt posted; freshness:');
    expect(none.stderr).not.toContain('null');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});


test('trust retry preserves the batch, lease directory and quoted reasons', () => {
  // Exercise the actual formatter and message without running installation or sync.
  const source = readFileSync(resolve('scripts/ratchet/post-merge-live.mjs'), 'utf8');
  const formatter = source.slice(source.indexOf('function shellQuote'), source.indexOf('// The parity row'));
  const message = source.split('\n').find(line => line.includes('Then re-run:'));
  const options = { '--merged-pr': '42', '--batch': 'demo', '--lease-pr': '7', '--lease-repo': '/fixture/lease dir',
    '--release-wait-min': '12', '--no-sync-m1': "don't sync", '--close-short': 'closed early' };
  const lines = [];
  Function('options', 'console', formatter + message)(options, { log: line => lines.push(line) });
  expect(lines).toEqual([String.raw`Then re-run: scripts/ratchet/post-merge-live.sh --merged-pr 42 --batch demo --lease-pr 7 --lease-repo '/fixture/lease dir' --release-wait-min 12 --no-sync-m1 'don'\''t sync' --close-short 'closed early'`]);
});

test('post-merge wrapper blocks missing Codex trust after the lease and before receipts', () => {
  const { dir, run } = sandbox('post-merge-trust-');
  try {
    // A missing --lease-pr fails before ANY tool call: no gh, no hook update, no status probe.
    const unpinned = run({ HOOK_TRUST: 'missing' }, []);
    expect(unpinned.status).toBe(1);
    expect(unpinned.stderr).toContain('--lease-pr is required');
    expect(unpinned.calls).toBe('');
    const missing = run({ HOOK_TRUST: 'missing' });
    expect(missing.status).toBe(3);
    expect(missing.stdout).toBe([
      'post-merge-live: BLOCKED — Codex hook trust missing (new or changed hook definitions).',
      'Owner step (Etan, on this Mac): open plain `codex` (no --profile), run /hooks, approve the changed definitions.',
      'Then re-run: scripts/ratchet/post-merge-live.sh --merged-pr 42 --lease-pr 7',
      "No receipt posted, so live-freshness's grace window still applies.",
      '',
    ].join('\n'));
    const calls = missing.calls.trim().split('\n');
    // The lease is found and validated (read-only) before the hook install, the only side effect, runs.
    expect(calls[0]).toStartWith('gh pr list');
    expect(calls).toHaveLength(7);
    expect(calls[5]).toEndWith('install-hooks.sh --host mbp --update --apply');
    expect(calls[6]).toEndWith('install-hooks.sh --host mbp --status');
    expect(missing.calls).not.toContain('live-rows.sh');
    // Even a failed status probe continues when it does not report missing trust.
    // (The sandbox's freshness always FAILs, so a clean rows run still exits 1, after prune.)
    const ok = run({ HOOK_TRUST: 'ok', STICKY: JSON.stringify({ user: { login: 'EtanHey' }, body: '<!-- ratchet-table: golems-ratchet-live -->', html_url: 'https://example.invalid/r' }) });
    expect(ok.status).toBe(1);
    expect(ok.stdout).toContain('https://example.invalid/r\nlive-tier freshness abc12345: FAIL');
    expect(ok.stderr).toContain('post-merge-live: freshness failed (exit 1)');
    expect(ok.calls).toContain('prune --apply');
    expect(ok.calls).toContain('live-rows.sh --merged-pr 42 --lease-pr 7 --lease-repo /lease');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

// Brief golemsgreen-w8 (supersedes closed #1397): after the hook install, post-merge-live asks sync-m1.py whether
// Etan #32 authorizes the M1 sync, waits (bounded) for the LIVE_HEAD release, then requests the sync from live-rows.
const LIVE_TAG = 'v2026.11.28-c0ffee1'; // UTC date of 1795910399 (23:59:59Z; already the 29th in Israel)
const rowsCall = calls => calls.split('\n').find(line => line.includes('live-rows.sh')) ?? '';

test('post-merge wrapper requests the authorized M1 sync after the release wait', () => {
  const { dir, run } = sandbox('post-merge-sync-');
  try {
    const r = run({ M1_AUTH: 'valid', RELEASE: 'ready' });
    const calls = r.calls.trim().split('\n');
    expect(rowsCall(r.calls)).toEndWith('live-rows.sh --merged-pr 42 --lease-pr 7 --lease-repo /lease --sync-m1');
    const at = text => calls.findIndex(line => line.includes(text));
    expect(at('install-hooks.sh --host mbp --status')).toBeGreaterThan(at('install-hooks.sh --host mbp --update --apply'));
    expect(at('sync-m1.py --check-authorization')).toBeGreaterThan(at('install-hooks.sh --host mbp --status'));
    expect(at('gh release view ' + LIVE_TAG + ' --repo EtanHey/golems')).toBeGreaterThan(at('sync-m1.py --check-authorization'));
    expect(at('live-rows.sh')).toBeGreaterThan(at('gh release view'));
    expect(r.stdout).toContain(`post-merge-live: release ${LIVE_TAG} published for c0ffee10`);
    expect(r.stdout).not.toContain('not authorized');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('post-merge wrapper keeps the read-only path and says so without the #32 authorization', () => {
  const { dir, run } = sandbox('post-merge-noauth-');
  try {
    const r = run({ RELEASE: 'ready' });
    expect(r.calls).toContain('sync-m1.py --check-authorization');
    expect(rowsCall(r.calls)).toEndWith('live-rows.sh --merged-pr 42 --lease-pr 7 --lease-repo /lease');
    expect(r.calls).not.toContain('gh release view');
    expect(r.stdout).toContain('M1 sync not authorized (Etan #32): parity may fail after a skill-touching merge\n');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('post-merge wrapper stops before the rows when the LIVE_HEAD release never appears', () => {
  const { dir, run } = sandbox('post-merge-norelease-');
  try {
    const r = run({ M1_AUTH: 'valid', RELEASE: 'missing' }, ['--lease-pr', '7', '--release-wait-min', '0.02']);
    expect(r.status).toBe(1);
    expect(r.calls).toContain('gh release view ' + LIVE_TAG);
    expect(r.calls).not.toContain('live-rows.sh');
    expect(r.stdout).toContain(`waiting up to 0.02 min for release ${LIVE_TAG}`);
    expect(r.stderr).toContain(`post-merge-live: release ${LIVE_TAG} for c0ffee10 not published after 0.02 min (last check: gh release view failed (exit 1): release not found)`);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('post-merge wrapper bounds a stalled gh release view by the wait deadline', () => {
  const { dir, run } = sandbox('post-merge-stall-');
  try {
    const started = Date.now();
    const r = run({ M1_AUTH: 'valid', RELEASE: 'stall' }, ['--lease-pr', '7', '--release-wait-min', '0.05']);
    const elapsed = Date.now() - started;
    expect(r.status).toBe(1);
    expect(r.calls).not.toContain('live-rows.sh');
    expect(r.stderr).toContain(`release ${LIVE_TAG} for c0ffee10 not published after 0.05 min (last check: gh release view did not answer before the deadline`);
    expect(elapsed).toBeLessThan(15_000); // 3 s deadline; an unbounded gh call would hang until the test timeout
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 30_000);

test('post-merge wrapper passes an explicit --no-sync-m1 opt-out through with its reason', () => {
  const { dir, run } = sandbox('post-merge-optout-');
  try {
    const r = run({ M1_AUTH: 'valid', RELEASE: 'ready' }, ['--lease-pr', '7', '--no-sync-m1', 'synced by hand after #1358']);
    expect(rowsCall(r.calls)).toEndWith('live-rows.sh --merged-pr 42 --lease-pr 7 --lease-repo /lease --no-sync-m1');
    expect(r.calls).not.toContain('sync-m1.py');
    expect(r.calls).not.toContain('gh release view');
    expect(r.stdout).toContain('post-merge-live: M1 sync skipped (--no-sync-m1): synced by hand after #1358\n');
    for (const bad of [['--no-sync-m1', ' '], ['--release-wait-min', '0'], ['--release-wait-min', 'soon']]) {
      const refused = run({}, ['--lease-pr', '7', ...bad]);
      expect(refused.status).toBe(1);
      expect(refused.calls).toBe('');
    }
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('r2 normal receipt refuses a batch PR and names --batch before install', () => {
  const { dir, run } = sandbox('post-merge-batch-refusal-');
  try {
    const r = run({ TARGET_BODY: 'Batch: forgotten 1/3' });
    expect(r.status).toBe(1); expect(r.stderr).toContain('use --batch forgotten');
    expect(r.calls).not.toContain('install-hooks.sh'); expect(r.calls).not.toContain('live-rows.sh');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('r2 ordinary null PR body remains on normal live-receipt path', () => {
  const { dir, run } = sandbox('post-merge-null-body-');
  try {
    const r = run({ NULL_BODY: '1' });
    expect(r.calls).toContain('install-hooks.sh'); expect(r.calls).toContain('live-rows.sh');
    expect(r.stderr).not.toContain('cannot read merged PR body');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
