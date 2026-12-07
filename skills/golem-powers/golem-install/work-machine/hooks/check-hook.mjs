import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';

export function shell(command, cwd = 'C:\\Work\\project', tool_name = 'Bash') {
  return { hook_event_name: 'PreToolUse', tool_name, tool_input: { command }, cwd };
}

export function check(name, input, expect, { timeout = 3000, nodeArgs = [], reason } = {}) {
  const child = spawnSync(process.execPath, [...nodeArgs, fileURLToPath(new URL(`./${name}.mjs`, import.meta.url))], {
    input: typeof input === 'string' ? input : JSON.stringify(input),
    encoding: 'utf8',
    timeout,
  });
  assert.ifError(child.error);
  assert.equal(child.stderr, '');
  assert.equal(child.status, 0);
  if (expect === 'allow') return assert.equal(child.stdout, '');
  const { hookSpecificOutput: output } = JSON.parse(child.stdout);
  assert.equal(output.hookEventName, 'PreToolUse');
  assert.equal(output.permissionDecision, 'deny');
  assert.match(output.permissionDecisionReason, /^[^\r\n]+$/);
  if (reason) assert.match(output.permissionDecisionReason, reason);
}

export function samples(name) {
  const cases = JSON.parse(readFileSync(new URL(`./${name}.samples.json`, import.meta.url), 'utf8'));
  for (const {input, expect} of cases) {
    test(`sample: ${expect} ${input.tool_name}`, () => check(name, input, expect));
  }
}
