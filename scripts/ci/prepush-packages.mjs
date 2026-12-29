#!/usr/bin/env node
// Before any queue wait: a guarded push from a checkout with NO installed packages stops here, because
// the ratchet rows would fail much later without naming the cause. Anything partial only warns.
// Reads files only; never installs. When it cannot decide, the later gates decide as before.
import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const FIX = 'run: bun install --frozen-lockfile';
// Like Node, look in every parent: a worktree inside an installed checkout uses that install.
function installed(name, dir = root) {
  if (existsSync(join(dir, 'node_modules', name, 'package.json'))) return true;
  return dirname(dir) !== dir && installed(name, dirname(dir));
}
function git(...args) {
  const r = spawnSync('git', args, { cwd: root, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
  if (r.status !== 0) throw new Error(`git ${args[0]} failed`);
  return r.stdout.trim();
}

function check() {
  const { dependencies, devDependencies } = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'));
  const wanted = Object.keys({ ...dependencies, ...devDependencies });
  const missing = wanted.filter(name => !installed(name));
  if (!missing.length) return;
  const names = missing.slice(0, 4).join(', ') + (missing.length > 4 ? ', …' : '');
  let code = false;
  for (const line of (process.env.GOLEMS_PREPUSH_UPDATES ?? '').trim().split('\n').filter(Boolean)) {
    const [, head, , remote] = line.trim().split(/\s+/);
    if (/^0+$/.test(head)) continue;
    // A dirty tree or another head gets its own scratch checkout, which pre-push.mjs installs itself.
    if (missing.length === wanted.length && git('rev-parse', 'HEAD') === head && !git('status', '--porcelain') &&
        spawnSync('bash', ['scripts/ratchet/guarded-paths.sh', 'origin/master', head], { cwd: root }).status === 0) {
      console.error(`packages: STOP this push runs ratchet rows that need packages, and none are installed (${names}); installing the packages bun.lock pins, in the root folder of this checkout, is allowed, also where installs on the Mac are not; ${FIX}`);
      process.exitCode = 1;
      return;
    }
    const base = /^0+$/.test(remote) ? git('merge-base', 'origin/master', head) : remote;
    code ||= git('diff', '--name-only', '--no-renames', '-z', `${base}..${head}`)
      .split('\0').some(file => /^(packages|scripts|skills|\.githooks)\//.test(file));
  }
  if (!code) return;
  console.error(missing.length === wanted.length
    ? `packages: none installed here, so the touched suites will run on GitHub only; to run them here, ${FIX}`
    : `packages: WARNING not installed here: ${names}; if a suite fails for that, ${FIX}`);
}

try { check(); } catch (error) { console.error(`packages: not checked (${error.message}); the later gates decide`); }
