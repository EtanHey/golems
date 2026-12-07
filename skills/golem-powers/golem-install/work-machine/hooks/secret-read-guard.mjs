// Fail closed for malformed input to a matched read or shell tool. Once the
// tool returns credential text, the hook has lost its chance to protect it.
// Reasons are static so a denial also keeps input paths and values private.
import { realpathSync } from 'node:fs';
import { homedir } from 'node:os';
import { resolve } from 'node:path';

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

const invalid = 'Blocked: the secret read guard could not inspect this tool input.';
const file = 'Blocked: this read could expose a credential file.';
const environment = 'Blocked: this command would print environment values.';
const readers = /^(?:cat|head|tail|less|more|bat|type|gc|Get-Content|sed|awk|gawk|mawk|nawk|cut|sort|diff|od|xxd|hexdump|strings|select-string|findstr|jq|yq|openssl|base64|dd|tee|vi|vim|nano)$/i;
const shells = /^(?:bash|sh|zsh|dash|fish|pwsh|powershell|cmd)$/i;
const interpreters = /^(?:node|bun|deno|python[\d.]*|ruby|perl|php|awk|gawk|mawk|nawk|jq|yq)$/i;
const envDriveTools = /^(?:Get-ChildItem|Get-Item|Get-Content|Get-ItemProperty|gci|gi|dir|ls|gc|cd|Set-Location)$/i;

function sensitiveName(path) {
  const normalized = path.replaceAll('\\', '/').toLowerCase();
  const name = normalized.split('/').at(-1)
    .replace(/(?:\.bak(?:[-._].*)?|~|\.orig|\.old|\.swp)$/, '');
  if (/(?:^|\.)env\.(?:example|sample|template)$/.test(name)) return false;
  return /^(?:\.env|-?[^/]*\.env)(?:\.|$)/.test(name)
    || /\.(?:pem|key)$/.test(name)
    || /^(?:id_rsa.*|id_ed25519.*|auth\.json|\.git-credentials|\.netrc|_netrc|\.npmrc|\.pypirc|\.mcp\.json|\.claude\.json(?:\..*)?)$/.test(name)
    || /(?:^|\/)(?:\.aws\/credentials|\.docker\/config\.json|\.kube\/config|\.config\/gh\/hosts\.yml|keychains|microsoft\/(?:credentials|protect|vault))(?:\/|$)/.test(normalized);
}

function sensitivePath(path, cwd) {
  if (sensitiveName(path)) return true;
  if (/[\x00*?]|^[a-z]:[\\/]/i.test(path) && process.platform !== 'win32') return false;
  const expanded = path.replace(/^(?:~|\$\{?HOME\}?|\$env:USERPROFILE|%USERPROFILE%)(?=[/\\])/i, homedir());
  try {
    return sensitiveName(realpathSync(resolve(cwd || '.', expanded)));
  } catch {
    return false;
  }
}

