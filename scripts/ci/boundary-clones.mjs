#!/usr/bin/env node
// A managed hooks directory chains every existing hook; original files stay untouched.
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { accessSync, constants, existsSync, lstatSync, readFileSync, writeFileSync, mkdirSync, readdirSync, statSync, chmodSync, realpathSync } from 'node:fs';
import { resolve, dirname, join, isAbsolute } from 'node:path';
import { homedir } from 'node:os';
import { fileURLToPath } from 'node:url';
const quote = s => "'" + s.replaceAll("'", "'\\''") + "'";
const source = dirname(fileURLToPath(import.meta.url));
const boundaryOnly = '--golems-boundary-only';
const huskyPrePush = '#!/bin/sh\n'
  + 'common=$(command -p git rev-parse --path-format=absolute --git-common-dir) || exit 1\n'
  + 'exec "$common/golems-boundary-hooks/pre-push" "$@" ' + boundaryOnly + '\n';
const huskyLauncher = '#!/usr/bin/env sh\n. "$(dirname "$0")/h"';
// Unmodified Husky v9.1.3 through v9.1.7 dispatcher (typicode/husky, file `husky`).
const huskyLoaderHash = '70200b200ca709b0622784f93839a5b2872333a917a09afddefd7dc2d8cdc680';

