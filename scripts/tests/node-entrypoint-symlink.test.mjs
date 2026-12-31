import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, realpathSync, rmSync, rmdirSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const repo = realpathSync(fileURLToPath(new URL('../..', import.meta.url)));

test('installed commands match direct invocation and stay quiet on import', async t => {
  const cwd = realpathSync(mkdtempSync(join(tmpdir(), 'linked-commands-')));
  const link = join(cwd, 'current');
  symlinkSync(repo, link, 'dir');
  t.after(() => {
    unlinkSync(link);
    rmdirSync(cwd);
  });
  const run = args => {
    const result = spawnSync(process.execPath, args, {
      cwd, input: '', encoding: 'utf8', timeout: 10000,
      // Whitespace fails budget validation before reading credentials or fetching.
      env: { HOME: cwd, VERCEL_TOKEN: ' ' },
    });
    assert.ifError(result.error);
    assert.equal(result.signal, null);
    return { status: result.status, stdout: result.stdout, stderr: result.stderr };
  };
  for (const [script, status, diagnostic] of [
    ['skills/golem-powers/agent-routing/scripts/launch-guard.mjs', 1, /INVALID_INPUT/],
    ['skills/golem-powers/t3-visuals/scripts/make-spec.mjs', 1, /ENOENT/],
    ['scripts/model-roles.mjs', 2, /usage: model-roles/],
    ['scripts/vercel-budget.mjs', 2, /vercel-budget: ERROR/],
    ['scripts/schedule-provider.mjs', 2, /unknown flag --wrong/],
  ]) {
    const installed = join(link, script);
    await t.test(script, () => {
      const direct = run([join(repo, script), '--wrong']);
      assert.equal(direct.status, status);
      assert.match(direct.stdout + direct.stderr, diagnostic);
      assert.deepEqual(run([installed, '--wrong']), direct);
    });
    await t.test('plain import: ' + script, () => {
      const source = 'await import(' + JSON.stringify(pathToFileURL(installed).href) + ')';
      for (const argv of [[], [link], ['missing.mjs']]) {
        assert.deepEqual(run(['--input-type=module', '--eval', source, ...argv]),
          { status: 0, stdout: '', stderr: '' });
      }
    });
  }
});

// Look at the operands, not the whole line. A separate existence check or
// realpath call in the same condition does not resolve the compared value.
function unresolvedGuards(source) {
  const argv = String.raw`process\s*\.\s*argv\s*\[\s*1\s*\]`;
  const raw = argv + String.raw`(?:\s*\?\?\s*['"]{2})?`;
  const aliases = [];
  for (const match of source.matchAll(/\b(?:const|let|var)\s+(\w+)\s*=\s*([^;]+)/g)) {
    if (new RegExp(argv).test(match[2]) && !/realpath|canonicalPath|canonicalExistingPath/.test(match[2])) {
      aliases.push(match[1]);
    }
  }
  const path = '(?:' + [raw, ...aliases].join('|') + ')';
  const resolved = String.raw`(?:(?:path\.)?resolve\s*\(\s*${path}\s*\)|${path})`;
  const operand = String.raw`(?:pathToFileURL\s*\(\s*${resolved}\s*\)\.href|${resolved})`;
  const meta = String.raw`(?:(?:fileURLToPath|new\s+URL)\s*\(\s*)?import\.meta\.(?:url|filename)(?:\s*\)\s*\.pathname|\s*\))?`;
  const eq = String.raw`\s*[!=]==?\s*`;
  const comparison = new RegExp('(?:' + operand + eq + meta + '|' + meta + eq + operand + ')', 'g');
  return Array.from(source.matchAll(comparison), m => source.slice(0, m.index).split('\n').length);
}

test('tracked Node entry points never compare unresolved invocation paths', () => {
  const files = execFileSync('git', ['ls-files', '-z', '--', '*.mjs'], { cwd: repo, encoding: 'utf8' })
    .split('\0').filter(Boolean);
  const exceptions = new Map([
    ['launchd/named-program.mjs', '#2002'],
    ['scripts/ci/actions-minutes-lint.mjs', '#2002'],
    ['scripts/ci/boundary-clones.mjs', '#2002'],
    ['scripts/fleet/ratchet-inbox-relay.mjs', '#2002'],
    ['scripts/fleet/worktree-closeout.mjs', '#2002'],
    ['scripts/fleet/worktree-sweeper.mjs', '#2002'],
    ['scripts/hooks/firecrawl-services.mjs', '#2002'],
  ]);
  // The drive-filing repair introduces this helper and removes all four guards together.
  if (!files.includes('skills/golem-powers/drive-filing/scripts/started-directly.mjs')) {
    exceptions.set('skills/golem-powers/drive-filing/scripts/classify-engine.mjs', '#2002');
    exceptions.set('skills/golem-powers/drive-filing/scripts/classify.mjs', '#2002');
    exceptions.set('skills/golem-powers/drive-filing/scripts/rollup.mjs', '#2002');
    exceptions.set('skills/golem-powers/drive-filing/scripts/scan-content.mjs', '#2002');
  }
  const failures = [];
  for (const file of files) {
    const lines = unresolvedGuards(readFileSync(join(repo, file), 'utf8'));
    if (lines.length && exceptions.delete(file)) lines.shift();
    for (const line of lines) failures.push(file + ':' + line + ' compares an unresolved entry path');
  }
  for (const [file, issue] of exceptions) failures.push(file + ' remove stale exception ' + issue);
  assert.equal(failures.length, 0, failures.join('\n'));
});

