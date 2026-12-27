import { existsSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { baseRowsAt, parseRows } from './table.mjs';

const liveIds = new Set(['live-tier-freshness', 'ruleset-strict']);
const ciIds = doc => doc.rows.filter(row => row.runner === 'ci').map(row => row.id);

// JSON.parse keeps only the last occurrence of a key. Count object members in
// the valid input and the parsed tree, including escaped spellings of a key.
export function parseMeasurement(text) {
  let members = 0;
  const value = JSON.parse(text, function (key, item) {
    if (item && typeof item === 'object' && !Array.isArray(item)) members += Object.keys(item).length;
    return item;
  });
  const separators = text.replace(/"(?:[^"\\]|\\.)*"/g, '').split(':').length - 1;
  if (members !== separators) throw new Error('MISSING: duplicate measurement key');
  return value;
}

function checked(doc, sha, ids, source) {
  if (!sha || doc?.head_sha !== sha || doc.runner !== 'ci' ||
      !doc.results || typeof doc.results !== 'object' || Array.isArray(doc.results))
    throw new Error('MISSING: invalid ' + source + ' measurement for ' + sha);
  for (const id of Object.keys(doc.results)) {
    if (!ids.includes(id)) throw new Error('MISSING: unexpected ' + source + ' row ' + id);
  }
  return doc.results;
}

// `secondIds` are the head rows the base machine measured (PRs only). Each file may hold only its
// own rows, and the three sets never overlap, so no row can come from the wrong or from two files.
export function joinResults({ rows, head, fixed, second = null, secondIds = [], live, base, baseRows, baseline }) {
  if (baseRows) {
    // The file is required and holds numeric rows only: a pass/fail base value decides nothing.
    // The table decides how to handle an absent base value.
    checked(baseline, base, baseRows.rows.filter(row => row.runner === 'ci' && row.direction !== 'pass').map(row => row.id), 'base');
  } else if (baseline) throw new Error('unexpected baseline without base rows');

  const ids = ciIds(rows);
  const results = {
    ...checked(fixed, head, ids.filter(id => !liveIds.has(id) && !secondIds.includes(id)), 'head'),
    ...(second || secondIds.length ? checked(second, head, ids.filter(id => !liveIds.has(id) && secondIds.includes(id)), 'second head') : {}),
    ...checked(live, head, ids.filter(id => liveIds.has(id)), 'live'),
  };
  // Leave absent values out so table.mjs publishes MISSING and the schedule
  // sees the same failing row IDs as before.
  for (const id of ids)
    if (!Object.hasOwn(results, id)) console.error('MISSING: ' + id);
  return { head_sha: head, runner: 'ci', results };
}

if (process.argv[1] && existsSync(process.argv[1]) && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) {
  const { RUNNER_TEMP: dir, HEAD_SHA: head, BASE_SHA: base, NO_ROWS, GITHUB_EVENT_NAME, RATCHET_BASE_JOB_ROWS } = process.env;
  const read = path => parseMeasurement(readFileSync(join(dir, path), 'utf8'));
  const path = 'scripts/ratchet/rows.json';
  const rows = parseRows(JSON.parse(readFileSync(path, 'utf8')));
  const pr = GITHUB_EVENT_NAME === 'pull_request';
  const baseRows = pr ? baseRowsAt(path, base) : null;
  if (pr && (NO_ROWS === 'true') !== (baseRows === null)) throw new Error('base row file disagrees with measurement');
  if (pr && !RATCHET_BASE_JOB_ROWS) throw new Error('MISSING: RATCHET_BASE_JOB_ROWS');
  const joined = joinResults({
    rows, head, fixed: read('head/results.json'), live: read('live.json'),
    second: pr ? read('second/second.json') : null, secondIds: pr ? RATCHET_BASE_JOB_ROWS.split(',') : [],
    base, baseRows, baseline: baseRows ? read('base/baseline.json') : null,
  });
  writeFileSync(join(dir, 'results.json'), JSON.stringify(joined));
}
