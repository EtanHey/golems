#!/usr/bin/env node
// Conventional Bats blocks and helpers with a closing brace at column zero.
// Only inspect top-level lists. Nested shell programs and case arms are opaque.
import { readFileSync, realpathSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

export function parts(source) {
  return Array.from(source.matchAll(/^load ['"]?([\w-]+-parts\/[\w.-]+\.bash)['"]?\s*$/gm), m => m[1]);
}

// Mask quoted arguments before looking for operators. Keep physical line
// numbers even across quoted scripts, continuations and here-documents.
function* commands(source) {
  const lines = source.split('\n');
  let code = '', quote = '', start = 1;
  const documents = [];
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (documents.length) {
      if (line.replace(/^\t+/, '') === documents[0]) documents.shift();
      continue;
    }
    if (!code && !quote) start = i + 1;
    let continued = false;
    for (let j = 0; j < line.length; j++) {
      const c = line[j];
      if (c === '\\' && quote !== "'") {
        if (++j === line.length) continued = true;
        else code += 'x';
      } else if (quote) {
        if (c === quote) quote = '';
      } else if (c === '"' || c === "'") {
        quote = c;
        code += 'x';
      } else if (c === '#' && (j === 0 || /\s/.test(line[j - 1]))) {
        if (code.trim() && /^# dead-assert:\s*\S/.test(line.slice(j))) code = ':';
        break;
      } else {
        if (c === '<' && line[j - 1] !== '<') {
          const doc = line.slice(j).match(/^<<-?\s*['"]?([\w-]+)/);
          if (doc) documents.push(doc[1]);
        }
        code += c;
      }
    }
    if (quote || continued) continue;
    code = code.trim().replace(/\[\[\s.*?\s\]\]/g, '[[ ]]');
    if (/(&&|\|\|)$/.test(code)) {
      code += ' ';
      continue;
    }
    if (code) yield [start, code];
    code = '';
  }
}

export function deadAssertions(source) {
  const hits = new Set();
  let inside = false, condition = false, pending;
  for (const [line, code] of commands(source)) {
    if (/^(?:@test\b.*|(?:function\s+)?\w+\s*\(\)|function\s+\w+)\s*\{$/.test(code)) {
      inside = true;
      condition = false;
      pending = undefined;
      continue;
    }
    if (code === '}') inside = false;
    if (!inside) continue;
    for (const part of code.split(';')) {
      const cmd = part.trim();
      if (!cmd) continue;
      if (pending) hits.add(pending);
      pending = undefined;
      if (/^(if|elif|while|until)\b/.test(cmd)) condition = true;
      if (/^(then|do)\b/.test(cmd)) condition = false;
      if (condition || /^(run\b|\(|\w+\))|\|\||\$\(/.test(cmd)) continue;
      // Conditional actions (setting a flag, skipping or leaving a loop)
      // aren't assertions. A predicate followed by an unknown action is ambiguous.
      if (/&&\s*(?:(?:skip|break|continue|exit|return)\b|\w+=)/.test(cmd)) continue;
      if (/^\[.*\]\s*&&\s*(?!\s|\[|!|grep\b|test\b|assert)/.test(cmd)) continue;
      if (/^(!\s|\[\[ )|&&/.test(cmd)) pending = line;
    }
  }
  return [...hits];
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  const { run, skip } = JSON.parse(readFileSync('scripts/ci/bats-suites.json', 'utf8'));
  const files = new Set([...run, ...Object.keys(skip)]);
  for (const file of files) {
    const path = 'scripts/tests/' + file;
    const source = readFileSync(path, 'utf8');
    for (const part of parts(source)) files.add(part);
    for (const line of deadAssertions(source)) {
      console.error(path + ':' + line + ': non-final assertion needs || return 1');
      process.exitCode = 1;
    }
  }
}
