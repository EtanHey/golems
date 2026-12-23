import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, statSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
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
  const run = (cmd, args, env = process.env) => spawnSync(cmd, args, { cwd: repo, env, encoding: 'utf8', timeout: 10_000 });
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

test('status checks each clone’s own Node and apply repins both clones', t => {
  const { root, repo, git, sync } = fixture(t);
  const other = join(dirname(repo), 'second');
  git('init', '-q', other);
  git('-C', other, 'config', 'core.hooksPath', '.husky/_');
  const first = join(root, 'node');
  const second = join(root, "another user's bin", 'node');
  mkdirSync(dirname(second));
  writeNode(first);
  writeNode(second);
  const wrappers = dir => ['pre-push', 'pre-commit'].map(name => join(dir, '.git/golems-boundary-hooks', name));
  assert.equal(sync(first, true), 0);
  const saved = wrappers(repo).map(file => readFileSync(file));
  assert.equal(sync(second, true), 0);
  for (const dir of [repo, other]) for (const file of wrappers(dir)) {
    assert.ok(readFileSync(file, 'utf8').includes("another user'\\''s bin/node"));
  }
  wrappers(repo).forEach((file, i) => writeFileSync(file, saved[i]));
  assert.equal(sync(), 0);
  assert.equal(sync(first), 0);
  assert.equal(sync(second), 0);
  assert.equal(sync(second, true, line => {
    if (line.startsWith(`boundary-prepush clone=${repo} `)) {
      wrappers(repo).forEach((file, i) => writeFileSync(file, saved[i]));
    }
  }), 1, 'apply must verify the requested pin even if both wrappers are swapped back');
  unlinkSync(second);
  const lines = [];
  assert.equal(sync(first, false, line => lines.push(line)), 1);
  assert.ok(lines.includes(`boundary-prepush clone=${other} drift`));
  assert.equal(sync(first, true), 0);
  assert.equal(sync(), 0);
});

test('status rejects changed wrappers and implausible pins before probing them', t => {
  const { root, git, sync } = fixture(t);
  const node = join(root, 'node');
  writeNode(node);
  assert.equal(sync(node, true), 0);
  const hooks = git('config', '--get', 'core.hooksPath');
  const files = ['pre-push', 'pre-commit'].map(name => join(hooks, name));
  const original = files.map(file => readFileSync(file, 'utf8'));
  const other = join(root, 'node22');
  const marker = join(root, 'probed');
  writeFileSync(other, `#!/bin/sh\ntouch "${marker}"\necho v22.0.0\n`, { mode: 0o755 });
  for (const [label, edit] of [
    ['disagreeing pins', (s, i) => i ? s : s.replaceAll(node, other)],
    ['changed command', s => s.replace(node, other)],
    ['old digest', s => s.replace(/source-sha256=\w+/, 'source-sha256=' + '0'.repeat(64))],
    ['extra body', s => s.replaceAll(node, other) + 'exit 0\n'],
    ['relative pin', s => s.replaceAll(node, 'node')],
    ['wrong binary', s => s.replaceAll(node, '/usr/bin/true')],
    ['unquoted path', s => s.replaceAll(`'${node}'`, other)],
  ]) {
    files.forEach((file, i) => writeFileSync(file, edit(original[i], i)));
    assert.equal(sync(node), 1, label);
    assert.equal(existsSync(marker), false, label);
  }
  files.forEach((file, i) => writeFileSync(file, original[i]));
  writeFileSync(node, '#!/bin/sh\necho unrelated-program\n');
  assert.equal(sync(node), 1, 'exit zero without a Node version');
  writeNode(node);
  chmodSync(files[0], 0o644);
  assert.equal(sync(node), 1, 'lost execute bit');
  chmodSync(files[0], 0o755);
  git('config', '--unset', 'core.hooksPath');
  assert.equal(sync(node), 1, 'wrong hooks path');
});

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

const configNames = { 'pre-push': 'golems-boundary', 'pre-commit': 'golems-identity' };

