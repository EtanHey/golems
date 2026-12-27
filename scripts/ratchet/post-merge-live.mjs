import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, writeFileSync, rmdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { isAbsolute, resolve } from 'node:path';
const root = fileURLToPath(new URL('../../', import.meta.url));
// How a child ended, always concrete: with stdio inherited stderr is null, so name the exit code or signal.
function outcome(r) { return r.error ? r.error.message : r.signal ? `signal ${r.signal}` : `exit ${r.status}`; }
function run(binary, args, options = {}) {
  const r = spawnSync(binary, args, { encoding: 'utf8', cwd: root, ...options });
  if (r.status !== 0) {
    const stderr = (r.stderr ?? '').trim();
    throw new Error(`${binary} failed (${outcome(r)})${stderr ? ': ' + stderr : ''}`);
  }
  return (r.stdout ?? '').trim();
}
const lastLine = text => (text ?? '').trim().split('\n').at(-1) ?? '';
// The one failure that keeps its exit code, 75: a wait for a heavy slot ran out, so that stage did not start.
const notRun = message => Object.assign(new Error(message), { exitCode: 75 });
const sleep = ms => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
const POLL_MS = 30_000;
// AIDEV-NOTE: the release sync-m1.py will download for hooks-live HEAD (the commit the rows measure): tag
// v<UTC commit date>-<sha7> with its 3 assets, the same version live-rows.sh computes for --sync-m1.
function liveTarget() {
  const common = run('git', ['-C', root, 'rev-parse', '--git-common-dir']);
  const main = resolve(isAbsolute(common) ? common : resolve(root, common), '..');
  const head = run('git', ['-C', resolve(main, '.worktrees/hooks-live'), 'rev-parse', 'HEAD']);
  const time = run('git', ['-C', main, 'show', '-s', '--format=%ct', head]);
  if (!/^[0-9a-f]{40}$/.test(head) || !/^\d+$/.test(time)) throw new Error(`cannot read hooks-live HEAD and its commit time (got ${head} ${time})`);
  const version = new Date(Number(time) * 1000).toISOString().slice(0, 10).replaceAll('-', '.') + '-' + head.slice(0, 7);
  return { head, version, tag: 'v' + version };
}
// One bounded look: the gh call gets only the time left before the deadline, and an answer arriving at or after
// the deadline is rejected even when it says ready (closed #1397 r1: an unbounded gh call outran the wait).
function releaseCheck({ tag, version }, deadline) {
  const left = deadline - Date.now();
  if (left <= 0) return 'deadline reached';
  const r = spawnSync('gh', ['release', 'view', tag, '--repo', 'EtanHey/golems', '--json', 'isDraft,assets'],
    { encoding: 'utf8', cwd: root, timeout: left, killSignal: 'SIGKILL' });
  if (Date.now() >= deadline) return `gh release view did not answer before the deadline (${outcome(r)})`;
  if (r.status !== 0) return `gh release view failed (${outcome(r)})${(r.stderr ?? '').trim() ? ': ' + r.stderr.trim() : ''}`;
  let release;
  try { release = JSON.parse(r.stdout); } catch { return 'gh release view returned invalid JSON'; }
  if (release.isDraft !== false) return 'release is a draft';
  const uploaded = new Set((release.assets ?? []).filter(a => a.state === 'uploaded').map(a => a.name));
  const missing = [`golems-${version}.tar.gz`, 'SHA256SUMS', 'MANIFEST.json'].filter(name => !uploaded.has(name));
  return missing.length ? `assets not uploaded: ${missing.join(', ')}` : null;
}
function shellQuote(value) {
  return /^[A-Za-z0-9@%+=:,./_-]+$/.test(value) ? value : `'${String(value).replaceAll("'", `'\\''`)}'`;
}
function replayCommand(options) {
  const parts = ['scripts/ratchet/post-merge-live.sh'];
  for (const flag of ['--merged-pr', '--batch', '--lease-pr', '--lease-repo', '--release-wait-min', '--no-sync-m1', '--close-short']) {
    if (options[flag]) parts.push(flag, shellQuote(options[flag]));
  }
  return parts.join(' ');
}
// The parity row's local version is installed_release(Path.home())['version'] (HOME/.golems/release.json).
// Missing (no file) and unreadable are different failures; both stop the receipt.
function readM4InstalledVersion() {
  const r = spawnSync('python3', ['-B', root + 'scripts/ratchet/installed-skills.py', '--installed-release'],
    { encoding: 'utf8', cwd: root });
  const stderr = (r.stderr ?? '').trim();
  const version = (r.stdout ?? '').trim();
  if (r.status !== 0 || !version || version.includes('\n')) return { ok: false, missing: /release\.json missing/.test(stderr) };
  return { ok: true, version };
}
function waitForRelease(target, minutes) {
  const deadline = Date.now() + minutes * 60_000;
  let last;
  for (let first = true; ; first = false) {
    const why = releaseCheck(target, deadline);
    if (why === null) { console.log(`post-merge-live: release ${target.tag} published for ${target.head.slice(0, 8)}`); return; }
    if (why !== 'deadline reached') last = why; // report the last real answer, not the empty final slot
    const left = deadline - Date.now();
    if (left <= 0) throw new Error(`release ${target.tag} for ${target.head.slice(0, 8)} not published after ${minutes} min (last check: ${last ?? why})`);
    if (first) console.log(`post-merge-live: waiting up to ${minutes} min for release ${target.tag} (${why})`);
    sleep(Math.min(POLL_MS, left));
  }
}
try {
  const options = {};
  const args = process.argv.slice(2);
  for (let i = 0; i < args.length; i += 2) {
    if (!['--merged-pr', '--lease-pr', '--lease-repo', '--release-wait-min', '--no-sync-m1', '--batch', '--close-short'].includes(args[i]) || !args[i + 1]?.trim()) {
      throw new Error('expected (--merged-pr N | --batch id) --lease-pr N [--lease-repo path] [--release-wait-min M] [--no-sync-m1 "<why>"]');
    }
    options[args[i]] = args[i + 1];
  }
  // AIDEV-NOTE: never auto-pick a lease. A borrowed branch that moves mid-receipt denies the token (#1007,
  // FV3 TLA+ LiveReceiptIsolated). Fail closed before any side effect; see docs/architecture/post-merge-live-lease.md.
  // Order: arguments -> lease lookup and validation (read-only gh/git) -> hook install/status ->
  // M1 authorization unless skipped -> M4 release check and wait only for authorized sync -> live rows.
  // The hook install changes the machine, so it runs only after a valid lease exists.
  if (!options['--lease-pr']) throw new Error('--lease-pr is required: pass an open PR you own and will not push during the receipt '
    + '(usage: post-merge-live.sh --merged-pr N --lease-pr <your PR> [--lease-repo <its clean worktree>]; '
    + 'see docs/architecture/post-merge-live-lease.md)');
  if (!options['--merged-pr'] && !options['--batch']) throw new Error('--merged-pr or --batch is required');
  if ((options['--merged-pr'] && !/^[1-9]\d*$/.test(options['--merged-pr'])) || !/^[1-9]\d*$/.test(options['--lease-pr'] ?? '')) throw new Error('PR numbers must be positive integers');
  const releaseWaitMin = Number(options['--release-wait-min'] ?? 15);
  if (!/^\d+(\.\d+)?$/.test(options['--release-wait-min'] ?? '15') || !(releaseWaitMin > 0)) throw new Error('--release-wait-min must be a positive number of minutes');
  if (options['--close-short'] && !options['--batch']) throw new Error('--close-short requires --batch');
  let batch, batchTools;
  const readBatch = () => {
    run('git', ['fetch', 'origin', 'master']);
    const api = path => JSON.parse(run('gh', ['api', '--paginate', '--slurp', `repos/EtanHey/golems/${path}`])).flat()
      .map(p => path.startsWith('commits/') && p.merged_at && p.base?.ref === 'master'
        ? batchTools.bindMergedPull(p, run('git', ['show', '-s', '--format=%B', p.merge_commit_sha])) : p);
    const guardedAt = ref => run('git', ['log', '--first-parent', '-1', '--format=%H', ref, '--',
      ...batchTools.guardedPrefixes(batchTools.manifestsAt([ref]))]);
    const head = guardedAt('origin/master');
    const tip = api(`commits/${head}/pulls`).find(p => p.merged_at && p.base?.ref === 'master' && p.merge_commit_sha === head);
    const d = batchTools.batchDeclaration(tip?.body);
    if (!d || d.id !== options['--batch']) throw new Error('--batch must name the latest guarded batch');
    if (d.index !== d.total && !options['--close-short']) throw new Error('incomplete batch: pass --close-short "<reason>" to close at its actual tip');
    const members = batchTools.loadBatchMembers(tip, guardedAt, api);
    if (members.length !== d.index || members.some((p, i) => {
      const m = batchTools.batchDeclaration(p.body);
      return m?.id !== d.id || m.total !== d.total || m.index !== i + 1;
    })) throw new Error('inconsistent batch history');
    const mismatch = members.some(p => p.batchMismatch);
    if (mismatch && !options['--close-short']) throw new Error('Batch declaration disagreement: use --batch ' + d.id + ' --close-short "<reason>"');
    if (options['--close-short'] && d.index === d.total && !mismatch) throw new Error('--close-short requires an incomplete or mismatched batch');
    const coverage = batchTools.batchCoverage(d.id, members);
    if (options['--close-short']) Object.assign(coverage, { close_short: options['--close-short'], declared_total: d.total });
    return { tip, members, coverage };
  };
  if (options['--batch']) {
    batchTools = { ...await import('./live-freshness.mjs'), ...await import('./guarded-set.mjs'), ...await import('./table.mjs'), ...await import('./check-comment.mjs') };
    batch = readBatch();
    if (options['--merged-pr'] && String(batch.tip.number) !== options['--merged-pr']) throw new Error('--merged-pr is not the batch tip');
    options['--merged-pr'] = String(batch.tip.number);
    console.log(`post-merge-live: batch ${JSON.stringify(batch.coverage)}`);
  }
  const pulls = JSON.parse(run('gh', ['pr', 'list', '--repo', 'EtanHey/golems', '--state', 'open', '--limit', '1000', '--json', 'number,headRefName,headRefOid']));
  const trees = run('git', ['worktree', 'list', '--porcelain', '-z']).split('\0\0').map(block => {
    const fields = Object.fromEntries(block.split('\0').filter(Boolean).map(line => { const i = line.indexOf(' '); return [line.slice(0, i), line.slice(i + 1)]; }));
    return fields;
  });
  let lease;
  for (const tree of trees) {
    if (!tree.worktree || (options['--lease-repo'] && tree.worktree !== options['--lease-repo'])) continue;
    const pr = pulls.find(p => tree.branch === 'refs/heads/' + p.headRefName && tree.HEAD === p.headRefOid && String(p.number) === options['--lease-pr']);
    if (pr && run('git', ['-C', tree.worktree, 'rev-parse', 'HEAD']) === pr.headRefOid
      && run('git', ['-C', tree.worktree, 'status', '--porcelain']) === '') { lease = { pr, tree }; break; }
  }
  if (!lease) throw new Error(`no valid lease: PR #${options['--lease-pr']} must be OPEN with a clean local worktree on its branch at its exact head`);
  if (!batch) {
    const target = JSON.parse(run('gh', ['api', `repos/EtanHey/golems/pulls/${options['--merged-pr']}`]));
    if (target.body !== null && typeof target.body !== 'string') throw new Error('cannot read merged PR body');
    const { batchDeclaration } = await import('./live-freshness.mjs');
    const declaration = batchDeclaration(target.body);
    const committed = target.merged_at && batchDeclaration(run('git', ['show', '-s', '--format=%B', target.merge_commit_sha]));
    if (declaration || committed) throw new Error('normal --merged-pr receipt refuses a declared batch; use --batch ' + (declaration ?? committed).id + ' [--close-short "<reason>"]');
  }
  if (batch) {
    // Reuse the real scratch-HOME producer at the immutable guarded tip, with our open PR only
    // as its lease. Instrument provenance is checked independently of the installed artifacts.
    const rows = batchTools.parseRows(JSON.parse(run('git', ['show', `${batch.tip.merge_commit_sha}:scripts/ratchet/rows.json`])), { base: true });
    const expectedReal = rows.rows.filter(r => r.runner === 'mac' && r.kind === 'real').length;
    if (expectedReal < 1) throw new Error('batch tip has no real Mac rows');
    mkdirSync(root + 'docs.local/batch-receipts', { recursive: true });
    const evidence = mkdtempSync(root + 'docs.local/batch-receipts/run-');
    writeFileSync(evidence + '/pr-body.md', batch.members.map(p => p.prBody ?? p.body).join('\n\n'));
    writeFileSync(evidence + '/coverage.json', JSON.stringify(batch.coverage, null, 2) + '\n');
    const common = run('git', ['rev-parse', '--git-common-dir']);
    const main = resolve(isAbsolute(common) ? common : resolve(root, common), '..');
    mkdirSync(resolve(main, '.worktrees'), { recursive: true });
    const slot = mkdtempSync(resolve(main, '.worktrees/batch-mac-'));
    const checkout = resolve(slot, 'tip');
    const tip = batch.tip.merge_commit_sha;
    const assertTip = () => {
      if (run('git', ['-C', checkout, 'rev-parse', 'HEAD']) !== tip
        || run('git', ['-C', checkout, 'status', '--porcelain']) !== '') throw new Error('batch Mac rows checkout must be clean at guarded tip');
      const branch = spawnSync('git', ['-C', checkout, 'symbolic-ref', '-q', 'HEAD'], { encoding: 'utf8' });
      if (branch.status !== 1) throw new Error('batch Mac rows checkout must be detached');
    };
    let mac;
    run('git', ['worktree', 'add', '--detach', checkout, tip]);
    try {
      assertTip();
      const older = batchTools.olderThanLine(checkout);
      if (older) throw new Error(`batch Mac rows at ${tip}: ${older}`);
      mac = spawnSync('bash', [checkout + '/scripts/ratchet/local-run.sh', '--pr', String(lease.pr.number),
        '--install', tip, '--batch-tip', tip, '--pr-body-file', evidence + '/pr-body.md'],
        { cwd: checkout, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
      writeFileSync(evidence + '/mac.log', (mac.stdout ?? '') + (mac.stderr ?? ''));
      assertTip(); // no verdict may survive a dirty/moved instrument checkout
    } finally {
      // No force: refuse removal if a row dirtied the checkout. Preserve the failure and exact path.
      run('git', ['worktree', 'remove', checkout]);
      rmdirSync(slot);
      console.log(`post-merge-live: removed Mac instrument worktree ${checkout}`);
    }
    if (mac.status === 75) throw notRun(`batch Mac rows NOT RUN and nothing posted: ${lastLine(mac.stderr)}; ${evidence}/mac.log`);
    const marker = '<!-- ratchet-table: golems-ratchet-mac -->';
    const start = (mac.stdout ?? '').indexOf(marker);
    const end = (mac.stdout ?? '').indexOf('<!-- ratchet-table-end: golems-ratchet-mac -->', start);
    const body = start < 0 || end < 0 ? '' : mac.stdout.slice(start, end).trim();
    const verdict = batchTools.checkVerdict({ comments: [{ user: { login: 'EtanHey' }, body }],
      marker: 'golems-ratchet-mac', head: batch.tip.merge_commit_sha, expectedReal,
      expectedReportOnly: batchTools.expectedReporting(rows, 'mac'), authors: ['EtanHey'], baseHasRows: true });
    if (body) batchTools.upsertComment({ repo: 'EtanHey/golems', pr: batch.tip.number,
      marker: 'golems-ratchet-mac', author: 'EtanHey', body });
    if (mac.status !== 0 || !verdict.ok) throw new Error(`batch Mac rows failed (${outcome(mac)}): ${verdict.reason}; ${evidence}/mac.log`);
    if (JSON.stringify(readBatch().coverage) !== JSON.stringify(batch.coverage)) throw new Error('batch moved during Mac rows');
    console.log(`post-merge-live: batch Mac rows PASS at ${batch.tip.merge_commit_sha}; ${evidence}/mac.log`);
  }
  const install = spawnSync('bash', [root + 'scripts/hooks/install-hooks.sh', '--host', 'mbp', '--update', '--apply'], { cwd: root, stdio: 'inherit' });
  if (install.status === 75) throw notRun('hooks NOT INSTALLED and no live receipt posted (the Mac table of a batch is posted before this): the wait for a heavy slot ran out (its place and holder are named above); run this again later');
  if (install.status !== 0) throw new Error(`bash failed (${outcome(install)})`);
  const hookStatus = spawnSync('bash', [root + 'scripts/hooks/install-hooks.sh', '--host', 'mbp', '--status'],
    { encoding: 'utf8', cwd: root });
  if ((hookStatus.stdout ?? '').split('\n').some(line => line.includes('codex wiring=') && /\btrust=missing\b/.test(line))) {
    console.log('post-merge-live: BLOCKED — Codex hook trust missing (new or changed hook definitions).');
    console.log('Owner step (Etan, on this Mac): open plain `codex` (no --profile), run /hooks, approve the changed definitions.');
    console.log(`Then re-run: ${replayCommand(options)}`);
    console.log("No receipt posted, so live-freshness's grace window still applies.");
    process.exit(3);
  }
  // AIDEV-NOTE: a failing live row still posts its receipt (verdict ok:false) before live-rows.sh exits non-zero, and it can
  // also die before posting (exit 2). Either way the receipt URL, freshness and retention still run, then we exit non-zero.
  const findSticky = () => JSON.parse(run('gh', ['api', '--paginate', '--slurp', `repos/EtanHey/golems/issues/${options['--merged-pr']}/comments`])).flat()
    .find(c => c.user?.login === 'EtanHey' && c.body?.split('\n')[0] === '<!-- ratchet-table: golems-ratchet-live -->');
  // Attribution by the sticky's own identity, never by clock (Codex r1 #1368): a retry that dies before posting must not claim it.
  let before; try { before = findSticky() ?? null; } catch { before = undefined; }
  // AIDEV-NOTE: the M1 side belongs to sync-m1.py (Etan #32 standing authorization, verify, back up, install, marker);
  // this script only asks for it. Never create or fake the authorization file.
  const syncArgs = [];
  if (options['--no-sync-m1']) {
    console.log(`post-merge-live: M1 sync skipped (--no-sync-m1): ${options['--no-sync-m1']}`);
    syncArgs.push('--no-sync-m1');
  } else {
    const auth = spawnSync('python3', ['-B', root + 'scripts/ratchet/sync-m1.py', '--check-authorization'], { encoding: 'utf8', cwd: root });
    if (auth.status === 0) {
      // Only sync moves the M1 to the target. Read-only parity compares the two existing installs.
      // Check the M4 against the same hooks-live snapshot we wait for before requesting the sync.
      const releaseTarget = liveTarget();
      const installed = readM4InstalledVersion();
      const rerun = replayCommand(options);
      if (!installed.ok) {
        const why = installed.missing ? 'missing' : 'unreadable';
        throw new Error(`M4 release.json is ${why}. Install ${releaseTarget.version} on the M4, then rerun: ${rerun}`);
      }
      if (installed.version !== releaseTarget.version) {
        throw new Error(`M4 release.json is ${installed.version}, receipt target is ${releaseTarget.version}. Install ${releaseTarget.version} on the M4, then rerun: ${rerun}`);
      }
      waitForRelease(releaseTarget, releaseWaitMin);
      syncArgs.push('--sync-m1');
    } else {
      console.log('M1 sync not authorized (Etan #32): parity may fail after a skill-touching merge'
        + (auth.status === 1 ? '' : ` (authorization check ${outcome(auth)})`));
    }
  }
  if (batch && JSON.stringify(readBatch().coverage) !== JSON.stringify(batch.coverage)) throw new Error('batch moved before rows');
  const rows = spawnSync('bash', [root + 'scripts/ratchet/live-rows.sh', '--merged-pr', options['--merged-pr'], '--lease-pr', String(lease.pr.number), '--lease-repo', lease.tree.worktree, ...syncArgs],
    { cwd: root, stdio: 'inherit', env: { ...process.env, RATCHET_SKILL_CONFIG: process.env.HOME + '/.golems/ratchet/installed-skills.json' } });
  const rowsFailed = rows.status !== 0;
  if (batch) {
    if (JSON.stringify(readBatch().coverage) !== JSON.stringify(batch.coverage)) throw new Error('batch moved during receipt; coverage not recorded');
    const sticky = findSticky();
    const changed = sticky && before !== undefined && (before === null || sticky.id !== before.id || sticky.updated_at !== before.updated_at);
    if (!changed) throw new Error('batch run posted no attributable receipt; coverage not recorded');
    const body = sticky.body.split('\n').filter(l => !l.startsWith('<!-- ratchet-batch: ')).join('\n')
      + '\n<!-- ratchet-batch: ' + JSON.stringify(batch.coverage) + ' -->';
    run('gh', ['api', '--method', 'PATCH', `repos/EtanHey/golems/issues/comments/${sticky.id}`, '--input', '-'],
      { input: JSON.stringify({ body }) });
  }

  let receipt;
  try {
    const sticky = findSticky();
    if (!rowsFailed && !sticky?.html_url) throw new Error('posted live comment URL missing');
    const changed = sticky?.html_url && (before === null || sticky.id !== before?.id || sticky.updated_at !== before?.updated_at);
    if (!rowsFailed || (changed && before !== undefined)) receipt = `receipt posted: ${sticky.html_url}`;
    else if (changed) receipt = `receipt ${sticky.html_url} (cannot tell if this run posted it: pre-run lookup failed)`;
    else receipt = sticky?.html_url ? `no receipt posted by this run (last receipt ${sticky.html_url}, updated ${sticky.updated_at ?? 'unknown'})` : 'no receipt posted';
  } catch (error) {
    if (!rowsFailed) throw error;
    receipt = `receipt lookup failed: ${error.message}`;
  }
  console.log(rowsFailed ? receipt : receipt.slice('receipt posted: '.length));
  const freshness = spawnSync('node', [root + 'scripts/ratchet/live-freshness.mjs'], { cwd: root, encoding: 'utf8' });
  const freshLine = lastLine(freshness.stdout) || `no output (${outcome(freshness)})`;
  console.log(freshLine);
  // AIDEV-NOTE: ratchet-run retention runs HERE (master's code, after a merge), never in local-run.sh: the pre-push hook executes
  // a candidate branch's local-run.sh, so a destructive step there ran from an unmerged branch (R14 incident, 2026-11-02).
  // A refusal only warns; the receipt is already posted.
  const prune = root + 'scripts/ratchet/prune-runs.mjs';
  if (existsSync(prune)) {
    const pruned = spawnSync('node', [prune, '--apply'], { cwd: root, encoding: 'utf8' });
    console.log(lastLine(pruned.stdout));
    if (pruned.status !== 0) console.error(`post-merge-live: retention refused (non-fatal): ${(pruned.stderr ?? '').trim() || outcome(pruned)}`);
  }
  if (rowsFailed) throw new Error(`live rows FAILED (${outcome(rows)}); ${receipt}; freshness: ${freshLine}`);
  if (freshness.status !== 0) throw new Error(`freshness failed (${outcome(freshness)}): ${(freshness.stderr ?? '').trim() || freshLine}`);
} catch (error) { console.error(`post-merge-live: ${error.message}`); process.exitCode = error.exitCode ?? 1; }
