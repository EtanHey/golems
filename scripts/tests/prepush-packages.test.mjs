// The real .githooks/pre-push in a scratch Git repository; only the long steps behind it are markers.
// Needs no installed packages itself.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { cpSync, existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const source = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const zero = '0'.repeat(40);

function fixture(t) {
  const top = mkdtempSync(join(tmpdir(), 'prepush-packages-'));
  t.after(() => rmSync(top, { recursive: true, force: true }));
  const root = join(top, 'repo');
  const write = (path, content) => {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    writeFileSync(join(root, path), content);
  };
  for (const path of ['.githooks/pre-push', 'scripts/ci/prepush-packages.mjs', 'scripts/ratchet/guarded-paths.sh',
    'scripts/ratchet/guarded-set.mjs', 'scripts/hooks/hook-paths.mjs'].filter(p => existsSync(join(source, p)))) // the base has no check
    cpSync(join(source, path), join(root, path), { recursive: true });
  write('scripts/ratchet/pre-push.mjs', "console.log('REACHED ' + process.argv[2]);\n");
  write('scripts/ci/prepush-touched.sh', 'echo REACHED touched\n');
  write('.gitignore', 'node_modules\n');
  write('package.json', '{"dependencies":{"parser":"1.0.0"},"devDependencies":{"browser":"1.0.0"}}');
  write('packages/one/package.json', '{"name":"one","dependencies":{"deep":"1.0.0"}}');
  const env = { PATH: process.env.PATH, HOME: top, LANG: 'C', GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null',
    GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@example.invalid', GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.invalid' };
  const git = (...args) => {
    const r = spawnSync('git', args, { cwd: root, env, encoding: 'utf8' });
    assert.equal(r.status, 0, r.stderr);
    return r.stdout.trim();
  };
  const change = path => { write(path, 'changed\n'); git('add', '-A'); git('commit', '-qm', 'x'); };
  git('init', '-q');
  change('README.md');
  git('update-ref', 'refs/remotes/origin/master', 'HEAD');
  return {
    git, change, write,
    install: (...names) => names.forEach(name => write(`node_modules/${name}/package.json`, '{}')),
    installAbove: name => write(`../node_modules/${name}/package.json`, '{}'),
    push: (head = git('rev-parse', 'HEAD')) => {
      const r = spawnSync('bash', ['.githooks/pre-push', 'origin', 'file:///unused'],
        { cwd: root, env, encoding: 'utf8', input: `refs/heads/demo ${head} refs/heads/demo ${zero}\n` });
      return { status: r.status, reached: r.stdout.includes('REACHED'), notes: r.stderr.split('\n').filter(l => l.startsWith('packages:')) };
    },
  };
}
function allowed(r, note) {
  assert.deepEqual([r.status, r.reached, r.notes.length], [0, true, note ? 1 : 0], r.notes.join('\n'));
  if (note) assert.match(r.notes[0], note);
}

test('a guarded push from a fresh checkout stops before any long step, detached too', t => {
  const f = fixture(t);
  f.change('scripts/ratchet/example.txt');
  for (const detach of [false, true]) {
    if (detach) f.git('checkout', '-q', '--detach');
    const r = f.push();
    assert.deepEqual([r.status, r.reached], [1, false]);
    assert.match(r.notes.join('\n'), /STOP .*none are installed \(parser, browser\); installing the packages bun\.lock pins, in the root folder of this checkout, is allowed, .*run: bun install --frozen-lockfile$/);
  }
  f.install('parser', 'browser');
  allowed(f.push());
});
test('a non-ASCII source name still warns about missing packages', t => {
  const f = fixture(t);
  f.git('config', 'core.quotePath', 'true');
  f.change('packages/one/שלום.js');
  allowed(f.push(), /none installed/);
});

test('one missing root package only warns on a guarded push', t => {
  const f = fixture(t);
  f.install('parser');
  f.change('scripts/ratchet/example.txt');
  allowed(f.push(), /WARNING not installed here: browser;/);
});
test('a package push whose workspace lacks its own dependency is left to the runner', t => {
  const f = fixture(t);
  f.install('parser', 'browser');
  f.change('packages/one/src/a.test.ts');
  allowed(f.push());
});
test('packages found in a parent folder count, as they do for Node', t => {
  const f = fixture(t);
  f.installAbove('parser');
  f.change('scripts/ratchet/example.txt');
  allowed(f.push(), /WARNING not installed here: browser;/);
});
test('without packages: docs and deletes pass silently; unguarded code and a dirty tree pass with a note', t => {
  const f = fixture(t);
  f.change('docs/a.md');
  allowed(f.push());
  allowed(f.push(zero));
  f.change('packages/one/src/a.ts');
  allowed(f.push(), /touched suites will run on GitHub only; .*bun install --frozen-lockfile$/);
  f.change('scripts/ratchet/example.txt');
  f.write('scripts/ratchet/example.txt', 'dirty\n');
  allowed(f.push(), /on GitHub only/);
});
