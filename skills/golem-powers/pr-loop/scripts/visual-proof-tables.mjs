import { visibleMarkdown } from './visible-markdown.mjs';

const COLUMNS = ['Before', 'After', 'Diff 0%', 'Diff tolerance'];
const VIEWPORTS = [['desktop', /^ {0,3}\*\*Desktop\b.*\*\*[ \t]*$/i],
  ['390 px', /^ {0,3}\*\*390[ \t]*px\b.*\*\*[ \t]*$/i]];
const TEMPLATE_PLACEHOLDER = /^(?:todo|tbd|placeholder|before_url|after_url|diff0_url|diffn_url)(?:\.[^.]+)?$/i;
const MIN_EXPLANATION_WORDS = 6;
const INLINE_LINK = /^!?\[[^[\]]*\]\((https:\/\/[^\s()<>\x5c]+)\)$/i;
const GITHUB_ATTACHMENT = /^\/user-attachments\/(?:assets\/[a-f\d-]{36}|files\/\d+\/[^/]+)$/i;
const PINNED_GITHUB_FILE = /^\/([^/]+\/[^/]+)\/(?:blob|raw)\/([a-f\d]{40})\/([^?#]+)$/i;
const IMAGE_FILE = /\.(?:png|jpe?g|webp|gif|avif|svg)$/i;
const VIDEO_FILE = /\.(?:gif|mp4|mov|webm|m4v|ogv)$/i;
const VIDEO_PAGES = new Map([
  ['loom.com', /^\/share\/[\w-]+\/?$/],
  ['youtu.be', /^\/[\w-]+\/?$/],
  ['youtube.com', /^\/shorts\/[\w-]+\/?$/],
  ['vimeo.com', /^\/\d+\/?$/],
  ['drive.google.com', /^\/file\/d\/[\w-]+\/(?:view|preview)\/?$/],
]);

// Only changed hunk lines in the UI classifier's paths are scanned. Keep this list in
// sync with the PR-body reference so builders can explain a false positive.
const MOTION = new RegExp([
  String.raw`@(?:-webkit-)?keyframes\b`,
  String.raw`\b(?:animation|transition)(?:-[\w-]+)?\s*:`,
  String.raw`\b(?:animate|transition|on(?:Drag(?:Start|End|Enter|Leave|Over)?|Drop|Scroll(?:Capture)?|Gesture(?:Start|Change|End)))\s*=`,
  String.raw`(?:^|\s)(?:whileTap|whileHover|on(?:Pointer[A-Z]\w*|Touch[A-Z]\w*))\s*=`,
  String.raw`(?:^|\s)drag(?=\s*=|\s+[\w:-]+\s*=|\s*\/?>|[ \t]*$)`,
  String.raw`\bwithAnimation\s*[({]|\.(?:animation|transition|gesture|onDrag|onDrop|animate|scrollTo)\s*[({]`,
  String.raw`\b(?:(?:Drag|Tap|LongPress|Magnification|Rotation)Gesture|NS(?:Pan|Click|Swipe|Press)GestureRecognizer|UI(?:Pan|Tap|Swipe|LongPress)GestureRecognizer)\b`,
].join('|'));

function artifactTarget(cell, recording) {
  const href = cell.match(INLINE_LINK)?.[1];
  if (!href) return null;
  try {
    const url = new URL(href);
    if (url.username || url.password || url.port || !url.hostname.includes('.') ||
        /(?:^|\.)(?:example\.(?:com|net|org)|invalid|test|localhost|local)$/.test(url.hostname)) return null;
    // Inspect the original path too, before URL normalisation can erase traversal.
    const path = decodeURIComponent(href.replace(/^https:\/\/[^/?#]+/i, '').split(/[?#]/, 1)[0]);
    if (path.includes('%') || path.includes('\\') || path.split('/').some(segment =>
      ['.', '..', 'docs.local', 'node_modules'].includes(segment.toLowerCase()))) return null;
    if (TEMPLATE_PLACEHOLDER.test(path.split('/').at(-1))) return null;
    const extension = recording ? VIDEO_FILE : IMAGE_FILE;
    if (url.hostname === 'github.com') {
      if (GITHUB_ATTACHMENT.test(path)) {
        if (/^\/user-attachments\/assets\//i.test(path)) return path.toLowerCase();
        return extension.test(path) ? path : null;
      }
      const file = path.match(PINNED_GITHUB_FILE);
      // Compare the target without query strings, fragments or GitHub viewer variants.
      return file && extension.test(path) ? `/${file[1].toLowerCase()}/blob/${file[2].toLowerCase()}/${file[3]}` : null;
    }
    if (!recording) return null;
    const host = url.hostname.replace(/^www\./, '');
    if (host === 'youtube.com' && path === '/watch') {
      return /^[\w-]+$/.test(url.searchParams.get('v') ?? '') ? url.href : null;
    }
    return VIDEO_FILE.test(path) || VIDEO_PAGES.get(host)?.test(path) ? url.href : null;
  } catch {
    return null;
  }
}

function cells(line = '') {
  if (/^(?: {4}|\t)/.test(line)) return [];
  return line.trim().replace(/^\||(?<!\\)\|$/g, '').split(/(?<!\\)\|/).map(cell => cell.trim());
}

function checkTables(lines, viewport, caption) {
  const problems = [];
  const targets = new Set();
  const table = viewport + ' four-picture table';
  for (let i = 0; i < lines.length; i++) {
    if (!caption.test(lines[i])) continue;
    let start = i + 1;
    while (start < lines.length && !lines[start].trim()) start++;
    const headers = cells(lines[start]);
    const separator = cells(lines[start + 1]);
    if (headers.length !== COLUMNS.length || !COLUMNS.slice(0, 3).every((name, j) => name === headers[j]) ||
        !/^Diff tolerance \(\d+(?:\.\d+)?%\)$/.test(headers[3]) || separator.length !== COLUMNS.length ||
        !separator.every(cell => /^:?-{3,}:?$/.test(cell))) continue;
    const pictures = cells(lines[start + 2]);
    const links = COLUMNS.map((_, j) => artifactTarget(pictures[j] ?? '', false));
    const missing = COLUMNS.filter((_, j) => !links[j]);
    if (missing.length) {
      problems.push(table + ': ' + missing.join(', ') + ' needs a picture link');
    } else if (pictures.length !== COLUMNS.length) {
      problems.push(table + ': expected four picture cells');
    } else if (new Set(links).size !== COLUMNS.length) {
      problems.push(table + ': use four distinct picture URLs');
    } else {
      for (const link of links) targets.add(link);
    }
  }
  if (!targets.size && !problems.length) {
    const label = viewport === 'desktop' ? 'Desktop' : viewport;
    problems.push(`missing ${table} under ## Visual proof with a bold ${label} caption`);
  }
  return { problems, targets };
}

function recordingReason(row) {
  const hunks = (typeof row.patch === 'string' ? row.patch : '').split(/^@@ .* @@.*$/m).slice(1);
  const changes = hunks.flatMap(hunk => hunk.split('\n').filter(line => /^[+-]/.test(line)));
  if (changes.some(line => MOTION.test(line.slice(1)))) return 'gesture or transition changes in ' + row.filename;
  const additions = changes.filter(line => line.startsWith('+')).length;
  if (additions !== row.additions || changes.length - additions !== row.deletions) {
    return 'incomplete UI patch for ' + row.filename;
  }
  return null;
}

export function visualProof(body, uiFiles, rows) {
  let lines;
  try {
    lines = visibleMarkdown(body).split('\n');
  } catch (error) {
    return [error.message];
  }
  const start = lines.findIndex(line => /^## Visual proof[ \t]*$/.test(line));
  const end = lines.findIndex((line, i) => i > start && /^#{1,2}[ \t]/.test(line));
  const section = start < 0 ? [] : lines.slice(start + 1, end < 0 ? undefined : end);
  const [desktop, mobile] = VIEWPORTS.map(([viewport, caption]) => checkTables(section, viewport, caption));
  const problems = [...desktop.problems, ...mobile.problems];
  if ([...desktop.targets].some(target => mobile.targets.has(target))) {
    problems.push('desktop and 390 px tables must use separate picture URLs');
  }
  const ui = new Set(uiFiles);
  const reason = rows.filter(row => ui.has(row.filename) || ui.has(row.previous_filename))
    .map(recordingReason).find(Boolean);
  if (reason) {
    const recording = section.some(line => /^(?:GIF|Recording):[ \t]+/.test(line) &&
      artifactTarget(line.slice(line.indexOf(':') + 1).trim(), true));
    const noChange = section.filter(line => line.startsWith('Gesture/transition:'));
    const explanation = noChange.length === 1 &&
      noChange[0].match(/^Gesture\/transition: no gesture\/transition change — (.+)$/)?.[1];
    const words = (explanation && explanation.match(/[A-Za-z][A-Za-z'-]*/g)) || [];
    if (!recording && (words.length < MIN_EXPLANATION_WORDS || /[<>]/.test(explanation))) {
      problems.push(`${reason} requires a recording link or a no-change explanation of at least ${MIN_EXPLANATION_WORDS} words`);
    }
  }
  return problems;
}
