// The real .githooks/pre-push in a scratch Git repository; only the long steps behind it are markers.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { chmodSync, cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const source = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const zero = '0'.repeat(40);
const FIX = 'run: bun install --frozen-lockfile';

function fixture(t) {
  const top = mkdtempSync(join(tmpdir(), 'prepush-packages-'));
  t.after(() => rmSync(top, { recursive: true, force: true }));
  const root = join(top, 'repo');
  const write = (path, content) => {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    writeFileSync(join(root, path), typeof content === 'string' ? content : JSON.stringify(content));
  };
  for (const path of ['.githooks/pre-push', 'scripts/ci/prepush-packages.mjs', 'scripts/ci/prepush-touched.mjs',
    'scripts/ratchet/guarded-paths.sh', 'scripts/ratchet/guarded-set.mjs', 'scripts/hooks/hook-paths.mjs']) {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    cpSync(join(source, path), join(root, path));
  }
  write('scripts/ratchet/pre-push.mjs', "console.log('REACHED ' + process.argv[2]);\n");
  write('scripts/ci/prepush-touched.sh', 'echo REACHED touched\n');
  write('scripts/ci/bats-suites.json', { run: [], skip: {} });
  write('.github/workflows/golem-powers-skill-tests.yml', 'jobs: {script-tests: {steps: []}}\n');
  write('.github/workflows/security.yml', 'jobs: {}\n');
  write('.gitignore', 'node_modules\n');
  write('package.json', { name: 'demo', workspaces: ['packages/*'], dependencies: { yaml: '^2.0.0' } });
  write('packages/one/package.json', { name: '@demo/one', dependencies: { '@demo/two': 'workspace:*' } });
  write('packages/two/package.json', { name: '@demo/two', dependencies: { deep: '^1.0.0' } });
  write('packages/one/src/a.ts', 'export const a = 1;\n');
  write('packages/one/src/a.test.ts', "import { a } from './a';\n");
  const yaml = JSON.parse(readFileSync(new URL('package.json', packageDir('yaml')), 'utf8')).version;
  write('bun.lock', `{ "packages": { "yaml": ["yaml@${yaml}", ""], "deep": ["deep@1.2.0", ""],
    "@demo/one": ["@demo/one@workspace:packages/one"], "@demo/two": ["@demo/two@workspace:packages/two"], }, }\n`);
  const env = { PATH: process.env.PATH, HOME: top, LANG: 'C', GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null',
    GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@example.invalid', GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.invalid' };
  const git = (...args) => {
    const r = spawnSync('git', args, { cwd: root, env, encoding: 'utf8' });
    assert.equal(r.status, 0, r.stderr);
    return r.stdout.trim();
  };
  git('init', '-q');
  const commit = () => { git('add', '-A'); git('commit', '-qm', 'x'); return git('rev-parse', 'HEAD'); };
  git('update-ref', 'refs/remotes/origin/master', commit());
  return {
    root, write, git, commit,
    install: ({ deep = '1.2.0' } = {}) => {
      cpSync(fileURLToPath(packageDir('yaml')), join(root, 'node_modules/yaml'), { recursive: true });
      for (const name of ['one', 'two']) write(`node_modules/@demo/${name}/package.json`, { name: `@demo/${name}` });
      if (deep) write('node_modules/deep/package.json', { name: 'deep', version: deep });
    },
    push: (head = git('rev-parse', 'HEAD')) => {
      const r = spawnSync('bash', ['.githooks/pre-push', 'origin', 'file:///unused'], { cwd: root, env, encoding: 'utf8',
        input: `refs/heads/demo ${head} refs/heads/demo ${zero}\n` });
      return { status: r.status, stderr: r.stderr, reached: r.stdout.includes('REACHED') };
    },
  };
}
function packageDir(name) {
  return new URL('.', new URL(import.meta.resolve(`${name}/package.json`)));
}
function stopped(r, detail) {
  assert.equal(r.status, 1, r.stderr);
  assert.equal(r.reached, false, 'a long step started');
  assert.ok(r.stderr.includes(detail) && r.stderr.includes(FIX), r.stderr);
}
function passed(r) {
  assert.equal(r.status, 0, r.stderr);
  assert.equal(r.reached, true);
  assert.doesNotMatch(r.stderr, /STOP|not checked/);
}

