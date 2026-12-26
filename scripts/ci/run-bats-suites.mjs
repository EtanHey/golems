#!/usr/bin/env node
// The manifest is both the coverage contract and the runner's input.
import { readdirSync, readFileSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../../', import.meta.url));
const { run, skip, parallel = [], alone = {} } = JSON.parse(readFileSync(new URL('./bats-suites.json', import.meta.url)));
const suites = readdirSync(`${root}/scripts/tests`).filter(name => name.endsWith('.bats')).sort();
const errors = [];
if (!Array.isArray(run) || !skip || typeof skip !== 'object' || Array.isArray(skip)) {
  throw new Error('Expected run array and skip object');
}
const listed = [...run, ...Object.keys(skip)];
if (!Array.isArray(parallel)) throw new Error('Expected parallel array');
for (const name of parallel) {
  if (!run.includes(name) || Object.hasOwn(alone, name)) errors.push('Invalid parallel suite: ' + name);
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
if (process.argv[2] === '--check') process.exit(0);
if (process.argv[2] !== '--run') throw new Error('Usage: run-bats-suites.mjs --check|--run');

const requested = process.argv.slice(3);
for (const name of requested) {
  if (!run.includes(name)) throw new Error(`Unknown or skipped Bats suite: ${name}`);
}
const failures = [];
const active = new Set();
let interrupted = false;

// Bats can leave helpers holding the output pipes open. Each file owns
// a process group so stopping one cannot kill the other worker.
function stopGroup(pid) {
  try {
    process.kill(-pid, 'SIGKILL');
  } catch (error) {
    if (error.code !== 'ESRCH') throw error;
  }
}
for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  process.on(signal, () => {
    interrupted = true;
    for (const pid of active) stopGroup(pid);
  });
}

function runFile(name) {
  return new Promise(resolve => {
    const child = spawn('bats', ['--tap', `scripts/tests/${name}`], {
      cwd: root, detached: true, stdio: ['ignore', 'pipe', 'pipe'],
    });
    if (child.pid) active.add(child.pid);
    const output = [];
    for (const stream of [child.stdout, child.stderr]) {
      stream.on('data', chunk => output.push(chunk));
    }
    let problem;
    let drainTimer;
    let outputHeldOpen = false;
    const timer = setTimeout(() => {
      problem = 'timed out after 180s';
      stopGroup(child.pid);
    }, 180_000);
    child.on('error', error => { problem = error.message; });
    child.on('exit', () => {
      clearTimeout(timer);
      active.delete(child.pid);
      stopGroup(child.pid);
      // A helper outside this group can keep a pipe open after Bats exits.
      drainTimer = setTimeout(() => {
        outputHeldOpen = true;
        child.stdout.destroy();
        child.stderr.destroy();
      }, 3000);
    });
    child.on('close', (code, signal) => {
      clearTimeout(timer);
      clearTimeout(drainTimer);
      console.log(`\n=== ${name} ===`);
      process.stdout.write(Buffer.concat(output));
      if (outputHeldOpen) console.error(`${name}: a leftover child kept the output open`);
      if (problem || code !== 0) {
        failures.push(name);
        console.error(`FAIL ${name}: ${problem ?? `exit ${code}, signal ${signal}`}`);
      }
      resolve();
    });
  });
}

// The manifest starts with the three measured slow suites (74, 59, 45s).
// Preserve file order within each queue. Unreviewed additions run alone.
const selected = requested.length ? [...new Set(requested)] : run;
for (const name of selected) {
  if (interrupted) break;
  if (!parallel.includes(name)) await runFile(name);
}
const pending = selected.filter(name => parallel.includes(name));
async function worker() {
  while (!interrupted && pending.length) await runFile(pending.shift());
}
await Promise.all([worker(), worker()]);
if (failures.length) console.error('Failed suites: ' + failures.join(', '));
process.exitCode = interrupted || failures.length ? 1 : 0;
