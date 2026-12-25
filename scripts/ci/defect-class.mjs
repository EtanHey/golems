#!/usr/bin/env node
// A golems fix PR names its defect class, the sibling places it searched and two variant tests,
// so a fix closes the kind of defect and not only the reported example.
// Template: skills/golem-powers/pr-loop/references/pr-creation.md § Defect class template.
// Reads JSON on stdin from merge-preflight. Without `files`, it answers SKIP or NEED-FILES.
import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { visibleText } from './pr-loop-record.mjs';

// AIDEV-NOTE: PRs open before this check stay untouched. The lead sets this at merge.
export const FIRST_PR = 1802;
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
  if (unreadable({ title, branch })) return null;
  if (!isFixPr({ title, branch })) return 'not a fix PR';
  if (!(Number(number) >= FIRST_PR)) return `opened before #${FIRST_PR}`;
  return null;
}

export function isTestFile(path) {
  const parts = path.split('/');
  const name = parts.at(-1);
  return parts.slice(0, -1).some(part => ['test', 'tests', '__tests__'].includes(part))
    || /^test_.*\.py$|_test\.(?:py|go)$|\.(?:test|spec)\.[cm]?[jt]sx?$|\.bats$/.test(name);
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

// Every table in the section: the line above a delimiter line is its header, and each following line
// that holds a pipe is a row until the first line without one. A pipe elsewhere is not a row.
function tables(lines) {
  return lines.flatMap((text, at) => {
    if (!isDelimiter(text)) return [];
    const after = lines.slice(at + 1);
    const end = after.findIndex(row => !/(?<!\\)\|/.test(row));
    return [{ header: at ? cellsOf(lines[at - 1]) : [], rows: (end < 0 ? after : after.slice(0, end)).map(cellsOf) }];
  });
}

// A whole test name on an added line: an identifier not inside a longer one, any other name as a whole
// quoted string (`test('…')`, `it("…")`, a template literal, bats `@test "…"`).
function namedOn(text, name) {
  if (!/^[A-Za-z_$][\w$]*$/.test(name)) return ["'", '"', '`'].some(quote => text.includes(quote + name + quote));
  for (let at = text.indexOf(name); at >= 0; at = text.indexOf(name, at + 1)) {
    if (!/[\w$]/.test(text[at - 1] ?? '') && !/[\w$]/.test(text[at + name.length] ?? '')) return true;
  }
  return false;
}

export function problems({ body, files, changedFiles }) {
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

  const blocks = tables(lines);
  if (blocks.some(({ header }) => header.length !== 2 || !/^place$/i.test(header[0]) || !/^state$/i.test(header[1]))) {
    out.push('table: start it with | Place | State |');
  }
  const rows = blocks.flatMap(table => table.rows);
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
  // Count distinct names: a row without a name or a repeated row is not a read file.
  const named = Array.isArray(files) ? files.filter(file => typeof file?.filename === 'string' && file.filename) : [];
  const count = new Set(named.map(file => file.filename)).size;
  if (Array.isArray(files) && named.length !== files.length) {
    out.push('the diff could not be read (a changed-file row has no name), so the variant tests cannot be checked');
    return out;
  }
  if (!Array.isArray(files) || !(count >= changedFiles)) {
    out.push(`the diff could not be read (${count} of ${changedFiles} files), so the variant tests cannot be checked`);
    return out;
  }
  const tests = named.filter(file => isTestFile(file.filename));
  // A test file without a patch is unread unless it can hold no added line (removed, or zero additions).
  const unread = tests.filter(file => typeof file.patch !== 'string' && file.status !== 'removed' && file.additions !== 0)
    .map(file => file.filename);
  if (unread.length) {
    out.push(`Variant tests: the diff of ${unread.join(', ')} could not be read, so the variant tests cannot be checked`);
    return out;
  }
  const added = tests.flatMap(file => typeof file.patch === 'string'
    ? file.patch.split('\n').filter(text => text.startsWith('+') && !text.startsWith('+++')) : []);
  for (const name of names) {
    if (!added.some(text => namedOn(text.slice(1), name))) {
      out.push(`Variant tests: \`${name}\` is not on an added line of a test file in this PR`);
    }
  }
  return out;
}

function main(input) {
  const skip = skipReason(input);
  if (skip) return console.log(`SKIP defect-class: ${skip}`);
  if (!('files' in input)) return console.log('NEED-FILES');
  const unknown = unreadable(input);
  const found = unknown ? [unknown] : problems(input);
  if (!found.length) return console.log('OK defect-class');
  for (const problem of found) console.log(`NOT READY: defect-class: ${problem}`);
  console.log(`NOT READY: defect-class: this is a fix PR, so ${TEMPLATE}`);
  process.exitCode = 1;
}

if (process.argv[1] && existsSync(process.argv[1]) && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  main(JSON.parse(readFileSync(0, 'utf8')));
}
