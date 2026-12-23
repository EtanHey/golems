#!/usr/bin/env node
// A timer wait written in skill text stays inside the prompt-cache window.
// The limits and the reason live in one place:
//   skills/golem-powers/collab-monitor/SKILL.md § Timer-wait cap
//
// Read: tracked and new text under skills/golem-powers (not evals, tests,
// fixtures or _archive), plus the `default=` of a `--watch-timeout` option in
// its Python. A wait is what follows timeout_ms, timeoutMs, yield_time_ms,
// delaySeconds, timeout_seconds or --watch-timeout: directly, after : or =,
// after "to", "of", "is", "at", "should be" or "must be", in the next table cell
// or as an XML parameter's body. Names ending in ms are milliseconds, the others
// seconds.
//
// Value: numbers joined by * or ×, with parentheses, $(( )), quotes and line
// breaks, is read whole, and a range (1200-1800, "to", "..") as its upper end.
// A value that starts as a number and goes on some other way (+, a name, a unit)
// fails as unreadable. A value that starts as a name or placeholder is not a
// literal and is left alone.
//
// Seat: <skill>/adapters/codex.md is read by a Codex seat. cmux-agents is the
// exception: its adapters are named for the CLI being driven, and the seat that
// waits is the lead driving it. Every other file cannot be told apart and gets
// the Claude limit.
//
// A prohibition exempts one wait: the first one inside the code span, call or
// command that a forbidding verb ("never run …", "do not call …") directly
// governs. There is no exemption comment.
import { execFileSync } from 'node:child_process';
import { lstatSync, readFileSync, realpathSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const LIMIT_SECONDS = { claude: 50 * 60, codex: 25 * 60 };

const SCOPE = 'skills/golem-powers';
const TEXT_FILE = /\.(md|mdx|yaml|yml|txt|json|toml|tmpl|sh)$/;
const NOT_COPIED_FROM = new Set(['evals', 'tests', '__tests__', 'fixtures', '_archive']);
const TARGET_NAMED_ADAPTERS = `${SCOPE}/cmux-agents/adapters/`;

const NAMED = new RegExp(
  String.raw`(?<key>--watch-timeout|[A-Za-z0-9_]*(?:timeout[-_]?ms|yield_time_ms|delay[-_]?seconds|timeout[-_]?seconds|watch_timeout))` +
  String.raw`(?![A-Za-z0-9_])` +
  '[`"\']*(?:\\*\\*)?[`"\']*\\]?' +
  // : or = (typed or not), the > after a quoted XML name, a table bar, joining
  // words in the same paragraph, or plain space.
  String.raw`(?:\s*(?::[ \t]*(?:float|int|number)[ \t]*=|[:=])\s*|(?<=["'])>\s*|[ \t]*\|[ \t]*|(?:(?!\n[ \t]*\n)\s)+(?:to|of|is|at|(?:should|must)[ \t]+be)\s+|(?:[ \t]|\\\r?\n)+)`,
  'gi',
);

const NUMBER = /\d{1,3}(?:,\d{3})+(?![\d_])|\d[\d_]*(?:\.\d+)?/y;
const GAP = /(?:\s|\\\r?\n)*/y;
const OPENER = /\$\(\(|\(|["'`]/y;
const OPERATOR = /((?:\s|\\\r?\n)*)(\*\*|<<|\|\||&&|\?\?|[*×+\-/%^]|x(?=[ \t]*\d))((?:\s|\\\r?\n)*)/y;
// What joins the two ends of a range, bold or not, when a number follows.
const RANGE = /\*{0,2}(?:[ \t]*(?:[-–—]|\.\.)[ \t]*|\s+to\s+)\*{0,2}(?=["'`]*\d|\(+\d|\$\(\()/y;
// A parenthesis opening with two plain words is prose, not a term.
const OPERAND = /[\d$]|["']\d|\((?![A-Za-z]+[ \t]+[A-Za-z])/y;
// A lone number or name after an operator that starts a new line: the same
// expression, not a list bullet.
const CONTINUES = /(?:\d[\d_.,]*|[A-Za-z_][\w.]*)[ \t]*(?=$|[*×+,;)}\]])|\(\s*\d|\$\(\(/my;
// A spelled-out unit that would make the number far longer than the name says.
const LONGER_UNIT = /[ \t]+(?:h|hr|hrs|hours?|mins?|minutes?)\b/iy;
const UNREADABLE = Symbol('unreadable');

// Reads the literal expression at `start` with its own parser. Returns
// {value, end}, {unreadable} when it began as a number, or null when it is not
// a literal at all. `code` requires the expression to end an argument.
function readValue(text, start, code = false) {
  let at = start;
  let numbers = 0;
  let emphasis = '';
  const peek = (pattern, from = at) => {
    pattern.lastIndex = from;
    return pattern.exec(text);
  };
  const eat = pattern => {
    const found = peek(pattern);
    if (found) at = pattern.lastIndex;
    return found;
  };
  const stop = () => { throw UNREADABLE; };

  function term(depth) {
    const open = eat(OPENER);
    if (open) {
      const close = { '$((': '))', '(': ')' }[open[0]] ?? open[0];
      eat(GAP);
      const value = expression(depth + 1);
      eat(GAP);
      if (!text.startsWith(close, at)) stop();
      at += close.length;
      return value;
    }
    const number = eat(NUMBER) ?? stop();
    numbers++;
    // A unit, exponent, base prefix or second point changes the number.
    if (peek(/[A-Za-z_$\d]|\.[A-Za-z\d]/y)) stop();
    return Number(number[0].replace(/[,_]/g, ''));
  }

  function expression(depth) {
    let value = term(depth);
    for (;;) {
      // The larger end, so a subtraction is never read as less than it is.
      if (eat(RANGE)) return Math.max(value, expression(depth));
      const operator = peek(OPERATOR);
      if (!operator) return value;
      const [whole, before, sign, after] = operator;
      const rest = at + whole.length;
      const operand = Boolean(peek(OPERAND, rest));
      const times = sign === '*' || sign === '×';
      const next = text[rest] ?? '';
      if (depth === 0) {
        if (!before && sign === emphasis && !peek(OPERAND, at + sign.length)) return value;
        if (/\n/.test(before.replace(/\\\r?\n/g, ''))) {
          if (!(times || sign === '+') || !peek(CONTINUES, rest)) return value;
          if (!times) stop();
        } else if (!(times && operand)) {
          // `**` with no term after it closes bold text.
          if (sign === '**' && !before && !operand) return value;
          if (times) {
            // A file glob, or the closing mark of italic text.
            const italic = text.slice(text.lastIndexOf('\n', start) + 1, start).split('*').length % 2 === 0;
            const prose = before ? !after && /[./]/.test(next) : italic || !/[A-Za-z_$<{#]/.test(next);
            if (sign === '*' && prose) return value;
            stop();
          }
          if (sign === '+' || sign === '**') stop();
          if (['||', '&&', '??'].includes(sign) ? /\d/.test(next) : operand) stop();
          if ((sign === '-' || sign === '/') && !before && !after && /[A-Za-z_]/.test(next)) stop();
          return value;
        }
      } else if (!times) stop();
      at = rest;
      value *= term(depth);
    }
  }

  try {
    emphasis = eat(/\*{1,2}(?=[\d("'$`])/y)?.[0] ?? '';
    const value = expression(0);
    if (peek(LONGER_UNIT)) stop();
    if (code && !peek(/(?:\s|#[^\n]*\n)*[,)]/y)) stop();
    return { value, end: at };
  } catch (error) {
    if (error !== UNREADABLE) throw error;
    return numbers ? { unreadable: true } : null;
  }
}

// Every word between "never" and what it governs is from a fixed list, so
// "never poll; use …" or "never forget to …" do not count as forbidding it.
const PROHIBITION = new RegExp(
  String.raw`\b(?:never|do not|don['’]t|must not|mustn['’]t|should not|shouldn['’]t)[ \t]+(?:ever[ \t]+)?` +
  '(?:add|arm|call|choose|configure|copy|create|execute|give|invoke|issue|launch|pass|pick|raise|request|run|schedule|set|spawn|start|use|wait|write)' +
  String.raw`[ \t]+(?:(?:a|an|the|it|this|that)[ \t]+)?` +
  String.raw`(?:\x60?(?:Monitor|ScheduleWakeup|wakeup|timer|watch|watcher|wait|command|flag)\x60?[ \t]+)?` +
  String.raw`(?:(?:with|of)[ \t]+)?`,
  'gi',
);
const SPACE = String.raw`(?:[ \t]|\\\r?\n)+`;
const PROSE = String.raw`(?!(?:without|below|under|above|instead|then|and|or|but|unless|than|less|more|except|before|after|until|when|if|so|use|pass|set|call|run|arm|with)\b)`;
// program [subcommand [subcommand]] [with] [--flag [value]]…, up to the wait.
const COMMAND = new RegExp(
  String.raw`^(?:python3?|node|bash|sh|bun|[\w~$]*[./-](?:[\w./~$-]*[\w/])?)` +
  String.raw`(?:${SPACE}${PROSE}[\w/~$"'](?:[\w./~$"'-]*[\w/"'])?){0,2}` +
  String.raw`(?:${SPACE}with)?` +
  String.raw`(?:${SPACE}--?[\w-]+(?:(?:=|${SPACE})${PROSE}(?!-)[^\s;|&,\x60()]*[^\s;|&,.\x60()])?)*` +
  String.raw`${SPACE}$`,
  'i',
);

const closingParen = (text, open) => {
  for (let index = open, depth = 0; index < text.length; index++) {
    if (text[index] === '(') depth++;
    if (text[index] === ')' && --depth === 0) return index;
  }
  return -1;
};

// Where the code span, call or command starting at `from` ends, if `wait` is in
// it; otherwise -1.
function governedEnd(text, from, wait) {
  const at = from + /^[*"']*/.exec(text.slice(from, from + 8))[0].length;
  if (text[at] === '`') {
    const close = text.indexOf('`', at + 1);
    if (close < 0 || /\n[ \t]*\n/.test(text.slice(at, close))) return -1;
    if (wait.index < close) return close + 1;
    // "never run `the command` with `the flag`"
    const link = /^[ \t]+(?:with|of)[ \t]+/.exec(text.slice(close + 1, close + 20));
    return link ? governedEnd(text, close + 1 + link[0].length, wait) : -1;
  }
  const call = /[A-Za-z_][\w.]*\(/y;
  call.lastIndex = at;
  if (call.test(text)) {
    const close = closingParen(text, call.lastIndex - 1);
    return wait.index < close ? close + 1 : -1;
  }
  const between = text.slice(at, wait.index);
  return /^\(?\{?[ \t]*(?:--(?:\w+-)*)?$/.test(between) || COMMAND.test(between) ? wait.end : -1;
}

// "Never do X without (unless, before …) Y" still asks for X, so it forbids
// nothing about the wait in X.
const CONDITION = /^[\s)\]}\x60"'*]*(?:without|unless|except|until|before|after)\b/i;

function forbiddenExamples(text, waits) {
  const exempt = new Set();
  for (const head of text.matchAll(PROHIBITION)) {
    const from = head.index + head[0].length;
    const first = waits.find(wait => wait.index >= from);
    if (!first) continue;
    const end = governedEnd(text, from, first);
    // The value can sit after the span that names it: "`timeout_ms` to 3600000".
    const past = Math.max(end, first.end);
    if (end >= 0 && !CONDITION.test(text.slice(past, past + 40))) exempt.add(first.index);
  }
  return exempt;
}

const snippet = (text, start) => text.slice(start, start + 80).split('\n')[0].trim();

function waitAt(text, index, key, start, code) {
  const read = readValue(text, start, code);
  if (!read) return null;
  if (read.unreadable) return { index, end: start, key, value: snippet(text, start), seconds: null, unreadable: true };
  return {
    index,
    end: read.end,
    key,
    value: text.slice(start, read.end).replace(/\s+/g, ' ').trim(),
    seconds: read.value / (/ms$/i.test(key) ? 1000 : 1),
    unreadable: false,
  };
}

function namedWaits(text) {
  const waits = [...text.matchAll(NAMED)]
    .map(match => waitAt(text, match.index, match.groups.key, match.index + match[0].length))
    .filter(Boolean);
  const exempt = forbiddenExamples(text, waits);
  return waits.filter(wait => !exempt.has(wait.index));
}

// Python is code, not text to copy, except for what a seat gets when it leaves
// the flag out.
function optionDefaults(text) {
  const waits = [];
  for (const call of text.matchAll(/add_argument\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)/g)) {
    if (!/["']--watch-timeout["']/.test(call[0])) continue;
    const found = /default\s*=\s*/.exec(call[0]);
    if (!found) continue;
    const start = call.index + found.index + found[0].length;
    const wait = waitAt(text, call.index + found.index, '--watch-timeout default', start, true);
    if (wait) waits.push(wait);
  }
  return waits;
}

export const inScope = path => path.startsWith(`${SCOPE}/`) &&
  !path.split('/').slice(0, -1).some(part => NOT_COPIED_FROM.has(part)) &&
  (TEXT_FILE.test(path) || path.endsWith('.py'));

export const seatOf = path =>
  /\/adapters\/codex\.md$/.test(path) && !path.startsWith(TARGET_NAMED_ADAPTERS) ? 'codex' : 'claude';

const lineAt = (text, index) => text.slice(0, index).split('\n').length;

export function scanText(path, text) {
  const seat = seatOf(path);
  const limit = LIMIT_SECONDS[seat];
  return (path.endsWith('.py') ? optionDefaults(text) : namedWaits(text)).map(({ index, end, ...wait }) =>
    ({ path, line: lineAt(text, index), ...wait, seat, limit, over: wait.seconds > limit }));
}

export function lint(files) {
  const scanned = files.filter(file => inScope(file.path));
  const waits = scanned.flatMap(file => scanText(file.path, file.text));
  const violations = waits.filter(wait => wait.over || wait.unreadable);
  // A moved folder or a broken pattern must not read as a clean tree.
  const empty = !scanned.length ? `no files under ${SCOPE}` : !waits.length ? 'no timer waits found' : null;
  return { files: scanned.length, waits: waits.length, violations, empty };
}

export function readTree(root) {
  const listed = execFileSync('git', ['-C', root, 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', SCOPE],
    { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
  return [...new Set(listed.split('\0').filter(Boolean))].filter(inScope)
    // Skip files deleted but still indexed, and links: a link's target is read under its own path.
    .filter(path => lstatSync(join(root, path), { throwIfNoEntry: false })?.isFile())
    .map(path => ({ path, text: readFileSync(join(root, path), 'utf8') }));
}

const describe = hit => {
  const where = `${hit.path}:${hit.line}: ${hit.key}`;
  if (hit.unreadable) return `${where}: cannot read this value: ${hit.value} (write a number, a product of numbers, or a placeholder)`;
  const seat = hit.seat === 'codex' ? 'a Codex seat' : 'a Claude or unknown seat';
  return `${where} ${hit.value} is ${hit.seconds} s; the limit for ${seat} is ${hit.limit} s`;
};

if (process.argv[1] && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) {
  try {
    const args = process.argv.slice(2);
    if (args.length && (args.length !== 2 || args[0] !== '--root')) throw new Error('usage: wait-cap-lint.mjs [--root <checkout>]');
    const root = args.length ? resolve(args[1]) : resolve(dirname(fileURLToPath(import.meta.url)), '../..');
    const result = lint(readTree(root));
    for (const hit of result.violations) console.log(describe(hit));
    if (result.violations.length) console.log('See skills/golem-powers/collab-monitor/SKILL.md § Timer-wait cap.');
    if (result.empty) console.log(`wait-cap-lint: ${result.empty}`);
    const failed = result.violations.length > 0 || result.empty !== null;
    const unreadable = result.violations.filter(hit => hit.unreadable).length;
    console.log(`wait-cap-lint: ${failed ? 'FAIL' : 'PASS'} files=${result.files} waits=${result.waits} ` +
      `over=${result.violations.length - unreadable} unreadable=${unreadable}`);
    process.exitCode = failed ? 1 : 0;
  } catch (error) {
    console.error(`wait-cap-lint: ${error.message}`);
    process.exitCode = 2;
  }
}
