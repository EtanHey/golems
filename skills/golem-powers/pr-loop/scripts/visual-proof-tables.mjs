import { visibleMarkdown } from './visible-markdown.mjs';

const COLUMNS = ['Before', 'After', 'Diff 0%', 'Diff tolerance'];
const VIEWPORTS = [['desktop', /^ {0,3}\*\*Desktop\b.*\*\*[ \t]*$/i],
  ['390 px', /^ {0,3}\*\*390[ \t]*px\b.*\*\*[ \t]*$/i]];
const TEMPLATE_PLACEHOLDER = /^(?:todo|tbd|placeholder|before_url|after_url|diff0_url|diffn_url)(?:\.[^.]+)?$/i;
const PLACEHOLDER_REASON = /^(?:todo|tbd|placeholder|none|n\/?a|not applicable)[.!]?$/i;
const INLINE_LINK = /^!?\[[^[\]]*\]\((https:\/\/[^\s()<>\x5c]+)\)$/i;
const GITHUB_ATTACHMENT = /^\/user-attachments\/(?:assets\/[a-f\d-]{36}|files\/\d+\/[^/]+)$/i;
const PINNED_GITHUB_FILE = /^\/[^/]+\/[^/]+\/(?:blob|raw)\/[a-f\d]{40}\/[^?#]+$/i;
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
  String.raw`\b(?:animation|transition)(?:-[\w-]+)?\s*:`,
  String.raw`\b(?:animate|transition|on(?:Drag(?:Start|End|Enter|Leave|Over)?|Drop|Scroll(?:Capture)?|Gesture(?:Start|Change|End)))\s*=`,
  String.raw`\bwithAnimation\s*[({]|\.(?:animation|transition|gesture|onDrag|onDrop|animate|scrollTo)\s*[({]`,
  String.raw`\b(?:(?:Drag|Tap|LongPress|Magnification|Rotation)Gesture|NS(?:Pan|Click|Swipe|Press)GestureRecognizer|UI(?:Pan|Tap|Swipe|LongPress)GestureRecognizer)\b`,
].join('|'));

function artifact(cell, recording) {
  const href = cell.match(INLINE_LINK)?.[1];
  if (!href) return false;
  try {
    const url = new URL(href);
    if (url.username || url.password || url.port || !url.hostname.includes('.') ||
        /(?:^|\.)(?:example\.(?:com|net|org)|invalid|test|localhost|local)$/.test(url.hostname)) return false;
    // Inspect the original path too, before URL normalisation can erase traversal.
    const path = decodeURIComponent(href.replace(/^https:\/\/[^/?#]+/i, '').split(/[?#]/, 1)[0]);
    if (path.includes('%') || path.includes('\\') || path.split('/').some(segment =>
      ['.', '..', 'docs.local', 'node_modules'].includes(segment.toLowerCase()))) return false;
    if (TEMPLATE_PLACEHOLDER.test(path.split('/').at(-1))) return false;
    if (url.hostname === 'github.com') {
      if (GITHUB_ATTACHMENT.test(path)) {
        return path.startsWith('/user-attachments/assets/') || (recording ? VIDEO_FILE : IMAGE_FILE).test(path);
      }
      return PINNED_GITHUB_FILE.test(path) && (recording ? VIDEO_FILE : IMAGE_FILE).test(path);
    }
    if (!recording) return false;
    const host = url.hostname.replace(/^www\./, '');
    if (host === 'youtube.com' && path === '/watch') return /^[\w-]+$/.test(url.searchParams.get('v') ?? '');
    return VIDEO_FILE.test(path) || (VIDEO_PAGES.get(host)?.test(path) ?? false);
  } catch {
    return false;
  }
}

function cells(line = '') {
  if (/^(?: {4}|\t)/.test(line)) return [];
  return line.trim().replace(/^\||(?<!\\)\|$/g, '').split(/(?<!\\)\|/).map(cell => cell.trim());
}

function tableProblem(lines, viewport, caption) {
  let missingCells;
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
    const missing = COLUMNS.filter((_, j) => !artifact(pictures[j] ?? '', false));
    if (pictures.length === COLUMNS.length && !missing.length) return null;
    missingCells = missing.length ? missing.join(', ') + ' needs a picture link' : 'expected four picture cells';
  }
  const table = viewport + ' four-picture table';
  return missingCells ? table + ': ' + missingCells : 'missing ' + table;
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
  const problems = VIEWPORTS.map(([viewport, caption]) => tableProblem(section, viewport, caption)).filter(Boolean);
  const ui = new Set(uiFiles);
  const reason = rows.filter(row => ui.has(row.filename) || ui.has(row.previous_filename))
    .map(recordingReason).find(Boolean);
  if (reason) {
    const recording = section.some(line => /^(?:GIF|Recording):[ \t]+/.test(line) &&
      artifact(line.slice(line.indexOf(':') + 1).trim(), true));
    const noChange = section.filter(line => line.startsWith('Gesture/transition:'));
    const explanation = noChange.length === 1 &&
      noChange[0].match(/^Gesture\/transition: no gesture\/transition change — (.+)$/)?.[1].trim();
    if (!recording && (!explanation || PLACEHOLDER_REASON.test(explanation) || /[<>]/.test(explanation))) {
      problems.push(reason + ' requires a recording link or an explained no-change declaration');
    }
  }
  return problems;
}
