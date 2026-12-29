#!/usr/bin/env node
// A golems fix PR names its defect class, the sibling places it searched and two variant tests,
// so a fix closes the kind of defect and not only the reported example.
// Template: skills/golem-powers/pr-loop/references/pr-creation.md § Defect class template.
// Reads JSON on stdin from merge-preflight. NEED-FILES asks for the diff, NEED-SOURCES
// for the files at the pinned head that could contain a named variant.
import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { isatty } from 'node:tty';
import { pathToFileURL } from 'node:url';
import { visibleText } from './pr-loop-record.mjs';

// AIDEV-NOTE: PRs open before this check stay untouched. The lead sets this at merge.
export const FIRST_PR = 1820;
const TEMPLATE = 'fill in the "## Defect class" section from pr-loop/references/pr-creation.md#defect-class-template';

export function isFixPr({ title, branch }) {
  // The word Fix, Fixes or Fixed: no letter, digit or underscore may follow ("Fix—x" yes, "Fixture" no).
  return /^fix\//.test(branch) || /^\s*fix(?:e[sd])?(?![\p{L}\p{M}\p{N}_])/iu.test(title);
}

// A title or branch that could not be read leaves the question open, so it is NOT READY, never a skip.
export function unreadable({ title, branch }) {
  const missing = [['title', title], ['branch', branch]].find(([, text]) => typeof text !== 'string');
  return missing && `the PR ${missing[0]} could not be read, so it is unknown whether this is a fix PR`;
}

export function skipReason({ repo, number, title, branch, author }) {
  if (String(repo).toLowerCase() !== 'etanhey/golems') return 'another repo';
  if (['app/dependabot', 'dependabot[bot]'].includes(author)) return 'Dependabot exempt';
  if (!(Number(number) >= FIRST_PR)) return `opened before #${FIRST_PR}`;
  if (unreadable({ title, branch })) return null;
  if (!isFixPr({ title, branch })) return 'not a fix PR';
  return null;
}

// How each kind of test file declares a test; the name is the first group. Only these lines count:
// a comment, prose or a call elsewhere on a line never names a test.
const QUOTED = '([\'"`])((?:\\\\.|(?!\\1).)*)\\1';
const DECLARATIONS = [
  [/\.test\.sh$/, /^\s*(run_(?:\w+_)?case)\s*\(\s*\)\s*\{/],
  [/\.py$/, /^\s*(?:async\s+)?def\s+(test\w*)\s*\(/],
  [/\.[cm]?[jt]sx?$/, new RegExp(`^\\s*(?:(?:test|it|describe)(?:\\.(?:only|concurrent))?|(?:await\\s+)?t\\.test)\\s*\\(\\s*${QUOTED}\\s*[,)]`)],
  [/\.bats$/, /^\s*@test\s+"((?:\\.|[^"\\])*)"\s*\{/],
];

// A test file is code (a kind above) in a test folder or with a test file name.
export function isTestFile(path) {
  const parts = path.split('/');
  const name = parts.at(-1);
  return DECLARATIONS.some(([kind]) => kind.test(name))
    && (parts.slice(0, -1).some(part => ['test', 'tests', '__tests__'].includes(part))
      || /^test_.*\.py$|_test\.py$|\.(?:test|spec)\.[cm]?[jt]sx?$|\.bats$|\.test\.sh$/.test(name));
}

export function declaredName(path, text) {
  const [, form] = DECLARATIONS.find(([kind]) => kind.test(path));
  const match = form.exec(text);
  return match && match.at(-1);
}

// Map GitHub's patch to physical lines at the head. A matching line elsewhere (even
// an identical declaration) says nothing about the lexical context of the addition.
function addedAtHead(patch, lines) {
  const added = new Set();
  let next = 0, end = 0;
  for (const row of patch.split('\n')) {
    const hunk = /^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@/.exec(row);
    if (hunk) {
      const start = Number(hunk[1]), count = Number(hunk[2] ?? 1);
      if (next !== end || (count && (!start || start < end || start + count > lines.length + 1))) {
        throw Error('invalid or incomplete diff hunk');
      }
      next = start;
      end = start + count;
    } else if (row.startsWith('+') || row.startsWith(' ')) {
      if (next >= end) throw Error('missing or invalid diff hunk header');
      if (lines[next - 1] !== row.slice(1).replace(/\r$/, '')) throw Error(`line ${next} does not match the head`);
      if (row.startsWith('+')) added.add(next);
      next++;
    } else if (row && !row.startsWith('-') && row !== '\\ No newline at end of file') {
      throw Error('unrecognized diff hunk line');
    }
  }
  if (next !== end) throw Error('incomplete diff hunk');
  return added;
}

