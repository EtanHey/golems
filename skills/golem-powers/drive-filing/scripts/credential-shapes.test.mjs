import { registerFixtureCleanup } from "./rollup-test-parts/common.mjs";
registerFixtureCleanup();
import { test, expect } from 'bun:test';
import { gzipSync, zstdCompressSync } from 'node:zlib';
import { chmodSync, readFileSync } from 'node:fs';
import { classify } from './classify.mjs';
import { contentShapes, isCredentialFile, isCredentialDir } from './rollup.mjs';
import { fixture, plan, rollup, join, spawnSync } from './rollup-test-parts/common.mjs';

const mp4 = readFileSync(new URL('./fixtures/synthetic-video.mp4', import.meta.url));
const value = ['gh', 'p_', 'A'.repeat(36)].join('');
test('word-bearing files require content proof; package directories are exempt', () => {
  for (const name of ['js-tokens', 'tokenlayer', 'brief0026-secret-1.wav.mp4', 'tokenlayer-2026.jsonl.zst']) {
    expect(isCredentialFile(name)).toBe(true);
    expect(isCredentialDir(name)).toBe(true);
    expect(isCredentialDir(name, true)).toBe(false);
  }
  const repo = fixture({
    '2026-01-01-run/node_modules/js-tokens/index.js': 'module.exports = {};',
    '2026-01-01-run/brief0026-secret-1.wav.mp4': mp4,
    '2026-01-01-run/tokenlayer-2026.jsonl.zst': zstdCompressSync('clean text'),
  });
  expect(plan(repo).held).toEqual([]);
});
test.each(['.env.local', 'auth.json', 'id_ed25519', 'archive.p12', 'vault.kdbx', 'client_secret.json'])('%s holds the whole run', name => {
  const repo = fixture({ [`2026-01-01-run/${name}`]: 'x', '2026-01-01-run/readme.md': 'clean' });
  expect(plan(repo).held).toHaveLength(1);
  expect(plan(repo).upload).toEqual([]);
});
test.each([['gz', gzipSync], ['zst', zstdCompressSync]])('decompressed %s content holds without leaking values', (ext, compress) => {
  const repo = fixture({ [`2026-01-01-run/notes.jsonl.${ext}`]: compress(`GITHUB_TOKEN=${value}`) });
  const p = plan(repo);
  expect(p.held).toHaveLength(1);
  expect(p.held[0].content.some(c => c.shape === 'credential-adjacent-1')).toBe(true);
  expect(p.upload).toEqual([]);
  expect(JSON.stringify(p)).not.toContain(value);
  expect(rollup(repo).stdout).not.toContain(value);
});
test('unreadable member holds with a safe named reason', () => {
  const repo = fixture({ '2026-01-01-run/notes.txt': 'clean' });
  chmodSync(join(repo, 'docs.local/2026-01-01-run/notes.txt'), 0);
  const p = plan(repo);
  expect(p.held[0].content).toContainEqual({path:'docs.local/2026-01-01-run/notes.txt', shape:'scan-unreadable'});
  expect(p.upload).toEqual([]);
});
test('corrupt compressed input fails closed', () => {
  const repo = fixture({ '2026-01-01-run/notes.zst': 'broken' });
  expect(plan(repo).held[0].content[0].shape).toBe('scan-decompression-error');
});
test('binary non-media cannot bypass content scanning with a NUL', () => {
  const repo = fixture({ '2026-01-01-run/notes.bin': `\0GITHUB_TOKEN=${value}` });
  expect(plan(repo).upload).toEqual([]);
});

