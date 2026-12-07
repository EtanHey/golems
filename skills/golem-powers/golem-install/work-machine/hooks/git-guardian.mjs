// Fail closed on malformed hook input: a destructive operation warrants a
// valid command payload. Inspect common command forms and cached Git metadata
// locally. This policy never executes command text or contacts a Git remote.
import { readFileSync, realpathSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { posix, win32 } from 'node:path';

// BEGIN GENERATED GUARD CODE (node sync-guard-shared.mjs)
import { readSync, writeSync } from 'node:fs';
import { Worker, isMainThread, parentPort } from 'node:worker_threads';

const separator = /^[;&|()\n]$/;
const assignment = /^[A-Za-z_][A-Za-z0-9_]*=/;
const simplePrefixes = new Set(['then', 'do', 'busybox', 'toybox']);
const wrapperOptions = new Map([
  ['command', []],
  ['env', ['-u', '--unset', '-C', '--chdir', '-S', '--split-string']],
  ['exec', ['-a']],
  ['nohup', []],
  ['sudo', ['-u', '-g', '-C', '-D', '-h', '-p', '-U', '-r', '-t', '-T', '--user', '--group']],
  ['nice', ['-n', '--adjustment']],
  ['time', ['-f', '-o', '--format', '--output']],
  ['timeout', ['-s', '-k', '--signal', '--kill-after']],
  ['xargs', ['-I', '-n', '-P', '-L', '-s', '-d', '-E', '-J', '-R', '-a',
    '--max-args', '--max-procs', '--max-lines', '--max-chars', '--delimiter', '--arg-file']],
]);

function executable(word = '') {
  return word.split(/[\\/]/).at(-1).toLowerCase().replace(/\.exe$/, '');
}

function readHeredocDelimiter(command, index) {
  const stripTabs = command[index] === '-';
  if (stripTabs) index++;
  while (/[ \t]/.test(command[index] ?? '')) index++;

  let word = '';
  let quote = '';
  let quoted = false;
  let ansiQuote = false;
  while (index < command.length) {
    const ch = command[index];
    const next = command[index + 1];
    if (!quote && /[ \t\n;&|<>()]/.test(ch)) break;
    index++;
    if (quote && ch === quote) {
      quote = '';
      ansiQuote = false;
    } else if (!quote && ch === '$' && next === "'") {
      quote = next;
      quoted = true;
      ansiQuote = true;
      index++;
    } else if (!quote && (ch === "'" || ch === '"')) {
      quote = ch;
      quoted = true;
    } else if (ch === '\\' && ansiQuote) {
      throw new Error('Unsupported heredoc delimiter escape');
    } else if (ch === '\\' && (!quote || (quote === '"' && /[$`"\\\n]/.test(next ?? '')))) {
      if (next === undefined) throw new Error('Incomplete heredoc delimiter');
      index++;
      if (next !== '\n') {
        quoted = true;
        word += next;
      }
    } else if (!quote && ch === '$' && (next === '"' || next === '(')) {
      throw new Error('Unsupported heredoc delimiter');
    } else {
      word += ch;
    }
  }
  if (quote || (!word && !quoted)) throw new Error('Incomplete heredoc delimiter');
  return { index, word, quoted, stripTabs };
}

function skipHeredocBody(command, index, { word, quoted, stripTabs }) {
  let continued = '';
  while (index < command.length) {
    const start = index;
    const newline = command.indexOf('\n', start);
    const end = newline < 0 ? command.length : newline;
    const line = command.slice(start, end);
    index = end + Number(newline >= 0);
    if (!quoted && newline >= 0 && command[end - 1] === '\\') {
      let escapes = end;
      while (escapes > start && command[escapes - 1] === '\\') escapes--;
      if ((end - escapes) % 2) {
        continued += line.slice(0, -1);
        continue;
      }
    }
    const logicalLine = continued + line;
    if ((stripTabs ? logicalLine.replace(/^\t+/, '') : logicalLine) === word) return index;
    continued = '';
  }
  throw new Error('Unterminated heredoc body');
}

// Preserve Windows path separators. Keep raw words for the PowerShell
// environment check, and distinguish shell operators from quoted operands.
function* shellSegments(command, { redirects = false, powershell = false } = {}) {
  if (!powershell) command = command.replaceAll('\r\n', '\n');
  const heredocs = [];
  let arithmeticDepth = 0;
  let segment = [];
  let index = 0;
  while (index < command.length) {
    const ch = command[index];
    const bashHeredoc = !powershell && arithmeticDepth === 0;
    if (separator.test(ch)) {
      if (segment.length) yield segment;
      segment = [];
      index++;
      if (ch === '\n') {
        // Bash reads queued bodies in redirect order after the command line.
        for (const heredoc of heredocs) index = skipHeredocBody(command, index, heredoc);
        heredocs.length = 0;
      } else if (arithmeticDepth && ch === ')') {
        arithmeticDepth--;
      } else if (arithmeticDepth && ch === '(') {
        arithmeticDepth++;
      } else if (bashHeredoc && ch === '(' && command[index] === '(') {
        arithmeticDepth = 2;
        index++;
      }
    } else if (/\s/.test(ch)) {
      index++;
    } else if (ch === '#') {
      while (index < command.length && command[index] !== '\n') index++;
    } else if (bashHeredoc && ch === '<' && command[index + 1] === '<') {
      if (command[index + 2] === '<') {
        if (redirects) segment.push({ value: '<<<', raw: '<<<', redirect: true });
        index += 3;
      } else {
        const heredoc = readHeredocDelimiter(command, index + 2);
        // An adjacent bare file descriptor belongs to the redirection.
        if (/\d/.test(command[index - 1] ?? '') && /^\d+$/.test(segment.at(-1)?.raw ?? '')) segment.pop();
        heredocs.push(heredoc);
        index = heredoc.index;
      }
    } else if (redirects && /^[<>]$/.test(ch)) {
      const start = index++;
      while (index < command.length && command[index] === ch) index++;
      const raw = command.slice(start, index);
      segment.push({ value: raw, raw, redirect: true });
    } else {
      const start = index;
      let value = '';
      let quote = '';
      while (index < command.length) {
        const char = command[index];
        const next = command[index + 1];
        if (!quote && (separator.test(char) || /\s/.test(char) || (redirects && /^[<>]$/.test(char)) ||
          (bashHeredoc && char === '<' && next === '<'))) break;
        index++;
        if (quote && char === quote) {
          if (powershell && next === quote) {
            value += char;
            index++;
          } else {
            quote = '';
          }
        } else if (!quote && (char === '"' || char === "'")) {
          quote = char;
        } else if (!powershell && char === '\\' && next &&
          ((quote === '"' && /^["\\]$/.test(next)) || (!quote && /^[\s;&|()<>'"]$/.test(next)))) {
          value += quote ? char + next : next;
          index++;
        } else {
          value += char;
        }
      }
      if (quote) throw new Error('Unterminated shell quote');
      segment.push({ value, raw: command.slice(start, index) });
    }
  }
  if (heredocs.length) throw new Error('Missing heredoc body');
  if (segment.length) yield segment;
}

function unwrapCommand(words) {
  let index = 0;
  let runtimeArgs = false;
  while (index < words.length) {
    const word = words[index].value;
    const name = executable(word);
    if (assignment.test(word) || simplePrefixes.has(name)) {
      index++;
      continue;
    }
    const wrapper = name === 'gtimeout' ? 'timeout' : name === 'gxargs' ? 'xargs' : name;
    if (!wrapperOptions.has(wrapper)) break;
    const start = index++;
    runtimeArgs ||= wrapper === 'xargs';
    const options = wrapperOptions.get(wrapper);
    while (index < words.length) {
      const { value, redirect } = words[index];
      if (redirect || !value.startsWith('-') || (value === '-' && wrapper !== 'env')) break;
      // Lookup-only forms report a command name without executing it.
      if (wrapper === 'command' && /^-[pvV]+$/.test(value) && /[vV]/.test(value)) return { name, index: start };
      index++;
      if (value === '--') break;
      const equals = value.indexOf('=');
      const flag = value.startsWith('--') && equals >= 0 ? value.slice(0, equals) : value;
      if (wrapper === 'env' && (flag === '-S' || flag === '--split-string' || flag.startsWith('-S'))) {
        const splitString = flag.startsWith('-S') && flag.length > 2 ? flag.slice(2)
          : equals >= 0 ? value.slice(equals + 1) : words[index++]?.value;
        // GNU env appends remaining operands to the split string. They must
        // be inspected as part of the same invocation.
        if (!splitString || index < words.length) throw new Error('Unsupported env split string');
        return { splitString };
      }
      if (options.includes(flag) && equals < 0) index++;
    }
    if (wrapper === 'timeout' && words[index] && !words[index].redirect) index++;
    if (wrapper === 'env') {
      while (words[index] && assignment.test(words[index].value)) index++;
      if (!words[index] || words[index].redirect) return { name: 'env', index: start, runtimeArgs };
    }
  }
  const word = words[index];
  return { name: word && !word.redirect ? executable(word.value) : '', index, runtimeArgs };
}

function readPayload() {
  // One MiB of command text can expand to six MiB of JSON escapes.
  const limit = 8 * 1024 * 1024;
  const chunk = Buffer.allocUnsafe(64 * 1024);
  const chunks = [];
  let size = 0;
  let bytes;
  while ((bytes = readSync(0, chunk)) > 0) {
    size += bytes;
    if (size > limit) throw new Error('Hook payload exceeds input limit');
    chunks.push(Buffer.from(chunk.subarray(0, bytes)));
  }
  return JSON.parse(Buffer.concat(chunks, size).toString('utf8'));
}

function runGuard(entry, judge, invalid) {
  if (!isMainThread) {
    try {
      parentPort.postMessage(judge(readPayload()));
    } catch {
      parentPort.postMessage(invalid);
    }
    return;
  }
  // A worker lets the parent deny even when analysis is stuck in synchronous
  // JavaScript or filesystem I/O. The harness receives a normal deny record.
  const finish = (reason) => {
    if (reason) writeSync(1, JSON.stringify({ hookSpecificOutput: {
      hookEventName: 'PreToolUse', permissionDecision: 'deny', permissionDecisionReason: reason,
    } }) + '\n');
    process.exit(0);
  };
  const budgetMs = 150;
  const deadline = performance.now() + budgetMs;
  const expired = 'Blocked: guard analysis exceeded its time limit.';
  const timeout = setTimeout(() => finish(expired), budgetMs);
  try {
    const worker = new Worker(entry, { stdout: true, stderr: true });
    worker.once('message', (reason) => {
      clearTimeout(timeout);
      finish(performance.now() > deadline ? expired : reason);
    });
    worker.once('error', () => finish(invalid));
    worker.once('exit', () => finish(invalid));
  } catch {
    finish(invalid);
  }
}
// END GENERATED GUARD CODE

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
  if (operation === 'branch' && (options.some((x) => /^-[^-]*D/.test(x)) ||
      (options.some((x) => x === '--delete' || /^-[^-]*d/.test(x)) &&
       options.some((x) => x === '--force' || /^-[^-]*f/.test(x))))) {
    return 'Blocked: forced branch deletion can discard work.';
  }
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

function inspect(command, cwd, root, paths, powershell, depth = 0) {
  if (depth > 12) return invalid;
  for (const words of shellSegments(command, { powershell })) {
    const { name, index, runtimeArgs, splitString } = unwrapCommand(words);
    if (splitString !== undefined) {
      const denial = inspect(splitString, cwd, root, paths, powershell, depth + 1);
      if (denial) return denial;
      continue;
    }
    const argv = words.slice(index + 1).map(({ value }) => value);
    if (runtimeArgs && /^(?:git|rm|rmdir|rd|del|erase|remove-item|ri|cmd|bash|sh|zsh|pwsh|powershell)$/.test(name)) {
      return 'Blocked: xargs supplies arguments the Git guard cannot inspect.';
    }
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
        const denial = inspect(nested, cwd, root, paths, /^(?:pwsh|powershell)$/.test(name), depth + 1);
        if (denial) return denial;
      }
    }
  }
}

function reason(payload) {
  if (typeof payload?.tool_name !== 'string' || !payload.tool_name) return invalid;
  if (!['Bash', 'PowerShell'].includes(payload.tool_name)) return;
  const { command, workdir } = payload.tool_input ?? {};
  const cwd = workdir ?? payload.cwd;
  if (typeof cwd !== 'string' || !cwd || typeof command !== 'string' ||
      command.length > 1024 * 1024 || command.includes('\0')) return invalid;
  const paths = pathApi(cwd);
  const root = repository(cwd, paths)?.root ?? realPath(cwd);
  return inspect(command, cwd, root, paths, payload.tool_name === 'PowerShell');
}

runGuard(new URL(import.meta.url), reason, invalid);
