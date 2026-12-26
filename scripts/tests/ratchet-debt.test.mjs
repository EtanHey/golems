import { test, expect } from 'bun:test';
import { evaluate, parseRows } from '../ratchet/table.mjs';
import { pythonFor, runRows } from '../ratchet/run-rows.mjs';
import { execFileSync, spawnSync } from 'node:child_process';
import { copyFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync, readFileSync } from 'node:fs';
import { dirname, resolve, join } from 'node:path';
mkdirSync(resolve('docs.local/l3-tests'), { recursive: true });
const script = resolve(import.meta.dir, '../ratchet/measure-code.py');
const cleanEnv = { PATH: process.env.PATH, HOME: process.env.HOME };
const rows = JSON.parse(readFileSync(resolve(import.meta.dir, '../ratchet/rows.json'))).rows;
function fixture(fn) {
  const cwd = mkdtempSync(resolve('docs.local/l3-tests/debt-'));
  const run = (...args) => spawnSync('python3', [script, ...args], { cwd, env: cleanEnv, encoding: 'utf8' });
  try {
    execFileSync('git', ['init', '-q'], { cwd, env: cleanEnv });
    fn(cwd, run);
  } finally { rmSync(cwd, { recursive: true, force: true }); }
}
test('undefined-name mutation grows the count; tracked vendor and local files stay excluded', () => fixture((cwd, run) => {
  writeFileSync(join(cwd, 'app.py'), 'print(1)\n');
  for (const dir of ['vendor', 'vendored', 'node_modules', '.worktrees', 'docs.local']) {
    mkdirSync(join(cwd, dir)); writeFileSync(join(cwd, dir, 'bad.py'), 'print(excluded_name)\n');
  }
  spawnSync('git', ['add', '-f', '.'], { cwd, env: cleanEnv });
  expect(run('--undefined-names').status).toBe(0);
  expect(run('--undefined-names').stdout.trim()).toBe('0');
  writeFileSync(join(cwd, 'app.py'), 'print(new_undefined_name)\n');
  expect(run('--undefined-names').stdout.trim()).toBe('1');
  writeFileSync(join(cwd, 'app.py'), 'def broken(:\n');
  expect(run('--undefined-names').status).not.toBe(0);
}));
test('line-count mutation exceeds ceiling and missing file fails closed', () => fixture((cwd, run) => {
  writeFileSync(join(cwd, 'app.py'), 'a\nb\n');
  expect(run('--lines', 'app.py').stdout.trim()).toBe('2');
  writeFileSync(join(cwd, 'app.py'), 'a\nb\nc\n');
  expect(Number(run('--lines', 'app.py').stdout)).toBeGreaterThan(2);
  expect(run('--lines', 'missing.py').status).not.toBe(0);
}));
test('byte-size mode counts bytes and a missing file fails closed', () => fixture((cwd, run) => {
  writeFileSync(join(cwd, 'SKILL.md'), 'abc\nd');
  expect(run('--bytes', 'SKILL.md').stdout.trim()).toBe('5');
  expect(run('--bytes', 'missing.md').status).not.toBe(0);
}));

// The lead skills load in full at every kickoff. Their ceilings sit in rows.json:
// growth fails the ratchet, and a cut must be kept by lowering the ceiling.
const LEAD_SKILLS = ['agent-routing', 'large-plan', 'pr-loop'];
const SLACK = 0.05;
function leadSkillProblems(rowList, sizeOf) {
  const problems = [];
  for (const skill of LEAD_SKILLS) {
    const row = rowList.find(r => r.id === `size-skill-${skill}`);
    const file = `skills/golem-powers/${skill}/SKILL.md`;
    if (!row || row.command !== `python3 scripts/ratchet/measure-code.py --bytes ${file}`) { problems.push(`${skill}: no byte ceiling row`); continue; }
    const size = sizeOf(file);
    if (size > row.ceiling) problems.push(`${file} is ${size} bytes, over its ceiling ${row.ceiling}: shorten it or move text to references/`);
    else if (size < row.ceiling * (1 - SLACK)) problems.push(`${file} is ${size} bytes, more than 5% below its ceiling ${row.ceiling}: lower the ceiling in scripts/ratchet/rows.json to ${size} so the cut is kept`);
  }
  return problems;
}
test('lead skill SKILL.md files stay at or under their byte ceilings, and a cut lowers the ceiling', () => {
  const root = resolve(import.meta.dir, '../..');
  const sizeOf = file => readFileSync(join(root, file)).length;
  expect(leadSkillProblems(rows, sizeOf)).toEqual([]);
  const row = rows.find(r => r.id === 'size-skill-pr-loop');
  const at = size => leadSkillProblems(rows, file => file.includes('/pr-loop/') ? size : sizeOf(file));
  expect(at(row.ceiling)).toEqual([]);
  expect(at(row.ceiling + 1)[0]).toContain('shorten it or move text to references/');
  expect(at(Math.ceil(row.ceiling * 0.95))).toEqual([]);
  expect(at(Math.floor(row.ceiling * 0.95) - 1)[0]).toContain('lower the ceiling');
});