const regexStart = /(?:^|[=(:,[!&|?{};>]|\breturn)\s*$/;

// Return the last character of a JSX token, or null to let the JS reader handle
// code, including comments and strings inside an element's {...} expressions.
function jsxToken(elements, line, i, number, templates) {
  // A template interpolation starts a fresh JS expression, even in a JSX attribute.
  const top = elements.at(-1)?.templates === templates ? elements.at(-1) : null;
  const c = line[i];
  const markup = top && !top.braces;
  if (markup && top.attribute) {
    if (c === top.attribute) top.attribute = '';
    return i;
  }
  if (line.startsWith('/>', i)) {
    if (!markup && regexStart.test(line.slice(0, i))) return null;
    if (!markup || !top.opening) throw Error(`unexpected JSX tag end on line ${number}`);
    elements.pop();
    return i + 1;
  }
  if (line.startsWith('</', i)) {
    const end = /^<\/([\w$.:-]*)\s*>/.exec(line.slice(i));
    if (!markup || top.opening || !end || end[1] !== top.name) throw Error(`unmatched JSX closing tag on line ${number}`);
    elements.pop();
    return i + end[0].length - 1;
  }
  if (c === '<' && (markup || /(?:^|[=(:,[{!&|?;>]|\breturn|\bdefault|\*\/)\s*$/.test(line.slice(0, i)))) {
    const start = /^<([a-zA-Z_$][\w$.:-]*(?=[\s/>]|$)|(?=>))/.exec(line.slice(i));
    if (start) {
      elements.push({ name: start[1], opening: true, braces: 0, line: number, templates });
      return i + start[0].length - 1;
    }
    if (markup) throw Error(`unclear JSX tag on line ${number}`);
  }
  if (!top) return null;
  if (c === '{') top.braces++;
  else if (top.braces) {
    if (c !== '}') return null;
    top.braces--;
  } else if (top.opening && (c === '"' || c === "'")) top.attribute = c;
  else if (top.opening && c === '>') top.opening = false;
  return i;
}

// Declarations are anchored at the start of a physical line. Track what encloses
// that position, without executing the PR or depending on a parser in the release.
export function codeStarts(path, lines) {
  const python = path.endsWith('.py'), shell = path.endsWith('.bats') || path.endsWith('.test.sh');
  const js = !python && !shell;
  const elements = /\.[jt]sx$/.test(path) ? [] : null;
  const code = new Set(), docs = [], interpolation = [];
  let quote = '', continued = false, block = false, ansi = false;
  for (const [index, line] of lines.entries()) {
    if (docs.length && !continued && !quote) {
      const doc = docs[0];
      // In an unquoted here-document the shell joins escaped newlines before
      // comparing the line to the delimiter.
      const text = doc.prefix + line;
      if (doc.expand && /(?:^|[^\\])(?:\\\\)*\\$/.test(text)) {
        doc.prefix = text.slice(0, -1);
      } else {
        if ((doc.tabs ? text.replace(/^\t+/, '') : text) === doc.delimiter) docs.shift();
        doc.prefix = '';
      }
      continue;
    }
    if (!quote && !block && !continued && !interpolation.length && !elements?.length) code.add(index + 1);
    continued = false;
    for (let i = 0; i < line.length; i++) {
      const c = line[i];
      if (elements && !block && !quote) {
        const end = jsxToken(elements, line, i, index + 1, interpolation.length);
        if (end !== null) {
          i = end;
          continue;
        }
      }
      if (block) {
        i = line.indexOf('*/', i);
        if (i < 0) break;
        i++;
        block = false;
      } else if (c === '\\' && !(shell && quote === "'" && !ansi)) {
        if (++i === line.length) continued = true;
      } else if (quote) {
        if (line.startsWith(quote, i)) {
          i += quote.length - 1;
          quote = '';
        } else if (js && quote === '`' && line.startsWith('${', i)) {
          interpolation.push(1);
          quote = '';
          i++;
        }
      } else if (js && line.startsWith('/*', i)) {
        block = true;
        i++;
      } else if (js && line.startsWith('//', i)) {
        break;
      } else if (!js && c === '#' && (python || !i || /[\s;|&()<>]/.test(line[i - 1]))) {
        break;
      } else if (c === '"' || c === "'" || (!python && c === '`')) {
        ansi = shell && c === "'" && line[i - 1] === '$';
        quote = python && line.startsWith(c.repeat(3), i) ? c.repeat(3) : c;
        i += quote.length - 1;
      } else if (js && interpolation.length && c === '{') {
        interpolation[interpolation.length - 1]++;
      } else if (js && interpolation.length && c === '}' && --interpolation[interpolation.length - 1] === 0) {
        interpolation.pop();
        quote = '`';
      } else if (js && c === '/' && regexStart.test(line.slice(0, i))) {
        // A regex can contain quote and comment markers, including in character classes.
        const literal = /^\/(?:\\.|\[(?:\\.|[^\]\\])*\]|[^/\\[])+\//.exec(line.slice(i));
        if (!literal) throw Error(`unclear regular expression on line ${index + 1}`);
        i += literal[0].length - 1;
      } else if (shell && line.startsWith('<<<', i)) {
        i += 2;
      } else if (shell && line.startsWith('<<', i)) {
        const doc = /^<<(-?)[ \t]*(?:'([^']*)'|"([^"\\]*)"|\\?([\w.-]+))(?=$|[\s;|&()<>])/.exec(line.slice(i));
        if (!doc) throw Error(`unclear here-document on line ${index + 1}`);
        docs.push({ delimiter: doc[2] ?? doc[3] ?? doc[4], tabs: Boolean(doc[1]),
          expand: doc[4] !== undefined && !doc[0].includes('\\'), prefix: '' });
        i += doc[0].length - 1;
      }
    }
    if (!shell && quote.length === 1 && quote !== '`' && !continued) {
      throw Error(`unterminated string on line ${index + 1}`);
    }
  }
  if (elements?.length) throw Error(`unterminated JSX element from line ${elements.at(-1).line}`);
  if (quote || block || docs.length || interpolation.length || continued) {
    throw Error(`unterminated comment, string, continuation or here-document at line ${lines.length}`);
  }
  return code;
}

const placeholder = text => !text.trim() || /^<.*>$/.test(text.trim());

// The visible section: not in a comment or code fence (visibleText). A quoted line starts with `>`,
// so it never matches the heading or a part's prefix.
function section(body) {
  const lines = visibleText(body ?? '').split('\n');
  const starts = lines.flatMap((line, at) => /^ {0,3}##\s+Defect class\s*#*\s*$/i.test(line) ? [at] : []);
  if (starts.length !== 1) return { count: starts.length };
  const rest = lines.slice(starts[0] + 1);
  const end = rest.findIndex(line => /^ {0,3}#{1,2}\s/.test(line));
  return { count: 1, lines: (end < 0 ? rest : rest.slice(0, end)).map(line => line.trim()) };
}

function rowProblem(cells) {
  if (!cells.length) return 'not a | Place | State | row';
  if (cells.length !== 2 || placeholder(cells[0])) return 'name the place in the first cell';
  const state = cells[1];
  if (/^fixed$/i.test(state)) return null;
  const notAffected = /^not affected\s*:\s*(.*)$/i.exec(state);
  if (notAffected) return placeholder(notAffected[1]) ? 'give the reason after "not affected:"' : null;
  if (/^filed\s+#[1-9]\d*$/i.test(state)) return null;
  return 'use fixed, not affected: <why> or filed #<number>';
}

// Cells of a table line: one optional edge pipe on each side, `\|` is a pipe inside a cell.
const cellsOf = text => text.replace(/^\|/, '').replace(/(?<!\\)\|$/, '').split(/(?<!\\)\|/).map(cell => cell.trim());
const isDelimiter = text => /(?<!\\)\|/.test(text) && cellsOf(text).every(cell => /^:?-+:?$/.test(cell));

const FIELD = /^(?:Class|Search|Variant tests):/i;

// The table: the line above the first delimiter line is its header; every line after it is a row until a
// blank line, a heading or a known field. After that, pipes mean nothing.
function table(lines) {
  const at = lines.findIndex(isDelimiter);
  if (at < 0) return null;
  const after = lines.slice(at + 1);
  const end = after.findIndex(text => !text || /^#{1,6}\s/.test(text) || FIELD.test(text));
  const rows = (end < 0 ? after : after.slice(0, end)).map(text => /(?<!\\)\|/.test(text) ? cellsOf(text) : []);
  return { header: at ? cellsOf(lines[at - 1]) : [], delimiter: cellsOf(lines[at]), rows };
}

export function problems({ body, files, changedFiles, sources }, needed = []) {
  const found = section(body);
  if (found.count === 0) return ['no "## Defect class" section'];
  if (found.count > 1) return ['keep one "## Defect class" section'];
  const out = [];
  const { lines } = found;
  const line = prefix => lines.find(text => text.toLowerCase().startsWith(prefix.toLowerCase()));
  const value = text => text.slice(text.indexOf(':') + 1).trim();

  const klass = line('Class:');
  if (!klass || placeholder(value(klass))) out.push('Class: name the kind of defect in one sentence');

  const search = line('Search:');
  const command = search && /`([^`]+)`/.exec(value(search));
  if (!command || placeholder(command[1])) out.push('Search: put the command that looked for sibling places in backticks');

  const tbl = table(lines);
  const { header = [], delimiter = [], rows = [] } = tbl ?? {};
  if (tbl && (header.length !== 2 || delimiter.length !== 2 || !/^place$/i.test(header[0]) || !/^state$/i.test(header[1]))) {
    out.push('table: start it with | Place | State | and a two-cell delimiter');
  }
  if (!rows.length) out.push('table: add at least one | Place | State | row');
  rows.forEach((cells, at) => {
    const problem = rowProblem(cells);
    if (problem) out.push(`table row ${at + 1}: ${problem}`);
  });

  const variants = line('Variant tests:');
  const names = [...new Set([...(variants ? value(variants) : '').matchAll(/`([^`]+)`/g)]
    .map(match => match[1].trim()).filter(name => !placeholder(name)))];
  if (names.length < 2) {
    out.push('Variant tests: name two different tests in backticks');
    return out;
  }
  const named = Array.isArray(files) ? files.filter(file => typeof file?.filename === 'string' && file.filename) : [];
  const unreadDiff = why => out.push(`the diff could not be read (${why}), so the variant tests cannot be checked`);
  if (Array.isArray(files) && named.length !== files.length) return unreadDiff('a changed-file row has no name'), out;
  const twice = named.find((file, at) => named.findIndex(other => other.filename === file.filename) !== at);
  if (twice) return unreadDiff(`${twice.filename} is listed twice`), out;
  if (!Array.isArray(files) || !(named.length >= changedFiles)) return unreadDiff(`${named.length} of ${changedFiles} files`), out;
  const addedLines = file => (typeof file.patch === 'string' ? file.patch.split('\n') : [])
    .filter(text => text.startsWith('+')).map(text => text.slice(1)); // GitHub's patch has no +++ header line
  const tests = named.filter(file => isTestFile(file.filename));
  // A test file is unread when it may hold added lines (not removed, additions not 0) and its patch is
  // missing or blank, or holds fewer added lines than GitHub reports.
  const unread = tests.filter(file => file.status !== 'removed' && file.additions !== 0
    && (typeof file.patch !== 'string' || !file.patch.trim()
      || (Number.isInteger(file.additions) && addedLines(file).length < file.additions)))
    .map(file => file.filename);
  if (unread.length) {
    out.push(`Variant tests: the diff of ${unread.join(', ')} could not be read, so the variant tests cannot be checked`);
    return out;
  }
  const declared = new Set();
  for (const file of tests) {
    const path = file.filename;
    if (file.status === 'removed' || file.additions === 0
        || !addedLines(file).some(text => names.includes(declaredName(path, text)))) continue;
    if (typeof sources?.[path] !== 'string') {
      needed.push(path);
      out.push(`Variant tests: could not read ${path} at the head`);
      continue;
    }
    try {
      const lines = sources[path].split(/\r?\n/);
      const added = addedAtHead(file.patch, lines);
      const code = codeStarts(path, lines);
      for (const number of added) {
        if (code.has(number)) declared.add(declaredName(path, lines[number - 1]));
      }
    } catch (error) {
      out.push(`Variant tests: cannot verify ${path} (${error.message})`);
    }
  }
  for (const name of names) {
    if (!declared.has(name)) {
      out.push(`Variant tests: \`${name}\` is not a test declared on an added line of a test file in this PR`);
    }
  }
  return out;
}

function main(input) {
  const skip = skipReason(input);
  if (skip) return console.log(`SKIP defect-class: ${skip}`);
  if (!('files' in input)) return console.log('NEED-FILES');
  const unknown = unreadable(input);
  const needed = [];
  const found = unknown ? [unknown] : problems(input, needed);
  if (needed.length && !('sources' in input)) return console.log('NEED-SOURCES ' + JSON.stringify(needed));
  if (!found.length) return console.log('OK defect-class');
  for (const problem of found) console.log(`NOT READY: defect-class: ${problem}`);
  console.log(`NOT READY: defect-class: this is a fix PR, so ${TEMPLATE}`);
  process.exitCode = 1;
}

if (process.argv[1] && existsSync(process.argv[1]) && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  const help = process.argv.includes('--help');
  // process.stdin would make the pipe non-blocking, and the read below fails while the text is on its way.
  if (help || isatty(0)) {
    const usage = [
      'Usage: node scripts/ci/defect-class.mjs < input.json',
      'merge-preflight sends PR metadata, files and sources as JSON on stdin.',
      '',
      '## Defect class',
      'Class: <one sentence describing the defect>',
      'Search: `<command used to find related places>`',
      '| Place | State |',
      '|---|---|',
      '| <path> | fixed |',
      '| <other path> | not affected: <reason> |',
      '| <deferred path> | filed #<number> |',
      'Variant tests: `<first added test>`, `<second added test>`',
    ].join('\n');
    if (help) console.log(usage);
    else {
      console.error(usage);
      process.exitCode = 2;
    }
  } else {
    main(JSON.parse(readFileSync(0, 'utf8')));
  }
}
