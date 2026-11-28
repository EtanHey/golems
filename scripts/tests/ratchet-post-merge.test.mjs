import { test, expect } from 'bun:test';
import { mkdtempSync, mkdirSync, writeFileSync, copyFileSync, readFileSync, rmSync, existsSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { spawnSync } from 'node:child_process';
test('post-merge wrapper requires --lease-pr and picks only that PR\'s clean exact-head worktree', () => {
  mkdirSync(resolve('docs.local/l3-tests'), { recursive: true }); // absent in a fresh CI checkout
  const dir = mkdtempSync(resolve('docs.local/l3-tests/post-merge-'));
  try {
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
  if (a[0] === 'pr') console.log(JSON.stringify([{number:7,headRefName:'lease',headRefOid:'abc'}]));
  else console.log(JSON.stringify([[{user:{login:'EtanHey'},body:'<!-- ratchet-table: golems-ratchet-live -->',html_url:'https://example.invalid/comment'}]]));
} else if (a[0] === 'worktree') {
  const paths = ['/ordinary',e.HOME+'/.t3/worktrees/golems/dirty',e.HOME+'/.t3/worktrees/golems/mismatch',e.HOME+'/.t3/worktrees/golems/valid'];
  process.stdout.write(paths.map(p => 'worktree '+p+'\\0HEAD '+(p.endsWith('mismatch')?'old':'abc')+'\\0branch refs/heads/lease\\0\\0').join(''));
} else if (a[2] === 'rev-parse') console.log('abc');
else if (a[2] === 'status') { if (e.NO_LEASE || a[1].endsWith('dirty')) console.log(' M dirty'); }
else process.exit(9);
`;
    for (const name of ['git', 'gh', 'bash']) writeFileSync(join(dir, 'bin', name), fake, { mode: 0o755 });
    writeFileSync(join(dir, 'scripts/ratchet/live-freshness.mjs'), "console.log('freshness PASS');");
    // Lease selection only: the M1 install step has its own tests below, so skip it explicitly here.
    const run = (extra = {}, args = []) => spawnSync('node', [join(dir, 'scripts/ratchet/post-merge-live.mjs'), '--merged-pr', '42', ...args, '--no-m1-install', 'lease-only test'],
      { encoding: 'utf8', env: { ...process.env, PATH: join(dir, 'bin') + ':' + process.env.PATH,
        EXPECT_PATH: process.env.HOME + '/.t3/worktrees/golems/valid', ...extra } });
    // Never auto-pick (#1007; FV3 TLA+ LiveReceiptIsolated): no --lease-pr fails closed with the fix in the message.
    const unpinned = run();
    expect(unpinned.status).toBe(1);
    expect(unpinned.stderr).toContain('--lease-pr is required');
    expect(unpinned.stderr).toContain('docs/architecture/post-merge-live-lease.md');
    const valid = process.env.HOME + '/.t3/worktrees/golems/valid';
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
      const r = run({}, ['--lease-pr', '7', '--lease-repo', process.env.HOME + '/.t3/worktrees/golems/' + bad]);
      expect(r.status).toBe(1);
      expect(r.stderr).toContain('no valid lease: PR #7');
    }
    const none = run({ NO_LEASE: '1' }, ['--lease-pr', '7']);
    expect(none.status).toBe(1);
    expect(none.stderr).toContain('no valid lease');
    expect(run({}, ['--lease-pr', '8']).status).toBe(1);
    expect(run({}, ['--lease-pr', 'x']).stderr).toContain('PR numbers must be positive integers');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});


const MERGE_SHA = 'e2a66c5b' + '0'.repeat(32), TAG = 'v2026.11.28-e2a66c5';
// One fake for gh, git, bash and ssh that logs every call. A valid lease exists (PR #7, clean worktree at its head)
// unless NO_LEASE is set; LIVE_ROWS_EXIT and STICKY steer the live-rows run and the posted receipt.
function sandbox(prefix) {
  mkdirSync(resolve('docs.local/l3-tests'), { recursive: true });
  const dir = mkdtempSync(resolve('docs.local/l3-tests/' + prefix));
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
  if (a[0].endsWith('install-hooks.sh')) process.exit(0);
  if (a[0].endsWith('live-rows.sh')) { if (e.STICKY_AFTER) require('fs').writeFileSync(e.CALL_LOG + '.posted', ''); process.exit(Number(e.LIVE_ROWS_EXIT || 0)); }
  process.exit(8);
}
if (name === 'ssh') {
  // The M1: run the remote command for real, locally, in a scratch HOME with a fake df (M1_FREE_KIB).
  const cmd = a.slice(a.indexOf('m1') + 1), input = (() => { try { return fs.readFileSync(0, 'utf8'); } catch { return ''; } })();
  // A stalled connection (STALL=admission|install|ssh): no answer for STALL_MS, then carry on as if late.
  if ((e.STALL === 'ssh' || (e.STALL && cmd.includes(e.STALL))) && cmd.includes('-s')) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, Number(e.STALL_MS));
  // A dropped or silent connection during the install (M1_DROP=exit|hang): the M1 side keeps running on its own,
  // detached, with its output going nowhere we read; this ssh then exits 255 after DROP_MS, or hangs until killed.
  if (cmd.includes('install') && e.M1_DROP) {
    const out = fs.openSync(e.CALL_LOG + '.remote-out', 'a');
    const remote = require('child_process').spawn(cmd[0], cmd.slice(1), { cwd: e.M1_HOME, detached: true, stdio: ['pipe', out, out],
      env: { ...e, HOME: e.M1_HOME, PATH: e.M1_BIN + ':' + e.PATH } });
    remote.stdin.end(input); remote.unref();
    if (e.M1_DROP === 'exit') setTimeout(() => { console.error('Connection to m1 closed by remote host.'); process.exit(255); }, Number(e.DROP_MS || 300));
    else setInterval(() => {}, 1e6);
    return;
  }
  // Races: another lane reserves or takes the lock between the admission probe and the install.
  if (cmd.includes('install') && e.M1_NEXT_LATE) fs.writeFileSync(e.M1_HOME + '/.m1-heavy.next', e.M1_NEXT_LATE + '\\n');
  if (cmd.includes('install') && e.M1_LOCK_LATE && !fs.existsSync(e.M1_HOME + '/.m1-heavy.lock')) {
    fs.mkdirSync(e.M1_HOME + '/.m1-heavy.lock'); fs.appendFileSync(e.M1_HOME + '/.m1-heavy.log', e.M1_LOCK_LATE + '\\n');
  }
  const r = require('child_process').spawnSync(cmd[0], cmd.slice(1), { input, cwd: e.M1_HOME, stdio: ['pipe', 'inherit', 'inherit'],
    env: { ...e, HOME: e.M1_HOME, PATH: e.M1_BIN + ':' + e.PATH } });
  process.exit(r.status ?? 1);
}
if (name === 'gh' && a[0] === 'pr' && a[1] === 'view') console.log(JSON.stringify({ state: 'MERGED', mergeCommit: { oid: e.MERGE_SHA } }));
else if (name === 'gh' && a[0] === 'pr') console.log(JSON.stringify([{number:7,headRefName:'lease',headRefOid:'abc'}]));
else if (name === 'gh' && a[0] === 'api' && a[1] === 'repos/EtanHey/golems/commits/' + e.MERGE_SHA) console.log('2026-11-28T19:00:00Z');
else if (name === 'gh' && a[0] === 'release') {
  if (e.STALL_RELEASE_MS) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, Number(e.STALL_RELEASE_MS));
  const seen = fs.existsSync(e.CALL_LOG + '.release') ? Number(fs.readFileSync(e.CALL_LOG + '.release', 'utf8')) : 0;
  fs.writeFileSync(e.CALL_LOG + '.release', String(seen + 1));
  if (e.RELEASE_AFTER === 'never' || seen < Number(e.RELEASE_AFTER || 0)) { console.error('release not found'); process.exit(1); }
  console.log(JSON.stringify({ isDraft: false, assets: ['golems-' + a[2].slice(1) + '.tar.gz', 'MANIFEST.json', 'SHA256SUMS'].map(name => ({ name })) }));
}
else if (name === 'gh' && a[0] === 'api') { const fs = require('fs'); if (e.GH_FAIL_FIRST && !fs.existsSync(e.CALL_LOG + '.looked')) { fs.writeFileSync(e.CALL_LOG + '.looked', ''); process.exit(1); } const s = e.STICKY_AFTER && require('fs').existsSync(e.CALL_LOG + '.posted') ? e.STICKY_AFTER : e.STICKY; console.log(JSON.stringify([s ? [JSON.parse(s)] : []])); }
else if (a[0] === 'worktree') process.stdout.write('worktree /lease\\0HEAD abc\\0branch refs/heads/lease\\0\\0');
else if (a[2] === 'rev-parse') console.log('abc');
else if (a[2] === 'status') { if (e.NO_LEASE) console.log(' M dirty'); }
else process.exit(9);
`;
  for (const name of ['bash', 'gh', 'git', 'ssh']) writeFileSync(join(dir, 'bin', name), fake, { mode: 0o755 });
  writeFileSync(join(dir, 'scripts/ratchet/live-freshness.mjs'),
    `import { appendFileSync } from 'node:fs'; appendFileSync(process.env.CALL_LOG, 'freshness\\n'); console.log('live-tier freshness abc12345: FAIL: receipt ok:false'); process.exit(1);`);
  writeFileSync(join(dir, 'scripts/ratchet/prune-runs.mjs'),
    `import { appendFileSync } from 'node:fs'; appendFileSync(process.env.CALL_LOG, 'prune ' + process.argv.slice(2).join(' ') + '\\n'); console.log('Apply: 0/0 entries');`);
  const log = join(dir, 'calls'), m1 = join(dir, 'm1home'), m1bin = join(dir, 'm1bin');
  mkdirSync(m1bin);
  // ps passes through, except M1_PS_PHANTOM adds a pid that never dies (one KILL cannot stop) to the installer's group.
  writeFileSync(join(m1bin, 'ps'), `#!/bin/sh
if [ -n "$M1_PS_PHANTOM" ] && [ "$1" = -A ] && [ -s "$CALL_LOG.pgid" ]; then /bin/ps "$@"; echo "99999999 $(cat "$CALL_LOG.pgid") S"; exit 0; fi
exec /bin/ps "$@"
`, { mode: 0o755 });
  writeFileSync(join(m1bin, 'df'), `#!/bin/sh\nprintf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/disk3s5 1 1 %s 1%% /\\n' "\${M1_FREE_KIB:-104857600}"\n`, { mode: 0o755 });
  const run = (env = {}, args = ['--lease-pr', '7']) => {
    writeFileSync(log, ''); for (const suffix of ['.posted', '.looked', '.release', '.installer', '.remote-out', '.stubborn', '.pgid']) rmSync(log + suffix, { force: true });
    // A fresh scratch M1 HOME: the current release's installer records its call and whether the heavy lock was held.
    rmSync(m1, { recursive: true, force: true });
    mkdirSync(join(m1, '.golems/current/scripts/release'), { recursive: true });
    writeFileSync(join(m1, '.golems/current/scripts/release/install.sh'), `[ -d "$HOME/.m1-heavy.lock" ] && held=held || held=free
echo "m1-install $* lock=$held" >> "$CALL_LOG"
# A stuck installer (silent): record its own and its child's pids so the test can prove both were stopped.
if [ -n "$M1_INSTALL_SLEEP" ]; then sleep "$M1_INSTALL_SLEEP" & echo "$$ $!" > "$CALL_LOG.installer"; wait $!; fi
[ -n "$M1_PS_PHANTOM" ] && echo "$$" > "$CALL_LOG.pgid"
# A stuck installer whose child ignores TERM (Codex Sol r2 #1397): once this shell dies the child is reparented.
if [ -n "$M1_INSTALL_STUBBORN" ]; then
  node -e "require('fs').writeFileSync(process.env.CALL_LOG + '.stubborn', String(process.pid)); process.on('SIGTERM', () => {}); setInterval(() => {}, 1000)" > /dev/null 2>&1 &
  wait $!
fi
# Another owner's lock appears while we run (an empty mkdir lock, the historical convention): ours must not remove it.
if [ -n "$M1_STEAL" ]; then rm -f "$HOME/.m1-heavy.lock/owner"; rmdir "$HOME/.m1-heavy.lock"; mkdir "$HOME/.m1-heavy.lock"; echo "$M1_STEAL" >> "$HOME/.m1-heavy.log"; fi
[ -n "$M1_INSTALL_EXIT" ] && { echo "installer failed" >&2; exit "$M1_INSTALL_EXIT"; }
printf '{"version":"x","commit":"%s"}\\n' "\${M1_INSTALL_COMMIT:-$MERGE_SHA}" > "$HOME/.golems/release.json"
echo "golems installed ($2)"
`);
    if (env.M1_NEXT) writeFileSync(join(m1, '.m1-heavy.next'), env.M1_NEXT + '\n');
    if (env.M1_LOCK_OWNER) { mkdirSync(join(m1, '.m1-heavy.lock')); writeFileSync(join(m1, '.m1-heavy.log'), env.M1_LOCK_OWNER + '\n'); }
    const r = spawnSync('node', [join(dir, 'scripts/ratchet/post-merge-live.mjs'), '--merged-pr', '42', ...args],
      { encoding: 'utf8', env: { ...process.env, PATH: join(dir, 'bin') + ':' + process.env.PATH, CALL_LOG: log,
        M1_HOME: m1, M1_BIN: m1bin, MERGE_SHA, ...env } });
    return { ...r, calls: readFileSync(log, 'utf8') };
  };
  return { dir, run, m1 };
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
    expect(calls).toHaveLength(6);
    expect(calls[4]).toEndWith('install-hooks.sh --host mbp --update --apply');
    expect(calls[5]).toEndWith('install-hooks.sh --host mbp --status');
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


// golemsgreen-w5 (2026-11-28): installed-skill-parity compares master with the M1's INSTALLED release, so the run installs
// the merge's own release on the M1 (ssh m1, heavy-lock admission) and checks its release.json before any live row.
const sticky = JSON.stringify({ user: { login: 'EtanHey' }, body: '<!-- ratchet-table: golems-ratchet-live -->', html_url: 'https://example.invalid/r' });
const SSH_OPTS = /^ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 m1 /;
const m1Calls = calls => calls.split('\n').filter(line => /^(gh (pr view|release)|ssh|m1-install|bash .*live-rows\.sh)/.test(line))
  .map(line => line.replace(/^bash \S*live-rows\.sh.*/, 'live-rows').replace(SSH_OPTS, 'ssh m1 ').replace(/ post-merge-live-pr42-[0-9a-f]{16} /, ' <token> '));

test('post-merge wrapper installs the merged release on the M1 and checks release.json before the live rows', () => {
  const { dir, run, m1 } = sandbox('post-merge-m1-');
  try {
    const r = run({ STICKY: sticky });
    expect(r.stderr).not.toContain('M1 install');
    expect(m1Calls(r.calls)).toEqual([
      'gh pr view 42 --repo EtanHey/golems --json state,mergeCommit',
      `gh release view ${TAG} --repo EtanHey/golems --json isDraft,assets`,
      'ssh m1 sh -s -- admission',
      `ssh m1 sh -s -- install post-merge-live-pr42 ${TAG} <token> 900`,
      `m1-install --channel ${TAG} lock=held`,
      'ssh m1 cat .golems/release.json',
      'live-rows',
    ]);
    expect(r.stdout).toContain(`post-merge-live: M1 on ${TAG} (release.json commit e2a66c5b == merge)`);
    // The heavy lock was taken for the install and released after it, with both log lines.
    expect(existsSync(join(m1, '.m1-heavy.lock'))).toBe(false);
    expect(readFileSync(join(m1, '.m1-heavy.log'), 'utf8')).toMatch(/^post-merge-live-pr42 took \d\d:\d\d\npost-merge-live-pr42 released \d\d:\d\d\n$/);
    // A reserve naming this run is admitted.
    const reserved = run({ STICKY: sticky, M1_NEXT: 'post-merge-live-pr42 (orc)' });
    expect(reserved.calls).toContain(`m1-install --channel ${TAG} lock=held`);
    expect(reserved.calls).toContain('live-rows.sh');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('post-merge wrapper waits for the release, and stops with no rows when it never appears', () => {
  const { dir, run } = sandbox('post-merge-release-');
  try {
    const late = run({ STICKY: sticky, RELEASE_AFTER: '2' }, ['--lease-pr', '7', '--release-wait-min', '0.05']);
    expect(late.stdout).toContain(`post-merge-live: waiting for release ${TAG} (3 assets) (check 1,`);
    expect(late.stdout).toContain('(check 2,');
    expect(late.calls.match(/gh release view/g)).toHaveLength(3);
    expect(late.calls).toContain('live-rows.sh');
    const never = run({ STICKY: sticky, RELEASE_AFTER: 'never' }, ['--lease-pr', '7', '--release-wait-min', '0.002']);
    expect(never.status).toBe(1);
    expect(never.stderr).toContain(`post-merge-live: release ${TAG} for e2a66c5b not published after 0.002 min`);
    expect(never.calls).not.toContain('ssh');
    expect(never.calls).not.toContain('live-rows.sh');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('post-merge wrapper refuses a blocked M1: low disk, foreign reserve, held lock; no install, no rows', () => {
  const { dir, run, m1 } = sandbox('post-merge-admit-');
  try {
    const cases = [
      [{ M1_FREE_KIB: String(10 * 1048576) }, [], 'M1 install blocked: 10.0 GiB free in ~ (need 32)'],
      [{ M1_NEXT: 'brainlayer-backup' }, [], 'M1 install blocked: ~/.m1-heavy.next reserved for "brainlayer-backup" (not post-merge-live-pr42)'],
      [{ M1_NEXT: 'post-merge-live-pr420' }, [], 'M1 install blocked: ~/.m1-heavy.next reserved for "post-merge-live-pr420" (not post-merge-live-pr42)'],
      [{ M1_LOCK_OWNER: 'w223 took 10:00' }, ['--m1-lock-wait-min', '0.01'], 'M1 install blocked: heavy lock held by "w223 took 10:00" after 0.01 min'],
    ];
    for (const [env, extra, message] of cases) {
      const r = run({ STICKY: sticky, ...env }, ['--lease-pr', '7', ...extra]);
      expect(r.status).toBe(1);
      expect(r.stderr).toContain(message);
      expect(r.calls).toMatch(/^ssh .*-o ServerAliveInterval=15 -o ServerAliveCountMax=3 m1 sh -s -- admission$/m);
      expect(r.calls).not.toContain('m1-install');
      expect(r.calls).not.toContain('live-rows.sh');
    }
    // The install re-checks under the lock: a late reserve stops it (lock released), a raced lock is waited on.
    const lateNext = run({ STICKY: sticky, M1_NEXT_LATE: 'brainlayer-backup' });
    expect(lateNext.status).toBe(1);
    expect(lateNext.stderr).toContain('M1 install blocked: ~/.m1-heavy.next reserved for "brainlayer-backup" (not post-merge-live-pr42)');
    expect(lateNext.calls).not.toContain('m1-install');
    expect(lateNext.calls).not.toContain('live-rows.sh');
    expect(existsSync(join(m1, '.m1-heavy.lock'))).toBe(false);
    const lateOther = run({ STICKY: sticky, M1_NEXT_LATE: 'post-merge-live-pr420' });
    expect(lateOther.stderr).toContain('M1 install blocked: ~/.m1-heavy.next reserved for "post-merge-live-pr420" (not post-merge-live-pr42)');
    expect(lateOther.calls).not.toContain('m1-install');
    // An unreachable M1 is a block, never a skip.
    const down = run({ STICKY: sticky, M1_HOME: join(dir, 'no-such-m1') });
    expect(down.status).toBe(1);
    expect(down.stderr).toContain('M1 install blocked: admission probe failed: ssh failed');
    expect(down.calls).not.toContain('live-rows.sh');
    const lateLock = run({ STICKY: sticky, M1_LOCK_LATE: 'w224 took 11:00' }, ['--lease-pr', '7', '--m1-lock-wait-min', '0.01']);
    expect(lateLock.status).toBe(1);
    expect(lateLock.stderr).toContain('M1 install blocked: heavy lock held by "w224 took 11:00" after 0.01 min');
    expect(lateLock.calls).not.toContain('m1-install');
    expect(lateLock.calls).not.toContain('live-rows.sh');
    // Another owner's lock is waited on (progress printed) and never removed.
    const held = run({ STICKY: sticky, M1_LOCK_OWNER: 'w223 took 10:00' }, ['--lease-pr', '7', '--m1-lock-wait-min', '0.01']);
    expect(held.stdout).toContain('post-merge-live: waiting for the M1 heavy lock (held by "w223 took 10:00") (check 1,');
    expect(existsSync(join(m1, '.m1-heavy.lock'))).toBe(true);
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 30_000);

test('post-merge wrapper stops when the M1 release.json is not the merge commit', () => {
  const { dir, run } = sandbox('post-merge-stale-');
  try {
    const r = run({ STICKY: sticky, M1_INSTALL_COMMIT: 'f'.repeat(40) });
    expect(r.status).toBe(1);
    expect(r.stderr).toContain(`post-merge-live: M1 ~/.golems/release.json commit ${'f'.repeat(40)} != merge ${MERGE_SHA}; live rows not run against a stale M1`);
    expect(r.calls).toContain(`m1-install --channel ${TAG}`);
    expect(r.calls).not.toContain('live-rows.sh');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('post-merge wrapper skips the M1 install only with a printed --no-m1-install reason', () => {
  const { dir, run } = sandbox('post-merge-skip-');
  try {
    const r = run({ STICKY: sticky }, ['--lease-pr', '7', '--no-m1-install', 'M1 offline for backup (orc)']);
    expect(r.stdout).toContain('post-merge-live: M1 install SKIPPED (--no-m1-install): M1 offline for backup (orc)');
    expect(r.calls).not.toContain('ssh');
    expect(r.calls).not.toContain('gh release');
    expect(r.calls).toContain('live-rows.sh');
    for (const reason of ['', '  ']) {
      const bad = run({ STICKY: sticky }, ['--lease-pr', '7', '--no-m1-install', reason]);
      expect(bad.status).toBe(1);
      expect(bad.stderr).toContain('--no-m1-install "<why>"');
      expect(bad.calls).toBe('');
    }
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

// Codex r1 #1397 (BLOCKING): a stalled gh or ssh hung the gate forever (possibly holding the M1 heavy lock), and an answer
// that landed after a wait's deadline was still accepted. Every child in a wait now dies at that wait's deadline, the
// install has its own bound enforced on the M1, and the M1 side releases only its own lock however the connection ends.
const gone = pid => { try { process.kill(Number(pid), 0); return false; } catch { return true; } };
// Remote cleanup runs on the M1's own clock after the local run returns: wait for it, never just assume it.
function eventually(ok, ms = 10_000) {
  const until = Date.now() + ms;
  while (!ok() && Date.now() < until) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50);
  return ok();
}
const installerStopped = log => {
  const pids = readFileSync(log + '.installer', 'utf8').trim().split(' ');
  return pids.length === 2 && pids.every(gone);
};

test('post-merge wrapper: the reviewer\'s 700 ms late answers are rejected past a 60 ms deadline, no rows', () => {
  const { dir, run } = sandbox('post-merge-late-');
  try {
    for (const stall of [{ STALL_RELEASE_MS: '700' }, { STALL: 'ssh', STALL_MS: '700' }]) {
      const started = Date.now();
      const r = run({ STICKY: sticky, ...stall }, ['--lease-pr', '7', '--release-wait-min', '0.001', '--m1-lock-wait-min', '0.001']);
      expect(r.status).toBe(1);
      expect(r.calls).not.toContain('live-rows.sh');
      expect(r.calls).not.toContain('m1-install');
      expect(r.stderr).toContain(stall.STALL ? 'admission probe was cut off at the 0.001 min lock-wait deadline' : 'not published after 0.001 min (gh release view: gh gave no answer before the deadline');
      expect(Date.now() - started).toBeLessThan(5_000);
    }
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 20_000);

test('post-merge wrapper: a gh release view that never answers ends at the release wait, no ssh, no rows', () => {
  const { dir, run } = sandbox('post-merge-ghstall-');
  try {
    const started = Date.now();
    const r = run({ STICKY: sticky, STALL_RELEASE_MS: '600000' }, ['--lease-pr', '7', '--release-wait-min', '0.02']);
    expect(r.status).toBe(1);
    expect(r.stderr).toContain(`release ${TAG} for e2a66c5b not published after 0.02 min (gh release view: gh gave no answer before the deadline (killed after`);
    expect(r.calls).not.toContain('ssh');
    expect(r.calls).not.toContain('live-rows.sh');
    expect(Date.now() - started).toBeLessThan(8_000);
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 20_000);

test('post-merge wrapper: an admission ssh that never answers ends at the lock wait, no install, no rows', () => {
  const { dir, run, m1 } = sandbox('post-merge-sshstall-');
  try {
    const started = Date.now();
    const r = run({ STICKY: sticky, STALL: 'admission', STALL_MS: '600000' }, ['--lease-pr', '7', '--m1-lock-wait-min', '0.02']);
    expect(r.status).toBe(1);
    expect(r.stderr).toContain('M1 install blocked: the admission probe was cut off at the 0.02 min lock-wait deadline (ssh gave no answer before the deadline');
    expect(r.calls).not.toContain('m1-install');
    expect(r.calls).not.toContain('live-rows.sh');
    expect(existsSync(join(m1, '.m1-heavy.lock'))).toBe(false);
    expect(Date.now() - started).toBeLessThan(8_000);
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 20_000);

test('post-merge wrapper: an install past its bound is stopped on the M1, which releases its own lock; no rows', () => {
  const { dir, run, m1 } = sandbox('post-merge-bound-');
  try {
    const r = run({ STICKY: sticky, M1_INSTALL_SLEEP: '600' }, ['--lease-pr', '7', '--m1-install-timeout-min', '0.02']);
    expect(r.status).toBe(1);
    expect(r.stderr).toContain(`M1 install of ${TAG} exceeded its 0.02 min bound; the M1 stopped it and released this run's heavy lock`);
    expect(r.calls).toMatch(new RegExp(`m1 sh -s -- install post-merge-live-pr42 ${TAG} post-merge-live-pr42-[0-9a-f]{16} 2$`, 'm'));
    expect(r.calls).not.toContain('live-rows.sh');
    // The fake ssh is a plain pass-through, so only the M1-side script can have stopped the installer and freed the lock.
    expect(installerStopped(join(dir, 'calls'))).toBe(true);
    expect(existsSync(join(m1, '.m1-heavy.lock'))).toBe(false);
    expect(readFileSync(join(m1, '.m1-heavy.log'), 'utf8')).toMatch(/^post-merge-live-pr42 took \d\d:\d\d\npost-merge-live-pr42 released \d\d:\d\d\n$/);
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 20_000);

test('post-merge wrapper: a dropped or silent ssh mid-install stops the run; the M1 side still frees its own lock', () => {
  const { dir, run, m1 } = sandbox('post-merge-drop-');
  try {
    const log = join(dir, 'calls'), lock = join(m1, '.m1-heavy.lock');
    // Dropped: ssh exits 255 at 300 ms while the M1 keeps installing. The lock is still the M1's when we return ...
    const dropped = run({ STICKY: sticky, M1_INSTALL_SLEEP: '600', M1_DROP: 'exit', DROP_MS: '300' }, ['--lease-pr', '7', '--m1-install-timeout-min', '0.02']);
    expect(dropped.status).toBe(1);
    expect(dropped.stderr).toContain(`M1 install of ${TAG} failed (exit 255: ssh lost the M1): Connection to m1 closed by remote host.; the M1's watchdog stops that install within 0.02 min`);
    expect(dropped.calls).not.toContain('live-rows.sh');
    expect(readFileSync(join(lock, 'owner'), 'utf8')).toMatch(/^post-merge-live-pr42-[0-9a-f]{16}\n$/);
    // ... and the M1's watchdog then stops the installer and removes the lock by itself.
    expect(eventually(() => !existsSync(lock))).toBe(true);
    expect(eventually(() => installerStopped(log))).toBe(true);
    expect(readFileSync(join(m1, '.m1-heavy.log'), 'utf8')).toContain('post-merge-live-pr42 released');
    // Silent: ssh never answers; the local bound (2 s + 2 s + the M1's 12 s stop budget) kills it, and the M1 side cleans up the same way.
    const started = Date.now();
    const silent = run({ STICKY: sticky, M1_INSTALL_SLEEP: '600', M1_DROP: 'hang' }, ['--lease-pr', '7', '--m1-install-timeout-min', '0.02']);
    expect(silent.status).toBe(1);
    expect(silent.stderr).toContain(`M1 install of ${TAG}: no answer from the M1 within 0.02 min + 14 s grace, ssh killed; the M1's watchdog stops that install`);
    expect(silent.calls).not.toContain('live-rows.sh');
    expect(Date.now() - started).toBeLessThan(25_000);
    expect(eventually(() => !existsSync(lock))).toBe(true);
    expect(eventually(() => installerStopped(log))).toBe(true);
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 60_000);

// Codex Sol r2 #1397 (BLOCKING), the reviewer's watchdog-proof.mjs as a test: the installer's child ignores TERM. Killing
// the installer shell reparented it, the EXIT trap then killed the watchdog before its KILL pass, and `pgrep -P` of the
// dead shell could not find it: the lock was released while it still ran. The installer now runs in its own process
// group, and the lock is released only once no process of that group is left.
const running = pid => {
  const r = spawnSync('ps', ['-o', 'stat=', '-p', String(pid)], { encoding: 'utf8' });
  return r.status === 0 && r.stdout.trim() !== '' && !r.stdout.trim().startsWith('Z');
};
test('post-merge wrapper: a TERM-resistant installer descendant is KILLed before the M1 releases the lock', () => {
  const { dir, run, m1 } = sandbox('post-merge-stubborn-');
  let pid;
  try {
    const r = run({ STICKY: sticky, M1_INSTALL_STUBBORN: '1' }, ['--lease-pr', '7', '--m1-install-timeout-min', '0.02']);
    pid = Number(readFileSync(join(dir, 'calls.stubborn'), 'utf8'));
    expect(r.status).toBe(1);
    expect(r.stderr).toContain(`M1 install of ${TAG} exceeded its 0.02 min bound; the M1 stopped it and released this run's heavy lock`);
    expect(r.calls).not.toContain('live-rows.sh');
    // The M1 script has exited and released the lock: the descendant must already be gone, not "eventually".
    expect(existsSync(join(m1, '.m1-heavy.lock'))).toBe(false);
    expect(running(pid)).toBe(false);
    expect(readFileSync(join(m1, '.m1-heavy.log'), 'utf8')).toMatch(/^post-merge-live-pr42 took \d\d:\d\d\npost-merge-live-pr42 released \d\d:\d\d\n$/);
  } finally {
    if (pid) { try { process.kill(pid, 'SIGKILL'); } catch {} }
    rmSync(dir, { recursive: true, force: true });
  }
}, 40_000);

test('post-merge wrapper: an installer group that survives KILL keeps the lock and names the pids', () => {
  const { dir, run, m1 } = sandbox('post-merge-keep-');
  try {
    const r = run({ STICKY: sticky, M1_PS_PHANTOM: '1' });
    expect(r.status).toBe(1);
    expect(r.stderr).toMatch(new RegExp(`M1 install of ${TAG}: installer process group \\d+ still running after TERM, 5 s, KILL \\(pids 99999999\\); `
      + 'heavy lock .*\\.m1-heavy\\.lock kept; the M1 kept this run\'s heavy lock'));
    expect(r.calls).not.toContain('live-rows.sh');
    // The lock stays, still this run's: nothing else may take the M1 while the installer may run.
    expect(readFileSync(join(m1, '.m1-heavy.lock/owner'), 'utf8')).toMatch(/^post-merge-live-pr42-[0-9a-f]{16}\n$/);
    const log = readFileSync(join(m1, '.m1-heavy.log'), 'utf8');
    expect(log).toMatch(/post-merge-live-pr42 kept the heavy lock \d\d:\d\d: installer process group \d+ still running \(pids 99999999\)/);
    expect(log).not.toContain('released');
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 40_000);

test('post-merge wrapper: a failed install releases the lock and runs no rows; another owner\'s lock is never removed', () => {
  const { dir, run, m1 } = sandbox('post-merge-instfail-');
  try {
    const failed = run({ STICKY: sticky, M1_INSTALL_EXIT: '3' });
    expect(failed.status).toBe(1);
    expect(failed.stderr).toContain(`M1 install of ${TAG} failed (exit 3): installer failed`);
    expect(failed.calls).not.toContain('live-rows.sh');
    expect(existsSync(join(m1, '.m1-heavy.lock'))).toBe(false);
    expect(readFileSync(join(m1, '.m1-heavy.log'), 'utf8')).toContain('post-merge-live-pr42 released');
    // The lock changed hands during the install (another lane's empty mkdir lock): ours must leave it alone.
    const stolen = run({ STICKY: sticky, M1_STEAL: 'w225 took 12:00' });
    expect(stolen.calls).toContain('live-rows.sh');
    expect(existsSync(join(m1, '.m1-heavy.lock'))).toBe(true);
    expect(readFileSync(join(m1, '.m1-heavy.log'), 'utf8')).not.toContain('post-merge-live-pr42 released');
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 20_000);

test('post-merge wrapper refuses a zero-minute wait: an answer after the deadline never counts', () => {
  const { dir, run } = sandbox('post-merge-zero-');
  try {
    for (const flag of ['--release-wait-min', '--m1-lock-wait-min', '--m1-install-timeout-min']) {
      const r = run({ STICKY: sticky }, ['--lease-pr', '7', flag, '0']);
      expect(r.status).toBe(1);
      expect(r.stderr).toContain(`${flag} must be a number of minutes above 0, at most 120`);
      expect(r.calls).toBe('');
    }
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
