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
//   ui-skills-check.mjs --repo owner/repo --pr N [--head SHA]   # reads body, files and needed contents through gh
//   ui-skills-check.mjs --base REF --head REF --body-file FILE   # local git diff (run in the repo)
//   ui-skills-check.mjs --json-stdin       # {"body": "...", "files": [...], "contents": {"path": "source" | ["head", "base"]}}
//   ui-skills-check.mjs --json-stdin --preflight  # exit 3 requests comments for a possible exception
//   --ci defers eligible confirmations to merge, never valid with --preflight
//   ui-skills-check.mjs --needs-content    # {"files": [...], "rows": [...]} -> [{"path", "sides": ["head"|"base"], "optional"?: true}]
import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import { parseRecord, visibleText } from './pr-loop-record.mjs';
import { reviewComments, vendor } from './review-head.mjs';
import { withoutTrailingSummary } from '../../skills/golem-powers/pr-loop/scripts/visible-markdown.mjs';
import { visualProof } from '../../skills/golem-powers/pr-loop/scripts/visual-proof-tables.mjs';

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
// A Swift file that counts as UI only by its folder may claim no visible change if both sides exist
// and neither has these. No list of names is complete, so the reviewer still reads the diff before confirming.
const DRAWING_SOURCE = /^[ \t]*(?:@\w+[ \t]+)?import[ \t]+(?:AppKit|Cocoa|QuartzCore|CoreGraphics|Charts|WebKit)\b|\bCG(?:Float|Size|Rect|Point)\b|(?:Color|Font|Gradient|Animation)\b/m;
// Never UI: lock files, generated or vendored output, tests, fixtures and proof tooling, prose docs.
export const LOCK_FILES = ['bun.lock', 'bun.lockb', 'package-lock.json', 'npm-shrinkwrap.json', 'yarn.lock',
  'pnpm-lock.yaml', 'Cargo.lock', 'Package.resolved', 'Podfile.lock', 'Gemfile.lock', 'poetry.lock', 'uv.lock', 'go.sum'];
// Compared case-insensitively; a directory ending in "Tests" (a SwiftPM test target) is excluded too.
export const EXCLUDED_DIRECTORIES = ['node_modules', 'dist', 'build', 'out', '.next', '.nuxt', '.svelte-kit', '.output',
  'coverage', 'vendor', 'generated', '__generated__', '__snapshots__', 'deriveddata', '.build',
  'test', 'tests', '__tests__', 'fixtures', '__fixtures__', 'proof', 'testdata', 'evals', 'docs.local'];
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
const folderSwift = path => path.endsWith('.swift') && isUiPath(path) && !SWIFTUI_FILE.test(path);
function quietSwift(sides) {
  return Array.isArray(sides) && sides.length === 2 && sides.every(source => typeof source === 'string' && !isUiSource(source) && !DRAWING_SOURCE.test(source));
}
const manifest = path => path.endsWith('/package.json');
function dataPath(file) {
  const name = file.split('/').at(-1).toLowerCase();
  return file.endsWith('.json') && name !== 'package.json' && !STYLE_CONFIG.test(name)
    && !/(?:theme|tokens|style|colou?r|palette|typography|spacing|font)/i.test(file)
    && !/^(?:components|app|design|layout)\.json$/.test(name) && !/(?:^|\/)pages\//i.test(file);
}

