#!/usr/bin/env node
// PR prose is data: passed through env, never interpolated into a shell command.
import { pathToFileURL } from 'node:url';
import { existsSync, realpathSync } from 'node:fs';

export function parseRecord(body) {
  const lines = body.split(/\r?\n/).filter(line => /^Loop-record:/.test(line));
  const token = '[A-Za-z0-9][A-Za-z0-9._+-]*';
  const record = new RegExp(`^Loop-record: implementer=(?<vendor>${token})/${token}/${token} reviewer=(?<reviewer>${token}/${token}|none) rounds=(?<round>[0-9]+)/[0-9]+ defects=[0-9]+ role=(?:lead|worker)$`);
  return lines.length === 1 ? record.exec(lines[0].trimEnd())?.groups : undefined;
}

if (process.argv[1] && existsSync(process.argv[1]) && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  const { PR_BODY = '', PR_AUTHOR = '' } = process.env;
  if (PR_AUTHOR === 'dependabot[bot]') {
    console.log('Loop-record: Dependabot exempt');
  } else if (!parseRecord(PR_BODY)) {
    console.error(!/^Loop-record:/m.test(PR_BODY)
      ? 'missing Loop-record: add the pr-loop PR-body template with observed values'
      : 'malformed Loop-record: require exactly one line with implementer=vendor/model/effort reviewer=vendor/model|none rounds=inner/remote defects=n role=lead|worker');
    process.exitCode = 1;
  } else {
    console.log('Loop-record: valid');
  }
}
