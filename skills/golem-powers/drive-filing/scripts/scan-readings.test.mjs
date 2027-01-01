import { test, expect } from 'bun:test';
import { contentRules, scanData } from './scan-content.mjs';

const key = ['gh', 'p_', 'A'.repeat(36)].join('');
const bot = '8123456789' + ':AA' + 'Ab1'.repeat(11);
const hold = async (text, name = 'github') => {
  expect((await scanData(Buffer.from(text))).shapes).toContain(name);
};

test('escaped bracket before a newline holds', () => hold('{"text":"\\u001b[\\n' + key + '"}'));
test('escaped parenthesis before a newline holds', () => hold('{"text":"\\u001b(\\n' + key + '"}'));
test('raw bracket code before a newline holds', () => hold('\x1b[\\n' + key));
test('raw parenthesis code before a newline holds', () => hold('\x1b(\\n' + key));
test('unfinished parameters before a newline hold', () => hold('{"text":"\\u001b[1;\\n' + key + '"}'));
test('unfinished code before a Unicode newline holds', () => hold('{"text":"\\u001b[\\u000a' + key + '"}'));
test('unfinished code before a hex letter holds', () => hold('{"text":"\\u001b[\\x67' + key.slice(1) + '"}'));
test('unfinished code before a percent newline holds', () => hold('x\x1b[%0A' + key));
test('unfinished code before a bot key holds', () => hold('{"t":"\\u001b[\\n' + bot + '"}', 'telegram-bot'));

test('wide media tags retain the narrow reading', async () => {
  const text = 'x\x1b[%0A' + key;
  for (const tag of [Buffer.from(text, 'utf16le'), Buffer.from([...text].flatMap(c => [0, 0, 0, c.charCodeAt(0)]))]) {
    expect((await scanData(Buffer.concat([Buffer.from('ID3'), tag]))).shapes).toContain('github');
  }
});

// Keep the original four-round replace independent of the batched decoder.
function originalReading(text) {
  const escapes = /(?:\x1b|\\(?:u001b|x1b|033|e))\[[0-9;?]{0,20}[A-Za-z]|\\(?:u([0-9a-f]{4})|x([0-9a-f]{2})|[nrtbf](?:\\[nrtbf])*)|%([2-7][0-9a-f]|0[9ad])/gi;
  for (let i = 0; i < 4; i++) {
    const next = text.replace(escapes, (_, u, x, percent) => {
      const code = parseInt(u ?? x ?? percent ?? '20', 16);
      return code > 32 && code < 127 ? String.fromCharCode(code) : ' ';
    });
    if (next === text) break;
    text = next;
  }
  return text;
}

test('generated texts retain every original shape', async () => {
  let seed = 319;
  const pick = n => Math.floor(((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 2 ** 32) * n);
  const parts = ['\x1b[', '\x1b(', '\\u001b[1;', '\x1b[32m', '\\e[0m', '\\n', '\\u000a', '\\x20', '%0A', '%250A', 'word', ' '];
  const rules = contentRules();
  for (let i = 0; i < 4096; i++) {
    const pieces = Array.from({ length: 1 + pick(4) }, () => parts[pick(parts.length)]);
    pieces.splice(pick(pieces.length + 1), 0, pick(2) ? key : bot);
    const text = pieces.join('');
    const plain = originalReading(text);
    const { shapes } = await scanData(Buffer.from(text));
    for (const [name, re] of rules) {
      if (re.test(text) || re.test(plain)) expect(shapes).toContain(name);
    }
  }
});
