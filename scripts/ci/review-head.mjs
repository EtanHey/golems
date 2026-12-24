#!/usr/bin/env node
// Agents share one GitHub account. This catches missing, stale and same-vendor
// reviews, but cannot prove who wrote a comment.
// A PR can edit the workflow itself, so installed merge-preflight decides the merge.
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { parseRecord, visibleText } from './pr-loop-record.mjs';

function vendor(name) {
  const id = name.split('/')[0].toLowerCase();
  return [
    ['codex', 'openai', 'gpt', 'chatgpt'],
    ['claude', 'anthropic', 'claude-code'],
    ['cursor', 'grok', 'grok-build', 'xai'],
    ['gemini', 'google', 'antigravity'],
  ].find(group => group.includes(id))?.[0];
}

const unreadable = 'Could not read all PR comments, so restore comment access and retry.';
const verdict = /^Review-verdict: (APPROVE|CHANGES|LEAD-CHECK) head=([a-fA-F\d]{40}) reviewer=([\w.+-]+\/[\w.+-]+) round=([12])$/;

function parseComment(body) {
  const [first, ...rest] = body.split(/\r?\n/);
  if (!first.startsWith('Review-verdict:')) return null;
  const match = verdict.exec(first.trimEnd());
  if (!match || rest.some(line => line.startsWith('Review-verdict:'))) return { invalid: true };
  const [, kind, head, reviewer, round] = match;
  return { kind, head: head.toLowerCase(), reviewer, round };
}

const allowance = /^Same-vendor-allowance: pr=([1-9]\d*) allowed-by=(?:owner|orc) evidence=(\S+) reason=(.*)$/;
const refusal = /^Vendor-refusal: pr=([1-9]\d*) vendor=([\w-]+) category=[\w-]+$/;
const placeholders = ['', 'placeholder', 'reason', 'text', 'none', 'n/a'];

// A same-vendor review needs one allowance line for this PR, linked to the other vendor's refusal
// of this PR's diff. Return a corrective sentence, or null when the allowance holds.
// It cannot prove who allowed it (see the header).
function allowanceProblem(body, comments, implementer) {
  const lines = visibleText(body).split('\n').filter(line => line.startsWith('Same-vendor-allowance:'));
  if (!lines.length) return 'The reviewer shares the implementer’s vendor, so route an independent review.';
  if (lines.length > 1) return 'Keep exactly one Same-vendor-allowance line in the PR body.';
  const match = allowance.exec(lines[0].trimEnd());
  if (!match) return 'Write the Same-vendor-allowance line as pr=<N> allowed-by=<owner|orc> evidence=<URL> reason=<text>.';
  const [, pr, evidence] = match;
  const reason = match[3].trim();
  if (placeholders.includes(reason.toLowerCase()) || /^(?:<.*>|\[.*\]|\.+)$|^(?:todo|tbd)(?![a-z\d])/i.test(reason))
    return 'Give a real reason on the Same-vendor-allowance line.';
  // Both callers fetch this PR's comments only, so a link found among them names this PR.
  const comment = comments.find(entry => entry?.html_url === evidence);
  if (!comment) return 'Link the Same-vendor-allowance evidence to a Vendor-refusal comment on this PR.';
  if (!evidence.startsWith(`https://github.com/EtanHey/golems/pull/${pr}#issuecomment-`))
    return 'The Same-vendor-allowance names another PR, so get one for this PR.';
  if (!['OWNER', 'COLLABORATOR'].includes(comment.author_association))
    return 'Ask the owner or a collaborator to post the Vendor-refusal comment.';
  const refused = refusal.exec(String(comment.body).split(/\r?\n/)[0]);
  if (!refused) return 'Start the evidence comment with Vendor-refusal: pr=<N> vendor=<vendor> category=<word>.';
  if (refused[1] !== pr) return 'The Vendor-refusal names another PR, so link a refusal of this PR’s own diff.';
  const refuser = vendor(refused[2]);
  if (!refuser) return 'Unknown vendor in Vendor-refusal, so name a recognized vendor.';
  if (refuser === implementer) return 'The Vendor-refusal must come from a vendor other than the implementer’s.';
  return null;
}

