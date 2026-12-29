#!/usr/bin/env node
// Does a stalker run folder's receipt still prove its text files? Local and offline.
// The receipt is written by scripts/stalker/stalker-complete-run.mjs (shape: artifactHashes).
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { basename, join, resolve } from 'node:path';

const runDir = resolve(process.argv[2] ?? '');
const sha256 = name => createHash('sha256').update(readFileSync(join(runDir, name))).digest('hex');

try {
  const receipt = JSON.parse(readFileSync(join(runDir, '.stalker-completion.json'), 'utf8'));
  if (receipt.runName !== basename(runDir)) throw new Error('it belongs to another run');
  // Both are written after the text is finished; `published` only awaits the video clean-up.
  if (!['published', 'complete'].includes(receipt.status)) throw new Error(`status is ${receipt.status}`);
  for (const key of ['transcript', 'gems', 'digest']) {
    if (sha256(`${key}.md`) !== receipt.artifacts?.[key]) throw new Error(`${key}.md changed after it was written`);
  }
  console.log('RECEIPT OK');
} catch (error) {
  console.log(`NO RECEIPT: ${error.message}`);
  process.exitCode = 1;
}
