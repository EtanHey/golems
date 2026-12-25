import { test, expect, setDefaultTimeout } from 'bun:test';
import { mkdtempSync, mkdirSync, writeFileSync, copyFileSync, readFileSync, rmSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { spawnSync } from 'node:child_process';

const head = 'a'.repeat(40), base = 'b'.repeat(40), old = 'c'.repeat(40);
// Each scenario runs several real shell/Node subprocesses, including on cold CI.
setDefaultTimeout(30_000);
function fixture(check, { pythonRow = false, indirectRow = false } = {}) {
  mkdirSync(resolve('docs.local/n4-tests'), { recursive: true });
  const dir = mkdtempSync(resolve('docs.local/n4-tests/push-'));
  try {
    for (const path of ['.githooks', 'scripts/ratchet/python', 'scripts/hooks', 'scripts/ci', 'bin']) mkdirSync(join(dir, path), { recursive: true });
    for (const path of ['.githooks/pre-push', 'scripts/ratchet/pre-push.mjs', 'scripts/ratchet/run-rows.mjs',
      'scripts/ratchet/table.mjs', 'scripts/ratchet/python-env.mjs', 'scripts/ratchet/python/.python-version',
      'scripts/ratchet/python/requirements.txt', 'scripts/ratchet/guarded-paths.sh', 'scripts/ratchet/guarded-set.mjs',
      'scripts/hooks/hook-paths.mjs', 'scripts/hooks/machine-host.mjs', 'scripts/ci/prepush-packages.mjs']) {
      copyFileSync(resolve(path), join(dir, path));
    }
    const rows = { schema: 1, rows: [
      { id: 'fixture-ci', metric: 'fixture', kind: 'unit', runner: 'ci', direction: 'pass', ceiling: true, command: 'echo fixture-ci >> "$ROW_CALLS"; echo first-row-output; if [ "$ROW_FLAKE" = 1 ] && [ ! -f row-attempt ]; then touch row-attempt; exit 7; fi; test "$ROW_FAIL" != 1' },
      { id: 'fixture-pass', metric: 'passing', kind: 'unit', runner: 'ci', direction: 'pass', ceiling: true, command: 'echo fixture-pass >> "$ROW_PASS_CALLS"' },
      { id: 'live-tier-freshness', metric: 'freshness', kind: 'unit', runner: 'ci', direction: 'pass', ceiling: true, command: 'false' },
      ...(pythonRow ? [{ id: 'fixture-py', metric: 'python row', kind: 'unit', runner: 'ci', direction: 'pass', ceiling: true,
        command: 'echo fixture-py >> "$ROW_PY_CALLS"; python3 -m pytest --version' }] : []),
      // prepush-selection is marked as reaching python3 indirectly; it fails once, then passes.
      ...(indirectRow ? [{ id: 'prepush-selection', metric: 'indirect python row', kind: 'unit', runner: 'ci', direction: 'pass', ceiling: true,
        command: 'sh scripts/ratchet/indirect-row.sh' }] : []),
    ] };
    writeFileSync(join(dir, 'scripts/ratchet/rows.json'), JSON.stringify(rows));
    // The row's command never names Python; the script it runs does, like the real row's test.
    writeFileSync(join(dir, 'scripts/ratchet/indirect-row.sh'), 'command -v python3 >> "$ROW_WHICH"\nif [ ! -f indirect-attempt ]; then touch indirect-attempt; exit 7; fi\n');
    writeFileSync(join(dir, 'scripts/ci/prepush-touched.sh'), '#!/bin/bash\nrefs="$(cat)"\nprintf "touched held=%s refs=%s\\n" "${GOLEMS_HEAVY_SUITE_HELD:-}" "$refs" >> "$CALL_LOG"\nexit "${TOUCHED_FAIL:-0}"\n');
    writeFileSync(join(dir, 'scripts/ratchet/local-run.sh'), `#!/bin/bash
set -e
if [ "\${REQUIRE_MAC_OWN_LEASE:-0}" = 1 ]; then
python3 - <<'PY'
import errno, fcntl, os
assert not os.environ.get('GOLEMS_HEAVY_SUITE_HELD'), 'installer refuses a nested lease'
try: os.fstat(198)
except OSError as error: assert error.errno == errno.EBADF
else: raise AssertionError('inherited lease fd')
with open(os.environ['TEST_LEASE_PATH'], 'a+') as lease: fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
with open(os.environ['CALL_LOG'], 'a') as log: log.write('mac-lease-clear\\n')
PY
fi
echo "mac $*" >> "$CALL_LOG"
exit "\${MAC_FAIL:-0}"
`);
    const fake = `#!/usr/bin/env node
const fs=require('fs'), a=process.argv.slice(2), e=process.env, name=require('path').basename(process.argv[1]);
fs.appendFileSync(e.CALL_LOG, name+' '+a.join(' ')+'\\n');
if(name==='bun') process.exit(Number(e.SUITE_FAIL||0));
if(name==='scutil') { console.log(e.HOST_NAME||'Locals-MacBook-Pro'); process.exit(0); }
if(name==='gh') {
  if(e.NO_PR) process.exit(1);
  console.log(JSON.stringify({number:42,headRefName:'fixture',headRefOid:'${old}',state:'OPEN',body:''})); process.exit(0);
}
if(name==='git') {
  if(a[0]==='-C') a.splice(0,2);
  if(a[0]==='worktree') {
    if(a[1]==='add') { fs.mkdirSync(a[3],{recursive:true}); fs.cpSync(e.SCRIPTS_ROOT,a[3]+'/scripts',{recursive:true}); }
    else { if(e.CLEANUP_FAIL) process.exit(1); fs.rmSync(a[2],{recursive:true}); }
    process.exit(0);
  }
  if(a[0]==='diff') { if(e.DIFF_ERROR) process.exit(2); const f=e.UNGUARDED?'README.md':'scripts/ratchet/example'; if(a.includes('-z')) process.stdout.write(f+'\\0'); else console.log(f); }
  else if(a[0]==='ls-tree') {} // no hook manifest in the fixture: static guarded set
  else if(a[0]==='show') console.log(fs.readFileSync(e.ROWS_FILE,'utf8'));
  else if(a[0]==='rev-parse' && a.includes('--local-env-vars')) {}
  else if(a[0]==='rev-parse') console.log(a.some(x=>x.includes('origin/master'))?'${base}':'${head}');
  else if(a[0]==='status') {}
  else if(a[0]!=='cat-file') process.exit(8);
}
`;
    for (const name of ['git', 'gh', 'bun', 'scutil', 'chflags']) writeFileSync(join(dir, 'bin', name), fake, { mode: 0o755 });
    const log = join(dir, 'calls');
    const run = (extra = {}, input = `refs/heads/fixture ${head} refs/heads/fixture ${old}\n`) => {
      writeFileSync(log, '');
      const result = spawnSync('bash', ['.githooks/pre-push'], { cwd: dir, input, encoding: 'utf8',
        // Model a fresh push; the fake coordinator supplies the fixture's lease.
        env: { ...process.env, GOLEMS_HEAVY_SUITE_HELD: '', HOME: dir, PATH: join(dir, 'bin') + ':' + process.env.PATH,
          CALL_LOG: log, ROW_CALLS: join(dir, 'row-calls'), ROW_PASS_CALLS: join(dir, 'pass-calls'), ROWS_FILE: join(dir, 'scripts/ratchet/rows.json'), SCRIPTS_ROOT: join(dir, 'scripts'), ...extra } });
      return { ...result, output: result.stdout + result.stderr, calls: readFileSync(log, 'utf8') };
    };
    check(run, dir);
  } finally { rmSync(dir, { recursive: true, force: true }); }
}

test('unguarded push checks touched suites without full package or ratchet rows', () => fixture(run => {
  const r = run({ UNGUARDED: '1' });
  expect(r.status).toBe(0); expect(r.calls).not.toContain('bun ');
  expect(r.calls).toContain('touched held=');
  expect(r.output).not.toContain('fixture-ci'); expect(r.calls).not.toContain('mac --pr');
}));
test('guarded CI failure blocks with row and command; freshness alone is informational', () => fixture(run => {
  const r = run({ ROW_FAIL: '1' });
  expect(r.status).toBe(1); expect(r.output).toContain('fixture-ci');
  expect(r.output).toContain('test "$ROW_FAIL" != 1'); expect(r.calls).not.toContain('mac --pr');
  const info = run(); expect(info.status).toBe(0); expect(info.output).toContain('live-tier-freshness');
  expect(info.output).toContain('informational'); expect(info.output).toContain('Mac rows not run here');
}));
test('M4 open PR gets exact pending SHA; Mac failure blocks; no PR continues', () => fixture(run => {
  const r = run({ HOST_NAME: 'MacBook-Pro' });
  expect(r.status).toBe(0); expect(r.calls).toContain(`mac --pr 42 --head ${head}`);
  expect(run({ HOST_NAME: 'MacBook-Pro' }, `HEAD ${head} refs/heads/fixture ${old}\n`).calls).toContain(`mac --pr 42 --head ${head}`);
  expect(run({ HOST_NAME: 'MacBook-Pro', MAC_FAIL: '1' }).status).toBe(1);
  const no = run({ HOST_NAME: 'MacBook-Pro', NO_PR: '1' });
  expect(no.status).toBe(0); expect(no.output).toContain('no open PR'); expect(no.calls).not.toContain('mac --pr');
}));
test('Mac escape hatch is loud and uses the existing bypass ledger; CI still blocks', () => fixture((run, dir) => {
  const r = run({ HOST_NAME: 'MacBook-Pro', GOLEMS_PREPUSH_RATCHET: '0' });
  expect(r.status).toBe(0); expect(r.output).toContain('WARNING'); expect(r.calls).not.toContain('mac --pr');
  const entry = JSON.parse(readFileSync(join(dir, '.claude/logs/tmp-block-ledger.jsonl'), 'utf8').trim());
  expect(entry.hatch).toBe('GOLEMS_PREPUSH_RATCHET=0');
  expect(run({ ROW_FAIL: '1', GOLEMS_PREPUSH_RATCHET: '0' }).status).toBe(1);
}));
test('suite or diff errors block; deleted refs are ignored; every pushed ref is inspected', () => fixture(run => {
  expect(run({ TOUCHED_FAIL: '7' }).status).toBe(7);
  expect(run({ DIFF_ERROR: '1' }).status).toBe(1);
  const deleted = `refs/heads/gone ${'0'.repeat(40)} refs/heads/gone ${old}\n`;
  expect(run({}, deleted).status).toBe(0);
  const r = run({}, deleted + `refs/heads/fixture ${head} refs/heads/fixture ${old}\n`);
  expect(r.status).toBe(0); expect(r.calls).toContain(`diff --name-only -z ${base}...${head}`);
}));
test('queued CI preserves stdin refs and releases its lease before the Mac installer', () => fixture((run, dir) => {
  const helper = join(dir, 'Gits/golems/.worktrees/hooks-live/scripts/hooks');
  mkdirSync(helper, { recursive: true });
  writeFileSync(join(helper, 'heavy-suite.py'), `import fcntl, os, subprocess, sys
with open(os.environ['CALL_LOG'], 'a') as f: f.write('queue ' + sys.stdin.read())
with open(os.environ['TEST_LEASE_PATH'], 'a+') as lease:
    os.dup2(lease.fileno(), 198, inheritable=True)
    fcntl.flock(198, fcntl.LOCK_EX)
    result = subprocess.call(sys.argv[2:], pass_fds=(198,), env={**os.environ, 'GOLEMS_HEAVY_SUITE_HELD': 'fixture-queue'})
    os.close(198)
with open(os.environ['CALL_LOG'], 'a') as f: f.write('queue-done\\n')
sys.exit(result)
`);
  const env = { HOST_NAME: 'MacBook-Pro', REQUIRE_MAC_OWN_LEASE: '1', TEST_LEASE_PATH: join(dir, 'queue.lease') };
  const r = run(env);
  expect(r.status).toBe(0); expect(r.calls).toContain(`queue refs/heads/fixture ${head}`);
  expect(r.calls).toContain(`mac --pr 42 --head ${head}`);
  expect(r.calls).toContain('mac-lease-clear');
  expect(r.calls).not.toContain('bun ');
  expect(r.calls).toContain(`touched held=fixture-queue refs=refs/heads/fixture ${head} refs/heads/fixture ${old}`);
  expect(r.calls.indexOf('touched held=')).toBeLessThan(r.calls.indexOf('queue-done'));
  expect(r.calls.indexOf('queue-done')).toBeLessThan(r.calls.indexOf('mac --pr'));
  const failed = run({ ...env, ROW_FAIL: '1' });
  expect(failed.status).toBe(1); expect(failed.calls).not.toContain('touched held='); expect(failed.calls).not.toContain('mac --pr');
  const touchedFailed = run({ ...env, TOUCHED_FAIL: '7' });
  expect(touchedFailed.status).toBe(7); expect(touchedFailed.calls).not.toContain('mac --pr');
  const bypass = run({ ...env, GOLEMS_PREPUSH_RATCHET: '0' });
  expect(bypass.status).toBe(0); expect(bypass.calls).not.toContain('mac --pr');
  expect(bypass.output).toContain('WARNING');
  expect(JSON.parse(readFileSync(join(dir, '.claude/logs/tmp-block-ledger.jsonl'), 'utf8')).hatch).toBe('GOLEMS_PREPUSH_RATCHET=0');
}));
test('multiple live refs measure each candidate, isolating another SHA from the current checkout', () => fixture(run => {
  const other = 'd'.repeat(40);
  const r = run({}, `refs/heads/fixture ${head} refs/heads/fixture ${old}\nrefs/heads/other ${other} refs/heads/other ${old}\n`);
  expect(r.status).toBe(0); expect(r.calls).toContain(`diff --name-only -z ${base}...${other}`);
  expect(r.calls).toContain(`worktree add --detach`); expect(r.calls).toContain('worktree remove');
  expect(r.calls).toContain('bun install --frozen-lockfile --ignore-scripts');
  const failed = run({ ROW_FAIL: '1', CLEANUP_FAIL: '1' }, `refs/heads/other ${other} refs/heads/other ${old}\n`);
  expect(failed.status).toBe(1); expect(failed.output).toContain('CI ratchet failed before push');
  expect(failed.output).toContain('cleanup failed; retained');
}));

test('CI rows retry only failures once and record recovered rows in the FLK-L ledger', () => fixture((run, dir) => {
  const r = run({ ROW_FLAKE: '1' });
  expect(r.status).toBe(0);
  expect(readFileSync(join(dir, 'pass-calls'), 'utf8').trim().split('\n')).toHaveLength(1);
  expect(r.output).toContain('ratchet: FLAKE fixture-ci failed then passed on retry; logged');
  expect(readFileSync(join(dir, 'row-calls'), 'utf8').trim().split('\n')).toHaveLength(2);
  const lines = readFileSync(join(dir, '.golems/prepush-flakes.jsonl'), 'utf8').trim().split('\n');
  expect(lines).toHaveLength(1);
  const entry = JSON.parse(lines[0]);
  expect(Object.keys(entry).sort()).toEqual(['ts', 'repo', 'head_sha', 'command', 'first_exit', 'first_tail', 'host', 'row'].sort());
  expect(entry.row).toBe('fixture-ci'); expect(entry.repo).toBe(dir); expect(entry.head_sha).toBe(head);
  expect(entry.first_exit).toBe(7); expect(entry.first_tail).toContain('first-row-output');
  expect(entry.command).toContain('ROW_FLAKE'); expect(entry.host.length).toBeGreaterThan(0);
  expect(Number.isNaN(Date.parse(entry.ts))).toBe(false);
}));
test('CI passing rows run once and persistent failures run twice before blocking', () => fixture((run, dir) => {
  expect(run().status).toBe(0);
  expect(readFileSync(join(dir, 'row-calls'), 'utf8').trim().split('\n')).toHaveLength(1);
  const r = run({ ROW_FAIL: '1' });
  expect(r.status).toBe(1); expect(r.output).toContain('BLOCKED fixture-ci FAIL; local command:');
  expect(r.output).not.toContain('ratchet: FLAKE');
  expect(readFileSync(join(dir, 'row-calls'), 'utf8').trim().split('\n')).toHaveLength(3);
}));

// Python rows run on the resolved interpreter; one with no interpreter able to run it reads
// CANNOT RUN HERE <tool> and the push is refused, naming the tool and the fix.
function pythonFixture(dir) {
  mkdirSync(join(dir, 'py'), { recursive: true });
  // A python3 whose probe answers FAKE_MISSING and whose `-m pytest --version` succeeds.
  writeFileSync(join(dir, 'py/python3'), '#!/bin/sh\nif [ "$1" = -c ]; then [ -n "$PROBE_CALLS" ] && echo probe >> "$PROBE_CALLS"; if [ -n "$FAKE_MISSING" ]; then echo "ratchet-probe={\\"$FAKE_MISSING\\": \\"ModuleNotFoundError: fixture\\"}"; else echo "ratchet-probe={}"; fi; exit 0; fi\necho "fixture pytest $*"\n', { mode: 0o755 });
  writeFileSync(join(dir, 'bin/uv'), '#!/bin/sh\necho "uv $*" >> "$CALL_LOG"\necho "error: fixture uv cannot reach the index" >&2\nexit 2\n', { mode: 0o755 });
  return { python: join(dir, 'py/python3'), calls: join(dir, 'py-calls') };
}
test('a Python row with no interpreter that has pytest is CANNOT RUN HERE pytest and refuses the push', () => fixture((run, dir) => {
  const py = pythonFixture(dir);
  const r = run({ PYTHON_BIN: py.python, FAKE_MISSING: 'pytest', ROW_PY_CALLS: py.calls });
  expect(r.status).toBe(1);
  expect(r.output).toContain('CANNOT RUN HERE `pytest`');
  expect(r.output).toContain(`BLOCKED fixture-py CANNOT RUN HERE pytest: PYTHON_BIN=${py.python} cannot import pytest (ModuleNotFoundError: fixture); fix: install uv`);
  expect(r.output).toContain('CI ratchet failed before push');
  // Never started, and not retried as a flake.
  expect(() => readFileSync(py.calls, 'utf8')).toThrow();
  expect(r.calls).not.toContain('uv ');
}, { pythonRow: true }));
test('without PYTHON_BIN a failed managed build names the pinned packages; a resolved interpreter runs the row', () => fixture((run, dir) => {
  const py = pythonFixture(dir);
  const built = run({ PYTHON_BIN: '', ROW_PY_CALLS: py.calls });
  expect(built.status).toBe(1);
  expect(built.calls).toContain('uv venv --no-config');
  expect(built.output).toContain('BLOCKED fixture-py CANNOT RUN HERE pytest,pyflakes: uv venv for the pinned Python 3.11 environment failed: error: fixture uv cannot reach the index');
  const green = run({ PYTHON_BIN: py.python, FAKE_MISSING: '', ROW_PY_CALLS: py.calls });
  expect(green.status).toBe(0);
  expect(green.output).toContain('ratchet: local CI gate PASS');
  expect(readFileSync(py.calls, 'utf8').trim().split('\n')).toEqual(['fixture-py']);
}, { pythonRow: true }));
// Review r1 B3: an indirect Python row retried after a failure runs on the same resolved
// interpreter as its first attempt, and a failed resolution is reused, never re-tried on ambient python3.
test('B3: the retry of an indirect Python row reuses the first resolution, including a failed one', () => fixture((run, dir) => {
  const py = pythonFixture(dir);
  const which = join(dir, 'which'), probes = join(dir, 'probes');
  const r = run({ PYTHON_BIN: py.python, FAKE_MISSING: '', ROW_WHICH: which, PROBE_CALLS: probes });
  expect(r.status).toBe(0);
  expect(r.output).toContain('ratchet: FLAKE prepush-selection failed then passed on retry');
  // Resolved once for the whole push: the retry reuses it rather than probing again.
  expect(readFileSync(probes, 'utf8').trim().split('\n')).toHaveLength(1);
  const seen = readFileSync(which, 'utf8').trim().split('\n');
  expect(seen).toHaveLength(2);
  expect(seen[0]).toContain('/ratchet-python/shims/');
  expect(seen[1]).toBe(seen[0]);
  rmSync(join(dir, 'indirect-attempt'), { force: true }); rmSync(which, { force: true });
  const failed = run({ PYTHON_BIN: py.python, FAKE_MISSING: 'pytest', ROW_WHICH: which });
  expect(failed.status).toBe(1);
  expect(failed.output).toContain('BLOCKED prepush-selection CANNOT RUN HERE pytest');
  expect(() => readFileSync(which, 'utf8')).toThrow();
}, { indirectRow: true }));
