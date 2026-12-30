import { nodePath } from './lib/node-home.mjs';
import { test, expect, setDefaultTimeout } from 'bun:test';
import { mkdtempSync, mkdirSync, writeFileSync, copyFileSync, readFileSync, rmSync, readdirSync, statSync, utimesSync, chmodSync, openSync, closeSync, existsSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';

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
set -e # Like the real one it knows the line: take_line mac-table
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
  const pr={number:42,headRefName:'fixture',headRefOid:'${old}',state:'OPEN',isCrossRepository:false,body:''};
  const others=[{...pr,isCrossRepository:true},{...pr,state:'CLOSED'},{...pr,headRefName:'other'}];
  if(e.MULTIPLE) pr.body='ratchet-loosen: fixture-ci change approved';
  const matches=e.MULTIPLE ? [pr,{...pr,number:73}] : [pr];
  console.log(JSON.stringify(a[1]==='list' ? (e.OTHERS ? others : matches) : pr)); process.exit(0);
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
  else if(a[0]==='show') {
    const rows=JSON.parse(fs.readFileSync(e.ROWS_FILE,'utf8'));
    if(e.CHANGED_ROW) rows.rows[0].command='true';
    console.log(JSON.stringify(rows));
  }
  else if(a[0]==='rev-parse' && a.includes('--local-env-vars')) {}
  else if(a[0]==='rev-parse' && e.RENAMED && a.includes('refs/heads/fixture')) process.exit(1);
  else if(a[0]==='rev-parse') console.log(a.some(x=>x.includes('origin/master'))?'${base}':'${head}');
  else if(a[0]==='merge-base') console.log('${base}');
  else if(a[0]==='check-ignore') {} // the fixture ignores docs.local, as the repository does
  else if(a[0]==='status') { if(e.DIRTY) console.log(' M tracked'); }
  else if(a[0]!=='cat-file') process.exit(8);
}
`;
    for (const name of ['git', 'gh', 'bun', 'scutil', 'chflags']) writeFileSync(join(dir, 'bin', name), fake, { mode: 0o755 });
    const log = join(dir, 'calls');
    const run = (extra = {}, input = `refs/heads/fixture ${head} refs/heads/fixture ${old}\n`) => {
      writeFileSync(log, '');
      const result = spawnSync('bash', ['.githooks/pre-push'], { cwd: dir, input, encoding: 'utf8',
        // Model a fresh push; the fake coordinator supplies the fixture's lease.
        env: { GOLEMS_HEAVY_SUITE_HELD: '', HOME: dir, PATH: join(dir, 'bin') + ':' + nodePath,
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
test('renamed push finds the remote PR without a matching local branch', () => fixture(run => {
  const r = run({ HOST_NAME: 'MacBook-Pro', RENAMED: '1' }, `refs/heads/local ${head} refs/heads/fixture ${old}\n`);
  expect(r.status).toBe(0);
  expect(r.calls).toContain('gh pr list --head fixture --state open');
  expect(r.calls).toContain(`mac --pr 42 --head ${head}`);
}));
test('remote PR lookup excludes forks, closed PRs and other branches', () => fixture(run => {
  const r = run({ HOST_NAME: 'MacBook-Pro', OTHERS: '1' });
  expect(r.status).toBe(0);
  expect(r.output).toContain('no open PR');
  expect(r.calls).not.toContain('mac --pr');
}));
test('multiple open PRs leave the Mac table to the manual command without blocking the push', () => fixture(run => {
  const r = run({ HOST_NAME: 'MacBook-Pro', MULTIPLE: '1' });
  expect(r.status).toBe(0);
  expect(r.output).toContain('local CI gate PASS');
  expect(r.output).toMatch(/Mac rows not run here \(fixture has multiple open PRs: #42, #73\).*scripts\/ratchet\/local-run\.sh --pr <N>/);
  expect(r.calls).not.toContain('mac --pr');
}));
test('multiple open PRs give CI no body for a loosening ruling', () => fixture(run => {
  const r = run({ HOST_NAME: 'MacBook-Pro', MULTIPLE: '1', CHANGED_ROW: '1' });
  expect(r.status).toBe(1);
  expect(r.output).toMatch(/#42, #73.*without a PR body/);
  expect(r.output).toContain('BLOCKED fixture-ci loosened');
  expect(r.calls).not.toContain('touched held=');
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

test('a dirty checkout reports the candidate and row command after cleanup', () => fixture((run, dir) => {
  const r = run({ DIRTY: '1', ROW_FAIL: '1' });
  expect(r.status).toBe(1);
  expect(r.calls).toContain('worktree remove');
  expect(readdirSync(join(dir, 'docs.local/prepush-ratchet'))).toEqual([]);
  const row = JSON.parse(readFileSync(join(dir, 'scripts/ratchet/rows.json'))).rows[0];
  const reason = r.output.split('\n').find(line => line.includes('BLOCKED fixture-ci FAIL'));
  expect(reason).toContain(`from a clean checkout of ${head} run: ${row.command}`);
  expect(reason).not.toContain('prepush-ratchet/');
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
function batchRetry(missing) {
  fixture((_, dir) => {
    const rows = ['left', 'right'].map(id => ({
      id, metric: id, kind: 'unit', runner: 'ci', direction: 'max', ceiling: 1,
      command: 'python3 scripts/ratchet/measure-code.py --lines ' + id,
    }));
    writeFileSync(join(dir, missing === 'left' ? 'right' : 'left'), 'ready\n');
    // The next row restores the missing file before the single-row retry.
    rows.push({ id: 'restore', metric: 'restore', kind: 'unit', runner: 'ci',
      direction: 'pass', ceiling: true, command: 'touch ' + missing });
    const file = join(dir, 'scripts/ratchet/rows.json');
    writeFileSync(file, JSON.stringify({ schema: 1, rows }));
    copyFileSync(resolve('scripts/ratchet/measure-code.py'), join(dir, 'scripts/ratchet/measure-code.py'));
    const userBase = spawnSync('python3', ['-m', 'site', '--user-base'], {
      encoding: 'utf8', env: { PATH: process.env.PATH, HOME: process.env.HOME },
    }).stdout.trim();
    const result = spawnSync('node', ['scripts/ratchet/pre-push.mjs', '--ci'], {
      cwd: dir, encoding: 'utf8', env: {
        HOME: dir, PATH: join(dir, 'bin') + ':' + nodePath, PYTHON_BIN: 'python3', PYTHONUSERBASE: userBase,
        CALL_LOG: join(dir, 'calls'), ROWS_FILE: file, GOLEMS_PREPUSH_UPDATES: `HEAD ${head} refs/tags/test ${old}`,
      },
    });
    expect(result.stdout).toContain(`row ${missing}: exit 1 (size batch)`);
    expect(result.stdout).toContain(`row ${missing}: exit 0 in`);
    expect(result.status, result.stderr).toBe(0);
    const entry = JSON.parse(readFileSync(join(dir, '.golems/prepush-flakes.jsonl'), 'utf8'));
    expect(entry.row).toBe(missing);
    expect(entry.first_exit).toBe(1);
    expect(entry.first_tail).toContain('ratchet measure-code:');
    expect(entry.first_tail).toContain(`'${missing}'`);
  });
}
test('size retry preserves the first batch error before a successful neighbor', () => batchRetry('left'));
test('size retry preserves the last batch error after a successful neighbor', () => batchRetry('right'));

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

// A refusal ends with its causes, then the path of the kept log: nothing after them can bury them.
const tail = output => output.trimEnd().split('\n');
test('a missing tool is named on the last lines of a refusal', () => fixture((run, dir) => {
  const py = pythonFixture(dir);
  const r = run({ PYTHON_BIN: py.python, FAKE_MISSING: 'pytest', ROW_PY_CALLS: py.calls });
  const lines = tail(r.stderr);
  expect(lines.at(-1)).toMatch(/^pre-push: FAILED \(exit 1\); full output in docs\.local\/prepush-logs\/pre-push-/);
  expect(lines.at(-2)).toStartWith('ratchet: BLOCKED fixture-py CANNOT RUN HERE pytest: ');
  expect(lines.at(-3)).toBe('ratchet: CI ratchet failed before push');
}, { pythonRow: true }));
test('Mac rows that never got a slot block the push as not run, not as failed', () => fixture(run => {
  const r = run({ HOST_NAME: 'MacBook-Pro', MAC_FAIL: '75' });
  expect(r.status).toBe(75); expect(r.output).toContain(`Mac rows NOT RUN for ${head}`);
  expect(r.output).toContain('BLOCKED mac-rows NOT RUN'); expect(r.output).not.toContain('mac-rows FAIL');
}));
test('a branch whose table script is older than the line stops before anything is measured', () => fixture((run, dir) => {
  // The script as it was before the line, where this checkout has that commit. The first lines keep a red run harmless.
  const before = spawnSync('git', ['show', 'd631857eccee0aed379cf4a41d758cfc4dc7aaac:scripts/ratchet/local-run.sh'], { encoding: 'utf8' });
  writeFileSync(join(dir, 'scripts/ratchet/local-run.sh'), `#!/bin/bash\necho "mac $*" >> "$CALL_LOG"\nexit 1\n${before.status === 0 ? before.stdout : ''}`);
  const r = run({ HOST_NAME: 'MacBook-Pro' });
  expect(r.output).toContain("NOT RUN: this branch's table script is older than the heavy line. Merge master into it and push again.");
  expect(r.status).toBe(1); expect(r.output).not.toContain('mac-rows FAIL');
  expect(r.calls).not.toContain('mac --pr'); expect(existsSync(join(dir, 'row-calls'))).toBe(false);
  // Where no Mac table would run, its age does not matter.
  expect(run({ HOST_NAME: 'MacBook-Pro', NO_PR: '1' }).status).toBe(0);
}));
test('each failing step keeps its exit code and its log; a pass leaves none', () => fixture((run, dir) => {
  const kept = () => { try { return readdirSync(join(dir, 'docs.local/prepush-logs')); } catch { return []; } };
  expect(run().status).toBe(0); expect(kept()).toEqual([]);
  expect(run({ ROW_FAIL: '1' }).status).toBe(1);
  expect(run({ TOUCHED_FAIL: '7' }).status).toBe(7);
  const mac = run({ HOST_NAME: 'MacBook-Pro', MAC_FAIL: '1' });
  expect(mac.status).toBe(1);
  expect(tail(mac.stderr).at(-2)).toBe(`ratchet: BLOCKED mac-rows FAIL (exit 1); run scripts/ratchet/local-run.sh --pr 42 --head ${head}`);
  writeFileSync(join(dir, 'scripts/ci/prepush-packages.mjs'), 'console.error("packages: STOP fixture"); process.exit(5);\n');
  const pkg = run();
  expect(pkg.status).toBe(5); expect(pkg.stderr).toContain('packages: STOP fixture');
  expect(kept()).toHaveLength(4);
}));

