import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { check, shell } from './check-hook.mjs';

const policies = [
  ['git-guardian', 'git push --force origin feature', /force pushing/],
  ['secret-read-guard', 'cat .env', /credential file/],
];

test('heredoc bodies are data for the Git and secret-read guards', () => {
  const documents = [
    "cat > notes.md <<'EOF'\nit's done\nEOF",
    "cat > notes.md <<EOF\nit's done\nEOF",
    "cat<<\"EOF\"\nit's done\nEOF",
    "cat <<$'EOF'\nit's done\nEOF",
    "cat <<-EOF\r\n\tit’s done with a literal \"\r\n\tEOF",
    "cat <<'A' <<B; printf done\nit's done\nA\nthen \"done\nB",
    "cat <<EOF\nline\\\nEOF\nit's continued\nEOF",
    "cat <<EOF\nline\nEO\\\nF",
  ];
  for (const [guard, protectedCommand] of policies) {
    for (const command of documents) check(guard, shell(command), 'allow');
    check(guard, shell(`cat <<EOF\n${protectedCommand}\nEOF`), 'allow');
  }
});

test('both guards apply policy to commands after a heredoc terminator', () => {
  for (const [guard, protectedCommand, reason] of policies) {
    const command = `cat <<EOF\nsay "hello\nEOF\n${protectedCommand}\n# another " in a later comment`;
    check(guard, shell(command), 'deny', { reason });
  }
});

test('a leading heredoc redirect preserves the command and its arguments', () => {
  for (const [guard, protectedCommand, reason] of policies) {
    check(guard, shell(`3<<'EOF' ${protectedCommand}\ninput\nEOF`), 'deny', { reason });
  }
});

test('heredoc recognition preserves here strings, quoted text and arithmetic shifts', () => {
  for (const [guard] of policies) {
    for (const command of [
      "cat <<< \"it's done\"",
      "printf '%s' '<<EOF'",
      "printf done # <<EOF",
      "echo $((1 << 2))",
      "(( x = 1 << (2 + 3) ))",
    ]) check(guard, shell(command), 'allow');
  }
});

test('both guards still deny incomplete quotes within the analysis deadline', () => {
  for (const [guard, protectedCommand] of policies) {
    const command = `echo "${'\\\\'.repeat(26)}x; ${protectedCommand}`;
    check(guard, shell(command), 'deny', { timeout: 200, reason: /could not inspect/ });
  }
});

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