function configFixture(t, node) {
  const fx = fixture(t);
  const { repo, git, sync } = fx;
  git('commit', '--allow-empty', '-qm', 'seed');
  const seed = git('rev-parse', 'HEAD');
  git('config', 'core.hooksPath', '.husky/_');
  assert.equal(sync(node, true), 0, 'apply with custom hooks');
  // Model a later Husky prepare writing the same local setting.
  git('config', 'core.hooksPath', '.husky/_');
  return { ...fx, seed, managed: join(repo, '.git/golems-boundary-hooks') };
}

function startLocalPush({ root, git }) {
  const remote = join(root, 'remote.git');
  git('init', '--bare', '-q', remote);
  git('remote', 'add', 'local-proof', remote);
  return ['push', 'local-proof', 'HEAD:refs/heads/main'];
}

for (const scenario of ['branch switch', 'HUSKY=0']) {
  test(`the publication guard runs on a real push after ${scenario}`, t => {
    const fx = configFixture(t);
    const { repo, git, run, seed } = fx;
    const args = startLocalPush(fx);
    if (scenario === 'branch switch') {
      mkdirSync(join(repo, '.husky'));
      writeFileSync(join(repo, '.husky/pre-push'), '#!/bin/sh\nexit 0\n', { mode: 0o755 });
      git('add', '.husky/pre-push');
      git('commit', '-qm', 'add project hook');
      git('switch', '-qc', 'legacy', seed);
      assert.equal(existsSync(join(repo, '.husky/pre-push')), false);
    }
    const push = run('git', args, scenario === 'HUSKY=0' ? { ...process.env, HUSKY: '0' } : process.env);
    assert.equal(push.status, 0, push.stderr);
    assert.equal(push.stderr.match(/boundary-prepush: PASS \(1 commits\)/g)?.length, 1, push.stderr);
    t.diagnostic(push.stderr.split('\n').find(line => line.startsWith('boundary-prepush: PASS')));
  });
}

test('configured publication guard runs outside the filesystem hook PATH', t => {
  const fx = fixture(t);
  const { repo, root, git, run, sync } = fx;
  git('commit', '--allow-empty', '-qm', 'seed');
  const bin = join(repo, 'node_modules/.bin');
  mkdirSync(bin, { recursive: true });
  writeFileSync(join(bin, 'ssh'), '#!/bin/sh\nexit 1\n', { mode: 0o755 });
  mkdirSync(join(repo, '.husky/_'), { recursive: true });
  writeFileSync(join(repo, '.husky/_/pre-push'), [
    '#!/bin/sh',
    'PATH="node_modules/.bin:$PATH"',
    'case "$(command -v ssh)" in *node_modules/.bin/ssh) ;; *) exit 1 ;; esac',
    'echo "fixture filesystem pre-push ran" >&2',
    '',
  ].join('\n'), { mode: 0o755 });
  const node = join(root, 'node');
  const executable = "'" + process.execPath.replaceAll("'", "'\\''") + "'";
  writeFileSync(node, [
    '#!/bin/sh',
    'if [ "$1" != --version ]; then',
    '  case "$(command -v ssh)" in *node_modules/.bin/ssh) exit 1 ;; esac',
    '  echo "fixture boundary Node used the original PATH" >&2',
    'fi',
    `exec ${executable} "$@"`,
    '',
  ].join('\n'), { mode: 0o755 });
  git('config', 'core.hooksPath', '.husky/_');
  assert.equal(sync(node, true), 0);
  git('config', 'core.hooksPath', '.husky/_');
  const push = run('git', startLocalPush(fx));
  assert.equal(push.status, 0, push.stderr);
  assert.equal(push.stderr.match(/fixture filesystem pre-push ran/g)?.length, 1, push.stderr);
  assert.equal(push.stderr.match(/fixture boundary Node used the original PATH/g)?.length, 1, push.stderr);
  assert.equal(push.stderr.match(/boundary-prepush: PASS \(1 commits\)/g)?.length, 1, push.stderr);
});

