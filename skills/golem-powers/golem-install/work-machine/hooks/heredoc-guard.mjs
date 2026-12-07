// Fail closed on malformed Bash input or an incomplete heredoc: a missed
// expansion can execute a command before the intended tool gets its input.
// Claude and Codex both accept hookSpecificOutput for PreToolUse.
import { readFileSync } from 'node:fs';

function hasSubstitution(body) {
  const arithmetic = [];
  for (let i = 0; i < body.length; i++) {
    if (body[i] === '\\') {
      i++;
    } else if (body[i] === '`') {
      return true;
    } else if (body.startsWith('$(', i)) {
      if (!body.startsWith('$((', i)) return true;
      arithmetic.push(0);
      i += 2;
    } else if (arithmetic.length && body[i] === '(') {
      arithmetic[arithmetic.length - 1]++;
    } else if (arithmetic.length && body[i] === ')') {
      if (arithmetic.at(-1)) {
        arithmetic[arithmetic.length - 1]--;
      } else {
        // A single close here can make the shell interpret this as $(...).
        if (body[i + 1] !== ')') return true;
        arithmetic.pop();
        i++;
      }
    }
  }
  return arithmetic.length > 0;
}

function inspect(text) {
  let i = 0;
  let unsafe = false;

  function match(token) {
    let end = i;
    for (const char of token) {
      while (text.startsWith('\\\n', end)) end += 2;
      if (text[end++] !== char) return 0;
    }
    return end;
  }

  function expansion(depth) {
    const arithmetic = match('$((');
    const command = match('$(');
    if (command) {
      i = arithmetic || command;
      scan(arithmetic ? '))' : ')', Boolean(arithmetic), depth + 1);
    } else if (text[i] === '`') {
      i++;
      scan('`', false, depth + 1);
    } else {
      return false;
    }
    return true;
  }

  function quote(expand, depth, ansi = false) {
    const marker = text[i++];
    let word = '';
    while (i < text.length) {
      const char = text[i];
      if (char === marker) {
        i++;
        return word;
      }
      if (char === '\\' && ansi) {
        if (!expand) throw new Error();
        i += 2;
        continue;
      }
      if (char === '\\' && marker === '"' && /[$`"\\\n]/.test(text[i + 1] ?? '')) {
        if (text[i + 1] !== '\n') word += text[i + 1];
        i += 2;
        continue;
      }
      if (expand && marker === '"' && expansion(depth)) continue;
      word += text[i++];
    }
    throw new Error();
  }

  function delimiter(tabs) {
    let word = '';
    let quoted = false;
    while (/[ \t]/.test(text[i] ?? '')) i++;
    while (i < text.length && !/[ \t\n;|&<>()]/.test(text[i])) {
      const char = text[i];
      if (char === '\\') {
        i++;
        if (i >= text.length) throw new Error();
        if (text[i] !== '\n') {
          quoted = true;
          word += text[i];
        }
        i++;
      } else if (char === '"' || char === "'" || text.startsWith("$'", i)) {
        const ansi = char === '$';
        if (ansi) i++;
        quoted = true;
        word += quote(false, 0, ansi);
      } else {
        word += text[i++];
      }
    }
    if (!word && !quoted) throw new Error();
    return { word, quoted, tabs };
  }

  function readBody({ word, quoted, tabs }) {
    const body = [];
    while (i < text.length) {
      let line = '';
      while (true) {
        const newline = text.indexOf('\n', i);
        const end = newline < 0 ? text.length : newline;
        line += text.slice(i, end);
        i = end + Number(newline >= 0);
        if (quoted || newline < 0 || (line.match(/\\+$/)?.[0].length ?? 0) % 2 === 0) break;
        line = line.slice(0, -1);
      }
      if ((tabs ? line.replace(/^\t+/, '') : line) === word) {
        if (!quoted && hasSubstitution(body.join('\n'))) unsafe = true;
        return;
      }
      if (!quoted) body.push(line);
    }
    throw new Error();
  }

  function scan(stop = '', arithmetic = false, depth = 0) {
    if (depth > 40) throw new Error();
    const pending = [];
    let boundary = true;
    while (i < text.length) {
      const char = text[i];
      const closing = stop && match(stop);
      if (closing) {
        if (pending.length) throw new Error();
        i = closing;
        return;
      }
      const ansi = char === '$' && match("$'");
      if (char === '\\') {
        if (text[i + 1] !== '\n') boundary = false;
        i += 2;
      } else if (char === "'" || char === '"' || ansi) {
        if (ansi) i = ansi - 1;
        quote(true, depth, Boolean(ansi));
        boundary = false;
      } else if (char === '#' && boundary) {
        const newline = text.indexOf('\n', i);
        i = newline < 0 ? text.length : newline;
      } else if (char === '\n') {
        i++;
        for (const document of pending) readBody(document);
        pending.length = 0;
        boundary = true;
      } else if (expansion(depth)) {
        boundary = false;
      } else if (char === '(') {
        const next = match('((');
        i = next || i + 1;
        scan(next ? '))' : ')', Boolean(next) || arithmetic, depth + 1);
      } else if (char === '<' && match('<<<')) {
        i = match('<<<');
        boundary = true;
      } else if (!arithmetic && char === '<' && match('<<')) {
        i = match('<<');
        const dash = match('-');
        if (dash) i = dash;
        pending.push(delimiter(Boolean(dash)));
        boundary = false;
      } else {
        boundary = /[ \t;|&<>]/.test(char);
        i++;
      }
    }
    if (stop || pending.length) throw new Error();
  }

  scan();
  return unsafe;
}

const invalid = 'Blocked: the heredoc guard could not inspect this shell input.';
function reason(payload) {
  if (typeof payload?.tool_name !== 'string' || !payload.tool_name) return invalid;
  if (payload.tool_name !== 'Bash') return;
  const command = payload.tool_input?.command;
  if (typeof command !== 'string' || command.length > 1024 * 1024 || command.includes('\0')) return invalid;
  if (!/<(?:\\\r?\n)*</.test(command)) return;
  if (inspect(command.replaceAll('\r\n', '\n'))) {
    return "Blocked: a heredoc would execute a command substitution. Quote the delimiter (<<'EOF').";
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
