import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, statSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { syncClones } from '../ci/boundary-clones.mjs';

function fixture(t) {
  const scratch = resolve('docs.local/boundary-clones-test');
  mkdirSync(scratch, { recursive: true });
  const root = realpathSync(mkdtempSync(join(scratch, 'node fixture-')));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const clones = join(root, 'clones');
  const repo = join(clones, 'repo');
  mkdirSync(repo, { recursive: true });
  const run = (cmd, args) => spawnSync(cmd, args, { cwd: repo, encoding: 'utf8', timeout: 10_000 });
  const git = (...args) => {
    const result = run('git', args);
    assert.equal(result.status, 0, result.stderr);
    return result.stdout.trim();
  };
  git('init', '-q');
  git('config', 'user.name', 'Fixture');
  git('config', 'user.email', 'fixture@example.com');
  const sync = (node, apply = false, report = () => {}) => syncClones({ root: clones, node, apply, report });
  return { root, repo, git, run, sync };
}

function writeNode(path) {
  const executable = "'" + process.execPath.replaceAll("'", "'\\''") + "'";
  writeFileSync(path, `#!/bin/sh\nexec ${executable} "$@"\n`, { mode: 0o755 });
}

for (const formula of ['node', 'node@22']) {
  test(`managed hooks survive a Homebrew rebuild of ${formula}`, t => {
    const { root, git, sync } = fixture(t);
    git('commit', '--allow-empty', '-qm', 'base');
    const remote = join(root, 'remote.git');
    git('init', '--bare', '-q', remote);

    const prefix = join(root, 'Homebrew prefix');
    const opt = join(prefix, 'opt', formula);
    const optNode = join(opt, 'bin/node');
    mkdirSync(join(prefix, 'opt'), { recursive: true });
    const installKeg = version => {
      const keg = join('Cellar', formula, version);
      const bin = join(prefix, keg, 'bin');
      mkdirSync(bin, { recursive: true });
      writeNode(join(bin, 'node'));
      symlinkSync(join('..', keg), opt);
      return join(prefix, keg);
    };
    const oldKeg = installKeg('1.0.0');
    assert.equal(sync(join(oldKeg, 'bin/node'), true), 0);
    const hooks = git('config', '--get', 'core.hooksPath');
    unlinkSync(opt);
    const newKeg = installKeg('1.0.0_1');
    rmSync(oldKeg, { recursive: true });

    git('push', remote, 'HEAD:refs/heads/main');
    for (const name of ['pre-push', 'pre-commit']) {
      assert.ok(readFileSync(join(hooks, name), 'utf8').includes(`'${optNode}'`));
    }
    assert.equal(sync(join(newKeg, 'bin/node')), 0);
  });
}

test('both hooks name the refusal when the pinned Node cannot start', t => {
  const { root, git, run, sync } = fixture(t);
  const node = join(root, 'node');
  writeNode(node);
  assert.equal(sync(node, true), 0);
  const hooks = git('config', '--get', 'core.hooksPath');
  writeFileSync(node, '#!/bin/sh\necho startup-failure >&2\nexit 42\n');
  for (const [name, prefix] of [['pre-push', 'boundary-prepush'], ['pre-commit', 'identity-precommit']]) {
    const result = run(join(hooks, name), []);
    assert.equal(result.stderr.trim(), `${prefix}: REFUSED: Node missing or does not start`);
    assert.equal(result.status, 1);
  }
});

test('a missing or broken opt executable leaves the requested keg path alone', t => {
  const { root, git, sync } = fixture(t);
  const node = join(root, 'Cellar/node/1.0.0/bin/node');
  const optNode = join(root, 'opt/node/bin/node');
  mkdirSync(dirname(node), { recursive: true });
  writeNode(node);
  assert.equal(sync(node, true), 0);
  const hook = join(git('config', '--get', 'core.hooksPath'), 'pre-push');
  assert.ok(readFileSync(hook, 'utf8').includes(`'${node}'`));
  mkdirSync(dirname(optNode), { recursive: true });
  writeFileSync(optNode, '#!/bin/sh\nexit 42\n', { mode: 0o755 });
  assert.equal(sync(node), 0);
});

