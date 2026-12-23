#!/usr/bin/env node
// Agents share one GitHub account. This catches missing, stale and same-vendor
// reviews, but cannot prove who wrote a comment.
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { parseRecord } from './pr-loop-record.mjs';

function vendor(name) {
  const id = name.split('/')[0].toLowerCase();
  return new Map([['openai', 'codex'], ['anthropic', 'claude'], ['cursor', 'grok']]).get(id) ?? id;
}

const unreadable = 'Could not read all PR comments, so restore comment access and retry.';
const verdict = /^Review-verdict: (APPROVE|CHANGES|LEAD-CHECK) head=([a-fA-F\d]{40}) reviewer=([\w.+-]+\/[\w.+-]+) round=([12])$/;

function parseComment(body) {
  let fence;
  const lines = [];
  for (const line of body.split(/\r?\n/)) {
    if (fence) {
      if (fence.test(line)) fence = undefined;
      continue;
    }
    const marker = /^ {0,3}(`{3,}|~{3,})/.exec(line)?.[1];
    if (/^\s*<!--/.test(line) && !line.includes('-->')) {
      fence = /-->/;
    } else if (/^\s*<(pre|code|blockquote)\b/i.test(line)) {
      const tag = line.match(/^\s*<(\w+)/)[1];
      const close = new RegExp(`</${tag}>`, 'i');
      if (!close.test(line)) fence = close;
    } else if (marker) {
      fence = new RegExp(`^ {0,3}${marker[0]}{${marker.length},}\\s*$`);
    } else if (line.startsWith('Review-verdict:')) {
      lines.push(line.trimEnd());
    }
  }
  if (!lines.length) return null;
  const match = lines.length === 1 && verdict.exec(lines[0]);
  if (!match) return { invalid: true };
  const [, kind, head, reviewer, round] = match;
  return { kind, head: head.toLowerCase(), reviewer, round };
}

// Return a corrective sentence on failure, null on success. Git is injected for replay.
export function reviewHead({ body, comments, head, base, author }, diff) {
  if (author === 'dependabot[bot]') return null;
  const record = parseRecord(body ?? '');
  if (!record) return 'Add one valid Loop-record line to the PR body.';
  const { reviewer, round } = record;
  if (reviewer === 'none') return 'Name a reviewer in the Loop-record after independent review.';
  if (Number(round) === 0) return 'Complete at least one independent review round and update the Loop-record.';
  if (!['1', '2'].includes(round)) return 'Record only one or two inner rounds and have the lead verify final fixes after round two.';
  if (vendor(record.vendor) === vendor(reviewer)) return 'The reviewer shares the implementer’s vendor, so route an independent review.';
  if (!Array.isArray(comments)) return unreadable;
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
  if (!latest) return 'Ask the owner or a collaborator to post a Review-verdict line.';
  if (latest.invalid) return 'Post exactly one valid Review-verdict line per comment.';
  if (latest.kind === 'CHANGES') return 'Resolve the latest CHANGES and obtain a fresh verdict.';
  if (latest.round !== round) return 'Match the verdict round to the inner round in the Loop-record.';
  let reviewed = latest;
  if (latest.kind === 'LEAD-CHECK') {
    reviewed = history.at(-2);
    if (round !== '2' || reviewed?.kind !== 'CHANGES' || reviewed.round !== '2')
      return 'Use LEAD-CHECK only after the reviewer posts round 2 CHANGES.';
    if (latest.head !== head) return 'Repeat the lead check at the exact current head.';
  }
  if (reviewed.reviewer !== reviewer) return 'Get a verdict from the reviewer named in the Loop-record.';
  try {
    const current = diff(base, head);
    const previous = diff(base, reviewed.head);
    if (latest.kind === 'APPROVE' && !current.equals(previous))
      return 'The PR diff changed after approval, so request review of the current head.';
  } catch {
    return 'Git could not compare the commits, so fetch the base and reviewed PR history and retry.';
  }
  return null;
}

function diff(base, head) {
  if (![base, head].every(sha => /^[a-f\d]{40}$/.test(sha))) throw Error('Invalid revision');
  return execFileSync('git', ['diff', '--binary', '--full-index', '--no-renames', '--no-ext-diff',
    '--no-textconv', '--ignore-submodules=none', '--no-color', '--merge-base', base, head, '--'],
    { maxBuffer: 128 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] });
}

if (process.argv[1] && existsSync(process.argv[1]) && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  let error;
  try {
    const input = JSON.parse(readFileSync(0, 'utf8'));
    error = reviewHead(input, diff);
  } catch {
    error = unreadable;
  }
  if (error) {
    console.error(error);
    process.exitCode = 1;
  } else console.log('OK review-head');
}
