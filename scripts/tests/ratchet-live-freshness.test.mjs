import { nodePath } from './lib/node-home.mjs';
import { test, expect } from 'bun:test';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, mkdirSync, rmSync, readFileSync, copyFileSync, existsSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { parse } from 'yaml';
import { checkLiveFreshness, recoveryCommand, postMergeCommand, batchDeclaration, bindMergedPull } from '../ratchet/live-freshness.mjs';
import { evaluate } from '../ratchet/table.mjs';
mkdirSync(resolve('docs.local/l3-tests'), { recursive: true });
const cleanEnv = { PATH: nodePath, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
const sha = 'a'.repeat(40);
const pass = { user: { login: 'EtanHey' }, body: `<!-- ratchet-table: golems-ratchet-live -->\n<!-- ratchet-verdict: ${JSON.stringify({ head: sha, ok: true, real_pass: 2, real_total: 2, bootstrap: false })} -->` };
const pulls = [{ number: 42, merged_at: '2026-10-07T00:00:00Z', merge_commit_sha: sha, base: { ref: 'master' } }];
const check = (comments, extra = {}) => checkLiveFreshness({ guardedHead: sha, pulls, comments, expectedReal: 2, ...extra });
test('latest guarded merge needs an exact-head passing lead receipt', () => {
  expect(check([pass]).ok).toBe(true);
  expect(check([]).ok).toBe(false);
  expect(check([pass], { guardedHead: 'b'.repeat(40) }).ok).toBe(false);
  expect(check([{ ...pass, user: { login: 'someone' } }]).ok).toBe(false);
  expect(check([{ ...pass, body: pass.body.replace('"ok":true', '"ok":false') }]).ok).toBe(false);
  expect(check([{ ...pass, body: pass.body.replace(sha, 'b'.repeat(40)) }]).ok).toBe(false);
  expect(check([pass], { expectedReal: 3 }).ok).toBe(false);
  expect(check([pass], { pulls: [{ ...pulls[0], base: { ref: 'other' } }] }).ok).toBe(false);
});

test('later unguarded master installation is valid, but branch/off-master or old receipts fail', () => {
  const later = 'c'.repeat(40);
  const receipt = { ...pass, body: pass.body.replace(sha, later) };
  expect(check([receipt], { allowedHeads: [later, sha] }).ok).toBe(true);
  expect(check([receipt]).ok).toBe(false);
  expect(check([pass], { guardedHead: later, pulls: [{ ...pulls[0], merge_commit_sha: later }], allowedHeads: [later] }).ok).toBe(false);
});

test('live receipts require boolean success and numeric row counts', () => {
  const receipt = fields => ({ ...pass, body: `<!-- ratchet-table: golems-ratchet-live -->\n<!-- ratchet-verdict: ${JSON.stringify({ head: sha, ok: true, real_pass: 2, real_total: 2, bootstrap: false, ...fields })} -->` });
  for (const ok of ["false", 1, null]) expect(check([receipt({ ok })]).ok).toBe(false);
  for (const count of ["false", "2", null, true, -1, 1.5]) {
    expect(check([receipt({ real_pass: count, real_total: count })], { expectedReal: count }).ok).toBe(false);
  }
  expect(check([receipt({ real_pass: 1, real_total: 1 })], { expectedReal: 1 }).ok).toBe(true);
});

test('manual recovery asks for the lease PR unless its number was supplied', () => {
  expect(recoveryCommand(42)).toContain('--lease-pr <your open PR> --lease-repo');
  expect(recoveryCommand(42, 77)).toContain('--lease-pr 77 --lease-repo');
});

test('failure supplies the one-command recovery', () => {
  expect(postMergeCommand(42)).toBe('scripts/ratchet/post-merge-live.sh --merged-pr 42 --lease-pr <your open PR>');
});
test('ordinary grace never replaces an existing live receipt', () => {
  const head = 'b'.repeat(40);
  const prior = { guardedHead: head, pulls: [{ ...pulls[0], merge_commit_sha: head }],
    comments: [{ ...pass, body: pass.body.replace(sha, head) }] };
  const options = { now: Date.parse(pulls[0].merged_at) + 10 * 60000, prior };
  expect(check([{ ...pass, body: 'discussion' }], options).grace).toBe(true);
  for (const body of [pass.body.replace('"ok":true', '"ok":false'), pass.body.replace(sha, head),
    pass.body.split('\n')[0], pass.body.replace('"real_total":2', '"real_total":1')]) {
    expect(check([{ ...pass, body }], options).ok).toBe(false);
  }
});

test('grace accepts only a valid immediate predecessor within 120 minutes', () => {
  const priorHead = 'b'.repeat(40);
  const prior = { guardedHead: priorHead, pulls: [{ ...pulls[0], merge_commit_sha: priorHead }],
    comments: [{ ...pass, body: pass.body.replace(sha, priorHead) }] };
  const now = Date.parse(pulls[0].merged_at) + 60 * 60000;
  expect(check([], { now, prior }).grace).toBe(true);
  expect(check([], { now, prior }).reason).toContain('one command: ' + postMergeCommand(42));
  expect(check([], { now, prior }).reason).toContain('or manually: ' + recoveryCommand(42));
  expect(check([], { now: now + 60 * 60000, prior }).grace).toBe(true);
  expect(check([], { now: now + 60 * 60000 + 1, prior }).ok).toBe(false);
  expect(check([], { now, prior: { ...prior, allowedHeads: ['c'.repeat(40)] } }).ok).toBe(false);
  expect(check([], { now, expectedReal: 3, prior }).ok).toBe(false);
  expect(check([], { now, prior: { ...prior, comments: [] } }).ok).toBe(false);
  expect(check([], { now, prior: { ...prior, comments: [{ ...pass, body: pass.body.replace('"ok":true', '"ok":false') }] } }).ok).toBe(false);
  expect(check([], { now: now + 61 * 60000, prior }).ok).toBe(false);
  expect(check([pass], { now, prior }).grace).toBeUndefined();
  expect(check([], { now, prior: { ...prior, comments: [], prior } }).ok).toBe(false);
});



// Real git history; only GitHub (gh) is stubbed. P then G are guarded master merges; the PR branches off G.
function freshnessFixture() {
  const cwd = mkdtempSync(resolve('docs.local/l3-tests/scope-'));
  const env = { ...cleanEnv, GIT_AUTHOR_NAME: 'fixture', GIT_AUTHOR_EMAIL: 'fixture@localhost', GIT_COMMITTER_NAME: 'fixture', GIT_COMMITTER_EMAIL: 'fixture@localhost' };
  const git = (...args) => { const r = spawnSync('git', args, { cwd, encoding: 'utf8', env }); expect(r.status).toBe(0); return r.stdout.trim(); };
  const commit = (file, body, message) => { mkdirSync(join(cwd, file, '..'), { recursive: true }); writeFileSync(join(cwd, file), body); git('add', '.'); git('commit', '-qm', message); return git('rev-parse', 'HEAD'); };
  git('init', '-q');
  const root = commit('scripts/ratchet/rows.json', JSON.stringify({ schema: 1, rows: [{ id: 'live', metric: 'live', kind: 'real', runner: 'live',
    direction: 'pass', ceiling: true, bug_sha: sha, fix_sha: sha, command: 'false' }] }), 'rows');
  const prior = commit('scripts/hooks/a.py', 'p', 'guarded P');
  const guarded = commit('scripts/hooks/b.py', 'g', 'guarded G');
  git('update-ref', 'refs/remotes/origin/master', guarded);
  const unguardedHead = commit('README.md', 'docs', 'non-guarded PR');
  git('checkout', '-q', '--detach', guarded);
  const guardedHead = commit('scripts/hooks/c.py', 'pr', 'guarded PR');
  const bin = join(cwd, '.bin'); mkdirSync(bin);
  writeFileSync(join(bin, 'gh'), `#!/usr/bin/env node
const a = process.argv.slice(2), map = JSON.parse(process.env.FIXTURE_GH);
if (a[0] !== 'api' || a[1] !== '--paginate' || a[2] !== '--slurp' || !(a[3] in map)) process.exit(2);
console.log(JSON.stringify([map[a[3]]]));
`, { mode: 0o755 });
  const script = resolve(import.meta.dir, '../ratchet/live-freshness.mjs');
  const receipt = head => [{ user: { login: 'EtanHey' }, body: `<!-- ratchet-table: golems-ratchet-live -->\n<!-- ratchet-verdict: ${JSON.stringify({ head, ok: true, real_pass: 1, real_total: 1, bootstrap: false })} -->` }];
  // ageMin: minutes since G merged. P's PR carries a passing receipt.
  const run = ({ scope, ageMin, receiptOnG = false }) => {
    const pull = (number, merge, at) => [{ number, merged_at: new Date(at).toISOString(), base: { ref: 'master' }, merge_commit_sha: merge }];
    const at = Date.now() - ageMin * 60000;
    const gh = { [`repos/EtanHey/golems/commits/${guarded}/pulls`]: pull(42, guarded, at), [`repos/EtanHey/golems/issues/42/comments`]: receiptOnG ? receipt(guarded) : [],
      [`repos/EtanHey/golems/commits/${prior}/pulls`]: pull(41, prior, at - 60000), [`repos/EtanHey/golems/issues/41/comments`]: receipt(prior) };
    const prEnv = scope ? { RATCHET_PR_BASE: guarded, RATCHET_PR_HEAD: scope === 'guarded' ? guardedHead : unguardedHead } : {};
    if (receiptOnG === 'failed') {
      const [current] = gh['repos/EtanHey/golems/issues/42/comments'];
      current.body = current.body.replace('"ok":true', '"ok":false');
      // The current failure must be reported even when prior history is unavailable.
      delete gh['repos/EtanHey/golems/issues/41/comments'];
    }
    const r = spawnSync('node', [script], { cwd, encoding: 'utf8', env: { ...cleanEnv, PATH: `${bin}:${cleanEnv.PATH}`, FIXTURE_GH: JSON.stringify(gh), ...prEnv } });
    return { status: r.status, out: r.stdout + r.stderr };
  };
  return { cwd, root, run, done: () => rmSync(cwd, { recursive: true, force: true }) };
}

test('PR scope gets no grace: a guarded merge 5 min old without its receipt blocks every PR (#1357)', () => {
  const f = freshnessFixture();
  try {
    const graced = f.run({ scope: 'guarded', ageMin: 5 });
    expect(graced.out).not.toContain('PASS (grace)');
    expect(graced.status).toBe(1);
    expect(graced.out).toContain('PR scope: no grace, nothing merges until PR #42');
    expect(graced.out).toContain('post-merge-live.sh --merged-pr 42');
    expect(f.run({ scope: 'guarded', ageMin: 5, receiptOnG: true }).status).toBe(0);
  } finally { f.done(); }
});

test('PR scope has no non-guarded exemption: the latest guarded merge needs its receipt first', () => {
  const f = freshnessFixture();
  try {
    const exempt = f.run({ scope: 'unguarded', ageMin: 300 });
    expect(exempt.out).not.toContain('non-guarded PR exempt');
    expect(exempt.status).toBe(1);
    expect(exempt.out).toContain('missing or stale live receipt');
    expect(f.run({ scope: 'unguarded', ageMin: 5 }).status).toBe(1);
    expect(f.run({ scope: 'unguarded', ageMin: 300, receiptOnG: true }).status).toBe(0);
  } finally { f.done(); }
});

test('without PR scope (master push, hourly schedule) grace is unchanged: PASS inside 120 min, FAIL after', () => {
  const f = freshnessFixture();
  try {
    const master = f.run({ scope: null, ageMin: 5 });
    expect(master.status).toBe(0); expect(master.out).toContain('PASS (grace)');
    const failed = f.run({ scope: null, ageMin: 10, receiptOnG: 'failed' });
    expect(failed.status).toBe(1);
    expect(failed.out).toContain('verdict FAIL');
    expect(f.run({ scope: null, ageMin: 180 }).status).toBe(1);
    expect(f.run({ scope: null, ageMin: 180, receiptOnG: true }).status).toBe(0);
  } finally { f.done(); }
});

test('incomplete PR scope fails closed', () => {
  const f = freshnessFixture();
  try {
    const r = spawnSync('node', [resolve(import.meta.dir, '../ratchet/live-freshness.mjs')], { cwd: f.cwd, encoding: 'utf8', env: { ...cleanEnv, RATCHET_PR_BASE: f.root } });
    expect(r.status).toBe(1); expect(r.stderr).toContain('incomplete PR scope');
    expect(r.stderr).toContain('one command: ' + postMergeCommand('$RATCHET_GUARDED_MERGED_PR'));
  } finally { f.done(); }
});

test('BASE workflow measures only numeric rows, in its own tree and without a token', () => {
  const workflow = parse(readFileSync(resolve(import.meta.dir, '../../.github/workflows/ratchet.yml'), 'utf8'));
  const job = workflow.jobs['ratchet-base'];
  const step = job.steps.find(s => s.name === 'Measure the base');
  const cwd = mkdtempSync(resolve('docs.local/l3-tests/base-env-'));
  const baselineDir = join(cwd, 'base');
  const bin = join(cwd, 'bin');
  const base = 'b'.repeat(40);
  const freshness = JSON.parse(readFileSync(resolve(import.meta.dir, '../ratchet/rows.json'), 'utf8')).rows.find(r => r.id === 'live-tier-freshness');
  const row = { metric: 'fixture', kind: 'unit', runner: 'ci', direction: 'max', ceiling: 9 };
  const rows = { schema: 1, rows: [
    { ...row, id: 'base-environment', command: 'test -z "${GH_TOKEN:-}" && test "$PWD" = "$RUNNER_TEMP/base" && test "$BASE_SHA" = "$FIXTURE_BASE" && echo 7' },
    { ...row, id: 'floor', direction: 'min', ceiling: 1, command: 'echo 2' },
    { ...row, id: 'speed', kind: 'perf', metric: 'latency_p50_ms', repeats: 1, command: 'echo 5' },
    { ...row, id: 'broken', command: 'exit 1' },
    { ...row, id: 'pass-row', direction: 'pass', ceiling: true, command: 'touch "$RUNNER_TEMP/pass-row-ran"' },
    { ...row, id: 'other-machine', runner: 'mac', command: 'echo 3' },
    freshness,
  ] };
  try {
    mkdirSync(bin); mkdirSync(join(baselineDir, 'scripts/ratchet'), { recursive: true });
    for (const file of ['run-rows.mjs', 'python-env.mjs', 'table.mjs']) {
      copyFileSync(resolve(import.meta.dir, '../ratchet', file), join(baselineDir, 'scripts/ratchet', file));
    }
    // Only Git and the package install are stubbed. Any other Git call fails.
    writeFileSync(join(bin, 'git'), `#!/usr/bin/env node
const a = process.argv.slice(2), e = process.env;
if (a[0] === 'ls-tree' && a[1] === e.FIXTURE_BASE && a[3] === 'scripts/ratchet/rows.json') console.log('rows.json');
else if (a[0] === 'show' && a[1] === e.FIXTURE_BASE + ':scripts/ratchet/rows.json') {
  process.stdout.write(require('fs').readFileSync(e.RUNNER_TEMP + '/fixture-rows.json'));
} else if (!(a[0] === 'worktree' && a[1] === 'add' && a[2] === '--detach' && a[3] === e.RUNNER_TEMP + '/base' && a[4] === e.FIXTURE_BASE)) process.exit(2);
`, { mode: 0o755 });
    writeFileSync(join(bin, 'bun'), '#!/bin/sh\n[ "$1" = install ] && [ "$PWD" = "$RUNNER_TEMP/base" ]\n', { mode: 0o755 });
    expect(step.env).toEqual({ BASE_SHA: '${{ github.event.pull_request.base.sha }}' });
    const run = text => {
      rmSync(join(cwd, 'baseline.json'), { force: true });
      writeFileSync(join(cwd, 'fixture-rows.json'), text);
      return spawnSync('bash', ['-c', step.run], { cwd, encoding: 'utf8', timeout: 20000, env: { HOME: cwd,
        PATH: `${bin}:${nodePath}`, RUNNER_TEMP: cwd, BASE_SHA: base, FIXTURE_BASE: base } });
    };
    const shell = run(JSON.stringify(rows));
    expect(shell.stderr).toContain('ratchet row base-environment: exit 0');
    expect(shell.status).toBe(0);
    const results = JSON.parse(readFileSync(join(cwd, 'baseline.json'), 'utf8'));
    expect(results.head_sha).toBe(base); expect(results.runner).toBe('ci');
    expect(results.results).toEqual({ 'base-environment': { value: 7 }, floor: { value: 2 }, speed: { samples: [5], value: 5 } });
    expect(existsSync(join(cwd, 'pass-row-ran'))).toBe(false);
    // A base with no numeric rows still owes a (valid, empty) file. An unreadable one stops the job.
    expect(run(JSON.stringify({ schema: 1, rows: [rows.rows[4]] })).status).toBe(0);
    expect(JSON.parse(readFileSync(join(cwd, 'baseline.json'), 'utf8')).results).toEqual({});
    expect(run('{').status).not.toBe(0);
    expect(existsSync(join(cwd, 'baseline.json'))).toBe(false);
    // The receipt check and its token stay in the required job alone.
    expect(job.if).toBe("github.event_name == 'pull_request'");
    expect(job.permissions).toEqual({ contents: 'read' });
    expect(JSON.stringify(job)).not.toContain('github.token');
    expect(workflow.env?.GH_TOKEN).toBeUndefined();
    expect(workflow.jobs.ratchet.env?.GH_TOKEN).toBeUndefined();
    expect(workflow.permissions).toEqual({ contents: 'read' });
    expect(workflow.on.pull_request_target).toBeUndefined();
  } finally { rmSync(cwd, { recursive: true, force: true }); }
}, 30_000);

test('the required job authenticates its receipt check, keeps head identity and PR scope, and fails on absent/stale receipts', () => {
  const workflow = parse(readFileSync(resolve(import.meta.dir, '../../.github/workflows/ratchet.yml'), 'utf8'));
  const job = workflow.jobs.ratchet;
  const step = job.steps.find(s => s.name === 'Measure live rows');
  const cwd = mkdtempSync(resolve('docs.local/l3-tests/live-env-'));
  const bin = join(cwd, 'bin');
  const base = 'b'.repeat(40), head = 'c'.repeat(40), guarded = 'd'.repeat(40);
  const rows = { schema: 1, rows: [
    { id: 'ruleset-strict', metric: 'live step event scope', kind: 'unit', runner: 'ci', direction: 'pass', ceiling: true,
      command: 'test -n "$GH_TOKEN" && test "$HEAD_SHA" = "$FIXTURE_HEAD" && test "$RATCHET_PR_BASE" = "$FIXTURE_BASE" && test "$RATCHET_PR_HEAD" = "$FIXTURE_HEAD" && test "$RATCHET_LEASE_PR" = 77' },
    JSON.parse(readFileSync(resolve(import.meta.dir, '../ratchet/rows.json'), 'utf8')).rows.find(r => r.id === 'live-tier-freshness'),
  ] };
  try {
    mkdirSync(bin); mkdirSync(join(cwd, 'scripts/ratchet'), { recursive: true }); mkdirSync(join(cwd, 'scripts/hooks'));
    for (const file of ['run-rows.mjs', 'python-env.mjs', 'live-freshness.mjs', 'table.mjs', 'check-comment.mjs', 'guarded-paths.sh', 'guarded-set.mjs']) {
      copyFileSync(resolve(import.meta.dir, '../ratchet', file), join(cwd, 'scripts/ratchet', file));
    }
    copyFileSync(resolve(import.meta.dir, '../hooks/hook-paths.mjs'), join(cwd, 'scripts/hooks/hook-paths.mjs'));
    writeFileSync(join(cwd, 'scripts/ratchet/rows.json'), JSON.stringify(rows));
    // Only Git/GitHub data are stubbed; execute the workflow shell, producer,
    // guarded-path consumer and freshness CLI. Unknown or HEAD-targeted Git calls fail.
    writeFileSync(join(bin, 'git'), `#!/usr/bin/env node
const a = process.argv.slice(2), e = process.env;
const fail = () => process.exit(2);
// guarded-set.mjs: known refs verify; the fixture has no hook manifest, so the static guarded set applies.
if (a[0] === 'rev-parse' && a[1] === '--verify' && [e.FIXTURE_BASE, e.FIXTURE_HEAD, 'origin/master'].map(r => r + '^{commit}').includes(a[3])) process.exit(0);
if (a[0] === 'ls-tree' && a[a.length - 1] === 'scripts/hooks/manifest.json') process.exit(0); // no manifest: static set
if (a[0] === 'log' && a.includes('origin/master')) { console.log(e.FIXTURE_GUARDED); process.exit(0); }
if (a[0] === 'show' && a.includes('--format=%B')) { console.log('ordinary merge'); process.exit(0); }
if (a[0] === 'show' && a[1] === 'origin/master:scripts/ratchet/rows.json') {
  console.log(JSON.stringify({schema: 1, rows: [{id:'live', metric:'live', kind:'real', runner:'live', direction:'pass', ceiling:true, bug_sha:e.FIXTURE_BASE, fix_sha:e.FIXTURE_GUARDED, command:'false'}]})); process.exit(0);
}
if (a[0] === 'rev-list' && a[2] === 'origin/master' && a[3] === '^' + e.FIXTURE_GUARDED + '^') { console.log(e.FIXTURE_GUARDED); process.exit(0); }
fail();
`, { mode: 0o755 });
    writeFileSync(join(bin, 'gh'), `#!/usr/bin/env node
const a = process.argv.slice(2), e = process.env;
if (!e.GH_TOKEN || a[0] !== 'api' || a[1] !== '--paginate' || a[2] !== '--slurp') process.exit(1);
if (a[3] === 'repos/EtanHey/golems/commits/' + e.FIXTURE_GUARDED + '/pulls') {
  console.log(JSON.stringify([[{number:42, merged_at:'2026-10-07T00:00:00Z', base:{ref:'master'}, merge_commit_sha:e.FIXTURE_GUARDED}]]));
} else if (a[3] === 'repos/EtanHey/golems/issues/42/comments') {
  const head = e.FIXTURE_RECEIPT === 'stale' ? e.FIXTURE_BASE : e.FIXTURE_GUARDED;
  const body = '<!-- ratchet-table: golems-ratchet-live -->\\n<!-- ratchet-verdict: ' + JSON.stringify({head, ok:true, real_pass:1, real_total:1, bootstrap:false}) + ' -->';
  console.log(JSON.stringify([e.FIXTURE_RECEIPT === 'missing' ? [] : [{user:{login:'EtanHey'}, body}]]));
} else process.exit(2);
`, { mode: 0o755 });
    const values = { '${{ github.token }}': 'fixture-presence-only', '${{ github.event.pull_request.base.sha }}': base,
      '${{ github.event.pull_request.head.sha }}': head,
      '${{ github.event.pull_request.head.sha || github.sha }}': head, '${{ github.event.pull_request.number }}': '77' };
    const stepEnv = Object.fromEntries(Object.entries(step.env).map(([key, expression]) => {
      expect(Object.hasOwn(values, expression)).toBe(true);
      return [key, values[expression]];
    }));
    // Exclude inherited real credentials/scope: this test never invokes gh auth or live APIs.
    const env = { PATH: nodePath, HOME: cwd };
    const run = (receipt, extra = {}) => {
      rmSync(join(cwd, 'live.json'), { force: true });
      const shell = spawnSync('bash', ['-c', step.run], { cwd, encoding: 'utf8', timeout: 20000, env: { ...env, ...stepEnv,
        PATH: `${bin}:${env.PATH}`, RUNNER_TEMP: cwd, FIXTURE_BASE: base, FIXTURE_HEAD: head,
        FIXTURE_GUARDED: guarded, FIXTURE_RECEIPT: receipt, ...extra } });
      expect(shell.status).toBe(0);
      const results = JSON.parse(readFileSync(join(cwd, 'live.json'), 'utf8'));
      expect(results.head_sha).toBe(head); expect(results.runner).toBe('ci');
      expect(results.results['ruleset-strict'].value).toBe(extra.GH_TOKEN === '' ? false : true);
      return { results, output: shell.stdout + shell.stderr };
    };
    expect(run('fresh').results.results['live-tier-freshness'].value).toBe(true);
    expect(run('fresh', { GH_TOKEN: '' }).results.results['live-tier-freshness'].value).toBe(false);
    for (const receipt of ['missing', 'stale']) {
      const { results, output } = run(receipt);
      expect(results.results['live-tier-freshness'].value).toBe(false);
      expect(output).toContain('missing or stale live receipt');
      expect(evaluate({ rows, baseRows: rows, results, head, runner: 'ci' }).ok).toBe(false);
    }
    // PR scope reaches the receipt check without asking whether the PR is guarded (no exemption).
    expect(run('fresh').output).not.toContain('non-guarded PR exempt');
    expect(step.env.GH_TOKEN).toBe('${{ github.token }}');
  } finally { rmSync(cwd, { recursive: true, force: true }); }
}, 30_000);

// Synthetic guarded history, oldest first. No network or live install.
function batchFixture(count = 3) {
  const now = Date.parse('2026-11-30T00:00:00Z');
  const members = Array.from({ length: count }, (_, i) => ({
    number: 100 + i, body: `Batch: morning ${i + 1}/3`, base: { ref: 'master' },
    merged_at: new Date(now - 60 * 60000 + i * 60000).toISOString(),
    merge_commit_sha: String(i + 1).repeat(40), comments: [],
  }));
  const tip = members.at(-1);
  const extra = { guardedHead: tip.merge_commit_sha, pulls: [tip], comments: [], expectedReal: 2,
    prScope: true, expectedMacReal: 2, now, candidateBody: 'Batch: morning 3/3', batchMembers: members };
  const receipt = (ok = true) => ({ ...pass, body: pass.body.replace(sha, tip.merge_commit_sha).replace('"ok":true', `"ok":${ok}`)
    + '\n<!-- ratchet-batch: ' + JSON.stringify({ id: 'morning', merges: members.map(p => ({ pr: p.number, head: p.merge_commit_sha })) }) + ' -->' });
  const mac = { ...pass, body: receipt().body.split('\n').slice(0, 2).join('\n').replaceAll('golems-ratchet-live', 'golems-ratchet-mac') };
  return { extra, members, receipt, mac };
}
test('batch: the third PR stays green after two declared merges before the tip receipt', () => {
  const { extra } = batchFixture(2);
  expect(checkLiveFreshness(extra).ok).toBe(true);
  expect(checkLiveFreshness(extra).batch).toBe(true);
});
test('batch: fifth merge and invalid declarations fail closed for everyone', () => {
  const { extra } = batchFixture(5);
  expect(checkLiveFreshness(extra).ok).toBe(false);
  for (const candidateBody of ['', 'Batch: other 3/3']) expect(checkLiveFreshness({ ...batchFixture().extra, candidateBody }).ok).toBe(false);
});
test('batch: deadline is first merge plus two hours, for every PR and schedule', () => {
  const { extra } = batchFixture(2);
  for (const prScope of [false, true]) for (const candidateBody of ['', extra.candidateBody]) {
    expect(checkLiveFreshness({ ...extra, now: extra.now + 60 * 60000 + 1, prScope, candidateBody }).ok).toBe(false);
  }
  expect(checkLiveFreshness({ ...extra, now: extra.now + 60 * 60000 }).ok).toBe(true);
});
test('batch: failed receipt goes red for everyone; passing bound tip receipt clears batch', () => {
  const { extra, members, receipt, mac } = batchFixture();
  members[0].comments = [receipt(false)];
  expect(checkLiveFreshness({ ...extra, prScope: false }).ok).toBe(false);
  expect(checkLiveFreshness({ ...extra, comments: [receipt(), mac], prScope: false }).ok).toBe(true);
  members[0].comments = [];
  for (const prScope of [false, true]) {
    expect(checkLiveFreshness({ ...extra, comments: [receipt(false)], prScope }).ok).toBe(false);
    expect(checkLiveFreshness({ ...extra, comments: [receipt(), mac], candidateBody: '', now: extra.now + 200 * 60000, prScope }).ok).toBe(true);
  }
  expect(checkLiveFreshness({ ...extra, comments: [pass], prScope: false }).ok).toBe(true); // stale PASS cannot close the batch, but declared grace remains
});

test('batch declarations reject overflow, duplicates and malformed totals', () => {
  expect(batchDeclaration('description only')).toBeNull();
  expect(batchDeclaration('batch: informal prose')).toBeNull();
  expect(batchDeclaration('Batch: good 1/4')).toEqual({ id: 'good', index: 1, total: 4 });
  for (const body of ['Batch: bad 5/5', 'Batch: bad 3/2', 'Batch: bad 1/0', 'Batch: bad 1/3\nBatch: bad 1/3'])
    expect(() => batchDeclaration(body)).toThrow();
});
test('batch receipt must cover the completed tip exactly; absent or forged coverage cannot clear overdue batch', () => {
  const { extra, receipt } = batchFixture();
  const now = extra.now + 200 * 60000;
  for (const body of [receipt().body.split('\n').slice(0, 2).join('\n'), receipt().body.replace('"pr":100', '"pr":999')])
    expect(checkLiveFreshness({ ...extra, now, comments: [{ ...pass, body }] }).ok).toBe(false);
  const incomplete = batchFixture(2);
  expect(checkLiveFreshness({ ...incomplete.extra, now, comments: [incomplete.receipt()] }).ok).toBe(false);
});

test('r1 admission: duplicate and fifth ordinals are red BEFORE merge', () => {
  for (const count of [1, 3, 4]) {
    const f = batchFixture(count);
    if (count === 4) f.members.forEach((p, i) => p.body = `Batch: morning ${i + 1}/4`);
    for (const candidateBody of [`Batch: morning 1/${count === 4 ? 4 : 3}`, `Batch: morning ${count}/${count === 4 ? 4 : 3}`])
      expect(checkLiveFreshness({ ...f.extra, candidateBody }).ok).toBe(false);
  }
});
test('r1 admission: a closed id cannot be reused BEFORE merge', () => {
  const f = batchFixture();
  expect(checkLiveFreshness({ ...f.extra, comments: [f.receipt(), f.mac], candidateBody: 'Batch: morning 1/3' }).ok).toBe(false);
});
test('r1 closure: live coverage with no tip Mac verdict cannot close', () => {
  const f = batchFixture();
  expect(checkLiveFreshness({ ...f.extra, prScope: false, now: f.extra.now + 200 * 60000, comments: [f.receipt()] }).ok).toBe(false);
});
test('r1 singleton declaration cannot defer Mac rows', () => {
  expect(() => batchDeclaration('Batch: singleton 1/1')).toThrow();
});
test('r1 recovery: abandoned 2/3 stays red until logged short closure and tip Mac pass', () => {
  const f = batchFixture(2), now = f.extra.now + 200 * 60000;
  const coverage = { id: 'morning', merges: f.members.map(p => ({ pr: p.number, head: p.merge_commit_sha })), close_short: 'third member abandoned after review', declared_total: 3 };
  const live = { ...pass, body: f.receipt().body.split('\n').slice(0, 2).join('\n') + '\n<!-- ratchet-batch: ' + JSON.stringify(coverage) + ' -->' };
  const mac = { ...pass, body: f.receipt().body.split('\n').slice(0, 2).join('\n').replaceAll('golems-ratchet-live', 'golems-ratchet-mac') };
  expect(checkLiveFreshness({ ...f.extra, now, prScope: false }).ok).toBe(false);
  expect(checkLiveFreshness({ ...f.extra, now, prScope: false, comments: [live] }).ok).toBe(false);
  expect(checkLiveFreshness({ ...f.extra, now, prScope: false, expectedMacReal: 2, comments: [live, mac] }).ok).toBe(true);
});

test('r1 admission: historical closed id stays reserved after a later ordinary merge', () => {
  expect(check([pass], { prScope: true, candidateBody: 'Batch: old-id 1/3', usedBatchIds: ['old-id'] }).ok).toBe(false);
  expect(check([pass], { prScope: true, candidateBody: 'Batch: fresh-id 1/3', usedBatchIds: ['old-id'] }).ok).toBe(true);
  expect(check([pass], { prScope: true, candidateBody: 'Batch: fresh-id 2/3' }).ok).toBe(false);
  expect(check([pass], { prScope: true, candidateBody: 'Batch: fresh-id 1/3', candidateGuarded: false }).ok).toBe(false);
});
test('r1 prose: lowercase batch line cannot turn ordinary receipt red', () => {
  expect(check([pass], { pulls: [{ ...pulls[0], body: 'batch: ordinary prose' }] }).ok).toBe(true);
});

for (const ordinal of [1, 2]) test(`r2 forgotten Batch commit line at member ${ordinal} fails closed`, () => {
  const f = batchFixture(ordinal), d = { id: 'morning', index: ordinal, total: 3 };
  f.members.at(-1).batchMismatch = { pr: d, commit: null };
  const result = checkLiveFreshness({ ...f.extra, prScope: false });
  expect(result.ok).toBe(false);
  expect(result.reason).toContain('Batch declaration disagreement');
});

test('r2 disagreement recovery must record both declarations plus reason and both tip verdicts', () => {
  const f = batchFixture(2);
  f.members[1].batchMismatch = { pr: {id:'morning',index:2,total:3}, commit:null };
  const metadata = { id:'morning', merges:f.members.map(p=>({pr:p.number,head:p.merge_commit_sha})),
    declaration_mismatches:[{pr:101,head:f.members[1].merge_commit_sha,pr_batch:f.members[1].batchMismatch.pr,commit_batch:null}],
    close_short:'forgotten middle line',declared_total:3 };
  const live = { ...pass, body:f.receipt().body.split('\n').slice(0,2).join('\n')+'\n<!-- ratchet-batch: '+JSON.stringify(metadata)+' -->' };
  expect(checkLiveFreshness({...f.extra,prScope:false,comments:[live,f.mac]}).ok).toBe(true);
  for(const key of ['declaration_mismatches','close_short']) {
    const broken={...metadata}; delete broken[key];
    const bad={...live,body:live.body.replace(JSON.stringify(metadata),JSON.stringify(broken))};
    expect(checkLiveFreshness({...f.extra,prScope:false,comments:[bad,f.mac]}).ok).toBe(false);
  }
});

test('r2 binding rejects a missing PR-body line or different committed declaration', () => {
  for(const [prBody, mergeBody] of [['', 'Batch: morning 1/3'], ['Batch: morning 1/3', 'Batch: other 1/3']]) {
    const f=batchFixture(1);
    const tip=bindMergedPull({...f.members[0],body:prBody},mergeBody);
    const result=checkLiveFreshness({...f.extra,pulls:[tip],batchMembers:[tip],prScope:false});
    expect(result.ok).toBe(false); expect(result.reason).toContain('Batch declaration disagreement');
  }
});