test.each([
  ['little-endian', Buffer.from(`\ufeffGITHUB_TOKEN=${value}`, 'utf16le')],
  ['big-endian', Buffer.from(`\ufeffGITHUB_TOKEN=${value}`, 'utf16le').swap16()],
  ['little-endian without a credential', Buffer.from('\ufeffplain notes', 'utf16le')],
])('UTF-16 text with a byte order mark holds: %s', (_order, content) => {
  const repo = fixture({ '2026-01-01-run/notes.txt': content });
  expect(classify(join(repo, 'docs.local/2026-01-01-run')).reasons).toEqual({ 'scan-unsupported-encoding': 1 });
  expect(plan(repo).upload).toEqual([]);
});
const wide = (text, bytes) => Buffer.concat([...text].map(c => bytes(c.charCodeAt(0))));
test.each([
  ['UTF-16 text that opens like an MP3 frame', Buffer.from(`\ufbffGITHUB_TOKEN=${value}`, 'utf16le')],
  ['an MP3 tag in little-endian UTF-16', Buffer.concat([Buffer.from('ID3\x03\0\0\0\0\x01\0COMM', 'latin1'), Buffer.from(`\ufeff${value}`, 'utf16le')])],
  ['an MP3 tag in big-endian UTF-16', Buffer.concat([Buffer.from('ID3\x03\0\0\0\0\x01\0COMM', 'latin1'), Buffer.from(`\ufeff${value}`, 'utf16le').swap16()])],
  ['a big-endian tag after a letter outside ASCII', Buffer.concat([Buffer.from('ID3\x03\0\0\0\0\x01\0COMM', 'latin1'), Buffer.from(`\u0141${value}\u0141`, 'utf16le').swap16()])],
  ['a little-endian tag at an odd offset after a letter outside ASCII', Buffer.concat([Buffer.from('ID3\x03\0\0\0\0\x01\0COM', 'latin1'), Buffer.from(`\u4167${value}\u6741`, 'utf16le')])],
  ['a JPEG note in UTF-32', Buffer.concat([Buffer.from('ffd8ffe1', 'hex'), wide(` ${value} `, c => Buffer.from([c, 0, 0, 0]))])],
])('a credential in wide text inside media holds: %s', (_kind, content) => {
  const repo = fixture({ '2026-01-01-run/clip.mp3': content });
  expect(classify(join(repo, 'docs.local/2026-01-01-run')).reasons).toHaveProperty('github', 1);
  expect(plan(repo).upload).toEqual([]);
});
test('escaped keys in wide media tags hold', async () => {
  const { scanData } = await import('./scan-content.mjs');
  for (const code of ['\\u003d', '\\n', '\x1b[32m']) {
    const text = 'name' + code + value;
    for (const tag of [Buffer.from(text, 'utf16le'), wide(text, c => Buffer.from([0, 0, 0, c]))]) {
      expect((await scanData(Buffer.concat([Buffer.from('ID3'), tag]))).shapes).toContain('github');
    }
  }
});
test('the shortest credential shape in a UTF-16 tag holds', () => {
  const content = Buffer.concat([Buffer.from('ID3\x03\0\0\0\0\x01\0COMM', 'latin1'), Buffer.from('ya' + '29.', 'utf16le')]);
  expect(plan(fixture({ '2026-01-01-run/clip.mp3': content })).upload).toEqual([]);
});
test('an MP3 with clean UTF-16 tags stays clear', () => {
  const content = Buffer.concat([Buffer.from('ID3\x03\0\0\0\0\x01\0TIT2', 'latin1'), Buffer.from('\ufeffA plain song title', 'utf16le')]);
  expect(plan(fixture({ '2026-01-01-run/clip.mp3': content })).held).toEqual([]);
});
test.each(['fb', 'fa', 'f3', 'f2'])('MP3 frame header ff%s still counts as sound and is scanned', header => {
  const frame = Buffer.concat([Buffer.from(`ff${header}9064`, 'hex'), Buffer.alloc(64)]);
  expect(plan(fixture({ '2026-01-01-run/clip.mp3': frame })).held).toEqual([]);
  expect(plan(fixture({ '2026-01-01-run/clip.mp3': Buffer.concat([frame, Buffer.from(value)]) })).upload).toEqual([]);
});
test('documented basename rules match the canonical policy', async () => {
  const { credentialNames } = await import('./credential-policy.mjs');
  const doc = readFileSync(new URL('../SKILL.md', import.meta.url), 'utf8');
  const block = doc.split('<!-- credential-names:start -->')[1].split('<!-- credential-names:end -->')[0];
  expect([...block.matchAll(/`([^`]+)`/g)].map(m => m[1])).toEqual(credentialNames);
  for (const name of ['.env.example', '.env.sample']) expect(isCredentialFile(name)).toBe(false);
});
test('oversized decompressed stream holds', () => {
  const repo = fixture({ '2026-01-01-run/notes.gz': gzipSync(Buffer.alloc(65 * 1024 * 1024, 32)) });
  expect(plan(repo).held[0].content[0].shape).toBe('scan-size-limit');
});
test('full-folder classification counts files and named holds', async () => {
  const { classify } = await import('./classify.mjs');
  const repo = fixture({ 'node_modules/js-tokens/index.js': 'clean', 'brief0026-secret-1.wav.mp4': mp4, 'notes.jsonl.zst': zstdCompressSync(`GITHUB_TOKEN=${value}`) });
  const report = classify(join(repo, 'docs.local'));
  expect(report.files).toBe(3);
  expect(report.heldMembers).toBe(1);
  expect(report.reasons['credential-adjacent-1']).toBe(1);
  expect(JSON.stringify(report)).not.toContain(value);
});
test('expired budget and worker timeout fail closed', () => {
  const repo = fixture({ '2026-01-01-run/notes.txt': 'clean' });
  const file = join(repo, 'docs.local/2026-01-01-run/notes.txt');
  expect(contentShapes(file, 0)).toEqual(['scan-run-time-limit']);
  expect(contentShapes(file, 1)).toEqual(['scan-run-time-limit']);
});

test('Node CLI classifies actual zstd bytes read-only', () => {
  const repo = fixture({ 'notes.jsonl.zst': zstdCompressSync(`GITHUB_TOKEN=${value}`) });
  const result = spawnSync('node', [new URL('./classify.mjs', import.meta.url).pathname, join(repo, 'docs.local')], {encoding:'utf8'});
  expect(result.status).toBe(0);
  const report = JSON.parse(result.stdout)[0];
  expect(report.heldMembers).toBe(1);
  expect(report.reasons['credential-adjacent-1']).toBe(1);
  expect(result.stdout).not.toContain(value);
});
test('canonical shapes and suspicious word names remain guarded', async () => {
  const { credentialNames } = await import('./credential-policy.mjs');
  for (const glob of credentialNames) expect(isCredentialFile(glob.replaceAll('*', 'prod'))).toBe(true);
  for (const name of ['credentials.txt', 'prod-env.json', 'app-env.yml', 'staging_env', 'api-token.json', 'github_token_tokenizer.txt', 'app-secrets.yml', '2026-02-21-auth.json']) {
    expect(isCredentialFile(name)).toBe(true);
  }
});

// Invented values in each service's own form, joined here so that no whole one stands in this file.
const mixed = n => 'aB3dE5gH7jK9mN2pQ4rS6tU8vW'.repeat(4).slice(0, n), hex = n => '3f9a1c7e5b2d8046'.repeat(3).slice(0, n);
const uuid = [hex(8), hex(4), hex(4), hex(4), hex(12)].join('-');
const forms = [
  ['supabase-secret', 'sb_sec' + 'ret_', mixed(31)], ['google-auth-key', 'AQ' + '.Ab', mixed(48)], ['linear', 'lin' + '_api_', mixed(40)],
  ['notion', 'nt' + 'n_', mixed(46)], ['groq', 'gs' + 'k_', mixed(52)], ['xai', 'xa' + 'i-', mixed(80)], ['axiom', 'xa' + 'at-', uuid],
  ['context7', 'ctx' + '7sk-', uuid], ['firecrawl', 'f' + 'c-', hex(32)], ['hugging-face', 'h' + 'f_', mixed(80).replace(/\d/g, '').slice(0, 34)],
  ['npm', 'np' + 'm_', mixed(36)], ['resend', 'r' + 'e_', mixed(8) + '_' + mixed(24)], ['telegram-bot', '8123456789' + ':AA', mixed(33)],
  ['1password-service', 'op' + 's_eyJ', mixed(90)],
];
test('Telegram API paths accept only a separate bot prefix', async () => {
  const { scanData } = await import('./scan-content.mjs');
  const key = '8123456789' + ':AA' + mixed(33);
  for (const prefix of ['bot', 'BoT', 'BOT', 'robot', 'x', 'bot1', '1']) {
    const url = 'https://api.telegram.org/' + prefix + key + '/getMe';
    expect((await scanData(Buffer.from(url))).shapes).toEqual(/^bot$/i.test(prefix) ? ['telegram-bot'] : []);
  }
});
test.each(forms)('a %s key alone in a text holds under its own name', async (rule, start, rest) => {
  const { scanData } = await import('./scan-content.mjs');
  for (const text of [`see ${start}${rest} here`, `"${start}${rest}"`, `${start}${rest}`]) expect((await scanData(Buffer.from(text), 'notes.md')).shapes).toEqual([rule]);
});
test.each(forms)('a %s key cut short, or its start inside another word, stays clear', async (rule, start, rest) => {
  const { scanData } = await import('./scan-content.mjs');
  for (const text of [`the form begins with ${start}`, `see ${start}${rest.slice(0, 12)} here`, `x${start}${rest}`]) expect((await scanData(Buffer.from(text), 'notes.md')).shapes).toEqual([]);
});

const before = [['github', 'gh' + 'p_', mixed(36)], ['google', 'AI' + 'za', mixed(35)], ['aws', 'AK' + 'IA', 'QZ3X5V7T2R4P6N8M'], ['supabase', 'sb' + 'p_', hex(40)]];
test('terminal character sets and private or intermediate codes separate keys', async () => {
  const { scanData } = await import('./scan-content.mjs');
  for (const esc of ['\x1b', '\\u001b', '\\x1b', '\\033', '\\e']) {
    for (const suffix of ['(B', ')B', '[>4;2m', '[0 q']) {
      expect((await scanData(Buffer.from('x' + esc + suffix + value))).shapes).toContain('github');
    }
  }
});
const wrapped = {
  'a line break in a session file': k => JSON.stringify({ text: `first\n${k}\nlast` }),
  'a line break written twice over': k => JSON.stringify({ text: JSON.stringify({ text: `first\n${k}\nlast` }) }),
  'a tab in a session file': k => JSON.stringify({ text: `name\t${k}` }),
  'a colour code in a log': k => `\x1b[32m${k}\x1b[0m`,
  'a colour code in a session file': k => JSON.stringify({ text: `\x1b[1;32m${k}\x1b[0m` }),
  'an equals sign written as a code': k => `{"text":"NAME\\u003d${k}"}`,
  'a line break in a link': k => `https://example.org/?q=a%0A${k}`,
  'a line break in a link inside a link': k => `https://example.org/?q=a%250A${k}`,
  'a line break whose backslash is a code': k => `{"text":"first\\u005cn${k}"}`,
  'a session line break in a link': k => `https://example.org/?q=first%5Cn${k}`,
};
test('a key spanning a decoded piece boundary holds', async () => {
  const { scanData } = await import('./scan-content.mjs');
  // The first 16,383 spaces and two literal letters fill the output batch
  // when the next letter is decoded. The following code appears on round two.
  const prefix = '%20'.repeat(16383);
  const text = prefix + value.slice(0, 2) + '%70%5Cu001b[32m' + value.slice(3);
  expect((await scanData(Buffer.from(text))).shapes).toContain('github');
});
test('a highlighted part of a key still holds', async () => {
  const { scanData } = await import('./scan-content.mjs');
  for (const esc of ['\x1b', '\\u001b', '\\x1b', '\\033', '\\e']) {
    const line = value.slice(0, 2) + esc + '[32m' + value.slice(2, 12) + esc + '[0m' + value.slice(12);
    expect((await scanData(Buffer.from(line))).shapes).toContain('github');
  }
  expect((await scanData(Buffer.from(value.slice(0, 2) + '\\n' + value.slice(2)))).shapes).toEqual([]);
});
test.each(Object.entries(wrapped))('a key right after %s holds', async (_, wrap) => {
  const { scanData } = await import('./scan-content.mjs');
  for (const [rule, start, rest] of [...before, ...forms]) expect((await scanData(Buffer.from(wrap(start + rest)), 'session.jsonl')).shapes).toContain(rule);
});
test('keys behind different codes in one text all hold', async () => {
  const { scanData } = await import('./scan-content.mjs');
  const [github, google, , supabase] = before.map(([, start, rest]) => start + rest);
  const text = `first\\n${github} \x1b[32mok${'\x1b[0m'}${google} https://example.org/?q=a%0A${supabase}`;
  expect((await scanData(Buffer.from(text), 'notes.md')).shapes).toEqual(expect.arrayContaining(['github', 'google', 'supabase']));
});
test('a key behind a code holds inside a packed log', async () => {
  const { scanData } = await import('./scan-content.mjs');
  const [, start, rest] = before[0];
  expect((await scanData(gzipSync(JSON.stringify({ text: `first\n${start}${rest}` })), 'run.log.gz')).shapes).toContain('github');
});
test.each(Object.entries(wrapped))('a key cut short after %s stays clear', async (_, wrap) => {
  const { scanData } = await import('./scan-content.mjs');
  for (const [, start, rest] of [...before, ...forms]) expect((await scanData(Buffer.from(wrap(start + rest.slice(0, 8))), 'session.jsonl')).shapes).toEqual([]);
});