// The direction check on a real repository: master moves on while a branch is open.
function repo(check) {
  mkdirSync(resolve('docs.local/n4-tests'), { recursive: true });
  const dir = mkdtempSync(resolve('docs.local/n4-tests/real-'));
  const work = join(dir, 'work');
  const env = { PATH: join(dir, 'bin') + ':' + nodePath, HOME: dir, GIT_CONFIG_NOSYSTEM: '1', GIT_CONFIG_GLOBAL: join(dir, 'gitconfig'),
    GIT_AUTHOR_NAME: 'fixture', GIT_AUTHOR_EMAIL: 'fixture@example.invalid', GIT_COMMITTER_NAME: 'fixture', GIT_COMMITTER_EMAIL: 'fixture@example.invalid',
    CALL_LOG: join(dir, 'calls') };
  const git = (...args) => {
    const r = spawnSync('git', ['-c', 'core.hooksPath=/dev/null', ...args], { cwd: work, env, encoding: 'utf8' });
    if (r.status !== 0) throw new Error(`git ${args.join(' ')}: ${r.stderr}`);
    return r.stdout.trim();
  };
  try {
    for (const path of ['bin', 'work/.githooks', 'work/scripts/ratchet/python', 'work/scripts/hooks', 'work/scripts/ci']) mkdirSync(join(dir, path), { recursive: true });
    for (const path of ['.githooks/pre-push', 'scripts/ratchet/pre-push.mjs', 'scripts/ratchet/run-rows.mjs', 'scripts/ratchet/table.mjs',
      'scripts/ratchet/python-env.mjs', 'scripts/ratchet/python/.python-version', 'scripts/ratchet/python/requirements.txt',
      'scripts/ratchet/guarded-paths.sh', 'scripts/ratchet/guarded-set.mjs', 'scripts/hooks/hook-paths.mjs', 'scripts/hooks/machine-host.mjs',
      'scripts/ci/prepush-packages.mjs']) copyFileSync(resolve(path), join(work, path));
    // The touched step can mark that it started, wait for a gate file, leave a process behind, and fail.
    writeFileSync(join(work, 'scripts/ci/prepush-touched.sh'), `#!/bin/bash
cat >/dev/null
if [ -n "\${TOUCHED_MARK:-}" ]; then : > "$TOUCHED_MARK"; fi
if [ -n "\${TOUCHED_GATE:-}" ]; then while [ ! -f "$TOUCHED_GATE" ]; do sleep 0.05; done; fi
if [ -n "\${TOUCHED_LEFTOVER:-}" ]; then sleep "$TOUCHED_LEFTOVER" & fi
if [ -n "\${TOUCHED_NOISE:-}" ]; then seq 1 "$TOUCHED_NOISE" >&2; fi
if [ -n "\${TOUCHED_DONE:-}" ]; then : > "$TOUCHED_DONE"; fi
if [ -n "\${TOUCHED_FAIL:-}" ]; then echo "touched-reason" >&2; exit "$TOUCHED_FAIL"; fi
`);
    writeFileSync(join(work, '.gitignore'), 'docs.local/\n');
    writeFileSync(join(dir, 'gitconfig'), '');
    writeFileSync(join(dir, 'bin/gh'), '#!/bin/sh\nexit 1\n', { mode: 0o755 });
    // Only the Mac step asks for the host name: its call is the mark that the Mac step started.
    writeFileSync(join(dir, 'bin/scutil'), '#!/bin/sh\necho mac-step >> "$CALL_LOG"\nexit 1\n', { mode: 0o755 });
    const rows = list => writeFileSync(join(work, 'scripts/ratchet/rows.json'), JSON.stringify({ schema: 1, rows: list }));
    const row = (id, extra = {}) => ({ id, metric: id, kind: 'unit', runner: 'ci', direction: 'pass', ceiling: true, command: 'true', ...extra });
    const start = [row('row-a'), row('row-b', { timeout_s: 30 }), row('row-max', { direction: 'max', ceiling: 5, command: 'echo 1' })];
    rows(start);
    writeFileSync(join(work, 'scripts/ratchet/example'), 'start\n');
    git('init', '-q', '-b', 'master'); git('add', '-A'); git('commit', '-qm', 'start');
    spawnSync('git', ['init', '-q', '--bare', join(dir, 'remote.git')], { env });
    git('remote', 'add', 'origin', join(dir, 'remote.git')); git('push', '-q', 'origin', 'master');
    // master: one row added after the branch starts; branch: its own change to the row file, if any.
    const scenario = ({ behind = true, branch = list => list, run = true } = {}) => {
      if (behind) {
        rows([...start, row('row-new')]); git('commit', '-qam', 'add a row on master'); git('push', '-q', 'origin', 'master');
        git('checkout', '-q', 'HEAD~1');
      }
      git('checkout', '-q', '-b', 'fix');
      rows(branch(start)); writeFileSync(join(work, 'scripts/ratchet/example'), 'branch\n');
      git('commit', '-qam', 'branch change');
      return run ? push() : null;
    };
    const input = () => `refs/heads/fix ${git('rev-parse', 'HEAD')} refs/heads/fix ${'0'.repeat(40)}\n`;
    const push = (extra = {}) => {
      const r = spawnSync('bash', ['.githooks/pre-push'], { cwd: work, env: { ...env, ...extra }, encoding: 'utf8', input: input() });
      return { ...r, lines: tail(r.stderr) };
    };
    // Output to files, not pipes: the caller then waits for the hook alone, as git does.
    let runs = 0;
    const pushToFiles = (extra = {}, { hold = false } = {}) => {
      const base = join(dir, `run-${++runs}`);
      const fds = [openSync(`${base}.out`, 'w'), openSync(`${base}.err`, 'w')];
      const child = spawn('bash', ['.githooks/pre-push'], { cwd: work, env: { ...env, ...extra }, stdio: ['pipe', fds[0], fds[1]] });
      // Held, the hook waits at its first read of the refs; release() sends them.
      const release = () => child.stdin.end(input());
      if (!hold) release();
      const done = new Promise(ok => child.on('exit', status => {
        fds.forEach(fd => closeSync(fd));
        const stderr = readFileSync(`${base}.err`, 'utf8');
        ok({ status, stderr, stdout: readFileSync(`${base}.out`, 'utf8'), lines: tail(stderr) });
      }));
      return { child, done, release };
    };
    const result = check({ scenario, push, pushToFiles, row, work, dir });
    if (result?.then) return result.finally(cleanup);
    cleanup();
  } catch (error) { cleanup(); throw error; }
  function cleanup() { rmSync(dir, { recursive: true, force: true }); }
}
// After "CI ratchet failed before push" come only the causes, then the log path.
const causes = r => r.lines.slice(r.lines.lastIndexOf('ratchet: CI ratchet failed before push') + 1, -1);

