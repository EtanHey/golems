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

// Preserve Windows path separators. Keep raw words for the PowerShell
// environment check, and distinguish shell operators from quoted operands.
function* shellSegments(command, { redirects = false, powershell = false } = {}) {
  let segment = [];
  let index = 0;
  while (index < command.length) {
    const ch = command[index];
    if (separator.test(ch)) {
      if (segment.length) yield segment;
      segment = [];
      index++;
    } else if (/\s/.test(ch)) {
      index++;
    } else if (ch === '#') {
      while (index < command.length && command[index] !== '\n') index++;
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
        if (!quote && (separator.test(char) || /\s/.test(char) || (redirects && /^[<>]$/.test(char)))) break;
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
          ((quote === '"' && /^["\\]$/.test(next)) || (!quote && /^[\s;&|()'"]$/.test(next)))) {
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
