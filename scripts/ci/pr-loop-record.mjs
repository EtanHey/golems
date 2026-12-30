#!/usr/bin/env node
// PR prose is data: passed through env, never interpolated into a shell command.
import { pathToFileURL } from 'node:url';
import { existsSync, realpathSync } from 'node:fs';

// Drop HTML comments and fenced code so an unfilled template or a quoted example never passes.
// One walk in document order: inside a fence only its closing fence counts, inside a comment only
// `-->`. Where Markdown could read a `<!--` either way, the rest of the text is not visible.
// Shared from here because ratchet.yml copies only this file beside review-head.mjs.
export function visibleText(markdown) {
  const out = [];
  let fence = null;
  let comment = false;
  let openSpan = false; // a backtick run without its partner on the line may be a multi-line code span
  for (const line of markdown.replace(/\r\n?/g, '\n').split('\n')) {
    const marker = !comment && line.match(/^ {0,3}(`{3,}(?=[^`]*$)|~{3,})/);
    if (fence) {
      if (marker && marker[1][0] === fence[0] && marker[1].length >= fence.length && !line.slice(marker[0].length).trim()) fence = null;
      continue;
    }
    if (marker) { fence = marker[1]; openSpan = false; continue; }
    if (!line.trim()) openSpan = false;
    let text = '';
    let at = 0;
    if (comment) {
      const end = line.indexOf('-->');
      if (end < 0) continue;
      comment = false;
      at = end + 3;
    }
    const token = /\\.|`+|<!--/g;
    token.lastIndex = at;
    for (let match; (match = token.exec(line));) {
      if (match[0][0] === '`') {
        const close = [...line.slice(token.lastIndex).matchAll(/`+/g)].find(run => run[0].length === match[0].length);
        if (!close) { openSpan = true; continue; }
        const end = token.lastIndex + close.index + close[0].length;
        if (openSpan && line.slice(match.index, end).includes('<!--')) return out.join('\n');
        token.lastIndex = end;
      } else if (match[0] === '<!--') {
        text += line.slice(at, match.index);
        const end = line.indexOf('-->', match.index + 2);
        if (end < 0) {
          // Only a comment that starts its line surely runs on past it.
          if (openSpan || !/^ {0,3}$/.test(line.slice(0, match.index))) return out.join('\n');
          comment = true;
          break;
        }
        at = token.lastIndex = end + 3;
      }
    }
    out.push(comment ? text : text + line.slice(at));
  }
  return out.join('\n');
}

// Every reader goes through here, so the record is read from the visible text only.
export function recordLines(body) {
  return visibleText(body).split('\n').filter(line => /^Loop-record:/.test(line));
}

export function parseRecord(body) {
  const lines = recordLines(body);
  const token = '[A-Za-z0-9][A-Za-z0-9._+-]*';
  const record = new RegExp(`^Loop-record: implementer=(?<vendor>${token})/${token}/${token} reviewer=(?<reviewer>${token}/${token}|none) rounds=(?<round>[0-9]+)/[0-9]+ defects=[0-9]+ role=(?:lead|worker)$`);
  return lines.length === 1 ? record.exec(lines[0].trimEnd())?.groups : undefined;
}

if (process.argv[1] && existsSync(process.argv[1]) && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  const { PR_BODY = '', PR_AUTHOR = '' } = process.env;
  if (PR_AUTHOR === 'dependabot[bot]') {
    console.log('Loop-record: Dependabot exempt');
  } else if (!parseRecord(PR_BODY)) {
    console.error(!recordLines(PR_BODY).length
      ? 'missing Loop-record: add the pr-loop PR-body template with observed values'
      : 'malformed Loop-record: require exactly one line with implementer=vendor/model/effort reviewer=vendor/model|none rounds=inner/remote defects=n role=lead|worker');
    process.exitCode = 1;
  } else {
    console.log('Loop-record: valid');
  }
}
