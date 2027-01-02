import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, cpSync, rmSync, readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';

const source = resolve('.');
function pushHistory(t, marker, depth = 1) {
  const root = mkdtempSync(join(source, 'docs.local/n4b/history-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const env = { PATH: process.env.PATH, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
  function checked(command, ...args) {
    const r = spawnSync(command, args, { cwd: root, env, encoding: 'utf8' });
    assert.equal(r.status, 0, r.stderr);
    return r.stdout.trim();
  }
  const git = (...args) => checked('git', ...args);
  git('init', '-q', '-b', 'topic');
  git('config', 'user.name', 'Fixture');
  git('config', 'user.email', 'fixture@example.org');
  mkdirSync(join(root, 'scripts/ci'), { recursive: true });
  for (const file of ['publish-boundary-policy.yaml', 'publish-boundary-known-violations.sha256',
    'check-publish-boundary.sh', 'ci/prepush-touched.mjs', 'ci/boundary-history-shards.sh', 'ci/boundary-history-cache.py'])
    cpSync(join(source, 'scripts', file), join(root, 'scripts', file));
  // Stop at the next unrelated gate after a successful scan.
  writeFileSync(join(root, 'scripts/ci/check-model-role-drift.mjs'), 'process.exit(42)');
  writeFileSync(join(root, '.publish-boundary-allow'), '');
  git('add', '.publish-boundary-allow', 'scripts/publish-boundary-policy.yaml', 'scripts/publish-boundary-known-violations.sha256');
  const clean = git('write-tree');
  writeFileSync(join(root, 'profile.txt'), ['home', 'address: fixture street'].join(' '));
  git('add', 'profile.txt');
  const flagged = git('write-tree');
  const commit = (name, ...parents) => git('commit-tree', marker === name ? flagged : clean,
    '-m', name, ...parents.flatMap(p => ['-p', p]));
  const start = commit('start');
  const old = commit('old', start);
  git('update-ref', 'refs/remotes/origin/topic', old);
  let master = start;
  for (let i = 0; i < depth; i++) master = commit('master-' + i, master);
  git('update-ref', 'refs/remotes/origin/master', master);
  const merge = commit('merge', old, master);
  const tip = commit('tip', merge);
  git('update-ref', 'HEAD', tip);
  git('read-tree', tip);
  const expected = git('rev-list', '--reverse', old + '..HEAD').split('\n');
  assert.deepEqual(checked('bash', 'scripts/ci/boundary-history-shards.sh', old, '0', '1').split('\n'), expected);
  function scan(commits) {
    const r = spawnSync(process.execPath, ['scripts/ci/prepush-touched.mjs'], {
      cwd: root, env: { ...env, GIT_TRACE: join(root, 'trace') }, encoding: 'utf8',
      input: `refs/heads/topic ${tip} refs/heads/topic ${old}\n`,
    });
    const output = r.stdout + r.stderr;
    assert.equal(r.status, marker ? 1 : 42, output);
    assert.ok(output.includes(`history scan: commits=${commits.length} `), output);
    const trees = [...readFileSync(join(root, 'trace'), 'utf8').matchAll(/ read-tree ([a-f0-9]+)/g)].map(m => m[1]);
    assert.deepEqual(trees.sort(), [...commits].sort());
    if (marker) assert.ok(output.includes(`commit ${marker === 'merge' ? merge : tip}:`), output);
  }
  scan([merge, tip]);
  if (!marker) {
    git('update-ref', '-d', 'refs/remotes/origin/master');
    git('update-ref', 'refs/heads/origin/master', master);
    writeFileSync(join(root, 'trace'), '');
    scan(expected);
    // An unusable tracking ref must not shrink the range either.
    git('tag', '-a', 'fixture', '-m', 'fixture', master);
    git('update-ref', 'refs/remotes/origin/master', git('rev-parse', 'refs/tags/fixture'));
    const fallback = spawnSync('bash', ['scripts/ci/boundary-history-shards.sh', old], {
      cwd: root, env: { ...env, PUBLISH_BOUNDARY_PRE_PUSH: '1' }, encoding: 'utf8',
    });
    assert.equal(fallback.status, 0, fallback.stderr);
    assert.deepEqual(fallback.stdout.trim().split('\n'), expected);
  }
}

test('push history scans only two trees after thirty master commits and all without the tracking ref', t => pushHistory(t, null, 30));
test('push history refuses a marker in the new tip', t => pushHistory(t, 'tip'));
test('push history refuses a marker repaired after the merge', t => pushHistory(t, 'merge'));

const bunLane = 'node scripts/ci/run-lanes.mjs scripts/ci/bun-suites.json';
const fixturePython = spawnSync('python3', ['-c', 'import sys; print(sys.executable)'], { encoding: 'utf8', env: { PATH: process.env.PATH } }).stdout.trim();
mkdirSync(join(source, 'docs.local/n4b'), { recursive: true });
function fixture(t, paths, options = {}) {
  const root = mkdtempSync(join(source, 'docs.local/n4b/fake-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  for (const dir of ['scripts/ci', 'scripts/tests', '.github/workflows', 'bin', 'skills/golem-powers/example/tests', 'packages/demo/src/__tests__'])
    mkdirSync(join(root, dir), { recursive: true });
  for (const name of ['prepush-touched.sh', 'prepush-touched.mjs', 'run-bats-suites.mjs', 'run-lanes.mjs'])
    cpSync(join(source, 'scripts/ci', name), join(root, 'scripts/ci', name));
  writeFileSync(join(root, 'scripts/ci/bats-suites.json'), JSON.stringify({ run: ['test-example.bats'], skip: {} }));
  writeFileSync(join(root, 'scripts/ci/bun-suites.json'), '{"units":[]}');
  writeFileSync(join(root, 'scripts/tests/test-example.bats'), '# scripts/example.sh skills/golem-powers/example/');
  writeFileSync(join(root, 'scripts/tests/example.test.mjs'), "// scripts/example.sh\n");
  writeFileSync(join(root, 'scripts/tests/other.test.mjs'), '// other');
  writeFileSync(join(root, 'skills/golem-powers/example/tests/test_example.py'), '# test');
  writeFileSync(join(root, '.github/workflows/golem-powers-skill-tests.yml'), `jobs:
  script-tests:
    steps:
      - run: ${bunLane}
      ${options.files?.['scripts/ci/node-suites.json'] ? '- run: node scripts/ci/run-lanes.mjs scripts/ci/node-suites.json' : ''}
      - run: node --test scripts/tests/example.test.mjs scripts/tests/other.test.mjs
      ${options.sync ? '- run: python -B -m unittest discover -s scripts/tests -p test_sync.py >"$RUNNER_TEMP/sync.log" 2>&1 &' : ''}
      - run: ${debt.join(' ')}
  python-skill-tests:
    steps:
      - name: Pristine split baseline gate
        run: python scripts/ci/pristine-harness.py check-and-verify
`);
  writeFileSync(join(root, '.github/workflows/security.yml'),
    'jobs:\n  lint:\n    steps:\n      - run: ' + quoted.join(' ') + '\n');
  mkdirSync(join(root, 'scripts/ratchet'));
  writeFileSync(join(root, 'scripts/ratchet', 'rows.json'), JSON.stringify({ rows: [{
    id: 'size-skill-capped', ceiling: 100,
    command: 'python3 ' + join('scripts/ratchet', 'measure-code.py') + ' --bytes skills/golem-powers/capped/SKILL.md',
  }] }));
  if (options.skillBats) writeFileSync(join(root, 'skills/golem-powers/example/tests/example.bats'), '# test');
  if (options.missingYaml) {
    mkdirSync(join(root, 'node_modules/yaml'), { recursive: true });
    writeFileSync(join(root, 'node_modules/yaml/package.json'), '{"type":"module","exports":"./index.mjs"}');
    writeFileSync(join(root, 'node_modules/yaml/index.mjs'), "export { parse } from './not-installed.mjs';");
  }
  for (const [path, content] of Object.entries(options.files || {})) {
    mkdirSync(join(root, path, '..'), { recursive: true });
    writeFileSync(join(root, path), content);
  }
  if (!options.args?.includes('--list')) {
    mkdirSync(join(root, 'scripts/tests/fixtures'), { recursive: true });
    writeFileSync(join(root, 'scripts/tests/fixtures/split-comments.json'), JSON.stringify({
      files: { 'live.py': {} }, transitions: [{ original_path: 'original.py', parts: ['part.py'] }],
    }));
  }
  const log = join(root, 'commands');
  writeFileSync(log, '');
  const fake = `#!${fixturePython}
import json, os, sys
args = sys.argv[1:]
name = os.path.basename(sys.argv[0])
with open(os.environ['COMMAND_LOG'], 'a') as f: f.write(json.dumps([name] + args, separators=(',', ':')) + '\\n')
if name == 'git':
    if args[0] == 'diff':
        sys.stdout.buffer.write(${JSON.stringify(paths.join('\0') + (paths.length ? '\0' : ''))}.encode().replace(b'\\\\0', b'\\0'))
    elif args[0] == 'merge-base': print('base')
    elif args[0] == 'rev-parse': print('fixture-head')
    elif args[0] == 'ls-files' and 'packages' in args:
        sys.stdout.buffer.write(b'\\0'.join(os.path.join(d, f).encode() for top in args[args.index('--')+1:] for d, _, files in os.walk(top) for f in files))
    elif args[0] == 'ls-files': print('skills/golem-powers/example/SKILL.md')
    sys.exit(int(os.environ.get('GIT_FAIL', '0')))
if name == 'python' and '-c' in args and os.environ.get('NO_PYTEST'):
    sys.exit(1)
if name == 'bash' and 'run-skill-tests.sh' in ' '.join(args):
    print('skills/golem-powers/example/tests')
if name == 'python' and '-m' in args and 'pytest' in args and os.environ.get('PYTEST_EXIT'):
    sys.exit(int(os.environ['PYTEST_EXIT']))
if os.environ.get('FAIL_ONCE') == ' '.join([name] + args):
    marker = os.path.join(os.environ['HOME'], 'failed-once')
    if not os.path.exists(marker):
        with open(marker, 'w') as f: f.write('failed')
        for i in range(60): print('first failure line ' + str(i))
        sys.exit(9)
command = ' '.join([name] + args)
if command == os.environ.get('FAIL_COMMAND') or (os.environ.get('FAIL_PREFIX') and command.startswith(os.environ['FAIL_PREFIX'])):
    print('persistent failure output')
    sys.exit(int(os.environ.get('FAIL_EXIT', '7')))
sys.exit(0)
`;
  for (const name of ['git', 'bash', 'python', 'node', 'bun', ...(options.noBats ? [] : ['bats'])]) {
    // The real node starts the runner; only its child commands use the shim.
    writeFileSync(join(root, 'bin', name), fake, { mode: 0o755 });
  }
  if (options.brokenInterpreter) writeFileSync(join(root, 'bin/broken'), '#!./missing-interpreter\n', { mode: 0o755 });
  const env = { PATH: options.isolatedPath ? `${root}/bin` : `${root}/bin:${process.env.PATH}`, COMMAND_LOG: log, HOME: root,
    TMP_BLOCK_LEDGER: join(root, 'ledger.jsonl'), PYTHON_BIN: 'python', ...options };
  const result = spawnSync(process.execPath, [join(root, 'scripts/ci/prepush-touched.mjs'), ...(options.args ?? ['base..head'])],
    { cwd: root, env, input: options.input ?? '', encoding: 'utf8' });
  return { ...result, log: readFileSync(log, 'utf8'), root };
}
test('a master merge selects earlier branch work and excludes master work', t => {
  const { root } = fixture(t, [], { args: ['--list', 'base..head'] });
  const env = { PATH: process.env.PATH, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
  function run(cmd, args, input = '') {
    const r = spawnSync(cmd, args, { cwd: root, env, input, encoding: 'utf8' });
    assert.equal(r.status, 0, r.stderr);
    return r.stdout.trim();
  }
  const git = (...args) => run('git', args);
  git('init', '-q', '-b', 'topic');
  git('config', 'user.name', 'Fixture');
  git('config', 'user.email', 'fixture@example.org');
  const own = 'scripts/tests/example.test.mjs', theirs = 'scripts/tests/other.test.mjs';
  git('add', own, theirs);
  git('commit', '-qm', 'start');
  git('branch', 'master');
  git('update-ref', 'refs/remotes/origin/master', 'HEAD');
  writeFileSync(join(root, own), '// branch');
  git('commit', '-qam', 'first');
  const first = git('rev-parse', 'HEAD');
  function select(remote, explicit = false) {
    const head = git('rev-parse', 'HEAD');
    const args = ['scripts/ci/prepush-touched.mjs', '--list'];
    if (explicit) args.push(remote + '..' + head);
    return JSON.parse(run(process.execPath, args, `refs/heads/topic ${head} refs/heads/topic ${remote}\n`))
      .suites.map(s => s.path).filter(p => p === own || p === theirs);
  }
  writeFileSync(join(root, theirs), '// second');
  git('commit', '-qam', 'second');
  assert.deepEqual(select(first), [theirs]);
  git('update-ref', '-d', 'refs/remotes/origin/master');
  assert.deepEqual(select(first), [theirs]);
  const unrelated = git('commit-tree', git('write-tree'), '-m', 'unrelated');
  git('update-ref', 'refs/remotes/origin/master', unrelated);
  assert.deepEqual(select(first), [theirs]);
  git('revert', '--no-edit', 'HEAD');
  git('checkout', '-q', 'master');
  writeFileSync(join(root, theirs), '// master');
  git('commit', '-qam', 'upstream');
  git('update-ref', 'refs/remotes/origin/master', 'HEAD');
  git('checkout', '-q', 'topic');
  git('merge', '-q', '--no-edit', 'master');
  assert.deepEqual(select(first), [own]);
  assert.deepEqual(select(first, true), [theirs]);
  assert.deepEqual(select('f'.repeat(40)), [own]);
});

test('directory listings visit each scripts directory once per selection', t => {
  for (const path of ['packages/demo/src/index.ts', 'scripts/example.sh', null]) {
    const r = fixture(t, [path].filter(Boolean), {
      args: ['--list', path ? 'base..head' : '--all'], NODE_OPTIONS: '--require=./trace.cjs',
      files: {
        'trace.cjs': `const fs = require('node:fs'), read = fs.readdirSync;
          fs.readdirSync = (dir, opts) => {
            const entries = read(dir, opts);
            if (String(dir).startsWith('scripts')) fs.appendFileSync('dirs', dir + '\\n');
            return entries;
          };
          require('node:module').syncBuiltinESMExports();`,
        'scripts/tests/nested/test_child.py': '# scripts/example.sh',
        'scripts/tests/_archive/test_old.py': '# ignored',
        'scripts/test_root.py': '# scripts/example.sh',
      },
    });
    assert.equal(r.status, 0, r.stderr);
    const dirs = readFileSync(join(r.root, 'dirs'), 'utf8').trim().split('\n');
    assert.deepEqual(dirs.sort(), ['scripts', 'scripts/ci', 'scripts/ratchet', 'scripts/tests', 'scripts/tests/nested']);
    const selected = JSON.parse(r.stdout).suites.filter(s => s.path.endsWith('.py')).map(s => s.path);
    assert.deepEqual(selected, path?.startsWith('packages/') ? [] : ['scripts/tests/nested/test_child.py', 'scripts/test_root.py']);
  }
});

const quoted = ['node', '--test', join('scripts/tests', 'check-quoted-heredocs.test.mjs')];
const debt = ['bun', 'test', './' + join('scripts/tests', 'ratchet-debt.test.mjs')];
function skillChecks(t, path, expected) {
  const r = fixture(t, [path], { args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  const checks = JSON.parse(r.stdout).suites.filter(s =>
    s.path === quoted[2] || s.path === debt[2].slice(2));
  assert.deepEqual(checks.map(s => s.command), expected, path);
  for (const check of checks) assert.equal(check.direct, true);
}
test('skill text selects the quoted heredoc check', t => {
  for (const file of ['references/guide.md', 'scripts/run.sh', 'SKILL.md'])
    skillChecks(t, 'skills/golem-powers/example/' + file, [quoted]);
  skillChecks(t, 'scripts/example.sh', []);
  skillChecks(t, 'skills/golem-powers/example/tool.py', []);
});
test('skill text with a byte ceiling selects both direct checks', t => {
  skillChecks(t, 'skills/golem-powers/capped/SKILL.md', [quoted, debt]);
  skillChecks(t, 'skills/golem-powers/capped/guide.md', [quoted]);
});
test('skill changes scope pytest and cheap gates without unrelated pristine work', t => {
  const r = fixture(t, ['skills/golem-powers/example/SKILL.md']);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.log, /"bash","scripts\/ci\/run-skill-tests.sh","example"/);
  assert.match(r.log, /"python","-m","pytest","skills\/golem-powers\/example\/tests","-q"/);
  assert.doesNotMatch(r.log, /pristine-harness.py.*check/);
  assert.match(r.log, /check-publish-boundary.sh/);
  assert.match(r.log, /check-model-role-drift.mjs/);
  assert.match(r.log, /canon-drift-lint.mjs/);
  assert.doesNotMatch(r.log, /other.test.mjs/);
});
test('script changes select importing node and bats suites', t => {
  const r = fixture(t, ['scripts/example.sh']);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.log, /example.test.mjs/);
  assert.match(r.log, /run-bats-suites.mjs.*--run.*test-example.bats/);
  assert.doesNotMatch(r.log, /other.test.mjs/);
});
test('push selection and whole-checkout listing match tracked pytest and launchd tests', t => {
  const git = spawnSync('git', ['ls-files', '-z', '--', 'scripts/tests', 'launchd'], { encoding: 'utf8' });
  assert.equal(git.status, 0, git.stderr);
  const tracked = git.stdout.split('\0').filter(Boolean);
  const python = tracked.filter(p => p.startsWith('scripts/tests/') && p.endsWith('.py'));
  const launchd = tracked.filter(p => p.startsWith('launchd/'));
  const expected = [
    ...python.filter(p => p.split('/').at(-1).startsWith('test_') || p.endsWith('_test.py')),
    ...launchd.filter(p => /[._-](test|spec)\.[cm]?[jt]sx?$/.test(p)),
  ].sort();

  // An unmapped script selects the full script inventory. Empty stand-ins keep
  // explicit workflow entries and source references from masking discovery.
  const files = Object.fromEntries([...python, ...launchd].map(p => [p, '']));
  const push = fixture(t, ['scripts/unmapped.sh', 'launchd/install.sh'], { files });
  assert.equal(push.status, 0, push.stderr);
  const commands = push.log.trim().split('\n').map(line => JSON.parse(line));
  const selected = commands.filter(cmd => cmd.includes('pytest') || cmd.includes('--test') || cmd.includes('test'))
    .flat().map(arg => arg.replace(/^\.\//, ''))
    .filter(p => p.startsWith('launchd/') || (p.startsWith('scripts/tests/') && p.endsWith('.py')));
  assert.deepEqual(selected.sort(), expected);

  const checkout = spawnSync(process.execPath, ['scripts/ci/prepush-touched.mjs', '--list', '--all'],
    { encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 });
  assert.equal(checkout.status, 0, checkout.stderr);
  const listed = JSON.parse(checkout.stdout).suites
    .filter(s => s.patternSelected || s.path?.startsWith('launchd/')).map(s => s.path);
  assert.deepEqual(listed.sort(), expected);
});

const installer = 'scripts/tests/launchd-install.test.mjs';
const transaction = 'scripts/tests/launchd-job-transaction.test.mjs';
const digest = 'scripts/tests/test-digest-unload.bats';
const consumers = ['launchd-release-payload', 'stalker-morning-launchd', 'launchd-names',
  'google-drive-oauth-guard', 'stalker-launchd-adoption'].map(name => `scripts/tests/${name}.test.mjs`);
function launchdSelection(t, file) {
  const paths = readdirSync(join(source, 'launchd')).filter(p => /\.(sh|test\.mjs)$/.test(p)).map(p => 'launchd/' + p);
  const files = Object.fromEntries([installer, transaction, digest, 'scripts/ci/bun-suites.json',
    'scripts/ci/node-suites.json', ...consumers, ...paths]
    .map(path => [path, readFileSync(join(source, path), 'utf8')]));
  files['scripts/ci/bats-suites.json'] = JSON.stringify({ run: ['test-digest-unload.bats'], skip: {} });
  files['scripts/tests/another-consumer.test.mjs'] = '// launchd/' + file;
  const r = fixture(t, ['launchd/' + file], { files, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  return JSON.parse(r.stdout);
}
for (const [file, checks] of [
  ['install-job.sh', 'both'], ['install.sh', 'both'], ['check-disk-keeper.sh', 'both'],
  ['job-app-program.mjs', 'both'], ['job-status.mjs', 'portable'],
  ['unload-label.sh', 'both+digest'], ['render-plist.sh', 'both+digest'],
  ['install-stalker-morning-digest.sh', 'digest'], ['README.md', 'none'],
]) {
  test(`launchd selection for a change only to ${file}`, t => {
    const { suites, bats } = launchdSelection(t, file);
    const commands = suites.map(s => s.command.join(' ')).sort();
    if (checks === 'none') return assert.deepEqual([...commands, ...bats], []);
    const expected = [];
    if (checks.startsWith('both')) expected.push('bun test --no-env-file ./' + transaction);
    if (checks.startsWith('both') || checks === 'portable') expected.push('bun test ./' + installer);
    assert.deepEqual(commands.filter(c => expected.includes(c)), expected, 'installer change missed its transaction or portable checks');
    if (checks.endsWith('digest')) assert.deepEqual(bats, [digest], 'digest change missed its departure checks');
  });
}
for (const file of ['install.sh', 'install-job.sh', 'install-stalker-morning-digest.sh', 'unload-label.sh', 'render-plist.sh', 'adopt-job-app.mjs']) {
  test(`launchd consumer discovery for ${file}`, t => {
    const { suites } = launchdSelection(t, file);
    const expected = [...consumers, 'scripts/tests/another-consumer.test.mjs', 'launchd/adopt-job-app.test.mjs'];
    assert.deepEqual(expected.filter(path => !suites.some(s => s.path === path)), [], 'missed launchd consumers');
    assert.deepEqual(suites.find(s => s.path === 'launchd/adopt-job-app.test.mjs').command, ['node', '--test', 'launchd/adopt-job-app.test.mjs']);
    assert.ok(!suites.some(s => s.path === 'scripts/tests/other.test.mjs'));
  });
}
test('changed unlisted mjs tests select their static import runtime', t => {
  const files = {
    'scripts/tests/new-bun-single.test.mjs': "import { test } from 'bun:test';\n",
    'scripts/tests/new-bun-double.test.mjs': 'import { test } from "bun:test";\n',
    'scripts/tests/new-node.test.mjs': "import { test } from 'node:test';\n",
  };
  const r = fixture(t, Object.keys(files), { files, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  const suites = JSON.parse(r.stdout).suites;
  for (const path of Object.keys(files)) {
    assert.deepEqual(suites.find(s => s.path === path)?.command,
      path.includes('new-bun-') ? ['bun', 'test', '--no-env-file', `./${path}`] : ['node', '--test', path]);
  }
});
test('docs skip suites but retain cheap gates', t => {
  const r = fixture(t, ['README.md']);
  assert.equal(r.status, 0, r.stderr);
  assert.doesNotMatch(r.log, /pytest|--test|pristine-harness.py/);
  assert.match(r.log, /check-publish-boundary.sh/);
});
test('failures block and print the failing command', t => {
  const r = fixture(t, ['scripts/example.sh'], { FAIL_COMMAND: 'node --test scripts/tests/example.test.mjs' });
  assert.equal(r.status, 7);
  assert.match(r.stderr, /FAIL.*node --test scripts\/tests\/example.test.mjs/);
});
test('a suite that exits 75 itself fails with 1, because 75 means a wait for a heavy slot', t => {
  const r = fixture(t, ['scripts/example.sh'], { FAIL_COMMAND: 'node --test scripts/tests/example.test.mjs', FAIL_EXIT: '75' });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /FAIL node --test scripts\/tests\/example.test.mjs \(75\)/);
});
test('stdin refs handle new branches, multiple refs, and delete-only pushes', t => {
  const r = fixture(t, ['README.md'], { args: [], input: `refs/heads/a tip refs/heads/a old\nrefs/heads/b next refs/heads/b ${'0'.repeat(40)}\n` });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.log, /old\.\.tip/);
  assert.match(r.log, /base\.\.next/);
  const deleted = fixture(t, [], { args: [], input: `refs/heads/a ${'0'.repeat(40)} refs/heads/a old\n` });
  assert.equal(deleted.status, 0, deleted.stderr);
  assert.doesNotMatch(deleted.log, /check-publish-boundary/);
});
test('local unittest discovery leaves workflow redirection to the shell', t => {
  const r = fixture(t, ['scripts/unknown.sh'], { sync: true, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  const suite = JSON.parse(r.stdout).suites.find(s => s.path === 'scripts/tests/test_sync.py');
  assert.deepEqual(suite.command, 'python -B -m unittest discover -s scripts/tests -p test_sync.py'.split(' '));
});
test('Bun lane discovery keeps individual paths and offline flags', t => {
  const commands = [
    ['bun', '--no-install', 'test', './scripts/tests/offline.test.ts'],
    ['bun', 'test', './scripts/tests/example.test.mjs', './scripts/tests/other.test.mjs'],
  ];
  const r = fixture(t, ['scripts/unknown.sh'], { args: ['--list', 'base..head'], files: {
    '.github/workflows/golem-powers-skill-tests.yml':
      'jobs:\n  script-tests:\n    steps:\n      - run: node scripts/ci/run-lanes.mjs scripts/ci/bun-suites.json\n',
    'scripts/ci/bun-suites.json': JSON.stringify({ units: commands.map(command => ({ command })) }),
  } });
  assert.equal(r.status, 0, r.stderr);
  const suites = JSON.parse(r.stdout).suites;
  for (const command of [commands[0], ...commands[1].slice(2).map(path => ['bun', 'test', path])])
    assert.ok(suites.some(s => s.command.join(' ') === command.join(' ')), command.join(' '));
});

test('Node lane discovery selects Node files and preserves both Bun flag sets', t => {
  const commands = [
    ['node', '--test', 'scripts/tests/one.test.mjs', 'scripts/tests/two.test.mjs'],
    ['bun', 'test', '--no-env-file', './scripts/tests/standalone.test.ts'],
    ['bun', 'test', './scripts/tests/moved.test.ts'],
  ];
  const r = fixture(t, ['scripts/unknown.sh'], { args: ['--list', 'base..head'], files: {
    '.github/workflows/golem-powers-skill-tests.yml':
      `jobs:\n  script-tests:\n    steps:\n      - run: ${bunLane}\n      - run: node scripts/ci/run-lanes.mjs scripts/ci/node-suites.json\n`,
    'scripts/ci/node-suites.json': JSON.stringify({ units: commands.map(command => ({ command })) }),
  } });
  assert.equal(r.status, 0, r.stderr);
  const suites = JSON.parse(r.stdout).suites;
  for (const command of [...commands[0].slice(2).map(path => ['node', '--test', path]), ...commands.slice(1)])
    assert.ok(suites.some(s => s.command.join(' ') === command.join(' ')), command.join(' '));
});

test('Bun lane discovery reads command words across whitespace and quoting changes', t => {
  const r = fixture(t, ['scripts/unknown.sh'], { args: ['--list', 'base..head'], files: {
    '.github/workflows/golem-powers-skill-tests.yml': `jobs:
  script-tests:
    steps:
      - run: |
          node   "./scripts/ci/run-lanes.mjs"   'scripts/ci/bun-suites.json' # lanes
`,
    'scripts/ci/bun-suites.json': JSON.stringify({ units: [
      { command: ['bun', '--no-install', 'test', './scripts/tests/offline.test.ts'] },
    ] }),
  } });
  assert.equal(r.status, 0, r.stderr);
  assert.ok(JSON.parse(r.stdout).suites.some(s => s.command.join(' ') === 'bun --no-install test ./scripts/tests/offline.test.ts'));
});

test('Bun lane discovery stops when the workflow command is missing or unsupported', t => {
  for (const command of ['echo skipped', 'echo ' + bunLane, bunLane + ' --unknown']) {
    const r = fixture(t, ['scripts/unknown.sh'], { args: ['--list', 'base..head'], files: {
      '.github/workflows/golem-powers-skill-tests.yml': 'jobs:\n  script-tests:\n    steps:\n      - run: ' + command + '\n',
    } });
    assert.notEqual(r.status, 0);
    assert.match(r.stderr, /script-tests.*expected node scripts\/ci\/run-lanes\.mjs scripts\/ci\/bun-suites\.json/);
    assert.equal(r.stdout, '');
  }
});

test('Python lane discovery keeps the legacy interpreter and explicit pytest command', t => {
  const commands = [
    'python3.9 -B -m unittest discover -s scripts/tests -p test_sync.py',
    'python -m pytest -q scripts/tests/test_explicit.py',
  ].map(line => line.split(' '));
  const r = fixture(t, ['scripts/unknown.sh'], { args: ['--list', 'base..head'], files: {
    '.github/workflows/golem-powers-skill-tests.yml':
      `jobs:\n  script-tests:\n    steps:\n      - run: ${bunLane}\n      - run: node scripts/ci/run-lanes.mjs scripts/ci/python-suites-1.json\n`,
    'scripts/ci/python-suites-1.json': JSON.stringify({ units: commands.map(command => ({ command })) }),
  } });
  assert.equal(r.status, 0, r.stderr);
  const suites = JSON.parse(r.stdout).suites;
  for (const command of commands) assert.ok(suites.some(s => s.command.join(' ') === command.join(' ')));
});

test('unknown script mappings fall back to CI script suites', t => {
  const r = fixture(t, ['scripts/unknown.sh']);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.log, /other.test.mjs/);
});
test('git errors fail closed', t => {
  const r = fixture(t, [], { GIT_FAIL: '3' });
  assert.notEqual(r.status, 0);
  assert.match(r.stderr, /git diff/);
});
test('escape hatch is loud and writes the existing bypass ledger schema', t => {
  const r = fixture(t, [], { GOLEMS_PREPUSH_TOUCHED: '0' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /SKIP.*GOLEMS_PREPUSH_TOUCHED=0/);
  const entry = JSON.parse(readFileSync(join(r.root, 'ledger.jsonl'), 'utf8'));
  assert.equal(entry.hatch, 'GOLEMS_PREPUSH_TOUCHED=0');
  assert.equal(entry.cwd, r.root);
});

test('empty stdin uses the branch merge-base range', t => {
  const r = fixture(t, ['README.md'], { args: [] });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.log, /base\.\.HEAD/);
});
test('an unwritable ledger blocks the escape hatch', t => {
  const r = fixture(t, [], { GOLEMS_PREPUSH_TOUCHED: '0', TMP_BLOCK_LEDGER: source });
  assert.notEqual(r.status, 0);
  assert.doesNotMatch(r.stderr, /SKIP/);
});
test('package source selects its own tests and changed tests run themselves', t => {
  const files = {
    'packages/demo/src/__tests__/alias.test.ts': "import { fn } from '../widget.js'",
    'packages/demo/src/widget.test.ts': '',
    'packages/demo/src/edited.test.ts': '',
    'packages/demo/src/other.test.ts': '',
  };
  const r = fixture(t, ['packages/demo/src/widget.ts', 'packages/demo/src/edited.test.ts'], { files });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.log, /"bun","test","--no-env-file"/);
  for (const path of Object.keys(files).slice(0, 3)) assert.ok(r.log.includes('./' + path), r.log);
  assert.doesNotMatch(r.log, /other.test.ts/);
});
test('Python module imports select pytest without a literal source filename', t => {
  const files = {
    'packages/demo/src/test_widget.py': 'from widget import fn',
    'packages/demo/src/test_client.py': 'import widget as w',
    'packages/demo/src/test_nested.py': 'from .lib.widget import fn',
    'packages/demo/src/test_other.py': 'from widget_tools import fn',
    'packages/other/src/test_client.py': 'import widget',
  };
  const r = fixture(t, ['packages/demo/src/widget.py'], { files, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  const commands = JSON.parse(r.stdout).suites.map(s => s.command.join(' ')).sort();
  assert.deepEqual(commands, Object.keys(files).slice(0, 3).map(p => 'python -m pytest ' + p + ' -q').sort());
});

test('Python test names select their module even without an import', t => {
  const files = {
    'packages/demo/tests/test_widget.py': '',
    'packages/demo/tests/widget_test.py': '',
    'packages/demo/tests/test_widgets.py': '',
  };
  const r = fixture(t, ['packages/demo/src/widget.py'], { files, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  assert.deepEqual(JSON.parse(r.stdout).suites.map(s => s.path).sort(), Object.keys(files).slice(0, 2));
});

test('package Python tests use pytest for both a source reference and a changed test', t => {
  const files = {
    'packages/demo/src/__tests__/test_widget.py': 'source = "widget.py"',
    'packages/demo/src/__tests__/test_edited.py': '',
  };
  const r = fixture(t, ['packages/demo/src/widget.py', 'packages/demo/src/__tests__/test_edited.py'], { files });
  assert.equal(r.status, 0, r.stderr);
  for (const path of Object.keys(files)) assert.ok(r.log.includes(JSON.stringify(['python', '-m', 'pytest', path, '-q'])), r.log);
});
test('workspace consumers follow exact and wildcard exports, bare barrels and unresolved imports', t => {
  const files = {
    'packages/demo/package.json': JSON.stringify({ name: '@golems/widget', exports: {
      '.': './src/index.ts', './api/*': './src/*.ts', './exact': './src/widget.ts',
    } }),
    'packages/demo/src/index.ts': "export { fn } from './widget.js'",
    'packages/demo/src/widget.ts': 'export const fn = 1',
    'packages/demo/src/other.ts': '',
    'packages/client/static.test.ts': "import { fn } from '@golems/widget/api/widget'",
    'packages/client/reexport.test.ts': "export * from '@golems/widget/exact'",
    'packages/client/bare.test.ts': "import '@golems/widget'",
    'packages/client/dynamic.test.ts': "import('@golems/widget/api/widget')",
    'packages/client/common.test.ts': "require('@golems/widget/exact')",
    'packages/client/missing.test.ts': "import '@golems/widget/unknown'",
    'packages/client/other.test.ts': "import '@golems/widget/api/other'",
  };
  const r = fixture(t, ['packages/demo/src/widget.ts'], { files, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  assert.deepEqual(JSON.parse(r.stdout).suites.map(s => s.path).sort(),
    Object.keys(files).filter(p => p.startsWith('packages/client/') && !p.endsWith('other.test.ts')).sort());
});
test('a relative path selects the runtime test in a sibling package', t => {
  const path = 'packages/green-invoice-mcp/src/api.ts';
  const suite = 'packages/services/src/__tests__/runtime-env.test.ts';
  const files = { [suite]: readFileSync(suite, 'utf8') };
  const r = fixture(t, [path], { files, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  assert.deepEqual(JSON.parse(r.stdout).suites.map(s => s.command),
    [['bun', 'test', '--no-env-file', './' + suite]]);
});

test('relative imports across packages resolve extensions and directory indexes', t => {
  const files = {
    'packages/client/alias.test.ts': "import { run } from '../demo/src/api/index.js'",
    'packages/client/folder.test.ts': "require('../demo/src/api')",
    'packages/client/local.test.ts': "import './src/api/index.js'",
  };
  const r = fixture(t, ['packages/demo/src/api/index.ts'], { files, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  assert.deepEqual(JSON.parse(r.stdout).suites.map(s => s.path).sort(), Object.keys(files).slice(0, 2));
});

test('real shared state-store import selects its test', t => {
  const path = 'packages/shared/src/lib/state-store.ts';
  const suite = 'packages/shared/src/__tests__/state-store.test.ts';
  const files = Object.fromEntries([path, suite, 'packages/shared/package.json'].map(p => [p, readFileSync(p, 'utf8')]));
  const r = fixture(t, [path], { files, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  assert.ok(JSON.parse(r.stdout).suites.some(s => s.path === suite));
});
test('unmatched package changes do not print a clean skip', t => {
  const r = fixture(t, ['packages/demo/src/lost.ts']);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /WARNING no local test found for packages\/demo\/src\/lost.ts/);
  assert.doesNotMatch(r.stderr, /no relevant suites/);
});
test('unmatched package sources and scripts beyond the cap are visible', t => {
  const files = Object.fromEntries(Array.from({ length: 11 }, (_, i) =>
    ['scripts/tests/match-' + i + '.test.mjs', '// scripts/source-' + i + '.sh']));
  const r = fixture(t, ['packages/demo/src/lost.ts', ...Object.keys(files).map((_, i) => 'scripts/source-' + i + '.sh')],
    { files, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /no local test found for packages\/demo\/src\/lost.ts; GitHub runs the full suite/);
  assert.match(r.stderr, /no local test found for scripts\/source-\d+.sh|unclear script mapping/);
});
test('workflow edits run only the workflow checks from the release suite', t => {
  const command = ['bun', 'test', './scripts/tests/build-release.test.mjs', '-t', 'workflow'];
  const paths = ['.github/workflows/example.yml', '.github/workflows/other.yaml'];
  const listed = fixture(t, paths, { args: ['--list', 'base..head'] });
  assert.equal(listed.status, 0, listed.stderr);
  assert.deepEqual(JSON.parse(listed.stdout).suites.map(s => s.command), [command]);
  const failed = fixture(t, paths, { FAIL_COMMAND: command.join(' ') });
  assert.equal(failed.status, 7, failed.stderr);
  const unrelated = fixture(t, ['docs/workflows/example.yml'], { args: ['--list', 'base..head'] });
  assert.deepEqual(JSON.parse(unrelated.stdout).suites, []);
});
test('guarded-remove selects the release manifest test even outside workflow inventory', t => {
  const path = 'scripts/tests/build-release.test.mjs';
  const r = fixture(t, ['scripts/guarded-remove'], {
    files: { [path]: readFileSync(join(source, path), 'utf8') },
    args: ['--list', 'base..head'],
  });
  assert.equal(r.status, 0, r.stderr);
  assert.deepEqual(JSON.parse(r.stdout).suites.map(s => s.command), [['bun', 'test', '--no-env-file', './' + path]]);
  assert.doesNotMatch(r.stderr, /remainder/);
});
test('unlisted script path references are bounded and changed tests survive the cap', t => {
  const files = Object.fromEntries(Array.from({ length: 15 }, (_, i) =>
    ['scripts/tests/ref-' + i + '.test.mjs', (i % 2 ? "import { test } from 'bun:test';\n" : '') + '// scripts/example.sh']));
  const edited = 'scripts/tests/zz.test.mjs';
  const r = fixture(t, ['scripts/example.sh', edited], { files: { ...files, [edited]: '// scripts/example.sh' }, args: ['--list', 'base..head'] });
  assert.equal(r.status, 0, r.stderr);
  const paths = JSON.parse(r.stdout).suites.map(s => s.path);
  assert.ok(paths.includes(edited));
  assert.equal(paths.filter(p => p.includes('/ref-')).length, 10);
  assert.match(r.stderr, /cap 10/);
  assert.doesNotMatch(r.stderr, /remainder on GitHub/);
  const omitted = Object.keys(files).filter(path => !paths.includes(path));
  const commands = r.stderr.split('\n').filter(line => line.includes('unmeasured')).map(line => line.split('run locally: ')[1]);
  assert.equal(omitted.length, 5);
  assert.deepEqual(commands.sort(), omitted.map(path => files[path].startsWith('import')
    ? 'bun test --no-env-file ./' + path : 'node --test ' + path).sort());
});
test('real hook runs ratchet then touched suites without the full package command', t => {
  const root = mkdtempSync(join(source, 'docs.local/n4b/hook-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, 'bin'));
  mkdirSync(join(root, 'scripts/ci'), { recursive: true });
  writeFileSync(join(root, 'scripts/ci/prepush-touched.sh'), 'echo touched-suite-called\n');
  // Ratchet dispatch is covered by its own real-runner harness.
  assert.equal(spawnSync('git', ['init', '-q'], { cwd: root }).status, 0);
  writeFileSync(join(root, 'bin/node'), '#!/bin/sh\necho "$*"\nif [ "$2" = --ci ]; then exit "$STATUS"; fi\n', { mode: 0o755 });
  writeFileSync(join(root, 'bin/bun'), '#!/bin/sh\necho "bun $*"\n', { mode: 0o755 });
  for (const status of [0, 7]) {
    const hook = spawnSync('/bin/bash', [join(source, '.githooks/pre-push'), 'fixture', 'file:///unused'], {
      cwd: root, input: 'refs/heads/demo ' + 'a'.repeat(40) + ' refs/heads/demo ' + 'b'.repeat(40) + '\n', encoding: 'utf8',
      env: { ...process.env, HOME: root, STATUS: String(status), PATH: `${root}/bin:${process.env.PATH}` },
    });
    assert.equal(hook.status, status, hook.stderr);
    assert.equal(hook.stdout.trim(), ['scripts/ratchet/pre-push.mjs --ci',
      ...status ? [] : ['touched-suite-called', 'scripts/ratchet/pre-push.mjs --mac']].join('\n'));
    if (!status) assert.match(hook.stderr.trim(), /full suites run on GitHub once the PR is ready\.$/);
  }
});

test('pristine input changes keep the local check when CI also verifies launchers', t => {
  const r = fixture(t, ['skills/golem-powers/_shared/shell_parse.py']);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.log, /"scripts\/ci\/pristine-harness\.py","check"\]/);
  assert.doesNotMatch(r.log, /check-and-verify/);
});

test('missing bats defers both skill and registered suites with one warning', t => {
  const r = fixture(t, ['skills/golem-powers/example/SKILL.md'], { noBats: true, isolatedPath: true, skillBats: true });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /prepush-touched: bats not installed here; 2 bats suites will run in CI/);
  assert.equal(r.stderr.match(/bats not installed here/g)?.length, 1);
});
test('skipped launches leave duration estimates alone', t => {
  for (const python of ['absent', 'broken', 'python']) {
    const key = python + ' -m pytest scripts/tests/test_sample.py -q';
    const fresh = python + ' -m pytest scripts/tests/test_new.py -q';
    const r = fixture(t, ['scripts/example.sh'], {
      isolatedPath: true, PYTHON_BIN: python, brokenInterpreter: python === 'broken', NO_PYTEST: '1',
      GOLEMS_PREPUSH_BUDGET_SECONDS: '0', GOLEMS_PREPUSH_DURATIONS: 'times.json',
      files: { 'times.json': JSON.stringify({ [key]: 50 }),
        'scripts/tests/test_sample.py': '# scripts/example.sh', 'scripts/tests/test_new.py': '# scripts/example.sh' },
    });
    assert.equal(r.status, 0, r.stderr);
    assert.match(r.stderr, new RegExp((python === 'python' ? 'pytest' : python) + ' not installed'));
    const times = JSON.parse(readFileSync(join(r.root, 'times.json')));
    assert.equal(times[key], 50);
    assert.equal(times[fresh], undefined);
    assert.ok(Number.isFinite(times[suite]));
  }
});

test('missing Python defers its suites to CI', t => {
  const r = fixture(t, ['skills/golem-powers/example/SKILL.md'], { PYTHON_BIN: 'fixture-python-not-installed' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /fixture-python-not-installed not installed here;.*CI/);
});
test('missing yaml defers workflow-selected suites after the cheap gates', t => {
  const r = fixture(t, ['scripts/example.sh'], { missingYaml: true });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /yaml not installed here;.*CI/);
  assert.match(r.log, /check-model-role-drift.mjs/);
});

test('missing pytest and Ruby defer only dependent checks to CI', t => {
  const r = fixture(t, ['skills/golem-powers/example/SKILL.md'], {
    NO_PYTEST: '1', PUBLISH_BOUNDARY_RUBY_BIN: 'fixture-ruby-not-installed',
  });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /pytest not installed here;.*CI/);
  assert.match(r.stderr, /ruby not installed here;.*CI/);
  assert.doesNotMatch(r.log, /"python","-m","pytest"|check-publish-boundary.sh/);
});
test('shell entry point defers to CI when node is missing', t => {
  const r = spawnSync('/bin/bash', ['scripts/ci/prepush-touched.sh'], {
    cwd: source, env: { ...process.env, PATH: '' }, encoding: 'utf8',
  });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /node not installed here;.*CI/);
});

test('early split check blocks every ledger input even on a tiny budget', t => {
  for (const path of ['live.py', 'original.py', 'part.py', 'scripts/tests/fixtures/split-comments.json',
    'scripts/ci/check-split-comments.py']) {
    const r = fixture(t, [path], { GOLEMS_PREPUSH_BUDGET_SECONDS: '1', FAIL_COMMAND: 'python scripts/ci/check-split-comments.py' });
    assert.equal(r.status, 7, path + r.stderr);
  }
  assert.doesNotMatch(fixture(t, ['other.py']).log, /check-split-comments/);
});

test('early skill check blocks every sync input before budget deferral', t => {
  for (const path of ['skills/golem-powers/example/example.py', 'scripts/sync/check-skill-coupling.py',
    'scripts/sync/golems-sync.sh', 'scripts/sync/golems-sync-coupling-allowlist.tsv']) {
    const r = fixture(t, [path], { GOLEMS_PREPUSH_BUDGET_SECONDS: '1',
      FAIL_COMMAND: 'python scripts/sync/check-skill-coupling.py fixture-head' });
    assert.equal(r.status, 7, path + r.stderr);
  }
  assert.doesNotMatch(fixture(t, ['other.py']).log, /check-skill-coupling/);
});

test('early Python row check runs once for ratchet changes regardless of budget', t => {
  const path = 'scripts/tests/ratchet-python-env.test.mjs';
  const command = 'bun test --timeout 60000 ./' + path;
  const blocked = fixture(t, ['scripts/ratchet/nested/new.py'], {
    GOLEMS_PREPUSH_BUDGET_SECONDS: '1', FAIL_COMMAND: command,
  });
  assert.equal(blocked.status, 7, blocked.stderr);
  const r = fixture(t, ['scripts/ratchet/rows.json'], { GOLEMS_PREPUSH_BUDGET_SECONDS: '0', files: {
    '.github/workflows/golem-powers-skill-tests.yml': `jobs:\n  script-tests:\n    steps:\n      - run: ${bunLane}\n      - run: bun test ./${path}\n`,
    [path]: '// scripts/ratchet/rows.json',
  } });
  assert.equal(r.status, 0, r.stderr);
  assert.equal(r.log.split('\n').filter(line => line.includes(path)).length, 1);
  assert.doesNotMatch(fixture(t, ['other.py']).log, /ratchet-python-env/);
});

const suite = 'node --test scripts/tests/example.test.mjs';
const suiteRuns = r => r.log.split('\n').filter(line => line === JSON.stringify(suite.split(' '))).length;
test('suite failures retry once and both failures block', t => {
  const r = fixture(t, ['scripts/example.sh'], { FAIL_COMMAND: suite });
  assert.equal(r.status, 7, r.stderr);
  assert.equal(suiteRuns(r), 2);
  assert.match(r.stderr, /run 1/);
  assert.match(r.stderr, /run 2/);
  assert.equal(r.stderr.match(/persistent failure output/g)?.length, 2);
  assert.equal(requireLedger(r).length, 0);
});
function requireLedger(r) {
  try { return readFileSync(join(r.root, '.golems/prepush-flakes.jsonl'), 'utf8').trim().split('\n').map(JSON.parse); }
  catch (error) { if (error.code === 'ENOENT') return []; throw error; }
}
test('suite passes on retry and appends one flake receipt', t => {
  const r = fixture(t, ['scripts/example.sh'], { FAIL_ONCE: suite });
  assert.equal(r.status, 0, r.stderr);
  assert.equal(suiteRuns(r), 2);
  assert.match(r.stderr, /FLAKE .* failed then passed on retry; logged/);
  const entries = requireLedger(r);
  assert.equal(entries.length, 1);
  const entry = entries[0];
  assert.deepEqual(Object.keys(entry).sort(), ['ts', 'repo', 'head_sha', 'command', 'first_exit', 'first_tail', 'host'].sort());
  assert.equal(entry.repo, r.root);
  assert.equal(entry.head_sha, 'fixture-head');
  assert.equal(entry.command, suite);
  assert.equal(entry.first_exit, 9);
  assert.equal(entry.first_tail.split('\n').length, 40);
  assert.match(entry.first_tail, /^first failure line 20\n/);
  assert.ok(Number.isFinite(Date.parse(entry.ts)));
  assert.ok(entry.host);
});
test('deterministic failures never retry', t => {
  for (const command of ['bash scripts/check-publish-boundary.sh', 'node scripts/ci/check-model-role-drift.mjs']) {
    const r = fixture(t, ['scripts/example.sh'], { FAIL_COMMAND: command });
    assert.equal(r.status, 7, r.stderr);
    assert.equal(r.log.split('\n').filter(line => line === JSON.stringify(command.split(' '))).length, 1);
    assert.equal(requireLedger(r).length, 0);
  }
  const canon = fixture(t, ['scripts/example.sh'], { FAIL_PREFIX: 'node scripts/ci/canon-drift-lint.mjs' });
  assert.equal(canon.status, 7, canon.stderr);
  assert.equal(canon.log.split('\n').filter(line => line.includes('canon-drift-lint.mjs')).length, 1);
  assert.equal(requireLedger(canon).length, 0);
});
test('passing suite runs once without a flake receipt', t => {
  const r = fixture(t, ['scripts/example.sh']);
  assert.equal(r.status, 0, r.stderr);
  assert.equal(suiteRuns(r), 1);
  assert.equal(requireLedger(r).length, 0);
});

for (const [name, selected] of [['test-x.py', false], ['test_x.py', true], ['x_test.py', true]]) {
  test(`pytest discovery ${selected ? 'includes' : 'excludes'} ${name}`, t => {
    const path = `scripts/tests/${name}`;
    const r = fixture(t, ['scripts/example.sh'], { files: { [path]: '# scripts/example.sh' } });
    assert.equal(r.status, 0, r.stderr);
    assert.equal(r.log.includes(JSON.stringify(['python', '-m', 'pytest', path, '-q'])), selected);
  });
}
test('pattern-selected pytest exit 5 warns and passes', t => {
  const r = fixture(t, ['scripts/example.sh'], {
    files: { 'scripts/tests/test_empty.py': '# scripts/example.sh' }, PYTEST_EXIT: '5',
  });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /WARN.*no tests collected.*test_empty\.py/);
});
test('explicit pytest exit 5 still blocks even when also discovered by pattern', t => {
  const r = fixture(t, ['scripts/example.sh'], {
    files: {
      'scripts/tests/test_explicit.py': '# scripts/example.sh',
      '.github/workflows/security.yml': 'jobs:\n  check:\n    steps:\n      - run: python -m pytest scripts/tests/test_explicit.py -q\n',
    }, PYTEST_EXIT: '5',
  });
  assert.equal(r.status, 5, r.stderr);
  assert.match(r.stderr, /FAIL.*pytest.*test_explicit\.py/);
  assert.doesNotMatch(r.stderr, /WARN.*no tests collected/);
});
test('pattern-selected pytest assertion failures still block', t => {
  const r = fixture(t, ['scripts/example.sh'], {
    files: { 'scripts/tests/test_failure.py': '# scripts/example.sh' }, PYTEST_EXIT: '1',
  });
  assert.equal(r.status, 1, r.stderr);
});

test('pattern-selected pytest exit 5 never retries or records a flake', t => {
  const r = fixture(t, ['scripts/example.sh'], {
    files: { 'scripts/tests/test_empty.py': '# scripts/example.sh' }, PYTEST_EXIT: '5',
  });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /WARN.*no tests collected.*test_empty\.py/);
  const command = JSON.stringify(['python', '-m', 'pytest', 'scripts/tests/test_empty.py', '-q']);
  assert.equal(r.log.split('\n').filter(line => line === command).length, 1);
  assert.doesNotMatch(r.stderr, /RETRY|FLAKE/);
  assert.equal(requireLedger(r).length, 0);
});

test('budget defers suites successfully and writes an audit receipt', t => {
  const r = fixture(t, ['scripts/example.sh'], { GOLEMS_PREPUSH_BUDGET_SECONDS: '1' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /DEFERRED to hosted CI \(budget 1s\):/);
  assert.equal(suiteRuns(r), 0);
  assert.ok(requireLedger(r).some(e => e.event === 'budget-deferred' && e.commands.includes(suite)));
});
test('zero budget is unlimited and records durations', t => {
  const r = fixture(t, ['scripts/example.sh'], { GOLEMS_PREPUSH_BUDGET_SECONDS: '0' });
  assert.equal(r.status, 0, r.stderr);
  assert.equal(suiteRuns(r), 1);
  const ledger = JSON.parse(readFileSync(join(r.root, '.golems/prepush-durations.json'), 'utf8'));
  assert.ok(Number.isFinite(ledger[suite]) && ledger[suite] >= 0);
});
test('duration ledger publishes once and keeps the most recent 1024 commands', t => {
  const retired = Array.from({ length: 1100 }, (_, i) => ['old ' + i, 1]);
  const r = fixture(t, ['scripts/example.sh'], {
    GOLEMS_PREPUSH_BUDGET_SECONDS: '0', GOLEMS_PREPUSH_DURATIONS: 'times.json',
    NODE_OPTIONS: '--require=./writes.cjs',
    files: {
      'times.json': JSON.stringify({ [suite]: 50, ...Object.fromEntries(retired) }),
      'writes.cjs': `const fs = require('node:fs'), rename = fs.renameSync;
        fs.renameSync = (from, to) => {
          if (to === 'times.json') fs.appendFileSync('writes', 'x');
          return rename(from, to);
        };
        require('node:module').syncBuiltinESMExports();`,
    },
  });
  assert.equal(r.status, 0, r.stderr);
  assert.equal(readFileSync(join(r.root, 'writes'), 'utf8'), 'x');
  const times = JSON.parse(readFileSync(join(r.root, 'times.json')));
  assert.equal(Object.keys(times).length, 1024);
  assert.equal(times['old 0'], undefined);
  assert.equal(times['old 1099'], 1);
  assert.ok(times[suite] >= 35);
  assert.ok(Number.isFinite(times['node scripts/ci/run-bats-suites.mjs --run test-example.bats']));
});

test('corrupt duration ledger warns and uses default estimate', t => {
  const r = fixture(t, ['scripts/example.sh'], {
    GOLEMS_PREPUSH_BUDGET_SECONDS: '1', files: { 'scripts/ci/durations.json': '{broken' },
    GOLEMS_PREPUSH_DURATIONS: 'scripts/ci/durations.json',
  });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /WARN.*duration ledger/);
  assert.equal(suiteRuns(r), 0);
});
test('direct suites precede fallback and each group uses fastest estimates first', t => {
  const r = fixture(t, ['scripts/example.sh', 'scripts/unknown.sh'], {
    GOLEMS_PREPUSH_BUDGET_SECONDS: '0', GOLEMS_PREPUSH_DURATIONS: 'scripts/ci/durations.json',
    files: { 'scripts/ci/durations.json': JSON.stringify({ [suite]: 50,
      'node --test scripts/tests/other.test.mjs': 0.001,
      'node scripts/ci/run-bats-suites.mjs --run test-example.bats': 1 }) },
  });
  assert.equal(r.status, 0, r.stderr);
  assert.ok(r.log.indexOf('run-bats-suites.mjs') < r.log.indexOf('example.test.mjs'));
  assert.ok(r.log.indexOf('example.test.mjs') < r.log.indexOf('other.test.mjs'));
});
test('budget stops after a completed fast suite before the next estimate overruns', t => {
  const r = fixture(t, ['scripts/example.sh'], {
    GOLEMS_PREPUSH_BUDGET_SECONDS: '2', GOLEMS_PREPUSH_DURATIONS: 'scripts/ci/durations.json',
    files: { 'scripts/ci/durations.json': JSON.stringify({ [suite]: 0.01 }) },
  });
  assert.equal(r.status, 0, r.stderr);
  assert.equal(suiteRuns(r), 1);
  assert.match(r.stderr, /DEFERRED/);
  assert.equal(requireLedger(r).find(e => e.event === 'budget-deferred').commands.length, 1);
});
test('an executed failure blocks even with a budget and updates its estimate', t => {
  const r = fixture(t, ['scripts/example.sh'], {
    GOLEMS_PREPUSH_BUDGET_SECONDS: '2', GOLEMS_PREPUSH_DURATIONS: 'scripts/ci/durations.json',
    FAIL_COMMAND: suite, files: { 'scripts/ci/durations.json': JSON.stringify({ [suite]: 0.01 }) },
  });
  assert.equal(r.status, 7, r.stderr);
  assert.equal(suiteRuns(r), 2);
  assert.notEqual(JSON.parse(readFileSync(join(r.root, 'scripts/ci/durations.json'), 'utf8'))[suite], 0.01);
});
