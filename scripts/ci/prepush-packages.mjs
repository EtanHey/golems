#!/usr/bin/env node
// Says in seconds that a push (or a local ratchet run) needs packages this checkout does not have,
// before any queue wait. Reads files only: never installs, never uses the network.
//   --push         refs from GOLEMS_PREPUSH_UPDATES (.githooks/pre-push)
//   --missing <what>   stop when a root package is missing (scripts/ratchet/local-run.sh)
// It only adds a refusal. When it cannot decide, it exits 0 and the later gates decide as before.
import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const FIX = 'run: bun install --frozen-lockfile';
const json = path => JSON.parse(readFileSync(path, 'utf8'));

function lockPackages() {
  // bun.lock is JSON with trailing commas. An unreadable lockfile only turns the version check off.
  try { return JSON.parse(readFileSync(join(root, 'bun.lock'), 'utf8').replace(/,(\s*[}\]])/g, '$1')).packages ?? {}; }
  catch { return {}; }
}
// Like Node, look in every parent: a worktree inside an installed checkout uses that install.
function installed(name, from) {
  for (let dir = from; ; dir = dirname(dir)) {
    const path = join(dir, 'node_modules', name, 'package.json');
    if (existsSync(path)) return json(path);
    if (dirname(dir) === dir) return null;
  }
}
// Direct dependencies of one package folder ('' = root), following workspace links.
function problems(folder, lock, seen = new Set()) {
  if (seen.has(folder)) return [];
  seen.add(folder);
  const from = join(root, folder);
  if (!existsSync(join(from, 'package.json'))) return [];
  const manifest = json(join(from, 'package.json'));
  return Object.entries({ ...manifest.dependencies, ...manifest.devDependencies }).flatMap(([name, range]) => {
    const found = installed(name, from);
    if (!found) return [{ name, missing: true }];
    const entry = (lock[`${manifest.name}/${name}`] ?? lock[name])?.[0] ?? '';
    const locked = entry.slice(entry.lastIndexOf('@') + 1);
    if (range.startsWith('workspace:')) return problems(locked.replace(/^workspace:/, ''), lock, seen);
    return /^\d/.test(locked) && locked !== found.version ? [{ name, has: found.version, locked }] : [];
  });
}
function stop(what, found) {
  const names = list => [...new Set(list)].slice(0, 4).join(', ') + (new Set(list).size > 4 ? ', …' : '');
  const missing = found.filter(p => p.missing).map(p => p.name);
  const differs = found.filter(p => !p.missing).map(p => `${p.name} ${p.has}, lockfile ${p.locked}`);
  const why = [missing.length && `missing packages (${names(missing)})`,
    differs.length && `installed packages do not match bun.lock (${names(differs)})`].filter(Boolean).join('; ');
  console.error(`packages: STOP ${what} needs packages: ${why}; ${FIX}`);
  process.exit(1);
}
function run(command, args) {
  const r = spawnSync(command, args, { cwd: root, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
  return { status: r.status, out: (r.stdout ?? '').trim() };
}
function git(...args) {
  const r = run('git', args);
  if (r.status !== 0) throw new Error(`git ${args[0]} failed`);
  return r.out;
}

function push() {
  const lock = lockPackages();
  const rootProblems = problems('', lock);
  const yaml = installed('yaml', root);
  for (const line of (process.env.GOLEMS_PREPUSH_UPDATES ?? '').trim().split('\n').filter(Boolean)) {
    const [, head, , remote] = line.trim().split(/\s+/);
    if (!/^[0-9a-f]{40,64}$/.test(head ?? '') || /^0+$/.test(head)) continue;
    // Guarded: every CI ratchet row runs in this checkout. A dirty tree or another head gets its
    // own scratch checkout, which pre-push.mjs installs itself.
    if (rootProblems.length && run('bash', ['scripts/ratchet/guarded-paths.sh', 'origin/master', head]).status === 0 &&
        git('rev-parse', 'HEAD') === head && !git('status', '--porcelain')) stop('this push runs the ratchet rows and', rootProblems);
    const base = /^0+$/.test(remote) ? git('merge-base', 'origin/master', head) : remote;
    const changed = git('diff', '--name-only', '--no-renames', `${base}..${head}`).split('\n');
    if (!yaml) {
      // prepush-touched.mjs cannot select suites without yaml and leaves them to GitHub: not a refusal.
      if (changed.some(p => /^(packages|scripts|skills|\.githooks)\//.test(p)))
        console.error(`packages: missing here, so the touched suites will run on GitHub only; to run them here, ${FIX}`);
      continue;
    }
    if (!changed.some(p => p.startsWith('packages/'))) continue;
    const workspaces = git('ls-files', '--', 'packages/*/package.json').split('\n').filter(Boolean).map(dirname);
    if (!workspaces.some(dir => problems(dir, lock).length)) continue;
    // Something is off: ask the real selector which package suites this push runs.
    const listed = run(process.execPath, ['scripts/ci/prepush-touched.mjs', '--list', `${base}..${head}`]);
    if (listed.status !== 0) continue;
    const suites = JSON.parse(listed.out).suites.flatMap(s => s.command).filter(p => p.startsWith('./packages/'));
    const found = [...new Set(suites.map(p => p.split('/').slice(1, 3).join('/')))].flatMap(dir => problems(dir, lock));
    if (found.length) stop('this push runs package tests and', found);
  }
}

try {
  const [mode, what] = process.argv.slice(2);
  if (mode === '--push') push();
  else if (mode === '--missing' && what) {
    const missing = problems('', {}).filter(p => p.missing);
    if (missing.length) stop(what, missing);
  } else throw new Error('use --push or --missing <what>');
} catch (error) {
  console.error(`packages: not checked (${error.message}); the later gates decide`);
}