// Swift can only be classified by reading it. JSON and Swift in a UI folder are useful
// only if the known UI paths can all take the same exception, before checking their contents.
export function needsContent(files) {
  const ui = files.filter(isUiPath);
  const canExempt = ui.every(file => manifest(file) || dataPath(file)) || backgroundFiles(ui, () => true, () => true);
  return files.filter(file => classifyPath(file) === 'source'
    || (canExempt && isUiPath(file) && (manifest(file) || dataPath(file) || folderSwift(file))));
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

function placeholder(text) {
  return /<[^>\n]*>/.test(text) || /\[[^\]\n]*\](?!\()/.test(text) || /\b(?:TODO|TBD|FIXME)\b/.test(text);
}

function whereProblem(text, uiFiles) {
  if (placeholder(text)) return 'is a placeholder';
  if (NON_USE.test(text)) return 'says the skill was not used';
  if ((text.match(/[A-Za-z][A-Za-z'-]*/g) ?? []).length < MIN_WHERE_WORDS) return `is shorter than ${MIN_WHERE_WORDS} words`;
  if (!referencesChangedFile(text, uiFiles) && !CONCRETE_VALUE.test(text)) {
    return 'names nothing reviewable (a changed UI file such as ' + (uiFiles[0]?.split('/').at(-1) ?? 'Panel.tsx') +
      ', or a concrete value such as 150ms, 8px, cubic-bezier(...) or #1a1a1a)';
  }
  return null;
}

function sectionLines(body, heading) {
  const lines = visibleText(String(body ?? '')).split('\n');
  const start = lines.findIndex(line => heading.test(line));
  if (start < 0) return null;
  const section = [];
  for (const line of lines.slice(start + 1)) {
    if (/^#{1,2}\s/.test(line)) break;
    section.push(line);
  }
  return section;
}

// Returns the list of problems with the body's `## Design skills` section ([] = acceptable).
export function checkBody(body, uiFiles = []) {
  const section = sectionLines(body, /^## Design skills[ \t]*$/);
  if (!section) return ['missing a "## Design skills" section'];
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

const versionFields = new Set(['dependencies', 'devDependencies', 'optionalDependencies',
  'peerDependencies', 'overrides', 'resolutions']);
const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);
// Version ranges only. A URL, local path or replacement package changes the source.
const version = /^(?:[~^]|[<>]=?|=)?\s*v?(?:\d+|[xX*])(?:\.(?:\d+|[xX*])){0,2}(?:-[\w.-]+)?(?:\+[\w.-]+)?$/;
const isVersion = value => typeof value === 'string' && value.trim().split(/\s*\|\|\s*|\s+-\s+|\s+(?=[<>])/)
  .every(part => /\d/.test(part) && version.test(part));

function jsonPair(sides) {
  if (!Array.isArray(sides) || sides.length !== 2 || sides.some(side => typeof side !== 'string')) return;
  try { return sides.map(side => JSON.parse(side)); } catch { return; }
}

function versionsOnly(sides) {
  const [head, base] = jsonPair(sides) ?? [];
  // Preserve every key, including nested override selectors. Only changed leaves count.
  function compare(a, b, field) {
    if (!isObject(a) || !isObject(b) || Object.keys(a).length !== Object.keys(b).length) return false;
    return Object.keys(a).every(key => {
      if (!Object.hasOwn(b, key)) return false;
      if (isDeepStrictEqual(a[key], b[key])) return true;
      if (!field) return versionFields.has(key) && compare(a[key], b[key], key);
      if (field === 'overrides' && isObject(a[key])) return compare(a[key], b[key], field);
      return isVersion(a[key]) && isVersion(b[key]);
    });
  }
  return !isDeepStrictEqual(head, base) && compare(head, base);
}

function backgroundFiles(files, validManifest, quiet) {
  const packages = new Set(files.filter(file => manifest(file) && validManifest(file)));
  return files.every(file => {
    if (classifyPath(file) === 'source' || packages.has(file) || (folderSwift(file) && quiet(file))) return true;
    // Only changed files are available. The reviewer checks for site imports.
    const script = /^(.*\/)scripts\/[^/]+\.(?:mjs|cjs|js|ts|sh|py)$/.exec(file);
    return script && packages.has(script[1] + 'package.json');
  });
}

// File names are evidence of coverage, not words in the explanation. Require full
// paths where two UI files share a name. The reviewer judges the actual diff.
function exceptionImplementer(body, files, heading) {
  let prose;
  try { prose = withoutTrailingSummary(body); } catch { return; }
  const section = sectionLines(prose, new RegExp('^## ' + heading + '[ \\t]*$'));
  if (!section) return;
  const footer = section.findIndex(line => line.startsWith('Loop-record:'));
  let reason = section.slice(0, footer < 0 ? section.length : footer).join(' ').trim();
  if (placeholder(reason) || !/[.!?]$/.test(reason)) return;
  const names = files.map(file => file.split('/').at(-1));
  for (const [index, path] of files.entries()) {
    const name = names[index];
    const unique = names.indexOf(name) === names.lastIndexOf(name);
    const pattern = new RegExp(`(?<![\\w./-])(?:${escape(path)}${unique ? '|' + escape(name) : ''})(?![\\w/-]|\\.\\w)`, 'g');
    if (!pattern.test(reason)) return;
    reason = reason.replace(pattern, ' ');
  }
  if ((reason.match(/[A-Za-z][A-Za-z'-]*/g) ?? []).length < MIN_WHERE_WORDS) return;
  const record = parseRecord(body);
  return record && vendor(record.vendor);
}

function confirmedBy(comments, head, implementer, prefix) {
  const history = reviewComments(comments);
  if (!history) throw Error('NOT READY: Could not read all PR comments');
  const latest = history.findLast(comment => comment.body.startsWith(prefix));
  if (!latest) return;
  const [first, ...rest] = latest.body.split(/\r?\n/);
  const match = /^ confirmed head=([a-fA-F\d]{40}) reviewer=([\w.+-]+\/[\w.+-]+)$/.exec(first.slice(prefix.length));
  if (!match || match[1].toLowerCase() !== head || rest.some(line => line.startsWith(prefix))) return;
  const reviewer = vendor(match[2]);
  if (reviewer && reviewer !== implementer) return match[2];
}

// Which sides of the diff decide a source-classified file, by its PR file status. A modified file
// needs BOTH: removing the last view from a file that survives is a UI change too (review r2).
// Renamed/copied: the new name at head; the old name is its own entry, read at base.
export function sourceSides(status, isCurrentName) {
  if (!isCurrentName) return ['base'];
  if (status === 'added' || status === 'renamed' || status === 'copied') return ['head'];
  if (status === 'removed') return ['base'];
  return ['head', 'base']; // modified, changed, unchanged or unknown: both, never fewer
}

function contentRequests(files, status) {
  return needsContent(files).map(path => {
    const sides = sourceSides(status?.get(path), status?.has(path) ?? true);
    return classifyPath(path) === 'source' ? { path, sides } : { path, sides, optional: true };
  });
}

// The whole decision: { ok, ui, uiFiles, problems }. A .swift file the path rules cannot decide
// needs its source in `contents` (one string, or one per side read); UI on any side makes it a
// UI file. A missing source is bad input, never a silent pass.
export function decide({ body, files, contents = {} }) {
  if (!Array.isArray(files) || files.some(file => typeof file !== 'string')) throw Error('files must be an array of paths');
  if (contents === null || typeof contents !== 'object' || Array.isArray(contents)) throw Error('contents must be an object');
  const uiFiles = files.filter(file => {
    const kind = classifyPath(file);
    if (kind !== 'source') return kind === 'ui';
    const sides = [contents[file]].flat();
    if (!sides.length || sides.some(source => typeof source !== 'string')) throw Error(`no source supplied for ${file}`);
    return sides.some(isUiSource);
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
  const status = new Map(rows.map(row => [row.filename, row.status]));
  const files = [...new Set([...current, ...rows.map(row => row.previous_filename).filter(Boolean)])];
  const refs = { head: view.headRefOid, base: view.baseRefOid };
  const contents = {};
  for (const { path, sides, optional } of contentRequests(files, status)) {
    contents[path] = sides.map(side => {
      try {
        const blob = JSON.parse(run('gh', ['api', `repos/${repo}/contents/${encodePath(path)}?ref=${refs[side]}`]));
        if (blob?.encoding !== 'base64' || typeof blob.content !== 'string' || (blob.type && blob.type !== 'file')) {
          throw Error('expected base64 file content');
        }
        return Buffer.from(blob.content, 'base64').toString('utf8');
      } catch (error) {
        if (optional) return null;
        throw Error(`no readable ${side} source for ${path} (${error.message})`);
      }
    });
  }
  return { body: view.body ?? '', files, contents };
}

const GIT_STATUS = { A: 'added', D: 'removed', M: 'modified' };

function readFromGit(base, head, bodyFile) {
  const fields = run('git', ['diff', '--name-status', '--no-renames', '-z', `${base}...${head}`]).split('\0');
  const rows = [];
  for (let i = 0; i < fields.length - 1; i += 2) rows.push([fields[i], fields[i + 1]]);
  const files = rows.map(([, path]) => path);
  const status = new Map(rows.map(([code, path]) => [path, GIT_STATUS[code[0]] ?? 'modified']));
  const refs = { head, base: run('git', ['merge-base', base, head]).trim() };
  const contents = {};
  for (const path of needsContent(files)) {
    contents[path] = sourceSides(status.get(path), true).map(side => run('git', ['show', `${refs[side]}:${path}`]));
  }
  return { body: readFileSync(bodyFile, 'utf8'), files, contents };
}

function parseArgs(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i++) {
    const flag = argv[i];
    if (['--json-stdin', '--preflight', '--needs-content', '--ci'].includes(flag)) { opts[flag.slice(2)] = true; continue; }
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
  if (opts.preflight && (!opts['json-stdin'] || opts['needs-content'] || opts.ci)) {
    throw Error('--preflight requires --json-stdin');
  }
  if (opts['needs-content']) {
    // {files, rows?}: rows are the PR's REST file rows. Without rows every file counts as a
    // current name of unknown status, so both sides are asked for.
    const { files, rows } = readStdinJson();
    if (!Array.isArray(files) || files.some(file => typeof file !== 'string')) throw Error('files must be an array of paths');
    if (rows != null && (!Array.isArray(rows) || rows.some(row => typeof row?.filename !== 'string'))) throw Error('rows must be file rows');
    const status = rows ? new Map(rows.map(row => [row.filename, row.status])) : null;
    console.log(JSON.stringify(contentRequests(files, status)));
    return 0;
  }
  let input;
  if (opts['json-stdin']) {
    const raw = readStdinJson();
    input = { ...raw, body: raw.body ?? '', contents: raw.contents ?? {} };
  } else if (opts.repo) {
    input = readFromPr(opts.repo, opts.pr, opts.head);
  } else if (opts.base && opts.head && opts['body-file']) {
    input = readFromGit(opts.base, opts.head, opts['body-file']);
  } else {
    throw Error('usage: --repo R --pr N [--head SHA] | --base REF --head REF --body-file FILE | --json-stdin | --needs-content');
  }
  const decision = decide(input);
  const { code, out, err } = report(decision);
  const dataOnly = decision.uiFiles.some(dataPath) && decision.uiFiles.every(file => manifest(file)
    ? versionsOnly(input.contents[file]) : dataPath(file) && jsonPair(input.contents[file]));
  const eligible = dataOnly || (decision.ui && backgroundFiles(decision.uiFiles,
    file => versionsOnly(input.contents[file]), file => quietSwift(input.contents[file])));
  const heading = dataOnly ? 'Data change only' : 'No visible change';
  const prefix = heading.replaceAll(' ', '-') + ':';
  const implementer = eligible && exceptionImplementer(input.body, decision.uiFiles, heading);
  const hint = `Name every UI file and explain why in at least six words under ## ${heading}. ` +
    (dataOnly ? 'Keep the pictures. ' : '') +
    `Include a Loop-record and get the other vendor’s comment: ${prefix} confirmed head=<40 hex> reviewer=<vendor>/<model>.`;
  if (opts.ci && !decision.ok && implementer) {
    console.log(`UI skills: ${heading} pending the reviewer's confirmation, checked at merge`);
    return 0;
  }
  if (opts.preflight) {
    if (decision.ui && (!Array.isArray(input.rows) || input.rows.some(row => typeof row?.filename !== 'string'))) {
      throw Error('--preflight expects REST file rows');
    }
    const problems = decision.ui ? visualProof(input.body, decision.uiFiles, input.rows) : [];
    const canReplace = dataOnly ? !decision.ok && !problems.length : !decision.ok || problems.length;
    if (canReplace && implementer) {
      if (input.comments === undefined) return 3;
      const reviewer = confirmedBy(input.comments, input.head, implementer, prefix);
      if (reviewer) {
        console.log(`OK ${heading}: ${decision.uiFiles.join(', ')} reviewer=${reviewer} head=${input.head}`);
        return 0;
      }
    }
    if (eligible && canReplace) console.log('NOT READY: ' + hint);
    for (const line of out) console.log(`OK ${line}`);
    for (const line of err) console.log(`NOT-OK ${line}`);
    if (!decision.ui) return code;
    for (const problem of problems) {
      console.log(`NOT READY: UI visual proof: ${problem}. See pr-loop/references/pr-creation.md#four-picture-table.`);
    }
    if (!problems.length) console.log('OK UI visual proof: four-picture tables and any required recording evidence present');
    return code || Number(problems.length > 0);
  }
  if (eligible && code) console.error(hint);
  for (const line of out) console.log(line);
  for (const line of err) console.error(line);
  return code;
}

if (process.argv[1] && existsSync(process.argv[1]) && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (error) {
    console.error(`UI skills input error: ${error.message}`);
    process.exitCode = 2;
  }
}
