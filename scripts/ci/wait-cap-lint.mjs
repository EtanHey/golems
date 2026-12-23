#!/usr/bin/env node
// A timer wait written in skill text stays inside the prompt-cache window.
// The limits and the reason live in one place:
//   skills/golem-powers/collab-monitor/SKILL.md § Timer-wait cap
//
// Read: tracked and new text under skills/golem-powers (not evals, tests,
// fixtures or _archive), plus the `default=` of a `--watch-timeout` option in
// its Python. A wait is a literal number or product after timeout_ms,
// timeoutMs, yield_time_ms, delaySeconds, timeout_seconds or --watch-timeout.
// Names ending in ms are milliseconds, the others seconds.
//
// Seat: <skill>/adapters/codex.md is read by a Codex seat. cmux-agents is the
// exception: its adapters are named for the CLI being driven, and the seat that
// waits is the lead driving it. Every other file cannot be told apart and gets
// the Claude limit.
//
// A prohibition ("never use `timeout_ms: 3600000`") is skipped only when the
// verb sits directly before the wait on the same line. There is no
// exemption comment.
import { execFileSync } from 'node:child_process';
import { lstatSync, readFileSync, realpathSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const LIMIT_SECONDS = { claude: 50 * 60, codex: 25 * 60 };

const SCOPE = 'skills/golem-powers';
const TEXT_FILE = /\.(md|mdx|yaml|yml|txt|json|toml|tmpl|sh)$/;
const NOT_COPIED_FROM = new Set(['evals', 'tests', '__tests__', 'fixtures', '_archive']);
const TARGET_NAMED_ADAPTERS = `${SCOPE}/cmux-agents/adapters/`;

const NUMBER = String.raw`(?:\d{1,3}(?:,\d{3})+(?![\d_])|\d[\d_]*(?:\.\d+)?)`;
const VALUE = `${NUMBER}(?:[ \\t]*[*×][ \\t]*${NUMBER})*`;
const NAMED = new RegExp(
  String.raw`(?<key>--watch-timeout|[A-Za-z0-9_]*(?:timeout[-_]?ms|yield_time_ms|delay[-_]?seconds|timeout[-_]?seconds|watch_timeout))` +
  String.raw`(?![A-Za-z0-9_])` +
  '[`"\']*\\]?' +
  String.raw`(?:\s*(?::[ \t]*(?:float|int)[ \t]*=|[:=])\s*|(?:[ \t]|\\\r?\n)+)` +
  '[`"\'(*]*' +
  `(?<value>${VALUE})`,
  'gi',
);
// Every word between "never" and the wait is from a fixed list, so "never poll;
// use …" or "never forget to set …" do not count as forbidding it.
const PROHIBITION = new RegExp(
  String.raw`\b(?:never|do not|don't|must not)[ \t]+(?:arm|use|set|pass|write|copy|schedule|request|wait)` +
  String.raw`(?:[ \t]+(?:a|an|the))?(?:[ \t]+\x60?(?:Monitor|ScheduleWakeup|wakeup|timer|watch|wait)\x60?)?` +
  String.raw`(?:[ \t]+(?:with|of))?[ \t]*[\x60"'*]*(?:\(?\{[ \t]*)?["'\x60]?$`,
  'i',
);

export const inScope = path => path.startsWith(`${SCOPE}/`) &&
  !path.split('/').slice(0, -1).some(part => NOT_COPIED_FROM.has(part)) &&
  (TEXT_FILE.test(path) || path.endsWith('.py'));

export const seatOf = path =>
  /\/adapters\/codex\.md$/.test(path) && !path.startsWith(TARGET_NAMED_ADAPTERS) ? 'codex' : 'claude';

const product = value => value.split(/[*×]/)
  .reduce((total, factor) => total * Number(factor.replace(/[_,\s]/g, '')), 1);
const lineAt = (text, index) => text.slice(0, index).split('\n').length;
const forbidden = (text, index) => PROHIBITION.test(text.slice(text.lastIndexOf('\n', index - 1) + 1, index));

function namedWaits(text) {
  return [...text.matchAll(NAMED)]
    .filter(match => !forbidden(text, match.index))
    .map(match => ({
      index: match.index,
      key: match.groups.key,
      value: match.groups.value,
      seconds: product(match.groups.value) / (/ms$/i.test(match.groups.key) ? 1000 : 1),
    }));
}

// Python is code, not text to copy, except for what a seat gets when it leaves
// the flag out.
function optionDefaults(text) {
  const waits = [];
  for (const call of text.matchAll(/add_argument\((?:[^()]|\([^()]*\))*\)/g)) {
    if (!/["']--watch-timeout["']/.test(call[0])) continue;
    const found = new RegExp(`default\\s*=\\s*(${VALUE})`).exec(call[0]);
    if (found) waits.push({ index: call.index + found.index, key: '--watch-timeout default', value: found[1], seconds: product(found[1]) });
  }
  return waits;
}

export function scanText(path, text) {
  const seat = seatOf(path);
  const limit = LIMIT_SECONDS[seat];
  return (path.endsWith('.py') ? optionDefaults(text) : namedWaits(text)).map(({ index, key, value, seconds }) =>
    ({ path, line: lineAt(text, index), key, value, seconds, seat, limit, over: seconds > limit }));
}

export function lint(files) {
  const scanned = files.filter(file => inScope(file.path));
  const waits = scanned.flatMap(file => scanText(file.path, file.text));
  const violations = waits.filter(wait => wait.over);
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

if (process.argv[1] && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) {
  try {
    const args = process.argv.slice(2);
    if (args.length && (args.length !== 2 || args[0] !== '--root')) throw new Error('usage: wait-cap-lint.mjs [--root <checkout>]');
    const root = args.length ? resolve(args[1]) : resolve(dirname(fileURLToPath(import.meta.url)), '../..');
    const result = lint(readTree(root));
    for (const hit of result.violations) {
      console.log(`${hit.path}:${hit.line}: ${hit.key} ${hit.value} is ${hit.seconds} s; ` +
        `the limit for ${hit.seat === 'codex' ? 'a Codex seat' : 'a Claude or unknown seat'} is ${hit.limit} s`);
    }
    if (result.violations.length) console.log('See skills/golem-powers/collab-monitor/SKILL.md § Timer-wait cap.');
    if (result.empty) console.log(`wait-cap-lint: ${result.empty}`);
    const failed = result.violations.length > 0 || result.empty !== null;
    console.log(`wait-cap-lint: ${failed ? 'FAIL' : 'PASS'} files=${result.files} waits=${result.waits} over=${result.violations.length}`);
    process.exitCode = failed ? 1 : 0;
  } catch (error) {
    console.error(`wait-cap-lint: ${error.message}`);
    process.exitCode = 2;
  }
}