test('status reports a broken Node pin with identical wrapper text', t => {
  const { root, git, sync } = fixture(t);
  const node = join(root, 'node');
  writeNode(node);
  assert.equal(sync(node, true), 0);
  const hooks = git('config', '--get', 'core.hooksPath');
  const files = ['pre-push', 'pre-commit'].map(name => join(hooks, name));
  const snapshot = () => files.map(file => [readFileSync(file, 'utf8'), statSync(file).mtimeMs]);
  const before = snapshot();
  writeFileSync(node, '#!/bin/sh\nexit 42\n');
  assert.equal(sync(node), 1, 'broken Node pin must count as clone drift');
  assert.deepEqual(snapshot(), before);
});

const chain = '#!/bin/sh\n'
  + 'common=$(command -p git rev-parse --path-format=absolute --git-common-dir) || exit 1\n'
  + 'exec "$common/golems-boundary-hooks/pre-push" "$@" --golems-boundary-only\n';
const huskyLauncher = '#!/usr/bin/env sh\n. "$(dirname "$0")/h"';
const huskyLoader = readFileSync(new URL('./fixtures/husky-9.1.7/h', import.meta.url));

function writeHusky(repo, v9 = true) {
  const husky = join(repo, '.husky');
  const prePush = join(husky, 'pre-push');
  mkdirSync(husky);
  writeFileSync(prePush, chain, { mode: 0o755 });
  if (v9) {
    mkdirSync(join(husky, '_'));
    writeFileSync(join(husky, '_/pre-push'), huskyLauncher, { mode: 0o755 });
    writeFileSync(join(husky, '_/h'), huskyLoader);
  }
  return prePush;
}

for (const [version, hooksPath] of [['v8', '.husky'], ['v9', './.husky/_']]) {
  test(`status accepts Husky ${version} with the exact boundary chain`, t => {
    const { repo, git, sync } = fixture(t);
    assert.equal(sync(undefined, true), 0);
    writeHusky(repo, version === 'v9');
    git('config', 'core.hooksPath', hooksPath);
    const reports = [];
    assert.equal(sync(undefined, false, line => reports.push(line)), 0, reports.join('\n'));
    assert.ok(reports.includes(`boundary-prepush clone=${repo} ok husky-chain`));
    git('config', 'core.hooksPath', join(repo, hooksPath));
    assert.equal(sync(), 0, 'absolute path to the same Husky directory');
  });
}

for (const [name, change] of [
  ['missing payload', file => unlinkSync(file)],
  ['non-executable payload', file => chmodSync(file, 0o644)],
  ['commented invocation', file => writeFileSync(file, chain.replace('exec ', '# exec '))],
  ['suppressed failure', file => writeFileSync(file, chain.replace('exec ', '').trimEnd() + ' || true\n')],
  ['other target', file => writeFileSync(file, chain.replace('golems-boundary-hooks', 'other-hooks'))],
  ['missing push arguments', file => writeFileSync(file, chain.replace(' "$@"', ''))],
  ['redirected stdin', file => writeFileSync(file, chain.trimEnd() + ' </dev/null\n')],
  ['an early exit', file => writeFileSync(file, chain.replace('exec ', 'exit 0\nexec '))],
  ['missing launcher', file => unlinkSync(join(dirname(file), '_/pre-push'))],
  ['non-executable launcher', file => chmodSync(join(dirname(file), '_/pre-push'), 0o644)],
  ['changed launcher', file => writeFileSync(join(dirname(file), '_/pre-push'), '#!/bin/sh\nexit 0\n')],
  ['changed loader', file => writeFileSync(join(dirname(file), '_/h'), 'exit 0\n')],
  ['a different effective directory', (file, git) => git('config', 'core.hooksPath', '.husky/_ ')],
  ['a relative path spelled like an absolute path', (file, git) => git('config', 'core.hooksPath', './' + join(dirname(file), '_'))],
  ['a project shell shim', file => {
    const bin = join(dirname(dirname(file)), 'node_modules/.bin');
    mkdirSync(bin, { recursive: true });
    writeFileSync(join(bin, 'sh'), '#!/bin/sh\nexit 0\n', { mode: 0o755 });
  }],
]) {
  test(`Husky status reports drift for ${name}`, t => {
    const { repo, git, sync } = fixture(t);
    assert.equal(sync(undefined, true), 0);
    const prePush = writeHusky(repo);
    git('config', 'core.hooksPath', '.husky/_');
    change(prePush, git);
    const reports = [];
    assert.equal(sync(undefined, false, line => reports.push(line)), 1);
    assert.ok(reports.includes(`boundary-prepush clone=${repo} drift`));
  });
}