test('configured pre-commit still refuses an invalid identity', t => {
  const { git, run, seed } = configFixture(t);
  const commit = run('git', ['commit', '--allow-empty', '-qm', 'identity fixture'], {
    ...process.env, GIT_AUTHOR_EMAIL: 'fixture@host' + '.local', HUSKY: '0',
  });
  assert.match(commit.stderr, /identity-precommit: REFUSED/);
  assert.notEqual(commit.status, 0);
  assert.equal(git('rev-parse', 'HEAD'), seed);
  t.diagnostic(commit.stderr.split('\n').find(line => line.startsWith('identity-precommit: REFUSED')));
});

test('status verifies the effective local registration for both guards and refuses drift', t => {
  const { git, managed, sync } = configFixture(t);
  const lines = [];
  assert.equal(sync(undefined, false, line => lines.push(line)), 0, lines.join('\n'));
  assert.ok(lines.some(line => line.endsWith(' ok config-hooks')));
  for (const [event, name] of Object.entries(configNames)) {
    const key = `hook.${name}`;
    const command = git('config', '--local', '--get', `${key}.command`);
    assert.equal(command, "'" + join(managed, event) + "'");
    assert.equal(git('hook', 'list', '--show-scope', event).split('\n').filter(line => line === `local\t${name}`).length, 1);
    for (const [field, value] of [['command', 'false'], ['event', 'post-commit'], ['enabled', 'false']]) {
      git('config', `${key}.${field}`, value);
      assert.equal(sync(), 1, `${event} ${field}`);
      assert.equal(sync(undefined, true), 0, `repair ${event} ${field}`);
      assert.equal(git('config', '--get', 'core.hooksPath'), '.husky/_');
    }
    git('config', '--unset', `${key}.command`);
    assert.equal(sync(), 1, `${event} missing command`);
    assert.equal(sync(undefined, true), 0);
  }
  unlinkSync(join(managed, 'pre-push'));
  assert.equal(sync(), 1, 'missing managed wrapper');
  assert.equal(sync(undefined, true), 0);
});

test('shared config hooks detect per-hook and event-level worktree overrides', t => {
  const { root, git, sync } = configFixture(t);
  git('config', 'extensions.worktreeConfig', 'true');
  const wt = join(root, 'linked');
  git('worktree', 'add', '--detach', '-q', wt);
  assert.equal(sync(), 0);
  git('-C', wt, 'config', '--worktree', 'hook.golems-boundary.enabled', 'false');
  assert.equal(sync(), 1);
  assert.equal(sync(undefined, true), 1, 'common apply cannot clear the override');
  git('-C', wt, 'config', '--worktree', '--unset', 'hook.golems-boundary.enabled');
  assert.equal(sync(), 0);
  for (const event of Object.keys(configNames)) {
    const key = `hook.${event}.enabled`;
    for (const value of ['false', 'true']) {
      git('-C', wt, 'config', '--worktree', key, value);
      assert.equal(sync(), 1, `${event} enable must come from local config`);
    }
    git('-C', wt, 'config', '--worktree', '--unset', key);
    assert.equal(sync(), 0);
  }
  git('-C', wt, 'config', '--worktree', 'core.hooksPath', '.other-hooks');
  assert.throws(() => sync(), /worktree-specific hooks override requires explicit reconciliation/);
});

function assertPublicationRefusal(t, fx) {
  const { repo, git, run } = fx;
  assert.match(git('hook', 'list', '--show-scope', 'pre-push'), /^local\tgolems-boundary$/);
  const args = startLocalPush(fx);
  const allowed = run('git', args);
  assert.equal(allowed.status, 0, allowed.stderr);
  assert.match(allowed.stderr, /boundary-prepush: PASS \(1 commits\)/);
  t.diagnostic(allowed.stderr.split('\n').find(line => line.startsWith('boundary-prepush: PASS')));
  const published = git('rev-parse', 'HEAD');
  writeFileSync(join(repo, 'adverse'), '/' + 'Users/example/fixture\n');
  git('add', 'adverse');
  git('commit', '-qm', 'policy refusal fixture');
  const refused = run('git', args);
  assert.match(refused.stderr, /boundary-prepush: REFUSED: publication violation/);
  assert.notEqual(refused.status, 0);
  assert.equal(git('ls-remote', 'local-proof', 'refs/heads/main').split('\t')[0], published);
  t.diagnostic(refused.stderr.split('\n').find(line => line.startsWith('boundary-prepush: REFUSED')));
}

