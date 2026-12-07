import { readFileSync, writeFileSync } from 'node:fs';

// K1 copies each hook independently, so distribute self-contained files.
const source = readFileSync(new URL('./guard-shared.mjs', import.meta.url), 'utf8').trimEnd();
const start = '// BEGIN GENERATED GUARD CODE (node sync-guard-shared.mjs)';
const end = '// END GENERATED GUARD CODE';
for (const name of ['git-guardian', 'secret-read-guard']) {
  const path = new URL(`./${name}.mjs`, import.meta.url);
  const current = readFileSync(path, 'utf8');
  const first = current.indexOf(start);
  const last = current.indexOf(end);
  if (first < 0 || last < first) throw new Error(`Missing generated region in ${name}`);
  const updated = current.slice(0, first) + `${start}\n${source}\n` + current.slice(last);
  if (current === updated) continue;
  if (process.argv.includes('--check')) throw new Error(`Regenerate the shared code in ${name}`);
  writeFileSync(path, updated);
}
