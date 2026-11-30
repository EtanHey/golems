#!/usr/bin/env node
// AIDEV-NOTE: UI design-skills gate. A PR whose diff touches UI files must carry a
// `## Design skills` section naming BOTH design skills, each with a sentence saying where it
// shaped a choice. Wired into scripts/merge-preflight (every repo's merge gate) and golems CI
// (.github/workflows/ratchet.yml). Contract: skills/golem-powers/pr-loop/references/pr-creation.md
// § Design skills. PR text is data: it arrives through a file, stdin or gh, never a shell string.
//
// Usage (exit 0 = pass or not a UI diff, 1 = UI diff missing the section, 2 = bad input):
//   ui-skills-check.mjs --repo owner/repo --pr N [--head SHA]   # reads body + files through gh
//   ui-skills-check.mjs --base REF --head REF --body-file FILE   # local git diff (run in the repo)
//   ui-skills-check.mjs --json-stdin                             # {"body": "...", "files": [...]}
import { readFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';

// What counts as a UI file. Matching is on the repo-relative path; deleted and renamed-away
// paths count too (removing a view changes the UI).
export const UI_EXTENSIONS = ['.tsx', '.jsx', '.vue', '.svelte', '.astro', '.css', '.scss', '.sass', '.less', '.html', '.htm'];
// Any file under a directory with one of these names (case-insensitive), docs excepted.
export const UI_DIRECTORIES = ['app', 'site', 'web', 'ui', 'components', 'views', 'pages', 'screens', 'dashboard'];
// SwiftUI: a .swift file named *View.swift / *Views.swift, or under a directory whose name ends in UI.
const SWIFTUI_FILE = /(?:View|Views)\.swift$/;
const SWIFTUI_DIR = /UI$/;
// Never UI: lock files, generated or vendored output, tests and fixtures, docs.
export const LOCK_FILES = ['bun.lock', 'bun.lockb', 'package-lock.json', 'npm-shrinkwrap.json', 'yarn.lock',
  'pnpm-lock.yaml', 'Cargo.lock', 'Package.resolved', 'Podfile.lock', 'Gemfile.lock', 'poetry.lock', 'uv.lock', 'go.sum'];
export const EXCLUDED_DIRECTORIES = ['node_modules', 'dist', 'build', 'out', '.next', '.nuxt', '.svelte-kit', '.output',
  'coverage', 'vendor', 'generated', '__generated__', '__snapshots__', 'DerivedData', '.build',
  'test', 'tests', '__tests__', 'fixtures', '__fixtures__', 'testdata', 'evals', 'docs.local'];
const GENERATED_FILE = /(?:\.min\.(?:js|css)|\.map|\.snap|\.generated\.[^/.]+|\.gen\.[^/.]+|\.d\.ts)$/;
const TEST_FILE = /\.(?:test|spec|stories)\.[^/.]+$/;
const DOC_FILE = /\.(?:md|mdx|markdown|txt|rst)$/i;

export const SKILLS = [
  // The Claude plugin route, or the Codex vendored route of the same skill.
  { name: 'frontend-design:frontend-design', accept: ['frontend-design:frontend-design', 'frontend-design'] },
  { name: 'emil-design-eng', accept: ['emil-design-eng'] },
];
export const MIN_WHERE_WORDS = 6;

export function isUiPath(path) {
  const segments = path.split('/');
  const file = segments.at(-1);
  const dirs = segments.slice(0, -1);
  if (!file || LOCK_FILES.includes(file)) return false;
  if (dirs.some(dir => EXCLUDED_DIRECTORIES.includes(dir))) return false;
  if (GENERATED_FILE.test(file) || TEST_FILE.test(file) || DOC_FILE.test(file)) return false;
  const lower = file.toLowerCase();
  if (UI_EXTENSIONS.some(ext => lower.endsWith(ext))) return true;
  if (lower.endsWith('.swift') && (SWIFTUI_FILE.test(file) || dirs.some(dir => SWIFTUI_DIR.test(dir)))) return true;
  return dirs.some(dir => UI_DIRECTORIES.includes(dir.toLowerCase()));
}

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

// Returns the list of problems with the body's `## Design skills` section ([] = acceptable).
export function checkBody(body) {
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
    if (!wheres.some(isWhereSentence)) {
      problems.push(`the ${skill.name} bullet has no sentence saying where it shaped a choice (at least ${MIN_WHERE_WORDS} words, no placeholder)`);
    }
  }
  return problems;
}