test('configured guard refuses a publication-policy violation on a local push', t => {
  assertPublicationRefusal(t, configFixture(t));
});

function useFixtureGlobalConfig(t, root) {
  const original = process.env.GIT_CONFIG_GLOBAL;
  t.after(() => {
    if (original === undefined) delete process.env.GIT_CONFIG_GLOBAL;
    else process.env.GIT_CONFIG_GLOBAL = original;
  });
  const globalConfig = join(root, 'global config');
  process.env.GIT_CONFIG_GLOBAL = globalConfig;
  return globalConfig;
}

test('a global branch include cannot override the locally enabled guard events', t => {
  const fx = configFixture(t);
  const { root, git, run, seed, sync } = fx;
  git('branch', '-M', 'main');
  const globalConfig = useFixtureGlobalConfig(t, root);
  const branchConfig = join(root, 'branch config');
  for (const event of Object.keys(configNames)) {
    git('config', '--file', branchConfig, `hook.${event}.enabled`, 'false');
  }
  git('config', '--file', globalConfig, 'includeIf.onbranch:legacy.path', branchConfig);
  assert.equal(sync(), 0, 'main is protected');
  git('switch', '-qc', 'legacy', seed);
  for (const event of Object.keys(configNames)) {
    assert.equal(git('config', '--null', '--show-scope', '--get', `hook.${event}.enabled`),
      'local\0true\0', `local ${event} enable must win on legacy`);
  }
  assert.equal(sync(), 0, 'legacy is protected');

  const commit = run('git', ['commit', '--allow-empty', '-qm', 'identity fixture'], {
    ...process.env, GIT_AUTHOR_EMAIL: 'fixture@host' + '.local',
  });
  assert.match(commit.stderr, /identity-precommit: REFUSED/);
  assert.notEqual(commit.status, 0);
  assert.equal(git('rev-parse', 'HEAD'), seed);
  t.diagnostic(commit.stderr.split('\n').find(line => line.startsWith('identity-precommit: REFUSED')));
  assertPublicationRefusal(t, fx);
});

test('a global event disable without a local enable reads drift before apply repairs it', t => {
  const fx = configFixture(t);
  const { root, git, run, sync } = fx;
  const globalConfig = useFixtureGlobalConfig(t, root);
  const key = 'hook.pre-push.enabled';
  git('config', '--file', globalConfig, key, 'false');
  const unset = run('git', ['config', '--local', '--unset-all', key]);
  assert.ok([0, 5].includes(unset.status), unset.stderr);
  const lines = [];
  assert.equal(sync(undefined, false, line => lines.push(line)), 1, lines.join('\n'));
  assert.ok(lines.some(line => line.endsWith(' drift')));
  assert.equal(sync(undefined, true), 0, 'apply must override the global disable');
  assert.equal(git('config', '--null', '--show-scope', '--get', key), 'local\0true\0');
  assertPublicationRefusal(t, fx);
});

test('returning to the managed path does not leave a duplicate guard', t => {
  const fx = configFixture(t);
  const { git, managed, run, sync } = fx;
  assert.equal(sync(), 0);
  for (const event of Object.keys(configNames)) git('config', '--local', '--unset', `hook.${event}.enabled`);
  git('config', 'core.hooksPath', managed);
  assert.equal(sync(), 1);
  assert.equal(sync(undefined, true), 0);
  const push = run('git', startLocalPush(fx));
  assert.equal(push.status, 0, push.stderr);
  assert.equal(push.stderr.match(/boundary-prepush: PASS \(1 commits\)/g)?.length, 1, push.stderr);
});