test('repeated performance samples render one row on push', () => repo(({ scenario, row }) => {
  const r = scenario({ behind: false, branch: list => [...list, row('sample', {
    metric: 'latency_p50_ms', kind: 'perf', direction: 'max', ceiling: 10, repeats: 2, command: 'echo 4',
  })] });
  expect(r.status).toBe(0);
  expect(r.stdout.match(/ratchet row sample: exit 0/g)).toHaveLength(2);
  expect(r.stdout).toContain('| `sample` latency_p50_ms | perf |');
}));

test('a branch behind master is not refused for the rows master added since', () => repo(({ scenario }) => {
  const r = scenario();
  expect(r.status).toBe(0);
  expect(r.stdout).toContain('ratchet: your branch is behind master and lacks 1 new row (row-new); merge origin/master before the PR');
  expect(r.stdout + r.stderr).not.toContain('row removed');
}));
test('a branch that removes a row it started with is refused, naming that row', () => repo(({ scenario }) => {
  const r = scenario({ behind: false, branch: list => list.filter(x => x.id !== 'row-a') });
  expect(r.status).toBe(1);
  expect(causes(r)).toEqual([expect.stringMatching(/^ratchet: BLOCKED row-a loosened \(row removed\); restore it as it was at [0-9a-f]{9}, or rule it with a line "ratchet-loosen: row-a <why>" in the PR body$/)]);
}));
test('behind and removing a row: refused, and only the removed row is named', () => repo(({ scenario }) => {
  const r = scenario({ branch: list => list.filter(x => x.id !== 'row-a') });
  expect(r.status).toBe(1);
  expect(r.stdout).toContain('lacks 1 new row (row-new)');
  expect(causes(r)).toHaveLength(1);
  expect(causes(r)[0]).toStartWith('ratchet: BLOCKED row-a loosened (row removed)');
}));
test('a raised ceiling and a dropped timeout are refused against the start', () => repo(({ scenario }) => {
  const r = scenario({ branch: list => list.map(x => x.id === 'row-max' ? { ...x, ceiling: 10 } : x.id === 'row-b' ? { ...x, timeout_s: undefined } : x) });
  expect(r.status).toBe(1);
  expect(causes(r).map(l => l.split(';')[0])).toEqual(['ratchet: BLOCKED row-b loosened (timeout_s 30 → default)', 'ratchet: BLOCKED row-max loosened (ceiling 5 → 10)']);
}));
test('a failing row and a missing row are named last; the log keeps the whole output', () => repo(({ scenario, row, work }) => {
  const r = scenario({ behind: false, branch: list => [...list, row('row-fail', { command: 'echo own-row-output; false' }),
    row('row-missing', { direction: 'max', ceiling: 5, command: 'echo nope' })] });
  expect(r.status).toBe(1);
  expect(causes(r).map(l => l.split(';')[0])).toEqual(['ratchet: BLOCKED row-fail FAIL', 'ratchet: BLOCKED row-missing MISSING']);
  const path = /full output in (\S+)$/.exec(r.lines.at(-1))?.[1];
  expect(path).toMatch(/^docs\.local\/prepush-logs\/pre-push-\d{8}T\d{6}Z-[0-9a-f]+-\d+\.log$/);
  const log = readFileSync(join(work, path), 'utf8');
  expect(statSync(join(work, path)).mode & 0o777).toBe(0o600);
  expect(log).toContain(r.lines[0]); expect(log).toContain(r.lines.at(-2)); expect(log).toContain('own-row-output');
  expect(log).toContain(r.stdout.split('\n')[0]); expect(r.stdout).toContain('| `row-fail` row-fail |');
}));
test('a checkout that does not ignore the log folder keeps no log and stays clean', () => repo(({ scenario, work }) => {
  writeFileSync(join(work, '.gitignore'), 'docs.local/n4-tests/\n');
  const r = scenario({ behind: false, branch: list => list.filter(x => x.id !== 'row-a') });
  expect(r.status).toBe(1);
  expect(r.stderr).toContain('as an ignored file; this push keeps no log');
  expect(r.lines.at(-1)).toStartWith('ratchet: BLOCKED row-a loosened (row removed)');
  expect(readdirSync(work)).not.toContain('docs.local');
}));
test('the newest ten logs stay, foreign files stay, and an unwritable folder changes no exit code', () => repo(({ scenario, push, work }) => {
  const logs = join(work, 'docs.local/prepush-logs');
  mkdirSync(logs, { recursive: true });
  for (let i = 0; i < 10; i++) {
    writeFileSync(join(logs, `pre-push-2020010${i}T000000Z-abcd-1.log`), 'old\n');
    utimesSync(join(logs, `pre-push-2020010${i}T000000Z-abcd-1.log`), 1e9 + i, 1e9 + i);
  }
  // Foreign files, also ones that look like logs, are oldest of all and still stay.
  for (const name of ['notes.txt', 'pre-push-notes.log', 'pre-push-20200101T000000Z-abcd-1.log.bak']) {
    writeFileSync(join(logs, name), 'mine\n'); utimesSync(join(logs, name), 1e8, 1e8);
  }
  // A running log a killed hook left a day ago goes; one that is younger stays.
  // Running logs of a hook that is gone: a day-old one goes, a fresh one stays. Files that only look like them stay.
  const dead = spawnSync('true').pid;
  const old = [`.pre-push-${dead}.Abc123`, '.pre-push-notes.running', '.pre-push-notes.out', '.pre-push-notes.err', `.pre-push-${dead}.Ghi789.out`];
  for (const name of old) { writeFileSync(join(logs, name), 'killed\n'); utimesSync(join(logs, name), 1e9, 1e9); }
  writeFileSync(join(logs, `.pre-push-${dead}.Def456`), 'fresh\n');
  const r = scenario({ behind: false, branch: list => list.filter(x => x.id !== 'row-a') });
  expect(r.status).toBe(1);
  const left = readdirSync(logs);
  expect(left.filter(f => /^pre-push-.*-\d+\.log$/.test(f))).toHaveLength(10);
  expect(left).not.toContain('pre-push-20200100T000000Z-abcd-1.log');
  expect(left).toContain('pre-push-20200101T000000Z-abcd-1.log');
  for (const name of ['notes.txt', 'pre-push-notes.log', 'pre-push-20200101T000000Z-abcd-1.log.bak', `.pre-push-${dead}.Def456`, ...old.slice(1)]) expect(left).toContain(name);
  expect(left).not.toContain(old[0]);
  chmodSync(logs, 0o500);
  try {
    const again = push();
    expect(again.status).toBe(1);
    expect(again.stderr).toContain('pre-push: cannot write docs.local/prepush-logs/pre-push-');
    expect(again.lines.at(-1)).toStartWith('ratchet: BLOCKED row-a loosened (row removed)');
    expect(readdirSync(logs)).toHaveLength(left.length);
  } finally { chmodSync(logs, 0o700); }
}));
test('the hook ends when its steps end, not when a process they left behind does', async () => repo(async ({ scenario, pushToFiles }) => {
  scenario({ behind: false, run: false });
  const started = Date.now();
  // The leftover lives 30 s and holds the hook's output; the hook may give its log writers about 2 s.
  const r = await pushToFiles({ TOUCHED_LEFTOVER: '30', TOUCHED_FAIL: '7' }).done;
  expect(Date.now() - started).toBeLessThan(10_000);
  expect(r.status).toBe(7);
  expect(r.lines.at(-2)).toBe('touched-reason');
  expect(r.lines.at(-1)).toMatch(/^pre-push: FAILED \(exit 7\); full output in /);
}), 25_000);
test('a slow log writer still puts the reason before the last line, on the terminal and in the log', async () => repo(async ({ scenario, pushToFiles, work, dir }) => {
  scenario({ behind: false, run: false });
  // A writer that holds everything until its input ends and writes it half a second later, well inside the
  // hook's grace for its writers.
  mkdirSync(join(dir, 'slow'));
  writeFileSync(join(dir, 'slow/tee'), '#!/bin/sh\nbuf="$0.$$"\ncat > "$buf"\nsleep 0.5\n/usr/bin/tee "$@" < "$buf"\nrm -f "$buf"\n', { mode: 0o755 });
  const PATH = `${join(dir, 'slow')}:${join(dir, 'bin')}:${nodePath}`;
  for (let i = 0; i < 2; i++) {
    const r = await pushToFiles({ PATH, TOUCHED_NOISE: '300000', TOUCHED_FAIL: '7' }).done;
    expect(r.status).toBe(7);
    expect(r.lines.slice(-3, -1)).toEqual(['300000', 'touched-reason']);
    const path = /full output in (\S+)$/.exec(r.lines.at(-1))?.[1] ?? '';
    // Within a stream the log keeps the order; between stdout and stderr it cannot.
    const log = readFileSync(join(work, path), 'utf8').split('\n');
    expect(log.indexOf('touched-reason')).toBeGreaterThan(log.indexOf('300000'));
    expect(log.indexOf('300000')).toBeGreaterThan(-1);
  }
}), 60_000);
test('a running push keeps its log while other pushes fail and rotate', async () => repo(async ({ scenario, push, pushToFiles, work, dir }) => {
  scenario({ behind: false, run: false });
  const mark = join(dir, 'slow-started'), gate = join(dir, 'gate');
  const slow = pushToFiles({ TOUCHED_MARK: mark, TOUCHED_GATE: gate, TOUCHED_FAIL: '7' });
  while (!existsSync(mark)) await new Promise(ok => setTimeout(ok, 20));
  // Eleven pushes fail and rotate while the slow one waits at the gate.
  for (let i = 0; i < 11; i++) expect(push({ TOUCHED_FAIL: '8' }).status).toBe(8);
  writeFileSync(gate, '');
  const r = await slow.done;
  expect(r.status).toBe(7);
  const path = /full output in (\S+)$/.exec(r.lines.at(-1))?.[1] ?? '';
  expect(existsSync(join(work, path))).toBe(true);
  expect(readFileSync(join(work, path), 'utf8')).toContain('touched-reason');
}), 120_000);

