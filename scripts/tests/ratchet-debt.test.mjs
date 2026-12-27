import { test, expect } from 'bun:test';
import { evaluate, parseRows } from '../ratchet/table.mjs';
import { pythonFor, runRows } from '../ratchet/run-rows.mjs';
import { tmpdir } from 'node:os';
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

// Scan the checkout once. Only the scratch index tracks the Python probe,
// so the two follow-up scans count just its names, even beside size fixtures.
test('each actual debt row fails the table on growth and passes after restoration', () => {
  const root = resolve(import.meta.dir, '../..');
  const debt = rows.filter(r => r.id === 'py-undefined-names' || r.id.startsWith('size-'));
  expect(debt.map(r => r.id)).toEqual(rows.filter(r => r.command.includes('measure-code.py')).map(r => r.id));
  const selected = parseRows({ schema: 1, rows: debt });
  const python = pythonFor(selected);
  function measure(cwd, status) {
    const results = runRows({ rows: selected, cwd, head: 'fixture', python });
    const table = evaluate({ rows: selected, baseRows: selected, head: 'fixture', results });
    expect(table.ok).toBe(status === 'PASS');
    expect(table.rows.map(r => [r.id, r.status])).toEqual(debt.map(r => [r.id, status]));
    return table.rows.map(r => r.value);
  }

  const baseline = measure(root, 'PASS');
  const cwd = mkdtempSync(join(tmpdir(), 'debt-'));
  try {
    const git = (...args) => spawnSync('git', args, { cwd, env: { PATH: process.env.PATH } });
    expect(git('init', '-q').status).toBe(0);
    mkdirSync(join(cwd, 'scripts/ratchet'), { recursive: true });
    writeFileSync(join(cwd, 'scripts/ratchet/measure-code.py'), readFileSync(script));
    const originals = debt.map((row, i) => {
      const names = row.id === 'py-undefined-names';
      const file = names ? 'probe.py' : row.command.split(/--(?:lines|bytes) /)[1];
      const path = resolve(cwd, file);
      expect(path.startsWith(cwd + '/')).toBe(true);
      mkdirSync(resolve(path, '..'), { recursive: true });
      // Reproduce the measured name count, including any slack below the ceiling.
      const unit = names ? 'print(ratchet_undefined_name)\n' : '\n';
      const original = names ? Buffer.from(unit.repeat(baseline[i])) : readFileSync(join(root, file));
      const growth = row.ceiling + 1 - baseline[i];
      writeFileSync(path, Buffer.concat([original, Buffer.from(unit.repeat(growth))]));
      return { path, original };
    });
    expect(git('add', '-f', 'probe.py').status).toBe(0);
    expect(measure(cwd, 'FAIL')).toEqual(debt.map(r => r.ceiling + 1));
    for (const { path, original } of originals) writeFileSync(path, original);
    expect(measure(cwd, 'PASS')).toEqual(baseline);
  } finally { rmSync(cwd, { recursive: true, force: true }); }
}, 30_000);

const source = resolve(import.meta.dir, '../..');
function copyInto(root, file) {
  mkdirSync(dirname(join(root, file)), { recursive: true });
  copyFileSync(join(source, file), join(root, file));
}

test('growth preserves an edit saved in the caller during measurement', () => fixture(root => {
  const row = rows.find(r => r.id === 'size-skill-pr-loop');
  const file = row.command.split('--bytes ')[1];
  for (const name of ['tests/ratchet-debt.test.mjs', 'ratchet/table.mjs', 'ratchet/run-rows.mjs',
    'ratchet/python-env.mjs', 'ratchet/python/.python-version', 'ratchet/python/requirements.txt']) copyInto(root, 'scripts/' + name);
  copyInto(root, file);
  const selected = [rows.find(r => r.id === 'py-undefined-names'), row];
  writeFileSync(join(root, 'scripts/ratchet/rows.json'), JSON.stringify({ schema: 1, rows: selected }));
  // Simulate a single save after the baseline measurement.
  writeFileSync(join(root, 'scripts/ratchet/measure-code.py'), readFileSync(script, 'utf8') + `
caller = Path(${JSON.stringify(root)}).resolve()
if Path.cwd() != caller and not Path('saved').exists():
    Path('saved').touch()
    (caller / ${JSON.stringify(file)}).write_text('saved edit')
`);
  execFileSync('git', ['add', '-f', '.'], { cwd: root, env: cleanEnv });
  execFileSync(process.execPath, ['test', '--no-env-file', './scripts/tests/ratchet-debt.test.mjs', '-t', '^each actual debt row'], {
    cwd: root, env: { ...cleanEnv, PYTHON_BIN: pythonFor({ schema: 1, rows: selected }).python },
  });
  expect(readFileSync(join(root, file), 'utf8')).toBe('saved edit');
}), 30_000);