test('a guarded push without packages stops before any long step; with packages it runs', t => {
  const f = fixture(t);
  f.write('scripts/ratchet/example.txt', 'x'); f.commit();
  stopped(f.push(), 'missing packages (yaml)');
  f.git('checkout', '-q', '--detach');
  stopped(f.push(), 'missing packages (yaml)');
  f.install();
  passed(f.push());
});
test('an install that differs from the lockfile stops a guarded push', t => {
  const f = fixture(t);
  f.install();
  f.write('node_modules/yaml/package.json', { name: 'yaml', version: '1.0.0' });
  f.write('scripts/ratchet/example.txt', 'x'); f.commit();
  stopped(f.push(), 'do not match bun.lock (yaml 1.0.0, lockfile ');
});
test('a dirty guarded checkout is left alone: pre-push.mjs installs its own scratch checkout', t => {
  const f = fixture(t);
  f.write('scripts/ratchet/example.txt', 'x'); f.commit();
  f.write('scripts/ratchet/example.txt', 'dirty');
  passed(f.push());
});
test('without packages, docs and deletes pass silently and unguarded code passes with a note', t => {
  const f = fixture(t);
  f.write('docs/a.md', 'x'); f.commit();
  const docs = f.push();
  passed(docs); assert.doesNotMatch(docs.stderr, /packages:/);
  passed(f.push(zero));
  f.write('packages/one/src/a.ts', 'export const a = 2;\n'); f.commit();
  const code = f.push();
  passed(code); assert.match(code.stderr, /touched suites will run on GitHub only/); assert.ok(code.stderr.includes(FIX));
});
test('an incomplete install stops only a push that selects tests of an affected package', t => {
  const f = fixture(t);
  f.install({ deep: null });
  f.write('packages/one/README.md', 'x'); f.commit();
  passed(f.push());
  f.write('packages/one/src/a.ts', 'export const a = 2;\n'); f.commit();
  stopped(f.push(), 'missing packages (deep)');
  f.install({ deep: '1.0.0' });
  stopped(f.push(), 'deep 1.0.0, lockfile 1.2.0');
  f.install();
  passed(f.push());
});
test('packages installed in a parent folder count, as they do for Node', t => {
  const f = fixture(t);
  f.write('scripts/ratchet/example.txt', 'x'); f.commit();
  f.install();
  cpSync(join(f.root, 'node_modules'), join(f.root, '../node_modules'), { recursive: true });
  rmSync(join(f.root, 'node_modules'), { recursive: true });
  passed(f.push());
});
test('local-run.sh stops the same way before any network call', t => {
  const f = fixture(t);
  mkdirSync(join(f.root, 'bin'));
  cpSync(join(source, 'scripts/ratchet/local-run.sh'), join(f.root, 'scripts/ratchet/local-run.sh'));
  f.write('bin/gh', '#!/bin/sh\necho REACHED gh >&2\nexit 9\n');
  chmodSync(join(f.root, 'bin/gh'), 0o755);
  const run = () => spawnSync('bash', ['scripts/ratchet/local-run.sh', '--pr', '7'], { cwd: f.root, encoding: 'utf8',
    env: { PATH: `${join(f.root, 'bin')}:${process.env.PATH}`, HOME: join(f.root, '..'), LANG: 'C' } });
  const missing = run();
  assert.equal(missing.status, 2, missing.stderr);
  assert.ok(missing.stderr.includes('missing packages (yaml)') && missing.stderr.includes(FIX), missing.stderr);
  assert.doesNotMatch(missing.stderr, /REACHED gh/);
  f.install();
  assert.match(run().stderr, /REACHED gh/);
});
