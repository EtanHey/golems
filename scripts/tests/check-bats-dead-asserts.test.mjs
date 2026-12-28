import assert from 'node:assert/strict';
import { test } from 'node:test';
import { deadAssertions, parts } from '../ci/check-bats-dead-asserts.mjs';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmdirSync, symlinkSync, unlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const entries = [
  ['scripts/ci/check-bats-dead-asserts.mjs', 1, /bats-suites\.json/],
  ['scripts/ci/check-skill-evals.mjs', 2, /usage: check-skill-evals/],
  ['skills/golem-powers/gemini-research/scripts/prompt-preflight.mjs', 2, /usage: prompt-preflight/],
];
const root = fileURLToPath(new URL('../../', import.meta.url));

test('checks import quietly when the starting script is missing', () => {
  for (const [path] of entries) {
    const result = spawnSync(process.execPath, ['--input-type=module', '-e',
      'await import(process.argv[2])', 'missing/entry.mjs', join(root, path)],
    { cwd: root, env: {}, encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    assert.equal(result.stdout + result.stderr, '');
  }
});

test('checks run through a preserved checkout link', t => {
  const dir = mkdtempSync(join(tmpdir(), 'linked-checks-'));
  const link = join(dir, 'checkout');
  symlinkSync(root, link, 'dir');
  t.after(() => { unlinkSync(link); rmdirSync(dir); });
  for (const [path, status, diagnostic] of entries) {
    const result = spawnSync(process.execPath, ['--preserve-symlinks-main', join(link, path), '--invalid', '--invalid'],
      { cwd: dir, env: {}, encoding: 'utf8' });
    assert.equal(result.status, status, result.stderr);
    assert.match(result.stderr, diagnostic);
  }
});

const block = body => '@test "example" {\n' + body + '\n}\n';

test('diagnostic explains both repairs', async () => {
  const { diagnostic } = await import('../ci/check-bats-dead-asserts.mjs');
  assert.equal(diagnostic, 'non-final check can be missed. Add || return 1, or mark a conditional action with # dead-assert: <why>');
});

test('conditional actions leave possible checks visible', () => {
  assert.deepEqual(deadAssertions(block([
    'kill -0 "$pid" 2>/dev/null && kill "$pid"',
    'test -f "$f" && rm "$f"',
    'pgrep -f fake-server >/dev/null && pkill -f fake-server',
    'type -t helper >/dev/null && helper',
    'command -v jq >/dev/null && jq . "$f"',
    'git rev-parse -q --verify refs/heads/tmp && git branch -D tmp',
    'grep -q legacy "$cfg" && sed -i.bak /legacy/d "$cfg"',
    'read -r first < "$f" && echo "first: $first"',
    'diff -q "$a" "$b" && echo identical',
    'ls "$d"/*.log >/dev/null 2>&1 && rm "$d"/*.log',
    'kill -0 "$pid" && kill -0 "$other"', 'grep a file && grep b file',
    'test -f file && rm file && check', 'true',
  ].join('\n'))), [5, 6, 12, 13, 14]);
});

test('arithmetic checks differ from assignments and counter changes', () => {
  assert.deepEqual(deadAssertions(block([
    '(( elapsed < 9 ))', '(( x == y ))', '(( a <= b && c >= d ))',
    '(( x != 0 || y ))', '(( x ))', '(( n = 1 ))', '(( n += 1 ))',
    '(( ++n ))', '(( n-- ))', '(( n <<= 1 ))', '(( n )) || return 1',
    'if (( n )); then true; fi', '(( x )) || (( y ))', '(( last ))',
  ].join('\n'))), [2, 3, 4, 5, 6]);
});

test('non-final lists, negations and Bash 3.2 conditionals', () => {
  assert.deepEqual(deadAssertions(block([
    '[ a ] && [ b ]', '[[ a ]] && [[ b ]]', '! grep x file',
    'check_one && check_two', '[[ x && y ]]', 'true; ! false; true',
    '[ a ] && \\', ' [ b ]', 'grep a file &&', 'grep b file', 'true',
  ].join('\n'))), [2, 3, 4, 5, 6, 7, 8, 10]);
});

test('helpers have their own final command', () => {
  const body = '{\n! first\n! last\n# comment\n\n}\n';
  assert.deepEqual(deadAssertions('! outside\nhelper() ' + body + 'function another ' + body +
    block('check &&\n next') + block('[[ last ]]') + block('! last')), [3, 9]);
});

test('control flow, run, explicit failure and reasoned exceptions', () => {
  assert.deepEqual(deadAssertions(block([
    'if a && b; then ok; fi', 'while ! read x; do sleep 1; done',
    'until', '  a && b', 'do ok; done', 'run a && b', 'grep a file && break',
    '! a || return 1', 'a && b || false', '[[ a ]] ||', ' fail', 'a || b && c',
    '! probe # dead-assert: pending fixture', '! probe # dead-assert:', 'true',
  ].join('\n'))), [15]);
});

test('quoted text, comments, here-documents and here-strings', () => {
  assert.deepEqual(deadAssertions(block([
    "cat <<-'END'", '! ignored', '}', '\tEND', 'echo "a && b"',
    "echo 'start", '! ignored', "end'", 'true # && false', '! grep a <<< "$value"',
    '[[ a || b ]]', '! check "x || y"', 'true',
  ].join('\n'))), [11, 12, 13]);
});

test('ignore conditional actions, nested operators and case patterns', () => {
  assert.deepEqual(deadAssertions(block([
    'case $v in', 'a) check && echo yes ;;', 'esac', 'a && seen=1',
    '[ a ] && install_stub', '[ a ] && skip reason', '(cd dir && pwd)',
    'value=$(cd dir && pwd)', 'echo a\\&\\&b', 'true', '! last',
    '# dead-assert: unrelated comment',
  ].join('\n'))), []);
});

test('join operators across lines before deciding which command is last', () => {
  assert.deepEqual(deadAssertions(block([
    'if', '! probe', 'then', '! first', 'true', 'fi',
    '[[ a ]] \\', ' || false', 'check &&', '! second', 'true',
    'a && b;', '# trailing comment',
  ].join('\n'))), [5, 10]);
});

test('ignore outside commands, escaped text and quoted continuations', () => {
  const source = block("echo 'one\\\n! two'\n! real\ntrue") + '! outside\ntrue\n';
  assert.deepEqual(deadAssertions(source), [4]);
  assert.deepEqual(deadAssertions(block("cat <<EOF\n! ignored\nEOF\n! real\ntrue")), [5]);
  assert.deepEqual(deadAssertions(block("! one\n# comment\n\n! two\ntrue")), [2, 5]);
  assert.deepEqual(deadAssertions(block("echo x#y && check\ntrue")), [2]);
  assert.deepEqual(deadAssertions(block("! grep foo <<<text\ntrue")), [2]);
  assert.deepEqual(deadAssertions(block("a && b || recover\ntrue")), []);
  assert.deepEqual(deadAssertions(block("check &&\n next\ntrue")), [2]);
});

test('arithmetic shifts leave subsequent checks visible', () => {
  const source = block('n=$((1 << 2))\n! true\ntrue') + block('! later\ntrue');
  assert.deepEqual(deadAssertions(source), [3, 7]);
});

test('multiline shifts end before a real here-document', () => {
  const body = '(( n = (1 + 2)\n << bits ))\ncat <<2\n! ignored\n2\n! visible\ntrue';
  assert.deepEqual(deadAssertions(block(body)), [7]);
});

test('unbalanced parentheses cannot hide later checks', () => {
  assert.deepEqual(deadAssertions(block('echo ${x//((/}\ncat <<END\n}\nEND\n! visible\ntrue')), [6]);
  assert.deepEqual(deadAssertions(block('(( incomplete') + block('cat <<END\n}\nEND\n! visible\ntrue')), [8]);
});

test('literal split suite loads', () => {
  assert.deepEqual(parts("load 'demo-parts/case.bash'\nload lib/helper"), ['demo-parts/case.bash']);
});
