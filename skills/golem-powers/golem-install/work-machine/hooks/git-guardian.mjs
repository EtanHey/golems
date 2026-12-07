// Fail closed on malformed hook input: a destructive operation warrants a
// valid command payload. Inspect common command forms and cached Git metadata
// locally. This policy never executes command text or contacts a Git remote.
import { readFileSync, realpathSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { posix, win32 } from 'node:path';

const fallbackBranches = new Set(['main', 'master']);
const invalid = 'Blocked: the Git guard could not inspect this shell input.';
const primary = 'Blocked: pushing to the default branch requires a human.';
const deletion = 'Blocked: recursive deletion would reach the repository root or home directory.';

function pathApi(cwd) {
  return /^[a-z]:[\\/]|^\\\\/i.test(cwd) ? win32 : posix;
}

function realPath(path) {
  try { return realpathSync(path); } catch { return path; }
}

function read(path) {
  try { return readFileSync(path, 'utf8').trim(); } catch (error) {
    if (error.code === 'ENOENT' || error.code === 'ENOTDIR') return '';
    throw error;
  }
}

function repository(cwd, paths) {
  let root = realPath(cwd);
  while (true) {
    const entry = paths.join(root, '.git');
    try {
      const stats = statSync(entry);
      if (stats.isDirectory()) return { root, dir: entry, common: entry };
      const pointer = read(entry).match(/^gitdir: (.+)$/)?.[1];
      if (pointer) {
        const dir = paths.resolve(root, pointer);
        const common = paths.resolve(dir, read(paths.join(dir, 'commondir')) || '.');
        return { root, dir, common };
      }
    } catch (error) {
      if (error.code !== 'ENOENT' && error.code !== 'ENOTDIR') throw error;
    }
    const parent = paths.dirname(root);
    if (parent === root) return;
    root = parent;
  }
}

function pushReason(args, options, repo, paths, namedRemote) {
  if (options.some((arg) => /^--(?:force(?:-with-lease|-if-includes)?(?:=|$)|mirror$)/.test(arg) ||
    (/^-[^-]/.test(arg) && arg.includes('f')))) return 'Blocked: force pushing rewrites remote history.';
  if (options.some((arg) => ['--all', '--branches'].includes(arg))) return primary;
  const remote = namedRemote || args[0] || 'origin';
  const refspecs = namedRemote ? args : args.slice(1);
  const current = repo && read(paths.join(repo.dir, 'HEAD')).match(/^ref: refs\/heads\/(.+)$/)?.[1];
  const cached = repo && /^[\w.-]+$/.test(remote) && !/^\.{1,2}$/.test(remote)
    ? read(paths.join(repo.common, 'refs', 'remotes', remote, 'HEAD')).match(/^ref: refs\/remotes\/[^/]+\/(.+)$/)?.[1]
    : undefined;
  const isDefault = (name) => cached ? name === cached : fallbackBranches.has(name);
  if (!refspecs.length) {
    if (!current) return 'Blocked: use an explicit feature branch refspec for this push.';
    const config = read(paths.join(repo.common, 'config'));
    if (/^\s*(?:push|pushdefault|pushremote|include|includeif)\s*[= "]/im.test(config) ||
      /^\s*\[(?:include|includeif)\b/im.test(config) ||
      /^\s*default\s*=\s*(?:upstream|matching|tracking)\b/im.test(config)) {
      return 'Blocked: Git push configuration requires an explicit feature branch refspec.';
    }
    if (isDefault(current)) return primary;
    return;
  }
  if (refspecs[0] === 'tag') return;
  for (const refspec of refspecs) {
    if (refspec.startsWith('+')) return 'Blocked: a forced refspec rewrites remote history.';
    const destination = refspec.includes(':') ? refspec.split(':').at(-1) : refspec;
    if (!destination || destination.includes('*')) return primary;
    if (destination === 'HEAD' && (!current || isDefault(current))) return primary;
    if (isDefault(destination.replace(/^refs\/heads\//, ''))) return primary;
  }
}

function gitReason(args, cwd, paths) {
  let i = 0;
  while (args[i]?.startsWith('-')) {
    const flag = args[i++];
    if (flag === '-C') cwd = paths.resolve(cwd, args[i++] ?? '.');
    else if (['-c', '--git-dir', '--work-tree', '--namespace', '--config-env'].includes(flag)) i++;
  }
  const operation = args[i++];
  const positionals = [];
  const options = [];
  let namedRemote;
  for (; i < args.length; i++) {
    const arg = args[i];
    if (arg === '--') {
      positionals.push(...args.slice(i + 1));
      break;
    }
    if (!arg.startsWith('-')) {
      positionals.push(arg);
      continue;
    }
    options.push(arg);
    if (operation === 'commit' && /^-(?:[anqsvS]*)(?:m|F|C|c)$/.test(arg)) i++;
    if (operation === 'commit' && ['--message', '--file', '--reuse-message', '--reedit-message'].includes(arg)) i++;
    if (operation === 'push') {
      if (arg === '--repo') namedRemote = args[++i];
      else if (arg.startsWith('--repo=')) namedRemote = arg.slice('--repo='.length);
      else if (['-o', '--push-option', '--receive-pack', '--exec'].includes(arg)) i++;
    }
  }
  if (options.includes('--no-verify') || (operation === 'commit' && options.some((arg) => /^-[aqsvS]*n/.test(arg)))) {
    return 'Blocked: Git verification hooks must run.';
  }
  if (operation === 'reset' && options.includes('--hard')) return 'Blocked: a hard reset can discard working changes.';
  if (operation === 'clean' && !options.some((x) => x === '--dry-run' || /^-[^-]*n/.test(x)) &&
      options.some((x) => x === '--force' || /^-[^-]*f/.test(x))) return 'Blocked: forced Git clean can delete untracked work.';
  if (operation === 'branch' && options.some((x) => /^-[^-]*D/.test(x))) return 'Blocked: forced branch deletion can discard work.';
  if (operation === 'push') return pushReason(positionals, options, repository(cwd, paths), paths, namedRemote);
}

function deleting(name, args) {
  const flags = args.map((arg) => arg.toLowerCase());
  if (['remove-item', 'ri', 'rm', 'rmdir', 'del', 'erase', 'rd'].includes(name) &&
      flags.includes('-recurse') && flags.includes('-force')) return 'powershell';
  if (['rd', 'rmdir', 'del', 'erase'].includes(name) && flags.includes('/s')) return 'cmd';
  if (name !== 'rm') return;
  const options = args.slice(0, args.includes('--') ? args.indexOf('--') : args.length);
  const recursive = options.some((x) => x === '--recursive' || /^-[^-]*[rR]/.test(x));
  const force = options.some((x) => x === '--force' || /^-[^-]*f/.test(x));
  if (recursive && force) return 'posix';
}

function reachesRoot(word, cwd, root, paths, style) {
  if (style === 'cmd' && /^\/[a-z]+$/i.test(word)) return false;
  if (style === 'powershell') word = word.replace(/^-(?:literalpath|path):/i, '');
  if (word.startsWith('-')) return false;
  const home = homedir();
  if (/^(?:~|\$HOME|\$\{HOME\}|\$env:(?:USERPROFILE|HOME)|%USERPROFILE%)(?:[\\/](?:\.\.?[\\/]*|\*)?)?$/i.test(word)) return true;
  word = word.replace(/^(?:~|\$HOME|\$\{HOME\}|\$env:(?:USERPROFILE|HOME)|%USERPROFILE%)(?=[/\\])/i, home);
  word = word.replace(/[/\\]\*+$/, '');
  if (/\$|%[^%]+%|[*?]/.test(word)) return true;
  const target = realPath(paths.resolve(cwd, word));
  return [root, ...(paths.isAbsolute(home) ? [home] : [])].some((anchor) => {
    const relative = paths.relative(target, anchor);
    return !relative || (relative !== '..' && !relative.startsWith(`..${paths.sep}`) && !paths.isAbsolute(relative));
  });
}

function inspect(command, cwd, root, paths, depth = 0) {
  if (depth > 12) return invalid;
  // The tokenizer keeps quoted words together and treats separators inside
  // them as data. Backslashes in Windows paths remain path separators.
  const words = command.match(/#[^\n]*|(?:'[^']*'|"(?:\\["\\]|[^"])*"|\\[ ;&|]|[^\s;&|()'"])+|&&|\|\||[;&|()\n]/g) ?? [];
  let commandWords = [];
  for (const word of [...words, ';']) {
    if (!/^(?:&&|\|\||[;&|()\n])$/.test(word)) {
      commandWords.push(word);
      continue;
    }
    if (!commandWords.length) continue;
    const argv = commandWords.map((part) => part.replace(/'([^']*)'|"((?:\\["\\]|[^"])*)"/g,
      (_, single, double) => single ?? double));
    commandWords = [];
    while (/^(?:sudo|command|exec|then|do|[\w]+=[^ ]*)$/.test(argv[0] ?? '')) argv.shift();
    if (argv[0] === 'env') {
      argv.shift();
      if (argv[0] === '-S' || argv[0] === '--split-string') {
        const denial = inspect(argv[1] ?? '', cwd, root, paths, depth + 1);
        if (denial) return denial;
        continue;
      }
      while (/^(?:-i|--ignore-environment|[\w]+=[^ ]*)$/.test(argv[0] ?? '')) argv.shift();
    }
    const name = (argv.shift() ?? '').split(/[\\/]/).at(-1).toLowerCase().replace(/\.exe$/, '');
    if (name.startsWith('#')) continue;
    if (['cd', 'chdir', 'set-location', 'pushd'].includes(name) && argv.length) {
      cwd = paths.resolve(cwd, argv[0] === '/d' ? argv[1] ?? '.' : argv[0]);
      continue;
    }
    if (name === 'git') {
      const denial = gitReason(argv, cwd, paths);
      if (denial) return denial;
    }
    const style = deleting(name, argv);
    if (style && argv.some((arg) => (style === 'powershell' ? arg.split(',') : [arg])
      .some((target) => reachesRoot(target, cwd, root, paths, style)))) return deletion;
    const flags = name === 'cmd' ? /^\/(?:c|k)$/i : /^(?:-[clar]*c|-command)$/i;
    if (/^(?:cmd|bash|sh|zsh|pwsh|powershell)$/.test(name)) {
      const index = argv.findIndex((arg) => flags.test(arg));
      if (index >= 0 && argv[index + 1]) {
        const nested = /^(?:cmd|pwsh|powershell)$/.test(name) && argv.length > index + 2
          ? argv.slice(index + 1).map((arg) => arg.includes(' ') ? `"${arg}"` : arg).join(' ')
          : argv[index + 1];
        const denial = inspect(nested, cwd, root, paths, depth + 1);
        if (denial) return denial;
      }
    }
  }
}

let denial;
try {
  const payload = JSON.parse(readFileSync(0, 'utf8'));
  if (typeof payload?.tool_name !== 'string' || !payload.tool_name) denial = invalid;
  else if (['Bash', 'PowerShell'].includes(payload.tool_name)) {
    const { command, workdir } = payload.tool_input ?? {};
    const cwd = workdir ?? payload.cwd;
    if (typeof cwd !== 'string' || !cwd || typeof command !== 'string' ||
        command.length > 1024 * 1024 || command.includes('\0')) denial = invalid;
    else {
      const paths = pathApi(cwd);
      const root = repository(cwd, paths)?.root ?? realPath(cwd);
      denial = inspect(command, cwd, root, paths);
    }
  }
} catch {
  denial = invalid;
}
if (denial) {
  console.log(JSON.stringify({ hookSpecificOutput: {
    hookEventName: 'PreToolUse', permissionDecision: 'deny', permissionDecisionReason: denial,
  } }));
}