// Return a corrective sentence on failure, null on success. Git is injected for replay.
export function reviewHead({ body, comments, head, base, author }, compare) {
  if (author === 'dependabot[bot]') return null;
  const record = parseRecord(body ?? '');
  if (!record) return 'Add one valid Loop-record line to the PR body.';
  const { reviewer, round } = record;
  if (reviewer === 'none') return 'Name a reviewer in the Loop-record after independent review.';
  if (Number(round) === 0) return 'Complete at least one independent review round and update the Loop-record.';
  if (!['1', '2'].includes(round)) return 'Record only one or two inner rounds and have the lead verify final fixes after round two.';
  const implementer = record.vendor === 'automation' ? 'automation' : vendor(record.vendor);
  const reviewerVendor = vendor(reviewer);
  if (!implementer || !reviewerVendor) return 'Unknown vendor in Loop-record, so use a recognized implementer and reviewer.';
  if (!Array.isArray(comments)) return unreadable;
  if (implementer === reviewerVendor) {
    const problem = allowanceProblem(body, comments, implementer);
    if (problem) return problem;
  }
  const history = [];
  for (const comment of comments) {
    if (typeof comment?.body !== 'string' || typeof comment.author_association !== 'string' ||
        !Number.isFinite(Date.parse(comment.created_at))) return unreadable;
    if (!['OWNER', 'COLLABORATOR'].includes(comment.author_association)) continue;
    const entry = parseComment(comment.body);
    if (entry) history.push({ ...entry, time: Date.parse(comment.created_at) });
  }
  history.sort((a, b) => a.time - b.time);
  const latest = history.at(-1);
  if (!latest) return 'Ask the owner or a collaborator to post Review-verdict as the first line of a comment.';
  if (latest.invalid) return 'Post exactly one valid Review-verdict line per comment.';
  if (latest.kind === 'CHANGES') return 'Resolve the latest CHANGES and obtain a fresh verdict.';
  if (latest.round !== round) return 'Match the verdict round to the inner round in the Loop-record.';
  let reviewed = latest;
  if (latest.kind === 'LEAD-CHECK') {
    reviewed = history.findLast(entry => entry.kind !== 'LEAD-CHECK');
    if (round !== '2' || reviewed?.kind !== 'CHANGES' || reviewed.round !== '2')
      return 'Use LEAD-CHECK only after the reviewer posts round 2 CHANGES.';
  }
  if (reviewed.reviewer !== reviewer) return 'Get a verdict from the reviewer named in the Loop-record.';
  try {
    return compare(base, head, latest.head, reviewed.head);
  } catch {
    return 'Git could not compare the commits, so get a fresh review of the current head.';
  }
}

function compareTrees(base, head, checked, reviewed) {
  if (![base, head, checked, reviewed].every(sha => /^[a-f\d]{40}$/.test(sha))) throw Error('Invalid revision');
  const git = (...args) => execFileSync('git', args, {
    encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'],
  }).trim();
  for (const sha of new Set([reviewed, checked])) git('cat-file', '-e', sha + '^{commit}');
  // Compare what each commit would land on the current base, even if their histories differ.
  const baseTree = git('rev-parse', '--verify', base + '^{tree}');
  try {
    const landed = git('merge-tree', '--write-tree', base, head);
    if (landed === baseTree)
      return 'The PR change is empty, so add the intended change before review.';
    const expected = git('merge-tree', '--write-tree', base, checked);
    return landed === expected ? null : 'The PR diff changed after verification, so request review of the current head.';
  } catch (error) {
    if (error.status === 1) return 'The checked commit or PR head conflicts with the base, so resolve it and obtain a fresh verdict.';
    throw error;
  }
}

if (process.argv[1] && existsSync(process.argv[1]) && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  let error;
  try {
    const input = JSON.parse(readFileSync(0, 'utf8'));
    error = reviewHead(input, compareTrees);
  } catch {
    error = unreadable;
  }
  if (error) {
    console.error(error);
    process.exitCode = 1;
  } else console.log('OK review-head');
}
