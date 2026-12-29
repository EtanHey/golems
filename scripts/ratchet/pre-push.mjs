#!/usr/bin/env node
import { spawnSync } from 'node:child_process';
import { appendFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { homedir, hostname } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { machineHost } from '../hooks/machine-host.mjs';
import { pythonFor, runRows } from './run-rows.mjs';
import { baseRowsAt, evaluate, olderThanLine, parseRows, renderTable } from './table.mjs';

const root = process.cwd();
const quote = s => `'${s.replaceAll("'", "'\\''")}'`;
function run(cmd, args, cwd = root) {
  return spawnSync(cmd, args, { cwd, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
}
function git(args) {
  const r = run('git', args);
  if (r.status !== 0) throw new Error(`git ${args.join(' ')}: ${r.stderr || r.error}`);
  return r.stdout.trim();
}
const hint = reason => console.log(`ratchet: Mac rows not run here (${reason}); on the M4 run scripts/ratchet/local-run.sh --pr <N> after opening/pushing the PR`);

function measure(cwd, head, base, pr) {
  const rowsPath = join(cwd, 'scripts/ratchet/rows.json');
  const rows = parseRows(JSON.parse(readFileSync(rowsPath, 'utf8')));
  // Direction is judged against the commit the branch starts from, so only the branch's own changes can loosen.
  const start = git(['merge-base', base, head]);
  const baseRows = baseRowsAt(rowsPath, start);
  const own = new Set([...rows.rows, ...(baseRows?.rows ?? [])].map(r => r.id));
  const behind = start === base ? [] : (baseRowsAt(rowsPath, base)?.rows ?? []).filter(r => !own.has(r.id)).map(r => r.id);
  if (behind.length) console.log(`ratchet: your branch is behind master and lacks ${behind.length} new row${behind.length === 1 ? '' : 's'} (${behind.join(', ')}); merge origin/master before the PR`);
  const started = Date.now();
  // Freshness observes master, not this push. Bound its network wait; keep its measured line.
  const measured = { ...rows, rows: rows.rows.map(r => r.id === 'live-tier-freshness' ? { ...r, timeout_s: 15 } : r) };
  const previous = { RATCHET_PR_BASE: process.env.RATCHET_PR_BASE, RATCHET_PR_HEAD: process.env.RATCHET_PR_HEAD };
  let results, evaluation;
  const assess = results => evaluate({ rows, baseRows, bootstrap: !baseRows, results, head, runner: 'ci', prBody: pr?.body ?? '' });
  const blockingRows = evaluation => evaluation.rows.filter(r => r.id !== 'live-tier-freshness' && !['PASS', 'WARN'].includes(r.status));
  try {
    Object.assign(process.env, { RATCHET_PR_BASE: base, RATCHET_PR_HEAD: head });
    const firstRuns = new Map();
    const log = (line, r) => {
      console.log(line); if (r.status !== 0) process.stderr.write(`${r.stdout ?? ''}${r.stderr ?? ''}`);
    };
    // One interpreter for the first run and its retry: a retry subset must not resolve differently.
    const python = pythonFor(measured, 'ci');
    results = runRows({ rows: measured, head, cwd, runner: 'ci', python, log: (line, r, id) => {
      // Keep the last sample of the first attempt, including a failed sample.
      firstRuns.set(id, r); log(line, r);
    } });
    evaluation = assess(results);
    // A row that could not start for want of a tool would not start on a retry either.
    const failed = blockingRows(evaluation).filter(r => !r.missingTool);
    if (failed.length) {
      const retry = runRows({ rows: { ...measured, rows: measured.rows.filter(r => failed.some(f => f.id === r.id)) },
        head, cwd, runner: 'ci', python, log });
      // Missing measurements on retry must replace, never retain, the first measurement.
      for (const row of failed) delete results.results[row.id];
      Object.assign(results.results, retry.results);
      evaluation = assess(results);
      for (const row of failed) {
        if (!evaluation.rows.some(r => r.id === row.id && ['PASS', 'WARN'].includes(r.status))) continue;
        const first = firstRuns.get(row.id);
        // FLK-L's writer is inline in prepush-touched.mjs; keep its exact fields and tail policy.
        const ledger = join(homedir(), '.golems/prepush-flakes.jsonl');
        const tail = [first.stdout, first.stderr].filter(Boolean).join('\n').trimEnd().split('\n').slice(-40).join('\n');
        mkdirSync(dirname(ledger), { recursive: true });
        appendFileSync(ledger, JSON.stringify({ ts: new Date().toISOString(), repo: root,
          head_sha: head, command: row.command, first_exit: first.status > 0 ? first.status : 1,
          first_tail: tail, host: hostname(), row: row.id }) + '\n');
        console.log(`ratchet: FLAKE ${row.id} failed then passed on retry; logged`);
      }
    }
  } finally {
    for (const [key, value] of Object.entries(previous)) if (value === undefined) delete process.env[key]; else process.env[key] = value;
  }
  console.log(renderTable(evaluation, { marker: 'golems-ratchet-prepush', title: 'Local CI rows (live-tier-freshness informational)' }));
  console.log(`ratchet: CI rows measured in ${((Date.now() - started) / 1000).toFixed(2)}s`);
  const where = cwd === root ? `local command: cd ${quote(cwd)} &&` : `from a clean checkout of ${head} run:`;
  const blocked = blockingRows(evaluation).map(row => row.missingTool
    ? `ratchet: BLOCKED ${row.id} ${row.status} ${row.missingTool}: ${row.detail}`
    : `ratchet: BLOCKED ${row.id} ${row.status}; ${where} ${row.command}`);
  for (const r of evaluation.loosened.filter(r => !r.ruled)) {
    blocked.push(`ratchet: BLOCKED ${r.id} loosened (${r.reason}); restore it as it was at ${start.slice(0, 9)}, or rule it with a line "ratchet-loosen: ${r.id} <why>" in the PR body`);
  }
  if (!evaluation.rows.length) blocked.push('ratchet: BLOCKED rows.json selects no CI rows; restore the CI rows in scripts/ratchet/rows.json');
  if (blocked.length) throw Object.assign(new Error('CI ratchet failed before push'), { blocked });
  console.log('ratchet: local CI gate PASS (live-tier-freshness informational)');
}

function mac(cwd, head, pr) {
  if (process.env.GOLEMS_PREPUSH_RATCHET === '0') {
    console.error('ratchet: WARNING GOLEMS_PREPUSH_RATCHET=0 skips Mac rows ONLY (CI rows still required)');
    // Use the existing tmp-block hook bypass ledger and its record shape; never silently skip.
    const ledger = (process.env.TMP_BLOCK_LEDGER || '~/.claude/logs/tmp-block-ledger.jsonl').replace(/^~(?=\/)/, homedir());
    mkdirSync(dirname(ledger), { recursive: true });
    appendFileSync(ledger, JSON.stringify({ ts: new Date().toISOString(), tool: 'pre-push', targets: [],
      session_id: process.env.CODEX_THREAD_ID ?? '', cwd, hatch: 'GOLEMS_PREPUSH_RATCHET=0', command: `local-run.sh --pr ${pr?.number ?? '<N>'} --head ${head}` }) + '\n');
    hint('explicit logged bypass'); return;
  }
  if (machineHost() !== 'mbp') { hint('not the M4 receipt host'); return; }
  if (!pr) { hint('no open PR or gh unavailable'); return; }
  const tools = ['gh', 'python3', 'bun', 'ssh-keygen', 'chflags'];
  const missing = tools.filter(t => run('sh', ['-c', `command -v ${t}`]).status !== 0);
  if (missing.length) { hint(`missing tools: ${missing.join(', ')}`); return; }
  const r = spawnSync('bash', [join(cwd, 'scripts/ratchet/local-run.sh'), '--pr', String(pr.number), '--head', head], { cwd, stdio: 'inherit' });
  if (r.status === 75) throw Object.assign(new Error(`Mac rows NOT RUN for ${head}`), { exitCode: 75,
    blocked: ['ratchet: BLOCKED mac-rows NOT RUN: the wait for a heavy slot ran out (its place and holder are named above). No row failed; push again later'] });
  if (r.status !== 0) throw Object.assign(new Error(`Mac rows failed for ${head}`),
    { blocked: [`ratchet: BLOCKED mac-rows FAIL (exit ${r.status}); run scripts/ratchet/local-run.sh --pr ${pr.number} --head ${head}`] });
}

try {
  const phase = process.argv[2];
  if (process.argv.length !== 3 || !['--ci', '--mac'].includes(phase)) throw new Error('use --ci or --mac');
  const updates = (process.env.GOLEMS_PREPUSH_UPDATES ?? '').trim().split('\n').filter(Boolean);
  for (const line of updates) {
    const fields = line.trim().split(/\s+/);
    if (fields.length !== 4 || !/^[0-9a-f]{40,64}$/.test(fields[1])) throw new Error('malformed pre-push ref update');
    const [, head, remoteRef] = fields;
    if (/^0+$/.test(head)) continue;
    const base = git(['rev-parse', '--verify', 'origin/master^{commit}']);
    const guarded = run('bash', ['scripts/ratchet/guarded-paths.sh', base, head]);
    process.stdout.write(guarded.stdout ?? '');
    if (guarded.status === 1) continue;
    if (guarded.status !== 0) throw new Error(guarded.stderr || 'cannot determine guarded paths');
    const branch = remoteRef.startsWith('refs/heads/') ? remoteRef.slice(11) : null;
    let pr = null;
    if (branch) {
      const r = run('gh', ['pr', 'list', '--head', branch, '--state', 'open', '--json', 'number,headRefName,state,isCrossRepository,body']);
      if (r.status === 0) {
        const matches = JSON.parse(r.stdout).filter(found => found.state === 'OPEN' &&
          found.headRefName === branch && found.isCrossRepository === false);
        if (matches.length > 1) {
          const message = `${branch} has multiple open PRs (${matches.map(p => '#' + p.number).join(', ')})`;
          if (phase === '--mac') throw new Error(`${message}. Make the Mac table manually for one of them with scripts/ratchet/local-run.sh --pr <number>`);
          console.log(`ratchet: ${message}. Checking CI rows without a PR body.`);
        } else pr = matches[0] ?? null;
      }
    }
    let scratch = null, added = false, cwd = root;
    try {
      if (git(['rev-parse', 'HEAD']) !== head || git(['status', '--porcelain'])) {
        const parent = resolve('docs.local/prepush-ratchet'); mkdirSync(parent, { recursive: true });
        scratch = mkdtempSync(join(parent, 'head-')); cwd = join(scratch, 'tree');
        git(['worktree', 'add', '--detach', cwd, head]);
        added = true;
        const installed = run('bun', ['install', '--frozen-lockfile', '--ignore-scripts'], cwd);
        if (installed.status !== 0) throw new Error(`candidate dependencies: ${installed.stderr}`);
      }
      // Asked in both phases, so that the CI rows are not measured for a push that cannot pass.
      const older = pr && process.env.GOLEMS_PREPUSH_RATCHET !== '0' && machineHost() === 'mbp' && olderThanLine(cwd);
      if (older) throw Object.assign(new Error(`Mac rows cannot run for ${head}`), { blocked: [`ratchet: BLOCKED mac-rows ${older}`] });
      if (phase === '--ci') measure(cwd, head, base, pr);
      else mac(cwd, head, pr);
    } finally {
      if (scratch) {
        const removed = added ? run('git', ['worktree', 'remove', cwd]) : { status: 0 };
        if (removed.status === 0) rmSync(scratch, { recursive: true, force: true });
        else { console.error(`ratchet: cleanup failed; retained ${cwd}: ${removed.stderr}`); process.exitCode = 1; }
      }
    }
  }
} catch (error) {
  // The causes come last, one line each, so a long table cannot bury them.
  if (error.blocked) console.error([`ratchet: ${error.message}`, ...error.blocked].join('\n'));
  else console.error(`ratchet: BLOCKED push: ${error.message}`);
  process.exitCode = error.exitCode ?? 1;
}
