#!/usr/bin/env node
// Select actual CI commands; the workflow remains the command inventory.
// Only the checked-out HEAD can be pushed; other branch heads are refused.
import { readFileSync, readdirSync, existsSync, mkdirSync, appendFileSync, accessSync, constants, renameSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, basename, resolve, join } from 'node:path';
import { homedir, hostname } from 'node:os';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
process.chdir(root);
const python = process.env.PYTHON_BIN || 'python3';
function available(command) {
  return (command.includes('/') ? [command] : (process.env.PATH || '').split(':').map(p => join(p || '.', command)))
    .some(p => { try { accessSync(p, constants.X_OK); return true; } catch { return false; } });
}
const warnMissing = tool => console.error(`prepush-touched: ${tool} not installed here; dependent checks will run in CI`);
const pythonModules = new Set();
function run(command, env = {}, capture = false, patternSelected = false, retrySuite = false) {
  if (command[0] !== 'git' && !available(command[0])) { warnMissing(command[0]); return capture ? '' : null; }
  if (command[1] === '-m' && command[2] === 'pytest' && !pythonModules.has(command[0])) {
    const probe = spawnSync(command[0], ['-c', "import importlib.util; raise SystemExit(0 if importlib.util.find_spec('pytest') else 1)"], { encoding: 'utf8' });
    if (probe.status === 1) { warnMissing('pytest'); return capture ? '' : null; }
    pythonModules.add(command[0]);
  }
  const display = command.join(' ');
  console.error(`prepush-touched: RUN ${display.length > 700 ? display.slice(0, 700) + ' … (' + command.length + ' args)' : display}`);
  const execute = () => spawnSync(command[0], command.slice(1), {
    cwd: root, env: { ...process.env, ...env }, encoding: 'utf8',
    ...(command[0] === 'bats' ? { timeout: 180_000, killSignal: 'SIGKILL' } : {}),
    maxBuffer: 64 * 1024 * 1024,
    stdio: retrySuite ? ['ignore', 'pipe', 'pipe'] : capture ? ['ignore', 'pipe', 'inherit'] : ['ignore', 'inherit', 'inherit'],
  });
  let r = execute();
  if (r.error?.code === 'ENOENT' && command[0] !== 'git') { warnMissing(command[0]); return capture ? '' : null; }
  if (!r.error && r.status === 5 && patternSelected && command[1] === '-m' && command[2] === 'pytest') {
    if (r.stdout) process.stdout.write(r.stdout);
    if (r.stderr) process.stderr.write(r.stderr);
    console.error(`prepush-touched: WARN no tests collected; skipping ${display}`);
    return r.stdout || '';
  }
  if (retrySuite && (r.error || r.status !== 0)) {
    const first = r;
    const tail = result => [result.stdout, result.stderr].filter(Boolean).join('\n').trimEnd().split('\n').slice(-40).join('\n');
    console.error(`prepush-touched: FAIL ${display} run 1 (${first.error?.message || first.status})\n${tail(first)}`);
    console.error(`prepush-touched: RETRY ${display}`);
    r = execute();
    if (r.error || r.status !== 0) {
      console.error(`prepush-touched: FAIL ${display} run 2 (${r.error?.message || r.status})\n${tail(r)}`);
    } else {
      const ledger = join(homedir(), '.golems/prepush-flakes.jsonl');
      mkdirSync(dirname(ledger), { recursive: true });
      appendFileSync(ledger, JSON.stringify({ ts: new Date().toISOString(), repo: root,
        head_sha: git('rev-parse', 'HEAD'), command: display,
        first_exit: first.status > 0 ? first.status : 1, first_tail: tail(first), host: hostname() }) + '\n');
      console.error(`prepush-touched: FLAKE ${display} failed then passed on retry; logged`);
    }
  }
  if (retrySuite && r.status === 0) {
    if (r.stdout) process.stdout.write(r.stdout);
    if (r.stderr) process.stderr.write(r.stderr);
  }
  if (r.error || r.status !== 0) {
    console.error(`prepush-touched: FAIL ${command.join(' ')} (${r.error?.message || r.status})`);
    // 75 would tell the hook that a stage of this push waited in vain for a heavy slot. The suite's own code is in the line above.
    throw Object.assign(new Error(`suite command failed: ${display}`), { exitCode: r.status > 0 && r.status !== 75 ? r.status : 1 });
  }
  return r.stdout || '';
}
const listedSuites = [];
const suite = (command, patternSelected = false, direct = true) => {
  const path = command.find(p => /^(?:\.\/)?(scripts|skills|packages|launchd)\//.test(p))?.replace(/^\.\//, '');
  listedSuites.push({ command, path, patternSelected, direct });
};
function executeSuites() {
  const raw = process.env.GOLEMS_PREPUSH_BUDGET_SECONDS ?? '180';
  const budget = Number(raw);
  if (!raw.trim() || !Number.isFinite(budget) || budget < 0) throw new Error('invalid GOLEMS_PREPUSH_BUDGET_SECONDS');
  const ledger = process.env.GOLEMS_PREPUSH_DURATIONS || join(homedir(), '.golems/prepush-durations.json');
  let durations = {};
  try {
    durations = JSON.parse(readFileSync(ledger, 'utf8'));
    if (!durations || Array.isArray(durations) || typeof durations !== 'object' ||
        Object.values(durations).some(n => typeof n !== 'number' || !Number.isFinite(n) || n < 0)) throw new Error('invalid durations');
  } catch (error) {
    durations = {};
    if (error.code !== 'ENOENT') console.error(`prepush-touched: WARN duration ledger ignored: ${error.message}`);
  }
  const estimate = s => durations[s.command.join(' ')] ?? 30;
  const unique = new Map();
  for (const s of listedSuites) {
    const key = JSON.stringify(s.command);
    const prior = unique.get(key);
    if (prior) { prior.direct ||= s.direct; prior.patternSelected &&= s.patternSelected; }
    else unique.set(key, { ...s });
  }
  const ordered = [...unique.values()].sort((a, b) => Number(b.direct) - Number(a.direct) || estimate(a) - estimate(b));
  const started = performance.now();
  let failure, updated = false;
  for (let i = 0; i < ordered.length; i++) {
    const s = ordered[i];
    if (budget && (performance.now() - started) / 1000 + estimate(s) > budget) {
      const commands = ordered.slice(i).map(s => s.command.join(' '));
      console.error(`prepush-touched: DEFERRED to hosted CI (budget ${budget}s): ${commands.length} suites\n${commands.map(c => '  ' + c).join('\n')}`);
      try {
        const audit = join(homedir(), '.golems/prepush-flakes.jsonl');
        mkdirSync(dirname(audit), { recursive: true });
        appendFileSync(audit, JSON.stringify({ ts: new Date().toISOString(), event: 'budget-deferred', repo: root,
          head_sha: git('rev-parse', 'HEAD'), budget_seconds: budget, commands, host: hostname() }) + '\n');
      } catch (error) { console.error(`prepush-touched: WARN deferral audit: ${error.message}`); }
      break;
    }
    const before = performance.now();
    try {
      if (run(s.command, {}, false, s.patternSelected, true) === null) continue;
    } catch (error) { failure = error; }
    const elapsed = (performance.now() - before) / 1000;
    const key = s.command.join(' ');
    const prior = durations[key];
    // Refresh insertion order so the least recently measured commands expire first.
    delete durations[key];
    durations[key] = prior === undefined ? elapsed : prior * 0.7 + elapsed * 0.3;
    updated = true;
    if (failure) break;
  }
  if (updated) {
    const retained = Object.fromEntries(Object.entries(durations).slice(-1024));
    const temporary = `${ledger}.${process.pid}.tmp`;
    try {
      mkdirSync(dirname(ledger), { recursive: true });
      writeFileSync(temporary, JSON.stringify(retained) + '\n', { flag: 'wx' });
      renameSync(temporary, ledger);
    } catch (error) { console.error(`prepush-touched: WARN duration ledger update: ${error.message}`); }
    finally { try { rmSync(temporary, { force: true }); } catch {} }
  }
  if (failure) throw failure;
  console.error(`prepush-touched: touched suites wall time ${((performance.now() - started) / 1000).toFixed(2)}s`);
}
const git = (...args) => run(['git', ...args], {}, true).trim();
function walk(dir) {
  if (!existsSync(dir)) return [];
  return readdirSync(dir, { withFileTypes: true }).flatMap(e => {
    const path = join(dir, e.name);
    return e.isDirectory() && !['__pycache__', 'node_modules', '.pytest_cache', '_archive'].includes(e.name)
      ? walk(path) : e.isFile() ? [path.replaceAll('\\', '/')] : [];
  });
}
function skip() {
  // Same destination and fields as tmp-block's log_bypass; failure is a denial.
  const ledger = (process.env.TMP_BLOCK_LEDGER || '~/.claude/logs/tmp-block-ledger.jsonl')
    .replace(/^~(?=\/)/, homedir());
  mkdirSync(dirname(ledger), { recursive: true });
  appendFileSync(ledger, JSON.stringify({ ts: new Date().toISOString(), tool: 'pre-push',
    targets: [], session_id: process.env.CLAUDE_SESSION_ID || '', cwd: root,
    hatch: 'GOLEMS_PREPUSH_TOUCHED=0', command: 'scripts/ci/prepush-touched.sh' }) + '\n');
  console.error(`prepush-touched: SKIP GOLEMS_PREPUSH_TOUCHED=0; logged to ${ledger}`);
}
async function main() {
  const listOnly = process.argv.includes('--list');
  const all = listOnly && process.argv.includes('--all');
  if (!listOnly && process.env.GOLEMS_PREPUSH_TOUCHED === '0') return skip();
  if (!available('git')) return warnMissing('git');
  const args = process.argv.slice(2).filter(arg => !listOnly || (arg !== '--list' && arg !== '--all'));
  const ranges = [];
  if (all && !args.length) {
    // Whole-tree selection needs no ref range.
  } else if (args.length) {
    if (args.length !== 1 || !/^[^.]+\.\.[^.]+$/.test(args[0]) || args[0].startsWith('-'))
      throw new Error('usage: prepush-touched.sh [base..head] or pre-push stdin');
    ranges.push(args[0].split('..'));
  } else {
    const input = readFileSync(0, 'utf8').trim();
    if (input) {
      for (const line of input.split('\n')) {
        const fields = line.trim().split(/\s+/);
        if (fields.length !== 4) throw new Error('malformed pre-push ref line');
        const [, head, , remote] = fields;
        if (/^0+$/.test(head)) continue;
        if (!/^[a-zA-Z0-9]+$/.test(head + remote)) throw new Error('invalid push object IDs');
        const known = !/^0+$/.test(remote) &&
          spawnSync('git', ['cat-file', '-e', remote + '^{commit}']).status === 0;
        // An existing branch can still be compared when master is absent or unrelated.
        const base = known
          ? spawnSync('git', ['merge-base', 'origin/master', head], { encoding: 'utf8' }).stdout.trim() || remote
          : git('merge-base', 'origin/master', head);
        const incremental = known &&
          spawnSync('git', ['merge-base', '--is-ancestor', base, remote]).status === 0;
        // Suite selection can omit merged master changes. Publication still scans
        // the entire push from the old tip whenever we have that object.
        ranges.push([incremental ? remote : base, head, known ? remote : base]);
      }
    } else {
      // A manual invocation without refs checks the branch range.
      console.error('prepush-touched: no ref input; checking merge-base(origin/master, HEAD)..HEAD');
      ranges.push([git('merge-base', 'origin/master', 'HEAD'), 'HEAD']);
    }
  }
  if (!all && !ranges.length) return console.error('prepush-touched: SKIP delete-only push');
  const allScripts = all ? walk('scripts') : null;
  const changed = new Set(allScripts ?? ranges.flatMap(([base, head]) =>
    git('diff', '--name-only', '--no-renames', '-z', `${base}..${head}`).split('\0').filter(Boolean)));
  const rowTest = 'scripts/tests/ratchet-python-env.test.mjs';
  const checkRows = [...changed].some(p => p.startsWith('scripts/ratchet/'));
  if (!listOnly) {
    // Check every unpublished tree, including merges and intermediate commits.
    for (const [selectionBase, head, base = selectionBase] of ranges) {
      const original = git('rev-parse', 'HEAD');
      const target = git('rev-parse', head);
      if (original !== target) throw new Error('push head differs from checkout; check out that head before pushing');
      if (!available(process.env.PUBLISH_BOUNDARY_RUBY_BIN || 'ruby')) { warnMissing('ruby'); continue; }
      run(['bash', 'scripts/check-publish-boundary.sh'], {
        PUBLISH_BOUNDARY_HISTORY_MODE: 'ratchet', PUBLISH_BOUNDARY_HISTORY_BASE: base,
        PUBLISH_BOUNDARY_PRE_PUSH: '1',
      });
    }
    if (all || [...changed].some(p => p.endsWith('.bats') || /-parts\/.*\.bash$/.test(p) || /bats-(bash32|dead-asserts|suites)/.test(p))) {
      run(['node', 'scripts/ci/check-bats-bash32.mjs']);
      suite(['node', '--test', 'scripts/tests/check-bats-bash32.test.mjs']);
      run(['node', 'scripts/ci/check-bats-dead-asserts.mjs']);
      suite(['node', '--test', 'scripts/tests/check-bats-dead-asserts.test.mjs']);
    }
    run(['node', 'scripts/ci/check-model-role-drift.mjs']);
    const ledger = 'scripts/tests/fixtures/split-comments.json';
    const checker = 'scripts/ci/check-split-comments.py';
    const { files, transitions } = JSON.parse(readFileSync(ledger, 'utf8'));
    if (changed.has(ledger) || changed.has(checker) || Object.keys(files).some(p => changed.has(p)) ||
        transitions.some(s => changed.has(s.original_path) || s.parts.some(p => changed.has(p)))) {
      run([python, checker]);
    }
    const coupling = 'scripts/sync/check-skill-coupling.py';
    if ([...changed].some(p => p.startsWith('skills/golem-powers/')) || changed.has(coupling) ||
        changed.has('scripts/sync/golems-sync.sh') || changed.has('scripts/sync/golems-sync-coupling-allowlist.tsv')) {
      run([python, coupling, git('rev-parse', ranges[0][1])]);
    }
    if (checkRows) run(['bun', 'test', '--timeout', '60000', './' + rowTest]);
    const scans = git('ls-files', '-z', 'skills/**/*.md').split('\0').filter(Boolean);
    run(['node', 'scripts/ci/canon-drift-lint.mjs', '--check', '--routing-allowlist',
      'scripts/ci/routing-restatement-allowlist.json', ...scans.flatMap(p => ['--routing-scan', p])]);

  }
  let parse;
  try { ({ parse } = await import('yaml')); } catch (error) {
    if (error.code !== 'ERR_MODULE_NOT_FOUND') throw error;
    if (listOnly) throw new Error('yaml not installed; cannot list selection');
    return warnMissing('yaml');
  }
  const skillBats = [];
  if (all || [...changed].some(p => p.startsWith('.github/workflows/'))) {
    suite(['bun', 'test', './scripts/tests/build-release.test.mjs', '-t', 'workflow']);
  }
  const workflow = parse(readFileSync('.github/workflows/golem-powers-skill-tests.yml', 'utf8'));
  const skills = [...new Set([...changed].filter(p => p.startsWith('skills/golem-powers/')).map(p => p.split('/')[2]))];
  if (skills.length) {
    suite(['node', '--test', 'scripts/tests/model-roles.test.mjs', 'scripts/tests/model-role-wiring.test.mjs']);
    const listed = run(['bash', 'scripts/ci/run-skill-tests.sh', ...skills], { RUN_SKILL_TESTS_LIST_ONLY: '1' }, true)
      .trim().split('\n');
    const selected = listed.filter(p => skills.some(s => p.startsWith(`skills/golem-powers/${s}/`)));
    const suites = selected.filter(p => !p.endsWith('.py'));
    if (suites.length) suite([python, '-m', 'pytest', ...suites, '-q']);
    skillBats.push(...skills.flatMap(s => walk(`skills/golem-powers/${s}`)).filter(p => p.endsWith('.bats')));
    for (const evalSuite of selected.filter(p => p.endsWith('.py'))) suite([python, evalSuite]);
  }
  // These are the pristine gate's input families (FILES and imported split modules).
  const pristine = [...changed].some(p =>
    /^skills\/golem-powers\/(_shared|tmp-block|git-guardian)\//.test(p) ||
    /^scripts\/(ci\/pristine-harness|tests\/fixtures\/(pristine-harness|codex-sessions)|repogolem\/(golem-dispatch\.zsh|worktree-bootstrap\.sh))/.test(p));
  if (pristine) {
    const baseline = workflow.jobs['python-skill-tests'].steps.find(s => s.name === 'Pristine split baseline gate');
    if (!baseline?.run) throw new Error('CI pristine baseline command missing');
    // CI also checks launcher fingerprints. Keep the local baseline check portable.
    const args = baseline.run.trim().split(/\s+/).slice(1);
    suite([python, ...args.map(arg => arg === 'check-and-verify' ? 'check' : arg)]);
  }

  const inventory = [];
  const security = parse(readFileSync('.github/workflows/security.yml', 'utf8'));
  const scriptSteps = workflow.jobs['script-tests']?.steps ?? [];
  const steps = [...scriptSteps, ...Object.values(security.jobs).flatMap(job => job.steps || [])];
  const lanes = ['bun', 'node'].map(row => ['node', 'scripts/ci/run-lanes.mjs', `scripts/ci/${row}-suites.json`]);
  const found = new Set();
  for (const step of steps) {
    const lines = (step.run || '').replace(/\\\n\s*/g, ' ').split('\n');
    for (const line of lines.flatMap(line => {
      // Only simple literal words. A wrapper or extra arguments may change the selection.
      const words = line.replace(/\s+#.*$/, '').trim().split(/\s+/)
        .map(word => word.replace(/^(['"])(.*)\1$/, '$2'));
      const lane = lanes.find(args => words.length === args.length && args.every((word, i) =>
        word === words[i] || (i > 0 && './' + word === words[i])));
      if (!lane) return [line];
      if (scriptSteps.includes(step)) found.add(lane);
      return JSON.parse(readFileSync(lane[2], 'utf8')).units.map(u => u.command.join(' '));
    })) {
      const tokens = line.trim().split(/\s+/);
      if (/^node scripts\/ci\/run-lanes\.mjs scripts\/ci\/python-suites-[12]\.json$/.test(line.trim())) {
        for (const { command } of JSON.parse(readFileSync(tokens[2], 'utf8')).units) {
          const path = command.includes('unittest') ? `scripts/tests/${command.at(-1)}`
            : command.find(arg => arg.endsWith('.py'));
          inventory.push({ command, path });
        }
        continue;
      }
      if (!/^(bun|node|bash|python|python3\.9)$/.test(tokens[0])) continue;
      if (!(tokens.includes('test') || tokens.includes('--test') || tokens.includes('pytest') ||
            tokens.includes('unittest') || tokens.some(t => t.endsWith('.test.sh')))) continue;
      const first = tokens.findIndex(t => /^(\.\/)?(scripts|skills)\//.test(t));
      if (first < 0) continue;
      if (tokens.includes('unittest')) {
        // Local discovery runs in the foreground, without the workflow's log redirection.
        if (/^>"\$RUNNER_TEMP\/\w+\.log" 2>&1 &$/.test(tokens.slice(-3).join(' '))) tokens.splice(-3);
        const pattern = tokens[tokens.indexOf('-p') + 1];
        inventory.push({ command: tokens, path: `scripts/tests/${pattern}` });
      } else {
        for (const path of tokens.slice(first).filter(t => /^(\.\/)?(scripts|skills)\//.test(t))) {
          const flags = tokens.slice(first).filter(t => t.startsWith('-'));
          inventory.push({ command: [...tokens.slice(0, first), path, ...flags], path: path.replace(/^\.\//, '') });
        }
      }
    }
  }
  for (const lane of lanes) {
    if (!found.has(lane) && (lane === lanes[0] || existsSync(lane[2])))
      throw new Error(`Cannot select suites from script-tests: expected ${lane.join(' ')}`);
  }
  // run-skill-tests also collects scripts/tests pytest files, beyond named steps.
  const scripts = allScripts ?? walk('scripts');
  for (const path of scripts.filter(p => p.startsWith('scripts/tests/') && /\/(?:test_[^/]*|[^/]*_test)\.py$/.test(p)))
    inventory.push({ command: [python, '-m', 'pytest', path, '-q'], path, patternSelected: true });
  for (const path of scripts.filter(p => /^scripts\/test_[^/]*\.py$/.test(p)))
    inventory.push({ command: [python, path], path });
  const manifest = JSON.parse(readFileSync('scripts/ci/bats-suites.json', 'utf8'));
  const bats = manifest.run.map(name => `scripts/tests/${name}`);
  const texts = new Map();
  const text = p => {
    if (!texts.has(p)) texts.set(p, existsSync(p) ? (readdirSafe(p) ? walk(p).map(text).join('\n') : readFileSync(p, 'utf8')) : '');
    return texts.get(p);
  };
  function readdirSafe(p) { try { readdirSync(p); return true; } catch { return false; } }
  const references = (suite, path) => suite === path || suite.startsWith(path + '/') ||
    text(suite).includes(path) || text(suite).includes(basename(path));
  const relevant = [...changed].filter(p => p.startsWith('scripts/') || p.startsWith('.githooks/'));
  const launchd = [...changed].filter(p => /^launchd\/[^/]+\.(sh|mjs)$/.test(p));
  const packages = [...changed].filter(p => p.startsWith('packages/'));
  const testFile = /[._-](test|spec)\.[cm]?[jt]sx?$|\/(?:test_[^/]+|[^/]+_test)\.py$/;
  const stem = p => p.replace(/\.[cm]?[jt]sx?$/, '');
  const tracked = packages.length || relevant.length || launchd.length
    ? git('ls-files', '-z', '--', 'packages', 'scripts', ...((all || launchd.length) ? ['launchd'] : [])).split('\0') : [];
  // Installers share a transaction with relocation. Include their sibling
  // tests and consumers of any shell entrypoint, using full paths so a bare
  // "install.sh" from a different project doesn't match.
  const launchdChecks = new Set();
  if (all || launchd.length) {
    const inputs = [...launchd, ...tracked.filter(p => /^launchd\/[^/]+\.sh$/.test(p))];
    for (const p of tracked) {
      if ((!testFile.test(p) && !p.endsWith('.bats')) || !existsSync(p)) continue;
      if (p.startsWith('launchd/') || (p.startsWith('scripts/tests/') && inputs.some(file => text(p).includes(file)))) launchdChecks.add(p);
    }
  }
  const workspaces = new Map();
  for (const path of tracked.filter(p => /^packages\/[^/]+\/package\.json$/.test(p))) {
    if (!packages.length || !existsSync(path)) continue;
    const manifest = JSON.parse(text(path));
    if (manifest.name) workspaces.set(manifest.name, { dir: dirname(path), manifest });
  }
  function exportPaths(value) {
    if (typeof value === 'string') return [value];
    return Object.values(value || {}).flatMap(exportPaths);
  }
  function targets({ dir, manifest }, key) {
    const map = manifest.exports;
    let entry = map?.[key], capture;
    if (key === '.' && !Object.keys(map || {}).some(k => k.startsWith('.'))) {
      entry = map ?? manifest.main ?? './index.js';
    } else if (entry === undefined && map) {
      const patterns = Object.keys(map).filter(k => k.includes('*'))
        .sort((a, b) => b.indexOf('*') - a.indexOf('*') || b.length - a.length);
      for (const pattern of patterns) {
        const [prefix, suffix] = pattern.split('*');
        if (!key.startsWith(prefix) || !key.endsWith(suffix)) continue;
        entry = map[pattern];
        capture = key.slice(prefix.length, key.length - suffix.length);
        break;
      }
    }
    return exportPaths(entry).map(p => join(dir, capture === undefined ? p : p.replaceAll('*', () => capture)));
  }
  const imports = source => [...source.matchAll(/\b(?:from\s*|import\s*(?:\(\s*)?|require\s*\(\s*)['"]([^'"]+)['"]/g)]
    .map(m => m[1]);
  const pointsTo = (target, file) => stem(target) === stem(file) || stem(target) + '/index' === stem(file);
  function workspaceMatch(test, file) {
    for (const spec of imports(text(test))) {
      const name = spec.split('/').slice(0, spec.startsWith('@') ? 2 : 1).join('/');
      const pkg = workspaces.get(name);
      if (!pkg || !file.startsWith(pkg.dir + '/')) continue;
      const paths = targets(pkg, '.' + spec.slice(name.length));
      // Unknown exports can still consume the changed module. Keep the test.
      if (!paths.some(existsSync)) return true;
      for (const path of paths) {
        if (pointsTo(path, file)) return true;
        if (spec !== name || !existsSync(path)) continue;
        for (const ref of imports(text(path))) {
          if (ref.startsWith('.') && pointsTo(join(dirname(path), ref), file)) return true;
          if (ref.startsWith(name + '/') && targets(pkg, '.' + ref.slice(name.length)).some(p => pointsTo(p, file))) return true;
        }
      }
    }
    return false;
  }
  const owns = (test, file) => {
    if (workspaceMatch(test, file)) return true;
    // Relative paths can reach sibling packages, including paths built at runtime.
    for (const [, spec] of text(test).matchAll(/['"](\.\.?\/[^'"\n]+)['"]/g)) {
      if (pointsTo(join(dirname(test), spec), file)) return true;
    }
    if (test.split('/')[1] !== file.split('/')[1]) return false;
    if (test.endsWith('.py')) {
      if (text(test).includes(basename(file))) return true;
      if (!file.endsWith('.py')) return false;
      const module = basename(file, '.py');
      const name = basename(test, '.py');
      // Keep whole module names in dotted imports, aliases and multiline lists.
      return name === 'test_' + module || name === module + '_test' ||
        text(test).split(/[^\p{ID_Continue}]+/u).includes(module);
    }
    if (stem(test).replace(/[._-](test|spec)$/, '').replace('/__tests__/', '/') === stem(file)) return true;
    return text(test).includes(file);
  };
  // Keep existing workflow commands. Discover additional tests from tracked files only.
  const known = new Set(inventory.map(s => s.path));
  const candidates = tracked.filter(p => !p.startsWith('launchd/') && testFile.test(p) && !known.has(p) && existsSync(p));
  const extra = new Set(candidates.filter(p => changed.has(p)));
  const unmatched = file => console.error('prepush-touched: WARNING no local test found for ' + file + '; GitHub runs the full suite');
  for (const file of packages) {
    const matches = candidates.filter(test => test.startsWith('packages/') && owns(test, file));
    if (!matches.length && !testFile.test(file)) unmatched(file);
    for (const test of matches) extra.add(test);
  }
  const cap = 10;
  const named = candidates.filter(p => !extra.has(p) && !launchdChecks.has(p) && relevant.some(file => text(p).includes(file)));
  if (named.length) console.error('prepush-touched: additional script references (cap ' + cap + '): ' +
    Math.min(cap, named.length) + ' of ' + named.length + ' selected locally');
  for (const path of named.slice(0, cap)) extra.add(path);
  const extraCommand = path => {
    if (path.endsWith('.py')) return [python, '-m', 'pytest', path, '-q'];
    const bun = path.startsWith('packages/') || /\bfrom\s*(['"])bun:test\1/.test(text(path));
    return bun ? ['bun', 'test', '--no-env-file', './' + path] : ['node', '--test', path];
  };
  // Keep launchd additions out of the script reference cap and fallback decision.
  const local = [...launchdChecks].filter(p => !known.has(p) && testFile.test(p));
  for (const path of new Set([...extra, ...local])) suite(extraCommand(path));
  const quote = arg => /^[\w./-]+$/.test(arg) ? arg : "'" + arg.replaceAll("'", "'\\''") + "'";
  for (const path of named.slice(cap)) {
    console.error('prepush-touched: unmeasured (reference cap), run locally: ' + extraCommand(path).map(quote).join(' '));
  }
  // Follow local consumers too: a helper's direct test must not hide regressions
  // in suites exercising its callers. Unknown mappings still fall back below.
  const callers = scripts.filter(p => !p.startsWith('scripts/tests/') && /\.(mjs|ts|py|sh|zsh)$/.test(p));
  for (let index = 0; index < relevant.length; index++) {
    for (const caller of callers) {
      if (!relevant.includes(caller) && references(caller, relevant[index])) relevant.push(caller);
    }
  }
  const touchedSkills = skills.map(s => `skills/golem-powers/${s}/`);
  const affected = path => launchdChecks.has(path) || [...relevant, ...touchedSkills].some(p => references(path, p));
  let selected = inventory.filter(s => affected(s.path));
  let selectedBats = bats.filter(affected);
  const directPaths = [...changed, ...touchedSkills, ...launchdChecks];
  if ([...changed].filter(p => p.startsWith('scripts/') || p.startsWith('.githooks/')).some(p => ![...known, ...bats, ...extra].some(s => references(s, p)))) {
    console.error('prepush-touched: unclear script mapping; running CI Script suite and registered Bats');
    selected = inventory;
    selectedBats = bats;
  }
  // Skill-wide checks read their inputs dynamically, so text references miss them.
  function directCheck(name) {
    const check = inventory.find(s => s.path === join('scripts/tests', name));
    if (!check) throw new Error('CI skill check missing: ' + name);
    suite(check.command);
    selected = selected.filter(s => s !== check);
  }
  if ([...changed].some(p => /^skills\/golem-powers\/.*\.(?:md|markdown|sh|bash|zsh)$/i.test(p))) {
    directCheck('check-quoted-heredocs.test.mjs');
    const { rows } = JSON.parse(readFileSync(join('scripts/ratchet', 'rows.json'), 'utf8'));
    if (rows.some(row => row.id.startsWith('size-skill-') &&
        changed.has(row.command.split(' --bytes ')[1]))) {
      directCheck('ratchet-debt.test.mjs');
    }
  }
  if (listOnly) {
    console.log(JSON.stringify({ suites: [...listedSuites, ...selected.map(({ command, path, patternSelected = false }) => ({
      command: command[0] === 'python' ? [python, ...command.slice(1)] : command, path, patternSelected,
    }))], bats: [...skillBats, ...selectedBats] }));
    return;
  }
  const seen = new Set();
  for (const { command, path, patternSelected } of selected) {
    if (checkRows && path === rowTest) continue;
    if (seen.has(JSON.stringify(command))) continue;
    seen.add(JSON.stringify(command));
    suite(command[0] === 'python' ? [python, ...command.slice(1)] : command, patternSelected, directPaths.some(p => references(command.find(t => /^(scripts|skills)\//.test(t)) || '', p)));
  }
  const batsCount = skillBats.length + selectedBats.length;
  if (batsCount && !available('bats')) {
    console.error(`prepush-touched: bats not installed here; ${batsCount} bats suites will run in CI`);
  } else {
    for (const path of skillBats) suite(['bats', '--tap', path]);
    for (const path of selectedBats) suite(['node', 'scripts/ci/run-bats-suites.mjs', '--run', basename(path)], false, directPaths.some(p => references(path, p)));
  }
  executeSuites();
  if (!listedSuites.length && !packages.length) console.error('prepush-touched: no relevant suites; available cheap gates finished');
}
try { await main(); } catch (error) { console.error(`prepush-touched: FAIL ${error.message}`); process.exitCode = error.exitCode || 1; }