function isWhereSentence(text) {
  if (/<[^>\n]*>/.test(text) || /\b(?:TODO|TBD|FIXME)\b/.test(text)) return false;
  if (/^(?:n\/?a|none|used|loaded|invoked|yes|applied)\b[.!]?$/i.test(text)) return false;
  const words = text.match(/[A-Za-z][A-Za-z'-]*/g) ?? [];
  return words.length >= MIN_WHERE_WORDS;
}

// The whole decision: { ui, uiFiles, problems }. `ok` = !ui || problems.length === 0.
export function decide({ body, files }) {
  if (!Array.isArray(files) || files.some(file => typeof file !== 'string')) throw Error('files must be an array of paths');
  const uiFiles = files.filter(isUiPath);
  if (!uiFiles.length) return { ok: true, ui: false, uiFiles, problems: [] };
  const problems = checkBody(body);
  return { ok: problems.length === 0, ui: true, uiFiles, problems };
}

export function report(result) {
  if (!result.ui) return { code: 0, out: ['UI skills: not a UI diff'], err: [] };
  const shown = result.uiFiles.slice(0, 5).join(', ') + (result.uiFiles.length > 5 ? `, +${result.uiFiles.length - 5} more` : '');
  if (result.ok) return { code: 0, out: [`UI skills: UI diff (${shown}); both design skills named with where they shaped a choice`], err: [] };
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

function readInput(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i++) {
    const flag = argv[i];
    if (flag === '--json-stdin') { opts.jsonStdin = true; continue; }
    if (!['--repo', '--pr', '--head', '--base', '--body-file'].includes(flag) || i + 1 >= argv.length) throw Error(`bad argument: ${flag}`);
    opts[flag.slice(2).replace('-f', 'F')] = argv[++i];
  }
  if (opts.jsonStdin) {
    const input = JSON.parse(readFileSync(0, 'utf8'));
    if (typeof input?.body !== 'string' && input?.body != null) throw Error('body must be a string');
    return { body: input.body ?? '', files: input.files };
  }
  if (opts.repo) {
    if (!/^[\w.-]+\/[\w.-]+$/.test(opts.repo) || !/^[1-9]\d*$/.test(opts.pr ?? '')) throw Error('expected --repo owner/repo --pr N');
    const pr = JSON.parse(run('gh', ['pr', 'view', opts.pr, '--repo', opts.repo, '--json', 'headRefOid,body,changedFiles']));
    if (opts.head && pr.headRefOid !== opts.head) throw Error(`PR head is ${pr.headRefOid}, expected ${opts.head}`);
    const rows = run('gh', ['api', '--paginate', `repos/${opts.repo}/pulls/${opts.pr}/files?per_page=100`,
      '--jq', '.[] | .filename, (.previous_filename // empty)']).split('\n').filter(Boolean);
    const named = new Set(rows);
    // REST lists at most 3000 files; a shorter list than GitHub's count must not pass as complete.
    if (Number.isInteger(pr.changedFiles) && named.size < pr.changedFiles) throw Error(`file list truncated (${named.size} of ${pr.changedFiles})`);
    return { body: pr.body ?? '', files: [...named] };
  }
  if (opts.base && opts.head && opts.bodyFile) {
    const files = run('git', ['diff', '--name-only', '--no-renames', `${opts.base}...${opts.head}`]).split('\n').filter(Boolean);
    return { body: readFileSync(opts.bodyFile, 'utf8'), files };
  }
  throw Error('usage: --repo R --pr N [--head SHA] | --base REF --head REF --body-file FILE | --json-stdin');
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const { code, out, err } = report(decide(readInput(process.argv.slice(2))));
    for (const line of out) console.log(line);
    for (const line of err) console.error(line);
    process.exitCode = code;
  } catch (error) {
    console.error(`UI skills input error: ${error.message}`);
    process.exitCode = 2;
  }
}
