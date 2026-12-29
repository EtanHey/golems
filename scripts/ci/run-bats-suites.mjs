#!/usr/bin/env node
// The manifest is both the coverage contract and the runner's input.
import { readdirSync, readFileSync } from 'node:fs';
import { checkManifest, runLanes } from './run-lanes.mjs';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../../', import.meta.url));
const { run, skip, parallel = [], quiet = {}, quietLanes, pairOnly = [], alone = {}, seconds = {} } =
  JSON.parse(readFileSync(new URL('./bats-suites.json', import.meta.url)));
const suites = readdirSync(`${root}/scripts/tests`).filter(name => name.endsWith('.bats')).sort();
const errors = [];
if (!Array.isArray(run) || !skip || typeof skip !== 'object' || Array.isArray(skip)) {
  throw new Error('Expected run array and skip object');
}
const listed = [...run, ...Object.keys(skip)];
if (!Array.isArray(parallel)) throw new Error('Expected parallel array');
if (!Array.isArray(pairOnly)) throw new Error('Expected pairOnly array');
for (const name of pairOnly) {
  if (typeof name !== 'string' || !Object.hasOwn(quiet, name)) errors.push('Invalid pairOnly suite: ' + name);
}
for (const name of parallel) {
  if (!run.includes(name) || Object.hasOwn(quiet, name) || Object.hasOwn(alone, name)) errors.push('Invalid parallel suite: ' + name);
}
for (const name of [...Object.keys(quiet), ...Object.keys(alone), ...Object.keys(seconds)]) {
  if (!run.includes(name)) errors.push('Unknown schedule entry: ' + name);
}
for (const name of suites) {
  if (!listed.includes(name)) errors.push(`Uncovered suite: ${name}`);
}
for (const name of listed) {
  if (!suites.includes(name)) errors.push(`Unknown suite: ${name}`);
  if (listed.indexOf(name) !== listed.lastIndexOf(name)) errors.push(`Duplicate suite: ${name}`);
}
for (const [name, reason] of Object.entries(skip)) {
  if (typeof reason !== 'string' || !reason.trim() || /[\r\n]/.test(reason)) {
    errors.push(`Skip needs a one-line reason: ${name}`);
  }
}
if (errors.length) {
  console.error(errors.join('\n'));
  process.exit(1);
}
console.log(`Bats coverage: ${run.length} run, ${Object.keys(skip).length} explicitly skipped`);
for (const [name, reason] of Object.entries(skip)) console.log(`SKIP ${name}: ${reason}`);
// Until a new suite is reviewed, keep it out of the parallel pool.
const manifest = {
  quietLanes,
  timeoutSeconds: 180,
  ownHome: false,
  units: run.map(name => {
    const isolation = {};
    if (Object.hasOwn(quiet, name)) isolation.quiet = quiet[name];
    if (pairOnly.includes(name)) isolation.pairOnly = true;
    if (Object.hasOwn(alone, name)) isolation.alone = alone[name];
    if (!parallel.includes(name) && !Object.hasOwn(quiet, name) && !Object.hasOwn(alone, name))
      isolation.alone = 'Awaiting isolation review';
    return {
      name, command: ['bats', '--tap', 'scripts/tests/' + name],
      seconds: Object.hasOwn(seconds, name) ? seconds[name] : 0,
      ...isolation,
    };
  }),
};
checkManifest(manifest);
if (process.argv[2] === '--check') process.exit(0);
if (process.argv[2] !== '--run') throw new Error('Usage: run-bats-suites.mjs --check|--run');

const requested = process.argv.slice(3);
for (const name of requested) {
  if (!run.includes(name)) throw new Error(`Unknown or skipped Bats suite: ${name}`);
}
await runLanes(manifest, requested);
