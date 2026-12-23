#!/usr/bin/env node
// Install the guards alongside custom Git hooks or chain legacy hooks through our directory.
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync, mkdirSync, readdirSync, statSync, chmodSync, realpathSync } from 'node:fs';
import { resolve, dirname, join, isAbsolute } from 'node:path';
import { homedir } from 'node:os';
import { fileURLToPath } from 'node:url';
const quote = s => "'" + s.replaceAll("'", "'\\''") + "'";
const source = dirname(fileURLToPath(import.meta.url));
const configHooks = [['pre-push', 'golems-boundary'], ['pre-commit', 'golems-identity']];
// Repo-relative dependency closure shared by clone hashing and installer fixtures.
export const boundaryFiles = Object.freeze([
  'scripts/ci/boundary-clones.mjs', 'scripts/ci/boundary-prepush.mjs',
  'scripts/ci/actions-minutes-lint.mjs', 'scripts/ci/identity-precommit.mjs',
  'scripts/lib/vendor/actions-yaml.generated.mjs', 'scripts/lib/vendor/actions-yaml.generated.LICENSE',
  'scripts/publish-boundary-policy.yaml', '.publish-boundary-allow',
  'scripts/hooks/githooks-enrolled.txt',
]);

function git(repo, ...args) {
  const r = spawnSync('git', ['-C', repo, ...args], { encoding: 'utf8' });
  if (r.status !== 0) throw new Error('clone Git evidence unavailable');
  return r.stdout.trim();
}
function configValue(repo, key, options = [], error = 'cannot read hooks config', target = ['-C', repo]) {
  const r = spawnSync('git', [...target, 'config', '--null', ...options, '--get', key], { encoding: 'utf8' });
  if (![0, 1].includes(r.status)) throw new Error(error);
  return r.status === 0 ? r.stdout.slice(0, -1) : null;
}
// The repository's own hooks folder, for a clone that never set core.hooksPath to it.
// Only `.githooks` counts: husky hooks need husky's generated runner, not a raw chain.
const trackedHooksDir = '.githooks';
// The main worktree's effective hooks path. The common dir is the main worktree's own
// Git dir, so its config.worktree counts and a linked checkout's never does, whichever
// checkout the scan met first.
function mainHooksPath(common) {
  return configValue(common, 'core.hooksPath', [], 'cannot read hooks config', ['--git-dir', common]);
}
// Decided once per Git common dir from its own HEAD, which is the main worktree's
// checkout: linked worktree names, their order and their checkouts never decide.
function tracksPrePush(common) {
  const gitDir = (...args) => spawnSync('git', ['--git-dir', common, ...args], { encoding: 'utf8' });
  if (gitDir('rev-parse', '--verify', '--quiet', 'HEAD^{commit}').status !== 0) return false;
  const entry = gitDir('ls-tree', 'HEAD', '--', `${trackedHooksDir}/pre-push`);
  if (entry.status !== 0) throw new Error('clone Git evidence unavailable');
  return /^\d+ blob [0-9a-f]+\t/.test(entry.stdout);
}
// A repository opts in to automatic .githooks adoption by an `owner/repo` line here.
function enrolledRepos() {
  return new Set(readFileSync(join(source, '../hooks/githooks-enrolled.txt'), 'utf8').split('\n')
    .map(line => line.trim()).filter(line => line && !line.startsWith('#')));
}
// The raw origin URL from the clone's own config file: no includes, no insteadOf
// rewriting. Only github.com https and ssh spellings name a repository.
function originRepo(common) {
  const url = configValue(common, 'remote.origin.url', ['--file', join(common, 'config')], 'cannot read origin URL');
  const match = /^(?:https:\/\/github\.com\/|git@github\.com:|ssh:\/\/git@github\.com\/)([\w.-]+\/[\w.-]+?)(?:\.git)?\/?$/.exec(url ?? '');
  return match ? match[1] : null;
}
function supportsConfigHooks() {
  const r = spawnSync('git', ['--version'], { encoding: 'utf8' });
  const version = r.status === 0 && /^git version (\d+)\.(\d+)\./.exec(r.stdout);
  return version && (Number(version[1]) > 2 || (Number(version[1]) === 2 && Number(version[2]) >= 54));
}
function listedHooks(repo, event) {
  const r = spawnSync('git', ['-C', repo, 'hook', 'list', '--show-scope', '-z', event], {
    encoding: 'utf8', env: { ...process.env, LC_ALL: 'C' },
  });
  return r.status === 0 ? r.stdout.split('\0') : [];
}
function hasLocalHookValue(repo, key, value) {
  return configValue(repo, key, ['--show-scope']) === 'local\0' + value;
}
function listsManagedConfigHook(repo, managed, event, name) {
  return hasLocalHookValue(repo, `hook.${name}.command`, quote(join(managed, event)))
    && listedHooks(repo, event).includes(`local\t${name}`);
}
function hasConfigHook(repo, managed, event, name) {
  // Git 2.54 lists hooks even when a newer Git would honor an event disable.
  return hasLocalHookValue(repo, `hook.${event}.enabled`, 'true')
    && listsManagedConfigHook(repo, managed, event, name);
}
function hasLegacyHook(repo, event, name) {
  const hooks = listedHooks(repo, event);
  // Active config hooks print only their scope and name. Git adds a column
  // for disabled config hooks, which do not duplicate the filesystem hook.
  return hooks.includes('hook from hookdir') && !hooks.some(row => {
    const [, activeName] = row.split('\t');
    return activeName === name;
  });
}
function setLocalHookValue(repo, key, value) {
  git(repo, 'config', '--local', '--replace-all', key, value);
}
function installConfigHooks(repo, managed) {
  for (const [event, name] of configHooks) {
    const key = `hook.${name}`;
    setLocalHookValue(repo, `${key}.command`, quote(join(managed, event)));
    setLocalHookValue(repo, `${key}.event`, event);
    setLocalHookValue(repo, `${key}.enabled`, 'true');
    setLocalHookValue(repo, `hook.${event}.enabled`, 'true');
  }
}
function disableDuplicateConfigHooks(repo, managed) {
  for (const [event, name] of configHooks) {
    // Also recognize our registrations from before the event-level pin.
    if (listsManagedConfigHook(repo, managed, event, name)) setLocalHookValue(repo, `hook.${name}.enabled`, 'false');
  }
}
function makeWrapper(name, prefix, preflight, executable, prior, useConfig) {
  const chain = `if [ -x ${quote(prior)} ]; then exec ${quote(prior)} "$@"; fi\n`;
  if (name === 'pre-commit') {
    const identity = `${executable} ${quote(join(source, 'identity-precommit.mjs'))} "$@"`;
    return prefix + preflight('identity-precommit') + (useConfig ? `exec ${identity}\n` : `${identity} || exit $?\n` + chain);
  }
  if (name === 'pre-push') {
    const boundary = `${executable} ${quote(join(source, 'boundary-prepush.mjs'))} "$@"`;
    const start = prefix + preflight('boundary-prepush');
    if (useConfig) return start + `exec ${boundary}\n`;
    return start + `updates=$(cat)\nprintf '%s\\n' "$updates" | ${boundary} || exit $?\n`
      + `if [ -x ${quote(prior)} ]; then printf '%s\\n' "$updates" | ${quote(prior)} "$@"; fi\n`;
  }
  return prefix + chain;
}
function nodeStarts(node, requireVersion = false) {
  const probe = spawnSync(node, ['--version'], { encoding: 'utf8', timeout: 10_000 });
  return probe.status === 0 && (!requireVersion || /^v\d+\.\d+\.\d+(?:-[\w.-]+)?$/.test(probe.stdout.trim()));
}
// Read only the shell-quoted first word of the generated preflight. This is a
// candidate, never a command: both complete wrappers must match before probing.
function installedNode(managed, prefix) {
  const file = join(managed, 'pre-push');
  if (!existsSync(file)) return null;
  const text = readFileSync(file, 'utf8');
  if (!text.startsWith(prefix)) return null;
  const match = /^'((?:[^'\x00-\x1f\x7f]|'\\'')+)' --version /.exec(text.slice(prefix.length));
  if (!match) return null;
  const node = match[1].replaceAll("'\\''", "'");
  return /\/node(?:js|(?:-v?)?\d+(?:\.\d+)*)?$/.test(node) && resolve(node) === node ? node : null;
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
  return scanClones(root, apply, apply ? stableNodePath(node) : null, report);
}
function scanClones(root, apply, expectedNode, report) {
  const nodeReady = new Map();
  const version = createHash('sha256');
  for (const file of boundaryFiles) version.update(readFileSync(join(source, '../..', file)));
  const digest = version.digest('hex');
  const prefix = `#!/bin/sh\n# golems-boundary-managed-v1\n# source-sha256=${digest}\nset -eu\n`;
  const modernGit = supportsConfigHooks();
  const enrolled = enrolledRepos();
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
    // The baseline every linked checkout is checked against below, before any write.
    const current = mainHooksPath(common);
    // Alias spellings must not become custody pointing back to these wrappers.
    const isManaged = p => p === managed || (typeof p === 'string' && isAbsolute(p) && existsSync(p) && existsSync(managed) && realpathSync.native(p) === managed);
    const recorded = existsSync(record) ? JSON.parse(readFileSync(record, 'utf8')).original : current;
    if (isManaged(current) && !existsSync(record)) throw new Error('managed hooks have no custody record');
    if (isManaged(recorded) || (recorded !== null && typeof recorded !== 'string')) throw new Error('invalid original hooks path');
    // No hooks path was ever set, so Git's default folder would be chained. For an enrolled
    // repository a tracked .githooks/pre-push declares its hooks there: take custody of that.
    // A third-party core.hooksPath set after custody keeps its record untouched.
    const eligible = recorded === null && (current === null || isManaged(current))
      && enrolled.has(originRepo(common)) && tracksPrePush(common);
    // A default hook in use would stop running after adoption: keep it and say so instead.
    const defaults = eligible ? hooks.filter(name => {
      try { return statSync(join(common, 'hooks', name)).isFile(); } catch { return false; }
    }) : [];
    if (defaults.length) report(`boundary-prepush CONFLICT clone=${repo} tracked=${trackedHooksDir} default-hooks=${defaults.join(',')}: kept the default hooks`);
    const adopt = eligible && !defaults.length;
    const original = adopt ? trackedHooksDir : recorded;
    // Absolute original paths stay absolute; relative ones remain relative to
    // Git's hook cwd, so each worktree retains its own repository hooks.
    const previous = original ?? join(common, 'hooks');
    // Preserve an explicitly configured third-party path. An unset path can
    // still use Git's original hooks through the legacy managed directory.
    const useConfig = current !== null && !isManaged(current);
    const worktrees = new Set([repo]);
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
      const effective = configValue(wt, 'core.hooksPath', [], 'cannot read worktree hooks config');
      if (effective !== null && effective !== current && effective !== managed) throw new Error('worktree-specific hooks override requires explicit reconciliation');
      worktrees.add(wt);
    }
    if (useConfig && !modernGit) {
      report('boundary-prepush warning: custom hooks require Git 2.54 or newer');
      report(`boundary-prepush clone=${repo} drift`);
      drift++;
      continue;
    }
    const pinnedNode = apply ? expectedNode : installedNode(managed, prefix);
    const executable = quote(pinnedNode ?? '');
    const preflight = hook => `${executable} --version >/dev/null 2>&1 || { echo '${hook}: REFUSED: Node missing or does not start' >&2; exit 1; }\n`;
    let bad = !pinnedNode || (expectedNode !== null && pinnedNode !== expectedNode) || (!useConfig && current !== managed);
    for (const name of hooks) {
      const prior = join(previous, name);
      const wrapper = makeWrapper(name, prefix, preflight, executable, prior, useConfig);
      const target = join(managed, name);
      const ok = existsSync(target) && readFileSync(target).equals(Buffer.from(wrapper)) && (statSync(target).mode & 0o111) !== 0;
      bad ||= !ok;
      if (apply && !ok) { mkdirSync(managed, { recursive: true }); writeFileSync(target, wrapper, { mode: 0o755 }); chmodSync(target, 0o755); }
    }
    if (modernGit && !bad) {
      bad = [...worktrees].some(wt => configHooks.some(([event, name]) => useConfig
        ? !hasConfigHook(wt, managed, event, name)
        : !hasLegacyHook(wt, event, name)));
    }
    // Identical wrapper text can still pin an executable that stopped starting.
    if (!apply && !bad) {
      if (!nodeReady.has(pinnedNode)) nodeReady.set(pinnedNode, nodeStarts(pinnedNode, true));
      bad = !nodeReady.get(pinnedNode);
    }
    if (apply) {
      writeFileSync(record, JSON.stringify({ original }) + '\n', { mode: 0o600 });
      if (useConfig) installConfigHooks(repo, managed);
      else {
        git(repo, 'config', '--local', 'core.hooksPath', managed);
        if (modernGit) disableDuplicateConfigHooks(repo, managed);
      }
    }
    if (bad) drift++;
    const status = bad ? (apply ? 'repaired' : 'drift') : (useConfig ? 'ok config-hooks' : 'ok');
    // Status stays the last word; the custody note shows only until the record carries it.
    report(`boundary-prepush clone=${repo}${adopt ? ` custody=${trackedHooksDir}` : ''} ${status}`);
  }
  // Verify the final state after all writes, including shared config changes.
  if (apply) drift = scanClones(root, false, expectedNode, line => {
    if (line.startsWith('boundary-prepush clone=') && line.endsWith(' drift')) report(line);
  });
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
