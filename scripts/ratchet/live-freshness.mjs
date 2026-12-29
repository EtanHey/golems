#!/usr/bin/env node
// CI watches the lead-run tier: latest guarded merge on master needs its live PASS receipt.
// AIDEV-NOTE: PR scope (RATCHET_PR_BASE/RATCHET_PR_HEAD, the PR-time ratchet row) is the merge gate: no non-guarded
// exemption and no implicit grace (explicit declared batches are bounded below), so no PR merges while the latest guarded master merge lacks its receipt (golems #1348/#1357,
// docs/architecture/merge-gate.md). Grace stays only for master pushes and the hourly alert.
import { spawnSync } from 'node:child_process';
import { existsSync, realpathSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { checkVerdict } from './check-comment.mjs';
import { parseRows, findSticky, readVerdict, expectedReporting } from './table.mjs';
import { guardedPrefixes, manifestsAt, firstGuardedChange } from './guarded-set.mjs';
export const GRACE_MINUTES = 120;
// Body declarations are deliberately literal and unique; malformed/duplicate lines fail closed.
export function batchDeclaration(body = '') {
  const lines = String(body ?? '').split('\n').filter(line => /^Batch:/.test(line));
  if (!lines.length) return null;
  const match = lines.length === 1 && /^Batch: ([a-zA-Z0-9][a-zA-Z0-9._-]{0,63}) ([1-4])\/([2-4])$/.exec(lines[0].trimEnd());
  if (!match || +match[2] > +match[3]) throw new Error('invalid Batch declaration (expected Batch: id n/total, 2 <= total <= 4)');
  return { id: match[1], index: +match[2], total: +match[3] };
}
// Keep both sources: disagreement never grants grace, but can be explicitly receipted at the actual tip.
export function bindMergedPull(pr, mergeBody) {
  const fromPR = batchDeclaration(pr.body), fromCommit = batchDeclaration(mergeBody);
  const batchMismatch = JSON.stringify(fromPR) === JSON.stringify(fromCommit) ? null : { pr: fromPR, commit: fromCommit };
  return { ...pr, prBody: pr.body, mergeBody,
    body: batchMismatch && fromPR ? pr.body : mergeBody, batchMismatch };
}
export function batchCoverage(id, members) {
  const coverage = { id, merges: members.map(p => ({ pr: p.number, head: p.merge_commit_sha })) };
  const mismatches = members.filter(p => p.batchMismatch).map(p => ({ pr: p.number, head: p.merge_commit_sha, pr_batch: p.batchMismatch.pr, commit_batch: p.batchMismatch.commit }));
  if (mismatches.length) coverage.declaration_mismatches = mismatches;
  return coverage;
}
export function batchReceipt(body) {
  const lines = String(body ?? '').split('\n').filter(l => l.startsWith('<!-- ratchet-batch: '));
  try { return lines.length === 1 ? JSON.parse(lines[0].slice(20, -4)) : null; } catch { return null; }
}
// The history comes from first-parent guarded commits, never from a PR search ordered by update time.
export function loadBatchMembers(pr, guardedAt, api) {
  const declaration = batchDeclaration(pr.body);
  if (!declaration) return [];
  const members = [{ ...pr, comments: api(`issues/${pr.number}/comments`) }];
  let head = pr.merge_commit_sha;
  for (let index = declaration.index - 1; index > 0; index--) {
    head = guardedAt(`${head}^1`);
    const previous = api(`commits/${head}/pulls`).find(p => p.merged_at && p.base?.ref === 'master' && p.merge_commit_sha === head);
    if (!previous) throw new Error('batch guarded history has no merged master PR');
    members.unshift({ ...previous, comments: api(`issues/${previous.number}/comments`) });
  }
  // Reject reuse/overflow immediately preceding ordinal 1 (including a relabeled fifth merge).
  head = guardedAt(`${head}^1`);
  if (head) {
    const previous = api(`commits/${head}/pulls`).find(p => p.merged_at && p.base?.ref === 'master' && p.merge_commit_sha === head);
    if (batchDeclaration(previous?.body)?.id === declaration.id) throw new Error('batch id reused or more than four guarded merges');
  }
  return members;
}
function liveSticky(comments) {
  return findSticky(comments, 'golems-ratchet-live', ['EtanHey']);
}
export function checkLiveFreshness({ guardedHead, pulls, comments, expectedReal, allowedHeads = [guardedHead], expectedReportOnly = [], now = Date.now(), prior, prScope = false, candidateBody = '', batchMembers = [], expectedMacReal = 0, expectedMacReportOnly = [], usedBatchIds = [], candidateGuarded = true }) {
  const pr = pulls.find(p => p.merged_at && p.base?.ref === 'master' && p.merge_commit_sha === guardedHead);
  if (!pr) return { ok: false, reason: 'latest guarded commit has no merged master PR' };
  if (!Number.isSafeInteger(expectedReal) || expectedReal < 1) return { ok: false, reason: 'master has no real live rows' };
  const validate = (receiptComments, heads) => {
    const receipt = readVerdict(liveSticky(receiptComments)?.body ?? '', 'golems-ratchet-live');
    if (!receipt || !heads.includes(receipt.head)) return { ok: false, reason: 'missing or stale live receipt for latest guarded master merge' };
    return checkVerdict({ comments: receiptComments, marker: 'golems-ratchet-live', head: receipt.head,
      expectedReal, expectedReportOnly, now, authors: ['EtanHey'], baseHasRows: true });
  };
  const result = validate(comments, allowedHeads);
  try {
    const candidate = prScope ? batchDeclaration(candidateBody) : null;
    if (candidate && !candidateGuarded) return { ok: false, reason: 'batch members must touch guarded paths' };
    const admitNew = () => {
      if (candidate && (candidate.index !== 1 || usedBatchIds.includes(candidate.id)))
        return { ok: false, reason: 'new batch must start at 1 with an unused id' };
      return result;
    };
    const declaration = batchDeclaration(pr.body);
    if (declaration) {
      const fail = reason => ({ ok: false, reason: `batch ${declaration.id}: ${reason}` });
      if (!batchMembers.length || batchMembers.length > 4 || batchMembers.length !== declaration.index
        || batchMembers.at(-1).merge_commit_sha !== guardedHead) return fail('invalid guarded merge history');
      let failed = false;
      for (let i = 0; i < batchMembers.length; i++) {
        const member = batchMembers[i], d = batchDeclaration(member.body);
        if (!d || d.id !== declaration.id || d.total !== declaration.total || d.index !== i + 1
          || !member.merged_at || member.base?.ref !== 'master') return fail('inconsistent guarded merge declarations');
        const verdict = readVerdict(findSticky(member.comments ?? [], 'golems-ratchet-live', ['EtanHey'])?.body ?? '', 'golems-ratchet-live');
        if (verdict?.ok === false) failed = true;
      }
      const sticky = findSticky(comments, 'golems-ratchet-live', ['EtanHey']);
      if (readVerdict(sticky?.body ?? '', 'golems-ratchet-live')?.ok === false) failed = true;
      if (readVerdict(findSticky(comments, 'golems-ratchet-mac', ['EtanHey'])?.body ?? '', 'golems-ratchet-mac')?.ok === false) failed = true;
      const coverage = batchReceipt(sticky?.body);
      const expectedCoverage = batchCoverage(declaration.id, batchMembers);
      const mismatch = batchMembers.some(p => p.batchMismatch);
      const short = typeof coverage?.close_short === 'string' && coverage.close_short.trim().length > 0
        && coverage.declared_total === declaration.total && (declaration.index < declaration.total || mismatch);
      const covered = JSON.stringify(coverage && { id: coverage.id, merges: coverage.merges })
        === JSON.stringify({ id: expectedCoverage.id, merges: expectedCoverage.merges })
        && JSON.stringify(coverage?.declaration_mismatches ?? []) === JSON.stringify(expectedCoverage.declaration_mismatches ?? []);
      const mac = expectedMacReal > 0 && checkVerdict({ comments, marker: 'golems-ratchet-mac', head: guardedHead,
        expectedReal: expectedMacReal, expectedReportOnly: expectedMacReportOnly, now, authors: ['EtanHey'], baseHasRows: true }).ok;
      if (result.ok && (mismatch ? short : declaration.index === declaration.total || short) && covered && mac) {
        if (candidate?.id === declaration.id) return fail('closed batch id cannot be reused');
        return admitNew();
      }
      if (mismatch) return fail('Batch declaration disagreement between PR body and merge commit; recover with --batch ' + declaration.id + ' --close-short \"<reason>\"');
      if (failed) return fail('failed receipt blocks everyone');
      const age = now - Date.parse(batchMembers[0].merged_at);
      if (!Number.isFinite(age) || age < 0 || age > GRACE_MINUTES * 60000) return fail('tip receipt overdue; blocks everyone');
      if (!prScope || (candidate?.id === declaration.id && candidate.total === declaration.total
        && candidate.index === batchMembers.length + 1 && candidate.index <= declaration.total))
        return { ok: true, batch: true, reason: `batch ${declaration.id}: ${batchMembers.length}/${declaration.total} guarded merges; tip receipt due within 120 min of first merge` };
      return fail('only the next declared ordinal may merge before the tip receipt');
    }
    if (result.ok) return admitNew();
  } catch (error) { return { ok: false, reason: error.message }; }
  if (result.ok) return result;
  if (prScope) return { ...result, reason: `${result.reason}; PR scope: no grace, nothing merges until PR #${pr.number}'s receipt passes: ${postMergeCommand(pr.number)}` };
  const age = (now - Date.parse(pr.merged_at)) / 60000;
  if (prior && !liveSticky(comments) && age >= 0 && age <= GRACE_MINUTES
    && prior.pulls.some(p => p.merged_at && p.base?.ref === 'master' && p.merge_commit_sha === prior.guardedHead)) {
    const previous = validate(prior.comments, prior.allowedHeads ?? [prior.guardedHead]);
    if (previous.ok) return { ok: true, grace: true, reason: `${guardedHead.slice(0, 8)} merged ${Math.floor(age)} min ago, no receipt yet; accepted ${prior.guardedHead.slice(0, 8)} receipt; one command: ${postMergeCommand(pr.number)}; or manually: ${recoveryCommand(pr.number)}` };
  }
  return result;
}
function run(binary, args) {
  const result = spawnSync(binary, args, { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, timeout: 60000 });
  if (result.status !== 0) throw new Error(`${binary} ${args[0]} failed: ${result.stderr || result.error || result.signal}`);
  return result.stdout.trim();
}
export function recoveryCommand(mergedPR, leasePR) {
  const lease = /^\d+$/.test(String(leasePR ?? '')) ? leasePR : '"$(gh pr view --repo EtanHey/golems --json number -q .number)"';
  return `RATCHET_SKILL_CONFIG="$HOME/.golems/ratchet/installed-skills.json" "$HOME/Gits/golems/scripts/ratchet/live-rows.sh" --merged-pr ${mergedPR} --lease-pr ${lease} --lease-repo "$PWD"`;
}
export function postMergeCommand(mergedPR) {
  return `scripts/ratchet/post-merge-live.sh --merged-pr ${mergedPR} --lease-pr <your open PR>`;
}
export function main() {
  let mergedPR;
  const recovery = () => console.error(`Lead: one command: ${postMergeCommand(mergedPR ?? '$RATCHET_GUARDED_MERGED_PR')}\nor manually: ${recoveryCommand(mergedPR ?? '$RATCHET_GUARDED_MERGED_PR', process.env.RATCHET_LEASE_PR)}`);
  try {
    // PR scope gates every PR, guarded or not; only declared batches get bounded grace: the merge gate. Master pushes and schedules keep grace.
    const prScope = Boolean(process.env.RATCHET_PR_BASE || process.env.RATCHET_PR_HEAD);
    if (prScope && (!process.env.RATCHET_PR_BASE || !process.env.RATCHET_PR_HEAD)) throw new Error('incomplete PR scope');
    // The same guarded set as guarded-paths.sh (guarded-set.mjs: static + hook-loaded dirs, from master's manifest).
    // Candidate-only changes do not invalidate live.
    const guardedAt = ref => run('git', ['log', '--first-parent', '-1', '--format=%H', ref, '--',
      ...guardedPrefixes(manifestsAt([ref]))]);
    const guardedHead = guardedAt('origin/master');
    if (!/^[0-9a-f]{40}$/.test(guardedHead)) throw new Error('no guarded master commit');
    // master's rows are the base side: before this lands they may carry the previous parity policy.
    const rows = parseRows(JSON.parse(run('git', ['show', 'origin/master:scripts/ratchet/rows.json'])), { base: true });
    const expectedReal = rows.rows.filter(r => r.runner === 'live' && r.kind === 'real').length;
    const api = path => JSON.parse(run('gh', ['api', '--paginate', '--slurp', `repos/EtanHey/golems/${path}`])).flat()
      .map(p => path.startsWith('commits/') && p.merged_at && p.base?.ref === 'master'
        ? bindMergedPull(p, run('git', ['show', '-s', '--format=%B', p.merge_commit_sha])) : p);
    const pulls = api(`commits/${guardedHead}/pulls`);
    const pr = pulls.find(p => p.merged_at && p.base?.ref === 'master' && p.merge_commit_sha === guardedHead);
    mergedPR = pr?.number;
    const comments = pr ? api(`issues/${pr.number}/comments`) : [];
    const allowedHeads = run('git', ['rev-list', '--first-parent', 'origin/master', `^${guardedHead}^`]).split('\n');
    const batchMembers = loadBatchMembers(pr ?? {}, guardedAt, api);
    const candidateBody = prScope && (batchMembers.length || process.env.RATCHET_BATCH_ADMISSION)
      ? (api(`commits/${process.env.RATCHET_PR_HEAD}/pulls`).find(p => p.head?.sha === process.env.RATCHET_PR_HEAD && p.state === 'open'
        && (!process.env.RATCHET_BATCH_PR || String(p.number) === process.env.RATCHET_BATCH_PR))?.body ?? '') : '';
    const candidate = batchDeclaration(candidateBody);
    const usedBatchIds = candidate ? run('git', ['log', '--first-parent', '--format=%B', 'origin/master'])
      .split('\n').filter(l => l.startsWith('Batch:')).flatMap(l => { try { return [batchDeclaration(l)?.id]; } catch { return []; } }) : [];
    const candidateGuarded = !candidate || Boolean(firstGuardedChange(process.env.RATCHET_PR_BASE, process.env.RATCHET_PR_HEAD));
    const expectedMacReal = rows.rows.filter(r => r.runner === 'mac' && r.kind === 'real').length;
    let result = checkLiveFreshness({ guardedHead, pulls, comments, expectedReal, allowedHeads,
      expectedReportOnly: expectedReporting(rows, 'live'), prScope, batchMembers, candidateBody, usedBatchIds, candidateGuarded, expectedMacReal, expectedMacReportOnly: expectedReporting(rows, 'mac') });
    const age = (Date.now() - Date.parse(pr?.merged_at)) / 60000;
    if (!batchMembers.length && !prScope && !result.ok && !liveSticky(comments) && age >= 0 && age <= GRACE_MINUTES) {
      const previousHead = guardedAt(`${guardedHead}^1`);
      if (previousHead) {
        const previousPulls = api(`commits/${previousHead}/pulls`);
        const previousPR = previousPulls.find(p => p.merged_at && p.base?.ref === 'master' && p.merge_commit_sha === previousHead);
        const prior = { guardedHead: previousHead, pulls: previousPulls,
          comments: previousPR ? api(`issues/${previousPR.number}/comments`) : [],
          allowedHeads: run('git', ['rev-list', '--first-parent', `${guardedHead}^1`, `^${previousHead}^`]).split('\n') };
        result = checkLiveFreshness({ guardedHead, pulls, comments, expectedReal, allowedHeads,
          expectedReportOnly: expectedReporting(rows, 'live'), prior });
      }
    }
    console.log(`live-tier freshness ${guardedHead.slice(0, 8)}: ${result.grace ? 'PASS (grace)' : result.ok ? 'PASS' : 'FAIL'}: ${result.reason}`);
    if (!result.ok) recovery();
    return result.ok ? 0 : 1;
  } catch (error) {
    console.error(`live-tier freshness FAIL: ${error.message}`);
    recovery();
    return 1;
  }
}
if (process.argv[1] && existsSync(process.argv[1]) && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) process.exitCode = main();