function git(repo, ...args) {
  const r = spawnSync('git', ['-C', repo, ...args], { encoding: 'utf8' });
  if (r.status !== 0) throw new Error('clone Git evidence unavailable');
  return r.stdout.trim();
}
function configuredHooks(repo, error) {
  const r = spawnSync('git', ['-C', repo, 'config', '--null', '--get', 'core.hooksPath'], { encoding: 'utf8' });
  if (![0, 1].includes(r.status)) throw new Error(error);
  return r.status === 0 ? r.stdout.slice(0, -1) : null;
}
function exactScript(file, expected) {
  const stat = lstatSync(file);
  if (!stat.isFile() || stat.size !== expected.length) return false;
  accessSync(file, constants.X_OK);
  return readFileSync(file, 'utf8') === expected;
}
function hasHuskyChain(repo, worktree, configured) {
  if (!configured) return false;
  const path = configured.replace(/^\.\//, '').replace(/\/$/, '');
  const v9 = path === '.husky/_' || path.endsWith('/.husky/_');
  const relative = v9 ? '.husky/_' : '.husky';
  try {
    let active;
    if (path === relative) active = join(worktree, path);
    else if (isAbsolute(configured) && [repo, worktree, realpathSync.native(repo)].some(root => path === join(root, relative))) active = path;
    else return false;
    const husky = v9 ? dirname(active) : active;
    if (!lstatSync(husky).isDirectory() || !exactScript(join(husky, 'pre-push'), huskyPrePush)) return false;
    if (!v9) return true;

    if (!lstatSync(active).isDirectory() || !exactScript(join(active, 'pre-push'), huskyLauncher)) return false;
    const loader = join(active, 'h');
    const stat = lstatSync(loader);
    if (!stat.isFile() || stat.size !== 551 || createHash('sha256').update(readFileSync(loader)).digest('hex') !== huskyLoaderHash) return false;
    // Husky can skip the payload, source user code or shadow the tools it runs.
    const config = process.env.XDG_CONFIG_HOME || `${process.env.HOME ?? ''}/.config`;
    const init = `${isAbsolute(config) ? config : `${worktree}/${config}`}/husky/init.sh`;
    return process.env.HUSKY !== '0'
      && !existsSync(init)
      && !['sh', 'git', 'cat', 'gh'].some(name => existsSync(join(worktree, 'node_modules/.bin', name)));
  } catch {
    return false;
  }
}
function nodeStarts(node) {
  return spawnSync(node, ['--version'], { stdio: 'ignore' }).status === 0;
}
export function stableNodePath(node) {
  let resolved;
  try {
    resolved = realpathSync.native(node);
  } catch {
    return node;
  }
  const keg = /^(.*)\/Cellar\/(node(?:@\d+)?)\/[^/]+\/bin\/node$/.exec(resolved);
  if (!keg) return node;
  const [, prefix, formula] = keg;
  const optNode = join(prefix || '/', 'opt', formula, 'bin', 'node');
  return nodeStarts(optNode) ? optNode : node;
}
export function syncClones({ root = join(homedir(), 'Gits'), apply = false, node = process.execPath, report = console.log } = {}) {
  const pinnedNode = stableNodePath(node);
  const executable = quote(pinnedNode);
  const preflight = hook => `${executable} --version >/dev/null 2>&1 || { echo '${hook}: REFUSED: Node missing or does not start' >&2; exit 1; }\n`;
  let nodeReady;
  const version = createHash('sha256');
  for (const file of ['boundary-prepush.mjs', 'identity-precommit.mjs', 'boundary-clones.mjs', '../publish-boundary-policy.yaml', '../../.publish-boundary-allow']) version.update(readFileSync(join(source, file)));
  const digest = version.digest('hex');
  const targets = new Set();
  let drift = 0;
  const hooks = ['applypatch-msg', 'pre-applypatch', 'post-applypatch', 'pre-commit', 'pre-merge-commit', 'prepare-commit-msg', 'commit-msg', 'post-commit', 'pre-rebase', 'post-checkout', 'post-merge', 'pre-push', 'pre-receive', 'update', 'post-receive', 'post-update', 'push-to-checkout', 'pre-auto-gc', 'post-rewrite', 'sendemail-validate', 'reference-transaction'];
  for (const entry of existsSync(root) ? readdirSync(root) : []) {
    const repo = join(root, entry);
    if (!statSync(repo).isDirectory() || !existsSync(join(repo, '.git'))) continue;
    const common = realpathSync.native(resolve(repo, git(repo, 'rev-parse', '--git-common-dir')));
    if (targets.has(common)) continue;
    targets.add(common);
    const managed = join(common, 'golems-boundary-hooks');
    const record = join(common, 'golems-boundary-hooks.json');
    const current = configuredHooks(repo, 'cannot read hooks config');
    // Alias spellings must not become custody pointing back to these wrappers.
    const isManaged = p => p === managed || (typeof p === 'string' && isAbsolute(p) && existsSync(p) && existsSync(managed) && realpathSync.native(p) === managed);
    const original = existsSync(record) ? JSON.parse(readFileSync(record, 'utf8')).original : current;
    if (isManaged(current) && !existsSync(record)) throw new Error('managed hooks have no custody record');
    if (isManaged(original) || (original !== null && typeof original !== 'string')) throw new Error('invalid original hooks path');
    // Absolute original paths stay absolute; relative ones remain relative to
    // Git's hook cwd, so each worktree retains its own repository hooks.
    const previous = original ?? join(common, 'hooks');
    let huskyChain = current !== managed && hasHuskyChain(repo, repo, current);
    // Worktree-specific overrides must never silently bypass the common hook.
    for (const line of git(repo, 'worktree', 'list', '--porcelain', '-z').split('\0')) {
      if (!line.startsWith('worktree ')) continue;
      const wt = line.slice(9);
      // Missing registered worktrees cannot serve pushes. Keep their metadata
      // untouched; the common hook config also covers them when restored.
      if (!existsSync(wt)) continue;
      // Resolve repository metadata without reading config: config errors on a
      // valid checkout must still fail below, never masquerade as a broken one.
      const probe = spawnSync('git', ['rev-parse', '--resolve-git-dir', join(wt, '.git')], { encoding: 'utf8' });
      if (probe.error || probe.signal) throw new Error('cannot probe worktree repository');
      if (probe.status !== 0) {
        report(`boundary-prepush warning: unusable worktree=${wt}`);
        continue;
      }
      const effective = configuredHooks(wt, 'cannot read worktree hooks config');
      if (effective !== null && effective !== current && effective !== managed) throw new Error('worktree-specific hooks override requires explicit reconciliation');
      if (effective !== managed) huskyChain &&= effective === current && hasHuskyChain(repo, wt, effective);
    }
    let bad = current !== managed && !huskyChain;
    for (const name of hooks) {
      const prior = join(previous, name);
      const prefix = `#!/bin/sh\n# golems-boundary-managed-v1\n# source-sha256=${digest}\nset -eu\n`;
      const chain = `if [ -x ${quote(prior)} ]; then exec ${quote(prior)} "$@"; fi\n`;
      // A Husky caller may itself be the recorded previous hook. Only omit
      // that downstream chain after the boundary has run successfully.
      const wrapper = name === 'pre-push' ? prefix + preflight('boundary-prepush') + `updates=$(cat)\nprintf '%s\\n' "$updates" | ${executable} ${quote(join(source, 'boundary-prepush.mjs'))} "$@" || exit $?\nif [ "\${3-}" = ${quote(boundaryOnly)} ]; then exit 0; fi\nif [ -x ${quote(prior)} ]; then printf '%s\\n' "$updates" | ${quote(prior)} "$@"; fi\n` : name === 'pre-commit' ? prefix + preflight('identity-precommit') + `${executable} ${quote(join(source, 'identity-precommit.mjs'))} "$@" || exit $?\n` + chain : prefix + chain;
      const target = join(managed, name);
      const ok = existsSync(target) && readFileSync(target, 'utf8') === wrapper && (statSync(target).mode & 0o111) !== 0;
      bad ||= !ok;
      if (apply && !ok) { mkdirSync(managed, { recursive: true }); writeFileSync(target, wrapper, { mode: 0o755 }); chmodSync(target, 0o755); }
    }
    // Identical wrapper text can still pin an executable that stopped starting.
    if (!apply && !bad) {
      nodeReady ??= nodeStarts(pinnedNode);
      bad = !nodeReady;
    }
    if (apply) {
      writeFileSync(record, JSON.stringify({ original }) + '\n', { mode: 0o600 });
      if (!huskyChain) git(repo, 'config', '--local', 'core.hooksPath', managed);
    }
    if (bad) drift++;
    const status = bad ? (apply ? 'repaired' : 'drift') : (huskyChain ? 'ok husky-chain' : 'ok');
    report(`boundary-prepush clone=${repo} ${status}`);
  }
  // Verify the final state after all writes, including shared config changes.
  if (apply) drift = syncClones({ root, node, report(line) {
    if (line.startsWith('boundary-prepush clone=') && line.endsWith(' drift')) report(line);
  } });
  report(`boundary-prepush-drift=${drift} clones=${targets.size}`);
  return drift;
}
if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const args = process.argv.slice(2);
    if (args.some(a => a !== '--apply' && a !== '--status')) throw new Error('usage: boundary-clones.mjs [--apply|--status]');
    process.exitCode = syncClones({ apply: args.includes('--apply') }) ? 1 : 0;
  } catch (e) { console.error(`boundary-prepush: REFUSED: ${e.message}`); process.exitCode = 1; }
}
