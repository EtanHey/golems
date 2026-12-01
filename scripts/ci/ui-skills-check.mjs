#!/usr/bin/env node
// AIDEV-NOTE: UI design-skills gate. A PR whose diff touches UI files must carry a
// `## Design skills` section naming BOTH design skills, each with a sentence that points at
// something reviewable (a changed UI file or a concrete value). Wired into scripts/merge-preflight
// (every repo's merge gate) and golems CI (.github/workflows/ratchet.yml). Contract:
// skills/golem-powers/pr-loop/references/pr-creation.md § Design skills template.
// PR text is data: it arrives through a file, stdin or gh, never a shell string.
// It checks the body's shape and references only; whether a skill really shaped the choice is
// still the reviewer's judgement.
//
// Usage (exit 0 = pass or not a UI diff, 1 = UI diff missing the section, 2 = bad input):
//   ui-skills-check.mjs --repo owner/repo --pr N [--head SHA]   # reads body, files, Swift sources through gh
//   ui-skills-check.mjs --base REF --head REF --body-file FILE   # local git diff (run in the repo)
//   ui-skills-check.mjs --json-stdin       # {"body": "...", "files": [...], "contents": {"path": "source"}}
//   ui-skills-check.mjs --needs-content    # {"files": [...]} -> JSON list of paths whose source decides
import { readFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';

// What counts as a UI file. Matching is on the repo-relative path; deleted and renamed-away
// paths count too (removing a view changes the UI).
export const UI_EXTENSIONS = ['.tsx', '.jsx', '.vue', '.svelte', '.astro', '.css', '.scss', '.sass', '.less', '.html', '.htm'];
// Any file under a directory with one of these names (case-insensitive), prose docs excepted.
// An .mdx file counts only here (a page or component), never by extension (prose docs).
export const UI_DIRECTORIES = ['app', 'site', 'web', 'ui', 'components', 'views', 'pages', 'screens', 'dashboard', '.storybook'];
// Styling configuration anywhere in the tree.
const STYLE_CONFIG = /^(?:tailwind|postcss)\.config\.(?:c|m)?(?:js|ts|json)$/;
// SwiftUI by path: *View.swift / *Views.swift, or under a directory whose name ends in UI.
const SWIFTUI_FILE = /(?:View|Views)\.swift$/;
const SWIFTUI_DIR = /UI$/;
// Any other .swift file is decided by its source: SwiftUI, or AppKit/UIKit views and design tokens.
const NATIVE_UI_SOURCE = new RegExp([
  String.raw`^[ \t]*(?:@preconcurrency[ \t]+)?import[ \t]+(?:SwiftUI|UIKit)\b`,
  String.raw`:\s*(?:[\w.]+\s*,\s*)*View\b`,
  String.raw`\bsome\s+View\b`,
  String.raw`\b(?:NS|UI)(?:View|ViewController|Window|WindowController|HostingView|HostingController|Panel|StatusItem|Button|TextField|Menu|Color|Font|Image|ViewRepresentable)\b`,
].join('|'), 'm');
// Never UI: lock files, generated or vendored output, tests and fixtures, prose docs.
export const LOCK_FILES = ['bun.lock', 'bun.lockb', 'package-lock.json', 'npm-shrinkwrap.json', 'yarn.lock',
  'pnpm-lock.yaml', 'Cargo.lock', 'Package.resolved', 'Podfile.lock', 'Gemfile.lock', 'poetry.lock', 'uv.lock', 'go.sum'];
// Compared case-insensitively; a directory ending in "Tests" (a SwiftPM test target) is excluded too.
export const EXCLUDED_DIRECTORIES = ['node_modules', 'dist', 'build', 'out', '.next', '.nuxt', '.svelte-kit', '.output',
  'coverage', 'vendor', 'generated', '__generated__', '__snapshots__', 'deriveddata', '.build',
  'test', 'tests', '__tests__', 'fixtures', '__fixtures__', 'testdata', 'evals', 'docs.local'];
const GENERATED_FILE = /(?:\.min\.(?:js|css)|\.map|\.snap|\.generated\.[^/.]+|\.gen\.[^/.]+|\.d\.ts)$/;
const TEST_FILE = /(?:\.(?:test|spec)\.[^/.]+|Tests?\.swift)$/;
const DOC_FILE = /\.(?:md|markdown|txt|rst)$/i;

export const SKILLS = [
  // The Claude plugin route, or the Codex vendored route of the same skill.
  { name: 'frontend-design:frontend-design', accept: ['frontend-design:frontend-design', 'frontend-design'] },
  { name: 'emil-design-eng', accept: ['emil-design-eng'] },
];
export const MIN_WHERE_WORDS = 6;

// 'ui' | 'not-ui' | 'source' (a .swift file whose source decides).
export function classifyPath(path) {
  const segments = path.split('/');
  const file = segments.at(-1);
  const dirs = segments.slice(0, -1);
  if (!file || LOCK_FILES.includes(file)) return 'not-ui';
  if (dirs.some(dir => EXCLUDED_DIRECTORIES.includes(dir.toLowerCase()) || /Tests$/.test(dir))) return 'not-ui';
  if (GENERATED_FILE.test(file) || TEST_FILE.test(file) || DOC_FILE.test(file)) return 'not-ui';
  const lower = file.toLowerCase();
  if (UI_EXTENSIONS.some(ext => lower.endsWith(ext)) || STYLE_CONFIG.test(file)) return 'ui';
  const uiDir = dirs.some(dir => UI_DIRECTORIES.includes(dir.toLowerCase()));
  if (lower.endsWith('.swift')) {
    return SWIFTUI_FILE.test(file) || uiDir || dirs.some(dir => SWIFTUI_DIR.test(dir)) ? 'ui' : 'source';
  }
  return uiDir ? 'ui' : 'not-ui';
}

export const isUiPath = path => classifyPath(path) === 'ui';
export const isUiSource = source => NATIVE_UI_SOURCE.test(String(source));
export const needsContent = files => files.filter(file => classifyPath(file) === 'source');

// Drop HTML comments and fenced code so an unfilled template or a quoted example never passes.
function visibleText(markdown) {
  const out = [];
  let fence = null;
  for (const line of markdown.replace(/<!--[\s\S]*?(?:-->|$)/g, '').replace(/\r\n?/g, '\n').split('\n')) {
    const marker = line.match(/^ {0,3}(`{3,}|~{3,})/);
    if (fence) {
      if (marker && marker[1][0] === fence[0] && marker[1].length >= fence.length && !line.slice(marker[0].length).trim()) fence = null;
      continue;
    }
    if (marker) { fence = marker[1]; continue; }
    out.push(line);
  }
  return out.join('\n');
}

const escape = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

// A concrete value a reviewer can check in the diff: a size, duration, angle, easing or colour.
const CONCRETE_VALUE = new RegExp([
  String.raw`\b\d+(?:\.\d+)?\s?(?:ms|s|px|pt|rem|em|dp|vh|vw|deg|%)(?![\w])`,
  String.raw`\bcubic-bezier\(`, String.raw`\bspring\(`, String.raw`\bease(?:-in-out|-in|-out)\b`,
  String.raw`#[0-9a-fA-F]{3,8}\b`, String.raw`\b(?:rgba?|hsla?|oklch|oklab)\(`,
].join('|'));
// Saying the skill was not used is not a "where it shaped a choice".
// Only statements about the skill itself; "decided not to animate X" or "never use a bounce" are real choices.
const NON_USE = new RegExp([
  String.raw`\b(?:did\s*not|didn't|not)\s+(?:load|use|invoke|apply)\w*\s+(?:the\s+|this\s+|that\s+|either\s+|both\s+|any\s+)?(?:skills?|it|them)\b`,
  String.raw`\b(?:skills?|it)\s+(?:was\s+|were\s+)?not\s+(?:loaded|used|invoked|applied)\b`,
  String.raw`^(?:n\/?a|none|not applicable|skipped?)\b`,
].join('|'), 'i');

function referencesChangedFile(text, uiFiles) {
  const lower = text.toLowerCase();
  return uiFiles.some(path => {
    const base = path.split('/').at(-1);
    if (lower.includes(path.toLowerCase()) || lower.includes(base.toLowerCase())) return true;
    // A component-style stem (has a capital, like BrainBarDriveRetention) may be named without its extension.
    const stem = base.replace(/\.[^.]+$/, '');
    return stem.length >= 3 && /[A-Z]/.test(stem) && new RegExp(`(?<![\\w-])${escape(stem)}(?![\\w-])`).test(text);
  });
}

function whereProblem(text, uiFiles) {
  if (/<[^>\n]*>/.test(text) || /\[[^\]\n]*\](?!\()/.test(text) || /\b(?:TODO|TBD|FIXME)\b/.test(text)) return 'is a placeholder';
  if (NON_USE.test(text)) return 'says the skill was not used';
  if ((text.match(/[A-Za-z][A-Za-z'-]*/g) ?? []).length < MIN_WHERE_WORDS) return `is shorter than ${MIN_WHERE_WORDS} words`;
  if (!referencesChangedFile(text, uiFiles) && !CONCRETE_VALUE.test(text)) {
    return 'names nothing reviewable (a changed UI file such as ' + (uiFiles[0]?.split('/').at(-1) ?? 'Panel.tsx') +
      ', or a concrete value such as 150ms, 8px, cubic-bezier(...) or #1a1a1a)';
  }
  return null;
}

// Returns the list of problems with the body's `## Design skills` section ([] = acceptable).
export function checkBody(body, uiFiles = []) {
  const lines = visibleText(String(body ?? '')).split('\n');
  const start = lines.findIndex(line => /^## Design skills[ \t]*$/.test(line));
  if (start < 0) return ['missing a "## Design skills" section'];
  const section = [];
  for (const line of lines.slice(start + 1)) {
    if (/^#{1,2}\s/.test(line)) break;
    section.push(line);
  }
  const problems = [];
  for (const skill of SKILLS) {
    const names = skill.accept.map(escape).join('|');
    // `- <skill>: <where>`; the name may be in backticks; separator is ":" or a spaced dash.
    const bullet = new RegExp(`^[-*][ \\t]+(\`?)(?:${names})\\1[ \\t]*(?::|[ \\t][-\u2013\u2014])[ \\t]*(.*)$`);
    const wheres = section.map(line => line.match(bullet)).filter(Boolean).map(match => match[2].trim());
    if (!wheres.length) {
      problems.push(`missing a "- \`${skill.name}\`: <where it shaped a choice>" bullet`);
      continue;
    }
    const reasons = wheres.map(text => whereProblem(text, uiFiles));
    if (!reasons.includes(null)) problems.push(`the ${skill.name} bullet ${reasons[0]}`);
  }
  return problems;
}

// The whole decision: { ok, ui, uiFiles, problems }. A .swift file the path rules cannot decide
// needs its source in `contents`; a missing source is bad input, never a silent pass.
export function decide({ body, files, contents = {} }) {
  if (!Array.isArray(files) || files.some(file => typeof file !== 'string')) throw Error('files must be an array of paths');
  if (contents === null || typeof contents !== 'object' || Array.isArray(contents)) throw Error('contents must be an object');
  const uiFiles = files.filter(file => {
    const kind = classifyPath(file);
    if (kind !== 'source') return kind === 'ui';
    if (typeof contents[file] !== 'string') throw Error(`no source supplied for ${file}`);
    return isUiSource(contents[file]);
  });
  if (!uiFiles.length) return { ok: true, ui: false, uiFiles, problems: [] };
  const problems = checkBody(body, uiFiles);
  return { ok: problems.length === 0, ui: true, uiFiles, problems };
}

export function report(result) {
  if (!result.ui) return { code: 0, out: ['UI skills: not a UI diff'], err: [] };
  const shown = result.uiFiles.slice(0, 5).join(', ') + (result.uiFiles.length > 5 ? `, +${result.uiFiles.length - 5} more` : '');
  if (result.ok) return { code: 0, out: [`UI skills: UI diff (${shown}); both design skills named with a reviewable reference (a reviewer still judges whether they shaped the choice)`], err: [] };
  return {
    code: 1,
    out: [],
    err: [`UI skills: UI diff (${shown}) needs both design skills in the PR body:`,
      ...result.problems.map(problem => `UI skills missing: ${problem}`)],
  };
}

function run(command, args) {
  const proc = spawnSync(command, args, { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
  if (proc.error) throw Error(`${command} failed: ${proc.error.message}`);
  if (proc.status !== 0) throw Error(`${command} ${args[0]} exited ${proc.status}: ${proc.stderr.trim()}`);
  return proc.stdout;
}

const encodePath = path => path.split('/').map(encodeURIComponent).join('/');

function readFromPr(repo, pr, head) {
  if (!/^[\w.-]+\/[\w.-]+$/.test(repo ?? '') || !/^[1-9]\d*$/.test(pr ?? '')) throw Error('expected --repo owner/repo --pr N');
  const view = JSON.parse(run('gh', ['pr', 'view', pr, '--repo', repo, '--json', 'headRefOid,baseRefOid,body,changedFiles']));
  if (head && view.headRefOid !== head) throw Error(`PR head is ${view.headRefOid}, expected ${head}`);
  if (!Number.isInteger(view.changedFiles) || view.changedFiles < 0) throw Error('PR changedFiles count missing or invalid');
  const rows = run('gh', ['api', '--paginate', `repos/${repo}/pulls/${pr}/files`, '--jq', '.[] | tojson'])
    .split('\n').filter(Boolean).map(line => JSON.parse(line));
  if (rows.some(row => typeof row?.filename !== 'string' || !row.filename)) throw Error('malformed file row from gh');
  // Count current names only; previous names of renames help classification, never the count.
  const current = new Set(rows.map(row => row.filename));
  if (current.size < view.changedFiles) {
    throw Error(`file list incomplete (${current.size} of ${view.changedFiles}${view.changedFiles > 3000 ? '; GitHub lists at most 3000' : ''})`);
  }
  const removed = new Set(rows.filter(row => row.status === 'removed').map(row => row.filename));
  const files = [...new Set([...current, ...rows.map(row => row.previous_filename).filter(Boolean)])];
  const contents = {};
  for (const path of needsContent(files)) {
    const ref = current.has(path) && !removed.has(path) ? view.headRefOid : view.baseRefOid;
    const blob = JSON.parse(run('gh', ['api', `repos/${repo}/contents/${encodePath(path)}?ref=${ref}`]));
    if (blob?.encoding !== 'base64' || typeof blob.content !== 'string') throw Error(`no readable source for ${path}`);
    contents[path] = Buffer.from(blob.content, 'base64').toString('utf8');
  }
  return { body: view.body ?? '', files, contents };
}

function readFromGit(base, head, bodyFile) {
  const rows = run('git', ['diff', '--name-status', '--no-renames', `${base}...${head}`]).split('\n').filter(Boolean)
    .map(line => line.split('\t'));
  const files = rows.map(([, path]) => path);
  const deleted = new Set(rows.filter(([status]) => status === 'D').map(([, path]) => path));
  const mergeBase = run('git', ['merge-base', base, head]).trim();
  const contents = {};
  for (const path of needsContent(files)) contents[path] = run('git', ['show', `${deleted.has(path) ? mergeBase : head}:${path}`]);
  return { body: readFileSync(bodyFile, 'utf8'), files, contents };
}

function parseArgs(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i++) {
    const flag = argv[i];
    if (flag === '--json-stdin' || flag === '--needs-content') { opts[flag.slice(2)] = true; continue; }
    if (!['--repo', '--pr', '--head', '--base', '--body-file'].includes(flag) || i + 1 >= argv.length) throw Error(`bad argument: ${flag}`);
    opts[flag.slice(2)] = argv[++i];
  }
  return opts;
}

function readStdinJson() {
  const input = JSON.parse(readFileSync(0, 'utf8'));
  if (input === null || typeof input !== 'object') throw Error('stdin must be a JSON object');
  if (input.body != null && typeof input.body !== 'string') throw Error('body must be a string');
  return input;
}

function main(argv) {
  const opts = parseArgs(argv);
  if (opts['needs-content']) {
    const { files } = readStdinJson();
    if (!Array.isArray(files) || files.some(file => typeof file !== 'string')) throw Error('files must be an array of paths');
    console.log(JSON.stringify(needsContent(files)));
    return 0;
  }
  let input;
  if (opts['json-stdin']) {
    const raw = readStdinJson();
    input = { body: raw.body ?? '', files: raw.files, contents: raw.contents ?? {} };
  } else if (opts.repo) {
    input = readFromPr(opts.repo, opts.pr, opts.head);
  } else if (opts.base && opts.head && opts['body-file']) {
    input = readFromGit(opts.base, opts.head, opts['body-file']);
  } else {
    throw Error('usage: --repo R --pr N [--head SHA] | --base REF --head REF --body-file FILE | --json-stdin | --needs-content');
  }
  const { code, out, err } = report(decide(input));
  for (const line of out) console.log(line);
  for (const line of err) console.error(line);
  return code;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (error) {
    console.error(`UI skills input error: ${error.message}`);
    process.exitCode = 2;
  }
}