// Custody of a tracked .githooks folder when core.hooksPath was never set (M1, 17 Dec).
// Only repositories in scripts/hooks/githooks-enrolled.txt are adopted.
function trackHooks(fx) {
  const { repo, git } = fx;
  mkdirSync(join(repo, '.githooks'), { recursive: true });
  writeFileSync(join(repo, '.githooks/pre-push'), '#!/bin/sh\necho tracked >> .git/tracked-pre-push-ran\n', { mode: 0o755 });
  git('add', '.githooks/pre-push');
  git('commit', '-qm', 'track pre-push');
}
const enroll = (fx, url = 'https://github.com/EtanHey/golems.git') => fx.git('remote', 'add', 'origin', url);
const custodyOf = repo => JSON.parse(readFileSync(join(repo, '.git/golems-boundary-hooks.json'), 'utf8'));
const prePush = repo => readFileSync(join(repo, '.git/golems-boundary-hooks/pre-push'), 'utf8');

test('an unset hooks path with a tracked .githooks pre-push chains to it on a real push', t => {
  const fx = fixture(t);
  const { repo, git, run, sync } = fx;
  enroll(fx);
  trackHooks(fx);
  const lines = [];
  assert.equal(sync(undefined, true, line => lines.push(line)), 0, lines.join('\n'));
  assert.ok(lines.some(line => line.endsWith(' custody=.githooks repaired')), lines.join('\n'));
  assert.deepEqual(custodyOf(repo), { original: '.githooks' });
  assert.ok(prePush(repo).includes("'.githooks/pre-push'"));
  const custody = readFileSync(join(repo, '.git/golems-boundary-hooks.json'), 'utf8');
  const again = [];
  assert.equal(sync(undefined, true, line => again.push(line)), 0);
  assert.ok(again.every(line => !line.includes('custody=')), again.join('\n'));
  assert.equal(readFileSync(join(repo, '.git/golems-boundary-hooks.json'), 'utf8'), custody);
  const push = run('git', startLocalPush(fx));
  assert.equal(push.status, 0, push.stderr);
  assert.equal(readFileSync(join(repo, '.git/tracked-pre-push-ran'), 'utf8'), 'tracked\n');
  assert.equal(git('config', '--get', 'core.hooksPath'), join(repo, '.git/golems-boundary-hooks'));
});

test('a null custody record is repaired once the clone tracks .githooks', t => {
  const fx = fixture(t);
  const { repo, run, sync } = fx;
  enroll(fx, 'git@github.com:EtanHey/golems.git');
  assert.equal(sync(undefined, true), 0);
  assert.deepEqual(custodyOf(repo), { original: null });
  trackHooks(fx);
  const status = [];
  assert.equal(sync(undefined, false, line => status.push(line)), 1);
  assert.ok(status.some(line => line.endsWith(' custody=.githooks drift')), status.join('\n'));
  assert.deepEqual(custodyOf(repo), { original: null }, 'status never writes');
  assert.equal(sync(undefined, true), 0);
  assert.deepEqual(custodyOf(repo), { original: '.githooks' });
  const push = run('git', startLocalPush(fx));
  assert.equal(push.status, 0, push.stderr);
  assert.equal(readFileSync(join(repo, '.git/tracked-pre-push-ran'), 'utf8'), 'tracked\n');
});

test('an explicit custody record is kept even when .githooks is tracked', t => {
  const fx = fixture(t);
  const { repo, sync } = fx;
  enroll(fx);
  trackHooks(fx);
  writeFileSync(join(repo, '.git/golems-boundary-hooks.json'), JSON.stringify({ original: '.other-hooks' }) + '\n');
  const lines = [];
  assert.equal(sync(undefined, true, line => lines.push(line)), 0);
  assert.ok(lines.every(line => !line.includes('custody=')), lines.join('\n'));
  assert.deepEqual(custodyOf(repo), { original: '.other-hooks' });
  assert.ok(prePush(repo).includes("'.other-hooks/pre-push'"));
});