test('Node entry points run through a release directory symlink and stay quiet on import', async t => {
  const cwd = realpathSync(mkdtempSync(join(tmpdir(), 'node-entrypoint-')));
  t.after(() => rmSync(cwd, { recursive: true, force: true }));
  const install = join(cwd, 'current');
  symlinkSync(repo, install, 'dir');

  execFileSync('git', ['init', '--quiet', '--template='], { cwd });
  writeFileSync(join(cwd, 'fixture.bats'), '@test "example" {\n  [[ "$status" -eq 0 ]]\n  true\n}\n');
  execFileSync('git', ['add', '--', 'fixture.bats'], { cwd });
  writeFileSync(join(cwd, 'ledger.md'), '# Fixture with no pending entries\n');
  writeFileSync(join(cwd, 'prs.json'), '[]\n');

  const cases = [
    {
      script: 'scripts/ci/check-bats-bash32.mjs',
      status: 1,
      stderr: 'fixture.bats:2: non-final [[ ]] needs || false on Bash 3.2\n',
    },
    {
      script: 'scripts/ci/ui-skills-check.mjs',
      args: ['--needs-content'],
      input: JSON.stringify({ files: ['Sources/Model.swift', 'web/Panel.tsx'], rows: [
        { filename: 'Sources/Model.swift', status: 'added' },
        { filename: 'web/Panel.tsx', status: 'modified' },
      ] }),
      json: [{ path: 'Sources/Model.swift', sides: ['head'] }],
    },
    {
      script: 'scripts/drive/archive-qa-video.mjs',
      args: ['--repo', cwd, '--dry-run'],
      stdout: 'qa-video-archive: mode=dry-run runs=0 files=0 bytes=0 age-runs=0 age-bytes=0 held=0 pending=0\n',
    },
    {
      script: 'scripts/drive/fetch-qa-image.mjs',
      args: ['ledger.md', 'missing.png'],
      status: 1,
      stderr: 'NOT DETERMINED: image missing, ambiguous, unverified or unavailable\n',
    },
    {
      script: 'scripts/drive/lint-name.mjs',
      args: ['2026-12-02-golems-release-report.md'],
      stdout: 'valid: 2026-12-02-golems-release-report.md\n',
    },
    {
      script: 'scripts/drive/verify-ledger.mjs',
      args: ['ledger.md', '--dry-run'],
      stdout: 'drive-ledger: mode=dry-run pending=0 verifiable=0 not-verifiable=0\n',
    },
    {
      script: 'scripts/pr-chain-span.mjs',
      args: ['example/project', '--since', '2026-01-01', '--until', '2026-02-01', '--input', 'prs.json'],
      json: { repo: 'example/project', chains: [], perPr: [] },
      select: ({ repo, chains, perPr }) => ({ repo, chains, perPr }),
    },
    {
      script: 'skills/golem-powers/never-fabricate/scripts/verify-before-relay-check.mjs',
      input: '[]',
      stdout: '✅ verify-before-relay PASS — no unverified relay class detected\n',
    },
  ];

  const node = (args, input = '') => {
    const proc = spawnSync(process.execPath, args, { cwd, input, encoding: 'utf8', timeout: 10000 });
    assert.ifError(proc.error);
    assert.equal(proc.signal, null);
    return { status: proc.status, stdout: proc.stdout, stderr: proc.stderr };
  };

  for (const fixture of cases) {
    const { script, args = [], input, status = 0, stdout = '', stderr = '', json, select = value => value } = fixture;
    for (const [label, path] of [['resolved', join(repo, script)], ['install link', join('current', script)]]) {
      await t.test(`${label}: ${script}`, () => {
        const actual = node([path, ...args], input);
        if (json !== undefined) {
          assert.equal(actual.status, status, actual.stderr);
          assert.equal(actual.stderr, stderr);
          assert.ok(actual.stdout, 'expected JSON on stdout, got empty output');
          assert.deepEqual(select(JSON.parse(actual.stdout)), json);
        } else {
          assert.deepEqual(actual, { status, stdout, stderr });
        }
      });
    }
    await t.test(`import only: ${script}`, () => {
      const source = `await import(${JSON.stringify(pathToFileURL(join(install, script)).href)});`;
      const code = ['--input-type=module', '--eval', source];
      const quiet = { status: 0, stdout: '', stderr: '' };
      assert.deepEqual(node(code), quiet, 'missing argv[1]');
      assert.deepEqual(node([...code, 'fixture.bats']), quiet, 'argv[1] points to another file');
      assert.deepEqual(node([...code, 'missing.mjs']), quiet, 'argv[1] does not exist');
    });
  }
});
