import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { cpSync, existsSync, mkdtempSync, mkdirSync, rmSync, symlinkSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const python = process.env.PYTHON_BIN || 'python3';

function findModules() {
  for (let dir = root; ; dir = dirname(dir)) {
    const modules = join(dir, 'node_modules');
    if (existsSync(join(modules, 'yaml', 'package.json'))) return modules;
    if (dirname(dir) === dir) throw new Error('No node_modules containing yaml found at or above the checkout');
  }
}

function run(command, cwd = root, timeout = 50_000) {
  const result = spawnSync(command[0], command.slice(1), {
    cwd, encoding: 'utf8', timeout, maxBuffer: 32 * 1024 * 1024,
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
  });
  assert.equal(result.status, 0, `${command.join(' ')}: ${result.error || ''}\n${result.stdout}\n${result.stderr}`);
  return result.stdout;
}
const list = cwd => JSON.parse(run(['node', 'scripts/ci/prepush-touched.mjs', '--list', '--all'], cwd));

test('whole-tree pre-push selection collects tests and works from a T3 checkout', { timeout: 150_000 }, () => {
  const modules = findModules();
  const selection = list(root);
  assert.ok(selection.suites.length > 0, 'whole-tree selection must not be empty');
  const pytest = selection.suites.filter(s => s.command.includes('pytest'));
  for (const suite of pytest) {
    assert.match(suite.path, /\/(?:test_[^/]*|[^/]*_test)\.py$/, `invalid pytest target: ${suite.path}`);
  }
  const paths = [...new Set(pytest.filter(s => s.patternSelected).map(s => s.path))].sort();
  assert.ok(paths.length > 0, 'pattern-selected pytest files must not be empty');
  const collected = run([python, '-m', 'pytest', '--collect-only', '-q', '-p', 'no:cacheprovider', ...paths]);
  const counts = new Map();
  for (const line of collected.split('\n')) {
    const [path, node] = line.split('::');
    if (node) counts.set(path, (counts.get(path) || 0) + 1);
  }
  const empty = paths.filter(path => !counts.has(path));
  assert.deepEqual(empty, [], `selected files collect zero tests: ${empty.join(', ')}`);

  // TMPDIR may itself be inside a managed worktree. Both the detached
  // fixture and pytest's direct-Git repositories need independent scratch.
  const cache = join(homedir(), '.cache/golems/workspace-test-fixtures');
  mkdirSync(cache, { recursive: true });
  const scratch = mkdtempSync(join(cache, 'prepush-selection-'));
  const checkout = join(scratch, '.t3/worktrees/golems/t3-ratchet');
  const repo = join(scratch, 'repo');
  try {
    // Keep worktree registration and cleanup entirely in a disposable repo.
    run(['git', 'init', '-q', repo]);
    const files = run(['git', 'ls-files', '-z', '--', 'scripts', 'pytest.ini', 'conftest.py',
      '.github/workflows/golem-powers-skill-tests.yml', '.github/workflows/security.yml']);
    for (const path of files.split('\0').filter(Boolean)) {
      cpSync(join(root, path), join(repo, path), { verbatimSymlinks: true });
    }
    run(['git', 'add', '.'], repo);
    run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.com',
      'commit', '-qm', 'Selection fixture'], repo);
    mkdirSync(dirname(checkout), { recursive: true });
    run(['git', 'worktree', 'add', '--detach', checkout, 'HEAD'], repo);
    symlinkSync(modules, join(scratch, 'node_modules'), 'dir');
    assert.deepEqual(list(checkout), selection, 'selection differs under a T3 checkout path');
    const result = run([python, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
      '--basetemp', join(scratch, 'pytest'),
      'scripts/tests/test_workspace_lane.py::test_consumer_refuses_close_without_touching_contents',
      'scripts/tests/test_workspace_lane.py::test_t3_managed_path_refused',
      'scripts/tests/test_workspace_shared_holds.py::test_other_closing_lease_blocks_begin_close'], checkout, 120_000);
    assert.match(result, /\b3 passed\b/, 'all three workspace assertions must run');
  } finally {
    if (existsSync(join(checkout, '.git'))) {
      run(['git', 'worktree', 'remove', checkout], repo);
    }
    rmSync(scratch, { recursive: true });
  }
});
