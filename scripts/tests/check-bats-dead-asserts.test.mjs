import assert from 'node:assert/strict';
import { test } from 'node:test';
import { deadAssertions, parts } from '../ci/check-bats-dead-asserts.mjs';

const block = body => '@test "example" {\n' + body + '\n}\n';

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

test('literal split suite loads', () => {
  assert.deepEqual(parts("load 'demo-parts/case.bash'\nload lib/helper"), ['demo-parts/case.bash']);
});