test('apply keeps a Husky chain, repairs its wrappers and verifies real local pushes', t => {
  const { repo, root, git, run, sync } = fixture(t);
  const node = join(root, 'node');
  writeNode(node);
  git('commit', '--allow-empty', '-qm', 'seed');
  writeHusky(repo);
  git('config', 'core.hooksPath', '.husky/_');
  assert.equal(sync(node), 1, 'no managed wrappers yet');
  assert.equal(sync(node, true), 0);
  assert.equal(git('config', '--get', 'core.hooksPath'), '.husky/_');
  const wrapper = join(repo, '.git/golems-boundary-hooks/pre-push');
  const originalWrapper = readFileSync(wrapper, 'utf8');
  writeFileSync(wrapper, originalWrapper + '# stale wrapper\n');
  assert.equal(sync(node), 1, 'wrong managed wrapper digest');
  assert.equal(sync(node, true), 0);
  unlinkSync(wrapper);
  assert.equal(sync(node), 1, 'missing managed wrapper');
  assert.equal(sync(node, true), 0);
  writeFileSync(node, '#!/bin/sh\nexit 42\n');
  assert.equal(sync(node), 1, 'broken Node pin');
  writeNode(node);
  assert.equal(sync(node), 0);

  const remote = join(root, 'remote.git');
  git('init', '--bare', '-q', remote);
  git('remote', 'add', 'local-proof', remote);
  const args = ['push', 'local-proof', 'HEAD:refs/heads/main'];
  const allowed = run('git', args);
  assert.equal(allowed.status, 0, allowed.stderr);
  assert.equal(allowed.stderr.match(/boundary-prepush: PASS \(1 commits\)/g)?.length, 1);
  t.diagnostic(allowed.stderr.split('\n').find(line => line.startsWith('boundary-prepush: PASS')));
  const published = git('rev-parse', 'HEAD');
  writeFileSync(join(repo, 'adverse'), '/' + 'Users/example/fixture\n');
  git('add', 'adverse');
  git('commit', '-qm', 'adverse fixture');
  const refused = run('git', args);
  assert.notEqual(refused.status, 0);
  assert.match(refused.stderr, /boundary-prepush: REFUSED: publication violation/);
  assert.equal(git('ls-remote', 'local-proof', 'refs/heads/main').split('\t')[0], published);
  t.diagnostic(refused.stderr.split('\n').find(line => line.startsWith('boundary-prepush: REFUSED')));

  writeFileSync(join(repo, '.husky/pre-push'), '#!/bin/sh\nexit 0\n');
  assert.equal(sync(node), 1);
  assert.equal(sync(node, true), 0);
  assert.equal(git('config', '--get', 'core.hooksPath'), dirname(wrapper));
  const fallback = run('git', args);
  assert.notEqual(fallback.status, 0);
  assert.match(fallback.stderr, /boundary-prepush: REFUSED: publication violation/);
});

test('linked worktrees need their own relative Husky chain or a managed override', t => {
  const { repo, root, git, sync } = fixture(t);
  git('commit', '--allow-empty', '-qm', 'seed');
  assert.equal(sync(undefined, true), 0);
  const managed = git('config', '--get', 'core.hooksPath');
  git('config', 'extensions.worktreeConfig', 'true');
  const worktree = join(root, 'linked');
  git('worktree', 'add', '--detach', '-q', worktree);
  writeHusky(repo, false);
  git('config', 'core.hooksPath', '.husky');
  assert.equal(sync(), 1, 'linked worktree lacks the relative hook');
  writeHusky(worktree, false);
  assert.equal(sync(), 0);
  git('-C', worktree, 'config', '--worktree', 'core.hooksPath', managed);
  unlinkSync(join(worktree, '.husky/pre-push'));
  assert.equal(sync(), 0, 'managed worktree override stays valid');
  git('-C', worktree, 'config', '--worktree', 'core.hooksPath', '.other-hooks');
  assert.throws(() => sync(), /worktree-specific hooks override requires explicit reconciliation/);
});