const pause = ms => new Promise(ok => setTimeout(ok, ms));
const until = async path => { while (!existsSync(path)) await pause(20); };
test('TERM or INT to the hook alone: the running step may finish, no later step starts, and it never passes', async () => repo(async ({ scenario, pushToFiles, dir }) => {
  scenario({ behind: false, run: false });
  for (const signal of ['SIGTERM', 'SIGINT']) {
    const at = name => join(dir, `${name}-${signal}`);
    const p = pushToFiles({ TOUCHED_MARK: at('mark'), TOUCHED_GATE: at('gate'), TOUCHED_DONE: at('done'), CALL_LOG: at('calls') });
    await until(at('mark'));
    p.child.kill(signal);
    writeFileSync(at('gate'), '');
    const r = await p.done;
    await until(at('done'));
    // A Mac step would start within a moment of the touched step ending.
    await pause(1500);
    expect(existsSync(at('calls')) ? readFileSync(at('calls'), 'utf8') : '').not.toContain('mac-step');
    expect(r.status).not.toBe(0);
    expect(r.status).toBe(signal === 'SIGTERM' ? 143 : 130);
    expect(r.lines.at(-1)).toMatch(/^pre-push: FAILED \(exit 1(43|30)\); full output in /);
  }
}), 60_000);
test('a reused pid never brings an old capture into this push\'s log', async () => repo(async ({ scenario, pushToFiles, work }) => {
  scenario({ behind: false, run: false });
  const p = pushToFiles({ TOUCHED_FAIL: '7' }, { hold: true });
  const logs = join(work, 'docs.local/prepush-logs');
  mkdirSync(logs, { recursive: true });
  writeFileSync(join(logs, `.pre-push-${p.child.pid}.running`), 'previous killed push\n', { mode: 0o600 });
  p.release();
  const r = await p.done;
  expect(r.status).toBe(7);
  const log = readFileSync(join(work, /full output in (\S+)$/.exec(r.lines.at(-1))?.[1] ?? 'missing'), 'utf8');
  expect(log).toContain('touched-reason'); expect(log).not.toContain('previous killed push');
}), 30_000);
test('a live push keeps its running log however old it is', async () => repo(async ({ scenario, push, pushToFiles, work, dir }) => {
  scenario({ behind: false, run: false });
  const mark = join(dir, 'live-started'), gate = join(dir, 'live-gate');
  const slow = pushToFiles({ TOUCHED_MARK: mark, TOUCHED_GATE: gate, TOUCHED_FAIL: '7' });
  await until(mark);
  const logs = join(work, 'docs.local/prepush-logs');
  const own = readdirSync(logs).filter(name => name.startsWith(`.pre-push-${slow.child.pid}.`));
  expect(own.length).toBeGreaterThan(0);
  for (const name of own) utimesSync(join(logs, name), 1e9, 1e9);
  // Another push sweeps the folder while the old-looking one still runs.
  expect(push().status).toBe(0);
  writeFileSync(gate, '');
  const r = await slow.done;
  expect(r.status).toBe(7);
  expect(r.lines.at(-1)).not.toContain('(lost');
  expect(readFileSync(join(work, /full output in (\S+)$/.exec(r.lines.at(-1))?.[1] ?? 'missing'), 'utf8')).toContain('touched-reason');
}), 60_000);
