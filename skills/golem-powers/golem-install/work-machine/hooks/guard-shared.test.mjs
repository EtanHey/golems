import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { check, shell } from './check-hook.mjs';

test('standalone hooks contain the current shared code', () => {
  const script = fileURLToPath(new URL('./sync-guard-shared.mjs', import.meta.url));
  assert.doesNotThrow(() => execFileSync(process.execPath, [script, '--check']));
});

test('both guard processes issue a denial when their analysis worker stalls', () => {
  const pauseWorker = `import { isMainThread } from 'node:worker_threads';
    if (!isMainThread) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 1500);`;
  const preload = 'data:text/javascript,' + encodeURIComponent(pauseWorker);
  for (const guard of ['git-guardian', 'secret-read-guard']) {
    check(guard, shell('echo hello'), 'deny', {
      nodeArgs: ['--import', preload], timeout: 1000, reason: /exceeded its time limit/,
    });
  }
});
