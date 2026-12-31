// Render the generated owner icons (owner colour + monogram) for job apps whose owner has no app icon.
//   node launchd/icons/make-icons.mjs        # writes launchd/icons/<owner>.svg and .png (256 px, needs rsvg-convert)
// The PNGs are committed; the builder scales them to 128 px. Rerun after editing OWNERS.
import { execFileSync } from 'node:child_process';
import { realpathSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
export const OWNERS = {
  orchestrator: { top: '#6366F1', bottom: '#312E81', text: 'O' },
  tailnet: { top: '#14B8A6', bottom: '#134E4A', text: 'TN' },
  narrationlayer: { top: '#FB923C', bottom: '#9A3412', text: 'N' },
  mcplayer: { top: '#C084FC', bottom: '#581C87', text: 'M' },
  tokenlayer: { top: '#4ADE80', bottom: '#14532D', text: 'T' },
  cmuxlayer: { top: '#38BDF8', bottom: '#0C4A6E', text: 'C' },
  jobradarcoach: { top: '#FB7185', bottom: '#881337', text: 'J' },
};

export function svg({ top, bottom, text }) {
  const size = text.length > 1 ? 104 : 136;
  // macOS-style tile: 10% margin, rounded corners, vertical gradient, soft top highlight, white monogram.
  return `<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${top}"/><stop offset="1" stop-color="${bottom}"/></linearGradient>
    <linearGradient id="h" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFFFFF" stop-opacity="0.28"/><stop offset="1" stop-color="#FFFFFF" stop-opacity="0"/></linearGradient>
  </defs>
  <rect x="26" y="26" width="204" height="204" rx="46" fill="url(#g)"/>
  <rect x="26" y="26" width="204" height="102" rx="46" fill="url(#h)"/>
  <rect x="26.5" y="26.5" width="203" height="203" rx="45.5" fill="none" stroke="#000000" stroke-opacity="0.18"/>
  <text x="128" y="128" dy="0.35em" text-anchor="middle" font-family="Helvetica Neue, Helvetica, Arial, sans-serif" font-weight="700" font-size="${size}" fill="#FFFFFF">${text}</text>
</svg>
`;
}

function isMain() {
  if (!process.argv[1]) return false;
  try { return realpathSync(process.argv[1]) === fileURLToPath(import.meta.url); }
  catch { return false; }
}

if (isMain()) {
  for (const [owner, spec] of Object.entries(OWNERS)) {
    const source = path.join(here, `${owner}.svg`);
    writeFileSync(source, svg(spec));
    execFileSync('rsvg-convert', ['-w', '256', '-h', '256', source, '-o', path.join(here, `${owner}.png`)]);
    console.log(`${owner}.png`);
  }
}