test('a third-party hooks path set over a null record keeps the record and the path', t => {
  const fx = fixture(t);
  const { repo, git, sync } = fx;
  enroll(fx);
  git('commit', '--allow-empty', '-qm', 'seed');
  assert.equal(sync(undefined, true), 0);
  trackHooks(fx);
  git('config', 'core.hooksPath', '.husky/_');
  const lines = [];
  sync(undefined, true, line => lines.push(line));
  assert.ok(lines.every(line => !line.includes('custody=')), lines.join('\n'));
  assert.deepEqual(custodyOf(repo), { original: null });
  assert.equal(git('config', '--get', 'core.hooksPath'), '.husky/_');
});

test('a clone without a tracked .githooks pre-push still chains to its common hooks folder', t => {
  const fx = fixture(t);
  const { repo, git, sync } = fx;
  enroll(fx);
  mkdirSync(join(repo, '.githooks'));
  writeFileSync(join(repo, '.githooks/pre-push'), '#!/bin/sh\nexit 0\n', { mode: 0o755 });  // present, untracked
  git('commit', '--allow-empty', '-qm', 'seed');
  assert.equal(sync(undefined, true), 0);
  assert.deepEqual(custodyOf(repo), { original: null });
  assert.ok(prePush(repo).includes(`'${join(repo, '.git/hooks/pre-push')}'`));
});

// B1: automatic adoption is only for enrolled repositories, matched on the raw origin URL.
for (const [label, setup] of [
  ['no origin remote', () => {}],
  ['an origin naming another GitHub repository', fx => enroll(fx, 'https://github.com/someone/golems.git')],
  ['an origin on another host', fx => enroll(fx, 'https://gitlab.com/EtanHey/golems.git')],
  ['an origin that only insteadOf rewrites to the enrolled repository', fx => {
    enroll(fx, 'gh:EtanHey/golems');
    fx.git('config', 'url.https://github.com/.insteadOf', 'gh:');
  }],
]) {
  test(`a tracked .githooks pre-push is not adopted for ${label}`, t => {
    const fx = fixture(t);
    const { repo, git, run, sync } = fx;
    setup(fx);
    trackHooks(fx);
    const lines = [];
    assert.equal(sync(undefined, true, line => lines.push(line)), 0, lines.join('\n'));
    assert.ok(lines.every(line => !line.includes('custody=') && !line.includes('CONFLICT')), lines.join('\n'));
    assert.deepEqual(custodyOf(repo), { original: null });
    assert.ok(prePush(repo).includes(`'${join(repo, '.git/hooks/pre-push')}'`));
    const push = run('git', startLocalPush(fx));
    assert.equal(push.status, 0, push.stderr);
    assert.equal(existsSync(join(repo, '.git/tracked-pre-push-ran')), false);
    assert.equal(git('config', '--get', 'core.hooksPath'), join(repo, '.git/golems-boundary-hooks'));
  });
}

test('an ssh:// origin for the enrolled repository is adopted', t => {
  const fx = fixture(t);
  const { repo, sync } = fx;
  enroll(fx, 'ssh://git@github.com/EtanHey/golems');
  trackHooks(fx);
  assert.equal(sync(undefined, true), 0);
  assert.deepEqual(custodyOf(repo), { original: '.githooks' });
});

