import { createReadStream, readFileSync, realpathSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { Readable } from 'node:stream';
import { isUtf8 } from 'node:buffer';
import * as zlib from 'node:zlib';
import { startedDirectly } from './started-directly.mjs';

export const MAX_SCAN_BYTES = 64 * 1024 * 1024;
export const SCAN_TIMEOUT_MS = 15_000;
// Dashboard custody stages these two generated members under the same dashboard
// ID twice. No other archive member or HTML/JSON path receives this exception.
function generatedDashboardArtifact(abs) {
  if (!abs.startsWith('/') || abs.split('/').some(part => part === '.' || part === '..')) return false;
  const layout = /\/docs\.local\/dashboards\/runtime-\d{8}\/archive-((?:[01]\d|2[0-3])[0-5]\d-20\d{2}-\d{2}-\d{2})(?:-tonight)?\/\1\/(?:page\.html|clips\.json)$/.exec(abs);
  if (!layout) return false;
  try {
    // Resolve every ancestor even when classification starts at a descendant or
    // the file itself. Aliasing the repo root is fine; redirecting its layout is not.
    return realpathSync(abs) === realpathSync(abs.slice(0, layout.index)) + layout[0];
  } catch { return false; }
}
export function encodingMagic(data) {
  const hex = data.subarray(0, 8).toString('hex');
  if (hex.startsWith('7f454c46')) return 'ELF';
  if (/^(cffaedfe|cefaedfe|feedface|feedfacf|cafebabe)/.test(hex)) return 'Mach-O';
  if (data.toString('ascii',0,15) === 'SQLite format 3') return 'SQLite';
  if (hex.startsWith('0061736d')) return 'WebAssembly';
  if (/^(fffe|feff)/.test(hex)) return 'UTF-16-BOM';
  return 'unknown';
}
// Media signatures identify a format, never permission to skip credential checks.
export function mediaMagic(b) {
  const hex = b.subarray(0, 16).toString('hex');
  return hex.startsWith('89504e470d0a1a0a') || hex.startsWith('ffd8ff') ||
    /^(474946383761|474946383961)/.test(hex) ||
    (b.length >= 16 && b.readUInt32BE(0) >= 16 && b.readUInt32BE(0) <= b.length &&
      b.toString('ascii', 4, 8) === 'ftyp' && /^(isom|iso[0-9]|mp4[12]|M4[AV] |qt  |avif|avis|heic|heix|hevc|mif1|msf1|3g[p2])/.test(b.toString('ascii', 8, 12))) ||
    (b.toString('ascii', 0, 4) === 'RIFF' && /WAVE|WEBP|AVI /.test(b.toString('ascii', 8, 12))) ||
    /^(494433|664c6143|4f676753|1a45dfa3)/.test(hex) ||
    // FF FE opens UTF-16 text; its zero bytes hide every credential shape from a raw scan.
    (b.length >= 4 && b[0] === 0xff && b[1] !== 0xfe && (b[1] & 0xe0) === 0xe0 && (b[1] & 6) !== 0);
}
// Media can hold UTF-16 or UTF-32 text (sound tags, or text whose first bytes look
// like media). Decode it in both byte orders from both offsets, then apply every rule.
function wideShapes(data) {
  if (!/(?:[\t\n\r\x20-\x7e]\0{1,3}){4}/.test(data.toString('latin1'))) return [];
  const rules = contentRules();
  return [0, 1].flatMap(start => {
    const little = data.subarray(start, start + ((data.length - start) & ~1));
    return [little, Buffer.from(little).swap16()].flatMap(bytes => {
      const text = bytes.toString('utf16le').replaceAll('\0', '');
      return textShapes(text, rules);
    });
  });
}
function compression(b) {
  const hex = b.subarray(0, 8).toString('hex');
  if (hex.startsWith('1f8b')) return 'gz';
  if (hex.startsWith('28b52ffd')) return 'zst';
  if (/^(504b0304|504b0506|504b0708|fd377a585a00|425a68|377abcaf271c|52617221|04224d18)/.test(hex) ||
      b.toString('ascii', 257, 262) === 'ustar') return 'unsupported';
  return null;
}

// Parse only this policy's strict, single-quoted patterns list; unknown syntax
// fails closed instead of silently omitting a changed publication rule.
function adjacentPatterns() {
  const policy = readFileSync(new URL('../../../../scripts/publish-boundary-policy.yaml', import.meta.url), 'utf8');
  const lines = policy.split('\n');
  const start = lines.indexOf('  credential-adjacent:');
  if (start < 0 || lines[start + 1] !== '    patterns:') throw new Error('scan-policy-error');
  const block = [];
  for (const line of lines.slice(start + 2)) {
    if (/^  \S|^\S/.test(line)) break;
    if (line.trim()) block.push(line);
  }
  if (!block.length) throw new Error('scan-policy-error');
  return block.map((line, i) => {
    const value = /^      - '((?:[^']|'')*)'$/.exec(line)?.[1];
    if (!value) throw new Error('scan-policy-error');
    const source = value.replace(/''/g, "'").replace(/\[:space:\]/g, '\\s').replace(/\[:alnum:\]/g, 'A-Za-z0-9');
    if (/\[:[a-z]+:\]/.test(source)) throw new Error('scan-policy-error');
    return [value === '-----BEGIN [A-Z ]*PRIVATE KEY-----' ? 'private-key' : `credential-adjacent-${i + 1}`, new RegExp(source)];
  });
}
export function contentRules() {
  return [
    ['supabase', /(?<![A-Za-z0-9_])sbp_[0-9a-f]{40}/],
    ['google', /(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{35}/],
    ['github', /(?<![A-Za-z0-9_])gh[pousr]_[0-9A-Za-z]{36}/],
    ['github-pat', /(?<![A-Za-z0-9_])github_pat_[0-9A-Za-z_]{22,}/],
    ['supabase-secret', /(?<![A-Za-z0-9_])sb_secret_[A-Za-z0-9_-]{20,}/],
    ['google-auth-key', /(?<![A-Za-z0-9_.-])AQ\.Ab[A-Za-z0-9_-]{45,}/],
    ['linear', /(?<![A-Za-z0-9_])lin_(?:api|oauth)_[A-Za-z0-9]{32,}/],
    ['notion', /(?<![A-Za-z0-9_])ntn_[A-Za-z0-9]{40,}/],
    ['groq', /(?<![A-Za-z0-9_])gsk_[A-Za-z0-9]{40,}/],
    ['xai', /(?<![A-Za-z0-9_])xai-[A-Za-z0-9]{60,}/],
    ['axiom', /(?<![A-Za-z0-9_])xaat-[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}/],
    ['context7', /(?<![A-Za-z0-9_])ctx7sk-[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}/],
    ['firecrawl', /(?<![A-Za-z0-9_])fc-[0-9a-f]{32}(?![0-9a-f])/],
    ['hugging-face', /(?<![A-Za-z0-9_])hf_[A-Za-z]{34}(?![A-Za-z0-9])/],
    ['npm', /(?<![A-Za-z0-9_])npm_[A-Za-z0-9]{36}(?![A-Za-z0-9])/],
    ['resend', /(?<![A-Za-z0-9_])re_[A-Za-z0-9]{8}_[A-Za-z0-9]{24}(?![A-Za-z0-9])/],
    // Keep the digit run first in the forward search, even for API paths.
    ['telegram-bot', /(?:(?<![A-Za-z0-9_])|(?<=(?<![A-Za-z0-9_])[Bb][Oo][Tt]))\d{8,10}:AA[A-Za-z0-9_-]{33}(?![A-Za-z0-9_-])/],
    ['1password-service', /(?<![A-Za-z0-9_])ops_eyJ[A-Za-z0-9_-]{60,}/],
    ['openai', /(?<![A-Za-z0-9_-])sk-(?:proj-)?[A-Za-z0-9_-]{20,}/],
    ['aws', /(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}/],
    ['slack', /(?<![A-Za-z0-9])xox[abprs]-[0-9A-Za-z-]{10,}/],
    ['generic-assignment', /(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)\s*[:=]\s*['"]?\S{8,}/i],
    ['credential-json-key', /"(?:refresh_token|access_token|private_key|client_secret)"\s*:/i],
    ['jwt', /eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\./],
    ['google-oauth', /ya29\./],
    ['google-oauth-secret', /GOCSPX-|1\/\/0[A-Za-z0-9_-]{30,}/],
    ['stripe', /[sr]k_live_[A-Za-z0-9]{16,}/],
    ['anthropic', /sk-ant-/],
    ['url-credentials', /:\/\/[^/\s:@]+:[^/\s@]+@/],
    ...adjacentPatterns(),
  ];
}
// A session file writes a line break as \n, a terminal log puts a colour code before a word and a link writes signs
// as %3D. Each leaves a letter or a digit right before a key, where no rule looks for one. Undo them for a second read,
// again while a code shows up inside a code (%250A, \u005cn); four rounds are the limit.
const NARROW = /((?:\x1b|\\(?:u001b|x1b|033|e))\[[0-9;?]{0,20}[A-Za-z])|\\(?:u([0-9a-f]{4})|x([0-9a-f]{2})|[nrtbf](?:\\[nrtbf])*)|%([2-7][0-9a-f]|0[9ad])/gi;
const ESCAPES = /((?:\x1b|\\(?:u001b|x1b|033|e))(?:[()](?!\\)[0-~]|\[[0-?]{0,20}[ -/]{0,4}(?!\\)[@-~]))|\\(?:u([0-9a-f]{4})|x([0-9a-f]{2})|[nrtbf](?:\\[nrtbf])*)|%([2-7][0-9a-f]|0[9ad])/gi;
function decode(text, escapes = ESCAPES, join = false) {
  let terminal = false;
  for (let round = 0; round < 4 && /[\\%\x1b]/.test(text); round++) {
    // A replace callback retains every match. Flush output in batches instead,
    // keeping one cursor over the input so even nested escapes stay intact.
    const pieces = [], parts = [];
    let end = 0, match;
    while ((match = escapes.exec(text))) {
      if (match.index > end) parts.push(text.slice(end, match.index));
      const hex = match[2] ?? match[3] ?? match[4];
      if (hex) {
        const code = parseInt(hex, 16);
        parts.push(code > 32 && code < 127 ? String.fromCharCode(code) : ' ');
      } else if (match[1]) {
        terminal = true;
        if (!join) parts.push(' ');
      } else parts.push(' ');
      end = escapes.lastIndex;
      if (parts.length >= 16384) {
        pieces.push(parts.join(''));
        parts.length = 0;
      }
    }
    if (!end) break;
    pieces.push(parts.join(''), text.slice(end));
    text = pieces.join('');
  }
  return { text, terminal };
}
export function unescaped(text) {
  return decode(text).text;
}
function textShapes(text, rules) {
  const { text: plain, terminal } = decode(text);
  const readings = [text];
  if (plain !== text) readings.push(plain);
  // Every narrow terminal code also matches the wider pattern. Only a terminal
  // match can make the readings diverge, including in a later round.
  if (terminal) {
    const narrow = decode(text, NARROW).text;
    if (!readings.includes(narrow)) readings.push(narrow);
    const joined = decode(text, ESCAPES, true).text;
    if (!readings.includes(joined)) readings.push(joined);
  }
  return rules.filter(([, re]) => readings.some(reading => re.test(reading))).map(([name]) => name);
}
export function scanner() {
  const rules = contentRules();
  const chunks = [];
  let bytes = 0;
  return {
    push(buf) {
      bytes += buf.length;
      if (bytes > MAX_SCAN_BYTES) throw new Error('scan-size-limit');
      chunks.push(Buffer.from(buf));
    },
    result() {
      // A whole bounded text catches even unbounded policy spans across chunks.
      const text = Buffer.concat(chunks).toString('latin1');
      return textShapes(text, rules);
    },
  };
}

// Each worker hashes the exact raw bytes it classifies. Decoding is bounded,
// and nested encodings/compressors hold instead of being scanned as raw text.
export async function scanData(data, abs = '', { history = false } = {}) {
  try {
    if (data.length > MAX_SCAN_BYTES) throw new Error('scan-size-limit');
    if (mediaMagic(data)) {
      if (history) return {shapes:['scan-unsupported-encoding']};
      const scan = scanner(); scan.push(data);
      return {shapes:[...new Set([...scan.result(), ...wideShapes(data)])]};
    }
    const format = compression(data);
    if (format === 'unsupported' || /\.(zip|xz|bz2|7z|tar|tgz|taz|br|lz4|rar)$/i.test(abs)) throw new Error('scan-unsupported-decoder');
    if (/\.(gz|zst)$/i.test(abs) && !format) throw new Error('scan-decompression-error');
    if (format) {
      const decoder = format === 'gz' ? zlib.createGunzip() : zlib.createZstdDecompress();
      const decoded = []; let size = 0;
      for await (const buf of Readable.from([data]).pipe(decoder)) {
        size += buf.length;
        if (size > MAX_SCAN_BYTES) { decoder.destroy(); throw new Error('scan-size-limit'); }
        decoded.push(buf);
      }
      data = Buffer.concat(decoded);
      if (compression(data)) throw new Error('scan-unsupported-decoder');
    }
    const encoded = data.toString('ascii').trim();
    if ((encoded.length >= 32 && encoded.length % 4 === 0 && /^[A-Za-z0-9+/]+={0,2}$/.test(encoded) &&
        Buffer.from(encoded,'base64').toString('base64') === encoded) || data.includes(0) || !isUtf8(data)) {
      return {shapes:['scan-unsupported-encoding'],magic:encodingMagic(data)};
    }
    const scan = scanner(); scan.push(data);
    const shapes = scan.result();
    // Waive only the heuristic on plain generated source. Provider/policy rules,
    // history, media, decoders and all fail-closed bounds retain their behavior.
    return {shapes: !history && !format && generatedDashboardArtifact(abs)
      ? shapes.filter(name => name !== 'generic-assignment') : shapes};
  } catch (error) {
    const safe = new Set(['scan-size-limit','scan-policy-error','scan-unsupported-decoder']);
    return {shapes:[safe.has(error.message) ? error.message : 'scan-decompression-error']};
  }
}
export async function scanFile(abs) {
  let result, sha256, magic, bytes = 0;
  try {
    if (/\.(zip|xz|bz2|7z|tar|tgz|taz|br|lz4|rar)$/i.test(abs)) throw new Error('scan-unsupported-decoder');
    const chunks = [], hash = createHash('sha256');
    for await (const buf of createReadStream(abs, {highWaterMark: 64 * 1024})) {
      bytes += buf.length;
      hash.update(buf);
      if (bytes > MAX_SCAN_BYTES) throw new Error('scan-size-limit');
      chunks.push(buf);
    }
    sha256 = hash.digest('hex');
    {
      const receipt = await scanData(Buffer.concat(chunks), abs);
      result = receipt.shapes; magic = receipt.magic;
    }
  } catch (error) {
    const safe = new Set(['scan-size-limit', 'scan-unreadable', 'scan-policy-error', 'scan-unsupported-decoder', 'scan-unsupported-encoding']);
    result = [safe.has(error.message) ? error.message : 'scan-decompression-error'];
  }
  return { shapes: result, sha256, bytes, magic };
}
if (startedDirectly(import.meta.url)) process.stdout.write(JSON.stringify(await scanFile(process.argv[2])));