test('one size worker counts bytes and LF independently and preserves custom commands', () => fixture(cwd => {
  const selected = rows.filter(r => r.id.startsWith('size-'));
  expect(selected).toHaveLength(8);
  const write = (path, body) => {
    mkdirSync(join(cwd, path, '..'), { recursive: true });
    writeFileSync(join(cwd, path), body, { mode: 0o755 });
  };
  write('scripts/ratchet/measure-code.py', readFileSync(script));
  write('python3', '#!/bin/sh\necho started >> starts\nPATH="${PATH#*:}" exec python3 "$@"\n');
  const data = 'é\r\ntail';
  for (const r of selected) write(r.command.split(' ').pop(), data);
  const measure = list => {
    write('starts', '');
    const logs = [];
    const { results } = runRows({ cwd, head: 'fixture', rows: { schema: 1, rows: list },
      python: { python: 'python3', shim: cwd }, log: (_, run) => logs.push(run.status) });
    expect(logs).toHaveLength(list.length);
    expect(readFileSync(join(cwd, 'starts'), 'utf8').trim().split('\n')).toEqual(['started']);
    return results;
  };
  const result = measure(selected);
  for (const r of selected) expect(result[r.id].value).toBe(r.command.includes('--bytes') ? Buffer.byteLength(data) : 1);
  const missing = { ...selected[1], command: 'python3 scripts/ratchet/measure-code.py --lines absent' };
  const changed = { ...selected[3], command: 'echo 47' };
  const partial = measure([selected[0], missing, selected[2], changed]);
  expect(partial[missing.id]).toBeUndefined();
  expect(partial[selected[2].id].value).toBe(1);
  expect(partial[changed.id].value).toBe(47);
}), 30_000);

test('CI debt rows exist and are numeric ceilings', () => {
  for (const id of ['py-undefined-names', 'size-repogolem-config', 'size-install-hooks', 'size-rm', 'size-codex-dispatch', 'size-tmp-block', 'size-skill-agent-routing', 'size-skill-large-plan', 'size-skill-pr-loop']) {
    const row = rows.find(r => r.id === id);
    expect(row).toBeDefined(); expect(row.runner).toBe('ci'); expect(row.direction).toBe('max');
    expect(typeof row.ceiling).toBe('number');
  }
});

const source = resolve(import.meta.dir, '../..');
function copyInto(root, file) {
  mkdirSync(dirname(join(root, file)), { recursive: true });
  copyFileSync(join(source, file), join(root, file));
}

// Keep the full tracked Python scan, but only grow files in a disposable repository.
test('each actual debt row fails the table on growth and passes after restoration', () => fixture(root => {
  const debt = rows.filter(r => r.id === 'py-undefined-names' || r.id.startsWith('size-'));
  const target = row => row.id === 'py-undefined-names' ? 'skills/golem-powers/git-guardian/git_safety_impl/rm.py' : row.command.split(/--(?:lines|bytes) /)[1];
  const tracked = execFileSync('git', ['ls-files', '-z', '--', '*.py'], { cwd: source, env: cleanEnv, encoding: 'utf8' });
  for (const file of new Set([...tracked.split('\0').filter(Boolean), ...debt.map(target)])) copyInto(root, file);
  execFileSync('git', ['add', '-f', '.'], { cwd: root, env: cleanEnv });
  const python = pythonFor({ schema: 1, rows: debt });
  for (const row of debt) {
    const path = join(root, target(row));
    const original = readFileSync(path);
    const selected = parseRows({ schema: 1, rows: [row] });
    const measure = () => runRows({ rows: selected, cwd: root, head: 'fixture', python });
    const verdict = () => evaluate({ rows: selected, baseRows: selected, head: 'fixture', results: measure() });
    try {
      const baseline = measure();
      expect(evaluate({ rows: selected, baseRows: selected, head: 'fixture', results: baseline }).ok).toBe(true);
      // Refactors can shrink a metric below its ceiling; cross the actual ceiling
      // rather than assuming one added line or undefined name is enough.
      const growth = row.ceiling - baseline.results[row.id].value + 1;
      const mutation = row.id === 'py-undefined-names' ? '\nprint(ratchet_new_undefined_name)\n' : '\n';
      writeFileSync(path, Buffer.concat([original, Buffer.from(mutation.repeat(growth))]));
      expect(verdict().rows[0].status).toBe('FAIL');
    } finally { writeFileSync(path, original); }
    expect(verdict().ok).toBe(true);
  }
}), 30_000);

test('growth preserves an edit saved in the caller during measurement', () => fixture(root => {
  const row = rows.find(r => r.id === 'size-skill-pr-loop');
  const file = row.command.split('--bytes ')[1];
  for (const name of ['tests/ratchet-debt.test.mjs', 'ratchet/table.mjs', 'ratchet/run-rows.mjs',
    'ratchet/python-env.mjs', 'ratchet/python/.python-version', 'ratchet/python/requirements.txt']) copyInto(root, 'scripts/' + name);
  copyInto(root, file);
  writeFileSync(join(root, 'scripts/ratchet/rows.json'), JSON.stringify({ schema: 1, rows: [row] }));
  // Simulate a single save after the baseline measurement.
  writeFileSync(join(root, 'scripts/ratchet/measure-code.py'), readFileSync(script, 'utf8') +
    "\nif not Path('saved').exists():\n    Path('saved').touch()\n    Path(" + JSON.stringify(join(root, file)) + ").write_text('saved edit')\n");
  execFileSync('git', ['add', '-f', '.'], { cwd: root, env: cleanEnv });
  execFileSync(process.execPath, ['test', '--no-env-file', './scripts/tests/ratchet-debt.test.mjs', '-t', '^each actual debt row'], {
    cwd: root, env: { ...cleanEnv, PYTHON_BIN: pythonFor({ schema: 1, rows: [row] }).python },
  });
  expect(readFileSync(join(root, file), 'utf8')).toBe('saved edit');
}), 30_000);