// B2: a working default hook would stop running after adoption, so it wins and the report says CONFLICT.
for (const event of ['pre-push', 'post-checkout']) {
  test(`a default ${event} hook blocks adoption and is reported as a CONFLICT`, t => {
    const fx = fixture(t);
    const { repo, run, sync } = fx;
    enroll(fx);
    const body = `#!/bin/sh\necho default-${event}-secret-body >> .git/default-hook-ran\n`;
    writeFileSync(join(repo, '.git/hooks', event), body, { mode: 0o755 });
    trackHooks(fx);
    const lines = [];
    assert.equal(sync(undefined, true, line => lines.push(line)), 0, lines.join('\n'));
    const conflicts = lines.filter(line => line.startsWith('boundary-prepush CONFLICT '));
    assert.equal(conflicts.length, 1, lines.join('\n'));
    assert.ok(conflicts[0].includes(`clone=${repo} `) && conflicts[0].includes(`default-hooks=${event}`), conflicts[0]);
    assert.ok(lines.every(line => !line.includes('secret-body') && !line.includes('custody=')), lines.join('\n'));
    assert.deepEqual(custodyOf(repo), { original: null });
    const status = [];
    assert.equal(sync(undefined, false, line => status.push(line)), 0, 'a kept default is not drift');
    assert.ok(status.some(line => line.startsWith('boundary-prepush CONFLICT ')), status.join('\n'));
    if (event !== 'pre-push') return;
    const push = run('git', startLocalPush(fx));
    assert.equal(push.status, 0, push.stderr);
    assert.equal(readFileSync(join(repo, '.git/default-hook-ran'), 'utf8'), 'default-pre-push-secret-body\n');
    assert.equal(existsSync(join(repo, '.git/tracked-pre-push-ran')), false);
  });
}

// B3: the shared record is decided from the main worktree's HEAD, never from linked worktrees.
for (const name of ['aaa-linked', 'zzz-linked']) {
  test(`a linked worktree named ${name} on an older commit does not block adoption`, t => {
    const fx = fixture(t);
    const { repo, git, sync } = fx;
    enroll(fx);
    git('commit', '--allow-empty', '-qm', 'seed');
    const seed = git('rev-parse', 'HEAD');
    trackHooks(fx);
    git('worktree', 'add', '--detach', '-q', join(dirname(repo), name), seed);
    const lines = [];
    assert.equal(sync(undefined, true, line => lines.push(line)), 0, lines.join('\n'));
    assert.deepEqual(custodyOf(repo), { original: '.githooks' });
  });
  test(`a linked worktree named ${name} that tracks .githooks does not adopt for a main worktree that does not`, t => {
    const fx = fixture(t);
    const { repo, git, sync } = fx;
    enroll(fx);
    git('commit', '--allow-empty', '-qm', 'seed');
    git('switch', '-qc', 'hooks');
    trackHooks(fx);
    git('switch', '-q', '-');
    git('worktree', 'add', '-q', join(dirname(repo), name), 'hooks');
    const lines = [];
    assert.equal(sync(undefined, true, line => lines.push(line)), 0, lines.join('\n'));
    assert.ok(lines.every(line => !line.includes('custody=')), lines.join('\n'));
    assert.deepEqual(custodyOf(repo), { original: null });
  });
  // r2 B3: the main worktree's hooks path is the baseline; a linked override never supplies it.
  test(`a linked worktree named ${name} with its own hooks path needs reconciliation and writes nothing`, t => {
    const fx = fixture(t);
    const { repo, git, run, sync } = fx;
    enroll(fx);
    trackHooks(fx);
    git('config', 'extensions.worktreeConfig', 'true');
    const linked = join(dirname(repo), name);
    git('worktree', 'add', '--detach', '-q', linked);
    git('-C', linked, 'config', '--worktree', 'core.hooksPath', '.other-hooks');
    assert.equal(git('-C', linked, 'config', '--get', 'core.hooksPath'), '.other-hooks');
    assert.equal(run('git', ['config', '--get', 'core.hooksPath']).status, 1, 'main worktree path stays unset');
    const lines = [];
    assert.throws(() => sync(undefined, true, line => lines.push(line)),
      /^Error: worktree-specific hooks override requires explicit reconciliation$/, lines.join('\n'));
    assert.equal(existsSync(join(repo, '.git/golems-boundary-hooks.json')), false, 'no shared custody record');
    assert.equal(existsSync(join(repo, '.git/golems-boundary-hooks')), false, 'no managed wrappers');
    assert.equal(run('git', ['config', '--get', 'core.hooksPath']).status, 1, 'main worktree path still unset');
    assert.throws(() => sync(), /^Error: worktree-specific hooks override requires explicit reconciliation$/);
  });
}
