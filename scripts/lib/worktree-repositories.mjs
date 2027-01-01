import { execFileSync } from 'node:child_process';
import { realpathSync, existsSync, lstatSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

// Discover primary checkouts even when only a linked checkout is under a root.
export function repositories(roots, depth = 2, unavailable = (_candidate, error) => { throw error; }) {
  const found = new Set();
  function visit(candidate, remaining) {
    let children;
    try {
      if (!existsSync(candidate) || lstatSync(candidate).isSymbolicLink()) return;
      if (existsSync(join(candidate, '.git'))) {
        const common = execFileSync('git', ['-C', candidate, 'rev-parse', '--path-format=absolute',
          '--git-common-dir'], { encoding: 'utf8', timeout: 60000,
          stdio: ['ignore', 'pipe', 'pipe'] }).replace(/\n$/, '');
        found.add(resolve(common, '..'));
        return;
      }
      if (remaining) children = readdirSync(candidate, { withFileTypes: true });
    } catch (error) {
      unavailable(candidate, error);
      return;
    }
    for (const entry of children ?? []) {
      if (entry.isDirectory()) visit(join(candidate, entry.name), remaining - 1);
    }
  }
  for (const root of roots) visit(root, depth);
  return [...found].sort();
}
function isMain() {
  if (!process.argv[1]) return false;
  try { return realpathSync(process.argv[1]) === fileURLToPath(import.meta.url); }
  catch { return false; }
}

if (isMain()) {
  const blocked = [];
  for (const repo of repositories(process.argv.slice(2), 3, candidate => blocked.push(candidate))) {
    console.log('repo\t' + repo);
  }
  for (const candidate of blocked) console.log('unknown\t' + candidate);
}
