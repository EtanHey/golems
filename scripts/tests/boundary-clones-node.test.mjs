import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { syncClones } from '../ci/boundary-clones.mjs';

function fixture(t) {
  const scratch = resolve('docs.local/boundary-clones-test');
  mkdirSync(scratch, { recursive: true });
  const root = mkdtempSync(join(scratch, 'node-'));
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
  const sync = (node, apply = false) => syncClones({ root: clones, node, apply, report() {} });
  return { root, git, run, sync };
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
