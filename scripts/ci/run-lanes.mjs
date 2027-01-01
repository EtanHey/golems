#!/usr/bin/env node
import { spawn } from 'node:child_process';
import { realpathSync, mkdtempSync, readFileSync, rmSync, statSync } from 'node:fs';
import { availableParallelism, tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../../', import.meta.url));
const oneLine = s => typeof s === 'string' && s.trim() && !/[\r\n]/.test(s);

export function checkManifest({ units, timeoutSeconds, ownHome, quietLanes = 2 }) {
  if (!Number.isInteger(quietLanes) || quietLanes < 1 || quietLanes > 3)
    throw new Error('Invalid quietLanes');
  if (!Array.isArray(units) || typeof ownHome !== 'boolean' ||
      !Number.isFinite(timeoutSeconds) || timeoutSeconds <= 0 || timeoutSeconds * 1000 > 2147483647)
    throw new Error('Invalid units, ownHome or timeoutSeconds');
  const names = new Set();
  for (const unit of units) {
    const { name, command, seconds, quiet, alone, pairOnly } = unit;
    if (Object.hasOwn(unit, 'ownHome') && unit.ownHome !== false)
      throw new Error('Invalid ownHome: ' + name);
    if (pairOnly !== undefined && (!quiet || pairOnly !== true))
      throw new Error('Invalid pairOnly: ' + name);
    if (!oneLine(name) || names.has(name)) throw new Error('Invalid or duplicate name: ' + name);
    names.add(name);
    if (quiet !== undefined && alone !== undefined) throw new Error('Conflicting isolation: ' + name);
    if (quiet !== undefined && !oneLine(quiet)) throw new Error('Expected one-line reason: ' + name);
    if (alone !== undefined && !oneLine(alone)) throw new Error('Expected one-line reason: ' + name);
    if (!Number.isFinite(seconds) || seconds < 0 || !Array.isArray(command) ||
        !command[0] || !command.every(arg => typeof arg === 'string'))
      throw new Error('Invalid duration or command: ' + name);
    const discovery = command.slice(1, 6).join(' ') === '-B -m unittest discover -s' && command[7] === '-p';
    for (const [index, arg] of command.entries()) {
      const file = discovery && index === 8 ? join(command[6], arg) : arg.split('::')[0];
      if (/\.(?:[cm]?[jt]sx?|py|bats|sh)$/.test(file) &&
          !statSync(resolve(root, file), { throwIfNoEntry: false })?.isFile())
        throw new Error(name + ': missing file ' + file);
    }
  }
  return names;
}

// Bats can leave helpers holding the output pipes open. Each file owns
// a process group so stopping one cannot kill the other worker.
export function stopGroup(pid) {
  try {
    process.kill(-pid, 'SIGKILL');
    return true;
  } catch (error) {
    // macOS answers EPERM, not success, when the group's last process has
    // ended and is still waiting to be collected.
    if (error.code !== 'ESRCH' && !(error.code === 'EPERM' && process.platform === 'darwin')) throw error;
    return false;
  }
}

function stopUnit(name, pid) {
  if (!pid) return;
  try {
    return stopGroup(pid);
  } catch (error) {
    console.error(`${name}: Failed to stop process group ${pid}: ${error.message}`);
  }
}

function execute({ name, command, ownHome: unitHome }, { timeoutSeconds, ownHome }, active, nodePath) {
  const owned = [];
  function directory(prefix) {
    const path = mkdtempSync(join(tmpdir(), prefix));
    owned.push(path);
    return path;
  }
  return new Promise(resolve => {
    const env = { ...process.env, TMPDIR: directory('checks-') };
    if (ownHome && unitHome !== false) {
      env.PATH = nodePath;
      env.HOME = directory('home-');
    }
    const child = spawn(command[0], command.slice(1), {
      cwd: root, env, detached: true, stdio: ['ignore', 'pipe', 'pipe'],
    });
    if (child.pid) active.set(child.pid, name);
    const output = [];
    for (const stream of [child.stdout, child.stderr]) {
      stream.on('data', chunk => output.push(chunk));
    }
    let problem;
    let drainTimer;
    let outputHeldOpen = false;
    const timer = setTimeout(() => {
      problem = `timed out after ${timeoutSeconds}s`;
      // Don't depend on exit to retry a failed stop. Target the owned child
      // now. Its exit handler still stops helpers and bounds pipe drainage.
      if (child.pid && !stopUnit(name, child.pid)) child.kill('SIGKILL');
    }, timeoutSeconds * 1000);
    child.on('error', error => { problem ??= error.message; });
    child.on('exit', () => {
      clearTimeout(timer);
      active.delete(child.pid);
      stopUnit(name, child.pid);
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
      resolve(problem ?? (code === 0 ? null : `exit ${code}, signal ${signal}`));
    });
  }).finally(() => {
    for (const path of owned) {
      try {
        rmSync(path, { recursive: true, force: true });
      } catch (error) {
        console.error(`${name}: cannot remove ${path}: ${error.message}`.replace(/[\r\n]+/g, ' '));
      }
    }
  });
}

export async function runLanes(manifest, requested = []) {
  const names = checkManifest(manifest);
  // The standalone Bats runner keeps HOME and ships without the fixture helpers.
  const nodePath = manifest.ownHome ? (await import('../tests/lib/node-home.mjs')).nodePath : undefined;
  for (const name of requested) if (!names.has(name)) throw new Error('Unknown unit: ' + name);
  const units = manifest.units.filter(u => !requested.length || requested.includes(u.name))
    .sort((a, b) => b.seconds - a.seconds);
  const lanes = Math.min(4, availableParallelism(), units.length);
  const quietLimit = manifest.quietLanes === undefined ? 2
    : Math.max(1, Math.min(manifest.quietLanes, lanes - 1));
  const start = performance.now();
  const active = new Map();
  const missing = new Set(units.map(u => u.name));
  const failures = [];
  let interrupted = false;
  let sum = 0;
  const timings = [];
  function stop() {
    interrupted = true;
    for (const [pid, name] of active) stopUnit(name, pid);
  }
  const signals = ['SIGINT', 'SIGTERM', 'SIGHUP'];
  for (const signal of signals) process.on(signal, stop);
  // Count a unit through pipe drain, even after its process group exits.
  let running = 0;
  async function worker(queue, quiet = []) {
    while (!interrupted) {
      const limit = quiet[0]?.pairOnly ? Math.min(2, quietLimit) : quietLimit;
      const unit = queue.shift() ?? (running < limit ? quiet.shift() : undefined);
      if (!unit) return;
      running++;
      const before = performance.now();
      const problem = await execute(unit, manifest, active, nodePath).catch(error => error.message);
      running--;
      const elapsed = performance.now() - before;
      sum += elapsed;
      timings.push({ name: unit.name, elapsed });
      if (problem === undefined) continue;
      missing.delete(unit.name);
      if (problem !== null) {
        failures.push(unit.name);
        console.error(`FAIL ${unit.name}: ${problem}`);
      }
    }
  }
  // An unresolved promise alone cannot keep Node alive.
  function report() {
    for (const name of missing) console.error('FAIL ' + name + ': no result');
    const failed = failures.concat([...missing]);
    if (failed.length) console.error('Failed suites: ' + failed.join(', '));
    if (interrupted || failed.length) process.exitCode = 1;
    const seconds = ms => Math.round(ms / 1000);
    console.log('unit seconds: ' + timings.sort((a, b) => b.elapsed - a.elapsed)
      .map(({ name, elapsed }) => name + '=' + (elapsed / 1000).toFixed(2)).join(' '));
    console.log(`checks: units=${units.length} lanes=${lanes} sum=${seconds(sum)}s elapsed=${seconds(performance.now() - start)}s`);
  }
  process.once('beforeExit', report);
  const pool = units.filter(u => !u.alone && !u.quiet);
  // Keep the stricter units last so a later start cannot raise their concurrency.
  const quiet = units.filter(u => u.quiet && !u.pairOnly).concat(units.filter(u => u.pairOnly));
  await Promise.all(Array.from({ length: lanes }, () => worker(pool, quiet)));
  await worker(units.filter(u => u.alone));
  process.off('beforeExit', report);
  for (const signal of signals) process.off(signal, stop);
  report();
}

function isMain() {
  if (!process.argv[1]) return false;
  try { return realpathSync(process.argv[1]) === fileURLToPath(import.meta.url); }
  catch { return false; }
}

if (isMain()) {
  const [path, ...args] = process.argv.slice(2);
  const manifest = JSON.parse(readFileSync(path, 'utf8'));
  if (args[0] === '--check') checkManifest(manifest);
  else await runLanes(manifest, args);
}
