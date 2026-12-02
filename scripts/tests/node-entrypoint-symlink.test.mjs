import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const repo = realpathSync(fileURLToPath(new URL('../..', import.meta.url)));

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
