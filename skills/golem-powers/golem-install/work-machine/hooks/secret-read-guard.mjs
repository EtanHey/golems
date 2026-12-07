// Fail closed for malformed input to a matched read or shell tool. Once the
// tool returns credential text, the hook has lost its chance to protect it.
// Reasons are static so a denial also keeps input paths and values private.
import { readFileSync, realpathSync } from 'node:fs';
import { homedir } from 'node:os';
import { resolve } from 'node:path';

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

function inspect(command, cwd, depth = 0) {
  if (depth > 12) return invalid;
  const tokens = command.match(/#[^\n]*|(?:'[^']*'|"(?:\\["\\]|[^"])*"|\\[ ;&|]|[^\s;&|()<>'"])+|<<<|<<|&&|\|\||[;&|()<>\n]/g) ?? [];
  let segment = [];
  for (const token of [...tokens, ';']) {
    if (!/^(?:&&|\|\||[;&|()\n])$/.test(token)) {
      segment.push(token);
      continue;
    }
    if (!segment.length) continue;
    const raw = segment;
    segment = [];
    const argv = raw.map((word) => word.replace(/'([^']*)'|"((?:\\["\\]|[^"])*)"/g,
      (_, single, double) => single ?? double));
    while (/^(?:sudo|command|exec|then|do|[\w]+=[^ ]*|busybox|toybox)$/.test(argv[0] ?? '')) argv.shift();
    let name = executable(argv.shift());
    const redirectIndex = argv.findIndex((arg) => /^[<>]+$/.test(arg));
    const commandArgs = redirectIndex < 0 ? argv : argv.slice(0, redirectIndex);
    if (name === 'env') {
      while (/^(?:-i|--ignore-environment|[\w]+=[^ ]*)$/.test(argv[0] ?? '')) argv.shift();
      if (!argv.length || /^[<>-]/.test(argv[0])) return environment;
      name = executable(argv.shift());
    }
    if (name.startsWith('#')) continue;
    if (name === 'printenv' || (name === 'set' && commandArgs.length === 0) ||
        (name === 'export' && argv.includes('-p')) ||
        (/^(?:declare|typeset)$/.test(name) && argv.some((arg) => /^-[^-]*[px]/.test(arg))) ||
        (name === 'compgen' && argv.includes('-e'))) return environment;
    const unquoted = raw.join(' ').replace(/'[^']*'/g, '');
    const printsArguments = /^(?:echo|write-output|write-host|printf|out-host)$/i.test(name);
    if ((printsArguments && /\$\{?env:/i.test(unquoted)) || /^\$\{?env:/i.test(raw[0] ?? '') ||
        (envDriveTools.test(name) && argv.some((arg) => /^(?:[^ ]*[:=])?env:/i.test(arg)))) return environment;
    const code = argv.join(' ');
    if (interpreters.test(name) && (
      /\b(?:process\.env|os\.(?:environ|getenv)|Deno\.env|Bun\.env|ENVIRON)\b|\$ENV\b|\bstrenv\(/.test(code)
      || (/^(?:jq|yq)$/.test(name) && argv.some((arg) => /^(?:env\b|.*\$ENV\b)/.test(arg)))
    )) return environment;
    if (name === 'security' && (argv[0] === 'dump-keychain' ||
        (/^find-(?:generic|internet)-password$/.test(argv[0]) &&
         argv.some((arg) => /^-[^-]*[gw]/.test(arg))))) return file;

    if (shells.test(name) || name === 'eval') {
      const flags = name === 'cmd' ? /^\/(?:c|k)$/i : /^(?:-[clar]*c|-command)$/i;
      const index = name === 'eval' ? -1 : argv.findIndex((arg) => flags.test(arg));
      if (argv[index + 1] && (index >= 0 || name === 'eval')) {
        const nested = name === 'eval' || (/^(?:cmd|pwsh|powershell)$/.test(name) && argv.length > index + 2)
          ? argv.slice(index + 1).map((arg) => arg.includes(' ') ? `"${arg}"` : arg).join(' ')
          : argv[index + 1];
        const denial = inspect(nested, cwd, depth + 1);
        if (denial) return denial;
      }
    }

    if (['cd', 'chdir', 'set-location', 'pushd'].includes(name) && argv[0]) {
      cwd = resolve(cwd || '.', argv[0]);
      continue;
    }
    const matchesFile = (path) => sensitivePath(path.replace(/^-(?:path|literalpath):|^if=/i, ''), cwd);
    const grep = /^(?:grep|rg|egrep|fgrep)$/.test(name);
    const metadataOnly = grep && argv.some((arg) => /^--(?:count|quiet|files-with-matches|files-without-match)$|^-[cilLq]+$/.test(arg));
    for (const [index, arg] of argv.entries()) {
      if (argv[index - 1] === '<' && matchesFile(arg)) return file;
    }
    let paths = argv;
    if (grep) {
      if (metadataOnly) continue;
      paths = argv.filter((arg) => !arg.startsWith('-'));
      if (!argv.some((arg) => /^--regexp(?:=|$)|^-e/.test(arg))) paths = paths.slice(1);
    }
    if ((grep || readers.test(name)) && paths.some(matchesFile)) return file;
    if (name === 'git' && /^(?:show|diff|log|cat-file)$/.test(argv[0]) &&
        argv.slice(1).some((arg) => matchesFile(arg.replace(/^[^/\\]+:(?![\\/])/, '')))) return file;
    if (interpreters.test(name) && /['"]?\.(?:env(?:\.[\w.-]+)?|git-credentials)(?=['"]|\s|$)/i.test(code) &&
        /\b(?:open|readFile|readFileSync)\s*\(/.test(code)) return file;
  }
}

function executable(word = '') {
  return word.split(/[\\/]/).at(-1).toLowerCase().replace(/\.exe$/, '');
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
    return inspect(command, input.workdir ?? payload.cwd);
  }
}

let denial;
try {
  denial = reason(JSON.parse(readFileSync(0, 'utf8')));
} catch {
  denial = invalid;
}
if (denial) {
  console.log(JSON.stringify({ hookSpecificOutput: {
    hookEventName: 'PreToolUse', permissionDecision: 'deny', permissionDecisionReason: denial,
  } }));
}