function inspect(command, cwd, powershell, depth = 0) {
  if (depth > 12) return invalid;
  for (const words of shellSegments(command, { redirects: true, powershell })) {
    const { name, index, runtimeArgs, splitString } = unwrapCommand(words);
    if (splitString !== undefined) {
      const denial = inspect(splitString, cwd, powershell, depth + 1);
      if (denial) return denial;
      continue;
    }
    const args = words.slice(index + 1);
    const argv = args.map(({ value }) => value);
    const redirectIndex = args.findIndex(({ redirect }) => redirect);
    const commandArgs = redirectIndex < 0 ? argv : argv.slice(0, redirectIndex);
    if (name === 'env' || name === 'printenv' || (name === 'set' && commandArgs.length === 0) ||
        (name === 'export' && argv.includes('-p')) ||
        (/^(?:declare|typeset)$/.test(name) && argv.some((arg) => /^-[^-]*[px]/.test(arg))) ||
        (name === 'compgen' && argv.includes('-e'))) return environment;
    const printsArguments = /^(?:echo|write-output|write-host|printf|out-host)$/i.test(name);
    if ((printsArguments && args.some(({ raw }) => /\$\{?env:/i.test(raw.replace(/'[^']*'/g, '')))) ||
        /^\$\{?env:/i.test(words[index]?.raw ?? '') ||
        (envDriveTools.test(name) && argv.some((arg) => /^(?:[^ ]*[:=])?env:/i.test(arg)))) return environment;
    const code = argv.join(' ');
    if (interpreters.test(name) && (
      /\b(?:process\.env|os\.(?:environ|getenv)|Deno\.env|Bun\.env|ENVIRON)\b|\$ENV\b|\bstrenv\(/.test(code)
      || (/^(?:jq|yq)$/.test(name) && argv.some((arg) => /^(?:env\b|.*\$ENV\b)/.test(arg)))
    )) return environment;
    if (name === 'security' && (argv[0] === 'dump-keychain' ||
        (/^find-(?:generic|internet)-password$/.test(argv[0]) &&
         argv.some((arg) => /^-[^-]*[gw]/.test(arg))))) return file;

    const grep = /^(?:grep|rg|egrep|fgrep)$/.test(name);
    const gitReader = name === 'git' && (!argv[0] || /^(?:show|diff|log|cat-file)$/.test(argv[0]));
    if (runtimeArgs && (grep || gitReader || readers.test(name) || shells.test(name) || interpreters.test(name) ||
        name === 'eval' || name === 'security')) {
      return 'Blocked: xargs supplies read arguments the secret guard cannot inspect.';
    }
    if (shells.test(name) || name === 'eval') {
      const flags = name === 'cmd' ? /^\/(?:c|k)$/i : /^(?:-[clar]*c|-command)$/i;
      const index = name === 'eval' ? -1 : argv.findIndex((arg) => flags.test(arg));
      if (argv[index + 1] && (index >= 0 || name === 'eval')) {
        const nested = name === 'eval' || (/^(?:cmd|pwsh|powershell)$/.test(name) && argv.length > index + 2)
          ? argv.slice(index + 1).map((arg) => arg.includes(' ') ? `"${arg}"` : arg).join(' ')
          : argv[index + 1];
        const denial = inspect(nested, cwd, name === 'eval' ? powershell : /^(?:pwsh|powershell)$/.test(name), depth + 1);
        if (denial) return denial;
      }
    }

    if (['cd', 'chdir', 'set-location', 'pushd'].includes(name) && argv[0]) {
      cwd = resolve(cwd || '.', argv[0]);
      continue;
    }
    const matchesFile = (path) => sensitivePath(path.replace(/^-(?:path|literalpath):|^if=/i, ''), cwd);
    const metadataOnly = grep && argv.some((arg) => /^--(?:count|quiet|files-with-matches|files-without-match)$|^-[cilLq]+$/.test(arg));
    for (const [offset, token] of words.entries()) {
      if (token.redirect && token.value === '<' && words[offset + 1] && matchesFile(words[offset + 1].value)) return file;
    }
    let paths = argv;
    if (grep) {
      if (metadataOnly) continue;
      paths = argv.filter((arg) => !arg.startsWith('-'));
      if (!argv.some((arg) => /^--regexp(?:=|$)|^-e/.test(arg))) paths = paths.slice(1);
    }
    if ((grep || readers.test(name)) && paths.some(matchesFile)) return file;
    if (gitReader &&
        argv.slice(1).some((arg) => matchesFile(arg.replace(/^[^/\\]+:(?![\\/])/, '')))) return file;
    if (interpreters.test(name) && /['"]?\.(?:env(?:\.[\w.-]+)?|git-credentials)(?=['"]|\s|$)/i.test(code) &&
        /\b(?:open|readFile|readFileSync)\s*\(/.test(code)) return file;
  }
}

function reason(payload) {
  const tool = payload?.tool_name;
  if (typeof tool !== 'string' || !tool) return invalid;
  const input = payload.tool_input;
  if (tool === 'Read') {
    if (typeof input?.file_path !== 'string' || !input.file_path) return invalid;
    if (sensitivePath(input.file_path, payload.cwd)) return file;
  } else if (tool === 'Grep' && input?.output_mode === 'content') {
    if ([input.path, input.glob].some((path) => typeof path === 'string' && sensitivePath(path, payload.cwd))) return file;
  } else if (['Bash', 'PowerShell', 'Monitor'].includes(tool)) {
    const command = input?.command;
    if (typeof command !== 'string' || command.length > 1024 * 1024 || command.includes('\0')) return invalid;
    return inspect(command, input.workdir ?? payload.cwd, tool === 'PowerShell');
  }
}

runGuard(new URL(import.meta.url), reason, invalid);
